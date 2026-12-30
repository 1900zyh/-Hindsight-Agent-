// Native WebView2 checks. Live mode blocks writes and external resource requests.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows;
using System.Windows.Controls;
using Microsoft.Web.WebView2.Core;

namespace HindsightDesktop
{
    internal static class DesktopTests
    {
        private static int checks;
        private static readonly JavaScriptSerializer Json = new JavaScriptSerializer();
        private static void Check(bool value, string name)
        {
            if (!value) throw new Exception(name);
            ++checks; Console.WriteLine("PASS " + name);
        }
        private static async Task Until(Func<bool> condition, string name, int timeout = 25000)
        {
            var time = Stopwatch.StartNew();
            while (!condition()) { if (time.ElapsedMilliseconds > timeout) throw new Exception("Timeout " + name); await Task.Delay(60); }
        }
        private static async Task<bool> Script(DesktopWindow desktop, string expression)
        { return (await desktop.Core.ExecuteScriptAsync(expression)) == "true"; }
        private static async Task ScriptUntil(DesktopWindow desktop, string expression, string name)
        {
            var time = Stopwatch.StartNew();
            while (!await Script(desktop,expression)) { if (time.ElapsedMilliseconds > 25000) throw new Exception("Timeout " + name); await Task.Delay(80); }
            Check(true,name);
        }
        private static void Click(DesktopWindow desktop, string name)
        { ((Button)desktop.Window.FindName(name)).RaiseEvent(new RoutedEventArgs(Button.ClickEvent)); }

