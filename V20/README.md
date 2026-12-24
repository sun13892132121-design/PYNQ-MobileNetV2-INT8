# V20 P125 · PYNQ-Z1 上的 MobileNetV2 INT8 加速器

**连续输入 26.23 FPS，单帧平均 43.54 ms。** V20 保留 V19 C 的 256×256 输入、全网 387 个计算包和 19 类输出。1,760 张同图测试中，33,440 项整数分数逐项一致。以下性能来自配套内部模型的实板记录。公开版提供 RTL、驱动、仿真与合成输入测试，不含权重、图像、量化表和位流。

[评测与瓶颈](BENCHMARKS.md) · [构建和验证](BUILD.md) · [驱动接口](driver/README.md) · [计算核心](hardware/rtl/cnn_axis_wrapper.v)

| PYNQ-Z1，125 MHz | V19 C | V20 P125 |
|---|---:|---:|
| 单帧平均时间 | 56.89 ms | **43.54 ms** |
| 单帧 P95 | 59.19 ms | **45.83 ms** |
| PL 平均时间 | 50.63 ms | **37.24 ms** |
| 相同暂存策略下的连续吞吐 | 19.13 FPS | **25.70 FPS** |
| 双工作区连续吞吐 | 未测 | **26.23 FPS** |
| 分类正确 | 1,583 / 1,760 | 1,583 / 1,760 |

## 一帧从输入到输出

```text
ARM   解码、缩放、INT8 查表、打包到空闲工作区
          │ 同步输入，AXI-Lite 设置基址并写一次 START
          ▼
PL    调度 ROM → 整帧状态机 → 读引擎 → 计算核 → 写回
                              ↕                 ↕
                       HP0 共享 DDR 及 128 KiB 片上缓存
          │ 完成通知，ARM 同步输出
          ▼
ARM   读回 80 字节（19 个 INT32 分数和一个最大值索引）
```

1. [ARM 驱动](driver/engine20.py)管理两个可交替使用的 8 MiB 工作区。PL 计算当前帧时，ARM 可直接准备下一帧，省去暂存复制。两帧共用一套计算核。
2. [控制器](hardware/rtl/v18_control.v)接收请求，[状态机](hardware/rtl/v18_sequencer.v)读取[地址调度 ROM](hardware/rtl/v18_plan.v)。ARM 无需逐层发命令，PL 仍会自主读写 DDR。ROM 只含布局和长度等控制信息。
3. [读引擎](hardware/rtl/v18_reader.v)在满足对齐和边界条件时，每次把两个 32 位字交给计算核。[输入缓存](hardware/rtl/v20_inputs.v)采用 8 个存储体，首层逻辑行长 257，内部步长 258，减少并行读取冲突。
4. [计算核](hardware/rtl/cnn_axis_wrapper.v)延续逐点卷积到深度卷积的片上流水。V20 重排参数，把首组逐点权重提前，边计算边装载后续权重。满足定点系数条件的残差包使用 Q14 舍入和饱和路径，发射间隔由 3 拍缩至 2 拍。
5. [写回逻辑](hardware/rtl/v18_scatter.v)选择[片上缓存](hardware/rtl/v18_scratch.v)或 [DDR 写引擎](hardware/rtl/v18_writer.v)。P 版提前计算输入写地址以缩短 BRAM 地址路径。沿用历史模块名的文件已包含在本目录。

## 快速验证

从仓库根目录运行。第一项只需要 Python 标准库，第二项需要 NumPy，第三项另需 Pillow 和 GCC。

```sh
python -B V20/tests/check_plan.py
python -B V20/driver/test_resident.py
python -B V20/tests/check_input.py --work build/v20-input
```

每次为输入测试选择新的工作目录。无板测试校验调度、数据布局和软件控制流程。整网仿真和实板分类还需自行提供匹配的模型资源。
