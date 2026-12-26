# 模型获取与校验

运行环境使用 ONNX Runtime。Git 源码树不包含权重，Windows 便携发行包内置三份权重，附有[来源和上游许可](licenses/SOURCES.md)。获取和使用前请阅读各项目的模型卡及相应条款。仓库的 [LICENSE](../LICENSE) 不授予第三方权重的使用或分发权。

| 本地文件 | 对应上游文件 | 字节数 |
| --- | --- | ---: |
| `models/ben2.onnx` | [PramaLLC / BEN2_Base.onnx](https://huggingface.co/PramaLLC/BEN2/blob/e48a20765fb421d19dcdb0bf3cc61e802ca5ec8f/BEN2_Base.onnx) | 222,932,053 |
| `models/birefnet_lite_fp16.onnx` | [onnx-community / BiRefNet_lite-ONNX / model_fp16.onnx](https://huggingface.co/onnx-community/BiRefNet_lite-ONNX/blob/de15b22ba131738a16dff04aab8bdf8dc32e3ac1/onnx/model_fp16.onnx) | 114,538,221 |
| `models/u2netp.onnx` | [rembg 的 v0.0.0 权重发布页](https://github.com/danielgatis/rembg/releases/tag/v0.0.0) 中的 [u2netp.onnx](https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2netp.onnx) | 4,574,861 |

相关项目包括 [BEN2](https://huggingface.co/PramaLLC/BEN2)、[BiRefNet](https://github.com/ZhengPeng7/BiRefNet)、[U²-Net](https://github.com/xuebinqin/U-2-Net)、[RapidOCR](https://github.com/RapidAI/RapidOCR) 和 [ONNX Runtime](https://github.com/microsoft/onnxruntime)。OCR 组件随 Python 依赖安装，与三个抠图模型分别管理。

## 准备权重

在项目根目录运行。脚本只使用 Python 标准库，下载到临时目录，SHA-256 校验成功后才放入模型目录。已有文件会先校验，脚本不会主动覆盖不匹配的文件。

```powershell
py -3.12 tools\fetch_models.py
py -3.12 tools\fetch_models.py --check
```

网络不稳定时，可以使用浏览器打开表中的上游页面手动下载，按左列名称保存。也可以将已有完整便携包的 `app/models/` 中的三个权重文件复制到源码目录的 `models/`，随后只运行 `--check`。需要单独重试时加 `--only ben2`、`--only lite` 或 `--only u2`。按住 Shift 双击 `CutoutLab.exe`，选择「体检」可校验全部三个文件。详细步骤见[维护与故障排查](使用手册.md#维护与故障排查)。

## 参考 SHA-256

| 模型 | SHA-256 |
| --- | --- |
| BEN2 | `22cea62108ff53b7ccc20f7a008bf30494228d84b1687f29ecbe76936a998101` |
| BiRefNet Lite | `d39b897ceb16ae654c1731f3dba0cf9b368d9cae74b5a57459b455cc8bfec402` |
| U²-NetP | `309c8469258dda742793dce0ebea8e6dd393174f89934733ecc8b14c76f4ddd8` |

校验失败时先检查下载是否完整，确认没有把网页或 Git LFS 指针保存为模型。请保留原文件，核实来源和版本后再手动移走不匹配的文件。
