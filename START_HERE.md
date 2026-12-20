# 跟一张图理解 V15，再对照 V16

这是一份独立导读，可以把本页或原始文本链接交给能读网页的 GPT。它包含学习顺序和代码位置，不包含个人聊天记录。

## 第一课　为什么 19/19 也会分错

先运行 [lesson.py](examples/lesson.py)。合成例子中，真实标签为 0，类别 0 得 8 分，类别 16 得 11 分。电脑参考和模拟板端完全相同。先根据最高分确定模型选择，再分别比较“板端分数与参考”和“预测编号与标签”。把最低分减 1，想想为什么只看最高分会漏掉计算偏差。

已掌握这一区别的读者可以直接从第二课开始。无须上传原图或训练数据。

## 第二课　一个灰度值如何变成三个整数

读 [precision_driver.py](v15/driver/precision_driver.py) 的 `preprocess` 和 `infer_image`。先画出从灰度值到查表结果的箭头，找出三个通道的均值和标准差。灰度输入重复使用，三个归一化结果可能不同。问自己，3 × 256 × 256 个 INT8 元素需要多大缓冲区？

## 第三课　两路特征为什么不能直接相加

读 [add_pipeline.v](v15/hardware/rtl/add_pipeline.v) 和 [requantize.v](v15/hardware/rtl/requantize.v)。尝试把两条分支先换算到相同的定点尺度，再相加并缩放。用 +5 和 −5 除以 2 的例子，检查负半值怎样舍入。比较 [V16 重量化](v16/hardware/rtl/requantize.v) 中 valid 信号与数据怎样逐级对齐。

## 第四课　追一包数据

1. [execution_plan](v15/driver/fused_pw_dw.py) 如何确认 PW 的输出只供 DW 消费？为什么 65 个原图节点只看到 49 个调度节点？
2. [DirectGraph.node 和 stream](v15/driver/fast_driver.py) 何时转入 C？[transfer.c](v15/driver/transfer.c) 中 layer 为什么将字数乘 4？先配置接收有什么好处？
3. 在 [cnn_axis_wrapper.v](v15/hardware/rtl/cnn_axis_wrapper.v) 搜 `mid_store`、`pw_write`、`m_valid`。说明哪些中间值留在片上。
4. 看 [测试平台](v15/hardware/testbench/tb_cnn_top.sv) 的 `was_blocked`。TVALID 始终为 1，TREADY 为 1、0、0、1 时，哪两拍发生传输？等待期间数据怎样保持？

## 第五课　用数据检验解释

先看 [实测表](BENCHMARKS.md)。两版每张都是 387 包，为什么仍能提速？对照 [静态调度](v16/driver/frame_plan.py)、[分块直写](v16/driver/tile_restore.py)、[NEON 布局](v16/driver/layout_v16.c) 和 [预处理](v16/driver/fast_preprocess.py)。分开解释 PS 外层与 PL RUN 的变化。避免用单张诊断结果代替全量均值。

## 实践与复盘

先做[无板仿真](BUILD.md)，再在具备合法自有模型配置和匹配硬件的条件下，依次验证版本寄存器、DMA 回环、固定输入分数、单图延迟。每次只改变一个条件。保留原工程，在副本中重建，切换前确认板卡空闲。

可用的提问方式

> 请用中文按这份导读带我学。每次只讲一个概念，给出对应源码位置和一道预测题，等我回答再继续。区分合成练习、仿真和板测。读不到某个文件时请指出具体文件名，不要猜测内容。下课时用三行记录已经掌握的内容、错因和下一题。
