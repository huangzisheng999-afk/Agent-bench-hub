using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Text;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows.Forms;

namespace AgentBenchInstaller
{
    sealed class InstallRejectedException : Exception
    {
        public InstallRejectedException(string message) : base(message) { }
    }

    sealed class InstallResult
    {
        public string InstallDir = "";
        public string RequestedDir = "";
        public string ShortcutPath = "";
        public string LaunchExe = "";
        public string NewVersion = "";
        public string PreviousVersion = "";
        public bool Isolated;
        public List<string> ExcludedRoots = new List<string>();
    }

    sealed class DriveChoice
    {
        public string Root = "";
        public string Label = "";
        public long FreeBytes;
        public bool IsSystem;
        public bool IsFixed;
    }

    static class Program
    {
        const string PayloadResource = "AgentBenchPayload.zip";
        const string ProductName = "Agent Bench";
        const string ShortcutName = "Agent Bench.lnk";
        const int ExitUserCancelled = 1602;
        static readonly UTF8Encoding Utf8NoBom = new UTF8Encoding(false);

        [DllImport("user32.dll")]
        static extern bool SetProcessDPIAware();

        [DllImport("user32.dll")]
        static extern bool SetProcessDpiAwarenessContext(IntPtr value);

        [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
        static extern void SHChangeNotify(int wEventId, uint uFlags, string dwItem1, IntPtr dwItem2);

        static void NotifyShellShortcutCreated(string shortcutPath)
        {
            if (string.IsNullOrEmpty(shortcutPath)) return;
            try
            {
                const int SHCNE_CREATE = 0x00000002;
                const int SHCNE_UPDATEDIR = 0x00001000;
                const int SHCNE_UPDATEITEM = 0x00002000;
                const uint SHCNF_PATHW_FLUSH = 0x0005 | 0x1000;
                string full = Path.GetFullPath(shortcutPath);
                string dir = Path.GetDirectoryName(full);
                SHChangeNotify(SHCNE_CREATE, SHCNF_PATHW_FLUSH, full, IntPtr.Zero);
                SHChangeNotify(SHCNE_UPDATEITEM, SHCNF_PATHW_FLUSH, full, IntPtr.Zero);
                if (!string.IsNullOrEmpty(dir))
                    SHChangeNotify(SHCNE_UPDATEDIR, SHCNF_PATHW_FLUSH, dir, IntPtr.Zero);
            }
            catch { }
        }

        static void EnableDpiAwareness()
        {
            try
            {
                // DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
                if (SetProcessDpiAwarenessContext(new IntPtr(-4))) return;
            }
            catch { }
            try { SetProcessDPIAware(); }
            catch { }
        }

        [STAThread]
        static int Main(string[] args)
        {
            bool quietRequested = HasQuiet(args);
            if (!quietRequested)
            {
                EnableDpiAwareness();
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
            }
            Options options;
            try
            {
                options = Options.Parse(args);
            }
            catch (Exception ex)
            {
                WriteErrorLog(ex.ToString());
                if (!quietRequested) MessageBox.Show(ex.Message, ProductName + " 安装程序",
                    MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 2;
            }
            if (options.Help)
            {
                if (!options.Quiet)
                {
                    MessageBox.Show(
                        "用法：AgentBench-Setup.exe [选项]\r\n\r\n" +
                        "直接双击运行将打开图形化安装向导，可自由选择安装盘符与目录，并自动创建桌面快捷方式。\r\n\r\n" +
                        "  --quiet                 静默安装，不显示界面\r\n" +
                        "  --install-dir <目录>    指定安装目录（支持非系统盘，如 D:\\AgentBench）\r\n" +
                        "  --shortcut-dir <目录>   指定桌面快捷方式目录\r\n" +
                        "  --no-shortcut           不创建桌面快捷方式\r\n" +
                        "  --no-launch             安装后不启动\r\n" +
                        "  --skip-deps             跳过创建虚拟环境与安装依赖\r\n" +
                        "  --launch                静默安装完成后启动程序\r\n",
                        ProductName + " 安装程序", MessageBoxButtons.OK, MessageBoxIcon.Information);
                }
                return 0;
            }
            if (!options.Quiet)
            {
                using (var form = new SetupForm(options))
                {
                    Application.Run(form);
                    return form.ExitCode;
                }
            }
            try
            {
                InstallResult result = ExecuteInstall(options, null);
                if (options.Launch && !options.NoLaunch)
                {
                    Launch(result.InstallDir, result.LaunchExe, result.RequestedDir, result.ExcludedRoots);
                }
                return 0;
            }
            catch (Exception ex)
            {
                if (!(ex is InstallRejectedException)) WriteErrorLog(ex.ToString());
                return 1;
            }
        }

        static bool HasQuiet(string[] args)
        {
            foreach (string a in args)
            {
                if (a == "--quiet" || a == "/quiet" || a == "/q" || a == "-q") return true;
            }
            return false;
        }

        static string ExtractJsonVersion(string text)
        {
            if (string.IsNullOrEmpty(text)) return "";
            int idx = text.IndexOf("\"version\"", StringComparison.Ordinal);
            if (idx < 0) return "";
            int colon = text.IndexOf(':', idx);
            int first = colon >= 0 ? text.IndexOf('"', colon + 1) : -1;
            int second = first >= 0 ? text.IndexOf('"', first + 1) : -1;
            if (first >= 0 && second > first)
                return text.Substring(first + 1, second - first - 1).Trim();
            return "";
        }

        static string ReadPayloadVersion()
        {
            try
            {
                using (Stream stream = Assembly.GetExecutingAssembly().GetManifestResourceStream(PayloadResource))
                {
                    if (stream == null) return "";
                    using (var archive = new ZipArchive(stream, ZipArchiveMode.Read, true))
                    {
                        ZipArchiveEntry entry = archive.GetEntry("install-manifest.json");
                        if (entry == null) return "";
                        using (var reader = new StreamReader(entry.Open(), Encoding.UTF8))
                            return ExtractJsonVersion(reader.ReadToEnd());
                    }
                }
            }
            catch { return ""; }
        }

        static string ReadExistingVersion(string dir)
        {
            if (string.IsNullOrEmpty(dir) || !Directory.Exists(dir)) return "";
            foreach (string name in new[] { "install-manifest.json", "install-info.json" })
            {
                try
                {
                    string p = Path.Combine(dir, name);
                    if (!File.Exists(p)) continue;
                    string v = ExtractJsonVersion(File.ReadAllText(p, Encoding.UTF8));
                    if (!string.IsNullOrEmpty(v)) return v;
                }
                catch { }
            }
            return "";
        }

        internal static InstallResult ExecuteInstall(Options o, Action<int, string> onProgress)
        {
            string requestedDir = ResolveInstallDir(o);
            string installDir = requestedDir;
            string newVersion = ReadPayloadVersion();
            string previousVersion = ReadExistingVersion(requestedDir);
            string plannedShortcut = "";
            string safeWorkDir = null;
            bool preflightPassed = false;
            bool installDirTouched = false;
            try
            {
                Report(onProgress, 5, "正在校验目标磁盘与安装目录…");
                try
                {
                    installDir = SelectSafeInstallDir(requestedDir);
                    PreflightInstall(installDir);
                    plannedShortcut = PreflightShortcut(o, requestedDir, installDir, newVersion);
                }
                catch (Exception ex)
                {
                    if (ex is InstallRejectedException) throw;
                    throw new InstallRejectedException(ex.Message);
                }
                preflightPassed = true;
                if (!string.Equals(installDir, requestedDir, StringComparison.OrdinalIgnoreCase))
                {
                    string isoMsg = !string.IsNullOrEmpty(previousVersion)
                        ? "检测到原目录已有版本 " + previousVersion + "，已安全隔离安装新版本 " + (string.IsNullOrEmpty(newVersion) ? "" : newVersion + " ") + "到：" + installDir
                        : "原目录非空，为保护已有文件已隔离到新目录：" + installDir;
                    Report(onProgress, 10, isoMsg);
                }

                List<string> excludedRoots = BuildExcludedRoots(requestedDir, installDir);
                safeWorkDir = CreateSafeWorkingDirectory(excludedRoots);
                bool hasBundledPython = PayloadHasBundledPython();
                bool needsPython = !o.SkipDeps || !o.NoShortcut || (o.Quiet && o.Launch && !o.NoLaunch) ||
                    (!o.Quiet && !o.NoLaunch);
                string pythonExe = "";
                if (needsPython && !hasBundledPython)
                {
                    Report(onProgress, 12, "正在检测本机 Python 3.14 运行环境…");
                    pythonExe = FindPython(o.Python, excludedRoots, safeWorkDir);
                }

                Report(onProgress, 15, "正在解压程序文件…");
                installDirTouched = true;
                ExtractPayload(installDir, onProgress);

                if (hasBundledPython)
                {
                    if (!o.SkipDeps)
                    {
                        Report(onProgress, 78, "正在校验内置 Python 3.14 运行环境…");
                        VerifyBundledPython(installDir, safeWorkDir);
                    }
                }
                else if (!o.SkipDeps)
                {
                    Report(onProgress, 75, "正在准备 Python 运行环境…");
                    SetupVenv(installDir, pythonExe, o, onProgress, safeWorkDir, excludedRoots);
                }

                string launchExe = needsPython ?
                    ChooseLaunchExe(installDir, pythonExe, requestedDir, safeWorkDir, excludedRoots) : "";
                string shortcutPath = "";
                if (!o.NoShortcut)
                {
                    Report(onProgress, 90, "正在自动创建桌面快捷方式…");
                    shortcutPath = CreateShortcut(o, installDir, launchExe, requestedDir, plannedShortcut);
                }

                Report(onProgress, 96, "正在写入安装信息…");
                WriteInstallInfo(installDir, requestedDir, shortcutPath, launchExe, previousVersion);
                Report(onProgress, 100, "安装完成。");

                return new InstallResult
                {
                    InstallDir = installDir,
                    RequestedDir = requestedDir,
                    ShortcutPath = shortcutPath,
                    LaunchExe = launchExe,
                    NewVersion = newVersion,
                    PreviousVersion = previousVersion,
                    Isolated = !string.Equals(installDir, requestedDir, StringComparison.OrdinalIgnoreCase),
                    ExcludedRoots = excludedRoots,
                };
            }
            catch (Exception ex)
            {
                if (preflightPassed && installDirTouched && Directory.Exists(installDir))
                {
                    try
                    {
                        File.AppendAllText(Path.Combine(installDir, "install-error.log"),
                            DateTime.UtcNow.ToString("o") + "\r\n" + ex.ToString() + "\r\n\r\n", Utf8NoBom);
                    }
                    catch { }
                }
                throw;
            }
            finally
            {
                CleanupSafeWorkingDirectory(safeWorkDir);
            }
        }

        static void Report(Action<int, string> onProgress, int percent, string text)
        {
            if (onProgress == null) return;
            try { onProgress(percent, text); }
            catch { }
        }

        internal static string DefaultSystemInstallDir()
        {
            return Path.GetFullPath(Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "Programs", "AgentBench"));
        }

        internal static string SystemDriveRoot()
        {
            try
            {
                string win = Environment.GetFolderPath(Environment.SpecialFolder.Windows);
                if (!string.IsNullOrEmpty(win))
                {
                    string root = Path.GetPathRoot(win);
                    if (!string.IsNullOrEmpty(root)) return root;
                }
            }
            catch { }
            string envDrive = Environment.GetEnvironmentVariable("SystemDrive");
            if (!string.IsNullOrEmpty(envDrive))
                return envDrive.EndsWith("\\") ? envDrive : envDrive + "\\";
            return @"C:\";
        }

        internal static string DefaultInstallDirForDrive(string driveRoot)
        {
            if (string.IsNullOrEmpty(driveRoot)) return DefaultSystemInstallDir();
            string normalized = driveRoot.EndsWith("\\") ? driveRoot : driveRoot + "\\";
            if (string.Equals(normalized, SystemDriveRoot(), StringComparison.OrdinalIgnoreCase))
                return DefaultSystemInstallDir();
            return Path.Combine(normalized, "AgentBench");
        }

        internal static List<DriveChoice> GetAvailableDrives()
        {
            var fixedList = new List<DriveChoice>();
            var removableList = new List<DriveChoice>();
            string sysRoot = SystemDriveRoot();
            try
            {
                foreach (DriveInfo drive in DriveInfo.GetDrives())
                {
                    try
                    {
                        if (!drive.IsReady) continue;
                        if (drive.DriveType != DriveType.Fixed && drive.DriveType != DriveType.Removable)
                            continue;
                        string root = drive.RootDirectory.FullName;
                        var item = new DriveChoice
                        {
                            Root = root,
                            Label = string.IsNullOrEmpty(drive.VolumeLabel) ? "" : drive.VolumeLabel,
                            FreeBytes = drive.AvailableFreeSpace,
                            IsSystem = string.Equals(root, sysRoot, StringComparison.OrdinalIgnoreCase),
                            IsFixed = drive.DriveType == DriveType.Fixed,
                        };
                        if (item.IsFixed) fixedList.Add(item);
                        else removableList.Add(item);
                    }
                    catch { }
                }
            }
            catch { }
            fixedList.Sort(delegate(DriveChoice a, DriveChoice b)
            {
                return string.Compare(a.Root, b.Root, StringComparison.OrdinalIgnoreCase);
            });
            removableList.Sort(delegate(DriveChoice a, DriveChoice b)
            {
                return string.Compare(a.Root, b.Root, StringComparison.OrdinalIgnoreCase);
            });
            fixedList.AddRange(removableList);
            return fixedList;
        }

        internal static string FormatBytes(long bytes)
        {
            if (bytes < 0) return "未知";
            double gb = bytes / (1024.0 * 1024.0 * 1024.0);
            if (gb >= 1.0) return string.Format("{0:0.0} GB", gb);
            double mb = bytes / (1024.0 * 1024.0);
            return string.Format("{0:0} MB", Math.Max(0, mb));
        }

        internal static string NormalizeBrowsedDirectory(string selectedPath)
        {
            if (string.IsNullOrEmpty(selectedPath)) return "";
            string full = Path.GetFullPath(selectedPath.Trim());
            if (full.Length <= 3)
            {
                string root = Path.GetPathRoot(full);
                return Path.Combine(root, "AgentBench");
            }
            string trimmed = full.TrimEnd('\\');
            string leaf = Path.GetFileName(trimmed);
            if (!string.Equals(leaf, "AgentBench", StringComparison.OrdinalIgnoreCase))
            {
                try
                {
                    if (IsNormalDirectory(trimmed) && DirectoryHasEntries(trimmed))
                        return Path.Combine(trimmed, "AgentBench");
                }
                catch { }
            }
            return trimmed;
        }

        internal static string FindNearestExistingDirectory(string rawPath)
        {
            if (string.IsNullOrEmpty(rawPath)) return "";
            try
            {
                string current = Path.GetFullPath(Environment.ExpandEnvironmentVariables(rawPath.Trim()));
                while (!string.IsNullOrEmpty(current))
                {
                    if (Directory.Exists(current)) return current;
                    string parent = Path.GetDirectoryName(current);
                    if (string.IsNullOrEmpty(parent) ||
                        string.Equals(parent, current, StringComparison.OrdinalIgnoreCase)) break;
                    current = parent;
                }
            }
            catch { }
            return "";
        }

        internal static string ReadBundledVersion()
        {
            try
            {
                using (Stream stream = Assembly.GetExecutingAssembly().GetManifestResourceStream(PayloadResource))
                {
                    if (stream == null) return "";
                    using (ZipArchive archive = new ZipArchive(stream, ZipArchiveMode.Read))
                    {
                        foreach (ZipArchiveEntry entry in archive.Entries)
                        {
                            string normalized = entry.FullName.Replace('\\', '/');
                            if (!string.Equals(normalized, "install-manifest.json", StringComparison.OrdinalIgnoreCase))
                                continue;
                            using (Stream entryStream = entry.Open())
                            using (var reader = new StreamReader(entryStream, Encoding.UTF8))
                            {
                                string text = reader.ReadToEnd();
                                int idx = text.IndexOf("\"version\"", StringComparison.Ordinal);
                                if (idx >= 0)
                                {
                                    int colon = text.IndexOf(':', idx);
                                    int first = colon >= 0 ? text.IndexOf('"', colon + 1) : -1;
                                    int second = first >= 0 ? text.IndexOf('"', first + 1) : -1;
                                    if (first >= 0 && second > first)
                                        return text.Substring(first + 1, second - first - 1);
                                }
                            }
                            break;
                        }
                    }
                }
            }
            catch { }
            return "";
        }

        internal static string DescribeFriendlyError(Exception ex)
        {
            if (ex is UnauthorizedAccessException)
            {
                return ex.Message + "\r\n\r\n提示：没有权限写入该目录。请选择当前用户可写的目录（例如非系统盘 D:\\AgentBench 或默认用户目录），或右键以管理员身份运行安装程序。";
            }
            return ex.Message;
        }

        internal static string PreviewTargetValidation(string rawPath, Options o, out bool isError, out bool isWarning)
        {
            isError = false;
            isWarning = false;
            if (string.IsNullOrEmpty(rawPath) || string.IsNullOrEmpty(rawPath.Trim()))
            {
                isError = true;
                return "请输入或选择有效的安装目录。";
            }
            string full;
            try
            {
                string expanded = Environment.ExpandEnvironmentVariables(rawPath.Trim());
                if (!Path.IsPathRooted(expanded))
                {
                    isError = true;
                    return "安装目录必须是完整绝对路径（例如 D:\\AgentBench）。";
                }
                full = Path.GetFullPath(expanded);
            }
            catch (Exception ex)
            {
                isError = true;
                return "路径格式无效：" + ex.Message;
            }
            if (full.Length <= 3 || !Path.IsPathRooted(full))
            {
                isError = true;
                string root = Path.GetPathRoot(full);
                return "不能直接安装到磁盘根目录，请指定子目录（例如 " + Path.Combine(root, "AgentBench") + "）。";
            }
            string driveRoot = Path.GetPathRoot(full);
            if (string.IsNullOrEmpty(driveRoot) || !Directory.Exists(driveRoot))
            {
                isError = true;
                return "目标磁盘不存在或尚未就绪：" + (string.IsNullOrEmpty(driveRoot) ? full : driveRoot);
            }
            string driveFreeText = "";
            if (driveRoot.Length >= 2 && driveRoot[1] == ':')
            {
                try
                {
                    var di = new DriveInfo(driveRoot.Substring(0, 1));
                    if (!di.IsReady)
                    {
                        isError = true;
                        return "目标磁盘未就绪：" + driveRoot;
                    }
                    driveFreeText = "目标盘 " + driveRoot.Substring(0, 2).ToUpperInvariant() +
                        " 可用空间：" + FormatBytes(di.AvailableFreeSpace);
                }
                catch { }
            }
            try
            {
                EnsurePathChainNoReparse(full);
            }
            catch (Exception ex)
            {
                isError = true;
                return ex.Message;
            }
            FileAttributes attrs;
            bool targetExists = TryGetEntryAttributes(full, out attrs);
            if (targetExists && (attrs & FileAttributes.Directory) == 0)
            {
                isError = true;
                return "该路径是已有文件而非文件夹，请另选目录。";
            }
            if (!o.NoShortcut)
            {
                try
                {
                    string shortcutDir = ResolveShortcutDirectory(o);
                    if (PathsOverlap(shortcutDir, full))
                    {
                        isError = true;
                        return "安装目录不能与桌面快捷方式目录重叠，请更换目录。";
                    }
                }
                catch { }
            }
            if (targetExists)
            {
                try
                {
                    if (DirectoryHasEntries(full))
                    {
                        isWarning = true;
                        return (string.IsNullOrEmpty(driveFreeText) ? "" : driveFreeText + " · ") +
                            "目录非空，为保护已有文件将自动安装到同级隔离目录";
                    }
                }
                catch (Exception ex)
                {
                    isError = true;
                    return ex.Message;
                }
            }
            return (string.IsNullOrEmpty(driveFreeText) ? "" : driveFreeText + " · ") + "目录可用";
        }

        static string ResolveInstallDir(Options o)
        {
            string dir = o.InstallDir;
            if (string.IsNullOrEmpty(dir))
            {
                dir = DefaultSystemInstallDir();
            }
            dir = Path.GetFullPath(Environment.ExpandEnvironmentVariables(dir));
            if (dir.Length <= 3 || !Path.IsPathRooted(dir))
                throw new InvalidOperationException("安装目录无效（不能直接安装到磁盘根目录，请指定如 D:\\AgentBench 的子目录）。");
            return dir;
        }

        static bool TryGetEntryAttributes(string path, out FileAttributes attributes)
        {
            try
            {
                attributes = File.GetAttributes(path);
                return true;
            }
            catch (FileNotFoundException)
            {
                attributes = default(FileAttributes);
                return false;
            }
            catch (DirectoryNotFoundException)
            {
                attributes = default(FileAttributes);
                return false;
            }
        }

        static bool IsRegularFile(string path)
        {
            FileAttributes attributes;
            return TryGetEntryAttributes(path, out attributes) &&
                (attributes & FileAttributes.ReparsePoint) == 0 &&
                (attributes & FileAttributes.Directory) == 0;
        }

        static bool IsNormalDirectory(string path)
        {
            FileAttributes attributes;
            return TryGetEntryAttributes(path, out attributes) &&
                (attributes & FileAttributes.ReparsePoint) == 0 &&
                (attributes & FileAttributes.Directory) != 0;
        }

        static void EnsurePathChainNoReparse(string path)
        {
            string current;
            try { current = Path.GetFullPath(path); }
            catch (Exception ex)
            {
                throw new InvalidOperationException("路径无效，拒绝访问：" + path + "（" + ex.Message + "）");
            }
            while (!string.IsNullOrEmpty(current))
            {
                FileAttributes attributes;
                if (TryGetEntryAttributes(current, out attributes) &&
                    (attributes & FileAttributes.ReparsePoint) != 0)
                    throw new InvalidOperationException(
                        "路径包含符号链接、junction 或重解析点，拒绝访问：" + current);
                string parent = Path.GetDirectoryName(current);
                if (string.IsNullOrEmpty(parent) ||
                    string.Equals(parent, current, StringComparison.OrdinalIgnoreCase)) break;
                current = parent;
            }
        }

        static bool IsSafeExecutable(string path)
        {
            try
            {
                string full = Path.GetFullPath(path);
                EnsurePathChainNoReparse(full);
                return IsRegularFile(full);
            }
            catch { return false; }
        }

        static void EnsureExecutableSafe(string path)
        {
            if (string.IsNullOrEmpty(path))
                throw new InvalidOperationException("解释器路径为空。");
            string full = Path.GetFullPath(path);
            EnsurePathChainNoReparse(full);
            if (!IsRegularFile(full))
                throw new InvalidOperationException("解释器不是普通文件，拒绝执行：" + full);
        }

        static string NormalizePathForCompare(string path)
        {
            string full = Path.GetFullPath(path);
            return full.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
        }

        static bool NormalizedEqualsOrUnder(string full, string root)
        {
            if (string.Equals(full, root, StringComparison.OrdinalIgnoreCase)) return true;
            string prefix = root.EndsWith("\\") ? root : root + "\\";
            return full.StartsWith(prefix, StringComparison.OrdinalIgnoreCase);
        }

        static bool PathEqualsOrUnder(string path, string root)
        {
            try
            {
                string p = NormalizePathForCompare(path);
                string r = NormalizePathForCompare(root);
                return NormalizedEqualsOrUnder(p, r);
            }
            catch { return false; }
        }

        static bool PathsOverlap(string left, string right)
        {
            try
            {
                string l = NormalizePathForCompare(left);
                string r = NormalizePathForCompare(right);
                return NormalizedEqualsOrUnder(l, r) || NormalizedEqualsOrUnder(r, l);
            }
            catch { return true; }
        }

        static void AddExcludedRoot(List<string> roots, string rawPath)
        {
            if (string.IsNullOrEmpty(rawPath)) return;
            try
            {
                string expanded = Environment.ExpandEnvironmentVariables(rawPath.Trim().Trim('"'));
                if (string.IsNullOrEmpty(expanded)) return;
                string full = NormalizePathForCompare(expanded);
                foreach (string root in roots)
                    if (string.Equals(root, full, StringComparison.OrdinalIgnoreCase)) return;
                roots.Add(full);
            }
            catch { }
        }

        static List<string> BuildExcludedRoots(string requestedDir, string installDir)
        {
            var roots = new List<string>();
            AddExcludedRoot(roots, requestedDir);
            AddExcludedRoot(roots, installDir);
            AddExcludedRoot(roots, Environment.GetEnvironmentVariable("VIRTUAL_ENV"));
            AddExcludedRoot(roots, Environment.GetEnvironmentVariable("CONDA_PREFIX"));
            return roots;
        }

        static bool IsPathInRoots(string path, List<string> roots)
        {
            string full;
            try { full = NormalizePathForCompare(path); }
            catch { return true; }
            foreach (string root in roots)
                if (NormalizedEqualsOrUnder(full, root)) return true;
            return false;
        }

        static bool IsDirectoryEqualCurrent(string path)
        {
            try
            {
                string full = NormalizePathForCompare(path);
                string cwd = NormalizePathForCompare(Directory.GetCurrentDirectory());
                return string.Equals(full, cwd, StringComparison.OrdinalIgnoreCase);
            }
            catch { return true; }
        }

        static bool IsCandidateInVirtualEnvironment(string path)
        {
            string full;
            try { full = Path.GetFullPath(path); }
            catch { return true; }
            string[] parts = full.Split(new char[] { '\\', '/' }, StringSplitOptions.RemoveEmptyEntries);
            foreach (string part in parts)
                if (string.Equals(part, ".venv", StringComparison.OrdinalIgnoreCase)) return true;
            string directory = Path.GetDirectoryName(full);
            if (string.Equals(Path.GetFileName(directory), "Scripts", StringComparison.OrdinalIgnoreCase))
                return true;
            string current = directory;
            while (!string.IsNullOrEmpty(current))
            {
                FileAttributes attrs;
                if (TryGetEntryAttributes(Path.Combine(current, "pyvenv.cfg"), out attrs)) return true;
                if (Directory.Exists(Path.Combine(current, "conda-meta"))) return true;
                string parent = Path.GetDirectoryName(current);
                if (string.IsNullOrEmpty(parent) ||
                    string.Equals(parent, current, StringComparison.OrdinalIgnoreCase)) break;
                current = parent;
            }
            return false;
        }

        static bool IsUnderCurrentDirectory(string path)
        {
            try
            {
                string cwd = Path.GetFullPath(Directory.GetCurrentDirectory());
                string full = Path.GetFullPath(path);
                return NormalizedEqualsOrUnder(
                    NormalizePathForCompare(full), NormalizePathForCompare(cwd));
            }
            catch { return true; }
        }

        static List<string> TrustedPythonPaths()
        {
            var paths = new List<string>();
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            if (!string.IsNullOrEmpty(local))
                paths.Add(NormalizePathForCompare(
                    Path.Combine(local, "Programs", "Python", "Python314", "python.exe")));
            string programFiles = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
            if (!string.IsNullOrEmpty(programFiles))
                paths.Add(NormalizePathForCompare(
                    Path.Combine(programFiles, "Python314", "python.exe")));
            return paths;
        }

        static bool IsTrustedPythonLocation(string path, List<string> trustedPaths)
        {
            try
            {
                string full = NormalizePathForCompare(path);
                foreach (string trusted in trustedPaths)
                    if (string.Equals(full, trusted, StringComparison.OrdinalIgnoreCase)) return true;
            }
            catch { return false; }
            return false;
        }

        static bool IsCandidateAllowedAsTrustedPython(string path, List<string> excludedRoots,
                                                     List<string> trustedPaths)
        {
            if (!IsTrustedPythonLocation(path, trustedPaths)) return false;
            string full;
            try { full = Path.GetFullPath(path); }
            catch { return false; }
            if (IsPathInRoots(full, excludedRoots)) return false;
            if (IsUnderCurrentDirectory(full)) return false;
            if (IsCandidateInVirtualEnvironment(full)) return false;
            return IsSafeExecutable(full);
        }

        static void AddCandidatePath(List<string> candidates, string path, List<string> excludedRoots,
                                     List<string> trustedPaths)
        {
            if (string.IsNullOrEmpty(path)) return;
            string full;
            try { full = Path.GetFullPath(path); }
            catch { return; }
            if (!IsCandidateAllowedAsTrustedPython(full, excludedRoots, trustedPaths)) return;
            foreach (string existing in candidates)
                if (string.Equals(existing, full, StringComparison.OrdinalIgnoreCase)) return;
            candidates.Add(full);
        }

        static bool IsSafeRegularFileUnder(string root, string path)
        {
            try
            {
                if (!IsRegularFile(path)) return false;
                EnsurePathChainNoReparse(path);
                string rootFull = Path.GetFullPath(root).TrimEnd('\\');
                string full = Path.GetFullPath(path);
                return full.StartsWith(rootFull + "\\", StringComparison.OrdinalIgnoreCase);
            }
            catch { return false; }
        }

        static string EnsurePathWithinRoot(string root, string candidate)
        {
            string rootFull = Path.GetFullPath(root).TrimEnd('\\');
            string full = Path.GetFullPath(candidate);
            string prefix = rootFull + "\\";
            if (!full.StartsWith(prefix, StringComparison.OrdinalIgnoreCase))
                throw new InvalidOperationException("目标路径超出安装目录：" + candidate);
            return full;
        }

        static string EnsureSafeNewFileTarget(string root, string candidate)
        {
            string full = EnsurePathWithinRoot(root, candidate);
            EnsurePathChainNoReparse(full);
            FileAttributes attributes;
            if (TryGetEntryAttributes(full, out attributes))
                throw new InvalidOperationException("安装目标已存在，拒绝覆盖任何已有文件或目录：" + full);
            return full;
        }

        static bool DirectoryHasEntries(string path)
        {
            try
            {
                using (var enumerator = Directory.EnumerateFileSystemEntries(path).GetEnumerator())
                    return enumerator.MoveNext();
            }
            catch (Exception ex)
            {
                throw new InvalidOperationException("无法安全检查安装目录：" + ex.Message);
            }
        }

        static string SelectSafeInstallDir(string requestedDir)
        {
            string requested = Path.GetFullPath(requestedDir);
            EnsurePathChainNoReparse(requested);
            FileAttributes attrs;
            if (!TryGetEntryAttributes(requested, out attrs)) return requested;
            if ((attrs & FileAttributes.Directory) == 0)
                throw new InvalidOperationException(
                    "指定的安装路径是已有文件或非目录，拒绝覆盖；请另选空目录：" + requested);
            if (!DirectoryHasEntries(requested)) return requested;

            string trimmed = requested.TrimEnd('\\');
            string basePath = trimmed + "-isolated-" + DateTime.UtcNow.ToString("yyyyMMdd-HHmmss");
            string candidate = basePath;
            int index = 2;
            FileAttributes existing;
            while (TryGetEntryAttributes(candidate, out existing))
            {
                candidate = basePath + "-" + index;
                index++;
            }
            EnsurePathChainNoReparse(candidate);
            return candidate;
        }

        static void PreflightInstall(string installDir)
        {
            string root = Path.GetFullPath(installDir);
            string driveRoot = Path.GetPathRoot(root);
            if (string.IsNullOrEmpty(driveRoot) || !Directory.Exists(driveRoot))
                throw new InvalidOperationException("目标磁盘不存在或尚未就绪：" +
                    (string.IsNullOrEmpty(driveRoot) ? root : driveRoot));
            EnsurePathChainNoReparse(root);
            FileAttributes rootAttrs;
            if (TryGetEntryAttributes(root, out rootAttrs))
            {
                if ((rootAttrs & FileAttributes.Directory) == 0)
                    throw new InvalidOperationException("安装目标不是目录，拒绝写入：" + root);
                if (DirectoryHasEntries(root))
                    throw new InvalidOperationException("安装目录非空，拒绝向非空目录写入：" + root);
            }
            EnsureSafeNewFileTarget(root, Path.Combine(root, "install-info.json"));
            EnsureSafeNewFileTarget(root, Path.Combine(root, "install-error.log"));

            using (Stream stream = Assembly.GetExecutingAssembly().GetManifestResourceStream(PayloadResource))
            {
                if (stream == null) throw new InvalidOperationException("安装包缺少内嵌程序文件。");
                using (ZipArchive archive = new ZipArchive(stream, ZipArchiveMode.Read))
                {
                    foreach (ZipArchiveEntry entry in archive.Entries)
                    {
                        string relative = entry.FullName.Replace('/', Path.DirectorySeparatorChar);
                        if (relative.EndsWith(Path.DirectorySeparatorChar.ToString())) continue;
                        string destination = EnsurePathWithinRoot(root, Path.Combine(root, relative));
                        EnsureSafeNewFileTarget(root, destination);
                    }
                }
            }
        }

        static void ExtractPayload(string installDir, Action<int, string> onProgress)
        {
            string root = Path.GetFullPath(installDir);
            EnsurePathChainNoReparse(root);
            Directory.CreateDirectory(root);
            EnsurePathChainNoReparse(root);
            using (Stream stream = Assembly.GetExecutingAssembly().GetManifestResourceStream(PayloadResource))
            {
                if (stream == null) throw new InvalidOperationException("安装包缺少内嵌程序文件。");
                using (ZipArchive archive = new ZipArchive(stream, ZipArchiveMode.Read))
                {
                    int total = archive.Entries.Count;
                    int current = 0;
                    int lastPercent = -1;
                    foreach (ZipArchiveEntry entry in archive.Entries)
                    {
                        current++;
                        string relative = entry.FullName.Replace('/', Path.DirectorySeparatorChar);
                        if (relative.EndsWith(Path.DirectorySeparatorChar.ToString())) continue;
                        string destination = EnsureSafeNewFileTarget(root, Path.Combine(root, relative));
                        string parent = Path.GetDirectoryName(destination);
                        if (!string.IsNullOrEmpty(parent))
                        {
                            Directory.CreateDirectory(parent);
                            EnsurePathChainNoReparse(parent);
                        }
                        entry.ExtractToFile(destination, false);
                        if (onProgress != null && total > 0)
                        {
                            int percent = 15 + (current * 58) / total;
                            if (percent != lastPercent)
                            {
                                lastPercent = percent;
                                Report(onProgress, percent,
                                    string.Format("正在解压程序文件（{0}/{1}）…", current, total));
                            }
                        }
                    }
                }
            }
        }

        static string FindPython(string preferred, List<string> excludedRoots, string safeWorkDir)
        {
            var candidates = new List<string>();
            List<string> trustedPaths = TrustedPythonPaths();
            if (!string.IsNullOrEmpty(preferred))
            {
                string expanded = null;
                try { expanded = Environment.ExpandEnvironmentVariables(preferred.Trim().Trim('"')); }
                catch { expanded = null; }
                if (!string.IsNullOrEmpty(expanded) && Path.IsPathRooted(expanded))
                {
                    string preferredFull;
                    try { preferredFull = Path.GetFullPath(expanded); }
                    catch { preferredFull = null; }
                    if (!string.IsNullOrEmpty(preferredFull) &&
                        IsTrustedPythonLocation(preferredFull, trustedPaths))
                        AddCandidatePath(candidates, preferredFull, excludedRoots, trustedPaths);
                }
            }
            foreach (string trustedPath in trustedPaths)
                AddCandidatePath(candidates, trustedPath, excludedRoots, trustedPaths);

            string probe = "import sys, struct; print(sys.executable); print('%d.%d' % sys.version_info[:2]); print(struct.calcsize('P') * 8)";
            foreach (string candidate in candidates)
            {
                string stdout, stderr;
                int code;
                try
                {
                    code = RunProcess(candidate, "-I -c " + Quote(probe), safeWorkDir,
                        15000, true, out stdout, out stderr);
                }
                catch { continue; }
                if (code != 0) continue;
                string[] lines = stdout.Split(new char[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries);
                if (lines.Length < 3) continue;
                string exe = lines[0].Trim();
                string version = lines[1].Trim();
                string bits = lines[2].Trim();
                string[] parts = version.Split('.');
                int major, minor;
                if (parts.Length < 2 || !int.TryParse(parts[0], out major) ||
                    !int.TryParse(parts[1], out minor)) continue;
                if (major != 3 || minor != 14 || bits != "64") continue;
                string resolvedExe;
                try { resolvedExe = Path.GetFullPath(exe); }
                catch { continue; }
                if (!string.Equals(resolvedExe, candidate, StringComparison.OrdinalIgnoreCase)) continue;
                if (!IsCandidateAllowedAsTrustedPython(resolvedExe, excludedRoots, trustedPaths)) continue;
                return resolvedExe;
            }
            throw new InstallRejectedException(
                "未在可信的标准安装位置找到 64 位 Python 3.14（%LOCALAPPDATA%\\Programs\\Python\\Python314 或 %ProgramFiles%\\Python314）。" +
                "不会执行 PATH、py 启动器或旧环境中的解释器；请先安装官方 64 位 Python 3.14（https://www.python.org/downloads/windows/）。");
        }

        internal static bool PayloadHasBundledPython()
        {
            using (Stream stream = Assembly.GetExecutingAssembly().GetManifestResourceStream(PayloadResource))
            {
                if (stream == null) return false;
                using (ZipArchive archive = new ZipArchive(stream, ZipArchiveMode.Read))
                {
                    foreach (ZipArchiveEntry entry in archive.Entries)
                    {
                        string normalized = entry.FullName.Replace('\\', '/');
                        if (string.Equals(normalized, "python/python.exe", StringComparison.OrdinalIgnoreCase))
                            return true;
                    }
                }
            }
            return false;
        }

        static bool BundledPythonMatches(string installDir, string safeWorkDir)
        {
            string bundledDir = Path.Combine(installDir, "python");
            string bundledPython = Path.Combine(bundledDir, "python.exe");
            if (!IsNormalDirectory(bundledDir) || !IsSafeRegularFileUnder(bundledDir, bundledPython)) return false;
            string probe = "import sys, struct; print('%d.%d' % sys.version_info[:2]); print(struct.calcsize('P') * 8); print(sys.prefix)";
            string stdout, stderr;
            int code;
            try
            {
                code = RunProcess(bundledPython, "-E -s -c " + Quote(probe),
                    safeWorkDir, 15000, true, out stdout, out stderr);
            }
            catch { return false; }
            if (code != 0) return false;
            string[] lines = stdout.Split(new char[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries);
            if (lines.Length < 3) return false;
            if (lines[0].Trim() != "3.14" || lines[1].Trim() != "64") return false;
            try
            {
                string prefix = Path.GetFullPath(lines[2].Trim()).TrimEnd('\\');
                string expected = Path.GetFullPath(bundledDir).TrimEnd('\\');
                return string.Equals(prefix, expected, StringComparison.OrdinalIgnoreCase);
            }
            catch { return false; }
        }

        static void VerifyBundledPython(string installDir, string safeWorkDir)
        {
            EnsurePathChainNoReparse(installDir);
            string bundledDir = Path.Combine(installDir, "python");
            string bundledPython = Path.Combine(bundledDir, "python.exe");
            if (!BundledPythonMatches(installDir, safeWorkDir))
                throw new InvalidOperationException("内置 Python 3.14 x64 运行环境校验失败：" + bundledPython);
            EnsureExecutableSafe(bundledPython);
            string importOut, importErr;
            int importCode = RunProcess(bundledPython,
                "-E -s -c " + Quote("import fastapi, uvicorn, websockets, PIL, psutil, win32cred"),
                safeWorkDir, 30000, true, out importOut, out importErr);
            if (importCode != 0)
                throw new InvalidOperationException("内置 Python 依赖导入失败：" + TrimDetail(importErr + "\r\n" + importOut));
        }

        static bool VenvPythonMatches(string venvDir, string venvPython, string safeWorkDir)
        {
            if (!IsNormalDirectory(venvDir) || !IsSafeRegularFileUnder(venvDir, venvPython)) return false;
            string probe = "import sys, struct; print('%d.%d' % sys.version_info[:2]); print(struct.calcsize('P') * 8); print(sys.prefix)";
            string stdout, stderr;
            int code;
            try
            {
                code = RunProcess(venvPython, "-I -c " + Quote(probe),
                    safeWorkDir, 15000, true, out stdout, out stderr);
            }
            catch { return false; }
            if (code != 0) return false;
            string[] lines = stdout.Split(new char[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries);
            if (lines.Length < 3) return false;
            if (lines[0].Trim() != "3.14" || lines[1].Trim() != "64") return false;
            try
            {
                string prefix = Path.GetFullPath(lines[2].Trim()).TrimEnd('\\');
                string expected = Path.GetFullPath(venvDir).TrimEnd('\\');
                return string.Equals(prefix, expected, StringComparison.OrdinalIgnoreCase);
            }
            catch { return false; }
        }

        static void SetupVenv(string installDir, string pythonExe, Options options, Action<int, string> onProgress,
                              string safeWorkDir, List<string> excludedRoots)
        {
            EnsurePathChainNoReparse(installDir);
            if (IsPathInRoots(pythonExe, excludedRoots) || IsCandidateInVirtualEnvironment(pythonExe))
                throw new InvalidOperationException("拒绝执行原安装目录或旧虚拟环境中的 Python：" + pythonExe);
            EnsureExecutableSafe(pythonExe);
            string venvDir = Path.Combine(installDir, ".venv");
            FileAttributes venvAttrs;
            if (TryGetEntryAttributes(venvDir, out venvAttrs))
                throw new InvalidOperationException(
                    "安装目录中已存在 .venv，拒绝复用、探测或覆盖：" + venvDir);
            string stdout, stderr;
            int code = RunProcess(pythonExe, "-I -m venv " + Quote(venvDir), safeWorkDir,
                180000, false, out stdout, out stderr);
            if (code != 0)
                throw new InvalidOperationException("创建 Python 虚拟环境失败：" + TrimDetail(stderr + stdout));
            EnsurePathChainNoReparse(venvDir);
            string venvPython = Path.Combine(venvDir, "Scripts", "python.exe");
            if (!VenvPythonMatches(venvDir, venvPython, safeWorkDir))
                throw new InvalidOperationException("新建虚拟环境未通过 Python 3.14 x64 校验。");
            EnsureExecutableSafe(venvPython);

            Report(onProgress, 82, "正在校验并安装运行依赖（首次安装可能需要几分钟）…");
            string pipBase = "-I -m pip install --disable-pip-version-check --no-input ";
            string requirements = "-r " + Quote(Path.Combine(installDir, "requirements.txt"));
            string wheelhouse = Path.Combine(installDir, "wheelhouse");
            bool hasWheels = Directory.Exists(wheelhouse) &&
                Directory.GetFiles(wheelhouse, "*.whl").Length > 0;
            string offlineOut = "", offlineErr = "";
            bool installed = false;
            if (hasWheels)
            {
                EnsureExecutableSafe(venvPython);
                string offlineArgs = pipBase + "--no-index --find-links " + Quote(wheelhouse) + " " + requirements;
                string pipOut, pipErr;
                int pipCode = RunProcess(venvPython, offlineArgs, safeWorkDir, 600000,
                    false, out pipOut, out pipErr);
                if (pipCode == 0) installed = true;
                else
                {
                    offlineOut = pipOut;
                    offlineErr = pipErr;
                }
            }
            if (!installed)
            {
                EnsureExecutableSafe(venvPython);
                string pipOutOnline, pipErrOnline;
                int onlineCode = RunProcess(venvPython, pipBase + requirements, safeWorkDir, 600000,
                    false, out pipOutOnline, out pipErrOnline);
                if (onlineCode != 0)
                {
                    string detail = TrimDetail(pipErrOnline + "\r\n" + pipOutOnline);
                    if (hasWheels)
                        detail += "\r\n离线安装失败：" + TrimDetail(offlineErr + "\r\n" + offlineOut);
                    throw new InvalidOperationException("安装 Python 依赖失败：" + detail);
                }
            }
            EnsureExecutableSafe(venvPython);
            string importOut, importErr;
            int importCode = RunProcess(venvPython,
                "-I -c " + Quote("import fastapi, uvicorn, websockets, PIL, psutil, win32cred"),
                safeWorkDir, 30000, true, out importOut, out importErr);
            if (importCode != 0)
                throw new InvalidOperationException("Python 依赖导入失败：" + TrimDetail(importErr + "\r\n" + importOut));
        }

        static void ValidateLaunchExe(string installDir, string launchExe, string requestedDir,
                                      List<string> excludedRoots)
        {
            if (string.IsNullOrEmpty(launchExe))
                throw new InvalidOperationException("启动解释器路径为空。");
            EnsureExecutableSafe(launchExe);
            string full = Path.GetFullPath(launchExe);
            if (PathEqualsOrUnder(full, installDir))
            {
                string venvDir = Path.Combine(installDir, ".venv");
                string bundledDir = Path.Combine(installDir, "python");
                if (!IsSafeRegularFileUnder(venvDir, full) && !IsSafeRegularFileUnder(bundledDir, full))
                    throw new InvalidOperationException("启动解释器不在新建的安全运行环境中，拒绝使用：" + full);
                return;
            }
            if (IsPathInRoots(full, excludedRoots))
                throw new InvalidOperationException("启动解释器位于原安装目录或旧虚拟环境中，拒绝使用：" + full);
            if (IsCandidateInVirtualEnvironment(full))
                throw new InvalidOperationException("启动解释器位于已有虚拟环境中，拒绝使用：" + full);
            if (PathEqualsOrUnder(full, requestedDir) &&
                !string.Equals(NormalizePathForCompare(installDir), NormalizePathForCompare(requestedDir),
                    StringComparison.OrdinalIgnoreCase))
                throw new InvalidOperationException("启动解释器位于原安装目录中，拒绝使用：" + full);
        }

        static string ChooseLaunchExe(string installDir, string pythonExe, string requestedDir,
                                      string safeWorkDir, List<string> excludedRoots)
        {
            string bundledDir = Path.Combine(installDir, "python");
            string bundledPython = Path.Combine(bundledDir, "python.exe");
            if (BundledPythonMatches(installDir, safeWorkDir))
            {
                string bundledPythonw = Path.Combine(bundledDir, "pythonw.exe");
                string bundledLaunch = IsSafeRegularFileUnder(bundledDir, bundledPythonw) ? bundledPythonw : bundledPython;
                ValidateLaunchExe(installDir, bundledLaunch, requestedDir, excludedRoots);
                return bundledLaunch;
            }
            string venvDir = Path.Combine(installDir, ".venv");
            string venvPython = Path.Combine(venvDir, "Scripts", "python.exe");
            bool venvValid = VenvPythonMatches(venvDir, venvPython, safeWorkDir);
            string basePython = venvValid ? venvPython : pythonExe;
            if (string.IsNullOrEmpty(basePython))
                throw new InvalidOperationException("找不到 Python 启动程序。");
            string folder = Path.GetDirectoryName(basePython);
            string pythonw = Path.Combine(folder, "pythonw.exe");
            string launchExe;
            if (venvValid)
                launchExe = IsSafeRegularFileUnder(venvDir, pythonw) ? pythonw : basePython;
            else
                launchExe = IsSafeExecutable(pythonw) ? pythonw : basePython;
            ValidateLaunchExe(installDir, launchExe, requestedDir, excludedRoots);
            return launchExe;
        }

        static string ResolveShortcutDirectory(Options o)
        {
            string shortcutDir = o.ShortcutDir;
            if (string.IsNullOrEmpty(shortcutDir))
                shortcutDir = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
            if (string.IsNullOrEmpty(shortcutDir))
                shortcutDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), "Desktop");
            shortcutDir = Path.GetFullPath(Environment.ExpandEnvironmentVariables(shortcutDir));
            if (shortcutDir.Length <= 3 || !Path.IsPathRooted(shortcutDir))
                throw new InvalidOperationException("快捷方式目录无效。");
            return shortcutDir;
        }

        static string SelectShortcutPath(string shortcutDir, string version = "")
        {
            string canonical = Path.Combine(shortcutDir, ShortcutName);
            EnsurePathChainNoReparse(canonical);
            FileAttributes canonicalAttrs;
            if (!TryGetEntryAttributes(canonical, out canonicalAttrs)) return canonical;
            if ((canonicalAttrs & FileAttributes.ReparsePoint) != 0 ||
                (canonicalAttrs & FileAttributes.Directory) != 0)
                throw new InvalidOperationException("快捷方式最终目标存在目录或链接，拒绝覆盖：" + canonical);
            for (int index = 2; index <= 999; index++)
            {
                string candidate = Path.Combine(shortcutDir, "Agent Bench (" + index + ").lnk");
                EnsurePathChainNoReparse(candidate);
                FileAttributes attrs;
                if (!TryGetEntryAttributes(candidate, out attrs)) return candidate;
                if ((attrs & FileAttributes.ReparsePoint) != 0 ||
                    (attrs & FileAttributes.Directory) != 0)
                    throw new InvalidOperationException("快捷方式最终目标存在目录或链接，拒绝覆盖：" + candidate);
                // Existing regular files are always preserved; choose the next unused name.
            }
            throw new InvalidOperationException("同名快捷方式文件已占用且没有可用的安全新名称：" + canonical);
        }

        static string PrepareShortcutCommitPath(string shortcutDir, string plannedShortcut)
        {
            if (!string.IsNullOrEmpty(plannedShortcut))
            {
                string full = null;
                try { full = Path.GetFullPath(plannedShortcut); }
                catch { full = null; }
                string dir = Path.GetFullPath(shortcutDir);
                if (!string.IsNullOrEmpty(full) &&
                    string.Equals(NormalizePathForCompare(Path.GetDirectoryName(full)),
                        NormalizePathForCompare(dir), StringComparison.OrdinalIgnoreCase))
                {
                    EnsurePathChainNoReparse(full);
                    FileAttributes attrs;
                    if (!TryGetEntryAttributes(full, out attrs)) return full;
                    if ((attrs & FileAttributes.ReparsePoint) != 0 ||
                        (attrs & FileAttributes.Directory) != 0)
                        throw new InvalidOperationException("快捷方式最终目标存在目录或链接，拒绝覆盖：" + full);
                    // A regular file appeared after preflight; preserve it and pick another name.
                }
            }
            return SelectShortcutPath(shortcutDir, ReadPayloadVersion());
        }

        static string PreflightShortcut(Options o, string requestedDir, string installDir, string version = "")
        {
            if (o.NoShortcut) return "";
            string shortcutDir = ResolveShortcutDirectory(o);
            EnsurePathChainNoReparse(shortcutDir);
            FileAttributes dirAttrs;
            if (TryGetEntryAttributes(shortcutDir, out dirAttrs) &&
                ((dirAttrs & FileAttributes.ReparsePoint) != 0 ||
                 (dirAttrs & FileAttributes.Directory) == 0))
                throw new InvalidOperationException("快捷方式目录不是普通目录，拒绝写入：" + shortcutDir);
            if (PathsOverlap(shortcutDir, requestedDir) || PathsOverlap(shortcutDir, installDir))
                throw new InvalidOperationException("快捷方式目录与安装目录或原安装目录重叠，拒绝写入：" + shortcutDir);
            string selected = SelectShortcutPath(shortcutDir, version);
            EnsurePathChainNoReparse(selected);
            return selected;
        }

        static bool TryReadShortcut(string lnkPath, out string target, out string arguments,
                                    out string workingDirectory, out string description,
                                    out string iconLocation)
        {
            target = "";
            arguments = "";
            workingDirectory = "";
            description = "";
            iconLocation = "";
            try
            {
                Type shellType = Type.GetTypeFromProgID("WScript.Shell");
                if (shellType == null) return false;
                object shell = Activator.CreateInstance(shellType);
                try
                {
                    object shortcut = shellType.InvokeMember("CreateShortcut", BindingFlags.InvokeMethod,
                        null, shell, new object[] { lnkPath });
                    if (shortcut == null) return false;
                    try
                    {
                        Type type = shortcut.GetType();
                        target = Convert.ToString(type.InvokeMember("TargetPath", BindingFlags.GetProperty,
                            null, shortcut, null));
                        arguments = Convert.ToString(type.InvokeMember("Arguments", BindingFlags.GetProperty,
                            null, shortcut, null));
                        workingDirectory = Convert.ToString(type.InvokeMember("WorkingDirectory",
                            BindingFlags.GetProperty, null, shortcut, null));
                        description = Convert.ToString(type.InvokeMember("Description", BindingFlags.GetProperty,
                            null, shortcut, null));
                        iconLocation = Convert.ToString(type.InvokeMember("IconLocation", BindingFlags.GetProperty,
                            null, shortcut, null));
                    }
                    finally { Marshal.ReleaseComObject(shortcut); }
                }
                finally { Marshal.ReleaseComObject(shell); }
            }
            catch { return false; }
            if (target == null) target = "";
            if (arguments == null) arguments = "";
            if (workingDirectory == null) workingDirectory = "";
            if (description == null) description = "";
            if (iconLocation == null) iconLocation = "";
            return true;
        }

        static void SaveShortcutFile(string lnkPath, string target, string arguments,
                                     string workingDirectory, string iconLocation)
        {
            Type shellType = Type.GetTypeFromProgID("WScript.Shell");
            if (shellType == null)
                throw new InvalidOperationException("无法创建快捷方式：WScript.Shell 不可用。");
            object shell = Activator.CreateInstance(shellType);
            try
            {
                object shortcut = shellType.InvokeMember("CreateShortcut", BindingFlags.InvokeMethod,
                    null, shell, new object[] { lnkPath });
                if (shortcut == null)
                    throw new InvalidOperationException("无法创建快捷方式对象。");
                try
                {
                    Type type = shortcut.GetType();
                    type.InvokeMember("TargetPath", BindingFlags.SetProperty, null, shortcut, new object[] { target });
                    type.InvokeMember("Arguments", BindingFlags.SetProperty, null, shortcut, new object[] { arguments });
                    type.InvokeMember("WorkingDirectory", BindingFlags.SetProperty, null, shortcut,
                        new object[] { workingDirectory });
                    type.InvokeMember("Description", BindingFlags.SetProperty, null, shortcut,
                        new object[] { "Agent Bench · 本地 AI 编程助手监控与模型评测" });
                    type.InvokeMember("IconLocation", BindingFlags.SetProperty, null, shortcut,
                        new object[] { iconLocation });
                    type.InvokeMember("Save", BindingFlags.InvokeMethod, null, shortcut, null);
                }
                finally { Marshal.ReleaseComObject(shortcut); }
            }
            finally { Marshal.ReleaseComObject(shell); }
            if (!File.Exists(lnkPath))
                throw new InvalidOperationException("桌面快捷方式写入失败：" + lnkPath);
        }

        static bool ValidateShortcutFile(string lnkPath, string expectedTarget, string expectedArguments,
                                         string expectedWorkingDirectory, string expectedIconPath)
        {
            try
            {
                EnsurePathChainNoReparse(lnkPath);
                if (!IsRegularFile(lnkPath)) return false;
                string target, arguments, workingDirectory, description, iconLocation;
                if (!TryReadShortcut(lnkPath, out target, out arguments,
                    out workingDirectory, out description, out iconLocation)) return false;
                if (string.IsNullOrEmpty(target)) return false;
                string targetFull = Path.GetFullPath(target);
                string expectedTargetFull = Path.GetFullPath(expectedTarget);
                if (!string.Equals(targetFull, expectedTargetFull, StringComparison.OrdinalIgnoreCase)) return false;
                if (!string.Equals(arguments, expectedArguments, StringComparison.Ordinal)) return false;
                if (string.IsNullOrEmpty(workingDirectory)) return false;
                string workFull = Path.GetFullPath(workingDirectory);
                string expectedWorkFull = Path.GetFullPath(expectedWorkingDirectory);
                if (!string.Equals(workFull, expectedWorkFull, StringComparison.OrdinalIgnoreCase)) return false;
                if (string.IsNullOrEmpty(iconLocation)) return false;
                string actualIcon = iconLocation.Split(',')[0].Trim();
                if (string.IsNullOrEmpty(actualIcon)) return false;
                if (!string.Equals(Path.GetFullPath(actualIcon), Path.GetFullPath(expectedIconPath),
                    StringComparison.OrdinalIgnoreCase)) return false;
                if (!description.StartsWith(ProductName, StringComparison.OrdinalIgnoreCase)) return false;
                return true;
            }
            catch { return false; }
        }

        static void TryDeleteOwnedFile(string path)
        {
            try
            {
                if (!string.IsNullOrEmpty(path) && File.Exists(path)) File.Delete(path);
            }
            catch { }
        }

        static void TryRemoveEmptyDirectory(string path)
        {
            try
            {
                if (!string.IsNullOrEmpty(path) && Directory.Exists(path)) Directory.Delete(path, false);
            }
            catch { }
        }

        static string CreateShortcut(Options o, string installDir, string launchExe, string requestedDir,
                                     string plannedShortcut)
        {
            string shortcutDir = ResolveShortcutDirectory(o);
            List<string> excludedRoots = BuildExcludedRoots(requestedDir, installDir);
            EnsurePathChainNoReparse(installDir);
            if (!IsNormalDirectory(installDir))
                throw new InvalidOperationException("安装目录不是普通目录，拒绝创建快捷方式：" + installDir);
            ValidateLaunchExe(installDir, launchExe, requestedDir, excludedRoots);
            string runDemo = Path.Combine(installDir, "run_demo.py");
            if (!IsSafeRegularFileUnder(installDir, runDemo))
                throw new InvalidOperationException("安装目录缺少安全的 run_demo.py，拒绝创建快捷方式。");

            EnsurePathChainNoReparse(shortcutDir);
            if (PathsOverlap(shortcutDir, requestedDir) || PathsOverlap(shortcutDir, installDir))
                throw new InvalidOperationException("快捷方式目录与安装目录或原安装目录重叠，拒绝写入：" + shortcutDir);
            FileAttributes dirAttrs;
            bool dirExisted = TryGetEntryAttributes(shortcutDir, out dirAttrs);
            if (dirExisted && ((dirAttrs & FileAttributes.ReparsePoint) != 0 ||
                (dirAttrs & FileAttributes.Directory) == 0))
                throw new InvalidOperationException("快捷方式目录不是普通目录，拒绝写入：" + shortcutDir);

            bool createdDir = false;
            bool createdFinal = false;
            string finalPath = null;
            string tempPath = null;
            try
            {
                if (!dirExisted)
                {
                    createdDir = true;
                    Directory.CreateDirectory(shortcutDir);
                }
                EnsurePathChainNoReparse(shortcutDir);
                if (!IsNormalDirectory(shortcutDir))
                    throw new InvalidOperationException("快捷方式目录创建后校验失败：" + shortcutDir);

                finalPath = PrepareShortcutCommitPath(shortcutDir, plannedShortcut);
                EnsurePathChainNoReparse(finalPath);
                string arguments = "-E -s -X utf8 " + Quote(runDemo) + " --installed";
                string iconPath = Path.Combine(installDir, "AgentBench.ico");
                string iconBase = IsSafeRegularFileUnder(installDir, iconPath) ? iconPath : launchExe;
                string iconLocation = iconBase + ",0";
                tempPath = Path.Combine(shortcutDir, ".AgentBench-" + Guid.NewGuid().ToString("N") + ".lnk");
                EnsurePathChainNoReparse(tempPath);
                FileAttributes tempAttrs;
                if (TryGetEntryAttributes(tempPath, out tempAttrs))
                    throw new InvalidOperationException("快捷方式临时目标已存在，拒绝覆盖：" + tempPath);
                SaveShortcutFile(tempPath, launchExe, arguments, installDir, iconLocation);
                if (!ValidateShortcutFile(tempPath, launchExe, arguments, installDir, iconBase))
                    throw new InvalidOperationException("快捷方式写入后回读校验失败。");

                string committedPath = null;
                for (int attempt = 0; attempt < 16; attempt++)
                {
                    if (attempt > 0) finalPath = SelectShortcutPath(shortcutDir);
                    EnsurePathChainNoReparse(finalPath);
                    FileAttributes targetAttrs;
                    if (TryGetEntryAttributes(finalPath, out targetAttrs))
                    {
                        if ((targetAttrs & FileAttributes.ReparsePoint) != 0 ||
                            (targetAttrs & FileAttributes.Directory) != 0)
                            throw new InvalidOperationException("快捷方式最终目标存在目录或链接，拒绝覆盖：" + finalPath);
                        finalPath = SelectShortcutPath(shortcutDir);
                        continue;
                    }
                    try
                    {
                        File.Move(tempPath, finalPath);
                        tempPath = null;
                        createdFinal = true;
                        committedPath = finalPath;
                        break;
                    }
                    catch (IOException)
                    {
                        if (File.Exists(finalPath) || Directory.Exists(finalPath))
                            continue;
                        throw;
                    }
                    catch (UnauthorizedAccessException)
                    {
                        if (File.Exists(finalPath) || Directory.Exists(finalPath))
                            continue;
                        throw;
                    }
                }
                if (committedPath == null || tempPath != null)
                    throw new InvalidOperationException("快捷方式目标在写入期间被占用，拒绝覆盖已有文件。");
                finalPath = committedPath;
                EnsurePathChainNoReparse(finalPath);
                if (!IsRegularFile(finalPath) ||
                    !ValidateShortcutFile(finalPath, launchExe, arguments, installDir, iconBase))
                    throw new InvalidOperationException("快捷方式最终文件回读校验失败：" + finalPath);
                string resolvedFinal = Path.GetFullPath(finalPath);
                NotifyShellShortcutCreated(resolvedFinal);
                return resolvedFinal;
            }
            catch
            {
                TryDeleteOwnedFile(tempPath);
                if (createdFinal) TryDeleteOwnedFile(finalPath);
                if (createdDir) TryRemoveEmptyDirectory(shortcutDir);
                throw;
            }
        }

        static void WriteInstallInfo(string installDir, string requestedDir, string shortcutPath, string launchExe, string previousVersion = "")
        {
            try
            {
                string version = ReadExistingVersion(installDir);
                bool isolated = !string.Equals(installDir, requestedDir, StringComparison.OrdinalIgnoreCase);
                var sb = new StringBuilder();
                sb.Append("{\r\n");
                sb.Append("  \"app\": \"Agent Bench\",\r\n");
                sb.Append("  \"version\": ").Append(JsonString(version)).Append(",\r\n");
                sb.Append("  \"previousVersion\": ").Append(JsonString(previousVersion)).Append(",\r\n");
                sb.Append("  \"installDir\": ").Append(JsonString(installDir)).Append(",\r\n");
                sb.Append("  \"requestedInstallDir\": ").Append(JsonString(requestedDir)).Append(",\r\n");
                sb.Append("  \"isolated\": ").Append(isolated ? "true" : "false").Append(",\r\n");
                sb.Append("  \"shortcut\": ").Append(JsonString(shortcutPath)).Append(",\r\n");
                sb.Append("  \"launchTarget\": ").Append(JsonString(launchExe)).Append(",\r\n");
                sb.Append("  \"installedAt\": ").Append(JsonString(DateTime.UtcNow.ToString("o"))).Append("\r\n");
                sb.Append("}\r\n");
                File.WriteAllText(Path.Combine(installDir, "install-info.json"), sb.ToString(), Utf8NoBom);
            }
            catch { }
        }

        static string JsonString(string value)
        {
            if (value == null) value = "";
            return "\"" + value.Replace("\\", "\\\\").Replace("\"", "\\\"").
                Replace("\r", "\\r").Replace("\n", "\\n") + "\"";
        }

        internal static void Launch(string installDir, string launchExe, string requestedDir, List<string> excludedRoots)
        {
            EnsurePathChainNoReparse(installDir);
            if (!IsNormalDirectory(installDir))
                throw new InvalidOperationException("安装目录不是普通目录，拒绝启动：" + installDir);
            ValidateLaunchExe(installDir, launchExe, requestedDir, excludedRoots);
            string runDemo = Path.Combine(installDir, "run_demo.py");
            if (!IsSafeRegularFileUnder(installDir, runDemo))
                throw new InvalidOperationException("安装目录缺少安全的 run_demo.py，拒绝启动。");
            var info = new ProcessStartInfo
            {
                FileName = launchExe,
                Arguments = "-E -s -X utf8 " + Quote(runDemo) + " --installed",
                WorkingDirectory = installDir,
                UseShellExecute = false,
            };
            ApplySafePythonEnvironment(info);
            Process.Start(info);
        }

        static void ApplyMinimalEnvironment(ProcessStartInfo info)
        {
            string sysRoot = Environment.GetEnvironmentVariable("SystemRoot");
            if (string.IsNullOrEmpty(sysRoot)) sysRoot = @"C:\Windows";
            string windir = Environment.GetEnvironmentVariable("WINDIR");
            if (string.IsNullOrEmpty(windir)) windir = sysRoot;
            string sysDrive = Environment.GetEnvironmentVariable("SystemDrive");
            if (string.IsNullOrEmpty(sysDrive)) sysDrive = "C:";
            string temp = Environment.GetEnvironmentVariable("TEMP");
            if (string.IsNullOrEmpty(temp)) temp = Path.GetTempPath();
            string tmp = Environment.GetEnvironmentVariable("TMP");
            if (string.IsNullOrEmpty(tmp)) tmp = temp;
            string comspec = Environment.GetEnvironmentVariable("ComSpec");
            if (string.IsNullOrEmpty(comspec)) comspec = Path.Combine(sysRoot, "System32", "cmd.exe");
            info.EnvironmentVariables.Clear();
            SetEnvironmentValue(info, "SystemRoot", sysRoot);
            SetEnvironmentValue(info, "WINDIR", windir);
            SetEnvironmentValue(info, "SystemDrive", sysDrive);
            SetEnvironmentValue(info, "ComSpec", comspec);
            SetEnvironmentValue(info, "TEMP", temp);
            SetEnvironmentValue(info, "TMP", tmp);
            SetEnvironmentValue(info, "PATH", Path.Combine(sysRoot, "System32") + ";" + sysRoot);
            SetEnvironmentValue(info, "PATHEXT", ".COM;.EXE;.BAT;.CMD");
            SetEnvironmentValue(info, "NUMBER_OF_PROCESSORS",
                Environment.GetEnvironmentVariable("NUMBER_OF_PROCESSORS"));
            SetEnvironmentValue(info, "PROCESSOR_ARCHITECTURE",
                Environment.GetEnvironmentVariable("PROCESSOR_ARCHITECTURE"));
            SetEnvironmentValue(info, "USERPROFILE",
                Environment.GetEnvironmentVariable("USERPROFILE"));
        }

        static void SetEnvironmentValue(ProcessStartInfo info, string name, string value)
        {
            if (!string.IsNullOrEmpty(value)) info.EnvironmentVariables[name] = value;
        }

        static void ApplySafePythonEnvironment(ProcessStartInfo info)
        {
            var remove = new List<string>();
            foreach (string key in info.EnvironmentVariables.Keys)
            {
                string upper = key.ToUpperInvariant();
                if (upper.StartsWith("PYTHON") || upper == "VIRTUAL_ENV" ||
                    upper == "VIRTUAL_ENV_PROMPT" || upper == "PYENV_VERSION" ||
                    upper == "PYENV_ROOT" || upper.StartsWith("CONDA") ||
                    upper == "_CE_CONDA" || upper == "_CE_M" ||
                    upper == "PIP_TARGET" || upper == "PIP_PREFIX" ||
                    upper == "PIP_ROOT" || upper == "PIP_USER")
                    remove.Add(key);
            }
            foreach (string key in remove) info.EnvironmentVariables.Remove(key);
            info.EnvironmentVariables["PYTHONNOUSERSITE"] = "1";
            info.EnvironmentVariables["PYTHONDONTWRITEBYTECODE"] = "1";
        }

        static string CreateSafeWorkingDirectory(List<string> excludedRoots)
        {
            var bases = new List<string>();
            try { bases.Add(Path.GetTempPath()); } catch { }
            try
            {
                string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
                if (!string.IsNullOrEmpty(local)) bases.Add(local);
            }
            catch { }
            foreach (string rawBase in bases)
            {
                if (string.IsNullOrEmpty(rawBase)) continue;
                string baseDir;
                try { baseDir = Path.GetFullPath(rawBase); }
                catch { continue; }
                string candidate = Path.Combine(baseDir, "AgentBench-safe-" + Guid.NewGuid().ToString("N"));
                if (IsPathInRoots(candidate, excludedRoots)) continue;
                if (IsUnderCurrentDirectory(candidate)) continue;
                FileAttributes existingAttrs;
                if (TryGetEntryAttributes(candidate, out existingAttrs)) continue;
                bool created = false;
                try
                {
                    EnsurePathChainNoReparse(candidate);
                    Directory.CreateDirectory(candidate);
                    created = true;
                    EnsurePathChainNoReparse(candidate);
                    if (!IsNormalDirectory(candidate))
                        throw new InvalidOperationException("安全临时工作目录不是普通目录。");
                    return candidate;
                }
                catch
                {
                    if (created) TryRemoveEmptyDirectory(candidate);
                }
            }
            throw new InstallRejectedException("无法创建安全工作目录，拒绝继续安装。");
        }

        static void CleanupSafeWorkingDirectory(string path)
        {
            if (string.IsNullOrEmpty(path)) return;
            try
            {
                EnsurePathChainNoReparse(path);
                if (IsNormalDirectory(path)) Directory.Delete(path, true);
            }
            catch { }
        }

        static string Quote(string value)
        {
            if (value == null) value = "";
            if (value.Length > 0 && value[value.Length - 1] == '\\') value += "\\";
            return "\"" + value.Replace("\"", "\\\"") + "\"";
        }

        static string TrimDetail(string text)
        {
            if (string.IsNullOrEmpty(text)) return "";
            text = text.Trim();
            return text.Length <= 1200 ? text : text.Substring(text.Length - 1200);
        }

        static int RunProcess(string fileName, string arguments, string workingDir, int timeoutMs,
                              bool minimalEnvironment, out string stdout, out string stderr)
        {
            if (string.IsNullOrEmpty(workingDir))
                throw new InvalidOperationException("拒绝在当前目录运行 Python 子进程。");
            var info = new ProcessStartInfo
            {
                FileName = fileName,
                Arguments = arguments,
                WorkingDirectory = workingDir,
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardOutput = true,
                RedirectStandardError = true,
            };
            if (minimalEnvironment) ApplyMinimalEnvironment(info);
            else ApplySafePythonEnvironment(info);
            var outBuilder = new StringBuilder();
            var errBuilder = new StringBuilder();
            using (var process = new Process { StartInfo = info })
            {
                process.OutputDataReceived += delegate(object sender, DataReceivedEventArgs e)
                {
                    if (e.Data != null) outBuilder.AppendLine(e.Data);
                };
                process.ErrorDataReceived += delegate(object sender, DataReceivedEventArgs e)
                {
                    if (e.Data != null) errBuilder.AppendLine(e.Data);
                };
                process.Start();
                process.BeginOutputReadLine();
                process.BeginErrorReadLine();
                if (!process.WaitForExit(timeoutMs))
                {
                    try { process.Kill(); } catch { }
                    stdout = outBuilder.ToString();
                    stderr = errBuilder.ToString() + "\r\n操作超时。";
                    return -1;
                }
                process.WaitForExit();
                stdout = outBuilder.ToString();
                stderr = errBuilder.ToString();
                return process.ExitCode;
            }
        }

        internal static void WriteErrorLog(string text)
        {
            try
            {
                string path = Path.Combine(Path.GetTempPath(), "AgentBench-install-error.log");
                File.AppendAllText(path, DateTime.UtcNow.ToString("o") + "\r\n" + text + "\r\n\r\n", Utf8NoBom);
            }
            catch { }
        }
    }

    sealed class Options
    {
        public bool Quiet;
        public bool NoShortcut;
        public bool NoLaunch;
        public bool SkipDeps;
        public bool Launch;
        public bool Help;
        public string InstallDir = "";
        public string ShortcutDir = "";
        public string Python = "";

        public static Options Parse(string[] args)
        {
            var o = new Options();
            for (int i = 0; i < args.Length; i++)
            {
                string a = args[i];
                if (a == "--quiet" || a == "/quiet" || a == "/q" || a == "-q") o.Quiet = true;
                else if (a == "--no-shortcut" || a == "/no-shortcut") o.NoShortcut = true;
                else if (a == "--no-launch" || a == "/no-launch") o.NoLaunch = true;
                else if (a == "--skip-deps" || a == "/skip-deps") o.SkipDeps = true;
                else if (a == "--launch" || a == "/launch") o.Launch = true;
                else if (a == "--help" || a == "/?" || a == "-h") o.Help = true;
                else if ((a == "--install-dir" || a == "/install-dir") && i + 1 < args.Length)
                    o.InstallDir = args[++i];
                else if (a.StartsWith("--install-dir="))
                    o.InstallDir = a.Substring("--install-dir=".Length);
                else if ((a == "--shortcut-dir" || a == "/shortcut-dir") && i + 1 < args.Length)
                    o.ShortcutDir = args[++i];
                else if (a.StartsWith("--shortcut-dir="))
                    o.ShortcutDir = a.Substring("--shortcut-dir=".Length);
                else if ((a == "--python" || a == "/python") && i + 1 < args.Length)
                    o.Python = args[++i];
                else if (a.StartsWith("--python="))
                    o.Python = a.Substring("--python=".Length);
                else
                    throw new ArgumentException("未知参数：" + a);
            }
            return o;
        }
    }

    sealed class BenchTheme
    {
        public Color Canvas;
        public Color Surface;
        public Color Sidebar;
        public Color Border;
        public Color Track;
        public Color Accent;
        public Color AccentHover;
        public Color AccentPressed;
        public Color BtnEdge;
        public Color ChipBg;
        public Color InkPrimary;
        public Color InkMuted;
        public Color InkFaint;
        public Color OkGreen;
        public Color OkWash;
        public Color WarnAmber;
        public Color WarnWash;
        public Color ErrorRed;
        public Color ErrorWash;
        public Color DangerHover;
        public Color DangerPressed;

        public static BenchTheme ForCurrentSeason()
        {
            int m = DateTime.Now.Month;
            var t = new BenchTheme
            {
                Surface = Color.White,
                InkPrimary = Color.FromArgb(36, 33, 25),
                InkMuted = Color.FromArgb(70, 63, 51),
                InkFaint = Color.FromArgb(89, 80, 66),
                OkGreen = Color.FromArgb(59, 102, 72),
                OkWash = Color.FromArgb(237, 244, 234),
                WarnAmber = Color.FromArgb(180, 83, 9),
                WarnWash = Color.FromArgb(251, 236, 226),
                ErrorRed = Color.FromArgb(159, 92, 85),
                ErrorWash = Color.FromArgb(248, 237, 234),
                DangerHover = Color.FromArgb(180, 60, 60),
                DangerPressed = Color.FromArgb(150, 44, 44),
            };
            if (m >= 3 && m <= 5)
            {
                // 春 · 苔石新绿
                t.Canvas = Color.FromArgb(248, 251, 245);
                t.Sidebar = Color.FromArgb(237, 242, 230);
                t.Border = Color.FromArgb(205, 217, 190);
                t.Track = Color.FromArgb(222, 231, 211);
                t.Accent = Color.FromArgb(53, 94, 67);
                t.AccentHover = Color.FromArgb(40, 74, 52);
                t.AccentPressed = Color.FromArgb(29, 56, 38);
                t.BtnEdge = Color.FromArgb(111, 146, 121);
                t.ChipBg = Color.FromArgb(228, 239, 224);
                t.OkGreen = Color.FromArgb(53, 94, 67);
            }
            else if (m >= 6 && m <= 8)
            {
                // 夏 · 碧水松青
                t.Canvas = Color.FromArgb(245, 251, 250);
                t.Sidebar = Color.FromArgb(230, 243, 241);
                t.Border = Color.FromArgb(191, 219, 216);
                t.Track = Color.FromArgb(211, 232, 230);
                t.Accent = Color.FromArgb(42, 69, 72);
                t.AccentHover = Color.FromArgb(31, 53, 56);
                t.AccentPressed = Color.FromArgb(22, 39, 41);
                t.BtnEdge = Color.FromArgb(78, 137, 139);
                t.ChipBg = Color.FromArgb(220, 240, 238);
                t.OkGreen = Color.FromArgb(45, 106, 93);
                t.OkWash = Color.FromArgb(231, 245, 242);
            }
            else if (m >= 9 && m <= 11)
            {
                // 秋 · 琥珀赭石
                t.Canvas = Color.FromArgb(253, 249, 243);
                t.Sidebar = Color.FromArgb(248, 238, 226);
                t.Border = Color.FromArgb(230, 208, 182);
                t.Track = Color.FromArgb(241, 225, 204);
                t.Accent = Color.FromArgb(84, 56, 40);
                t.AccentHover = Color.FromArgb(65, 42, 30);
                t.AccentPressed = Color.FromArgb(48, 30, 21);
                t.BtnEdge = Color.FromArgb(163, 112, 68);
                t.ChipBg = Color.FromArgb(244, 230, 212);
            }
            else
            {
                // 冬 · 寒雾岩蓝
                t.Canvas = Color.FromArgb(247, 250, 253);
                t.Sidebar = Color.FromArgb(234, 241, 247);
                t.Border = Color.FromArgb(200, 214, 227);
                t.Track = Color.FromArgb(218, 229, 239);
                t.Accent = Color.FromArgb(35, 71, 92);
                t.AccentHover = Color.FromArgb(26, 54, 71);
                t.AccentPressed = Color.FromArgb(21, 45, 60);
                t.BtnEdge = Color.FromArgb(104, 128, 153);
                t.ChipBg = Color.FromArgb(221, 234, 244);
            }
            return t;
        }
    }

    static class BenchGfx
    {
        [DllImport("dwmapi.dll")]
        static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int attrValue, int attrSize);

        [DllImport("user32.dll")]
        static extern bool ReleaseCapture();

        [DllImport("user32.dll")]
        static extern IntPtr SendMessage(IntPtr hWnd, int msg, int wParam, int lParam);

        public static void ApplyWin11RoundedCorners(IntPtr hwnd)
        {
            try
            {
                int pref = 2; // DWMWCP_ROUND
                DwmSetWindowAttribute(hwnd, 33, ref pref, sizeof(int));
            }
            catch { }
        }

        public static void DragWindow(Form form)
        {
            if (form == null || !form.IsHandleCreated) return;
            try
            {
                ReleaseCapture();
                SendMessage(form.Handle, 0x00A1, 0x0002, 0);
            }
            catch { }
        }

        public static GraphicsPath RoundedRect(RectangleF r, float radius)
        {
            var path = new GraphicsPath();
            float d = radius * 2.0f;
            if (d > r.Width) d = r.Width;
            if (d > r.Height) d = r.Height;
            if (d <= 0.5f)
            {
                path.AddRectangle(r);
                path.CloseFigure();
                return path;
            }
            path.AddArc(r.X, r.Y, d, d, 180, 90);
            path.AddArc(r.Right - d, r.Y, d, d, 270, 90);
            path.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90);
            path.AddArc(r.X, r.Bottom - d, d, d, 90, 90);
            path.CloseFigure();
            return path;
        }

