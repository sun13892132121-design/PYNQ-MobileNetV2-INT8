# KV260 工业视觉与 FPGA 加速工程

这里公开 KV260 项目的计算与验证源码，覆盖自研 V21 加速器和官方 DPU 两条路线。

| 内容 | 源码入口 |
| --- | --- |
| 自研加速器 | [V21 RTL](08_V21_RTL/) · [Vivado Tcl](09_Vivado_Project/scripts/) · [仿真](10_Simulation/) |
| 分类与预处理 | [MobileNetV2](05_MobileNetV2/) · [图像预处理](11_Board_Driver/native/) · [数据准备](04_Datasets/) |
| DPU 与检测 | [Vitis AI](06_Vitis_AI/) · [DPU 分类](07_DPU_Deploy/) · [YOLO](12_YOLO/) |
| 智能相机 | [USB 采集、推理调度与网页控制台](13_SmartCamera/) |
| 测试 | [性能测试](15_Benchmark/) |

建议先阅读 V21 的整帧调度和计算核，再结合仿真查看输入、计算和写回的时序。

## 复现条件

本目录不包含 Notebook、板端推理后端、硬件管理与网络配置、内部数据、权重、量化表、编译模型及位流。部分构建脚本和测试依赖配套模块、板上运行环境和上述资源，无法仅凭本目录直接运行完整系统或复现实测精度。
