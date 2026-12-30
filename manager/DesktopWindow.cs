using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;
using System.Web.Script.Serialization;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.Wpf;

namespace HindsightDesktop
{
    internal sealed class DesktopWindow
    {
        internal readonly Window Window;
        private readonly Uri home;
        private readonly string profile;
        private readonly Action requestServices, requestRetry;
        private readonly Action<Exception> log;
        private readonly DispatcherTimer navigationTimer = new DispatcherTimer();
        private WebView2 browser;
        private bool closed, initializing, serviceReady, navigating;
        private ulong navigationId;
        internal event Action<CoreWebView2> BrowserInitialized;
        internal CoreWebView2 Core { get { return browser == null ? null : browser.CoreWebView2; } }
        internal string ViewState { get; private set; }
        internal bool HeaderMerged { get; private set; }
        private T Get<T>(string name) where T : class { return (T)Window.FindName(name); }

        internal DesktopWindow(Uri home, string profile, Action services, Action retry, Action<Exception> log)
        {
            if (home == null || home.Scheme != Uri.UriSchemeHttp || !home.IsLoopback || !String.IsNullOrEmpty(home.UserInfo))
                throw new ArgumentException("工作空间必须使用本机管理后台地址。");
            this.home = home; this.profile = profile; requestServices = services; requestRetry = retry; this.log = log;
            var assembly = Assembly.GetExecutingAssembly();
            using (var data = assembly.GetManifestResourceStream("Desktop.xaml")) Window = (Window)XamlReader.Load(data);
            using (var icon = assembly.GetManifestResourceStream("Hindsight.ico"))
            {
                var decoder = new IconBitmapDecoder(icon, BitmapCreateOptions.PreservePixelFormat, BitmapCacheOption.OnLoad);
                Window.Icon = decoder.Frames[decoder.Frames.Count - 1]; Get<Image>("DesktopLogo").Source = Window.Icon;
            }
            ViewState = "services";
            Get<Button>("Services").Click += delegate { requestServices(); };
            Get<Button>("MessageServices").Click += delegate { requestServices(); };
            Get<Button>("Retry").Click += delegate { Retry(); };
            Get<Button>("Reload").Click += delegate { Retry(); };
            Get<Button>("Home").Click += delegate { if (Core != null && serviceReady) Navigate(home.AbsoluteUri); };
            Get<Button>("Back").Click += delegate { if (Core != null && Core.CanGoBack) Core.GoBack(); };
            Get<Button>("Forward").Click += delegate { if (Core != null && Core.CanGoForward) Core.GoForward(); };
            Get<Button>("RuntimeHelp").Click += delegate { OpenExternal("https://developer.microsoft.com/microsoft-edge/webview2/"); };
            Window.PreviewKeyDown += delegate(object sender, KeyEventArgs e) {
                if (e.Key == Key.F5 || (e.Key == Key.R && Keyboard.Modifiers == ModifierKeys.Control)) { e.Handled = true; Retry(); }
            };
            navigationTimer.Interval = TimeSpan.FromSeconds(35);
            navigationTimer.Tick += delegate {
                navigationTimer.Stop(); navigating = false;
                if (Core != null) Core.Stop();
                Message("timeout", "连接时间较长", "本机页面暂未完成加载。可以重新连接，或在服务管理中检查状态。", false);
            };
            Window.Closed += delegate {
                closed = true; navigationTimer.Stop();
                if (browser != null) { browser.Dispose(); browser = null; }
            };
        }

        internal void Activate()
        {
            if (closed) return;
            Window.Show(); if (Window.WindowState == WindowState.Minimized) Window.WindowState = WindowState.Normal;
            Window.Activate();
        }

