# 抠图模型来源与许可

下表的文件名相对于程序数据目录。便携版使用 `app/`，源码版使用项目根目录。三个 ONNX 文件均沿用上游发布的内容，下载后按本地命名保存。权重和转换工具各自适用上游许可。

| 本地文件 | 下载来源 | 上游许可原文 |
| --- | --- | --- |
| `models/ben2.onnx` | [PramaLLC / BEN2 / BEN2_Base.onnx](https://huggingface.co/PramaLLC/BEN2/blob/e48a20765fb421d19dcdb0bf3cc61e802ca5ec8f/BEN2_Base.onnx) | [MIT · Prama LLC](BEN2.txt) |
| `models/birefnet_lite_fp16.onnx` | [onnx-community / BiRefNet_lite-ONNX / model_fp16.onnx](https://huggingface.co/onnx-community/BiRefNet_lite-ONNX/blob/de15b22ba131738a16dff04aab8bdf8dc32e3ac1/onnx/model_fp16.onnx)，源自 [ZhengPeng7 / BiRefNet_lite](https://huggingface.co/ZhengPeng7/BiRefNet_lite) | [MIT · ZhengPeng](BiRefNet.txt) |
| `models/u2netp.onnx` | [rembg v0.0.0 的 u2netp.onnx](https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2netp.onnx)，源自 [Xuebin Qin 等人的 U²-Net](https://github.com/xuebinqin/U-2-Net) | [Apache 2.0 · U²-Net](U2Net.txt) |

[U²-Net 作者说明](https://github.com/xuebinqin/U-2-Net/issues/208)确认，该项目发布的模型与代码使用同一许可证，训练数据集有独立条款。[rembg 项目](https://github.com/danielgatis/rembg#models)提供 ONNX 发布文件，项目自身的 [MIT 许可证](rembg.txt) 与模型的授权范围分开。

## 许可证原文来源

- [BEN2](https://raw.githubusercontent.com/PramaLLC/BEN2/main/LICENSE)
- [BiRefNet](https://raw.githubusercontent.com/ZhengPeng7/BiRefNet/main/LICENSE)
- [U²-Net](https://raw.githubusercontent.com/xuebinqin/U-2-Net/master/LICENSE)
- [rembg](https://raw.githubusercontent.com/danielgatis/rembg/main/LICENSE.txt)

## 运行时组件

Python 及依赖的许可和声明位于便携包的 app/runtime 下。Python 许可见 python/LICENSE.txt。ONNX Runtime 的 LICENSE 和 ThirdPartyNotices.txt 位于 venv/Lib/site-packages/onnxruntime 下。

[RapidOCR](https://github.com/RapidAI/RapidOCR)、[FlatBuffers](https://github.com/google/flatbuffers) 和 [Tokenizers](https://github.com/huggingface/tokenizers) 的包元数据标注 Apache License 2.0，许可全文见 [Apache 2.0](U2Net.txt)。[proxy_tools](https://github.com/jtushman/proxy_tools) 的包元数据标注 MIT，源码文件头标注 BSD，原始署名和声明随程序保留。
