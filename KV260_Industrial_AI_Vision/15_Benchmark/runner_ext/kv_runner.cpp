// KV260 板端实验。把单张 INT8 推理写成可拆开计时的 VART 3.0 C++ 调用。
// 只适配本项目已验证的 19 类 B4096 计算子图。外层先取得硬件互斥锁，
// 确认位流指纹、目标模型摘要，通过后才把固定模型路径传进来。
// 输入 1×256×256×3 NHWC，每元素一个有符号字节，fix=5。
// 输出 1×19 的有符号字节，fix=1，Softmax 保留在 ARM 调用端。
#include <vart/runner.hpp>
#include <vart/runner_ext.hpp>
#include <vart/tensor_buffer.hpp>
#include <xir/graph/graph.hpp>
#include <xir/graph/subgraph.hpp>
#include <xir/attrs/attrs.hpp>
#include <xir/tensor/tensor.hpp>
#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstring>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>

namespace {
using Buf = vart::TensorBuffer;
using Clock = std::chrono::steady_clock;
using Stamp = Clock::time_point;
static_assert(sizeof(void*) == 8, "AArch64 LP64 required");
constexpr std::size_t kInput = 256 * 256 * 3;
constexpr std::size_t kOutput = 19;
uint64_t span(Stamp a, Stamp b) {
  return static_cast<uint64_t>(std::chrono::duration_cast<std::chrono::nanoseconds>(b-a).count());
}
void require(bool ok, const char* why) {
  if (!ok) throw std::runtime_error(why);
}
// 设备专用内存不能当成可解引用的 CPU 地址。仅在返回 CPU 可见地址且能覆盖一整张时使用。
// 本实验不传递任何物理地址，不手工处理 XRT 分配，严格使用 VART 的同步协议。
int8_t* view(Buf* buf, const std::vector<int32_t>& dims, int fix, std::size_t bytes) {
  require(buf != nullptr, "null tensor buffer");
  auto loc = buf->get_location();
  require(loc==Buf::location_t::HOST_VIRT || loc==Buf::location_t::HOST_PHY, "device-only buffer");
  const auto* t = buf->get_tensor();
  require(t && t->get_shape()==dims && size_t(t->get_data_size())==bytes,"unexpected tensor dimensions");
  const auto typ=t->get_data_type();
  require(typ.bit_width==8 && (typ.type==xir::DataType::XINT || typ.type==xir::DataType::INT),
          "signed INT8 tensor required");
  require(t->has_attr("fix_point") && t->get_attr<int>("fix_point")==fix,"unexpected binary point");
  auto region=buf->data(std::vector<int32_t>(dims.size(),0));
  require(region.first && region.second>=bytes, "tensor is not a contiguous host region");
  return reinterpret_cast<int8_t*>(region.first);
}
struct Context {
  // 成员逆序释放。借用指针属于 Runner，Runner 生命周期必须短于图和 attrs。
  std::unique_ptr<xir::Graph> graph;
  std::unique_ptr<xir::Attrs> attrs;
  std::unique_ptr<vart::Runner> owner;
  std::vector<Buf*> in, out;
  int8_t* src=nullptr;
  int8_t* dst=nullptr;
  explicit Context(const char* file) {
    graph=xir::Graph::deserialize(file);
    require(bool(graph),"graph load failed");
    const xir::Subgraph* selected=nullptr;
    for(const auto* s: graph->get_root_subgraph()->children_topological_sort()) {
      if(!s->has_attr("device") || s->get_attr<std::string>("device")!="DPU")continue;
      require(!selected,"multiple DPU subgraphs");
      selected=s;
    }
    require(selected && selected->has_attr("dpu_name") &&
        selected->get_attr<std::string>("dpu_name")=="DPUCZDX8G_ISA1_B4096","DPU target mismatch");
    require(selected->has_attr("dpu_fingerprint") &&
        selected->get_attr<uint64_t>("dpu_fingerprint")==UINT64_C(0x101000056010407),"fingerprint mismatch");
    attrs=xir::Attrs::create();
    attrs->set_attr<std::string>("mode","run");
    owner=vart::Runner::create_runner_with_attrs(selected,attrs.get());
    // 保留唯一所有者。扩展接口不存在时正常报错，不能假设每个 Runner 都支持取内部缓冲。
    auto* ext=dynamic_cast<vart::RunnerExt*>(owner.get());
    require(ext,"RunnerExt unavailable");
    in=ext->get_inputs();
    out=ext->get_outputs();
    require(in.size()==1 && out.size()==1,"one input and one output required");
    src=view(in[0],{1,256,256,3},5,kInput);
    dst=view(out[0],{1,19},1,kOutput);
  }
};
void error(char* msg,std::size_t cap,const char* text) {
  if(!msg||!cap)return;
  auto len=std::min(cap-1,std::strlen(text));std::memcpy(msg,text,len);msg[len]=0;
}
}  // namespace
extern "C" {
uint32_t kr_abi(){return 0x26030001u;}
void* kr_open(const char* file,int* locations,char* msg,std::size_t cap) noexcept {
  try {
    require(file && locations,"invalid call");
    auto h=std::make_unique<Context>(file);
    locations[0]=static_cast<int>(h->in[0]->get_location());
    locations[1]=static_cast<int>(h->out[0]->get_location());
    return h.release();
  }catch(const std::exception& e){error(msg,cap,e.what());}
   catch(...){error(msg,cap,"VART open failed");}
  return nullptr;
}
void kr_close(Context* ctx) noexcept {delete ctx;}
// 返回指针仅在当前上下文中有效。调用端禁止持有跨 close 的视图，或者在等待期间写同一缓冲。
int8_t* kr_host_input(Context* ctx) noexcept {return ctx?ctx->src:nullptr;}
int kr_run(Context* self,const int8_t* input,std::size_t n,int8_t* output,
           std::size_t m,uint64_t* timings,std::size_t slots) noexcept {
  if(!self||!input||n!=kInput||!output||m!=kOutput||!timings||slots!=6)return -1;
  try {
    auto& h=*self;
    const auto t0=Clock::now();
    if(input!=h.src)std::memcpy(h.src,input,kInput);
    const auto t1=Clock::now();
    // 先交接 CPU 对输入区的写，再提交任务。同步耗时可能随 HOST_VIRT/HOST_PHY 改变。
    h.in[0]->sync_for_write(0,kInput);
    const auto t2=Clock::now();
    auto job=h.owner->execute_async(h.in,h.out);
    const auto t3=Clock::now();
    if(job.second!=0)return -2;
    // 有些驱动会在提交阶段完成大部分工作，不能只计 wait 的时间。
    if(h.owner->wait(job.first,-1)!=0)return -3;
    const auto t4=Clock::now();
    h.out[0]->sync_for_read(0,kOutput);
    const auto t5=Clock::now();
    std::memcpy(output,h.dst,kOutput);
    const auto t6=Clock::now();
    timings[0]=span(t0,t1);timings[1]=span(t1,t2);timings[2]=span(t2,t3);
    timings[3]=span(t3,t4);timings[4]=span(t4,t5);timings[5]=span(t5,t6);
    return 0;
  }catch(...){return -4;}
}
}
