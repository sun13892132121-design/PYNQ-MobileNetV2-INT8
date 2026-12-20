# PYNQ-Z1 · MobileNetV2 INT8 卷材缺陷分类加速器

在 Zynq-7020 上比较两版可编程逻辑与 ARM 驱动。V15 用于学习融合卷积和 DMA，V16 E 展示如何同时减少数据搬运、缩短流水线关键路径。

**[从这里开始学](START_HERE.md)** · [实测口径与 PS/PL 分项](BENCHMARKS.md) · [构建与验证](BUILD.md)

| 版本 | RTL | 板端软件 | 平均每张 | 正确率 |
|---|---|---|---:|---:|
| V15 · 66.67 MHz | [Verilog](v15/hardware/rtl/) | [Python 与 C](v15/driver/) | 246.26 ms | 89.94% |
| V16 E · 100 MHz | [Verilog](v16/hardware/rtl/) | [Python 与 C](v16/driver/) | 148.21 ms | 89.94% |

同一测试集共 1,760 张图，两版 33,440 个最终整数分数全部一致。数字来自实板记录。归一化到整图延迟的平均加速约 1.66 倍。

```text
ARM  解码 → 灰度缩放 → INT8 → 调度与缓存同步
                                  ↓ AXI DMA
PL   Stem → PW/DW 融合 → 残差加法 → … → GAP → FC → Argmax
                                  ↓ DMA 读回
ARM  19 个整数分数、预测编号、计时与校验
```

## 无板卡也可以开始

使用 Python 3.9+ 与 NumPy，在仓库根目录执行以下命令。

```bash
python -m pip install numpy
python -B examples/lesson.py
```

练习用合成分数展示“算得一致”和“分类正确”的区别，再调用两版实际调度代码，验证有旁路引用时不能简单融合。还可用 Vivado 运行不依赖私有数据的 [V16 重量化仿真](v16/tests/requantize/run.py)。

公开范围包含 RTL、核心驱动、构建脚本、测试代码和实测汇总。不含原图、模型权重、业务标签、量化配置、逐图记录、硬件位流和私有测试向量。仓库可供阅读、单元仿真及硬件开发，无法单靠公开文件复现企业模型的全量结果。