        public static float EaseOutCubic(float t)
        {
            if (t <= 0f) return 0f;
            if (t >= 1f) return 1f;
            float inv = 1f - t;
            return 1f - inv * inv * inv;
        }

        public static Color WithAlpha(Color c, int alpha)
        {
            if (alpha < 0) alpha = 0;
            if (alpha > 255) alpha = 255;
            return Color.FromArgb(alpha, c.R, c.G, c.B);
        }

        public static void PaintRipple(Graphics g, GraphicsPath clipPath, PointF origin, float radius, Color centerColor)
        {
            if (radius < 2f || centerColor.A <= 1) return;
            GraphicsState st = g.Save();
            try
            {
                g.SetClip(clipPath, CombineMode.Intersect);
                RectangleF ell = new RectangleF(origin.X - radius, origin.Y - radius, radius * 2f, radius * 2f);
                using (var gp = new GraphicsPath())
                {
                    gp.AddEllipse(ell);
                    using (var pgb = new PathGradientBrush(gp))
                    {
                        pgb.CenterPoint = origin;
                        pgb.CenterColor = centerColor;
                        pgb.SurroundColors = new Color[] { Color.FromArgb(0, centerColor.R, centerColor.G, centerColor.B) };
                        g.FillEllipse(pgb, ell);
                    }
                }
            }
            finally
            {
                g.Restore(st);
            }
        }

