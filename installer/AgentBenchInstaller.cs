using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Forms;

namespace AgentBenchInstaller
{
    sealed class InstallRejectedException : Exception
    {
        public InstallRejectedException(string message) : base(message) { }
    }

    static class Program
    {
        const string PayloadResource = "AgentBenchPayload.zip";
        const string ProductName = "Agent Bench";
        const string ShortcutName = "Agent Bench.lnk";
        static readonly UTF8Encoding Utf8NoBom = new UTF8Encoding(false);

        [STAThread]
        static int Main(string[] args)
        {
            Options options;
            try
            {
                options = Options.Parse(args);
            }
            catch (Exception ex)
            {
                WriteErrorLog(ex.ToString());
                if (!HasQuiet(args)) MessageBox.Show(ex.Message, ProductName + " 安装程序",
                    MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 2;
            }
            if (options.Help)
            {
                if (!options.Quiet)
                {
                    MessageBox.Show(
                        "用法：AgentBench-Setup.exe [选项]\r\n\r\n" +
                        "  --quiet                 静默安装，不显示界面\r\n" +
                        "  --install-dir <目录>    指定安装目录\r\n" +
                        "  --shortcut-dir <目录>   指定桌面快捷方式目录\r\n" +
                        "  --no-shortcut           不创建桌面快捷方式\r\n" +
                        "  --no-launch             安装后不启动\r\n" +
                        "  --skip-deps             跳过创建虚拟环境与安装依赖\r\n" +
                        "  --launch                静默安装完成后启动程序\r\n",
                        ProductName + " 安装程序", MessageBoxButtons.OK, MessageBoxIcon.Information);
                }
                return 0;
            }
            try
            {
                Install(options);
                return 0;
            }
            catch (Exception ex)
            {
                if (!(ex is InstallRejectedException)) WriteErrorLog(ex.ToString());
                if (!options.Quiet)
                    MessageBox.Show("安装失败：\r\n" + ex.Message, ProductName + " 安装程序",
                        MessageBoxButtons.OK, MessageBoxIcon.Error);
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

        static void Install(Options o)
        {
            ProgressForm form = o.Quiet ? null : new ProgressForm();
            string requestedDir = ResolveInstallDir(o);
            string installDir = requestedDir;
            string plannedShortcut = "";
            string safeWorkDir = null;
            bool preflightPassed = false;
            bool installDirTouched = false;
            try
            {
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
                if (form != null)
                {
                    form.Show();
                    Application.DoEvents();
                }
                if (!string.Equals(installDir, requestedDir, StringComparison.OrdinalIgnoreCase))
                    Report(form, "原目录非空，为保护已有文件已隔离到新目录：" + installDir);

                List<string> excludedRoots = BuildExcludedRoots(requestedDir, installDir);
                safeWorkDir = CreateSafeWorkingDirectory(excludedRoots);
                bool hasBundledPython = PayloadHasBundledPython();
                bool needsPython = !o.SkipDeps || !o.NoShortcut || (o.Quiet && o.Launch && !o.NoLaunch) ||
                    (!o.Quiet && !o.NoLaunch);
                string pythonExe = "";
                if (needsPython && !hasBundledPython) pythonExe = FindPython(o.Python, excludedRoots, safeWorkDir);

                Report(form, "正在解压程序文件…");
                installDirTouched = true;
                ExtractPayload(installDir);

                if (hasBundledPython)
                {
                    if (!o.SkipDeps)
                    {
                        Report(form, "正在校验内置 Python 运行环境…");
                        VerifyBundledPython(installDir, safeWorkDir);
                    }
                }
                else if (!o.SkipDeps)
                {
                    Report(form, "正在准备 Python 运行环境…");
                    SetupVenv(installDir, pythonExe, o, form, safeWorkDir, excludedRoots);
                }

                string launchExe = needsPython ?
                    ChooseLaunchExe(installDir, pythonExe, requestedDir, safeWorkDir, excludedRoots) : "";
                string shortcutPath = "";
                if (!o.NoShortcut)
                {
                    Report(form, "正在创建桌面快捷方式…");
                    shortcutPath = CreateShortcut(o, installDir, launchExe, requestedDir, plannedShortcut);
                }

                WriteInstallInfo(installDir, requestedDir, shortcutPath, launchExe);
                if (form != null)
                {
                    form.Close();
                    form = null;
                }

                if (!o.Quiet)
                {
                    string message = "安装完成。\r\n\r\n安装位置：" + installDir;
                    if (!string.IsNullOrEmpty(shortcutPath))
                        message += "\r\n桌面快捷方式：" + shortcutPath;
                    if (o.NoLaunch)
                    {
                        MessageBox.Show(message, ProductName + " 安装程序",
                            MessageBoxButtons.OK, MessageBoxIcon.Information);
                    }
                    else
                    {
                        message += "\r\n\r\n是否立即启动 Agent Bench？";
                        DialogResult answer = MessageBox.Show(message, ProductName + " 安装程序",
                            MessageBoxButtons.YesNo, MessageBoxIcon.Information, MessageBoxDefaultButton.Button1);
                        if (answer == DialogResult.Yes) Launch(installDir, launchExe, requestedDir, excludedRoots);
                    }
                }
                else if (o.Launch && !o.NoLaunch)
                {
                    Launch(installDir, launchExe, requestedDir, excludedRoots);
                }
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
                if (form != null && !form.IsDisposed) form.Close();
            }
        }

        static void Report(ProgressForm form, string text)
        {
            if (form == null) return;
            try
            {
                form.SetStatus(text);
                Application.DoEvents();
            }
            catch { }
        }

        static string ResolveInstallDir(Options o)
        {
            string dir = o.InstallDir;
            if (string.IsNullOrEmpty(dir))
            {
                dir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                    "Programs", "AgentBench");
            }
            dir = Path.GetFullPath(Environment.ExpandEnvironmentVariables(dir));
            if (dir.Length <= 3 || !Path.IsPathRooted(dir))
                throw new InvalidOperationException("安装目录无效。");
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

        static void ExtractPayload(string installDir)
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
                    foreach (ZipArchiveEntry entry in archive.Entries)
                    {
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

        static bool PayloadHasBundledPython()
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

        static void SetupVenv(string installDir, string pythonExe, Options options, ProgressForm form,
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

            Report(form, "正在校验并安装运行依赖（首次安装可能需要几分钟）…");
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
                return Path.GetFullPath(finalPath);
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

        static void Launch(string installDir, string launchExe, string requestedDir, List<string> excludedRoots)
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

        static void WriteErrorLog(string text)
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

    sealed class ProgressForm : Form
    {
        readonly Label _label;

        public ProgressForm()
        {
            Text = "Agent Bench 安装程序";
            FormBorderStyle = FormBorderStyle.FixedDialog;
            StartPosition = FormStartPosition.CenterScreen;
            MaximizeBox = false;
            MinimizeBox = false;
            ControlBox = false;
            ClientSize = new Size(420, 96);
            BackColor = Color.FromArgb(31, 58, 46);
            ForeColor = Color.FromArgb(233, 243, 234);
            _label = new Label
            {
                AutoSize = false,
                Dock = DockStyle.Fill,
                TextAlign = ContentAlignment.MiddleCenter,
                Font = new Font("Microsoft YaHei UI", 10F),
                Text = "正在准备安装…",
            };
            Controls.Add(_label);
        }

        public void SetStatus(string text)
        {
            _label.Text = text;
            _label.Refresh();
        }
    }
}
