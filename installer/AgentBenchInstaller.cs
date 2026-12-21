using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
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

        internal static InstallResult ExecuteInstall(Options o, Action<int, string> onProgress)
        {
            string requestedDir = ResolveInstallDir(o);
            string installDir = requestedDir;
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
                    plannedShortcut = PreflightShortcut(o, requestedDir, installDir);
                }
                catch (Exception ex)
                {
                    if (ex is InstallRejectedException) throw;
                    throw new InstallRejectedException(ex.Message);
                }
                preflightPassed = true;
                if (!string.Equals(installDir, requestedDir, StringComparison.OrdinalIgnoreCase))
                    Report(onProgress, 10, "原目录非空，为保护已有文件已隔离到新目录：" + installDir);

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
                WriteInstallInfo(installDir, requestedDir, shortcutPath, launchExe);
                Report(onProgress, 100, "安装完成。");

                return new InstallResult
                {
                    InstallDir = installDir,
                    RequestedDir = requestedDir,
                    ShortcutPath = shortcutPath,
                    LaunchExe = launchExe,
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

        static string SelectShortcutPath(string shortcutDir)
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
            return SelectShortcutPath(shortcutDir);
        }

        static string PreflightShortcut(Options o, string requestedDir, string installDir)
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
            string selected = SelectShortcutPath(shortcutDir);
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

        static void WriteInstallInfo(string installDir, string requestedDir, string shortcutPath, string launchExe)
        {
            try
            {
                string version = "";
                string manifest = Path.Combine(installDir, "install-manifest.json");
                if (File.Exists(manifest))
                {
                    string text = File.ReadAllText(manifest, Encoding.UTF8);
                    int idx = text.IndexOf("\"version\"", StringComparison.Ordinal);
                    if (idx >= 0)
                    {
                        int colon = text.IndexOf(':', idx);
                        int first = colon >= 0 ? text.IndexOf('"', colon + 1) : -1;
                        int second = first >= 0 ? text.IndexOf('"', first + 1) : -1;
                        if (first >= 0 && second > first)
                            version = text.Substring(first + 1, second - first - 1);
                    }
                }
                bool isolated = !string.Equals(installDir, requestedDir, StringComparison.OrdinalIgnoreCase);
                var sb = new StringBuilder();
                sb.Append("{\r\n");
                sb.Append("  \"app\": \"Agent Bench\",\r\n");
                sb.Append("  \"version\": ").Append(JsonString(version)).Append(",\r\n");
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

    sealed class SetupForm : Form
    {
        static readonly Color HeaderBg = Color.FromArgb(28, 54, 43);
        static readonly Color BodyBg = Color.FromArgb(247, 249, 248);
        static readonly Color FooterBg = Color.FromArgb(239, 244, 241);
        static readonly Color CardBorder = Color.FromArgb(212, 222, 217);
        static readonly Color AccentGreen = Color.FromArgb(31, 90, 67);
        static readonly Color AccentGreenHover = Color.FromArgb(24, 74, 55);
        static readonly Color ChipSelectedBg = Color.FromArgb(230, 242, 236);
        static readonly Color InkPrimary = Color.FromArgb(29, 43, 37);
        static readonly Color InkMuted = Color.FromArgb(88, 107, 99);
        static readonly Color OkGreen = Color.FromArgb(24, 110, 72);
        static readonly Color WarnAmber = Color.FromArgb(176, 98, 14);
        static readonly Color ErrorRed = Color.FromArgb(190, 42, 42);

        readonly Options _options;
        readonly float _scale;
        readonly Font _chipFontRegular;
        readonly Font _chipFontBold;
        readonly List<DriveChoice> _drives;
        readonly List<Button> _driveButtons = new List<Button>();

        readonly Panel _configPanel;
        readonly Panel _progressPanel;
        readonly Panel _donePanel;

        readonly TextBox _pathBox;
        readonly Button _browseBtn;
        readonly Label _hintLabel;
        readonly CheckBox _chkShortcut;
        readonly CheckBox _chkLaunch;

        readonly Label _progressTargetLabel;
        readonly ProgressBar _progressBar;
        readonly Label _progressStatusLabel;

        readonly Label _doneTitleLabel;
        readonly Label _doneDetailLabel;

        readonly Label _footerNoteLabel;
        readonly Button _openDirBtn;
        readonly Button _launchNowBtn;
        readonly Button _cancelBtn;
        readonly Button _primaryBtn;

        bool _installing;
        bool _completed;
        bool _launched;
        bool _pathValid;
        InstallResult _result;

        public int ExitCode { get; private set; }

        int S(int px) { return (int)Math.Round(px * _scale); }

        public SetupForm(Options options)
        {
            _options = options;
            ExitCode = 1602;
            using (Graphics g = CreateGraphics())
            {
                float ratio = g.DpiX / 96.0f;
                _scale = ratio < 1.0f ? 1.0f : (ratio > 3.0f ? 3.0f : ratio);
            }

            _chipFontRegular = new Font("Microsoft YaHei UI", 8.8F, FontStyle.Regular);
            _chipFontBold = new Font("Microsoft YaHei UI", 8.8F, FontStyle.Bold);

            string version = Program.ReadBundledVersion();
            bool bundledPython = Program.PayloadHasBundledPython();
            _drives = Program.GetAvailableDrives();
            int drivePanelH = _drives.Count > 2 ? S(84) : S(42);
            int totalHeight = _drives.Count > 2 ? S(518) : S(476);

            AutoScaleMode = AutoScaleMode.None;
            Text = "Agent Bench 安装向导";
            FormBorderStyle = FormBorderStyle.FixedDialog;
            StartPosition = FormStartPosition.CenterScreen;
            MaximizeBox = false;
            MinimizeBox = true;
            ClientSize = new Size(S(580), totalHeight);
            BackColor = BodyBg;
            ForeColor = InkPrimary;
            Font = new Font("Microsoft YaHei UI", 9.5F);

            Icon appIcon = null;
            try
            {
                string exePath = Assembly.GetExecutingAssembly().Location;
                if (!string.IsNullOrEmpty(exePath) && File.Exists(exePath))
                    appIcon = Icon.ExtractAssociatedIcon(exePath);
            }
            catch { }
            if (appIcon != null) Icon = appIcon;

            // Header
            int headerH = S(86);
            int footerH = S(64);
            var header = new Panel
            {
                Location = new Point(0, 0),
                Size = new Size(ClientSize.Width, headerH),
                BackColor = HeaderBg,
            };
            if (appIcon != null)
            {
                var pic = new PictureBox
                {
                    Location = new Point(S(24), S(20)),
                    Size = new Size(S(46), S(46)),
                    SizeMode = PictureBoxSizeMode.Zoom,
                    BackColor = Color.Transparent,
                    Image = appIcon.ToBitmap(),
                };
                header.Controls.Add(pic);
            }
            int titleLeft = appIcon != null ? S(82) : S(24);
            var titleLabel = new Label
            {
                Location = new Point(titleLeft, S(18)),
                Size = new Size(ClientSize.Width - titleLeft - S(20), S(28)),
                Text = string.IsNullOrEmpty(version) ? "Agent Bench 安装向导" : "Agent Bench v" + version + " 安装向导",
                ForeColor = Color.FromArgb(244, 249, 246),
                Font = new Font("Microsoft YaHei UI", 13F, FontStyle.Bold),
            };
            var subLabel = new Label
            {
                Location = new Point(titleLeft, S(49)),
                Size = new Size(ClientSize.Width - titleLeft - S(20), S(22)),
                Text = bundledPython
                    ? "内置独立 Python 3.14 运行环境 · 支持自定义安装磁盘与目录"
                    : "选择安装磁盘与目标目录 · 自动配置本地运行环境与桌面快捷方式",
                ForeColor = Color.FromArgb(186, 214, 198),
                Font = new Font("Microsoft YaHei UI", 8.8F),
            };
            header.Controls.Add(titleLabel);
            header.Controls.Add(subLabel);
            Controls.Add(header);

            // Body container bounds
            int bodyTop = headerH;
            int bodyH = ClientSize.Height - headerH - footerH;

            // --- Page 1: Configuration ---
            _configPanel = new Panel
            {
                Location = new Point(0, bodyTop),
                Size = new Size(ClientSize.Width, bodyH),
                BackColor = BodyBg,
            };
            int marginX = S(24);
            int contentW = ClientSize.Width - marginX * 2;
            int y = S(18);

            var driveTitle = new Label
            {
                Location = new Point(marginX, y),
                Size = new Size(contentW, S(22)),
                Text = "选择安装磁盘（一键切换盘符）",
                Font = new Font("Microsoft YaHei UI", 9.5F, FontStyle.Bold),
                ForeColor = InkPrimary,
            };
            _configPanel.Controls.Add(driveTitle);
            y += S(26);

            var driveFlow = new FlowLayoutPanel
            {
                Location = new Point(marginX, y),
                Size = new Size(contentW, drivePanelH),
                BackColor = BodyBg,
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
                string text = string.Format("{0} ({1} · 余 {2})", letter, tag, Program.FormatBytes(drive.FreeBytes));
                var btn = new Button
                {
                    AutoSize = true,
                    MinimumSize = new Size(S(156), S(34)),
                    Height = S(34),
                    Padding = new Padding(S(8), 0, S(8), 0),
                    Margin = new Padding(0, 0, S(8), S(6)),
                    FlatStyle = FlatStyle.Flat,
                    BackColor = Color.White,
                    ForeColor = InkPrimary,
                    Font = _chipFontRegular,
                    Text = text,
                    Tag = captured.Root,
                    Cursor = Cursors.Hand,
                };
                btn.FlatAppearance.BorderColor = CardBorder;
                btn.FlatAppearance.BorderSize = 1;
                btn.Click += delegate
                {
                    _pathBox.Text = Program.DefaultInstallDirForDrive(captured.Root);
                };
                _driveButtons.Add(btn);
                driveFlow.Controls.Add(btn);
            }
            _configPanel.Controls.Add(driveFlow);
            y += drivePanelH + S(10);

            var dirTitle = new Label
            {
                Location = new Point(marginX, y),
                Size = new Size(contentW, S(22)),
                Text = "安装目录",
                Font = new Font("Microsoft YaHei UI", 9.5F, FontStyle.Bold),
                ForeColor = InkPrimary,
            };
            _configPanel.Controls.Add(dirTitle);
            y += S(26);

            int browseW = S(92);
            int gap = S(8);
            _pathBox = new TextBox
            {
                Location = new Point(marginX, y + S(1)),
                Size = new Size(contentW - browseW - gap, S(28)),
                Font = new Font("Microsoft YaHei UI", 9.5F),
                BorderStyle = BorderStyle.FixedSingle,
                BackColor = Color.White,
                ForeColor = InkPrimary,
            };
            _browseBtn = new Button
            {
                Location = new Point(marginX + contentW - browseW, y),
                Size = new Size(browseW, S(29)),
                Text = "浏览…",
                FlatStyle = FlatStyle.Flat,
                BackColor = Color.White,
                ForeColor = InkPrimary,
                Font = new Font("Microsoft YaHei UI", 9F),
                Cursor = Cursors.Hand,
            };
            _browseBtn.FlatAppearance.BorderColor = CardBorder;
            _browseBtn.Click += OnBrowseClicked;
            _configPanel.Controls.Add(_pathBox);
            _configPanel.Controls.Add(_browseBtn);
            y += S(35);

            _hintLabel = new Label
            {
                Location = new Point(marginX, y),
                Size = new Size(contentW, S(36)),
                Font = new Font("Microsoft YaHei UI", 8.5F),
                ForeColor = InkMuted,
            };
            _configPanel.Controls.Add(_hintLabel);
            y += S(42);

            var divider = new Panel
            {
                Location = new Point(marginX, y),
                Size = new Size(contentW, 1),
                BackColor = CardBorder,
            };
            _configPanel.Controls.Add(divider);
            y += S(14);

            var optTitle = new Label
            {
                Location = new Point(marginX, y),
                Size = new Size(contentW, S(22)),
                Text = "安装选项",
                Font = new Font("Microsoft YaHei UI", 9.5F, FontStyle.Bold),
                ForeColor = InkPrimary,
            };
            _configPanel.Controls.Add(optTitle);
            y += S(26);

            _chkShortcut = new CheckBox
            {
                Location = new Point(marginX, y),
                Size = new Size(contentW, S(26)),
                Text = "安装时自动创建桌面快捷方式（Agent Bench）",
                Checked = !_options.NoShortcut,
                Font = new Font("Microsoft YaHei UI", 9.2F),
                ForeColor = InkPrimary,
                Cursor = Cursors.Hand,
            };
            _chkShortcut.CheckedChanged += delegate { RefreshPathValidation(); };
            _configPanel.Controls.Add(_chkShortcut);
            y += S(28);

            _chkLaunch = new CheckBox
            {
                Location = new Point(marginX, y),
                Size = new Size(contentW, S(26)),
                Text = "安装完成后立即启动 Agent Bench",
                Checked = !_options.NoLaunch,
                Font = new Font("Microsoft YaHei UI", 9.2F),
                ForeColor = InkPrimary,
                Cursor = Cursors.Hand,
            };
            _configPanel.Controls.Add(_chkLaunch);
            Controls.Add(_configPanel);

            // --- Page 2: Installing Progress ---
            _progressPanel = new Panel
            {
                Location = new Point(0, bodyTop),
                Size = new Size(ClientSize.Width, bodyH),
                BackColor = BodyBg,
                Visible = false,
            };
            var progTitle = new Label
            {
                Location = new Point(marginX, S(48)),
                Size = new Size(contentW, S(28)),
                Text = "正在安装 Agent Bench，请稍候…",
                Font = new Font("Microsoft YaHei UI", 11.5F, FontStyle.Bold),
                ForeColor = InkPrimary,
            };
            _progressTargetLabel = new Label
            {
                Location = new Point(marginX, S(84)),
                Size = new Size(contentW, S(40)),
                Font = new Font("Microsoft YaHei UI", 9F),
                ForeColor = InkMuted,
            };
            _progressBar = new ProgressBar
            {
                Location = new Point(marginX, S(142)),
                Size = new Size(contentW, S(22)),
                Minimum = 0,
                Maximum = 100,
                Value = 5,
                Style = ProgressBarStyle.Continuous,
            };
            _progressStatusLabel = new Label
            {
                Location = new Point(marginX, S(176)),
                Size = new Size(contentW, S(44)),
                Font = new Font("Microsoft YaHei UI", 9.2F),
                ForeColor = InkPrimary,
                Text = "正在准备安装…",
            };
            _progressPanel.Controls.Add(progTitle);
            _progressPanel.Controls.Add(_progressTargetLabel);
            _progressPanel.Controls.Add(_progressBar);
            _progressPanel.Controls.Add(_progressStatusLabel);
            Controls.Add(_progressPanel);

            // --- Page 3: Done ---
            _donePanel = new Panel
            {
                Location = new Point(0, bodyTop),
                Size = new Size(ClientSize.Width, bodyH),
                BackColor = BodyBg,
                Visible = false,
            };
            _doneTitleLabel = new Label
            {
                Location = new Point(marginX, S(30)),
                Size = new Size(contentW, S(32)),
                Text = "安装完成",
                Font = new Font("Microsoft YaHei UI", 13F, FontStyle.Bold),
                ForeColor = OkGreen,
            };
            var doneCard = new Panel
            {
                Location = new Point(marginX, S(74)),
                Size = new Size(contentW, S(196)),
                BackColor = Color.White,
                BorderStyle = BorderStyle.FixedSingle,
            };
            _doneDetailLabel = new Label
            {
                Location = new Point(S(16), S(16)),
                Size = new Size(contentW - S(34), S(164)),
                Font = new Font("Microsoft YaHei UI", 9.2F),
                ForeColor = InkPrimary,
            };
            doneCard.Controls.Add(_doneDetailLabel);
            _donePanel.Controls.Add(_doneTitleLabel);
            _donePanel.Controls.Add(doneCard);
            Controls.Add(_donePanel);

            // --- Footer ---
            var footer = new Panel
            {
                Location = new Point(0, ClientSize.Height - footerH),
                Size = new Size(ClientSize.Width, footerH),
                BackColor = FooterBg,
            };
            var footerLine = new Panel
            {
                Location = new Point(0, 0),
                Size = new Size(ClientSize.Width, 1),
                BackColor = CardBorder,
            };
            footer.Controls.Add(footerLine);

            _footerNoteLabel = new Label
            {
                Location = new Point(marginX, S(21)),
                Size = new Size(S(260), S(22)),
                Text = bundledPython ? "免配置独立安装 · 约需 180 MB 空间" : "将按所选路径完成安装",
                Font = new Font("Microsoft YaHei UI", 8.5F),
                ForeColor = InkMuted,
            };
            footer.Controls.Add(_footerNoteLabel);

            _openDirBtn = new Button
            {
                Location = new Point(marginX, S(15)),
                Size = new Size(S(116), S(34)),
                Text = "打开安装目录",
                FlatStyle = FlatStyle.Flat,
                BackColor = Color.White,
                ForeColor = InkPrimary,
                Font = new Font("Microsoft YaHei UI", 9F),
                Cursor = Cursors.Hand,
                Visible = false,
            };
            _openDirBtn.FlatAppearance.BorderColor = CardBorder;
            _openDirBtn.Click += OnOpenDirClicked;
            footer.Controls.Add(_openDirBtn);

            int primaryW = S(116);
            int cancelW = S(92);
            int btnY = S(15);
            int primaryX = ClientSize.Width - marginX - primaryW;
            int cancelX = primaryX - S(10) - cancelW;

            _primaryBtn = new Button
            {
                Location = new Point(primaryX, btnY),
                Size = new Size(primaryW, S(34)),
                Text = "立即安装",
                FlatStyle = FlatStyle.Flat,
                BackColor = AccentGreen,
                ForeColor = Color.White,
                Font = new Font("Microsoft YaHei UI", 9.5F, FontStyle.Bold),
                Cursor = Cursors.Hand,
            };
            _primaryBtn.FlatAppearance.BorderSize = 0;
            _primaryBtn.FlatAppearance.MouseOverBackColor = AccentGreenHover;
            _primaryBtn.Click += OnPrimaryClicked;

            _cancelBtn = new Button
            {
                Location = new Point(cancelX, btnY),
                Size = new Size(cancelW, S(34)),
                Text = "取消",
                FlatStyle = FlatStyle.Flat,
                BackColor = Color.White,
                ForeColor = InkPrimary,
                Font = new Font("Microsoft YaHei UI", 9.2F),
                Cursor = Cursors.Hand,
            };
            _cancelBtn.FlatAppearance.BorderColor = CardBorder;
            _cancelBtn.Click += delegate
            {
                if (!_installing) Close();
            };

            _launchNowBtn = new Button
            {
                Location = new Point(cancelX - S(20), btnY),
                Size = new Size(S(112), S(34)),
                Text = "立即启动",
                FlatStyle = FlatStyle.Flat,
                BackColor = Color.White,
                ForeColor = AccentGreen,
                Font = new Font("Microsoft YaHei UI", 9.2F, FontStyle.Bold),
                Cursor = Cursors.Hand,
                Visible = false,
            };
            _launchNowBtn.FlatAppearance.BorderColor = AccentGreen;
            _launchNowBtn.Click += OnLaunchNowClicked;

            footer.Controls.Add(_launchNowBtn);
            footer.Controls.Add(_cancelBtn);
            footer.Controls.Add(_primaryBtn);
            Controls.Add(footer);

            AcceptButton = _primaryBtn;
            CancelButton = _cancelBtn;

            // Initial install path
            string initialDir = string.IsNullOrEmpty(_options.InstallDir)
                ? Program.DefaultSystemInstallDir()
                : Environment.ExpandEnvironmentVariables(_options.InstallDir.Trim());
            _pathBox.TextChanged += delegate { RefreshPathValidation(); };
            _pathBox.Text = initialDir;
            RefreshPathValidation();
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
            _hintLabel.Text = msg;
            _hintLabel.ForeColor = isError ? ErrorRed : (isWarning ? WarnAmber : OkGreen);
            if (!_installing && !_completed)
            {
                _primaryBtn.Enabled = _pathValid;
                _primaryBtn.BackColor = _pathValid ? AccentGreen : Color.FromArgb(156, 174, 165);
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
            foreach (Button btn in _driveButtons)
            {
                string root = btn.Tag as string;
                bool selected = !string.IsNullOrEmpty(activeRoot) &&
                    string.Equals(root, activeRoot, StringComparison.OrdinalIgnoreCase);
                btn.BackColor = selected ? ChipSelectedBg : Color.White;
                btn.ForeColor = selected ? AccentGreen : InkPrimary;
                btn.Font = selected ? _chipFontBold : _chipFontRegular;
                btn.FlatAppearance.BorderColor = selected ? AccentGreen : CardBorder;
                btn.FlatAppearance.BorderSize = selected ? 2 : 1;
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
                MessageBox.Show(_hintLabel.Text, "Agent Bench 安装程序",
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
            _progressBar.Value = 5;
            _progressTargetLabel.Text = "目标目录：" + _options.InstallDir;
            _progressStatusLabel.Text = "正在校验目标磁盘与安装目录…";

            _primaryBtn.Enabled = false;
            _primaryBtn.BackColor = Color.FromArgb(156, 174, 165);
            _primaryBtn.Text = "安装中…";
            _cancelBtn.Enabled = false;
            ControlBox = false;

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
                            _progressBar.Value = clamped;
                            _progressStatusLabel.Text = status;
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
            ControlBox = true;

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

            var sb = new StringBuilder();
            sb.Append("安装位置：\r\n").Append(result.InstallDir);
            if (result.Isolated)
                sb.Append("\r\n（原目录非空，已安全隔离到此目录）");
            sb.Append("\r\n\r\n桌面快捷方式：\r\n");
            sb.Append(string.IsNullOrEmpty(result.ShortcutPath) ? "未创建（已取消勾选）" : result.ShortcutPath);
            sb.Append("\r\n\r\n状态：").Append(launchNote);
            _doneDetailLabel.Text = sb.ToString();

            _progressPanel.Visible = false;
            _donePanel.Visible = true;
            _footerNoteLabel.Visible = false;
            _openDirBtn.Visible = true;
            _cancelBtn.Visible = false;
            _launchNowBtn.Visible = !_launched && !string.IsNullOrEmpty(result.LaunchExe);

            _primaryBtn.Text = "完成";
            _primaryBtn.Enabled = true;
            _primaryBtn.BackColor = AccentGreen;
            _primaryBtn.Focus();
        }

        void OnInstallFailed(Exception ex)
        {
            _installing = false;
            ControlBox = true;
            _progressPanel.Visible = false;
            _configPanel.Visible = true;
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
