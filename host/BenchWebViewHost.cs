using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace BenchWebViewHost
{
    static class NativeMethods
    {
        [DllImport("user32.dll")]
        public static extern bool SetProcessDpiAwarenessContext(IntPtr value);

        [DllImport("shcore.dll")]
        public static extern int SetProcessDpiAwareness(int awareness);

        [DllImport("dwmapi.dll")]
        public static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int attrValue, int attrSize);

        [DllImport("dwmapi.dll")]
        public static extern int DwmExtendFrameIntoClientArea(IntPtr hwnd, ref MARGINS pMarInset);

        [DllImport("user32.dll")]
        public static extern bool ReleaseCapture();

        [DllImport("user32.dll")]
        public static extern IntPtr SendMessage(IntPtr hWnd, int msg, IntPtr wParam, IntPtr lParam);

        [DllImport("user32.dll")]
        public static extern bool PostMessage(IntPtr hWnd, int msg, IntPtr wParam, IntPtr lParam);

        [DllImport("user32.dll")]
        public static extern bool IsZoomed(IntPtr hWnd);

        [DllImport("user32.dll")]
        public static extern IntPtr MonitorFromWindow(IntPtr hwnd, uint dwFlags);

        [DllImport("user32.dll", CharSet = CharSet.Auto)]
        public static extern bool GetMonitorInfo(IntPtr hMonitor, ref MONITORINFO lpmi);

        [DllImport("user32.dll")]
        public static extern IntPtr GetSystemMenu(IntPtr hWnd, bool bRevert);

        [DllImport("user32.dll")]
        public static extern bool GetCursorPos(out POINT lpPoint);

        [DllImport("user32.dll")]
        public static extern int TrackPopupMenu(IntPtr hMenu, uint uFlags, int x, int y, int nReserved, IntPtr hWnd, IntPtr prcRect);

        public const int WM_NCCALCSIZE = 0x0083;
        public const int WM_NCACTIVATE = 0x0086;
        public const int WM_NCLBUTTONDOWN = 0x00A1;
        public const int WM_SYSCOMMAND = 0x0112;

        public const int HTCAPTION = 2;
        public const int HTLEFT = 10;
        public const int HTRIGHT = 11;
        public const int HTTOP = 12;
        public const int HTTOPLEFT = 13;
        public const int HTTOPRIGHT = 14;
        public const int HTBOTTOM = 15;
        public const int HTBOTTOMLEFT = 16;
        public const int HTBOTTOMRIGHT = 17;

        public const uint MONITOR_DEFAULTTONEAREST = 2;
        public const uint TPM_RETURNCMD = 0x0100;
        public const uint TPM_RIGHTBUTTON = 0x0002;

        [StructLayout(LayoutKind.Sequential)]
        public struct POINT { public int X, Y; }

        [StructLayout(LayoutKind.Sequential)]
        public struct RECT { public int Left, Top, Right, Bottom; }

        [StructLayout(LayoutKind.Sequential)]
        public struct MARGINS { public int cxLeftWidth, cxRightWidth, cyTopHeight, cyBottomHeight; }

        [StructLayout(LayoutKind.Sequential)]
        public struct NCCALCSIZE_PARAMS
        {
            public RECT rgrc0;
            public RECT rgrc1;
            public RECT rgrc2;
            public IntPtr lppos;
        }

        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Auto)]
        public struct MONITORINFO
        {
            public int cbSize;
            public RECT rcMonitor;
            public RECT rcWork;
            public uint dwFlags;
        }

        public static void EnableHighDpi()
        {
            try
            {
                if (SetProcessDpiAwarenessContext(new IntPtr(-4)))
                    return;
            }
            catch { }
            try { SetProcessDpiAwareness(2); } catch { }
        }

        public static int ToColorRef(Color c)
        {
            return c.R | (c.G << 8) | (c.B << 16);
        }

        public static void ApplyDwmChrome(IntPtr hwnd, Color bg, Color ink, Color border)
        {
            if (hwnd == IntPtr.Zero) return;
            try
            {
                int lightMode = 0;
                int cap = ToColorRef(bg);
                int txt = ToColorRef(ink);
                int bdr = ToColorRef(border);
                int corner = 2; // DWMWCP_ROUND
                DwmSetWindowAttribute(hwnd, 20, ref lightMode, sizeof(int));
                DwmSetWindowAttribute(hwnd, 35, ref cap, sizeof(int));
                DwmSetWindowAttribute(hwnd, 36, ref txt, sizeof(int));
                DwmSetWindowAttribute(hwnd, 34, ref bdr, sizeof(int));
                DwmSetWindowAttribute(hwnd, 33, ref corner, sizeof(int));
                var margins = new MARGINS { cxLeftWidth = 0, cxRightWidth = 0, cyTopHeight = 1, cyBottomHeight = 0 };
                DwmExtendFrameIntoClientArea(hwnd, ref margins);
            }
            catch { }
        }
    }

    public class HostForm : Form
    {
        private readonly string _url;
        private readonly string _userData;
        private readonly string _captureDir;
        private readonly string[] _capturePages;
        private readonly bool _devtools;
        private WebView2 _webView;
        private Color _bgColor;
        private Color _inkColor;
        private Color _borderColor;
        private readonly JavaScriptSerializer _json = new JavaScriptSerializer();
        private bool _captureStarted;

        public HostForm(string url, string userData, string title, string iconPath,
                        Color bg, int width, int height, string captureDir, string[] capturePages, bool devtools)
        {
            _url = url;
            _userData = userData;
            _captureDir = captureDir;
            _capturePages = capturePages;
            _devtools = devtools;
            _bgColor = bg;
            _inkColor = SystemColors.WindowText;
            _borderColor = bg;

            Text = string.IsNullOrEmpty(title) ? "Agent Runtime Monitor" : title;
            BackColor = _bgColor;
            StartPosition = FormStartPosition.CenterScreen;
            MinimumSize = new Size(760, 600);

            var area = Screen.PrimaryScreen.WorkingArea;
            int w = Math.Max(760, Math.Min(width, area.Width - 40));
            int h = Math.Max(600, Math.Min(height, area.Height - 40));
            Size = new Size(w, h);

            if (!string.IsNullOrEmpty(iconPath) && File.Exists(iconPath))
            {
                try { Icon = new Icon(iconPath); } catch { }
            }

            _webView = new WebView2
            {
                Dock = DockStyle.Fill,
                DefaultBackgroundColor = _bgColor
            };
            Controls.Add(_webView);

            HandleCreated += (s, e) => NativeMethods.ApplyDwmChrome(Handle, _bgColor, _inkColor, _borderColor);
            SizeChanged += (s, e) => PostWindowState();
            Load += async (s, e) => await InitWebViewAsync();
        }

        // WM_NCCALCSIZE removes the entire nonclient area. WinForms otherwise
        // adds a caption and two frame insets when restoring its saved client size.
        protected override Size SizeFromClientSize(Size clientSize)
        {
            return clientSize;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct WindowPos {
            public IntPtr hwnd, insertAfter;
            public int x, y, cx, cy, flags;
        }
        private Size _normalSize;
        private bool _wasMinimized;

        protected override void WndProc(ref Message m)
        {
            // WinForms can issue a second WINDOWPOS with a synthetic caption
            // on restore. Keep actual normal bounds until the restore dispatch
            // finishes, without blocking maximization, DPI changes or user resize.
            if (m.Msg == 0x0005) { // WM_SIZE
                int kind = m.WParam.ToInt32();
                if (kind == 1) _wasMinimized = true;
                else if (_wasMinimized && IsHandleCreated) {
                    BeginInvoke(new Action(() => {
                        if (WindowState == FormWindowState.Normal && !_normalSize.IsEmpty && Size != _normalSize)
                            Size = _normalSize;
                        _wasMinimized = WindowState == FormWindowState.Minimized;
                    }));
                }
                else if (kind == 0) {
                    int dims = (int)m.LParam.ToInt64();
                    _normalSize = new Size(dims & 65535, (dims >> 16) & 65535);
                }
            }
            if (m.Msg == 0x02E0 || m.Msg == 0x0231) _wasMinimized = false; // DPI / sizing
            if (m.Msg == 0x0046 && _wasMinimized && !_normalSize.IsEmpty &&
                !NativeMethods.IsZoomed(Handle)) {
                var p = (WindowPos)Marshal.PtrToStructure(m.LParam, typeof(WindowPos));
                if ((p.flags & 1) == 0 && p.cx >= MinimumSize.Width && p.cy >= MinimumSize.Height) {
                    p.cx = _normalSize.Width;
                    p.cy = _normalSize.Height;
                    Marshal.StructureToPtr(p, m.LParam, false);
                }
            }
            if (m.Msg == NativeMethods.WM_NCCALCSIZE && m.WParam == IntPtr.Zero) {
                m.Result = IntPtr.Zero;
                return;
            }
            if (m.Msg == NativeMethods.WM_NCCALCSIZE && m.WParam != IntPtr.Zero)
            {
                if (NativeMethods.IsZoomed(Handle))
                {
                    var ncp = (NativeMethods.NCCALCSIZE_PARAMS)Marshal.PtrToStructure(
                        m.LParam, typeof(NativeMethods.NCCALCSIZE_PARAMS));
                    IntPtr hMon = NativeMethods.MonitorFromWindow(Handle, NativeMethods.MONITOR_DEFAULTTONEAREST);
                    var mi = new NativeMethods.MONITORINFO { cbSize = Marshal.SizeOf(typeof(NativeMethods.MONITORINFO)) };
                    if (hMon != IntPtr.Zero && NativeMethods.GetMonitorInfo(hMon, ref mi))
                    {
                        var work = mi.rcWork;
                        // Keep 1px clearance when taskbar is auto-hidden
                        if (work.Top == mi.rcMonitor.Top && work.Bottom == mi.rcMonitor.Bottom &&
                            work.Left == mi.rcMonitor.Left && work.Right == mi.rcMonitor.Right)
                        {
                            work.Bottom -= 1;
                        }
                        ncp.rgrc0 = work;
                        Marshal.StructureToPtr(ncp, m.LParam, false);
                    }
                }
                m.Result = IntPtr.Zero;
                return;
            }
            if (m.Msg == NativeMethods.WM_NCACTIVATE)
            {
                m.Result = new IntPtr(1);
                return;
            }
            base.WndProc(ref m);
        }

        private void PostWindowState()
        {
            try
            {
                if (_webView == null || _webView.CoreWebView2 == null) return;
                _webView.CoreWebView2.PostWebMessageAsJson(_json.Serialize(new {
                    type = "window-state", maximized = WindowState == FormWindowState.Maximized,
                    minimized = WindowState == FormWindowState.Minimized
                }));
            }
            catch { }
        }

        private static Color ParseHex(string hex, Color fallback)
        {
            if (string.IsNullOrEmpty(hex)) return fallback;
            string s = hex.Trim().TrimStart('#');
            if (s.Length != 6) return fallback;
            try
            {
                return Color.FromArgb(
                    Convert.ToInt32(s.Substring(0, 2), 16),
                    Convert.ToInt32(s.Substring(2, 2), 16),
                    Convert.ToInt32(s.Substring(4, 2), 16));
            }
            catch { return fallback; }
        }

        private async Task InitWebViewAsync()
        {
            try
            {
                var envOptions = new CoreWebView2EnvironmentOptions("--disable-features=msWebOOUI");
                var env = await CoreWebView2Environment.CreateAsync(null, _userData, envOptions);
                await _webView.EnsureCoreWebView2Async(env);
                var core = _webView.CoreWebView2;
                core.Settings.AreDefaultContextMenusEnabled = _devtools;
                core.Settings.AreDevToolsEnabled = _devtools;
                core.Settings.IsStatusBarEnabled = false;
                core.Settings.IsZoomControlEnabled = false;
                core.Settings.AreBrowserAcceleratorKeysEnabled = _devtools;

                core.NavigationStarting += (s, e) => {
                    if (e.Uri != _url) e.Cancel = true;
                };
                core.NewWindowRequested += (s, e) => { e.Handled = true; };
                core.WebMessageReceived += OnWebMessageReceived;
                core.NavigationCompleted += async (s, e) =>
                {
                    PostWindowState();
                    if (!string.IsNullOrEmpty(_captureDir) && !_captureStarted)
                    {
                        _captureStarted = true;
                        await RunCaptureSequenceAsync();
                    }
                };
                core.Navigate(_url);
            }
            catch (Exception ex)
            {
                MessageBox.Show("无法启动 WebView2 运行时：\n" + ex.Message,
                    "Agent Runtime Monitor", MessageBoxButtons.OK, MessageBoxIcon.Error);
                Close();
            }
        }

        private void OnWebMessageReceived(object sender, CoreWebView2WebMessageReceivedEventArgs e)
        {
            try
            {
                string raw = e.WebMessageAsJson;
                var msg = _json.Deserialize<Dictionary<string, object>>(raw);
                if (msg == null || !msg.ContainsKey("type")) return;
                string typ = Convert.ToString(msg["type"]);
                if (typ == "theme")
                {
                    if (msg.ContainsKey("bg")) _bgColor = ParseHex(Convert.ToString(msg["bg"]), _bgColor);
                    if (msg.ContainsKey("ink")) _inkColor = ParseHex(Convert.ToString(msg["ink"]), _inkColor);
                    if (msg.ContainsKey("border")) _borderColor = ParseHex(Convert.ToString(msg["border"]), _borderColor);
                    BackColor = _bgColor;
                    _webView.DefaultBackgroundColor = _bgColor;
                    NativeMethods.ApplyDwmChrome(Handle, _bgColor, _inkColor, _borderColor);
                    if (msg.ContainsKey("title"))
                    {
                        string t = Convert.ToString(msg["title"]);
                        if (!string.IsNullOrEmpty(t)) Text = t;
                    }
                }
                else if (typ == "title" && msg.ContainsKey("title"))
                {
                    string t = Convert.ToString(msg["title"]);
                    if (!string.IsNullOrEmpty(t)) Text = t;
                }
                else if (typ == "window-action" && msg.ContainsKey("action"))
                {
                    string act = Convert.ToString(msg["action"]);
                    if (act == "minimize")
                    {
                        WindowState = FormWindowState.Minimized;
                    }
                    else if (act == "toggle-maximize")
                    {
                        WindowState = (WindowState == FormWindowState.Maximized)
                            ? FormWindowState.Normal
                            : FormWindowState.Maximized;
                    }
                    else if (act == "close")
                    {
                        Close();
                    }
                    else if (act == "system-menu")
                    {
                        IntPtr hMenu = NativeMethods.GetSystemMenu(Handle, false);
                        NativeMethods.POINT pt;
                        if (hMenu != IntPtr.Zero && NativeMethods.GetCursorPos(out pt))
                        {
                            int cmd = NativeMethods.TrackPopupMenu(
                                hMenu, NativeMethods.TPM_RETURNCMD | NativeMethods.TPM_RIGHTBUTTON,
                                pt.X, pt.Y, 0, Handle, IntPtr.Zero);
                            if (cmd != 0)
                            {
                                NativeMethods.PostMessage(Handle, NativeMethods.WM_SYSCOMMAND, new IntPtr(cmd), IntPtr.Zero);
                            }
                        }
                    }
                    else
                    {
                        int ht = 0;
                        if (act == "drag") ht = NativeMethods.HTCAPTION;
                        else if (act == "resize-w") ht = NativeMethods.HTLEFT;
                        else if (act == "resize-e") ht = NativeMethods.HTRIGHT;
                        else if (act == "resize-n") ht = NativeMethods.HTTOP;
                        else if (act == "resize-nw") ht = NativeMethods.HTTOPLEFT;
                        else if (act == "resize-ne") ht = NativeMethods.HTTOPRIGHT;
                        else if (act == "resize-s") ht = NativeMethods.HTBOTTOM;
                        else if (act == "resize-sw") ht = NativeMethods.HTBOTTOMLEFT;
                        else if (act == "resize-se") ht = NativeMethods.HTBOTTOMRIGHT;
                        if (ht != 0)
                        {
                            NativeMethods.ReleaseCapture();
                            NativeMethods.SendMessage(Handle, NativeMethods.WM_NCLBUTTONDOWN, new IntPtr(ht), IntPtr.Zero);
                        }
                    }
                }
            }
            catch { }
        }

        private async Task RunCaptureSequenceAsync()
        {
            try
            {
                Directory.CreateDirectory(_captureDir);
                // Wait for app bootstrap + startup animation settle
                for (int i = 0; i < 40; i++)
                {
                    string ready = await _webView.CoreWebView2.ExecuteScriptAsync("Boolean(window.__benchReady)");
                    if (ready == "true") break;
                    await Task.Delay(120);
                }
                await Task.Delay(250);

                var targets = (_capturePages != null && _capturePages.Length > 0)
                    ? _capturePages
                    : new[] { "monitor", "agent", "agent-drawer", "models", "personalize", "personalize-sunny" };

                foreach (string target in targets)
                {
                    if (!System.Text.RegularExpressions.Regex.IsMatch(target, @"\A[a-zA-Z0-9_-]+\z"))
                        throw new ArgumentException("Invalid page name");
                    string safe = target;
                    if (safe == "resume")
                    {
                        // Instrument only this temporary native capture window; never touch an existing process.
                        var core = _webView.CoreWebView2;
                        await core.ExecuteScriptAsync(
                            "window.probe={frames:0,requests:0,root:document.getElementById('mon-live-content')};" +
                            "const draw=BenchGauges.WeatherDial.prototype.draw,origFetch=window.fetch;" +
                            "BenchGauges.WeatherDial.prototype.draw=function(...args){probe.frames++;return draw.apply(this,args)};" +
                            "window.fetch=(...a)=>{probe.requests++;return origFetch(...a)};");
                        Size previousSize = Size;
                        WindowState = FormWindowState.Minimized;
                        await Task.Delay(400);
                        string before = await core.ExecuteScriptAsync("probe.frames");
                        await Task.Delay(600);
                        string after = await core.ExecuteScriptAsync("probe.frames");
                        WindowState = FormWindowState.Normal;
                        await Task.Delay(500);
                        string stable = await core.ExecuteScriptAsync(
                            "probe.requests===0 && probe.root===document.getElementById('mon-live-content')" +
                            "&& (matchMedia('(prefers-reduced-motion: reduce)').matches || probe.frames>" + after + ")");
                        File.WriteAllText(Path.Combine(_captureDir,"resume.txt"),
                            "minimized=" + before + "," + after + "; restoredSameDOMWithoutFetch=" + stable +
                            "; before=" + previousSize + "; after=" + Size);
                        if (before != after || stable != "true" || previousSize != Size) throw new Exception("Resume check failed");
                    }
                    await _webView.CoreWebView2.ExecuteScriptAsync(
                        "window.__benchPrepareCapture && window.__benchPrepareCapture('" + safe + "')");
                    await Task.Delay(420);
                    string outPath = Path.Combine(_captureDir, "webview2-" + safe + ".png");
                    using (var fs = File.Create(outPath))
                    {
                        await _webView.CoreWebView2.CapturePreviewAsync(
                            CoreWebView2CapturePreviewImageFormat.Png, fs);
                    }
                }
            }
            catch (Exception ex)
            {
                try { File.WriteAllText(Path.Combine(_captureDir, "capture-error.txt"), ex.ToString()); } catch { }
            }
            finally
            {
                BeginInvoke(new Action(Close));
            }
        }
    }

    static class Program
    {
        [STAThread]
        static void Main(string[] args)
        {
            NativeMethods.EnableHighDpi();
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);

            string url = "http://127.0.0.1:8765/";
            string userData = Path.Combine(Path.GetTempPath(), "agent-bench-webview2");
            string title = "Agent Runtime Monitor";
            string iconPath = "";
            string bgHex = "";
            int width = 1480;
            int height = 950;
            string captureDir = "";
            string[] capturePages = null;
            bool devtools = false;

            for (int i = 0; i < args.Length; i++)
            {
                string a = args[i];
                if (a == "--url" && i + 1 < args.Length) url = args[++i];
                else if (a == "--userdata" && i + 1 < args.Length) userData = args[++i];
                else if (a == "--title" && i + 1 < args.Length) title = args[++i];
                else if (a == "--icon" && i + 1 < args.Length) iconPath = args[++i];
                else if (a == "--bg" && i + 1 < args.Length) bgHex = args[++i];
                else if (a == "--width" && i + 1 < args.Length) int.TryParse(args[++i], out width);
                else if (a == "--height" && i + 1 < args.Length) int.TryParse(args[++i], out height);
                else if (a == "--capture-dir" && i + 1 < args.Length) captureDir = args[++i];
                else if (a == "--capture-pages" && i + 1 < args.Length) capturePages = args[++i].Split(new[] { ',' }, StringSplitOptions.RemoveEmptyEntries);
                else if (a == "--devtools") devtools = true;
            }

            Color bg = SystemColors.Window;
            string h = (bgHex ?? "").Trim().TrimStart('#');
            if (h.Length == 6)
            {
                try
                {
                    bg = Color.FromArgb(
                        Convert.ToInt32(h.Substring(0, 2), 16),
                        Convert.ToInt32(h.Substring(2, 2), 16),
                        Convert.ToInt32(h.Substring(4, 2), 16));
                }
                catch { }
            }

            Application.Run(new HostForm(url, userData, title, iconPath, bg, width, height, captureDir, capturePages, devtools));
        }
    }
}
