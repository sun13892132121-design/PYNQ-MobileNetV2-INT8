# V19 · MobileNetV2 INT8 跨层流水加速器

在 PYNQ-Z1 上，V19 C 把 16 个扩展块的逐点卷积（PW）和深度卷积（DW）接成片上流水线。逐点卷积输出经原有量化和激活后进入 FIFO，深度卷积收到首个有效窗口即可开始计算。两级可以同时处理不同像素。

[实板结果与仿真](BENCHMARKS.md) · [构建与验证](BUILD.md) · [卷积引擎](hardware/rtl/cnn_axis_wrapper.v) · [ARM 驱动](driver/engine19.py)

| 同一块板、相同的 1,760 张图 | 单帧均值 | 单帧 P95 | PL 均值 | DSP | BRAM |
|---|---:|---:|---:|---:|---:|
| V18 D2 · 125 MHz | 66.94 ms | 69.49 ms | 60.68 ms | 217 | 114 |
| **V19 C · 125 MHz** | **56.89 ms** | **59.19 ms** | **50.63 ms** | **198** | **114** |

单帧平均耗时下降 **15.02%**，输入保持 256×256，全部 **33,440 项整数分数**与 V18 D2 归档一致。两版均分类正确 1,583 张（89.94%）。另测 64 张连续输入，ARM 提前处理下一张后吞吐达到 19.13 张/秒，平均单张响应时间为 102.68 ms。

## 一张图怎样跑完

1. ARM 解码、缩放、查表量化并打包输入，在共享缓冲区就绪后写一次 START。参见 [Engine19.predict 与 resident](driver/engine19.py)。
2. [控制寄存器](hardware/rtl/v18_control.v)接受请求，[整帧状态机](hardware/rtl/v18_sequencer.v)依次读取 [387 条调度描述](hardware/rtl/v18_plan.v)。调度 ROM 保存地址、长度和布局。网络参数由外部资源提供。
3. [读引擎](hardware/rtl/v18_reader.v)向计算核供数。沿着 `stream_dw`、`d_step`、`bias_next` 和 `bias_q` 可在[计算核](hardware/rtl/cnn_axis_wrapper.v)中找到窗口推进、反压和偏置预读逻辑。
4. [写回单元](hardware/rtl/v18_scatter.v)按布局将中间结果送入 [128 KiB 片上缓存](hardware/rtl/v18_scratch.v)或交给 [AXI 写引擎](hardware/rtl/v18_writer.v)。PL 经 HP0 自主读写 DDR，ARM 不参与逐层调度。
5. ARM 最后一次同步输出区，读取 19 个 INT32 分数和 1 个最大值索引，共 80 字节。控制状态轮询和计数器读回另走 AXI-Lite。

## 先做一次离线检查

从仓库根目录执行，第一条仅需 Python 标准库。第二条使用合成图像和合成查找表，需 NumPy、Pillow 和 GCC。

```sh
python -B V19/tests/check_plan.py
python -B V19/tests/check_input.py --work build/v19-input
```

## 公开范围

本目录对应实测的 **V19 C**。为兼容原有工程，部分文件和模块名保留 v18 前缀，硬件标识为 `0x00190013`。构建时只使用本目录的 RTL。计算核文件开头的 PS 分块注释沿用早期接口，当前整帧调度以顶层和状态机为准。

本目录提供计算逻辑、接口、驱动、测试和匿名汇总。业务图像、类别名称、权重、量化表、私有配置、逐图记录、整网向量、位流及设备连接脚本不随包发布。完整分类推理需要自备与该固定调度匹配的参数和测试资源。
