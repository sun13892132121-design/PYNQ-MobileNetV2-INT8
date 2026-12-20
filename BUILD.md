# 验证和构建

## 合成数据与 RTL 仿真

`examples/lesson.py` 只依赖 Python 和 NumPy。V16 重量化单元的独立仿真只需 Python 标准库和 Vivado 2024.2 的 Windows 工具链。使用空白构建环境，从仓库根目录启动 PowerShell。把 Vivado 的 bin 目录传给脚本。

```powershell
python -B v16/tests/requantize/run.py --bin "$env:XILINX_VIVADO/bin"
```

脚本使用确定性输入检查有符号舍入、饱和、连续吞吐、气泡及复位。成功标志为 `RQ_PASS`。预期接收 116,011 项，核对 113,964 个有效输出，复位冲掉 2,047 项。该测试使用 V16 的内部流水级，不能用来判定 V15 的延迟。整网测试平台另需自备兼容向量。

检查两版顶层时，都要在独立的仿真目录中为 xelab 指定 XPM 库。PowerShell 示例（目录须为空，Vivado 工具已加入 PATH）如下。

~~~powershell
$src = (Resolve-Path v16/hardware).Path
$rtl = (Get-ChildItem "$src/rtl/*.v").FullName
New-Item -ItemType Directory -Path build -ErrorAction Stop
Push-Location build
xvlog --sv $rtl "$src/testbench/tb_cnn_top.sv"
xelab -L xpm tb_cnn_top -s cnn_test
Pop-Location
~~~

这一步检查模块连接并生成仿真快照。完整网络的带向量运行需要额外资源。

## Vivado

目标器件 xc7z020clg400-1。安装 Digilent PYNQ-Z1 的板卡文件，必要时通过 PYNQ_BOARD_REPO 指向本机的板卡定义目录。两版模块同名，各自独立编译。选择一版并使用新工作副本。

```powershell
vivado -mode batch -source v16/hardware/scripts/build_reproducible.tcl
```

换成 v15 即构建基线版本。保留 BIT、HWH 与驱动的版本配套关系。核查时序、路由、DRC 及板卡 DDR 参数，尤其是 [PS DDR 告警](BENCHMARKS.md)。归档成绩基于原工程，修改板卡文件后要重新验收。

## 驱动边界

开发环境为 PYNQ-Z1 ARMv7、Python 3.10、NumPy、Pillow、PYNQ 与 pyxrt。进入目标版本的 driver 目录，在板端编译相应的动态库，每次只选一条命令。

```bash
# V15
gcc -O3 -mfpu=neon -shared -fPIC transfer.c -o transfer.so
# V16 E
gcc -O3 -mfpu=neon -shared -fPIC transfer.c layout_v16.c bmp_preprocess.c -o transfer.so
```

FastDriver 初始化会实际加载电路。在使用前确认板卡独占，备份现有设计并准备恢复方案。驱动依赖 bitstream/roll_surface_cnn.bit、同名 HWH、configs/graph_plan.json、weights/int8_parameters.npz、可写的 results 目录和 transfer.so。需要自行生成与代码约定兼容的结构、量化尺度和系数，不能直接载入通用 PyTorch 权重。未附带商业模型资源。
