param(
    [ValidateSet('Check', 'Repair', 'Prepare', 'Install')][string]$Mode = 'Check',
    [switch]$Packaged,
    [string]$PythonExe
)

$ErrorActionPreference = 'Stop'
$Utf8 = [Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding = $Utf8
$Root = Split-Path -Parent $PSScriptRoot
$ModeLabel = @{ Check = '体检'; Repair = '修复'; Prepare = '启动'; Install = '安装' }[$Mode]
$Report = [Collections.Generic.List[string]]::new()
$script:Failures = 0
$script:Warnings = 0

function Write-Finding($Level, $Message) {
    if ($Level -eq '错误') { $script:Failures++ }
    if ($Level -eq '提醒') { $script:Warnings++ }
    $line = "[$Level] $Message"
    $Report.Add($line)
    Write-Host $line
}

function Test-File($RelativePath) {
    $path = Join-Path $Root $RelativePath
    if (-not [IO.File]::Exists($path)) {
        Write-Finding '错误' "缺少文件：$RelativePath"
        return $false
    }
    if ([IO.FileInfo]::new($path).Length -eq 0) {
        Write-Finding '错误' "文件为空：$RelativePath"
        return $false
    }
    return $true
}

function Write-TextAtomically($Path, $Content) {
    $temp = Join-Path ([IO.Path]::GetDirectoryName($Path)) ('.repair-' + [guid]::NewGuid().ToString('N'))
    try {
        [IO.File]::WriteAllText($temp, $Content, $Utf8)
        if ([IO.File]::Exists($Path)) { [IO.File]::Replace($temp, $Path, [NullString]::Value) }
        else { [IO.File]::Move($temp, $Path) }
    } finally {
        if ([IO.File]::Exists($temp)) { [IO.File]::Delete($temp) }
    }
}

function Get-Sha256($Path) {
    $stream = [IO.File]::OpenRead($Path)
    try {
        $sha = [Security.Cryptography.SHA256]::Create()
        try { return [BitConverter]::ToString($sha.ComputeHash($stream)).Replace('-', '') }
        finally { $sha.Dispose() }
    } finally { $stream.Dispose() }
}

function Get-UsablePython($Executable, [string[]]$LauncherArgs) {
    if (-not $Executable) { return }
    $probe = "import json, sys, sysconfig; print(json.dumps(sys.executable) if sys.version_info[:2] in ((3,12), (3,13)) and sysconfig.get_platform() == 'win-amd64' and not sysconfig.get_config_var('Py_GIL_DISABLED') else '')"
    $ErrorActionPreference = 'Continue'
    $lines = @(& $Executable @LauncherArgs -I -B -X utf8 -c $probe 2>$null)
    if ($LASTEXITCODE -eq 0 -and $lines.Count -and $lines[-1]) {
        try { return $lines[-1] | ConvertFrom-Json -ErrorAction Stop } catch { return }
    }
}

function Install-BasePython {
    $version = '3.13.17'
    $hash = '5DA012101BA2E17113A9A1CD901E9CE1441086F2B7ECB5DE06EC94163899A190'
    $installer = Join-Path ([IO.Path]::GetTempPath()) ('cutout-python-' + [guid]::NewGuid().ToString('N') + '.exe')
    $target = Join-Path $env:LOCALAPPDATA 'Programs/Python/Python313'
    Write-Finding '说明' "未找到可用的 64 位 Python，正在从 python.org 获取 Python $version。"
    try {
        Invoke-WebRequest -UseBasicParsing -Uri "https://www.python.org/ftp/python/$version/python-$version-amd64.exe" `
            -OutFile $installer -TimeoutSec 180
        if ((Get-Sha256 $installer) -ne $hash) { throw 'Python 安装程序校验失败，安装已停止。' }
        $arguments = @('/quiet', 'InstallAllUsers=0', 'PrependPath=0', 'Include_launcher=0', 'Include_test=0',
                       'Shortcuts=0', ('TargetDir="' + $target + '"'))
        $process = Start-Process -FilePath $installer -ArgumentList $arguments -Wait -PassThru -WindowStyle Hidden
        if ($process.ExitCode -ne 0) { throw "Python 安装程序退出码：$($process.ExitCode)" }
        return Get-UsablePython (Join-Path $target 'python.exe')
    } finally {
        if ([IO.File]::Exists($installer)) { [IO.File]::Delete($installer) }
    }
}

function Find-Python {
    if ($PythonExe) {
        if (-not [IO.File]::Exists($PythonExe)) { throw '指定的 Python 文件不存在。' }
        return Get-UsablePython ([IO.Path]::GetFullPath($PythonExe))
    }
    $launcher = Get-Command py.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    foreach ($tag in @('-3.13', '-3.12')) {
        $found = Get-UsablePython $launcher.Source @($tag)
        if ($found) { return $found }
    }
    $candidates = @(Get-Command python.exe -All -CommandType Application -ErrorAction SilentlyContinue |
        Where-Object { $_.Source -notlike '*\WindowsApps\python.exe' } | ForEach-Object Source)
    $candidates += @('Python313', 'Python312') | ForEach-Object { Join-Path $env:LOCALAPPDATA "Programs/Python/$_/python.exe" }
    foreach ($path in $candidates) {
        if ([IO.File]::Exists($path)) {
            $found = Get-UsablePython $path
            if ($found) { return $found }
        }
    }
    return Install-BasePython
}

function Install-LocalEnvironment {
    if (-not (Test-File 'requirements.txt')) { return }
    # pip can launch build backends without the interpreter flags below.
    $env:PYTHONUTF8 = '1'
    $env:PYTHONIOENCODING = 'utf-8'
    $venv = Join-Path $Root '.venv'
    $python = Join-Path $venv 'Scripts/python.exe'
    if (-not [IO.File]::Exists($python)) {
        $base = Find-Python
        if (-not $base) { throw '需要可用的 64 位 Python 3.12 或 3.13。' }
        Write-Finding '说明' '正在创建项目的 .venv 环境。'
        & $base -I -B -X utf8 -m venv $venv
        if ($LASTEXITCODE -ne 0) { throw "创建 .venv 失败，退出码：$LASTEXITCODE" }
    } elseif (-not (Get-UsablePython $python)) {
        throw '现有 .venv 的 Python 无法运行或版本不兼容。请先将 .venv 改名保留，再按住 Shift 双击 CutoutLab.exe，选择「安装」。'
    }
    $requirements = Join-Path $Root 'requirements.txt'
    $pipOptions = @('--disable-pip-version-check', '--no-cache-dir')
    Write-Finding '说明' '正在安装 .venv 依赖。'
    & $python -I -B -X utf8 -m pip @pipOptions install --no-input -r $requirements
    if ($LASTEXITCODE -ne 0) { throw "依赖安装失败，退出码：$LASTEXITCODE。请检查网络和 requirements.txt 中的依赖版本。" }

    # RapidOCR pulls in the CPU distribution, which shares the onnxruntime module name.
    & $python -I -B -X utf8 -c "import onnxruntime as ort; raise SystemExit(0 if 'DmlExecutionProvider' in ort.get_available_providers() else 1)"
    if ($LASTEXITCODE -ne 0) {
        Write-Finding '说明' '正在恢复 DirectML 后端。'
        $directml = (Select-String -LiteralPath $requirements -Pattern '^onnxruntime-directml==' |
            Select-Object -First 1).Line.Split(';')[0].Trim()
        & $python -I -B -X utf8 -m pip @pipOptions install --no-input --no-deps --force-reinstall $directml
        if ($LASTEXITCODE -ne 0) { throw "DirectML 安装失败，退出码：$LASTEXITCODE" }
    }
}

function Test-PortableHome([switch]$Fix) {
    $relative = 'runtime/venv/pyvenv.cfg'
    $path = Join-Path $Root $relative
    $homePath = Join-Path $Root 'runtime/python'
    $exists = [IO.File]::Exists($path)
    $settings = if ($exists) { [IO.File]::ReadAllText($path, $Utf8) } else { '' }
    $recordedHome = [regex]::Match($settings, '(?im)^home\s*=\s*([^\r\n]+)').Groups[1].Value.Trim()
    if ($recordedHome.TrimEnd('\', '/') -eq $homePath.TrimEnd('\', '/')) { return $true }
    if (-not $Fix -and $recordedHome -ne '.\runtime\python') {
        if ($exists) { Write-Finding '错误' "便携环境未指向当前解压目录：$relative。请按住 Shift 双击 CutoutLab.exe，选择「修复」。" }
        else { Write-Finding '错误' "缺少文件：$relative。请按住 Shift 双击 CutoutLab.exe，选择「修复」。" }
        return $false
    }
    $base = Join-Path $homePath 'python.exe'
    $contents = "home = $homePath`r`ninclude-system-site-packages = false`r`nexecutable = $base`r`n"
    Write-TextAtomically $path $contents
    if ($Mode -ne 'Prepare') { Write-Finding '已修复' "已重定位便携 Python：$relative" }
    return $true
}

function Test-Environment($Prefix, $Ready, $AppFiles) {
    if (-not $Ready) {
        Write-Finding '说明' 'Python 环境有上述文件或路径错误，已跳过依赖加载检查。'
        return
    }
    $python = Join-Path $Root "$Prefix/Scripts/python.exe"
    $probe = @'
import importlib, json, sys
from pathlib import Path
modules = ('numpy', 'PIL', 'cv2', 'onnxruntime', 'flask', 'waitress', 'webview', 'rapidocr_onnxruntime', 'sqlite3', 'openpyxl')
issues = []
for name in modules:
    try:
        importlib.import_module(name)
    except ModuleNotFoundError as exc:
        issues.append([name, 'missing', exc.name or name])
    except Exception as exc:
        issues.append([name, 'load', type(exc).__name__])
providers = sys.modules['onnxruntime'].get_available_providers() if 'onnxruntime' in sys.modules else []
source_errors = []
root = Path(sys.argv[1])
for name in sys.argv[2:]:
    path = root / name
    if not path.is_file():
        continue
    try:
        compile(path.read_bytes(), name, 'exec')
    except SyntaxError as exc:
        source_errors.append([name, exc.lineno or 0])
    except (OSError, ValueError):
        source_errors.append([name, 0])
print(json.dumps({'version': sys.version.split()[0], 'providers': providers, 'issues': issues,
                  'source_errors': source_errors}))
'@
    $pythonFiles = @($AppFiles | Where-Object { $_.EndsWith('.py') })
    $ErrorActionPreference = 'Continue'
    $result = @($probe | & $python -I -B -X utf8 - $Root @pythonFiles 2>$null)
    if ($LASTEXITCODE -ne 0 -or -not $result.Count) {
        Write-Finding '错误' "无法启动 Python：$Prefix/Scripts/python.exe（退出码 $LASTEXITCODE）。请核对基础解释器及便携环境。"
        return
    }
    try { $details = $result[-1] | ConvertFrom-Json -ErrorAction Stop }
    catch { Write-Finding '错误' '依赖检查未收到有效结果，Python 运行时可能不完整。'; return }
    foreach ($issue in $details.source_errors) {
        if ($issue[1]) { Write-Finding '错误' "Python 程序文件语法错误：$($issue[0]) 第 $($issue[1]) 行。" }
        else { Write-Finding '错误' "Python 程序文件不可读或内容无效：$($issue[0])。" }
    }
    foreach ($issue in $details.issues) {
        if ($issue[1] -eq 'missing') {
            Write-Finding '错误' "导入 $($issue[0]) 时找不到模块 $($issue[2])。请检查 $Prefix/Lib/site-packages 内的对应文件。"
        } else {
            Write-Finding '错误' "依赖无法加载：$($issue[0])（$($issue[2])）。请检查 $Prefix/Lib/site-packages 下该依赖及其 DLL。"
        }
    }
    if (-not $details.issues.Count) { Write-Finding '通过' "Python $($details.version) 和主要依赖可加载。" }
    if ($details.providers -and 'DmlExecutionProvider' -notin $details.providers) {
        Write-Finding '提醒' 'ONNX Runtime 当前只检测到其他后端，抠图可回退到 CPU。'
    }
}

function Read-JsonObject($RelativePath) {
    $path = Join-Path $Root $RelativePath
    $result = Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($result -isnot [pscustomobject]) { throw '根节点必须是 JSON 对象' }
    return $result
}

function Test-UserData {
    $settings = 'out/gui_config.json'
    $path = Join-Path $Root $settings
    if ([IO.File]::Exists($path)) {
        try { $null = Read-JsonObject $settings }
        catch {
            if ($Mode -eq 'Repair') {
                $backup = "$settings.$([DateTime]::Now.ToString('yyyyMMdd-HHmmss-fff')).bak"
                [IO.File]::Copy($path, (Join-Path $Root $backup))
                Write-TextAtomically $path "{}`r`n"
                Write-Finding '已修复' "界面配置 JSON 损坏，已恢复默认设置。原文件备份为 $backup。"
            } else { Write-Finding '错误' "界面配置 JSON 无法解析：$settings。请按住 Shift 双击 CutoutLab.exe，选择「修复」。" }
        }
    }
    foreach ($name in @('_raw.json', 'corrections.json')) {
        $relative = "out/wiki_data/$name"
        if (-not [IO.File]::Exists((Join-Path $Root $relative))) { continue }
        try { $data = Read-JsonObject $relative }
        catch { Write-Finding '错误' "成果文件 JSON 无法解析：$relative。可核对历史备份。"; continue }
        if ($name -ne '_raw.json') { continue }
        if ($data.details -isnot [array]) {
            Write-Finding '错误' "成果索引缺少有效的记录列表：$relative"
            continue
        }
        foreach ($row in $data.details) {
            $icon = $row.'图标'
            if ($icon -is [string] -and $icon -and $icon -eq [IO.Path]::GetFileName($icon)) {
                $null = Test-File "out/wiki_data/$icon"
            }
        }
    }
}

try {
    if ($Mode -ne 'Prepare') { Write-Finding '说明' "cutout-lab $ModeLabel · $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')" }
    $portable = $Packaged -or (Test-Path -LiteralPath (Join-Path $Root 'runtime') -PathType Container)
    if ($Mode -eq 'Install') {
        if ($portable) { Write-Finding '说明' '检测到便携运行时，正在重定位并离线检查。' }
        else { Install-LocalEnvironment }
    }
    $prefix = if ($portable) { 'runtime/venv' } else { '.venv' }
    $entryFiles = @("$prefix/Scripts/python.exe", "$prefix/Scripts/pythonw.exe")
    if ($portable) { $entryFiles += @('runtime/python/python.exe', 'runtime/python/pythonw.exe', 'runtime/python/python313.dll') }
    $ready = $true
    foreach ($file in $entryFiles) { if (-not (Test-File $file)) { $ready = $false } }
    if ($portable -and $ready) { $ready = Test-PortableHome -Fix:($Mode -ne 'Check') }
    if ($Mode -eq 'Prepare') { if ($ready) { exit 0 } else { exit 1 } }

    if ($Mode -in @('Repair', 'Install')) {
        foreach ($dir in @('out', 'out/gui', 'out/uploads', 'out/wiki_data')) {
            $path = Join-Path $Root $dir
            if (-not [IO.Directory]::Exists($path)) {
                try { $null = [IO.Directory]::CreateDirectory($path); Write-Finding '已修复' "已创建输出目录：$dir" }
                catch { Write-Finding '错误' "无法创建输出目录：$dir。请检查是否存在同名文件或权限限制。" }
            }
        }
    }
    $files = @('gui/app.py', 'gui/desktop.py', 'gui/one.py', 'gui/processes.py', 'gui/index.html', 'gui/proof.html',
        'gui/static/gpu-budget.css', 'gui/static/gpu-budget.js', 'gui/static/studio.css', 'gui/static/studio.js',
        'gui/static/review.js', 'gui/static/cutout.ico', 'gui/review_api.py', 'src/hotkey.py', 'src/notify.py',
        'src/review.py', 'src/journal.py', 'src/capture_watch.py',
        'gui/library_api.py', 'gui/library_impact.py', 'gui/static/library.js', 'gui/static/library.css',
        'gui/field_api.py', 'src/field_evidence.py', 'src/info_row.py', 'gui/static/field.js', 'gui/static/field.css', 'gui/static/review-timing.js',
        'gui/static/edu-pages.js',
        'gui/mask_api.py', 'src/mask_edit.py', 'gui/static/mask.js', 'gui/static/mask.css',
        'gui/project_api.py', 'src/project_store.py', 'gui/static/projects.js', 'gui/static/projects.css',
        'src/capture_scope.py',
        'src/version_store.py', 'gui/static/versions.js', 'gui/static/versions.css',
        'gui/asset_api.py', 'src/asset_tools.py', 'gui/static/assets.js', 'gui/static/assets.css',
        'src/library.py', 'src/library_import.py', 'src/image_features.py', 'src/library_match.py', 'src/delivery.py',
        'src/title_evidence.py', 'src/library_verify.py', 'src/edu_review.py',
        'pipeline.py', 'src/classify.py', 'src/dataset.py', 'src/ocr_desc.py', 'src/ocr_museum.py', 'src/proofdata.py', 'src/cutout.py',
        'src/hardware.py', 'src/matting.py', 'templates/ui00.json', 'templates/ui01.json', 'templates/ui02.json',
        'templates/ui03.json')
    if ($Packaged) { $files += '../CutoutLab.exe' } else { $files += 'CutoutLab.exe' }
    if ($portable) {
        $ort = "$prefix/Lib/site-packages/onnxruntime/capi"
        $ocr = "$prefix/Lib/site-packages/rapidocr_onnxruntime"
        $files += @('runtime/python/Lib/encodings/__init__.py', 'runtime/python/vcruntime140.dll',
            "$ort/onnxruntime_pybind11_state.pyd", "$ort/onnxruntime.dll", "$ort/DirectML.dll", "$ocr/config.yaml",
            "$ocr/models/ch_ppocr_mobile_v2.0_cls_infer.onnx", "$ocr/models/ch_PP-OCRv3_det_infer.onnx",
            "$ocr/models/ch_PP-OCRv3_rec_infer.onnx")
    }
    foreach ($file in $files) {
        if ((Test-File $file) -and $file.EndsWith('.json')) {
            try { $null = Read-JsonObject $file }
            catch { Write-Finding '错误' "程序 JSON 无法解析：$file" }
        }
    }
    $models = [ordered]@{
        'models/ben2.onnx' = '22CEA62108FF53B7CCC20F7A008BF30494228D84B1687F29ECBE76936A998101'
        'models/birefnet_lite_fp16.onnx' = 'D39B897CEB16AE654C1731F3DBA0CF9B368D9CAE74B5A57459B455CC8BFEC402'
        'models/u2netp.onnx' = '309C8469258DDA742793DCE0EBEA8E6DD393174F89934733ECC8B14C76F4DDD8'
    }
    foreach ($file in $models.Keys) {
        if (-not (Test-File $file)) { continue }
        try { $hash = Get-Sha256 (Join-Path $Root $file) }
        catch { Write-Finding '错误' "无法读取模型文件：$file"; continue }
        if ($hash -ne $models[$file]) { Write-Finding '错误' "模型文件与发布版本不一致：$file（SHA-256 校验失败）。" }
        else { Write-Finding '通过' "模型完整：$file" }
    }
    Test-Environment $prefix $ready $files
    Test-UserData
    $webview = 'Microsoft/EdgeUpdate/Clients/{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}'
    $versions = foreach ($key in @("HKLM:/SOFTWARE/WOW6432Node/$webview", "HKLM:/SOFTWARE/$webview", "HKCU:/SOFTWARE/$webview")) {
        (Get-ItemProperty -LiteralPath $key -Name pv -ErrorAction SilentlyContinue).pv
    }
    if ($versions | Where-Object { $_ -and $_ -ne '0.0.0.0' }) { Write-Finding '通过' '检测到 WebView2 桌面运行时。' }
    else { Write-Finding '提醒' '未检测到 WebView2 桌面运行时。界面空白时请安装 Microsoft Edge WebView2 Runtime。' }
} catch {
    $message = $_.Exception.Message.Replace($Root, '<项目目录>')
    Write-Finding '错误' "$ModeLabel 未完成：$message"
    if ($Mode -eq 'Prepare') { exit 1 }
}

Write-Finding '结果' "$script:Failures 项错误，$script:Warnings 项提醒。"
$reportFile = @{ Check = 'checkup-report.txt'; Repair = 'repair-report.txt'; Install = 'install-report.txt' }[$Mode]
try {
    $reports = Join-Path $Root 'out/reports'
    $null = [IO.Directory]::CreateDirectory($reports)
    [IO.File]::WriteAllLines((Join-Path $reports $reportFile), $Report, [Text.UTF8Encoding]::new($true))
    Write-Host "报告已保存：$reportFile"
} catch {
    Write-Finding '错误' "无法写入 $reportFile，请检查目录写入权限。"
}
if ($script:Failures) { exit 1 }
exit 0
