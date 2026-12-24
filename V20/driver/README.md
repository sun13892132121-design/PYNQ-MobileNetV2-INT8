# V20 P125 驱动

[Engine20](engine20.py) 每帧发出一次 START，在完成后读取 19 项 INT32 分数和最大值索引。片上逻辑能自主访问共享 DDR。公开接口要求调用方传入量化查找表，保留 V18 的输入布局和本地库名称。实板数据对应内部部署环境，公开驱动另做了离线接口检查。

## 无板自测

从 V20 目录执行。第一项依赖 Python 3 和 NumPy，第二项还需 Pillow、GCC 和新的临时目录。

```sh
python -B driver/test_resident.py
python -B tests/check_input.py --work build/input-check
```

第一项模拟寄存器和 DMA 缓冲区，核对单帧与 1、2、3、64、128 帧连续运行的输出、在途缓冲保护和解码异常排空。另检查双工作区切换及参数摘要不匹配的拒绝路径。第二项使用合成图与合成查找表，对照灰度 BMP 的直接打包和 PNG 的回退路径。两项均不评估模型精度或板端耗时。

## 在板端编译

PYNQ-Z1 环境采用 ARMv7 hard-float Linux、Python 3.10、PYNQ、pyxrt、NumPy、Pillow 和 GCC。从 V20 目录进入驱动目录编译。

```sh
cd driver
gcc -O3 -std=c11 -fPIC -shared -mcpu=cortex-a9 -mfpu=neon -mfloat-abi=hard input_layout.c bmp_preprocess.c -o transfer.so
python3 -B build_prep.py --pynq
```

## 调用约定

调用方独占开发板、装载并核对配套 BIT、HWH 及寄存器映射。控制窗口为 0x40000000 起的 4096 字节，硬件标识为 0x00200113。驱动不管理位流切换和跨进程锁。

自行准备与硬件 ROM、训练模型相匹配的资源。模型目录中需有 parameters.bin 和 model.json。元数据字段包括 arena_bytes（8388608）、image（0）、output（0x41000）、parameters（0x42000）、features（0x300000）、params_sha256 和 stats。地址偏移在 JSON 中用十进制整数。stats 内的 constant_bytes、ddr_read、ddr_write 均以字节计。pixel_lut 是形状为 (3, 256) 的 NumPy int8 查找表。上述模型文件及查找表不随源代码发布。

额外字段包括 hw_id（字符串 0x00200113）、parameter_order（pw_coefficients_first_v1_pacb）、program_sha256 和 stats.packets（387）。调用者从可信构建清单独立提供两项小写十六进制摘要。驱动比对元数据，重新计算参数文件的 SHA-256。程序摘要由调用方核对硬件配套清单，驱动不会从 FPGA 读出整份 ROM。

```python
from engine20 import Engine20

# 调用方已持有独占访问权，mmio 对应经过核验的控制窗口。
dev = Engine20(model_dir, mmio, pixel_lut=pixel_lut, direct=True, dual=True,
               program_sha256=program_sha256, params_sha256=params_sha256)
try:
    scores, stats = dev.predict(encoded_image)
    results, seconds = dev.resident_dual(encoded_batch)
finally:
    dev.close()
```

- 单帧传入编码图片的 bytes 或 io.BytesIO。stats 中 elapsed_ms 是从预处理至结果读回的单帧耗时。
- 连续模式要求 direct=True 和 1 至 128 张编码图片组成的列表。resident 使用暂存区，resident_dual 则要求 dual=True，交替准备两个工作区。吞吐量为 len(results) / seconds，每帧响应看该项统计中的 latency_ms。
- 超时或 close() 失败时保留进程、位流和缓冲区，确认空闲后重试关闭。构造期间分配后失败，可通过异常对象的 engine20 属性取回实例。只有成功关闭后才能恢复原位流。

## 性能验证接口

[run20.evaluate](run20.py) 接收新建的驱动实例、图片来源 z、由 (元数据字典, 19 项 INT32 参考分数) 构成的 images 列表、抽取索引 selected、空输出目录 Path、频率 MHz、模式、种子及关键字 read_image。元数据需有 path、source_path、label 和 class_name。read_image(z, row) 返回编码图片的 BytesIO。至少提供两张预热图片。stream 模式使用 direct=True 和 dual=True。请在独占环境中运行，关闭驱动并核验恢复原位流后，将实际 direct 与 restored 状态和返回值一起写入 summary.json，使用 [audit_dual.py](audit_dual.py) 核对流式记录。测试输出可能含图片标识和分数，请仅保存在本地。
