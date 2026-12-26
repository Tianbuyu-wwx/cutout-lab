# 回归测试

## 不依赖用户数据的自动化检查

使用 64 位 Windows 与 Python 3.12 或 3.13。在独立环境中执行以下命令。自动化测试不需要真实截图和 ONNX 权重。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -v
```

[Windows CI](https://github.com/Tianbuyu-wwx/cutout-lab/actions/workflows/regression.yml) 在推送到 main 和提交拉取请求时运行上述测试，并试编译启动器。CI 不收集真实图片，也不发布含模型的二进制包。

## 本地专项验收

| 范围 | 本次验证内容 |
| --- | --- |
| 自动测试 | 抠图、软边和孔洞保护、输入去重、显存调度、OCR 合并、校对版本与精修坐标 |
| 实图边缘 | BEN2 在 18 个本地用例上运行，复读输出并核对蒙版、边缘指标和缩放结果 |
| 七种推理路径 | 同一张万象馆样本上运行三个独立模型、三种融合和 CPU 半自动，检查 512 × 512 RGBA 输出和透明通道范围 |
| 界面 | 深浅色、三栏与缩略图、五档缩略图、默认 512、精修放大、1:1 预览、快捷键和保存冲突 |
| 便携版 | 解压当前 512 版，实测安装、体检、修复、启动和移动后重启。使用 WebView2 测试混合拖放，在连接同一服务的 Edge 中检查编辑、确认、复制、重跑、导出与导回 |

实图测试覆盖功能路径，不能据此推算对所有截图的精度。测试机以外的 Windows 版本、显卡驱动和多显示器配置需单独验证。源码与便携版的完整构建条件见 [打包规范](../打包规范.md)。

## 自备图片复测

`tests/fixtures/edge_samples.json` 记录样本 ID 和相对路径。对应素材不随源码分发。如有相应的本地测试集和模型，可将下面的路径换成自己的目录。

```powershell
.\.venv\Scripts\python.exe tests\run_edge_samples.py --archive-root ".\local-fixtures" --output ".\audit\edge-check"
.\.venv\Scripts\python.exe tests\verify_edge_optimizations.py ".\audit\edge-check" ".\audit\edge-verify"
```

请在深色和浅色背景下分别检查透明成品，特别留意蓝色鱼鳍、昆虫翅斑和虾类触须。测试指标不能代替逐张审核。
