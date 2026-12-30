using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Interop;
using System.Windows.Threading;

[assembly: AssemblyTitle("Hindsight")]
[assembly: AssemblyProduct("Hindsight")]
[assembly: AssemblyDescription("Hindsight 本地记忆工作空间")]
[assembly: AssemblyVersion("1.0.0.0")]
[assembly: System.Runtime.Versioning.TargetFramework(".NETFramework,Version=v4.8")]

namespace HindsightDesktop
{
    internal sealed class App
    {
        private readonly DesktopWindow desktop;
        private readonly DesktopCloseFlow closeFlow;
        private readonly DispatcherTimer timer = new DispatcherTimer();
        private Process launcher;
        private bool checking, stopping, confirming, busy, closed, ready, apiOnline, webOnline;
        private DateTime deadline;

        [DllImport("user32.dll")] private static extern bool AllowSetForegroundWindow(int pid);
        [DllImport("user32.dll")] private static extern bool SetForegroundWindow(IntPtr hwnd);

        [STAThread]
        public static int Main()
        {
            try
            {
                string name = @"Local\Hindsight.Desktop." + LocalServices.Root.ToUpperInvariant().Replace(Path.DirectorySeparatorChar, '_');
                bool first;
                using (var single = new Mutex(true, name, out first))
                {
                    if (!first)
                    {
                        for (int i=0; i<30; ++i)
                        {
                            EventWaitHandle signal;
                            if (EventWaitHandle.TryOpenExisting(name + ".Activate", out signal))
                            {
                                using (signal)
                                {
                                    var self = Process.GetCurrentProcess();
                                    foreach (var p in Process.GetProcessesByName(self.ProcessName))
                                    using (p)
                                    {
                                        try { if (p.Id!=self.Id && String.Equals(p.MainModule.FileName, self.MainModule.FileName, StringComparison.OrdinalIgnoreCase)) AllowSetForegroundWindow(p.Id); }
                                        catch (Exception) { }
                                    }
                                    signal.Set();
                                }
                                break;
                            }
                            Thread.Sleep(50);
                        }
                        return 0;
                    }
                    using (var wake = new EventWaitHandle(false, EventResetMode.AutoReset, name + ".Activate"))
                    {
                        var application = new Application { ShutdownMode = ShutdownMode.OnExplicitShutdown };
                        var ui = new App();
                        var registration = ThreadPool.RegisterWaitForSingleObject(wake,
                            delegate { ui.desktop.Window.Dispatcher.BeginInvoke(new Action(ui.Activate)); }, null, Timeout.Infinite, false);
                        application.MainWindow = ui.desktop.Window;
                        try { application.Run(ui.desktop.Window); }
                        finally { registration.Unregister(null); single.ReleaseMutex(); }
                    }
                }
                return 0;
            }
            catch (Exception ex)
            {
                Log(ex);
                MessageBox.Show("无法打开工作空间，请检查 logs\\manager.log。", "Hindsight", MessageBoxButton.OK, MessageBoxImage.Error);
                return 1;
            }
        }

        private void Activate()
        {
            if (closed) return;
            desktop.Activate();
            SetForegroundWindow(new WindowInteropHelper(desktop.Window).Handle);
        }

        private App()
        {
            string profile = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "Hindsight", "Desktop", "WebView2");
            desktop = new DesktopWindow(new Uri(LocalServices.Dashboard), profile, OpenLogs,
                delegate { if (ready) desktop.Retry(); else Refresh(true); }, Log);
            closeFlow=new DesktopCloseFlow(delegate {
                confirming=true;
                try {return DesktopCloseDialog.Show(desktop.Window,!busy&&!stopping);}
                finally {confirming=false;}
            },delegate {return !busy&&!stopping;},StopServicesAsync,
                delegate {desktop.Window.Close();},CloseFailed);
            desktop.Window.Closing += delegate(object sender, System.ComponentModel.CancelEventArgs e) {
                if (closeFlow.AllowClose) return;
                e.Cancel=true;
                if (!closeFlow.InProgress) desktop.Window.Dispatcher.BeginInvoke(new Action(async delegate {await closeFlow.RequestAsync();}));
            };
            desktop.Window.Closed += delegate {
                closed = true; timer.Stop();
                if (launcher != null) launcher.Dispose();
                Application.Current.Shutdown();
            };
            timer.Interval = TimeSpan.FromSeconds(5);
            timer.Tick += delegate { Refresh(false); };
            desktop.Window.Loaded += delegate { timer.Start(); Refresh(true); };
        }

