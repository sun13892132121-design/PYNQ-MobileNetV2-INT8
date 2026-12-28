# V21 · KV260 卷材表面缺陷分类

[W16 · 166.67 MHz 上板版源码](src/) · [PL 入口](src/v18_top.v) · [整帧调度](src/v18_sequencer.v) · [计算核](src/cnn_axis_wrapper.v)

`src/` 保留工程中的 15 个 Verilog 文件和原模块名。部分文件沿用早期版本的命名，例如 `v18_top.v`。本版硬件编号为 `0x00213713`。

[共享 Vivado 构建脚本](../KV260_Industrial_AI_Vision/09_Vivado_Project/scripts/build_v21.tcl) 使用 [W16 模板](../KV260_Industrial_AI_Vision/08_V21_RTL/tuned/w16/rtl/) 生成对应频率的源码。[仿真](../KV260_Industrial_AI_Vision/10_Simulation/) 和 [DPU 对照基线](../KV260_Industrial_AI_Vision/07_DPU_Deploy/) 保留在原目录。公开版不含内部数据、权重和位流。
