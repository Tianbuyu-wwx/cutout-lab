using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Windows.Forms;

// Compiled as a windowed .NET Framework executable. All paths belong to this copy.
internal static class Launcher {
    private static readonly string Root = AppDomain.CurrentDomain.BaseDirectory;
    static Process Start(string path, string args, string signal=null) {
        if (!File.Exists(path)) throw new FileNotFoundException("缺少文件 " + Path.GetFileName(path));
        var info = new ProcessStartInfo(path, args) {
            WorkingDirectory = Root, UseShellExecute = false, CreateNoWindow = true
        };
        info.EnvironmentVariables.Remove("PYTHONHOME");
        info.EnvironmentVariables.Remove("PYTHONPATH");
        info.EnvironmentVariables["PYTHONNOUSERSITE"] = "1";
        if (signal!=null) info.EnvironmentVariables["CUTOUT_START_EVENT"] = signal;
        return Process.Start(info);
    }

    [STAThread]
    static int Main() {
        Application.EnableVisualStyles();
        try {
            Directory.SetCurrentDirectory(Root);
            string python = Path.Combine(Root, @"runtime\venv\Scripts\pythonw.exe");
            foreach (var file in new[] { "maintenance.ps1", @"gui\desktop.py", @"gui\static\review.js",
                     @"gui\static\studio.css", @"gui\static\studio.js", @"gui\proof.html", @"gui\index.html",
                     @"runtime\venv\Scripts\pythonw.exe", @"runtime\python\python.exe", "names.json" })
                if (!File.Exists(file)) throw new FileNotFoundException("便携包缺少 " + file);
            using (var splash = new Form()) {
                splash.Text = "Cutout Lab";
                splash.Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
                splash.StartPosition = FormStartPosition.CenterScreen;
                splash.FormBorderStyle = FormBorderStyle.FixedDialog;
                splash.ControlBox = false;
                splash.ClientSize = new Size(340,78);
                splash.BackColor = Color.White;
                var msg = new Label { Dock=DockStyle.Fill, TextAlign=ContentAlignment.MiddleCenter,
                    Font=new Font("Microsoft YaHei UI",10),Text="正在准备便携环境…",ForeColor=Color.FromArgb(18,75,70) };
                splash.Controls.Add(msg);
                splash.Controls.Add(new ProgressBar {Dock=DockStyle.Bottom, Height=5, Style=ProgressBarStyle.Marquee});
                splash.Show();
                var clock = Stopwatch.StartNew();
                string shell = Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe");
                using (var prep = Start(shell, "-NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File \"maintenance.ps1\" -Mode Prepare -NoPause")) {
                    while (!prep.WaitForExit(60)) {
                        Application.DoEvents();
                        if(clock.Elapsed.TotalSeconds > 60) throw new Exception("准备环境超时，请检查目录是否可写。");
                    }
                    if (prep.ExitCode != 0) throw new Exception("无法准备便携运行环境，请检查目录权限。");
                }
                msg.Text = "正在打开 Cutout Lab…";
                clock.Restart();
                string signal = @"Local\CutoutLab-" + Guid.NewGuid().ToString("N");
                using (var ready = new System.Threading.EventWaitHandle(false,System.Threading.EventResetMode.ManualReset,signal))
                using (var app = Start(python, "-B -X utf8 \"gui\\desktop.py\"",signal)) {
                    while (!app.WaitForExit(80)) {
                        Application.DoEvents();
                        app.Refresh();
                        if (ready.WaitOne(0) || clock.Elapsed.TotalSeconds > 20) break;
                    }
                    if (app.HasExited && app.ExitCode != 0)
                        throw new Exception("桌面窗口启动失败。请检查 Microsoft Edge WebView2 运行时和 out 下的启动日志。");
                }
            }
            return 0;
        } catch (Exception e) {
            MessageBox.Show(e.Message + "\r\n\r\n请完整解压整个 ZIP，运行同目录的“体检.bat”或“修复.bat”。",
                "Cutout Lab · 启动失败", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            return 1;
        }
    }
}
