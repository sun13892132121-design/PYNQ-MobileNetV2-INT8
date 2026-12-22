# 构建与验证 V19 C

以下命令在仓库根目录运行。使用 Python 3.10 和独立的空工作目录。硬件开发环境为 Vivado 2024.2，安装 PYNQ-Z1 板卡定义。V19 保留了一些历史模块名，请只编译 V19 下的文件，以免与其他版本冲突。

## 1. 检查调度和驱动

```sh
python -B V19/tests/check_plan.py
python -B V19/tests/check_input.py --work build/v19-input
python -B V19/driver/test_resident.py
```

- [地址检查](tests/check_plan.py)用标准库解析 387 条 224 位指令，验证地址边界、布局、DDR 与片上存储流量，以及输出位置。
- [输入检查](tests/check_input.py)使用 NumPy、Pillow 和 GCC，在合成图片和合成查找表上检查直接打包、回退路径与缓冲区边界。
- [连续输入检查](driver/test_resident.py)使用模拟寄存器验证跨帧调度。真实硬件部署依赖额外的模型资源和板卡访问管理，参见[驱动说明](driver/README.md)。

## 2. 验证 RTL

```sh
python -B V19/tests/run.py --work build/v19-xsim
```

[仿真说明](tests/SIMULATION.md)列出合成用例与验证范围。如需指定 Vivado 可执行目录，请用 `--bin` 传入 Vivado 的 bin 路径。默认运行控制、写回、突发传输与融合计算测试，展开整帧和故障测试台。若自行准备了完整的匹配向量，在新工作目录中追加 `--vectors` 传入向量目录，才会执行后两项仿真。

向量按地址递增，每行一个十六进制字，不带前缀。内存按小端解释。

| 文件 | 字宽 | 行数 | 含义 |
|---|---:|---:|---|
| boot.hex | 64 | 362,784 | 输入、填充和常量 |
| tx.hex | 32 | 1,961,051 | 计算引擎输入流 |
| rx.hex | 32 | 1,162,004 | 计算引擎参考输出流 |
| tx_end.hex、rx_end.hex | 32 | 各 387 | 各包结束时的累计字数 |
| node_end.hex | 32 | 48 | 各节点结束时的累计包数 |
| scores.hex | 32 | 20 | 最终分数和类别索引 |

## 3. 重建硬件

可通过环境变量 `PYNQ_BOARD_REPO` 指定板卡定义目录。第一条命令仅生成块设计并检查连接，第二条执行完整综合和实现。建议使用较短的构建路径。

```sh
vivado -mode batch -source V19/hardware/scripts/build_reproducible.tcl -tclargs build/v19-bd 125 bd
vivado -mode batch -source V19/hardware/scripts/build_reproducible.tcl -tclargs build/v19-impl 125 build
```

[构建脚本](hardware/scripts/build_reproducible.tcl)选用 xc7z020clg400-1。PL 时钟为 125 MHz，顶层模块沿用 `v18_top`。工程调用本地安装的 PS7、AXI 互连和 XPM。下载前核实布线完成、建立和保持时间、脉宽、DRC 及板卡 DDR 预设，参见[原实现报告摘要](BENCHMARKS.md)。不同安装环境的布局和时序可能不同。

## 4. 理解控制接口

PS 通过 GP0 访问 0x40000000 起始的 4 KiB 控制窗口。PL 经 HP0 访问 8 MiB 共享区。相对地址 0 为输入，0x41000 为输出，0x42000 为常量，0x300000 起为中间特征。描述符中 bit 31 置位表示使用片上存储。

| 偏移 | 内容 |
|---|---|
| 0x00、0x04 | 命令和状态。写 1 启动。状态低四位依次为忙、完成、故障、拒绝 |
| 0x08、0x0C | 共享区物理基址、容量 |
| 0x10、0x14、0x18 | 故障码、计算包数、帧周期数 |
| 0x1C、0x20 | DDR 有效读取与写入字数 |
| 0x24、0x28 | 运算和输出停顿周期数 |
| 0x2C、0x30、0x34 | 完成次数、硬件标识 0x00190013、启动次数 |

板端需要确保独占使用、位流及参数相互匹配。超时后保存尚在使用的缓冲区，核实事务排空和硬件空闲再释放资源或切换位流。