        [STAThread]
        public static int Main(string[] args)
        {
            var app = new Application { ShutdownMode = ShutdownMode.OnExplicitShutdown };
            int exit = 1;
            bool live = args.Length > 0; Uri home = new Uri(live ? args[0] : "http://127.0.0.1:19998/dashboard");
            string profile = Path.Combine(Path.GetTempPath(),"hindsight-desktop-qa-" + Guid.NewGuid().ToString("N"));
            DesktopWindow desktop = null;
            try
            {
                int logs = 0, retries = 0; var errors = new List<Exception>(); var blocked = new List<string>();
                desktop = new DesktopWindow(home,profile,delegate { ++logs; },delegate { ++retries; },errors.Add);
                desktop.Window.Title = "Hindsight - 桌面验收";
                desktop.BrowserInitialized += delegate(CoreWebView2 core) {
                    core.AddWebResourceRequestedFilter("*",CoreWebView2WebResourceContext.All);
                    core.WebResourceRequested += delegate(object sender, CoreWebView2WebResourceRequestedEventArgs e) {
                        bool allowed = DesktopPolicy.IsLocal(home,e.Request.Uri);
                        if (live && e.Request.Method != "GET")
                        {
                            bool read = false;
                            if (e.Request.Method == "POST" && e.Request.Content != null)
                            {
                                string path = new Uri(e.Request.Uri).AbsolutePath;
                                var stream = e.Request.Content;
                                using (var reader = new StreamReader(stream,Encoding.UTF8,false,1024,true))
                                {
                                    var body = Json.Deserialize<Dictionary<string,object>>(reader.ReadToEnd());
                                    if (stream.CanSeek) stream.Position = 0;
                                    object action;
                                    read = (path == "/api/local-preferences/codex" || path == "/api/local-preferences/dsh" || path == "/api/local-llm")
                                        && body != null && body.TryGetValue("action",out action) && (Equals(action,"summary") || Equals(action,"list"));
                                }
                            }
                            if (!read) { blocked.Add(e.Request.Method); allowed = false; }
                        }
                        if (!allowed)
                        {
                            e.Response = core.Environment.CreateWebResourceResponse(new MemoryStream(new byte[0]),403,"Forbidden","Content-Type: text/plain"); return;
                        }
                        if (live) return;
                        bool fail = new Uri(e.Request.Uri).AbsolutePath == "/unavailable";
                        string content = "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'></head><body style='font-family:Segoe UI;background:#f5f7fb'><h1>合成工作空间</h1><a href='/knowledge-banks'>文档库</a><input aria-label='合成输入'><script>document.documentElement.dataset.ready='1'</script></body></html>";
                        e.Response = core.Environment.CreateWebResourceResponse(new MemoryStream(Encoding.UTF8.GetBytes(content)),fail ? 503 : 200,fail ? "Unavailable" : "OK","Content-Type: text/html; charset=utf-8");
                    };
                    core.DownloadStarting += delegate(object sender, CoreWebView2DownloadStartingEventArgs e) { e.Cancel = true; };
                };
                desktop.Window.Loaded += async delegate {
                    try
                    {
                        Check(DesktopPolicy.IsLocal(home,home.GetLeftPart(UriPartial.Authority) + "/knowledge-banks"),"same origin route allowed");
                        Check(!DesktopPolicy.IsLocal(home,"http://127.0.0.1:12345/dashboard"),"different port refused");
                        Check(!DesktopPolicy.IsLocal(home,"http://user@127.0.0.1:" + home.Port + "/"),"userinfo refused");
                        Check(!DesktopPolicy.IsLocal(home,"https://example.com/"),"external top-level navigation refused");
                        Check(!DesktopPolicy.IsLocal(home,"file:///C:/test"),"local file navigation refused");
                        Check(!DesktopPolicy.IsExternal("javascript:alert(1)"),"script protocol refused");
                        Check(!DesktopPolicy.IsExternal("shell:AppsFolder"),"system protocol refused");
                        Check(!DesktopPolicy.IsExternal("http://localhost:12345/"),"other loopback service refused");
                        Check(DesktopPolicy.IsExternal("https://github.com/"),"user-selected external HTTPS supported");
                        Check(desktop.ViewState == "services","Chinese loading view available before runtime initialization");
                        Click(desktop,"OpenLogs"); Check(logs == 1,"main window log action connected");
                        Check(desktop.Window.FindName("Services")==null&&desktop.Window.FindName("MessageServices")==null,"separate service management entries are removed");
                        Check(System.Reflection.Assembly.GetExecutingAssembly().GetManifestResourceStream("Main.xaml")==null,"legacy service window is absent from executable resources");
                        Click(desktop,"Retry"); Check(retries == 1,"retry requests service check while offline");
                        desktop.SetServices(true,false);
                        await Until(delegate { return desktop.ViewState == "ready"; },"initial navigation");
                        Check(true,"native WebView2 initialized and local page rendered");
                        Check(!desktop.Core.Settings.AreHostObjectsAllowed,"native host objects stay disabled");
                        Check(DesktopPolicy.Command(home,home.AbsoluteUri,home.AbsoluteUri,"hs-desktop:stop")==null,"web messages cannot request service termination");
                        Check(DesktopPolicy.Command(home,"https://example.com/",home.AbsoluteUri,"hs-desktop:logs")==null,"external message source refused");
                        Check(DesktopPolicy.Command(home,home.AbsoluteUri,"https://example.com/","hs-desktop:logs")==null,"nonlocal top document refuses message");
                        Check(DesktopPolicy.Command(home,home.AbsoluteUri,home.AbsoluteUri,"hs-desktop:logs")=="logs","local message may only open logs");
                        Check(DesktopPolicy.Command(home,home.AbsoluteUri,home.AbsoluteUri,"hs-desktop:services")==null,"removed service manager command is refused");
                        if (live)
                        {
                            await ScriptUntil(desktop,"document.documentElement.dataset.hsSiteUi==='1' && document.querySelectorAll('.hs-extraction input[type=radio]').length===2","live home loads blue extraction controls");
                            await ScriptUntil(desktop,"getComputedStyle(document.querySelector('.hs-workspace-nav a[aria-current=page]')).backgroundColor==='rgb(38, 63, 99)'","live sidebar uses blue selection");
                            await Until(delegate{return desktop.HeaderMerged;},"desktop header merge");
                            Check(((RowDefinition)desktop.Window.FindName("ToolbarRow")).Height.Value==0,"duplicate native toolbar is collapsed");
                            await ScriptUntil(desktop,"document.querySelectorAll('[data-hs-desktop-header]').length===1&&document.querySelectorAll('.hs-desktop-navigation').length===1&&document.querySelectorAll('.hs-desktop-logs').length===1","desktop actions merge into one page header");
                            await ScriptUntil(desktop,"document.querySelector('#hs-desktop-status')?.textContent==='运行中'&&!document.querySelector('#hs-desktop-services')","live service status and logs replace management button");
                            await desktop.Core.ExecuteScriptAsync("chrome.webview.postMessage('hs-desktop:logs')");
                            await Until(delegate{return logs==2;},"merged log action");Check(true,"merged log action opens log folder callback");
                            await desktop.Core.ExecuteScriptAsync("chrome.webview.postMessage('hs-desktop:stop');chrome.webview.postMessage({action:'services'})");
                            await Task.Delay(100);Check(logs==2,"unknown and object messages have no native effect");
                            foreach(int width in new[]{1000,1100,1360})
                            {
                                desktop.Window.Width=width;await Task.Delay(160);
                                await ScriptUntil(desktop,"document.documentElement.scrollWidth<=innerWidth+1&&document.querySelector('[data-hs-desktop-header]').scrollWidth<=innerWidth+1","merged header fits desktop width "+width);
                            }
                            await desktop.Core.ExecuteScriptAsync("document.querySelector('.hs-workspace-nav a[href=\"/knowledge-banks\"]').click()");
                            await ScriptUntil(desktop,"document.querySelector('h1')?.textContent==='文档库'&&document.querySelectorAll('.hs-desktop-navigation').length===1","client-side navigation keeps one merged toolbar");
                            await desktop.Core.ExecuteScriptAsync("document.querySelector('.hs-workspace-nav a[href=\"/dashboard\"]').click()");
                            await ScriptUntil(desktop,"document.querySelector('h1')?.textContent==='记忆库'&&document.querySelectorAll('.hs-desktop-logs').length===1","client-side return does not duplicate desktop controls");
                            await desktop.Core.ExecuteScriptAsync("document.documentElement.classList.add('dark')");
                            await ScriptUntil(desktop,"getComputedStyle(document.querySelector('.hs-desktop-logs')).color!=='rgb(0, 0, 0)'&&document.querySelectorAll('.hs-desktop-navigation').length===1","merged toolbar supports dark theme");
                            await desktop.Core.ExecuteScriptAsync("document.documentElement.classList.remove('dark')");
                            foreach (string path in new [] { "/knowledge-banks","/banks/personal-preferences","/banks/personal-preferences-dsh" })
                            {
                                desktop.Core.Navigate(home.GetLeftPart(UriPartial.Authority) + path);
                                await Until(delegate { return desktop.ViewState == "ready" && new Uri(desktop.Core.Source).AbsolutePath == path; },"live navigation");
                                await ScriptUntil(desktop,"document.documentElement.dataset.hsSiteUi==='1'","live route rendered " + path);
                                await Until(delegate{return desktop.HeaderMerged;},"merged header on route");Check(true,"merged toolbar follows route "+path);
                                if (path.StartsWith("/banks/"))
                                    await ScriptUntil(desktop,"document.querySelectorAll('.hs-extraction input[type=radio]').length===2 && getComputedStyle(document.querySelector('.hs-extraction [data-start-extraction]')).backgroundColor==='rgb(37, 99, 235)'","live preference controls rendered " + path);
                                else await ScriptUntil(desktop,"document.querySelector('h1').getBoundingClientRect().left>=document.querySelector('.hs-workspace-nav').getBoundingClientRect().right","live document library avoids sidebar overlap");
                            }
                            Check(blocked.Count == 0,"live pages attempted no write operations");
                        }
                        else
                        {
                            Check(!desktop.HeaderMerged,"unrecognized page retains fallback native toolbar");
                            await CloseFlowTests.Run(desktop.Window,Check);
                            desktop.SetNotice("合成服务失败，可在此重试。");
                            Check(((Border)desktop.Window.FindName("NoticeBanner")).Visibility==Visibility.Visible&&
                                ((TextBlock)desktop.Window.FindName("NoticeText")).Text=="合成服务失败，可在此重试。","service failure appears in main window banner");
                            Click(desktop,"NoticeLogs");Check(logs==2,"main error banner retains log action");
                            Click(desktop,"NoticeRetry");await Task.Delay(200);await Until(delegate{return desktop.ViewState=="ready";},"main banner retry");
                            Check(((Border)desktop.Window.FindName("NoticeBanner")).Visibility==Visibility.Collapsed,"retry clears main error banner and reconnects");
                            desktop.SetServices(false,true);
                            Check(!((Button)desktop.Window.FindName("Retry")).IsEnabled,"startup state prevents duplicate retry");
                            desktop.SetNotice("合成启动失败，请重试。");desktop.SetServices(false,false);
                            Check(((TextBlock)desktop.Window.FindName("MessageText")).Text=="合成启动失败，请重试。","startup failure reason remains in main recovery view");
                            Click(desktop,"Retry");Check(retries==2,"offline main retry requests a service check");
                            desktop.SetServices(true,false);await Until(delegate{return desktop.ViewState=="ready";},"restart after synthetic startup failure");
                            desktop.SetServices(true,false,true);
                            Check(desktop.ViewState=="stopping"&&!((Button)desktop.Window.FindName("Retry")).IsEnabled,"stopping state stays in main window and prevents retry");
                            desktop.SetServices(true,false);await Until(delegate{return desktop.ViewState=="ready";},"recover after synthetic stop failure");
                            Check(true,"failed stop can restore existing main page");
                            await ScriptUntil(desktop,"document.querySelector('h1').textContent==='合成工作空间'","synthetic Chinese document rendered");
                            await desktop.Core.ExecuteScriptAsync("document.querySelector('a').click()");
                            await Until(delegate { return desktop.Core.Source.EndsWith("/knowledge-banks") && desktop.ViewState == "ready"; },"internal link");
                            Check(true,"internal links remain in desktop window");
                            Click(desktop,"Back"); await Until(delegate { return desktop.Core.Source.EndsWith("/dashboard") && desktop.ViewState == "ready"; },"back");
                            Check(true,"native back navigation works");
                            Click(desktop,"Forward"); await Until(delegate { return desktop.Core.Source.EndsWith("/knowledge-banks") && desktop.ViewState == "ready"; },"forward");
                            Check(true,"native forward navigation works");
                            Click(desktop,"Home"); await Until(delegate { return desktop.Core.Source.EndsWith("/dashboard") && desktop.ViewState == "ready"; },"home");
                            Click(desktop,"Reload"); await Task.Delay(400); await Until(delegate { return desktop.ViewState == "ready"; },"reload");
                            Check(true,"home and refresh controls work");
                            await desktop.Core.ExecuteScriptAsync("location.href='file:///C:/test'");await Task.Delay(200);
                            Check(desktop.Core.Source.StartsWith(home.GetLeftPart(UriPartial.Authority)),"page cannot navigate embedded window to files");
                            desktop.Core.Navigate(home.GetLeftPart(UriPartial.Authority) + "/unavailable");
                            await Until(delegate { return desktop.ViewState == "navigation-error"; },"HTTP failure");
                            Check(((TextBlock)desktop.Window.FindName("MessageTitle")).Text == "暂时无法加载页面","HTTP error receives Chinese recovery view");
                            desktop.Core.Navigate(home.AbsoluteUri); await Until(delegate { return desktop.ViewState == "ready"; },"recovery");
                            desktop.SetServices(false,false);Check(desktop.ViewState == "services","service loss displays recovery view");
                            desktop.SetServices(true,false);await Until(delegate { return desktop.ViewState == "ready"; },"service return");
                            Check(true,"service recovery reloads existing desktop without restarting backend");
                        }
                        Check(errors.Count == 0,"no native initialization errors");
                        desktop.Window.Close(); Check(desktop.Core == null,"closing window disposes embedded view");
                        if (!live) await CheckMissingRuntime();
                        exit = 0; Console.WriteLine("TOTAL " + checks);
                    }
                    catch (Exception ex) { Console.Error.WriteLine("FAIL " + ex.GetType().Name + " " + ex.Message); }
                    finally { app.Shutdown(); }
                };
                app.Run(desktop.Window);
            }
            catch (Exception ex) { Console.Error.WriteLine("FAIL " + ex.GetType().Name + " " + ex.Message); }
            return exit;
        }

        private static async Task CheckMissingRuntime()
        {
            string previous = Environment.GetEnvironmentVariable("WEBVIEW2_BROWSER_EXECUTABLE_FOLDER");
            DesktopWindow missing = null;
            try
            {
                Environment.SetEnvironmentVariable("WEBVIEW2_BROWSER_EXECUTABLE_FOLDER",Path.Combine(Path.GetTempPath(),Guid.NewGuid().ToString("N")));
                missing = new DesktopWindow(new Uri("http://127.0.0.1:19998/dashboard"),Path.Combine(Path.GetTempPath(),Guid.NewGuid().ToString("N")),delegate {},delegate {},delegate {});
                missing.Window.Show();missing.SetServices(true,false);
                await Until(delegate { return missing.ViewState == "runtime-missing"; },"missing runtime");
                Check(((Button)missing.Window.FindName("RuntimeHelp")).Visibility == Visibility.Visible,"missing runtime shows explicit recovery action");
            }
            finally { Environment.SetEnvironmentVariable("WEBVIEW2_BROWSER_EXECUTABLE_FOLDER",previous);if (missing != null) missing.Window.Close(); }
        }
    }
}
