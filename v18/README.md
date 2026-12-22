# V18 · 一次提交整帧的 MobileNetV2 INT8 加速器

PYNQ-Z1 上，ARM 每张图准备一次输入并写一次 START。PL 自主执行 387 个计算包，ARM 在最后同步一次结果，得到 19 项有符号 32 位分数和一个最大值索引。**一次提交仍然需要访存**。PL 通过 HP0 主动读写共享 DDR，ARM 无须逐层搬运中间结果。

[实板与仿真结果](BENCHMARKS.md) · [构建与测试](BUILD.md) · [输入和控制接口](driver/engine18.py)

| 同一组 1,760 张图 | 单张均值 | P95 | 预测正确率 |
|---|---:|---:|---:|
| V17 D4 | 96.13 ms | 102.10 ms | 89.94% |
| V18 D 硬件与 D2 驱动 | **66.94 ms** | **69.49 ms** | 89.94% |

两版实板记录的 **33,440 项整数分数逐项相同**。分类正确 1,583 张，余下 177 张两版预测都与标签不同。后者不能用硬件一致性掩盖。

## 从一次 START 读懂整个工程

1. [Engine18.predict](driver/engine18.py) 将编码图片转为 256×256 输入。[直接打包](driver/packed_stem.c) 把灰度行查表写为 HWC4，补零后物理布局为 257×257×4。
2. [AXI-Lite 控制器](hardware/rtl/v18_control.v) 锁定任务。运行时重复写 START 或改基址会被拒绝。[整帧状态机](hardware/rtl/v18_sequencer.v) 逐项读取 [调度 ROM](hardware/rtl/v18_plan.v)，其字段只有地址、长度、步长和布局，不含模型系数。ROM 最高 4 位保留。
3. [读引擎](hardware/rtl/v18_reader.v) 读取包头、激活与常量。[整数算子](hardware/rtl/cnn_axis_wrapper.v) 沿用 D4 计算接口，原文件开头的 PS 搬运注释描述早期用法。V18 在 PL 内部调度。
4. [双页写回](hardware/rtl/v18_scatter.v) 支持连续写、解交织和带边界的行写。中间结果按生命周期进入 [128 KiB 片上存储](hardware/rtl/v18_scratch.v) 或经 [写引擎](hardware/rtl/v18_writer.v) 返回 DDR。所有写响应完成后再交给后续计算包。
5. 最后一包将结果写到共享缓冲区。主机检查帧序号、读写字数、包数和 argmax，独立的实板评测再核对全部整数分数。

## 无板卡验证

在仓库根目录执行以下命令。第一条只需 Python 标准库，第二条还需 NumPy、Pillow 和 GCC。

```sh
python -B v18/tests/check_plan.py
python -B v18/tests/check_input.py --work build/v18-input
```

公开内容包括 D 版 RTL、D2 核心驱动、Vivado 构建脚本、测试台和匿名汇总。输入量化表由调用方提供。实板使用的训练参数、图像、业务标签、配置、逐图结果、整网测试向量和位流均未包含。现有测试可独立检查调度、输入布局与接口逻辑，复现实板分类结果还需要配套模型和测试资源。
