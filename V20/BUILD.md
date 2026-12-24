# 构建与验证

以下命令从 V20 目录执行，构建与测试使用全新的短路径工作目录。公开自测不连接开发板。

## 无板验证

```sh
python -B tests/check_plan.py
python -B driver/test_resident.py
python -B tests/check_input.py --work build/input
python -B tests/run.py --work build/xsim
```

- [调度检查](tests/check_plan.py)解码 387 个 224 位 ROM 条目，核对 DDR 与片上缓存范围及流量。
- [模拟驱动](driver/test_resident.py)需要 NumPy。模拟非一致性内存与寄存器，验证工作区切换、异常、分数核对和错误记录拒绝。
- [输入检查](tests/check_input.py)另需 Pillow 和 GCC，合成数据覆盖直接打包与回退路径。
- [仿真入口](tests/run.py)使用 Vivado 2024.2 的 xvlog、xelab、xsim。可加 `--bin <Vivado-bin>`。公开测试已通过激活装载 23 例、预取 7 例、Q14 计算 99,872 例。整帧与故障测试台完成展开，默认跳过需要外部向量的运行。

## 整帧与总线故障

加 `--vectors <目录>` 可运行[整帧](hardware/testbench/tb_system.sv)和[故障注入](hardware/testbench/tb_fault.sv)。每行一个十六进制字。boot.hex 每字 64 位、362,784 行。其余每字 32 位，tx.hex 与 rx.hex 各 1,961,051 和 1,162,004 行，tx_end.hex 与 rx_end.hex 各 387 行，scores.hex 为 20 行，node_end.hex 为 48 行。向量需对应 V20 PACB 布局和硬件标识 0x00200113。不能直接套用旧版输入参数顺序。

## PYNQ-Z1 硬件构建

安装 PYNQ-Z1 板卡定义，必要时设置 PYNQ_BOARD_REPO。目标器件 xc7z020clg400-1。用 [Tcl 脚本](hardware/scripts/build_reproducible.tcl)先生成系统，再用独立目录运行完整实现。

```sh
vivado -mode batch -source hardware/scripts/build_reproducible.tcl -tclargs build/bd 125 bd
vivado -mode batch -source hardware/scripts/build_reproducible.tcl -tclargs build/p125 125 build
```

检查 reports 下的时序、路径、资源与 DRC 报告，核对时钟、DDR 预设与寄存器地址。bitstream 下的 BIT 与 HWH 必须成对使用。重新实现的时序可能变化。板上使用前阅读[驱动约定](driver/README.md)。本仓库没有模型、输入量化表、板卡凭据或部署脚本。