        private static void Log(Exception ex)
        {
            try
            {
                Directory.CreateDirectory(LocalServices.FileAt("logs"));
                File.AppendAllText(LocalServices.FileAt(@"logs\manager.log"), DateTime.Now.ToString("s") + " " + ex.GetType().Name + " " + ex.Message + Environment.NewLine);
            }
            catch (Exception) { }
        }

        private void OpenLogs()
        {
            try {
                string folder=LocalServices.FileAt("logs");Directory.CreateDirectory(folder);
                Process.Start(new ProcessStartInfo(folder) { UseShellExecute = true });
            }
            catch (Exception ex) { Log(ex); Notify("无法打开日志文件夹，请检查本机目录权限。"); }
        }

        private void Notify(string value)
        {
            desktop.SetNotice(value);
        }

        private void ShowState(bool api, bool web)
        {
            apiOnline = api; webOnline = web; ready = api && web;
            string text = stopping ? "正在停止" : ready ? "运行中" : busy ? "启动中" : api || web ? "部分可用" : "未就绪";
            timer.Interval = TimeSpan.FromSeconds(busy ? 1 : ready ? 20 : 5);
            desktop.SetServices(ready,busy,stopping,text);
        }

        // Only start on launch or an explicit retry. Refreshing status never restarts a stopped service.
        private async void Refresh(bool autoStart)
        {
            if (closed || checking || stopping || confirming) return;
            checking = true;
            bool api=false, web=false;
            try
            {
                if (autoStart) Notify("");
                var results = await Task.WhenAll(Task.Run(() => LocalServices.Ready(false)), Task.Run(() => LocalServices.Ready(true)));
                if (closed || stopping || confirming) return;
                api = results[0]; web = results[1];
                if (api && web)
                {
                    if (busy || !ready) Notify("");
                    busy = false;
                    if (launcher != null) { launcher.Dispose(); launcher = null; }
                }
                else if (autoStart)
                {
                    busy = true;
                    ShowState(api,web);
                    deadline = DateTime.UtcNow.AddSeconds(410);
                    launcher = await Task.Run(() => LocalServices.Start(api,web));
                }
                else if (busy)
                {
                    bool exited = launcher != null && launcher.HasExited;
                    if (DateTime.UtcNow > deadline || (exited && launcher.ExitCode != 0) ||
                        ((exited || launcher == null) && !await Task.Run(() => LocalServices.StartInProgress())))
                    {
                        busy = false;
                        if (launcher != null) { launcher.Dispose(); launcher = null; }
                        Notify("服务尚未就绪，请检查启动日志或稍后重试。");
                    }
                }
                if (!closed) ShowState(api, web);
            }
            catch (Exception ex)
            {
                busy = false; Log(ex);
                Notify(ex is ServiceError ? ex.Message : "无法启动，请检查安装目录和启动日志。");
                ShowState(api,web);
            }
            finally { checking=false; }
        }

        private async Task StopServicesAsync()
        {
            stopping=true; timer.Stop(); Notify(""); ShowState(apiOnline,webOnline);
            try
            {
                await Task.Run(() => LocalServices.Stop(false));
            }
            finally {stopping=false;}
        }

        private void CloseFailed(Exception ex)
        {
            Log(ex);stopping=false;
            string message=ex is ServiceError?ex.Message:"停止未完成，请检查 logs\\manager.log。";
            ShowState(apiOnline,webOnline);Notify(message);timer.Start();Refresh(false);
        }
    }
}