        internal void SetServices(bool ready, bool starting)
        {
            serviceReady = ready;
            Get<TextBlock>("DesktopStatus").Text = ready ? "本机服务运行中" : starting ? "本机服务启动中" : "本机服务未就绪";
            Get<System.Windows.Shapes.Ellipse>("ServiceDot").Fill = new SolidColorBrush(ready ? Color.FromRgb(19,116,83) : Color.FromRgb(148,83,24));
            if (ready)
            {
                if (Core == null) InitializeBrowser();
                else if (ViewState == "services") Navigate(home.AbsoluteUri);
            }
            else Message("services", starting ? "正在启动本机服务" : "本机服务尚未就绪",
                "可以在服务管理中检查启动状态。关闭此窗口不会停止正在运行的服务。", false);
        }

        internal void Retry()
        {
            if (closed || initializing) return;
            if (!serviceReady) { requestRetry(); return; }
            if (Core == null) InitializeBrowser();
            else if (DesktopPolicy.IsLocal(home, Core.Source)) Core.Reload();
            else Navigate(home.AbsoluteUri);
        }

        private async void InitializeBrowser()
        {
            if (closed || initializing) return;
            initializing = true;
            Message("initializing", "正在打开工作空间", "正在初始化桌面显示组件。", false);
            try
            {
                CoreWebView2Environment.GetAvailableBrowserVersionString();
                if (browser != null) { browser.Dispose(); Get<Grid>("BrowserHost").Children.Clear(); }
                browser = new WebView2 { DefaultBackgroundColor = System.Drawing.Color.FromArgb(245,247,251) };
                Get<Grid>("BrowserHost").Children.Add(browser);
                var options = new CoreWebView2EnvironmentOptions(); options.Language = "zh-CN";
                var environment = await CoreWebView2Environment.CreateAsync(null, profile, options);
                if (closed) return;
                await browser.EnsureCoreWebView2Async(environment);
                if (closed) return;
                var core = Core;
                core.Settings.AreHostObjectsAllowed = false; core.Settings.IsWebMessageEnabled = false;
                core.Settings.IsStatusBarEnabled = false;
                using (var stream=assemblyResource("DesktopHeader.js"))
                using (var reader=new StreamReader(stream))
                {
                    string origin=new JavaScriptSerializer().Serialize(home.GetLeftPart(UriPartial.Authority));
                    await core.AddScriptToExecuteOnDocumentCreatedAsync(reader.ReadToEnd().Replace("__HS_DESKTOP_ORIGIN__",origin));
                }
                if (closed) return;
                core.Settings.IsWebMessageEnabled=true;
                core.WebMessageReceived+=delegate(object sender,CoreWebView2WebMessageReceivedEventArgs e) {
                    string message;
                    try {message=e.TryGetWebMessageAsString();} catch (ArgumentException) {return;}
                    switch (DesktopPolicy.Command(home,e.Source,core.Source,message))
                    {
                        case "back": if (core.CanGoBack) core.GoBack(); break;
                        case "forward": if (core.CanGoForward) core.GoForward(); break;
                        case "reload": Retry(); break;
                        case "services": requestServices(); break;
                        case "header-ready": SetHeaderMerged(true); UpdateHistory(); break;
                        case "header-missing": SetHeaderMerged(false); break;
                    }
                };
                core.NavigationStarting += delegate(object sender, CoreWebView2NavigationStartingEventArgs e) {
                    if (!DesktopPolicy.IsLocal(home,e.Uri))
                    {
                        e.Cancel = true; if (e.IsUserInitiated) OpenExternal(e.Uri); return;
                    }
                    navigationId = e.NavigationId; navigating = true;
                    SetHeaderMerged(false);
                    Message("loading", "正在加载工作空间", "正在读取本机页面。", false);
                    navigationTimer.Stop(); navigationTimer.Start();
                };
                core.FrameNavigationStarting += delegate(object sender, CoreWebView2NavigationStartingEventArgs e) { if (!DesktopPolicy.IsLocal(home,e.Uri) && e.Uri != "about:blank") e.Cancel = true; };
                core.NavigationCompleted += delegate(object sender, CoreWebView2NavigationCompletedEventArgs e) {
                    if (closed || e.NavigationId != navigationId || !navigating) return;
                    navigating = false; navigationTimer.Stop(); UpdateHistory();
                    if (e.IsSuccess && e.HttpStatusCode < 400) { if (serviceReady) ShowBrowser(); }
                    else Message("navigation-error", "暂时无法加载页面", "请确认本机服务正常运行后重新连接。后台记忆数据保持不变。", false);
                };
                core.HistoryChanged += delegate { UpdateHistory(); };
                core.NewWindowRequested += delegate(object sender, CoreWebView2NewWindowRequestedEventArgs e) {
                    e.Handled = true;
                    if (!e.IsUserInitiated) return;
                    if (DesktopPolicy.IsLocal(home,e.Uri)) Navigate(e.Uri); else OpenExternal(e.Uri);
                };
                core.ProcessFailed += delegate {
                    if (closed) return; navigationTimer.Stop(); navigating = false;
                    // Disposal is deferred until the event callback has returned.
                    Window.Dispatcher.BeginInvoke(new Action(delegate {
                        if (closed) return;
                        if (browser != null) { browser.Dispose(); browser = null; Get<Grid>("BrowserHost").Children.Clear(); }
                        Message("process-error", "桌面显示组件已退出", "点击重新连接可恢复窗口，后台服务仍会保留。", false);
                    }));
                };
                if (BrowserInitialized != null) BrowserInitialized(core);
                if (serviceReady) Navigate(home.AbsoluteUri);
            }
            catch (WebView2RuntimeNotFoundException)
            { Message("runtime-missing", "需要 WebView2 运行时", "安装微软 Edge WebView2 Evergreen 运行时后点击重新连接。无需安装完整 Edge 浏览器。", true); }
            catch (Exception ex)
            {
                // Do not log page URLs, source text or SDK exception details.
                log(new InvalidOperationException("桌面显示组件初始化失败 (" + ex.GetType().Name + ")"));
                Message("initialization-error", "桌面显示组件暂不可用", "请重新连接。若持续失败，请确认运行时和安装文件完整，并检查本机目录的写入权限。", false);
            }
            finally { initializing = false; }
        }