        public static Font MakeUiFont(float sizePt, FontStyle style)
        {
            string[] preferred = new string[] { "HarmonyOS Sans SC", "Segoe UI Variable Text", "Microsoft YaHei UI", "Segoe UI" };
            for (int i = 0; i < preferred.Length; i++)
            {
                try
                {
                    var f = new Font(preferred[i], sizePt, style);
                    if (string.Equals(f.Name, preferred[i], StringComparison.OrdinalIgnoreCase))
                        return f;
                    f.Dispose();
                }
                catch { }
            }
            return new Font("Microsoft YaHei UI", sizePt, style);
        }

        public static Font MakeMonoFont(float sizePt)
        {
            string[] preferred = new string[] { "Cascadia Mono", "Consolas", "Microsoft YaHei UI" };
            for (int i = 0; i < preferred.Length; i++)
            {
                try
                {
                    var f = new Font(preferred[i], sizePt, FontStyle.Regular);
                    if (string.Equals(f.Name, preferred[i], StringComparison.OrdinalIgnoreCase))
                        return f;
                    f.Dispose();
                }
                catch { }
            }
            return new Font("Consolas", sizePt, FontStyle.Regular);
        }

        public static Image LoadEmbeddedImage(string resourceName)
        {
            try
            {
                Assembly asm = Assembly.GetExecutingAssembly();
                using (Stream s = asm.GetManifestResourceStream(resourceName))
                {
                    if (s == null) return null;
                    using (var tmp = Image.FromStream(s))
                    {
                        return new Bitmap(tmp);
                    }
                }
            }
            catch { return null; }
        }

