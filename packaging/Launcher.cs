using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Threading;
using System.Windows.Forms;

// One windowed entry point for both the source tree and a portable release.
internal static class Launcher {
    private static readonly string BaseDir = AppDomain.CurrentDomain.BaseDirectory;
    private static readonly bool Packaged = !File.Exists(Path.Combine(BaseDir, @"tools\maintenance.ps1"));
    private static readonly string Root = Packaged ? Path.Combine(BaseDir, "app") : BaseDir;
    private static readonly string Reports = Path.Combine(Root, @"out\reports");

    static Process Start(string path, string args, string signal = null) {
        if (!File.Exists(path)) throw new FileNotFoundException("缺少文件 " + path);
        var info = new ProcessStartInfo(path, args) {
            WorkingDirectory = Root, UseShellExecute = false, CreateNoWindow = true
        };
        info.EnvironmentVariables.Remove("PYTHONHOME");
        info.EnvironmentVariables.Remove("PYTHONPATH");
        info.EnvironmentVariables["PYTHONNOUSERSITE"] = "1";
        if (signal != null) info.EnvironmentVariables["CUTOUT_START_EVENT"] = signal;
        return Process.Start(info);
    }

    static Form Window(string title, int width, int height) {
        return new Form {
            Text = title, Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath),
            Font = new Font("Microsoft YaHei UI", 10), BackColor = Color.White,
            ForeColor = Color.FromArgb(18,75,70), StartPosition = FormStartPosition.CenterScreen,
            FormBorderStyle = FormBorderStyle.FixedDialog, MaximizeBox = false, MinimizeBox = false,
            ClientSize = new Size(width, height), AutoScaleMode = AutoScaleMode.Dpi
        };
    }

    static string SelectTool() {
        using (var form = Window("Cutout Lab · 维护", 390, 194)) {
            string selected = null;
            string[] actions = {"Check", "Repair", "Install"};
            string[] captions = {"体检    检查运行环境、模型和成果", "修复    恢复运行路径和损坏的配置",
                Packaged || Directory.Exists(Path.Combine(Root, "runtime"))
                    ? "安装    离线校验便携环境" : "安装    创建环境并安装依赖"};
            for (int i = 0; i < actions.Length; ++i) {
                var button = new Button {
                    Left = 18, Top = 16 + 56*i, Width = 354, Height = 48,
                    Text = captions[i], TextAlign = ContentAlignment.MiddleLeft, Padding = new Padding(8,0,0,0),
                    FlatStyle = FlatStyle.Flat, Tag = actions[i]
                };
                button.FlatAppearance.BorderColor = Color.FromArgb(194,218,213);
                button.FlatAppearance.MouseOverBackColor = Color.FromArgb(229,246,240);
                button.Click += delegate(object sender, EventArgs args) {
                    selected = (string)((Button)sender).Tag;
                    form.Close();
                };
                form.Controls.Add(button);
            }
            form.ShowDialog();
            return selected;
        }
    }

    static int Run(string mode, bool quiet) {
        if (!File.Exists(Path.Combine(Root, @"tools\maintenance.ps1")))
            throw new FileNotFoundException("缺少维护组件，请检查程序目录是否完整。");
        bool launch = mode == "Prepare";
        string label = launch ? "准备运行环境" : mode == "Check" ? "体检" : mode == "Repair" ? "修复" : "安装并检查依赖";
        using (var splash = Window("Cutout Lab", 350, 82)) {
            splash.ControlBox = false;
            var msg = new Label {Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleCenter,
                Text = "正在" + label + "…"};
            splash.Controls.Add(msg);
            splash.Controls.Add(new ProgressBar {Dock = DockStyle.Bottom, Height = 5, Style = ProgressBarStyle.Marquee});
            if (!quiet) splash.Show();
            var clock = Stopwatch.StartNew();
            string shell = Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe");
            string args = @"-NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File ""tools\maintenance.ps1"" -Mode "
                        + mode + (Packaged ? " -Packaged" : "");
            using (var prep = Start(shell, args)) {
                while (!prep.WaitForExit(70)) {
                    Application.DoEvents();
                    if (launch && clock.Elapsed.TotalSeconds > 60) {
                        prep.Kill();
                        throw new TimeoutException("准备环境超时，请检查目录是否可写。");
                    }
                }
                if (!launch) {
                    if (!quiet) {
                        splash.Hide();
                        string name = mode == "Check" ? "checkup" : mode.ToLowerInvariant();
                        string report = Path.Combine(Reports, name + "-report.txt");
                        string detail = File.Exists(report) ? File.ReadAllText(report) + "\r\n" + report
                            : "未生成报告，请检查目录写入权限。";
                        MessageBox.Show(detail, "Cutout Lab · " + label, MessageBoxButtons.OK,
                            prep.ExitCode == 0 ? MessageBoxIcon.Information : MessageBoxIcon.Warning);
                    }
                    return prep.ExitCode;
                }
                if (prep.ExitCode != 0) throw new Exception("运行环境未就绪，请检查目录权限。源码首次使用请选择「安装」。");
            }

            bool portable = Packaged || Directory.Exists(Path.Combine(Root, "runtime"));
            string python = Path.Combine(Root, portable ? @"runtime\venv" : ".venv", @"Scripts\pythonw.exe");
            foreach (var file in new[] { @"gui\desktop.py", @"gui\app.py", @"gui\static\review.js",
                    @"gui\static\studio.css", @"gui\static\studio.js", @"gui\proof.html", @"gui\index.html",
                    @"gui\library_api.py", @"gui\static\library.js", @"gui\static\library.css",
                    @"src\title_evidence.py", @"src\library_verify.py", @"src\config_io.py" })
                if (!File.Exists(Path.Combine(Root, file))) throw new FileNotFoundException("缺少文件 " + file);
            msg.Text = "正在打开 Cutout Lab…";
            clock.Restart();
            string signal = @"Local\CutoutLab-" + Guid.NewGuid().ToString("N");
            using (var ready = new EventWaitHandle(false, EventResetMode.ManualReset, signal))
            using (var app = Start(python, "-B -X utf8 \"gui\\desktop.py\"", signal)) {
                while (!app.WaitForExit(80)) {
                    Application.DoEvents();
                    if (ready.WaitOne(0) || clock.Elapsed.TotalSeconds > 20) break;
                }
                if (app.HasExited && app.ExitCode != 0) {
                    if (app.ExitCode == 21)
                        throw new Exception("本机服务端口已被占用。请关闭多余的窗口后重试，或按住 Shift 启动并选择「体检」。");
                    if (app.ExitCode == 22)
                        throw new Exception("程序目录无法写入。请检查 out 目录的权限，或解压到新的可写目录再试。");
                    throw new Exception("桌面窗口启动失败。请检查目录权限和 Microsoft Edge WebView2，按住 Shift 启动后可选「体检」或「修复」。");
                }
            }
        }
        return 0;
    }

    [STAThread]
    static int Main(string[] args) {
        bool quiet = false;
        string mode = null;
        foreach (var arg in args) {
            if (arg == "--quiet") { quiet = true; continue; }
            if (mode != null) return 2;
            switch (arg) {
                case "--check": mode = "Check"; break;
                case "--repair": mode = "Repair"; break;
                case "--install": mode = "Install"; break;
                case "--tools": mode = "Tools"; break;
                default: return 2;
            }
        }
        if (quiet && (mode == null || mode == "Tools")) return 2;
        Application.EnableVisualStyles();
        try {
            if (mode == "Tools" || (mode == null && Control.ModifierKeys.HasFlag(Keys.Shift))) {
                mode = SelectTool();
                if (mode == null) return 0;
            }
            return Run(mode ?? "Prepare", quiet);
        } catch (Exception e) {
            if (!quiet) MessageBox.Show(e.Message + "\r\n\r\n请完整解压整个 ZIP，按住 Shift 双击 CutoutLab.exe 进入维护。",
                "Cutout Lab · 操作失败", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            return 1;
        }
    }
}
