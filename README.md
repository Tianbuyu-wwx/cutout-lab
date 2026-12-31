# Cutout Lab

**从截图或录屏整理图鉴，核对文字、制作透明图标，导出本机成果包。**

[![Windows regression](https://github.com/Tianbuyu-wwx/cutout-lab/actions/workflows/regression.yml/badge.svg)](https://github.com/Tianbuyu-wwx/cutout-lab/actions/workflows/regression.yml)
![Windows x64](https://img.shields.io/badge/Windows-x64-1769aa)
![Python 3.12–3.13](https://img.shields.io/badge/Python-3.12%E2%80%933.13-086b60)
![Public source](https://img.shields.io/badge/rights-all%20rights%20reserved-525960)

批量拖入截图后，Cutout Lab 在本机识别版式、抠出主体、读取图鉴文字。你可以逐条确认，随时复制已核对的内容，最后导出带透明 PNG 和结构化数据的成果包。软件不会自动向 Wiki 提交内容。

**[v2.0.3](https://github.com/Tianbuyu-wwx/cutout-lab/releases/tag/v2.0.3)** 按 **Alt + H** 打开[操作历史](docs/使用手册.md#改错与恢复)，可以直接对照蒙版修改前后的图标，预览并回退最近的项目修改、工作流或偏好。

**[v2.0.2](https://github.com/Tianbuyu-wwx/cutout-lab/releases/tag/v2.0.2)** [录屏分析可以跨次继续](docs/使用手册.md#录屏分组与进度)。点「停止」后保存暂停进度，下次打开原录屏和进度文件即可续扫。万象馆模式增加快速翻过的基础页复查，疑似通知只显示回看入口。

**[v2.0.1](https://github.com/Tianbuyu-wwx/cutout-lab/releases/tag/v2.0.1)** 在「素材库 → 批量检索」中，部分漏字或色差较大的万象馆图标会再核对原图。点开建议可看到逐字读数和核对依据。共图、近名冲突或证据不足时仍须人工判断。

**[v2.0.0](https://github.com/Tianbuyu-wwx/cutout-lab/releases/tag/v2.0.0)** 导入和校对页都可以按 **Ctrl + K** 打开[工作台](docs/使用手册.md#工作台)。从上次的草稿继续，按批排队，对照原图和成品，核对确认数量和交付记录。

- 单批直接拖图开始。多批可逐批点「加入后台队列」，最后点「开始队列」。结果分开保存，载入前不会替换当前校对内容。
- 需要核对的复读、补字和模板名称可集中查看。身份匹配仍需独立证据。并排放大支持同步拖动。
- 可从操作历史撤销最近的校对或确认。保留重要原图，移除队列项前导出工作包。

**[v1.17.0](https://github.com/Tianbuyu-wwx/cutout-lab/releases/tag/v1.17.0)** 首页新增[工作流与模板](docs/使用手册.md#工作流与模板)。选一张截图画框，换图检查位置，按需读取文字，确认后批量准备主体。不同游戏可分别保存常用设置。

**[v1.15.0](https://github.com/Tianbuyu-wwx/cutout-lab/releases/tag/v1.15.0)** 项目库的[图鉴完整度](docs/使用手册.md#图鉴完整度)可按编号、地区和版本查缺项。点卡片查看跨批补齐来源，确认前可逐项对照，保存后能撤销。

**[v1.14.0](https://github.com/Tianbuyu-wwx/cutout-lab/releases/tag/v1.14.0)** 可在名称来源里查看预填依据。[本机偏好](docs/使用手册.md#本机偏好)可记住模型、笔刷和导出规格，分游戏管理，支持回退。

**[v1.13.0](https://github.com/Tianbuyu-wwx/cutout-lab/releases/tag/v1.13.0)** 校对页的[蒙版笔](docs/使用手册.md#图标检查与返修)能标出图标疑点，预览返修方案。放大第一处变化、并排看完整图标，确定后保存为新版本。

**[v1.12.0](https://github.com/Tianbuyu-wwx/cutout-lab/releases/tag/v1.12.0)** [录屏选帧](docs/使用手册.md#录屏分组与进度)可按相邻标题归组，优先回看遮挡和疑似缺页。画面不理想可以换帧。停止后可续扫，关闭前可保存选帧进度。

**[v1.11.0](https://github.com/Tianbuyu-wwx/cutout-lab/releases/tag/v1.11.0)** 处理完一批截图，打开[审核中心](docs/使用手册.md#审核中心)。可以直接核名、查看科普末行或并排检查图标和蒙版。引导审核按条目去重，之后能继续上次的位置。

**[v1.10.11](https://github.com/Tianbuyu-wwx/cutout-lab/releases/tag/v1.10.11)** [集中核名](docs/使用手册.md#集中核名)时，对照原图后点候选旁的「采用并继续」，就能保存这一条名称并看下一条。点名称本身仍可先编辑。选错时可在窗口内撤销上次保存，条目仍需单独确认。

**[v1.10.10](https://github.com/Tianbuyu-wwx/cutout-lab/releases/tag/v1.10.10)** 批量整理万象馆时，可在「加速文字识别」下试用[双路识别](docs/使用手册.md#双路识别图鉴文字)。两张图可同时读字，成品仍按原顺序保存。额外占用内存，默认关闭。以前导入过收藏页的批次可用[旧版误填检查](docs/使用手册.md#检查旧版疑似误填)。

**[v1.10.7](https://github.com/Tianbuyu-wwx/cutout-lab/releases/tag/v1.10.7)** [万象馆录屏](docs/使用手册.md#万象馆动态录屏)可以一次勾选全部可选帧。排除含私人内容的画面后，点「分批加入」，中途停止后可继续。疑似通知仍需手动回看。

**[v1.10.6](https://github.com/Tianbuyu-wwx/cutout-lab/releases/tag/v1.10.6)** 批量处理时自动减少[文字检测前的重复计算](docs/使用手册.md#文字检测的像素换算)。无需多勾选一项，也不增加线程。可在「校对工具 → 本批处理用时」查看实际使用情况。

**[v1.10.5](https://github.com/Tianbuyu-wwx/cutout-lab/releases/tag/v1.10.5)** 在「校对工具 → [集中核名](docs/使用手册.md#集中核名)」逐条对照万象馆原图，点选缺字或复读候选，保存名称后继续下一条。保留原始读数，条目仍需你确认。

**[v1.10.4](https://github.com/Tianbuyu-wwx/cutout-lab/releases/tag/v1.10.4)** 勾选[加速文字识别](docs/使用手册.md#电脑空闲时加速文字识别)即可预看线程上限和缓冲复用条件。想知道同一批图为什么有时慢，打开「校对工具 → 本批处理用时」，查看实际抠图设备和内存变化对预取的影响。

**[v1.10.3](https://github.com/Tianbuyu-wwx/cutout-lab/releases/tag/v1.10.3)** 在校对窗口打开「素材库 → 批量检索」，可[按需补库](docs/使用手册.md#按需补库)。先从另一批截图筛选待核标题，再看需要补充的同名 PNG。逐张核准后自动重新检索，是否绑定仍由你决定。

**[v1.10.2](https://github.com/Tianbuyu-wwx/cutout-lab/releases/tag/v1.10.2)** 在[本地素材库](docs/使用手册.md#建立本地素材库)点「按原图读标题」，可直接核对未改名的万象馆原图。给同一物品补充姿态时，选好 PNG 文件夹，点「对照同名样图」，并排看图后逐张勾选。校对名称时可点字位放大原图。

**[v1.10.1](https://github.com/Tianbuyu-wwx/cutout-lab/releases/tag/v1.10.1)** 新处理的万象科普截图会检查底部是否还有半行字。遇到「核对末行」，可直接看原图补字或补拍。多张截图有重复段时，在[按页拼接与补读](docs/使用手册.md#调整科普页序与补页)里点「逐行对照滚动页」，对照原图选择读数，再写入草稿。

**[v1.10.0](https://github.com/Tianbuyu-wwx/cutout-lab/releases/tag/v1.10.0)** 可在首页新建[游戏空间](docs/使用手册.md#游戏空间)，各自保存素材库和校对进度。遇到图鉴里的动态模型，可在[录屏选帧](docs/使用手册.md#录屏选帧)勾选「万象馆图鉴」，连续查找基础与科普页。支持回看、排除、分组加入待处理。

**[v1.9.4](https://github.com/Tianbuyu-wwx/cutout-lab/releases/tag/v1.9.4)** 可在「校对工具」试用[离线协作](docs/使用手册.md#离线协作)。两人从同一份工作包出发，对照改动，一次勾选无冲突项。冲突和身份信息逐项决定，接收后需重新确认。可按次撤回，保留后续修订。

**[v1.9.3](https://github.com/Tianbuyu-wwx/cutout-lab/releases/tag/v1.9.3)** 在[复制面板](docs/使用手册.md#复制面板与字段顺序)拖动排序，或粘贴字段名预览顺序。可连续复制文字，已复制的字段会自动跳过。下载 PNG 前重新核对批次、成品和人工确认状态。

v1.9.2 修正[校准识别区](docs/使用手册.md#校准识别区)在高清截图上的偏移。拖框后可输入原图像素微调，换图检查同一版式，也可以预览上一版再恢复。自定义框写进本地副本，保留原模板。

从[网格截图](docs/使用手册.md#网格切图)一次选出多个物品。只需框出左上、右下两个完整格，再从原图点选需要的格子。支持按住 Shift 连选，默认不选。多规格导出保留极淡外沿，并显示实际占比。也可用[录屏选帧](docs/使用手册.md#录屏选帧)或试用 [CPU 抠图加速](docs/使用手册.md#cpu-抠图加速)。另见[按内容找回原图](docs/使用手册.md#找回原图)、[输入规则](docs/使用手册.md#导入与处理)、[科普补页](docs/使用手册.md#调整科普页序与补页)和[本地素材库](docs/使用手册.md#建立本地素材库)。[历史版本](https://github.com/Tianbuyu-wwx/cutout-lab/releases)可按版本号查找。

**[下载 Windows x64 便携 EXE](https://github.com/Tianbuyu-wwx/cutout-lab/releases/latest/download/CutoutLab-Windows-x64.exe)** · [完整 ZIP](https://github.com/Tianbuyu-wwx/cutout-lab/releases/latest/download/CutoutLab-Windows-x64.zip) · [发布说明和校验值](https://github.com/Tianbuyu-wwx/cutout-lab/releases/latest)

[便携版启动](#便携版启动) · [源码运行](#从源码运行) · [模型来源](docs/models.md) · [使用手册](docs/使用手册.md) · [回归测试](docs/testing.md) · [反馈问题](https://github.com/Tianbuyu-wwx/cutout-lab/issues/new/choose)

![Cutout Lab 缩略图工作台，左侧为鱼类、昆虫和海岸生物的抠图成品，右侧为蓝斑条尾的校对信息](docs/assets/workbench.png)

*缩略图校对界面实拍。左侧展示从《星布谷地》图鉴截图中抠出的 12 个图标，右侧可核对所选条目的名称、学名和出没地。*

## 处理一批截图

| 步骤 | 可以做什么 |
| --- | --- |
| 导入 | 同时拖入文件和文件夹，自动跳过重复路径。不同目录下的同名图片会分开处理。 |
| 处理 | 默认使用 BEN2，输出 **512 × 512 透明 PNG**。可选 256 或 1024，也可只分类与识别文字。 |
| 校对 | 三栏查看原图、成品、蒙版与字段，或切换到整批缩略图，集中查看疑点和缺页。 |
| 精修 | 滚轮在指针处放大到 8 倍，标记保留和剔除区域。透明预览单独显示，支持深浅底色与 1:1 检查。 |
| 素材库 | 导入透明图或旧工作包，按图核准。可手动查相似图、排除候选或对勾选的图片统一命名。查询不会自动改字、绑定或入库。 |
| 交付 | 「工作包」保留整批进度和未确认项。「导出交付」只输出手选并已核的图标或 Wiki 资料，支持 Excel 和 JSON。 |

万象馆截图中，背景平稳时会利用原图颜色校正轮廓附近的透明度。建议优先使用未经二次压缩的原图，尤其是鱼鳍、触须和翅膀等细节较多的图鉴。放大预览不会改变输出尺寸。

## 便携版启动

在 64 位 Windows 上选择一种下载方式即可。源码下载供开发使用，编译好的程序在 [Releases](https://github.com/Tianbuyu-wwx/cutout-lab/releases) 中。

1. 双击下载的 CutoutLab-Windows-x64.exe，首次运行会在旁边创建带版本号的文件夹并启动。也可下载 ZIP 并完整解压到可写目录。文件夹中可见 `CutoutLab.exe`、`先看我.txt` 和 `app` 文件夹。
2. 以后双击文件夹内的 **CutoutLab.exe**。包内已有 Python、依赖和模型，桌面窗口需要系统的 [Microsoft Edge WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/)。
3. 升级前导出成果包，保留原始截图。把新版解压到新目录，从首页「打开成果包」恢复工作。详见[旧版数据迁移](docs/使用手册.md#旧版数据迁移)。

移动时先退出软件，连同 `app` 一起移动整个目录。按住 **Shift** 双击 `CutoutLab.exe` 可打开[维护菜单](docs/使用手册.md#维护与故障排查)。

## 从源码运行

GitHub 的源码 ZIP 不包含 EXE、便携 Python、ONNX 权重或游戏数据。请在 64 位 Windows 可写目录准备标准版 CPython 3.12 或 3.13、系统的 .NET Framework 64 位 C# 编译器和 WebView2 运行时。以下示例使用 Python 3.12 和 PowerShell。

先阅读[模型来源及使用条款](docs/models.md)。首次安装依赖和下载权重需要联网。已有模型时，将三个权重文件放入 `models\`，把下载命令换成 `py -3.12 tools\fetch_models.py --check` 即可离线校验权重。

```powershell
git clone https://github.com/Tianbuyu-wwx/cutout-lab.git
cd cutout-lab
py -3.12 packaging\build.py
py -3.12 tools\fetch_models.py
.\CutoutLab.exe --install
```

编译启动器无需预装 Pillow。若没有 Python 启动器，可用本机 64 位 Python 的完整路径替代 `py -3.12`。源码版安装会创建项目专用的 `.venv`，安装依赖并检查模型。等安装完成后，双击项目根目录的 **CutoutLab.exe**。之后无需重复构建和安装，更新启动器代码时重新编译即可。

### 命令行批处理

```powershell
.\.venv\Scripts\python.exe -B -X utf8 pipeline.py ".\screenshots" --model single_ben2 --size 512
```

把示例路径换成截图文件夹。全部为万象馆图鉴时可加 `--layout museum`，需要纯 CPU 推理时加 `--cpu`，中断后可用相同参数加 `--resume`。运行 `pipeline.py --help` 查看全部选项。

| 选择 | 命令行 | 适用场景 |
| --- | --- | --- |
| BEN2 | `single_ben2` | 日常批处理的默认选项 |
| BiRefNet Lite | `single_lite` | 复查难分离的边缘和透明区域 |
| U²-NetP | `single_u2` | 快速生成轮廓，检查主体位置 |
| 三模型融合 | `fuse_smart`、`fuse_vote`、`fuse_union` | 对同一张图比较补边、投票和并集。并集可能带回更多背景。 |
| 低负载半自动 | `assist_cpu` | 用 CPU 生成草稿，再手动核对与标记 |
| 手动模式 | `--mode manual` | 先分类和 OCR，再进入精修 |

## 常见问题

**为什么没有独显也能运行？** 自动模式检查 DirectML 设备和显存余量，资源不足时可回退到 CPU。不同设备上的处理时间会有差异。

**为什么导入成果包后找不到原图？** 成果包保存清单和图标，原截图需单独保留。打开成果包后在原图区域选「从文件夹找回原图」。只匹配文件内容一致的截图，旧包缺少摘要时需要重新处理。分享成果包前检查文件路径和识别内容，详见 [隐私说明](SECURITY.md)。

**怎样排查启动失败？** 按住 Shift 双击 `CutoutLab.exe`，选「体检」。检查报告中的 Python 环境、WebView2 和模型校验结果，按提示选择「修复」。便携版报告存入 `app/out/reports/`，源码版存入 `out/reports/`。

## 开发与验证

| 路径 | 内容 |
| --- | --- |
| `gui/` | Windows 桌面入口、本地服务、校对界面与后台任务 |
| `src/` | 分割模型、边缘处理、设备检测与显存调度 |
| `pipeline.py`、`src/ocr_*.py`、`templates/` | 批处理、OCR 解析与截图模板 |
| `src/library*.py`、`src/image_features.py`、`src/delivery.py` | 本地图库、证据检查和交付文件 |
| `src/dataset.py`、`src/proofdata.py`、`src/review.py` | 成果包、原图回查、字段修订与确认记录 |
| `tools/` | 模型获取与校验、EXE 调用的安装和维护逻辑 |
| `tests/`、`packaging/` | 自动测试、边缘验证脚本与 Windows 启动器构建 |
| `out/wiki_data/` | 本机生成的图标和清单，不纳入 Git |

[测试方法与覆盖范围](docs/testing.md) · [打包规范](docs/打包规范.md) · [更新说明](docs/更新说明.md) · [反馈与协作](CONTRIBUTING.md)

## 软件贡献者

| GitHub 用户 | 项目角色 |
| --- | --- |
| [Tianbuyu-wwx](https://github.com/Tianbuyu-wwx) | 项目维护者 |
| [qqddcc](https://github.com/qqddcc) | 软件贡献者 |

在导入页或校对页打开「设置」，可查看软件贡献者署名。

## 权利声明

本仓库经权利人授权公开展示源码，**保留所有权利**。公开可见不代表授予开源许可。复制、修改、再分发及其他用途请先阅读 [LICENSE](LICENSE)。第三方依赖、权重和游戏素材分别受各自权利条款约束。此工具为非官方项目。
