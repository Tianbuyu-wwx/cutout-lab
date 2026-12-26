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
