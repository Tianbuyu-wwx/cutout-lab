# 反馈与协作

请先查看 [已有反馈](https://github.com/Tianbuyu-wwx/cutout-lab/issues)。功能建议请描述你正在完成的任务、当前需要几步以及希望省去哪一步。

## 报告问题

1. 提供提交号、Windows 版本、Python 版本或便携版名称。
2. 说明截图版式、输入像素尺寸、模型、输出尺寸和 CPU 或 DirectML。界面问题请附窗口大小与系统缩放比例。
3. 写出最短复现步骤、预期结果和实际结果。请先按 [隐私说明](SECURITY.md) 检查附件。不要上传原始游戏截图或含路径的成果包。

## 共同开发与署名

感谢 [qqddcc](https://github.com/qqddcc) 参与 Cutout Lab。共同完成的修改可以在提交说明末尾使用 [GitHub 联合署名](https://docs.github.com/en/pull-requests/committing-changes-to-your-project/creating-and-editing-commits/creating-a-commit-with-multiple-authors)。署名前请确认参与者的 GitHub 用户名和关联邮箱。需要保护邮箱隐私时，使用 GitHub 提供的 noreply 地址。

## 回归检查

取得相应授权后，按[测试说明](docs/testing.md)准备环境，在项目根目录运行下列命令。自动化测试使用本地临时目录和构造样本，无需下载抠图权重。

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -v
```

更改图像处理时，请同时验证透明边缘、真实空洞、相邻文字、已有透明通道和默认 512 输出。调整导入时要比较队列与实际处理集合，并检查不同目录中的同名图片。调整启动器时，请重建 `CutoutLab.exe`，检查双击启动和 Shift 双击维护菜单。便携包另按 [验收清单](docs/打包规范.md) 测试。

仓库公开供查看，权利人保留所有权利。提交代码前请先联系维护者确认授权范围。
