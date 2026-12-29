using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Security.Cryptography;
using System.Windows.Forms;

// A Windows convenience wrapper. The embedded archive is the public ZIP, byte for byte.
internal static class Portable {
    static string Digest(Stream stream) {
        using (var hash = SHA256.Create())
            return BitConverter.ToString(hash.ComputeHash(stream)).Replace("-", "").ToLowerInvariant();
    }

    static void VerifyLauncher(string directory) {
        string path = Path.Combine(directory, "CutoutLab.exe");
        if ((File.GetAttributes(directory) & FileAttributes.ReparsePoint) != 0 ||
            !File.Exists(path) || (File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0 ||
            !File.Exists(Path.Combine(directory, @"app\tools\maintenance.ps1")))
            throw new IOException("同名文件夹不完整。请将下载的 EXE 移到其他目录再启动。");
        using (var stream = File.OpenRead(path))
            if (Digest(stream) != ReleaseInfo.LauncherHash)
                throw new InvalidDataException("启动器与本版不符，请换一个空目录重试。");
    }

    static void Extract(string directory, ProgressBar progress) {
        // Only the new sibling staging folder is written. Existing user data is never replaced.
        // The staging name must not make an otherwise usable destination too long.
        string work = Path.Combine(Path.GetDirectoryName(directory),
            "cl-" + Guid.NewGuid().ToString("N").Substring(0, 12));
        string prefix = Path.GetFullPath(work) + Path.DirectorySeparatorChar;
        using (var data = Assembly.GetExecutingAssembly().GetManifestResourceStream("CutoutLab.zip")) {
            if (data == null || Digest(data) != ReleaseInfo.ZipHash)
                throw new InvalidDataException("安装包不完整，请重新下载。");
            data.Position = 0;
            using (var zip = new ZipArchive(data, ZipArchiveMode.Read)) {
                if (Directory.Exists(work) || File.Exists(work)) throw new IOException("临时目录已存在。");
                // Validate all entries before writing. The .NET Framework launcher uses legacy paths.
                foreach (var item in zip.Entries) {
                    string target = Path.Combine(directory, item.FullName);
                    if (target.Length >= 260 || Path.GetDirectoryName(target).Length >= 248)
                        throw new PathTooLongException("解压后的路径过长，请把 EXE 移到更短的目录。");
                    string path = Path.GetFullPath(Path.Combine(work, item.FullName));
                    if (!path.StartsWith(prefix, StringComparison.OrdinalIgnoreCase) ||
                        item.FullName.IndexOf(':') >= 0 || item.Name.Length == 0)
                        throw new InvalidDataException("压缩包路径无效。");
                }
                Directory.CreateDirectory(work);
                progress.Maximum = zip.Entries.Count;
                int count = 0;
                foreach (var item in zip.Entries) {
                    string path = Path.GetFullPath(Path.Combine(work, item.FullName));
                    Directory.CreateDirectory(Path.GetDirectoryName(path));
                    using (var input = item.Open())
                    using (var output = new FileStream(path, FileMode.CreateNew, FileAccess.Write, FileShare.None)) {
                        input.CopyTo(output);
                        if (output.Length != item.Length) throw new InvalidDataException(item.FullName);
                    }
                    if (++count % 32 == 0 || count == progress.Maximum) {
                        progress.Value = count;
                        Application.DoEvents();
                    }
                }
            }
        }
        VerifyLauncher(work);
        File.WriteAllText(Path.Combine(work, @"app\.portable-release"), ReleaseInfo.ZipHash);
        FinishExtraction(work, directory);
    }

    static void FinishExtraction(string work, string directory) {
        // A short-lived reader of the newly written tree can block a Windows rename.
        // Never replace a destination created by another process or retry extraction.
        for (int attempt = 0; ; ++attempt) {
            try {
                Directory.Move(work, directory);
                return;
            } catch (Exception e) {
                int code = e.HResult & 0xffff;
                if (!(e is IOException || e is UnauthorizedAccessException) ||
                    (code != 5 && code != 32 && code != 33) || attempt >= 6 ||
                    Directory.Exists(directory) || File.Exists(directory) || !Directory.Exists(work))
                    throw;
                System.Threading.Thread.Sleep(Math.Min(500, 50 << attempt));
            }
        }
    }

    [STAThread]
    static int Main(string[] args) {
        bool extractOnly = args.Length == 1 && args[0] == "--extract-only";
        if (args.Length != 0 && !extractOnly) return 2;
        Application.EnableVisualStyles();
        string folder = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "CutoutLab-" + ReleaseInfo.Version);
        try {
            if (Directory.Exists(folder)) {
                string marker = Path.Combine(folder, @"app\.portable-release");
                if (!File.Exists(marker) || File.ReadAllText(marker) != ReleaseInfo.ZipHash)
                    throw new IOException("同名文件夹已存在，已保留原文件。请换一个目录运行下载的 EXE。");
                VerifyLauncher(folder);
            } else {
                using (var form = new Form()) {
                    form.Text = "Cutout Lab " + ReleaseInfo.Version;
                    form.Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
                    form.StartPosition = FormStartPosition.CenterScreen;
                    form.FormBorderStyle = FormBorderStyle.FixedDialog;
                    form.ControlBox = false;
                    form.BackColor = Color.White;
                    form.ClientSize = new Size(440, 110);
                    form.Controls.Add(new Label { Dock = DockStyle.Fill, Padding = new Padding(14),
                        Text = "正在解压便携版，请稍候…\r\n" + folder,
                        TextAlign = ContentAlignment.MiddleLeft, AutoEllipsis = true,
                        Font = new Font("Microsoft YaHei UI", 10), ForeColor = Color.FromArgb(18,75,70) });
                    var bar = new ProgressBar { Dock = DockStyle.Bottom, Height = 8 };
                    form.Controls.Add(bar);
                    if (!extractOnly) { form.Show(); form.Refresh(); }
                    Extract(folder, bar);
                }
            }
            if (!extractOnly) {
                using (Process.Start(new ProcessStartInfo(Path.Combine(folder, "CutoutLab.exe")) {
                    UseShellExecute = false, WorkingDirectory = folder
                })) { }
            }
            return 0;
        } catch (Exception e) {
            if (extractOnly) Console.Error.WriteLine("Extraction failed: {0} (0x{1:X8})", e.GetType().Name, e.HResult);
            else MessageBox.Show(e.Message + "\r\n\r\n请确认当前目录可写、路径较短，并预留 1 GB 空间。也可下载 ZIP 手动解压。",
                "Cutout Lab · 解压失败", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            return 1;
        }
    }
}