        public static Icon LoadEmbeddedIcon(string resourceName)
        {
            try
            {
                Assembly asm = Assembly.GetExecutingAssembly();
                using (Stream s = asm.GetManifestResourceStream(resourceName))
                {
                    if (s == null) return null;
                    return new Icon(s);
                }
            }
            catch { return null; }
        }
    }

    enum BenchButtonKind { Primary, Outline, DriveChip, WinMin, WinClose }

    sealed class BenchTactileButton : Control
    {
        readonly BenchTheme _theme;
        readonly BenchButtonKind _kind;
        readonly float _scale;
        readonly System.Windows.Forms.Timer _animTimer;
        readonly Stopwatch _clock = new Stopwatch();

        bool _hovered;
        bool _pressed;
        bool _selected;
        float _curScale = 1.0f;
        float _targetScale = 1.0f;

        bool _rippleActive;
        bool _rippleReleasing;
        PointF _rippleOrigin;
        float _rippleMaxRadius;
        long _rippleStartMs;
        long _rippleReleaseMs;

        public bool Selected
        {
            get { return _selected; }
            set { if (_selected != value) { _selected = value; Invalidate(); } }
        }

        public BenchTactileButton(BenchTheme theme, BenchButtonKind kind, float scale)
        {
            _theme = theme;
            _kind = kind;
            _scale = scale;
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer |
                ControlStyles.UserPaint | ControlStyles.ResizeRedraw | ControlStyles.SupportsTransparentBackColor |
                ControlStyles.Selectable, true);
            BackColor = Color.Transparent;
            Cursor = Cursors.Hand;
            TabStop = (kind != BenchButtonKind.WinMin && kind != BenchButtonKind.WinClose);
            _clock.Start();
            _animTimer = new System.Windows.Forms.Timer { Interval = 15 };
            _animTimer.Tick += OnAnimTick;
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                _animTimer.Stop();
                _animTimer.Dispose();
            }
            base.Dispose(disposing);
        }

        float PressScaleTarget()
        {
            if (_kind == BenchButtonKind.WinMin || _kind == BenchButtonKind.WinClose) return 0.92f;
            if (_kind == BenchButtonKind.DriveChip) return 0.985f;
            return 0.968f;
        }

        void StartAnim()
        {
            if (!_animTimer.Enabled) _animTimer.Start();
        }

        void OnAnimTick(object sender, EventArgs e)
        {
            bool needMore = false;
            float diff = _targetScale - _curScale;
            float speed = _pressed ? 0.45f : 0.22f;
            if (Math.Abs(diff) > 0.0015f)
            {
                _curScale += diff * speed;
                needMore = true;
            }
            else
            {
                _curScale = _targetScale;
            }

            if (_rippleActive)
            {
                long now = _clock.ElapsedMilliseconds;
                if (_rippleReleasing && (now - _rippleReleaseMs) >= 240)
                {
                    _rippleActive = false;
                    _rippleReleasing = false;
                }
                else
                {
                    needMore = true;
                }
            }

            Invalidate();
            if (!needMore) _animTimer.Stop();
        }

        protected override void OnMouseEnter(EventArgs e)
        {
            base.OnMouseEnter(e);
            _hovered = true;
            Invalidate();
        }

        protected override void OnMouseLeave(EventArgs e)
        {
            base.OnMouseLeave(e);
            _hovered = false;
            if (_pressed)
            {
                _pressed = false;
                _targetScale = 1.0f;
                if (_rippleActive && !_rippleReleasing)
                {
                    _rippleReleasing = true;
                    _rippleReleaseMs = _clock.ElapsedMilliseconds;
                }
                StartAnim();
            }
            Invalidate();
        }

        protected override void OnMouseDown(MouseEventArgs e)
        {
            base.OnMouseDown(e);
            if (!Enabled || e.Button != MouseButtons.Left) return;
            _pressed = true;
            _targetScale = PressScaleTarget();
            if (_kind != BenchButtonKind.WinMin && _kind != BenchButtonKind.WinClose)
            {
                _rippleActive = true;
                _rippleReleasing = false;
                _rippleOrigin = new PointF(e.X, e.Y);
                float dx = Math.Max(e.X, Width - e.X);
                float dy = Math.Max(e.Y, Height - e.Y);
                _rippleMaxRadius = (float)Math.Sqrt(dx * dx + dy * dy) + 6f;
                _rippleStartMs = _clock.ElapsedMilliseconds;
            }
            StartAnim();
        }

        protected override void OnMouseUp(MouseEventArgs e)
        {
            base.OnMouseUp(e);
            if (_pressed)
            {
                _pressed = false;
                _targetScale = 1.0f;
                if (_rippleActive && !_rippleReleasing)
                {
                    _rippleReleasing = true;
                    _rippleReleaseMs = _clock.ElapsedMilliseconds;
                }
                StartAnim();
            }
        }

        protected override void OnKeyDown(KeyEventArgs e)
        {
            base.OnKeyDown(e);
            if (Enabled && (e.KeyCode == Keys.Space || e.KeyCode == Keys.Enter))
            {
                OnClick(EventArgs.Empty);
                e.Handled = true;
            }
        }

        protected override void OnEnabledChanged(EventArgs e)
        {
            base.OnEnabledChanged(e);
            Cursor = Enabled ? Cursors.Hand : Cursors.Default;
            if (!Enabled)
            {
                _pressed = false;
                _hovered = false;
                _targetScale = 1.0f;
                _curScale = 1.0f;
                _rippleActive = false;
            }
            Invalidate();
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;

            float pad = 1.5f;
            float w = Width - pad * 2f;
            float h = Height - pad * 2f;
            if (w <= 2f || h <= 2f) return;

            float sw = w * _curScale;
            float sh = h * _curScale;
            RectangleF rect = new RectangleF((Width - sw) * 0.5f, (Height - sh) * 0.5f, sw, sh);
            float radius = (_kind == BenchButtonKind.WinMin || _kind == BenchButtonKind.WinClose) ? 6f * _scale : 10f * _scale;

            using (GraphicsPath path = BenchGfx.RoundedRect(rect, radius))
            {
                Color fill = Color.Transparent;
                Color border = Color.Transparent;
                Color fg = _theme.InkPrimary;
                float borderW = 1.0f;

                if (_kind == BenchButtonKind.Primary)
                {
                    if (!Enabled)
                    {
                        fill = _theme.Track;
                        border = _theme.Border;
                        fg = _theme.InkFaint;
                    }
                    else if (_pressed)
                    {
                        fill = _theme.AccentPressed;
                        border = _theme.AccentPressed;
                        fg = Color.White;
                    }
                    else if (_hovered)
                    {
                        fill = _theme.AccentHover;
                        border = _theme.Accent;
                        fg = Color.White;
                    }
                    else
                    {
                        fill = _theme.Accent;
                        border = _theme.AccentPressed;
                        fg = Color.White;
                    }
                }
                else if (_kind == BenchButtonKind.Outline)
                {
                    if (!Enabled)
                    {
                        fill = _theme.Canvas;
                        border = _theme.Border;
                        fg = _theme.InkFaint;
                    }
                    else if (_pressed)
                    {
                        fill = _theme.ChipBg;
                        border = _theme.BtnEdge;
                        fg = _theme.Accent;
                    }
                    else if (_hovered)
                    {
                        fill = _theme.Surface;
                        border = _theme.BtnEdge;
                        fg = _theme.Accent;
                    }
                    else
                    {
                        fill = _theme.Surface;
                        border = _theme.Border;
                        fg = _theme.InkPrimary;
                    }
                }
                else if (_kind == BenchButtonKind.DriveChip)
                {
                    if (_selected)
                    {
                        fill = _theme.ChipBg;
                        border = _theme.Accent;
                        borderW = 1.5f;
                        fg = _theme.InkPrimary;
                    }
                    else if (_pressed)
                    {
                        fill = _theme.ChipBg;
                        border = _theme.BtnEdge;
                        fg = _theme.Accent;
                    }
                    else if (_hovered)
                    {
                        fill = _theme.Surface;
                        border = _theme.BtnEdge;
                        fg = _theme.Accent;
                    }
                    else
                    {
                        fill = _theme.Canvas;
                        border = _theme.Border;
                        fg = _theme.InkMuted;
                    }
                }
                else if (_kind == BenchButtonKind.WinMin)
                {
                    fill = _pressed ? _theme.Border : (_hovered ? _theme.Track : Color.Transparent);
                    fg = _hovered ? _theme.InkPrimary : _theme.InkMuted;
                }
                else if (_kind == BenchButtonKind.WinClose)
                {
                    fill = !Enabled ? Color.Transparent : (_pressed ? _theme.DangerPressed : (_hovered ? _theme.DangerHover : Color.Transparent));
                    fg = !Enabled ? _theme.Border : ((_hovered || _pressed) ? Color.White : _theme.InkMuted);
                }

                if (fill.A > 0)
                {
                    using (var b = new SolidBrush(fill))
                        g.FillPath(b, path);
                }

                if (_rippleActive)
                {
                    long now = _clock.ElapsedMilliseconds;
                    float grow = BenchGfx.EaseOutCubic((now - _rippleStartMs) / 340f);
                    float r = _rippleMaxRadius * (0.08f + 0.92f * grow);
                    float fade = 1f;
                    if (_rippleReleasing)
                    {
                        fade = 1f - Math.Min(1f, (now - _rippleReleaseMs) / 240f);
                    }
                    Color baseTint = (_kind == BenchButtonKind.Primary)
                        ? Color.White
                        : _theme.Accent;
                    int maxAlpha = (_kind == BenchButtonKind.Primary) ? 68 : 38;
                    BenchGfx.PaintRipple(g, path, _rippleOrigin, r, BenchGfx.WithAlpha(baseTint, (int)(maxAlpha * fade)));
                }

                if (_pressed && Enabled && _kind != BenchButtonKind.WinMin && _kind != BenchButtonKind.WinClose)
                {
                    using (var innerPen = new Pen(BenchGfx.WithAlpha(Color.Black, _kind == BenchButtonKind.Primary ? 38 : 20), 1.5f))
                        g.DrawPath(innerPen, path);
                }

                if (border.A > 0)
                {
                    using (var pen = new Pen(border, borderW))
                        g.DrawPath(pen, path);
                }

                if (_kind == BenchButtonKind.WinMin)
                {
                    float cx = rect.X + rect.Width * 0.5f;
                    float cy = rect.Y + rect.Height * 0.5f;
                    float half = 5f * _scale;
                    using (var p = new Pen(fg, 1.4f * _scale))
                    {
                        p.StartCap = LineCap.Round;
                        p.EndCap = LineCap.Round;
                        g.DrawLine(p, cx - half, cy, cx + half, cy);
                    }
                }
                else if (_kind == BenchButtonKind.WinClose)
                {
                    float cx = rect.X + rect.Width * 0.5f;
                    float cy = rect.Y + rect.Height * 0.5f;
                    float half = 4.2f * _scale;
                    using (var p = new Pen(fg, 1.4f * _scale))
                    {
                        p.StartCap = LineCap.Round;
                        p.EndCap = LineCap.Round;
                        g.DrawLine(p, cx - half, cy - half, cx + half, cy + half);
                        g.DrawLine(p, cx + half, cy - half, cx - half, cy + half);
                    }
                }
                else if (_kind == BenchButtonKind.DriveChip)
                {
                    float dotR = 3.2f * _scale;
                    float dotX = rect.X + 12f * _scale;
                    float dotY = rect.Y + rect.Height * 0.5f;
                    using (var db = new SolidBrush(_selected ? _theme.Accent : _theme.Border))
                        g.FillEllipse(db, dotX - dotR, dotY - dotR, dotR * 2f, dotR * 2f);
                    RectangleF textRect = new RectangleF(dotX + dotR + 6f * _scale, rect.Y, rect.Width - (dotX + dotR + 14f * _scale - rect.X), rect.Height);
                    using (var sf = new StringFormat { Alignment = StringAlignment.Near, LineAlignment = StringAlignment.Center, Trimming = StringTrimming.EllipsisCharacter, FormatFlags = StringFormatFlags.NoWrap })
                    using (var tb = new SolidBrush(fg))
                        g.DrawString(Text, Font, tb, textRect, sf);
                }
                else
                {
                    using (var sf = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center, FormatFlags = StringFormatFlags.NoWrap })
                    using (var tb = new SolidBrush(fg))
                        g.DrawString(Text, Font, tb, rect, sf);
                }
            }
        }
    }

    sealed class BenchCheckBox : Control
    {
        readonly BenchTheme _theme;
        readonly float _scale;
        readonly System.Windows.Forms.Timer _animTimer;
        bool _checked;
        bool _hovered;
        bool _pressed;
        float _curScale = 1.0f;
        float _targetScale = 1.0f;

        public event EventHandler CheckedChanged;

        public bool Checked
        {
            get { return _checked; }
            set
            {
                if (_checked != value)
                {
                    _checked = value;
                    Invalidate();
                    if (CheckedChanged != null) CheckedChanged(this, EventArgs.Empty);
                }
            }
        }

        public BenchCheckBox(BenchTheme theme, float scale)
        {
            _theme = theme;
            _scale = scale;
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer |
                ControlStyles.UserPaint | ControlStyles.ResizeRedraw | ControlStyles.SupportsTransparentBackColor |
                ControlStyles.Selectable, true);
            BackColor = Color.Transparent;
            Cursor = Cursors.Hand;
            TabStop = true;
            _animTimer = new System.Windows.Forms.Timer { Interval = 15 };
            _animTimer.Tick += delegate
            {
                float diff = _targetScale - _curScale;
                if (Math.Abs(diff) > 0.0015f) _curScale += diff * (_pressed ? 0.45f : 0.24f);
                else { _curScale = _targetScale; _animTimer.Stop(); }
                Invalidate();
            };
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing) { _animTimer.Stop(); _animTimer.Dispose(); }
            base.Dispose(disposing);
        }

        protected override void OnMouseEnter(EventArgs e) { base.OnMouseEnter(e); _hovered = true; Invalidate(); }
        protected override void OnMouseLeave(EventArgs e)
        {
            base.OnMouseLeave(e);
            _hovered = false;
            if (_pressed) { _pressed = false; _targetScale = 1.0f; _animTimer.Start(); }
            Invalidate();
        }
        protected override void OnMouseDown(MouseEventArgs e)
        {
            base.OnMouseDown(e);
            if (e.Button != MouseButtons.Left) return;
            _pressed = true;
            _targetScale = 0.985f;
            _animTimer.Start();
        }
        protected override void OnMouseUp(MouseEventArgs e)
        {
            base.OnMouseUp(e);
            if (_pressed)
            {
                _pressed = false;
                _targetScale = 1.0f;
                _animTimer.Start();
            }
        }
        protected override void OnClick(EventArgs e)
        {
            base.OnClick(e);
            Checked = !Checked;
        }
        protected override void OnKeyDown(KeyEventArgs e)
        {
            base.OnKeyDown(e);
            if (e.KeyCode == Keys.Space) { Checked = !Checked; e.Handled = true; }
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;

            float sw = (Width - 2f) * _curScale;
            float sh = (Height - 2f) * _curScale;
            RectangleF rowRect = new RectangleF((Width - sw) * 0.5f, (Height - sh) * 0.5f, sw, sh);
            if (_hovered || _pressed)
            {
                using (var rp = BenchGfx.RoundedRect(rowRect, 8f * _scale))
                using (var rb = new SolidBrush(_pressed ? _theme.ChipBg : _theme.Canvas))
                    g.FillPath(rb, rp);
            }

            float boxSize = 17f * _scale;
            float boxX = rowRect.X + 6f * _scale;
            float boxY = rowRect.Y + (rowRect.Height - boxSize) * 0.5f;
            RectangleF boxRect = new RectangleF(boxX, boxY, boxSize, boxSize);
            using (var bp = BenchGfx.RoundedRect(boxRect, 5f * _scale))
            {
                using (var bb = new SolidBrush(_checked ? _theme.Accent : _theme.Surface))
                    g.FillPath(bb, bp);
                using (var pen = new Pen(_checked ? _theme.Accent : (_hovered ? _theme.BtnEdge : _theme.Border), 1.4f))
                    g.DrawPath(pen, bp);
            }
            if (_checked)
            {
                using (var ck = new Pen(Color.White, 2.0f * _scale))
                {
                    ck.StartCap = LineCap.Round;
                    ck.EndCap = LineCap.Round;
                    ck.LineJoin = LineJoin.Round;
                    PointF p1 = new PointF(boxX + boxSize * 0.24f, boxY + boxSize * 0.52f);
                    PointF p2 = new PointF(boxX + boxSize * 0.44f, boxY + boxSize * 0.72f);
                    PointF p3 = new PointF(boxX + boxSize * 0.78f, boxY + boxSize * 0.30f);
                    g.DrawLines(ck, new PointF[] { p1, p2, p3 });
                }
            }

            RectangleF textRect = new RectangleF(boxX + boxSize + 9f * _scale, rowRect.Y, rowRect.Right - (boxX + boxSize + 12f * _scale), rowRect.Height);
            using (var sf = new StringFormat { Alignment = StringAlignment.Near, LineAlignment = StringAlignment.Center, FormatFlags = StringFormatFlags.NoWrap })
            using (var tb = new SolidBrush(_theme.InkPrimary))
                g.DrawString(Text, Font, tb, textRect, sf);
        }
    }

    sealed class BenchCardPanel : Panel
    {
        readonly BenchTheme _theme;
        readonly float _scale;
        public BenchCardPanel(BenchTheme theme, float scale)
        {
            _theme = theme;
            _scale = scale;
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer |
                ControlStyles.UserPaint | ControlStyles.ResizeRedraw, true);
            BackColor = theme.Canvas;
        }
        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            RectangleF r = new RectangleF(0.5f, 0.5f, Width - 1.5f, Height - 1.5f);
            using (var p = BenchGfx.RoundedRect(r, 14f * _scale))
            {
                using (var b = new SolidBrush(_theme.Surface)) g.FillPath(b, p);
                using (var pen = new Pen(_theme.Border, 1.0f)) g.DrawPath(pen, p);
            }
        }
    }

    sealed class BenchPathInput : Panel
    {
        readonly BenchTheme _theme;
        readonly float _scale;
        readonly TextBox _inner;
        bool _focused;

        public TextBox InnerBox { get { return _inner; } }

        public BenchPathInput(BenchTheme theme, float scale)
        {
            _theme = theme;
            _scale = scale;
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer |
                ControlStyles.UserPaint | ControlStyles.ResizeRedraw, true);
            BackColor = theme.Surface;
            _inner = new TextBox
            {
                BorderStyle = BorderStyle.None,
                BackColor = theme.Canvas,
                ForeColor = theme.InkPrimary,
                Font = BenchGfx.MakeMonoFont(9.5f),
            };
            _inner.GotFocus += delegate { _focused = true; Invalidate(); };
            _inner.LostFocus += delegate { _focused = false; Invalidate(); };
            Controls.Add(_inner);
            Resize += delegate { LayoutInner(); };
            Click += delegate { _inner.Focus(); };
        }

        void LayoutInner()
        {
            int padX = (int)Math.Round(10f * _scale);
            int top = Math.Max(2, (Height - _inner.Height) / 2);
            _inner.Location = new Point(padX, top);
            _inner.Width = Math.Max(20, Width - padX * 2);
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            RectangleF r = new RectangleF(0.5f, 0.5f, Width - 1.5f, Height - 1.5f);
            using (var p = BenchGfx.RoundedRect(r, 9f * _scale))
            {
                using (var b = new SolidBrush(_theme.Canvas)) g.FillPath(b, p);
                using (var pen = new Pen(_focused ? _theme.Accent : _theme.Border, _focused ? 1.5f : 1.0f)) g.DrawPath(pen, p);
            }
        }
    }

    sealed class BenchHintBanner : Control
    {
        readonly BenchTheme _theme;
        readonly float _scale;
        Color _bg;
        Color _fg;
        string _glyph = "✓";

        public BenchHintBanner(BenchTheme theme, float scale)
        {
            _theme = theme;
            _scale = scale;
            _bg = theme.OkWash;
            _fg = theme.OkGreen;
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer |
                ControlStyles.UserPaint | ControlStyles.ResizeRedraw, true);
            BackColor = theme.Surface;
        }

        public void SetState(string message, bool isError, bool isWarning)
        {
            Text = message ?? "";
            if (isError) { _bg = _theme.ErrorWash; _fg = _theme.ErrorRed; _glyph = "!"; }
            else if (isWarning) { _bg = _theme.WarnWash; _fg = _theme.WarnAmber; _glyph = "!"; }
            else { _bg = _theme.OkWash; _fg = _theme.OkGreen; _glyph = "✓"; }
            Invalidate();
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;
            RectangleF r = new RectangleF(0.5f, 0.5f, Width - 1.5f, Height - 1.5f);
            using (var p = BenchGfx.RoundedRect(r, 9f * _scale))
            using (var b = new SolidBrush(_bg))
                g.FillPath(b, p);

            float padX = 10f * _scale;
            RectangleF textR = new RectangleF(padX, 2f, Width - padX * 2f, Height - 4f);
            using (var sf = new StringFormat { Alignment = StringAlignment.Near, LineAlignment = StringAlignment.Center, Trimming = StringTrimming.EllipsisCharacter })
            using (var tb = new SolidBrush(_fg))
                g.DrawString(_glyph + "  " + Text, Font, tb, textR, sf);
        }
    }

    sealed class BenchSidebarNav : Control
    {
        readonly BenchTheme _theme;
        readonly float _scale;
        readonly string[] _labels = new string[] { "安装配置", "正在安装", "安装完成" };
        readonly Font _fontRegular;
        readonly Font _fontBold;
        readonly Font _numFont;
        readonly System.Windows.Forms.Timer _animTimer;
        readonly Stopwatch _clock = new Stopwatch();

        int _activeIndex;
        float _pillY;
        float _pillStartY;
        float _pillTargetY;
        long _pillStartMs;
        bool _pillAnimating;

        public BenchSidebarNav(BenchTheme theme, float scale)
        {
            _theme = theme;
            _scale = scale;
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer |
                ControlStyles.UserPaint | ControlStyles.ResizeRedraw, true);
            BackColor = theme.Sidebar;
            _fontRegular = BenchGfx.MakeUiFont(9.5f, FontStyle.Regular);
            _fontBold = BenchGfx.MakeUiFont(9.5f, FontStyle.Bold);
            _numFont = BenchGfx.MakeUiFont(8.2f, FontStyle.Bold);
            _clock.Start();
            _animTimer = new System.Windows.Forms.Timer { Interval = 15 };
            _animTimer.Tick += delegate
            {
                float t = (_clock.ElapsedMilliseconds - _pillStartMs) / 250f;
                if (t >= 1f)
                {
                    _pillY = _pillTargetY;
                    _pillAnimating = false;
                    _animTimer.Stop();
                }
                else
                {
                    _pillY = _pillStartY + (_pillTargetY - _pillStartY) * BenchGfx.EaseOutCubic(t);
                }
                Invalidate();
            };
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                _animTimer.Stop();
                _animTimer.Dispose();
                _fontRegular.Dispose();
                _fontBold.Dispose();
                _numFont.Dispose();
            }
            base.Dispose(disposing);
        }

        float RowStep() { return 44f * _scale; }
        float RowHeight() { return 40f * _scale; }

        public void SetStep(int index)
        {
            if (index < 0) index = 0;
            if (index > 2) index = 2;
            _activeIndex = index;
            _pillStartY = _pillY;
            _pillTargetY = index * RowStep();
            _pillStartMs = _clock.ElapsedMilliseconds;
            _pillAnimating = true;
            if (!_animTimer.Enabled) _animTimer.Start();
            Invalidate();
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;

            float rowH = RowHeight();
            float pillY = _pillAnimating ? _pillY : _activeIndex * RowStep();
            RectangleF pillR = new RectangleF(0.5f, pillY + 0.5f, Width - 1.5f, rowH - 1f);
            using (var pp = BenchGfx.RoundedRect(pillR, 10f * _scale))
            {
                using (var pb = new SolidBrush(_theme.Surface)) g.FillPath(pb, pp);
                using (var ppen = new Pen(_theme.Border, 1.0f)) g.DrawPath(ppen, pp);
            }
            float barW = 3f * _scale;
            float barPadY = 9f * _scale;
            RectangleF barR = new RectangleF(5f * _scale, pillY + barPadY, barW, rowH - barPadY * 2f);
            using (var bp = BenchGfx.RoundedRect(barR, 1.5f * _scale))
            using (var bb = new SolidBrush(_theme.Accent))
                g.FillPath(bb, bp);

            for (int i = 0; i < _labels.Length; i++)
            {
                float y = i * RowStep();
                bool active = (i == _activeIndex);
                bool done = (i < _activeIndex);
                float badgeSize = 20f * _scale;
                float bx = 16f * _scale;
                float by = y + (rowH - badgeSize) * 0.5f;
                RectangleF br = new RectangleF(bx, by, badgeSize, badgeSize);
                Color bBg = active ? _theme.Accent : (done ? _theme.OkWash : _theme.Track);
                Color bFg = active ? Color.White : (done ? _theme.OkGreen : _theme.InkMuted);
                using (var bb = new SolidBrush(bBg)) g.FillEllipse(bb, br);
                using (var sf = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center })
                using (var tb = new SolidBrush(bFg))
                    g.DrawString(done ? "✓" : (i + 1).ToString(), _numFont, tb, br, sf);

                RectangleF tr = new RectangleF(bx + badgeSize + 9f * _scale, y, Width - (bx + badgeSize + 14f * _scale), rowH);
                using (var sf = new StringFormat { Alignment = StringAlignment.Near, LineAlignment = StringAlignment.Center })
                using (var tb = new SolidBrush(active ? _theme.InkPrimary : _theme.InkMuted))
                    g.DrawString(_labels[i], active ? _fontBold : _fontRegular, tb, tr, sf);
            }
        }
    }

    sealed class BenchProgressGauge : Control
    {
        readonly BenchTheme _theme;
        readonly float _scale;
        readonly Font _pctFont;
        readonly Font _statusFont;
        readonly Font _targetFont;
        readonly System.Windows.Forms.Timer _animTimer;

        float _displayPct = 5f;
        float _targetPct = 5f;
        string _statusText = "正在准备安装…";
        string _targetText = "";

        public BenchProgressGauge(BenchTheme theme, float scale)
        {
            _theme = theme;
            _scale = scale;
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer |
                ControlStyles.UserPaint | ControlStyles.ResizeRedraw, true);
            BackColor = theme.Surface;
            _pctFont = BenchGfx.MakeUiFont(12.5f, FontStyle.Bold);
            _statusFont = BenchGfx.MakeUiFont(9.8f, FontStyle.Bold);
            _targetFont = BenchGfx.MakeMonoFont(8.5f);
            _animTimer = new System.Windows.Forms.Timer { Interval = 16 };
            _animTimer.Tick += delegate
            {
                float diff = _targetPct - _displayPct;
                if (Math.Abs(diff) < 0.25f) { _displayPct = _targetPct; _animTimer.Stop(); }
                else { _displayPct += diff * 0.22f; }
                Invalidate();
            };
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                _animTimer.Stop();
                _animTimer.Dispose();
                _pctFont.Dispose();
                _statusFont.Dispose();
                _targetFont.Dispose();
            }
            base.Dispose(disposing);
        }

        public void SetProgress(int percent, string status, string target)
        {
            int clamped = percent < 0 ? 0 : (percent > 100 ? 100 : percent);
            _targetPct = clamped;
            if (status != null) _statusText = status;
            if (target != null) _targetText = target;
            if (!_animTimer.Enabled) _animTimer.Start();
            Invalidate();
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;

            float gaugeSize = 78f * _scale;
            float gx = 4f * _scale;
            float gy = (Height - gaugeSize) * 0.5f;
            float stroke = 6.5f * _scale;
            RectangleF arcR = new RectangleF(gx + stroke * 0.5f, gy + stroke * 0.5f, gaugeSize - stroke, gaugeSize - stroke);

            using (var trackPen = new Pen(_theme.Track, stroke))
            {
                trackPen.StartCap = LineCap.Round;
                trackPen.EndCap = LineCap.Round;
                g.DrawArc(trackPen, arcR, 135f, 270f);
            }
            float sweep = 270f * (_displayPct / 100f);
            if (sweep > 1f)
            {
                using (var valPen = new Pen(_theme.Accent, stroke))
                {
                    valPen.StartCap = LineCap.Round;
                    valPen.EndCap = LineCap.Round;
                    g.DrawArc(valPen, arcR, 135f, sweep);
                }
            }
            RectangleF pctR = new RectangleF(gx, gy, gaugeSize, gaugeSize);
            using (var sf = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center })
            using (var tb = new SolidBrush(_theme.InkPrimary))
                g.DrawString(((int)Math.Round(_displayPct)).ToString() + "%", _pctFont, tb, pctR, sf);

            float rx = gx + gaugeSize + 18f * _scale;
            float rw = Math.Max(40f, Width - rx - 4f * _scale);
            RectangleF stR = new RectangleF(rx, gy + 6f * _scale, rw, 22f * _scale);
            using (var sf = new StringFormat { Alignment = StringAlignment.Near, LineAlignment = StringAlignment.Center, Trimming = StringTrimming.EllipsisCharacter, FormatFlags = StringFormatFlags.NoWrap })
            using (var tb = new SolidBrush(_theme.InkPrimary))
                g.DrawString(_statusText, _statusFont, tb, stR, sf);

            RectangleF tgR = new RectangleF(rx, gy + 30f * _scale, rw, 18f * _scale);
            using (var sf = new StringFormat { Alignment = StringAlignment.Near, LineAlignment = StringAlignment.Center, Trimming = StringTrimming.EllipsisPath, FormatFlags = StringFormatFlags.NoWrap })
            using (var tb = new SolidBrush(_theme.InkFaint))
                g.DrawString(_targetText, _targetFont, tb, tgR, sf);

            float barH = 8f * _scale;
            RectangleF barTrack = new RectangleF(rx, gy + 56f * _scale, rw, barH);
            using (var tp = BenchGfx.RoundedRect(barTrack, barH * 0.5f))
            using (var tb = new SolidBrush(_theme.Track))
                g.FillPath(tb, tp);
            float fillW = Math.Max(barH, rw * (_displayPct / 100f));
            RectangleF barFill = new RectangleF(rx, gy + 56f * _scale, fillW, barH);
            using (var fp = BenchGfx.RoundedRect(barFill, barH * 0.5f))
            using (var fb = new SolidBrush(_theme.Accent))
                g.FillPath(fb, fp);
        }
    }

    sealed class BenchStageList : Control
    {
        readonly BenchTheme _theme;
        readonly float _scale;
        readonly Font _fontRegular;
        readonly Font _fontBold;
        readonly Font _badgeFont;
        readonly string[] _stages;
        int _percent;

        public BenchStageList(BenchTheme theme, float scale, bool bundledPython)
        {
            _theme = theme;
            _scale = scale;
            _stages = new string[]
            {
                "校验目标磁盘与安装目录",
                bundledPython ? "解压程序文件与内置 Python 3.14" : "解压程序文件并准备 Python 运行环境",
                "创建桌面快捷方式并写入配置"
            };
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer |
                ControlStyles.UserPaint | ControlStyles.ResizeRedraw, true);
            BackColor = theme.Surface;
            _fontRegular = BenchGfx.MakeUiFont(9.0f, FontStyle.Regular);
            _fontBold = BenchGfx.MakeUiFont(9.0f, FontStyle.Bold);
            _badgeFont = BenchGfx.MakeUiFont(8.0f, FontStyle.Regular);
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing) { _fontRegular.Dispose(); _fontBold.Dispose(); _badgeFont.Dispose(); }
            base.Dispose(disposing);
        }

        public void SetPercent(int percent)
        {
            _percent = percent;
            Invalidate();
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;

            int activeStage = _percent >= 100 ? 3 : (_percent >= 90 ? 2 : (_percent >= 15 ? 1 : 0));
            float rowH = Height / 3.0f;
            float badgeW = 54f * _scale;
            float badgeH = 20f * _scale;

            for (int i = 0; i < _stages.Length; i++)
            {
                float y = i * rowH;
                bool done = i < activeStage;
                bool active = i == activeStage;
                string prefix = done ? "✓  " : (active ? "●  " : "○  ");
                Color fg = done ? _theme.OkGreen : (active ? _theme.InkPrimary : _theme.InkFaint);
                RectangleF textR = new RectangleF(2f, y, Width - badgeW - 10f * _scale, rowH);
                using (var sf = new StringFormat { Alignment = StringAlignment.Near, LineAlignment = StringAlignment.Center, FormatFlags = StringFormatFlags.NoWrap })
                using (var tb = new SolidBrush(fg))
                    g.DrawString(prefix + _stages[i], active ? _fontBold : _fontRegular, tb, textR, sf);

                RectangleF br = new RectangleF(Width - badgeW - 2f, y + (rowH - badgeH) * 0.5f, badgeW, badgeH);
                Color bBg = done ? _theme.OkWash : (active ? _theme.ChipBg : _theme.Canvas);
                Color bFg = done ? _theme.OkGreen : (active ? _theme.InkPrimary : _theme.InkFaint);
                string bText = done ? "已完成" : (active ? "进行中" : "等待中");
                using (var bp = BenchGfx.RoundedRect(br, badgeH * 0.5f))
                {
                    using (var bb = new SolidBrush(bBg)) g.FillPath(bb, bp);
                    if (!done)
                    {
                        using (var pen = new Pen(_theme.Border, 1.0f)) g.DrawPath(pen, bp);
                    }
                }
                using (var sf = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center })
                using (var tb = new SolidBrush(bFg))
                    g.DrawString(bText, _badgeFont, tb, br, sf);
            }
        }
    }

    sealed class SetupForm : Form
    {
        readonly Options _options;
        readonly BenchTheme _theme;
        readonly float _scale;
        readonly Font _chipFontRegular;
        readonly Font _chipFontBold;
        readonly List<DriveChoice> _drives;
        readonly List<BenchTactileButton> _driveButtons = new List<BenchTactileButton>();
        readonly Image _logoImage;
        readonly Icon _taskbarIcon;

        readonly BenchSidebarNav _sidebarNav;
        readonly Label _titlebarStepLabel;
        readonly BenchTactileButton _winMinBtn;
        readonly BenchTactileButton _winCloseBtn;

        readonly Panel _configPanel;
        readonly Panel _progressPanel;
        readonly Panel _donePanel;

        readonly TextBox _pathBox;
        readonly BenchTactileButton _browseBtn;
        readonly BenchHintBanner _hintBanner;
        readonly BenchCheckBox _chkShortcut;
        readonly BenchCheckBox _chkLaunch;

        readonly BenchProgressGauge _progressGauge;
        readonly BenchStageList _stageList;

        readonly Label _doneDetailPath;
        readonly Label _doneDetailShortcut;
        readonly Label _doneDetailStatus;

        readonly Label _footerNoteLabel;
        readonly BenchTactileButton _openDirBtn;
        readonly BenchTactileButton _launchNowBtn;
        readonly BenchTactileButton _cancelBtn;
        readonly BenchTactileButton _primaryBtn;

        bool _installing;
        bool _completed;
        bool _launched;
        bool _pathValid;
        string _lastValidationMsg = "";
        InstallResult _result;

        public int ExitCode { get; private set; }

        int S(int px) { return (int)Math.Round(px * _scale); }

        protected override CreateParams CreateParams
        {
            get
            {
                CreateParams cp = base.CreateParams;
                cp.Style |= 0x00020000;     // WS_MINIMIZEBOX
                cp.ClassStyle |= 0x00020000; // CS_DROPSHADOW
                return cp;
            }
        }

        public SetupForm(Options options)
        {
            _options = options;
            _theme = BenchTheme.ForCurrentSeason();
            ExitCode = 1602;
            using (Graphics g = CreateGraphics())
            {
                float ratio = g.DpiX / 96.0f;
                _scale = ratio < 1.0f ? 1.0f : (ratio > 3.0f ? 3.0f : ratio);
            }

            _chipFontRegular = BenchGfx.MakeUiFont(8.8f, FontStyle.Regular);
            _chipFontBold = BenchGfx.MakeUiFont(8.8f, FontStyle.Bold);
            _logoImage = BenchGfx.LoadEmbeddedImage("AgentBenchLogo.png");
            _taskbarIcon = BenchGfx.LoadEmbeddedIcon("AgentBenchTaskbar.ico");
            if (_taskbarIcon == null)
            {
                try
                {
                    string exePath = Assembly.GetExecutingAssembly().Location;
                    if (!string.IsNullOrEmpty(exePath) && File.Exists(exePath))
                        _taskbarIcon = Icon.ExtractAssociatedIcon(exePath);
                }
                catch { }
            }

            string version = Program.ReadBundledVersion();
            bool bundledPython = Program.PayloadHasBundledPython();
            _drives = Program.GetAvailableDrives();
            int extraDriveH = _drives.Count > 2 ? S(42) : 0;
            int winW = S(680);
            int winH = S(472) + extraDriveH;
            int sidebarW = S(192);
            int titlebarH = S(38);
            int footerH = S(58);
            int mainW = winW - sidebarW;
            int bodyH = winH - titlebarH - footerH;

            AutoScaleMode = AutoScaleMode.None;
            DoubleBuffered = true;
            Text = "Agent Bench 安装向导";
            FormBorderStyle = FormBorderStyle.None;
            StartPosition = FormStartPosition.CenterScreen;
            ClientSize = new Size(winW, winH);
            BackColor = _theme.Canvas;
            ForeColor = _theme.InkPrimary;
            Font = BenchGfx.MakeUiFont(9.5f, FontStyle.Regular);
            if (_taskbarIcon != null) Icon = _taskbarIcon;

            // --- Left Sidebar (Bench Shell) ---
            var sidebar = new Panel
            {
                Location = new Point(0, 0),
                Size = new Size(sidebarW, winH),
                BackColor = _theme.Sidebar,
            };
            sidebar.Paint += delegate(object sender, PaintEventArgs pe)
            {
                using (var pen = new Pen(_theme.Border, 1.0f))
                    pe.Graphics.DrawLine(pen, sidebar.Width - 1, 0, sidebar.Width - 1, sidebar.Height);
            };

            var brandArea = new Panel
            {
                Location = new Point(S(14), S(16)),
                Size = new Size(sidebarW - S(28), S(44)),
                BackColor = _theme.Sidebar,
            };
            brandArea.MouseDown += delegate(object s, MouseEventArgs me) { if (me.Button == MouseButtons.Left) BenchGfx.DragWindow(this); };

            if (_logoImage != null)
            {
                var logoBox = new Panel
                {
                    Location = new Point(S(2), S(4)),
                    Size = new Size(S(34), S(34)),
                    BackColor = _theme.Sidebar,
                };
                logoBox.Paint += delegate(object s, PaintEventArgs pe)
                {
                    pe.Graphics.InterpolationMode = InterpolationMode.HighQualityBicubic;
                    pe.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
                    pe.Graphics.DrawImage(_logoImage, new Rectangle(0, 0, logoBox.Width, logoBox.Height));
                };
                logoBox.MouseDown += delegate(object s, MouseEventArgs me) { if (me.Button == MouseButtons.Left) BenchGfx.DragWindow(this); };
                brandArea.Controls.Add(logoBox);
            }
            int brandTextX = _logoImage != null ? S(44) : S(4);
            var brandTitle = new Label
            {
                Location = new Point(brandTextX, S(3)),
                Size = new Size(brandArea.Width - brandTextX, S(21)),
                Text = "Agent Bench",
                Font = BenchGfx.MakeUiFont(10.5f, FontStyle.Bold),
                ForeColor = _theme.InkPrimary,
                BackColor = _theme.Sidebar,
            };
            brandTitle.MouseDown += delegate(object s, MouseEventArgs me) { if (me.Button == MouseButtons.Left) BenchGfx.DragWindow(this); };
            var brandVer = new Label
            {
                Location = new Point(brandTextX, S(24)),
                Size = new Size(brandArea.Width - brandTextX, S(18)),
                Text = string.IsNullOrEmpty(version) ? "安装向导" : "v" + version + " 安装向导",
                Font = BenchGfx.MakeUiFont(8.0f, FontStyle.Regular),
                ForeColor = _theme.InkFaint,
                BackColor = _theme.Sidebar,
            };
            brandVer.MouseDown += delegate(object s, MouseEventArgs me) { if (me.Button == MouseButtons.Left) BenchGfx.DragWindow(this); };
            brandArea.Controls.Add(brandTitle);
            brandArea.Controls.Add(brandVer);
            sidebar.Controls.Add(brandArea);

            _sidebarNav = new BenchSidebarNav(_theme, _scale)
            {
                Location = new Point(S(12), S(74)),
                Size = new Size(sidebarW - S(24), S(136)),
            };
            sidebar.Controls.Add(_sidebarNav);

            var sideDivider = new Panel
            {
                Location = new Point(S(16), winH - S(74)),
                Size = new Size(sidebarW - S(32), 1),
                BackColor = _theme.Border,
            };
            sidebar.Controls.Add(sideDivider);

            var sideMeta = new Label
            {
                Location = new Point(S(16), winH - S(64)),
                Size = new Size(sidebarW - S(32), S(50)),
                Text = bundledPython ? "独立 Python 3.14\r\n免配置部署 · 约 180 MB" : "本地运行环境配置\r\n自动创建桌面快捷方式",
                Font = BenchGfx.MakeUiFont(8.0f, FontStyle.Regular),
                ForeColor = _theme.InkFaint,
                BackColor = _theme.Sidebar,
            };
            sidebar.Controls.Add(sideMeta);
            Controls.Add(sidebar);

            // --- Top Minimal Titlebar (Right Column) ---
            var titlebar = new Panel
            {
                Location = new Point(sidebarW, 0),
                Size = new Size(mainW, titlebarH),
                BackColor = _theme.Canvas,
            };
            titlebar.MouseDown += delegate(object s, MouseEventArgs me) { if (me.Button == MouseButtons.Left) BenchGfx.DragWindow(this); };

            _titlebarStepLabel = new Label
            {
                Location = new Point(S(22), S(10)),
                Size = new Size(mainW - S(104), S(20)),
                Text = "步骤 1 / 3 · 配置安装位置",
                Font = BenchGfx.MakeUiFont(8.5f, FontStyle.Bold),
                ForeColor = _theme.InkFaint,
                BackColor = _theme.Canvas,
            };
            _titlebarStepLabel.MouseDown += delegate(object s, MouseEventArgs me) { if (me.Button == MouseButtons.Left) BenchGfx.DragWindow(this); };
            titlebar.Controls.Add(_titlebarStepLabel);

            _winCloseBtn = new BenchTactileButton(_theme, BenchButtonKind.WinClose, _scale)
            {
                Location = new Point(mainW - S(40), S(7)),
                Size = new Size(S(30), S(24)),
            };
            _winCloseBtn.Click += delegate { if (!_installing) Close(); };
            _winMinBtn = new BenchTactileButton(_theme, BenchButtonKind.WinMin, _scale)
            {
                Location = new Point(mainW - S(74), S(7)),
                Size = new Size(S(30), S(24)),
            };
            _winMinBtn.Click += delegate { WindowState = FormWindowState.Minimized; };
            titlebar.Controls.Add(_winMinBtn);
            titlebar.Controls.Add(_winCloseBtn);
            Controls.Add(titlebar);

            int marginX = S(22);
            int contentW = mainW - marginX * 2;

            // --- Page 1: Configuration ---
            _configPanel = new Panel
            {
                Location = new Point(sidebarW, titlebarH),
                Size = new Size(mainW, bodyH),
                BackColor = _theme.Canvas,
            };
            var cfgHead = new Label
            {
                Location = new Point(marginX, S(2)),
                Size = new Size(contentW, S(26)),
                Text = "选择安装位置",
                Font = BenchGfx.MakeUiFont(13.0f, FontStyle.Bold),
                ForeColor = _theme.InkPrimary,
            };
            var cfgSub = new Label
            {
                Location = new Point(marginX, S(29)),
                Size = new Size(contentW, S(20)),
                Text = "支持任意磁盘快速部署，自动配置本地环境与桌面快捷方式",
                Font = BenchGfx.MakeUiFont(8.6f, FontStyle.Regular),
                ForeColor = _theme.InkFaint,
            };
            _configPanel.Controls.Add(cfgHead);
            _configPanel.Controls.Add(cfgSub);

            int driveAreaH = _drives.Count > 2 ? S(82) : S(40);
            int card1H = S(178) + extraDriveH;
            var card1 = new BenchCardPanel(_theme, _scale)
            {
                Location = new Point(marginX, S(58)),
                Size = new Size(contentW, card1H),
            };
            int cPad = S(16);
            int cInnerW = contentW - cPad * 2;
            int cy = S(14);

            var driveTitle = new Label
            {
                Location = new Point(cPad, cy),
                Size = new Size(cInnerW, S(20)),
                Text = "目标磁盘",
                Font = BenchGfx.MakeUiFont(9.0f, FontStyle.Bold),
                ForeColor = _theme.InkPrimary,
                BackColor = _theme.Surface,
            };
            card1.Controls.Add(driveTitle);
            cy += S(24);

            var driveFlow = new FlowLayoutPanel
            {
                Location = new Point(cPad, cy),
                Size = new Size(cInnerW, driveAreaH),
                BackColor = _theme.Surface,
                FlowDirection = FlowDirection.LeftToRight,
                WrapContents = true,
                AutoScroll = _drives.Count > 4,
                Margin = new Padding(0),
                Padding = new Padding(0),
            };
            foreach (DriveChoice drive in _drives)
            {
                DriveChoice captured = drive;
                string letter = drive.Root.Substring(0, 2).ToUpperInvariant();
                string tag = drive.IsSystem ? "系统盘" : (drive.IsFixed ? "非系统盘" : "移动盘");
                string text = string.Format("{0} {1} · 余 {2}", letter, tag, Program.FormatBytes(drive.FreeBytes));
                int chipW = Math.Max(S(168), Math.Min(cInnerW / 2 - S(6), S(200)));
                var btn = new BenchTactileButton(_theme, BenchButtonKind.DriveChip, _scale)
                {
                    Size = new Size(chipW, S(34)),
                    Margin = new Padding(0, 0, S(8), S(6)),
                    Font = _chipFontRegular,
                    Text = text,
                    Tag = captured.Root,
                };
                btn.Click += delegate
                {
                    _pathBox.Text = Program.DefaultInstallDirForDrive(captured.Root);
                };
                _driveButtons.Add(btn);
                driveFlow.Controls.Add(btn);
            }
            card1.Controls.Add(driveFlow);
            cy += driveAreaH + S(8);

            var dirTitle = new Label
            {
                Location = new Point(cPad, cy),
                Size = new Size(cInnerW, S(20)),
                Text = "安装目录",
                Font = BenchGfx.MakeUiFont(9.0f, FontStyle.Bold),
                ForeColor = _theme.InkPrimary,
                BackColor = _theme.Surface,
            };
            card1.Controls.Add(dirTitle);
            cy += S(24);

            int browseW = S(82);
            int gap = S(8);
            var pathInput = new BenchPathInput(_theme, _scale)
            {
                Location = new Point(cPad, cy),
                Size = new Size(cInnerW - browseW - gap, S(34)),
            };
            _pathBox = pathInput.InnerBox;
            _browseBtn = new BenchTactileButton(_theme, BenchButtonKind.Outline, _scale)
            {
                Location = new Point(cPad + cInnerW - browseW, cy),
                Size = new Size(browseW, S(34)),
                Text = "浏览…",
                Font = BenchGfx.MakeUiFont(9.0f, FontStyle.Bold),
            };
            _browseBtn.Click += OnBrowseClicked;
            card1.Controls.Add(pathInput);
            card1.Controls.Add(_browseBtn);
            cy += S(42);

            _hintBanner = new BenchHintBanner(_theme, _scale)
            {
                Location = new Point(cPad, cy),
                Size = new Size(cInnerW, S(34)),
                Font = BenchGfx.MakeUiFont(8.4f, FontStyle.Regular),
            };
            card1.Controls.Add(_hintBanner);
            _configPanel.Controls.Add(card1);

            var card2 = new BenchCardPanel(_theme, _scale)
            {
                Location = new Point(marginX, S(58) + card1H + S(12)),
                Size = new Size(contentW, S(78)),
            };
            _chkShortcut = new BenchCheckBox(_theme, _scale)
            {
                Location = new Point(S(10), S(9)),
                Size = new Size(contentW - S(20), S(28)),
                Text = "自动创建桌面快捷方式（Agent Bench）",
                Checked = !_options.NoShortcut,
                Font = BenchGfx.MakeUiFont(9.0f, FontStyle.Regular),
            };
            _chkShortcut.CheckedChanged += delegate { RefreshPathValidation(); };
            _chkLaunch = new BenchCheckBox(_theme, _scale)
            {
                Location = new Point(S(10), S(41)),
                Size = new Size(contentW - S(20), S(28)),
                Text = "安装完成后立即启动 Agent Bench",
                Checked = !_options.NoLaunch,
                Font = BenchGfx.MakeUiFont(9.0f, FontStyle.Regular),
            };
            card2.Controls.Add(_chkShortcut);
            card2.Controls.Add(_chkLaunch);
            _configPanel.Controls.Add(card2);
            Controls.Add(_configPanel);

            // --- Page 2: Installing Progress ---
            _progressPanel = new Panel
            {
                Location = new Point(sidebarW, titlebarH),
                Size = new Size(mainW, bodyH),
                BackColor = _theme.Canvas,
                Visible = false,
            };
            var progHead = new Label
            {
                Location = new Point(marginX, S(2)),
                Size = new Size(contentW, S(26)),
                Text = "正在安装 Agent Bench",
                Font = BenchGfx.MakeUiFont(13.0f, FontStyle.Bold),
                ForeColor = _theme.InkPrimary,
            };
            var progSub = new Label
            {
                Location = new Point(marginX, S(29)),
                Size = new Size(contentW, S(20)),
                Text = "正在写入程序文件并校验本地运行环境，请稍候…",
                Font = BenchGfx.MakeUiFont(8.6f, FontStyle.Regular),
                ForeColor = _theme.InkFaint,
            };
            _progressPanel.Controls.Add(progHead);
            _progressPanel.Controls.Add(progSub);

            var progHeroCard = new BenchCardPanel(_theme, _scale)
            {
                Location = new Point(marginX, S(60)),
                Size = new Size(contentW, S(116)),
            };
            _progressGauge = new BenchProgressGauge(_theme, _scale)
            {
                Location = new Point(S(16), S(14)),
                Size = new Size(contentW - S(32), S(88)),
            };
            progHeroCard.Controls.Add(_progressGauge);
            _progressPanel.Controls.Add(progHeroCard);

            var stageCard = new BenchCardPanel(_theme, _scale)
            {
                Location = new Point(marginX, S(190)),
                Size = new Size(contentW, S(118)),
            };
            _stageList = new BenchStageList(_theme, _scale, bundledPython)
            {
                Location = new Point(S(16), S(12)),
                Size = new Size(contentW - S(32), S(94)),
            };
            stageCard.Controls.Add(_stageList);
            _progressPanel.Controls.Add(stageCard);
            Controls.Add(_progressPanel);

            // --- Page 3: Done ---
            _donePanel = new Panel
            {
                Location = new Point(sidebarW, titlebarH),
                Size = new Size(mainW, bodyH),
                BackColor = _theme.Canvas,
                Visible = false,
            };
            var doneBadge = new Panel
            {
                Location = new Point(marginX, S(4)),
                Size = new Size(S(38), S(38)),
                BackColor = _theme.Canvas,
            };
            doneBadge.Paint += delegate(object s, PaintEventArgs pe)
            {
                Graphics g = pe.Graphics;
                g.SmoothingMode = SmoothingMode.AntiAlias;
                using (var p = BenchGfx.RoundedRect(new RectangleF(0.5f, 0.5f, doneBadge.Width - 1.5f, doneBadge.Height - 1.5f), 11f * _scale))
                using (var b = new SolidBrush(_theme.OkWash))
                    g.FillPath(b, p);
                using (var pen = new Pen(_theme.OkGreen, 2.4f * _scale))
                {
                    pen.StartCap = LineCap.Round;
                    pen.EndCap = LineCap.Round;
                    pen.LineJoin = LineJoin.Round;
                    g.DrawLines(pen, new PointF[]
                    {
                        new PointF(doneBadge.Width * 0.28f, doneBadge.Height * 0.52f),
                        new PointF(doneBadge.Width * 0.45f, doneBadge.Height * 0.69f),
                        new PointF(doneBadge.Width * 0.74f, doneBadge.Height * 0.33f)
                    });
                }
            };
            var doneHead = new Label
            {
                Location = new Point(marginX + S(50), S(2)),
                Size = new Size(contentW - S(50), S(24)),
                Text = "安装完成",
                Font = BenchGfx.MakeUiFont(13.0f, FontStyle.Bold),
                ForeColor = _theme.InkPrimary,
            };
            var doneSub = new Label
            {
                Location = new Point(marginX + S(50), S(26)),
                Size = new Size(contentW - S(50), S(20)),
                Text = "Agent Bench 已准备就绪，可以立即开始使用",
                Font = BenchGfx.MakeUiFont(8.6f, FontStyle.Regular),
                ForeColor = _theme.InkFaint,
            };
            _donePanel.Controls.Add(doneBadge);
            _donePanel.Controls.Add(doneHead);
            _donePanel.Controls.Add(doneSub);

            var doneCard = new BenchCardPanel(_theme, _scale)
            {
                Location = new Point(marginX, S(60)),
                Size = new Size(contentW, S(218)),
            };
            int dy = S(16);
            var k1 = new Label { Location = new Point(S(16), dy), Size = new Size(contentW - S(32), S(18)), Text = "安装位置", Font = BenchGfx.MakeUiFont(8.2f, FontStyle.Bold), ForeColor = _theme.InkFaint, BackColor = _theme.Surface };
            dy += S(20);
            _doneDetailPath = new Label { Location = new Point(S(16), dy), Size = new Size(contentW - S(32), S(40)), Font = BenchGfx.MakeMonoFont(8.8f), ForeColor = _theme.InkPrimary, BackColor = _theme.Surface };
            dy += S(46);
            var k2 = new Label { Location = new Point(S(16), dy), Size = new Size(contentW - S(32), S(18)), Text = "桌面快捷方式", Font = BenchGfx.MakeUiFont(8.2f, FontStyle.Bold), ForeColor = _theme.InkFaint, BackColor = _theme.Surface };
            dy += S(20);
            _doneDetailShortcut = new Label { Location = new Point(S(16), dy), Size = new Size(contentW - S(32), S(36)), Font = BenchGfx.MakeMonoFont(8.8f), ForeColor = _theme.InkPrimary, BackColor = _theme.Surface };
            dy += S(44);
            var k3 = new Label { Location = new Point(S(16), dy), Size = new Size(contentW - S(32), S(18)), Text = "运行状态", Font = BenchGfx.MakeUiFont(8.2f, FontStyle.Bold), ForeColor = _theme.InkFaint, BackColor = _theme.Surface };
            dy += S(20);
            _doneDetailStatus = new Label { Location = new Point(S(16), dy), Size = new Size(contentW - S(32), S(28)), Font = BenchGfx.MakeUiFont(9.0f, FontStyle.Bold), ForeColor = _theme.OkGreen, BackColor = _theme.Surface };
            doneCard.Controls.Add(k1);
            doneCard.Controls.Add(_doneDetailPath);
            doneCard.Controls.Add(k2);
            doneCard.Controls.Add(_doneDetailShortcut);
            doneCard.Controls.Add(k3);
            doneCard.Controls.Add(_doneDetailStatus);
            _donePanel.Controls.Add(doneCard);
            Controls.Add(_donePanel);

            // --- Footer (Right Column) ---
            var footer = new Panel
            {
                Location = new Point(sidebarW, winH - footerH),
                Size = new Size(mainW, footerH),
                BackColor = _theme.Sidebar,
            };
            footer.Paint += delegate(object s, PaintEventArgs pe)
            {
                using (var pen = new Pen(_theme.Border, 1.0f))
                    pe.Graphics.DrawLine(pen, 0, 0, footer.Width, 0);
            };

            _footerNoteLabel = new Label
            {
                Location = new Point(marginX, S(20)),
                Size = new Size(S(210), S(20)),
                Text = bundledPython ? "按所选路径完成独立部署" : "将按所选路径完成安装",
                Font = BenchGfx.MakeUiFont(8.4f, FontStyle.Regular),
                ForeColor = _theme.InkFaint,
                BackColor = _theme.Sidebar,
            };
            footer.Controls.Add(_footerNoteLabel);

            int btnY = S(12);
            _openDirBtn = new BenchTactileButton(_theme, BenchButtonKind.Outline, _scale)
            {
                Location = new Point(marginX, btnY),
                Size = new Size(S(112), S(34)),
                Text = "打开安装目录",
                Font = BenchGfx.MakeUiFont(8.8f, FontStyle.Bold),
                Visible = false,
            };
            _openDirBtn.Click += OnOpenDirClicked;
            footer.Controls.Add(_openDirBtn);

            int primaryW = S(112);
            int cancelW = S(84);
            int primaryX = mainW - marginX - primaryW;
            int cancelX = primaryX - S(10) - cancelW;

            _primaryBtn = new BenchTactileButton(_theme, BenchButtonKind.Primary, _scale)
            {
                Location = new Point(primaryX, btnY),
                Size = new Size(primaryW, S(34)),
                Text = "立即安装",
                Font = BenchGfx.MakeUiFont(9.2f, FontStyle.Bold),
            };
            _primaryBtn.Click += OnPrimaryClicked;

            _cancelBtn = new BenchTactileButton(_theme, BenchButtonKind.Outline, _scale)
            {
                Location = new Point(cancelX, btnY),
                Size = new Size(cancelW, S(34)),
                Text = "取消",
                Font = BenchGfx.MakeUiFont(9.0f, FontStyle.Bold),
            };
            _cancelBtn.Click += delegate { if (!_installing) Close(); };

            _launchNowBtn = new BenchTactileButton(_theme, BenchButtonKind.Outline, _scale)
            {
                Location = new Point(primaryX - S(10) - S(104), btnY),
                Size = new Size(S(104), S(34)),
                Text = "立即启动",
                Font = BenchGfx.MakeUiFont(9.0f, FontStyle.Bold),
                Visible = false,
            };
            _launchNowBtn.Click += OnLaunchNowClicked;

            footer.Controls.Add(_launchNowBtn);
            footer.Controls.Add(_cancelBtn);
            footer.Controls.Add(_primaryBtn);
            Controls.Add(footer);

            // Initial install path
            string initialDir = string.IsNullOrEmpty(_options.InstallDir)
                ? Program.DefaultSystemInstallDir()
                : Environment.ExpandEnvironmentVariables(_options.InstallDir.Trim());
            _pathBox.TextChanged += delegate { RefreshPathValidation(); };
            _pathBox.Text = initialDir;
            RefreshPathValidation();
        }

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            BenchGfx.ApplyWin11RoundedCorners(Handle);
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            base.OnPaint(e);
            using (var pen = new Pen(_theme.Border, 1.0f))
                e.Graphics.DrawRectangle(pen, 0, 0, ClientSize.Width - 1, ClientSize.Height - 1);
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                if (_chipFontRegular != null) _chipFontRegular.Dispose();
                if (_chipFontBold != null) _chipFontBold.Dispose();
                if (_logoImage != null) _logoImage.Dispose();
                if (_taskbarIcon != null) _taskbarIcon.Dispose();
            }
            base.Dispose(disposing);
        }

        protected override bool ProcessCmdKey(ref Message msg, Keys keyData)
        {
            if (keyData == Keys.Escape && !_installing)
            {
                Close();
                return true;
            }
            if (keyData == Keys.Enter && !_installing && _primaryBtn.Enabled)
            {
                OnPrimaryClicked(this, EventArgs.Empty);
                return true;
            }
            return base.ProcessCmdKey(ref msg, keyData);
        }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            if (_installing && e.CloseReason == CloseReason.UserClosing)
            {
                e.Cancel = true;
                return;
            }
            base.OnFormClosing(e);
        }

        void OnBrowseClicked(object sender, EventArgs e)
        {
            using (var dlg = new FolderBrowserDialog())
            {
                dlg.Description = "选择 Agent Bench 的安装盘或安装目录（可新建文件夹）";
                dlg.ShowNewFolderButton = true;
                string nearest = Program.FindNearestExistingDirectory(_pathBox.Text);
                if (!string.IsNullOrEmpty(nearest))
                    dlg.SelectedPath = nearest;
                if (dlg.ShowDialog(this) == DialogResult.OK && !string.IsNullOrEmpty(dlg.SelectedPath))
                {
                    _pathBox.Text = Program.NormalizeBrowsedDirectory(dlg.SelectedPath);
                }
            }
        }

        void RefreshPathValidation()
        {
            string raw = _pathBox.Text;
            var previewOptions = new Options
            {
                Quiet = false,
                NoShortcut = !_chkShortcut.Checked,
                NoLaunch = !_chkLaunch.Checked,
                SkipDeps = _options.SkipDeps,
                ShortcutDir = _options.ShortcutDir,
                Python = _options.Python,
                InstallDir = raw,
            };
            bool isError, isWarning;
            string msg = Program.PreviewTargetValidation(raw, previewOptions, out isError, out isWarning);
            _pathValid = !isError;
            _lastValidationMsg = msg;
            _hintBanner.SetState(msg, isError, isWarning);
            if (!_installing && !_completed)
            {
                _primaryBtn.Enabled = _pathValid;
            }
            UpdateDriveHighlights(raw);
        }

        void UpdateDriveHighlights(string rawPath)
        {
            string activeRoot = "";
            try
            {
                if (!string.IsNullOrEmpty(rawPath) && rawPath.Trim().Length >= 2 && rawPath.Trim()[1] == ':')
                    activeRoot = rawPath.Trim().Substring(0, 2).ToUpperInvariant() + "\\";
            }
            catch { }
            foreach (BenchTactileButton btn in _driveButtons)
            {
                string root = btn.Tag as string;
                bool selected = !string.IsNullOrEmpty(activeRoot) &&
                    string.Equals(root, activeRoot, StringComparison.OrdinalIgnoreCase);
                btn.Selected = selected;
                btn.Font = selected ? _chipFontBold : _chipFontRegular;
            }
        }

        void OnPrimaryClicked(object sender, EventArgs e)
        {
            if (_completed)
            {
                Close();
                return;
            }
            if (_installing) return;
            RefreshPathValidation();
            if (!_pathValid)
            {
                MessageBox.Show(_lastValidationMsg, "Agent Bench 安装程序",
                    MessageBoxButtons.OK, MessageBoxIcon.Warning);
                _pathBox.Focus();
                return;
            }
            StartInstallation();
        }

        void StartInstallation()
        {
            _options.InstallDir = _pathBox.Text.Trim();
            _options.NoShortcut = !_chkShortcut.Checked;
            _options.NoLaunch = !_chkLaunch.Checked;

            _installing = true;
            _configPanel.Visible = false;
            _donePanel.Visible = false;
            _progressPanel.Visible = true;
            _sidebarNav.SetStep(1);
            _titlebarStepLabel.Text = "步骤 2 / 3 · 正在执行部署";
            _footerNoteLabel.Text = "安装期间请勿关闭窗口";
            _progressGauge.SetProgress(5, "正在校验目标磁盘与安装目录…", _options.InstallDir);
            _stageList.SetPercent(5);

            _primaryBtn.Enabled = false;
            _primaryBtn.Text = "安装中…";
            _cancelBtn.Enabled = false;
            _winCloseBtn.Enabled = false;

            var worker = new Thread(RunInstallWorker);
            worker.IsBackground = true;
            worker.SetApartmentState(ApartmentState.STA);
            worker.Start();
        }

        void RunInstallWorker()
        {
            try
            {
                InstallResult result = Program.ExecuteInstall(_options, delegate(int percent, string status)
                {
                    if (IsDisposed || !IsHandleCreated) return;
                    try
                    {
                        BeginInvoke((Action)delegate
                        {
                            if (IsDisposed) return;
                            int clamped = percent < 0 ? 0 : (percent > 100 ? 100 : percent);
                            _progressGauge.SetProgress(clamped, status, _options.InstallDir);
                            _stageList.SetPercent(clamped);
                        });
                    }
                    catch { }
                });
                if (!IsDisposed && IsHandleCreated)
                {
                    BeginInvoke((Action)delegate { OnInstallSucceeded(result); });
                }
            }
            catch (Exception ex)
            {
                if (!(ex is InstallRejectedException)) Program.WriteErrorLog(ex.ToString());
                if (!IsDisposed && IsHandleCreated)
                {
                    BeginInvoke((Action)delegate { OnInstallFailed(ex); });
                }
            }
        }

        void OnInstallSucceeded(InstallResult result)
        {
            _installing = false;
            _completed = true;
            _result = result;
            ExitCode = 0;
            _winCloseBtn.Enabled = true;

            string launchNote = "就绪，可通过桌面快捷方式随时启动。";
            if (!_options.NoLaunch && !string.IsNullOrEmpty(result.LaunchExe))
            {
                try
                {
                    Program.Launch(result.InstallDir, result.LaunchExe, result.RequestedDir, result.ExcludedRoots);
                    _launched = true;
                    launchNote = "已自动启动 Agent Bench。";
                }
                catch (Exception ex)
                {
                    launchNote = "安装成功，但自动启动失败：" + ex.Message;
                }
            }

            if (result.Isolated)
            {
                string verNote = !string.IsNullOrEmpty(result.PreviousVersion)
                    ? "（已保留原目录 " + result.PreviousVersion + "，新版本 " + result.NewVersion + " 已安全隔离安装到此目录）"
                    : "（原目录非空，已安全隔离到此目录）";
                _doneDetailPath.Text = result.InstallDir + "\r\n" + verNote;
            }
            else
            {
                _doneDetailPath.Text = result.InstallDir;
            }
            _doneDetailShortcut.Text = string.IsNullOrEmpty(result.ShortcutPath)
                ? "未创建（已取消勾选）"
                : result.ShortcutPath + (result.Isolated ? "（新版独立快捷方式，请使用此快捷方式启动新版本）" : "");
            _doneDetailStatus.Text = launchNote;

            _progressPanel.Visible = false;
            _donePanel.Visible = true;
            _sidebarNav.SetStep(2);
            _titlebarStepLabel.Text = "步骤 3 / 3 · 部署已完成";
            _footerNoteLabel.Visible = false;
            _openDirBtn.Visible = true;
            _cancelBtn.Visible = false;
            _launchNowBtn.Visible = !_launched && !string.IsNullOrEmpty(result.LaunchExe);

            _primaryBtn.Text = "完成";
            _primaryBtn.Enabled = true;
            _primaryBtn.Focus();
        }

        void OnInstallFailed(Exception ex)
        {
            _installing = false;
            _winCloseBtn.Enabled = true;
            _progressPanel.Visible = false;
            _configPanel.Visible = true;
            _sidebarNav.SetStep(0);
            _titlebarStepLabel.Text = "步骤 1 / 3 · 配置安装位置";
            _footerNoteLabel.Text = "按所选路径完成独立部署";
            _cancelBtn.Enabled = true;
            _primaryBtn.Text = "立即安装";
            RefreshPathValidation();
            MessageBox.Show("安装失败：\r\n" + Program.DescribeFriendlyError(ex),
                "Agent Bench 安装程序", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }

        void OnOpenDirClicked(object sender, EventArgs e)
        {
            if (_result == null || string.IsNullOrEmpty(_result.InstallDir)) return;
            try
            {
                Process.Start(new ProcessStartInfo
                {
                    FileName = "explorer.exe",
                    Arguments = "\"" + _result.InstallDir + "\"",
                    UseShellExecute = true,
                });
            }
            catch { }
        }

        void OnLaunchNowClicked(object sender, EventArgs e)
        {
            if (_result == null || string.IsNullOrEmpty(_result.LaunchExe)) return;
            try
            {
                Program.Launch(_result.InstallDir, _result.LaunchExe, _result.RequestedDir, _result.ExcludedRoots);
                _launched = true;
                _launchNowBtn.Visible = false;
                Close();
            }
            catch (Exception ex)
            {
                MessageBox.Show("启动失败：\r\n" + ex.Message, "Agent Bench 安装程序",
                    MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
        }
    }
}
