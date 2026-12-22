# V18 构建与验证

所有示例从仓库根目录运行。每次指定空白的新工作目录，避免混用仿真产物。硬件工具使用 Vivado 2024.2。V15、V16 与 V18 有同名模块，须分别编译。

## 1. 检查调度与输入

```sh
python -B v18/tests/check_plan.py
python -B v18/tests/check_input.py --work build/v18-input
```

[调度检查](tests/check_plan.py) 解码 387 个 224 位 ROM 项，核对内部地址、布局、有效读写字节与最后 20 个字的输出位置。[输入检查](tests/check_input.py) 需要 GCC、NumPy、Pillow，使用合成灰度图和合成查找表，比较直接写入与先转 CHW 再打包两条路径，另检查 PNG 回退和边界保护。无需安装 PYNQ。

## 2. 仿真

在已配置 Vivado 工具路径的终端执行以下命令。工具未加入 PATH 时，另传 `--bin` 指定 Vivado 的 bin 目录。

```sh
python -B v18/tests/run.py --work build/v18-xsim
```

[测试脚本](tests/run.py) 会编译 [RTL](hardware/rtl/) 和 [测试台](hardware/testbench/)，运行控制、写回和突发传输自检，再使用 XPM 展开系统及故障测试台。成功输出包含 `V18_CONTROL_PASS`、`PASS packets=`、`PASS V18_BURST`。

自备同一帧的完整输入与参考向量后，可追加 `--vectors` 指定目录。文件按字地址递增，每行一个十六进制字，无前缀。每字按小端内存解释。

| 文件 | 字宽 | 行数 | 内容 |
|---|---:|---:|---|
| boot.hex | 64 | 362,784 | 首帧输入、补零区与常量区 |
| tx.hex | 32 | 1,961,051 | 算子引擎接收流 |
| rx.hex | 32 | 1,162,004 | 算子引擎输出流 |
| tx_end.hex、rx_end.hex | 32 | 各 387 | 每包结束时对应的累计字数 |
| scores.hex | 32 | 20 | 最终整数分数和最大值索引 |

## 3. 构建逻辑

安装 PYNQ-Z1 的 Digilent 板卡定义，需要时设置环境变量 `PYNQ_BOARD_REPO`。先用 bd 模式检查时钟和寄存器映射，确认后使用另一个工作目录进行完整实现。

```sh
vivado -mode batch -source v18/hardware/scripts/build_reproducible.tcl -tclargs build/v18-bd 125 bd
vivado -mode batch -source v18/hardware/scripts/build_reproducible.tcl -tclargs build/v18-impl 125 build
```

脚本由本地 Vivado 生成 PS7 与 AXI 互连，使用安装环境提供的 XPM 库。公开代码不分发厂商库、板卡定义或生成的 IP。下载前检查实现时序、DRC、DDR 参数和 [PS DDR 警告](BENCHMARKS.md)。BIT 与 HWH 必须来自同一次构建。

## 4. ARM 端接口

在 PYNQ-Z1 的 ARMv7 hard-float Linux 环境中编译输入转换函数。运行依赖 Python 3.10、PYNQ、pyxrt、NumPy 和 Pillow。

```sh
cd v18/driver
gcc -O3 -std=c11 -fPIC -shared -mcpu=cortex-a9 -mfpu=neon -mfloat-abi=hard input_layout.c bmp_preprocess.c -o transfer.so
python3 -B build_prep.py --pynq
```

[Engine18](driver/engine18.py) 保留 D2 的启动、同步、超时保护和结果检查。公开接口以 `pixel_lut` 接收调用方生成的 3×256 有符号 8 位输入表。私有模型资源不随库提供，禁止用占位常量直接提交硬件。调用方负责核实独占权和空闲状态、匹配位流与资源、创建 MMIO 对象并在完成后恢复原环境。

- `Engine18(root, mmio, pixel_lut=lut, direct=True)` 使用直接打包路径。root 中需有与调度 ROM 同版的 `parameters.bin` 和 `model.json`，后者提供缓冲区布局、常量摘要及读写计数。打包函数按文件路径导入，与同名动态库区分。
- `predict(blob)` 接受编码图像 bytes 或 BytesIO，返回 19 项 int32 分数和统计字典。D2 的打包已融入预处理，`pack_ms=0` 表示无法独立计时。
- `close()` 仅在空闲且启动与完成计数相同时释放缓冲区。超时后须保留进程和原缓冲区，确认无未完成访问前不能重配。此公开目录不含特定部署环境的占用检查、自动下载或恢复脚本。

共享区为 8 MiB。相对基址 0 为输入，0x41000 为输出，0x42000 为常量，0x300000 起为中间特征图。最高位置位的内部地址指向片上存储。PS 通过 GP0 访问位于 0x40000000 的 4 KiB 控制窗口。

| 寄存器偏移 | 含义 |
|---|---|
| 0x00、0x04 | 写 1 启动，写 2 清除空闲标志。状态低 4 位依次为忙、已完成、故障、拒绝 |
| 0x08、0x0C | 物理基址、缓冲区长度 |
| 0x10、0x14、0x18 | 故障码、已完成包数、帧周期 |
| 0x1C、0x20 | DDR 有效读取与写入字数 |
| 0x24、0x28 | 引擎运行周期与输出反压周期 |
| 0x2C、0x30、0x34 | 完成次数、硬件标识 0x120013、启动次数 |
