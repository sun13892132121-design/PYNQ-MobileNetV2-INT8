# KV260 智能相机

USB 摄像头接入 KV260，板端程序采集画面并调用推理后端。浏览器显示原图、分类或检测结果、处理耗时和历史记录。

| 源码 | 功能 |
| --- | --- |
| [capture.py](capture.py) | 枚举 Linux UVC 设备，读取相机、图片和视频 |
| [camera_runtime.py](camera_runtime.py) | 管理任务、帧队列和模型生命周期 |
| [history.py](history.py) | 保存复核记录，导出 CSV 和留样 |
| [server.py](server.py) | 提供本机网页和任务接口，保留访问认证 |
| [web](web/) | 实时检测与历史记录界面 |

## 相机接入

以影石 Ace Pro 2 为例，用 USB 数据线连接 KV260，选择 Webcam 模式。在已部署的控制台选择「相机」，点击「刷新设备」，选中 UVC 设备和模型，再点击「开始推理」。卷材分类输出整图类别，目标检测模型才输出位置框。

## 验证与依赖

安装 Pillow 后，在本目录运行 `python -B tests/batch_checks.py`。该测试使用合成图片和测试后端，检查顺序、资源释放和原图保存，不调用 FPGA。

公开版直接调用部署方提供的 `07_DPU_Deploy/vision_backend.py`，通过 `available()` 获取模型列表，通过 `make(model_id)` 创建模型。接口样例可参考 [批量测试](tests/batch_checks.py)。实际运行还需要相机采集依赖、授权启动环境、推理后端和对应模型。未附带研究模型扩展、设备配置、凭据及检测数据。