        private void Navigate(string uri) { if (Core != null && !closed) Core.Navigate(uri); }
        private void UpdateHistory()
        {
            if (closed) return;
            Get<Button>("Back").IsEnabled = Core != null && Core.CanGoBack;
            Get<Button>("Forward").IsEnabled = Core != null && Core.CanGoForward;
            if (Core!=null && HeaderMerged) Core.PostWebMessageAsJson("{\"type\":\"hs-desktop-history\",\"back\":"+(Core.CanGoBack?"true":"false")+",\"forward\":"+(Core.CanGoForward?"true":"false")+"}");
        }
        private static Stream assemblyResource(string name) { return Assembly.GetExecutingAssembly().GetManifestResourceStream(name); }
        private void SetHeaderMerged(bool value)
        {
            if (closed) return; HeaderMerged=value;
            Get<RowDefinition>("ToolbarRow").Height=new GridLength(value?0:46);
            Get<Border>("FallbackToolbar").Visibility=value?Visibility.Collapsed:Visibility.Visible;
        }
        private void Message(string state, string title, string message, bool runtimeHelp)
        {
            if (closed) return; ViewState = state;
            SetHeaderMerged(false);
            Get<Grid>("BrowserHost").Visibility = Visibility.Collapsed; Get<Border>("DesktopMessage").Visibility = Visibility.Visible;
            Get<TextBlock>("MessageTitle").Text = title; Get<TextBlock>("MessageText").Text = message;
            Get<Button>("RuntimeHelp").Visibility = runtimeHelp ? Visibility.Visible : Visibility.Collapsed;
        }
        private void ShowBrowser()
        {
            if (closed) return; ViewState = "ready";
            Get<Border>("DesktopMessage").Visibility = Visibility.Collapsed; Get<Grid>("BrowserHost").Visibility = Visibility.Visible;
        }
        private void OpenExternal(string uri)
        {
            if (!DesktopPolicy.IsExternal(uri)) return;
            try { Process.Start(new ProcessStartInfo(uri) { UseShellExecute = true }); }
            catch (Exception) { Get<TextBlock>("DesktopStatus").Text = "无法打开外部链接"; }
        }
    }
}
