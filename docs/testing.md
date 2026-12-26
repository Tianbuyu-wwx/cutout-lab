# 回归测试

## 不依赖用户数据的自动化检查

使用 64 位 Windows 与 Python 3.12 或 3.13。在独立环境中执行以下命令。自动化测试不需要真实截图和 ONNX 权重。

```powershell
py -3.12 packaging\build.py
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -v
```

[Windows CI](https://github.com/Tianbuyu-wwx/cutout-lab/actions/workflows/regression.yml) 在推送到 main 和提交拉取请求时先构建启动器，再运行测试。未生成 EXE 时，本地测试会跳过需要启动器的用例。CI 不收集真实图片，也不发布含模型的二进制包。

## v1.8.0 游戏版本快照与更新包

运行 tests/test_versions.py，覆盖重复版本、变体、来源与换序、同像素重编码、覆盖不全、跨版本冲突、部分更新保留未选项、隐私字段拒绝、全量与增量等价、错基线、损坏资产、事务回滚、重复导入和回退。集成测试还检查导入票据绑定当前修订且只能用一次。

从实包对临时项目冻结两次，比较新旧正式图状态，导出两类包并打开清单。重复导入后切回旧快照，备份并恢复为副本，核对工作区确认状态未变。另用两台独立环境和真实游戏版本验证时应单列结果。

## v1.7.0 素材整理与 Wiki 交付

覆盖名单空行与重复行、改名冲突、事务失败、撤销、分组代表、单项占比、多规格包清单、隐私与回执。包内 Edge 通过隔离剪贴板核对连续复制、跳过、配对和导出。真实 Wiki 表单仍需按类别人工校准，本工具没有网站提交权限。

## v1.6.1 主副页尺寸冲突复核

用同一批原件逐页重算，按来源标识校对合并前后的分母。另跑旧包冻结回放。对只有尺寸分歧的双页逐张撤掉标题或篡改编号、类别、摘要、版本，确认主副图不能互相弥补错误。检查手工选用当前尺寸后才可交付。

## v1.6.0 采集会话与按需副图

运行 `test_capture_sessions.py`、`test_projects.py` 和 `test_recovery.py`。目录用临时图片，窗口用模拟坐标、遮挡和焦点变化，断点测试在独立子进程注入退出，使用固定识别与模型输出，实际写图、合页和提交。测试不读取用户当前屏幕。人工另测混合缩放、遮挡与游戏帧时间。计时应分开完整墙钟、阶段累计和按需补算。禁止将静态回放时间视作游戏内响应时间。

## v1.5.0 本机项目库与跨批对照

运行 `python -m unittest discover -s tests -p test_projects.py`。检查并发归档、跨项目同名隔离、版本与变体、明确留空、可见像素相同但编码不同、拆分撤销和损坏恢复。项目验收在临时目录进行，核对归档前后的工作包与工作区索引字节一致。

## v1.4.0 局部蒙版与透明度画笔

运行 `python -m unittest discover -s tests -p test_mask_edit.py`。核对绘制、硬度与强度、颜色修正不改透明度、原图坐标、矩形外像素不变、重做和确认失效。模拟索引写入失败及过期版本时，原索引和图标必须可用。七种模式乘三种尺寸应分开比较模型原始输出、后处理和成品，像素回归不能替代免返修率。

## v1.3.0 字段原文与校对队列

运行 `python -m unittest discover -s tests -p test_field_review.py`，覆盖原图定位、重复文件名、原图被替换、未知页、长文与版本、冲突批次、草稿归属、迟到响应、词典隔离、抽查和撤销。实包另测局部重读、重启恢复、筛选外勾选和原始工作包再次导入。历史字段一致性不能代替人工标注的独立准确率。

## v1.2.2 检查样图和逐页核对

回归新增样图实际选取与代表姿态的区别、同图多归属、错误物品 ID、事务预演与撤销、过期关联、暗边定位和原图摘要不一致。交互检查从「检查样图」到「核对原图」，切换灰度增强，再收起并检查校对记录未变。使用同一历史批次回放，核对既有推荐逐项不变。

## v1.2.1 重复检索与逐项检查

本版源码 143 项通过，最终 EXE 解压后用包内环境跑了其中 47 项图库测试。历史 288 条的基础配置和补充标题配置分别正确推荐 106/150、115/150，已知错推、102 个库外误推和 36 个身份待核单一建议均为零。同机两版实包预热后各测三次，基础图库重复检索中位数从 8.62 秒降到 1.17 秒，补充标题从 8.20 秒降到 1.24 秒。新版从空缓存首次检索实测一次为 88.80 秒。数据来自同一批历史回放，不能推断新物种表现或整批抠图提速。

在 1000 × 680 窗口使用合成工作卡，固定起点为已筛选的两张相似图。依次打开两图并返回同一筛选，旧版需要 6 次操作，新版 3 次。每版自动复测三次。真人校对时长尚未测量。

请在两个版本中各用独立临时工作区导入相同工作包与参考库。用同一批原图、同一配置分别测试空缓存和已预热的检索。计时从请求开始到响应完整返回，每种配置至少三次取中位数。另记首次建库、整批抠图和人工操作耗时。移动或替换原图、更改图库、别名及修订后再查，确认旧结论不会沿用。批量结果用相同筛选依次打开两张图，返回列表检查位置、焦点和原始记录。

`tools/check_recognition.py` 是本地离线评分工具，只依赖标准库。冻结 JSON 清单的 `mode` 可用 `regression`、`blind` 或 `stress`。在 `cases` 列表中填写配置名 `panel`、记录标识 `id`、查询内容摘要 `query`、类别 `category`、真实物品标识 `item` 和分组 `group`。三个分组为 `known`、`outside`、`uncertain`。身份存疑的样本使用独立占位标识。

用模块的 `fingerprint(manifest)` 在采集预测前固定清单摘要。预测 JSON 的 `manifest` 填该摘要，`results` 每项包含相同的配置名、记录标识、查询摘要及最终 `status`。只有 `candidate` 填写首选物品标识 `winner`。手动近邻不算推荐。回归模式必须传入基线，缺行、重复、换查询、错误推荐或原先正确项退回均不通过。

```powershell
py -3.12 -X utf8 tools/check_recognition.py manifest.json current.json --baseline previous.json
```

独立盲测需另填参考物品到来源标识列表的映射 `references`、开发物品列表 `development_items`、开发来源列表 `development_sources` 和每项的来源列表 `sources`。每份盲测限一个配置，查询每件计一次。工具按申报标识查重，仍需人工确认真实来源、同源重编码、别名和标注独立性。示例见 `tests/test_recognition_check.py`。工具退出码 0 表示该组通过，1 表示验收未达标，2 表示输入无效。

## v1.2 原图和近名回归

用 test_library_evidence 检查原图缺失、同名文件、内容变更、名称与别名冲突、字数矛盾、同源样本和跨页冲突。使用真实旧包时，固定物品名单和原图路径，分别只导入透明图和另加独立标题。原版与新版逐物品核对，单列原版正确但新版退回的条目。

库外压力测试保留原图，分别替换为库内图标、删除文字、把记录名误写为同一旧名。近名测试把实际物品的全部参考移出，对存在一字之差的名称，改用近名物品的查询图标，模拟记录名与原图复读同时出错，保留实际字形。各条件分别统计，不能相加为独立样本。调试用旧批次回放不能代替新来源盲测。

## v1.1 素材库验收

完整测试包含 test_library、test_library_match 和 test_library_workflow。它们使用临时图库，覆盖备份回读、损坏回滚、共图与纯图拒识、批量确认、导回隔离和 Excel 字段。

在解压包用单独保留的实图回放。已知组每个物品使用不同来源的参考图和查询图。库外组整项排除所有姿态、别名与重复图，把不能确认身份的例子另列。分别记录推荐正确、推荐错误和暂缓数量，切勿把同图多次处理当成独立物品。

对每个物品计一次，试点目标为 100 个已知物品中至少 70 个正确建议，已知错误建议和 100 个库外物品的错误建议都为 0。未经独立验收的场景保留按需检索。还应分别验证跳过建议、重启、批量确认、导出和回读，核对名称、关联、合页结果和参考库均没有意外改动。

## 启动与维护回归

源码目录先按 [README](../README.md#从源码运行) 构建 EXE 并准备环境。便携版按[打包规范](打包规范.md#从交付包验收)解压后测试，务必从交付包运行。分别验证双击启动、Shift 双击维护菜单和 `--tools`。以下 PowerShell 命令会在等待每项维护完成后检查退出码，适用于已首次启动过的完整便携包。

```powershell
foreach ($mode in '--check', '--repair', '--install') {
    $process = Start-Process -FilePath .\CutoutLab.exe -ArgumentList $mode, '--quiet' -Wait -PassThru -WindowStyle Hidden
    if ($process.ExitCode -ne 0) { throw "$mode 失败，退出码 $($process.ExitCode)" }
}
```

核对 `app/out/reports/` 下的 `checkup-report.txt`、`repair-report.txt` 和 `install-report.txt`，确认报告时间及提醒内容。源码版对应 `out/reports/`。损坏配置、缺文件和旧版迁移场景请在独立测试副本中验证。

## v1.0.0 发行附件

在同一目录下载 [Windows 发行文件和 SHA256SUMS.txt](https://github.com/Tianbuyu-wwx/cutout-lab/releases/tag/v1.0.0)。选择 EXE 或 ZIP 即可。以下命令会核对当前目录中已下载的文件，任何摘要不一致都会停止检查。

```powershell
$checked = 0
foreach ($name in 'CutoutLab-Windows-x64.exe', 'CutoutLab-Windows-x64.zip') {
    if (Test-Path -LiteralPath $name -PathType Leaf) {
        $hash = (Get-FileHash -LiteralPath $name -Algorithm SHA256).Hash.ToLowerInvariant()
        if ((Get-Content -LiteralPath .\SHA256SUMS.txt) -notcontains "$hash  $name") {
            throw "$name 校验失败，请重新下载"
        }
        $checked++
        Write-Output "$name 校验通过"
    }
}
if (-not $checked) { throw '请将 EXE 或 ZIP 与 SHA256SUMS.txt 放在同一目录' }
```

本机直接运行自解压 EXE 后，核对了内嵌 ZIP 与解压文件。除首次启动时已重定位的 Python 配置外，所有条目逐文件摘要一致。再次执行解压检查后，已有的 9 个成果文件内容保持不变。导入和校对两处设置窗口均显示软件贡献者 qqddcc。

## EXE 版验收记录

以下结果来自 Windows 开发机上的独立测试目录。便携包包含 7,367 个文件，顶层只有一个桌面入口。解压后逐项核对了启动器、源码和静态资源。

| 范围 | 本次验证内容 |
| --- | --- |
| 自动测试 | 90 项通过，覆盖自解压及重复运行的数据保留、启动器参数、缺失便携环境、证据页备份、备份保留规则、通知设置、抠图、软边和孔洞保护、输入去重、显存调度、OCR 合并、校对版本与精修坐标 |
| 实图边缘 | BEN2 在 18 个本地用例上运行，复读输出并核对蒙版、边缘指标和缩放结果 |
| 七种推理路径 | 同一张万象馆样本上运行三个独立模型、三种融合和 CPU 半自动，检查 512 × 512 RGBA 输出和透明通道范围 |
| 界面 | 深浅色、三栏与缩略图、五档缩略图、默认 512、精修放大、1:1 预览、快捷键和保存冲突 |
| 便携版 | 实测离线安装、图形维护菜单、配置损坏时的备份与修复、跨目录启动和移动后重启。使用 WebView2 测试混合拖放，在连接同一服务的 Edge 中检查编辑、确认、复制、重跑、导出与导回 |
| 旧数据迁移 | 通过便携包内的导入接口重复打开上一版的两条测试成果，核对图标字节、字段、重名处理和覆盖前的备份。 |

复制操作使用隔离的页面剪贴板，未覆盖 Windows 系统剪贴板。维护菜单通过 `--tools` 打开，未模拟用户按住 Shift 双击。实图测试覆盖功能路径，不能据此推算对所有截图的精度。测试机以外的 Windows 版本、显卡驱动和多显示器配置需单独验证。源码与便携版的完整构建条件见 [打包规范](打包规范.md)。

## 自备图片复测

`tests/fixtures/edge_samples.json` 记录样本 ID 和相对路径。对应素材不随源码分发。如有相应的本地测试集和模型，可将下面的路径换成自己的目录。

```powershell
.\.venv\Scripts\python.exe tests\run_edge_samples.py --archive-root ".\local-fixtures" --output ".\audit\edge-check"
.\.venv\Scripts\python.exe tests\verify_edge_optimizations.py ".\audit\edge-check" ".\audit\edge-verify"
```

请在深色和浅色背景下分别检查透明成品，特别留意蓝色鱼鳍、昆虫翅斑和虾类触须。测试指标不能代替逐张审核。
