using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Management;
using System.Net;
using System.Net.NetworkInformation;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;

namespace HindsightDesktop
{
    internal sealed class ServiceError : Exception
    {
        public ServiceError(string message) : base(message) { }
    }

    internal static class LocalServices
    {
        internal const int ApiPort = 8888;
        internal const int WebPort = 9999;
        internal const string Loopback = "127.0.0.1:";
        internal static readonly string Dashboard = "http://" + Loopback + WebPort + "/dashboard";
        internal static readonly string Root = AppDomain.CurrentDomain.BaseDirectory;
        internal static string FileAt(string path) { return Path.Combine(Root, path); }
        private static readonly string Pythonw = FileAt(@".venv\Scripts\pythonw.exe");
        private static readonly string ApiExe = FileAt(@".venv\Scripts\hindsight-api.exe");
        private static readonly string ApiHost = FileAt(@"manager\api_host.py");
        private static readonly string DataDir = FileAt(@"pg0-home\instances\hindsight\data");
        private static readonly string PgPid = Path.Combine(DataDir, "postmaster.pid");

        // Never pass a localhost health request through a configured proxy or redirect.
        internal static bool Ready(bool web)
        {
            try
            {
                var req = (HttpWebRequest)WebRequest.Create(web ? Dashboard : "http://" + Loopback + ApiPort + "/health");
                req.Proxy = null;
                req.AllowAutoRedirect = false;
                req.Timeout = req.ReadWriteTimeout = 2200;
                req.KeepAlive = false;
                using (var response = (HttpWebResponse)req.GetResponse())
                using (var input = new StreamReader(response.GetResponseStream(), Encoding.UTF8))
                {
                    if (response.StatusCode != HttpStatusCode.OK) return false;
                    char[] buffer = new char[8192];
                    string body = new string(buffer, 0, input.ReadBlock(buffer, 0, buffer.Length));
                    if (web) return body.Contains("Hindsight");
                    var json = new JavaScriptSerializer().Deserialize<Dictionary<string,object>>(body);
                    return json != null && json.ContainsKey("status") && (string)json["status"] == "healthy"
                        && json.ContainsKey("database") && (string)json["database"] == "connected";
                }
            }
            catch (Exception) { return false; }
        }

        private static ProcessStartInfo Hidden(string file, string args)
        {
            return new ProcessStartInfo(file, args) {
                WorkingDirectory = Root, UseShellExecute = false, CreateNoWindow = true,
                WindowStyle = ProcessWindowStyle.Hidden
            };
        }

        internal static bool StartInProgress()
        {
            try { using (LockStartup()) { return false; } }
            catch (IOException) { return true; }
        }

        // Share the same byte-range lock as start-silent.pyw, including the old shortcut.
        private static FileStream LockStartup()
        {
            Directory.CreateDirectory(FileAt("run"));
            var stream = new FileStream(FileAt(@"run\start-silent.lock"), FileMode.OpenOrCreate,
                                        FileAccess.ReadWrite, FileShare.ReadWrite);
            try { stream.Lock(0, 1); return stream; }
            catch { stream.Dispose(); throw; }
        }

        internal static Process Start(bool api, bool web)
        {
            foreach (string file in new [] { Pythonw, ApiExe, FileAt("start-silent.pyw"), FileAt("start-hindsight.ps1"),
                                             FileAt("run_server.py"), FileAt("run_ui.py"), FileAt(".env") })
                if (!File.Exists(file)) throw new ServiceError("缺少 " + Path.GetFileName(file) + "，请从原安装目录启动。");
            if (StartInProgress()) return null;
            var ports = IPGlobalProperties.GetIPGlobalProperties().GetActiveTcpListeners();
            foreach (bool isWeb in new [] { false, true })
            {
                if (isWeb ? web : api) continue;
                int port = isWeb ? WebPort : ApiPort;
                if (ports.Any(p => p.Port == port))
                    throw new ServiceError("端口 " + port + " 已被占用，服务未通过检测。请稍后重试。");
                if (FindWrapper(isWeb) != null)
                    throw new ServiceError("检测到服务进程仍在运行，暂不重复启动。请稍后重试。");
            }
            return Process.Start(Hidden(Pythonw, "-B \"" + FileAt("start-silent.pyw") + "\""));
        }

        [DllImport("shell32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
        private static extern IntPtr CommandLineToArgvW(string command, out int count);
        [DllImport("kernel32.dll")] private static extern IntPtr LocalFree(IntPtr ptr);

        private sealed class Identity
        {
            internal int Id, Parent;
            internal DateTime Born;
            internal string Exe;
            internal string[] Args;
            internal bool HasArg(string token) { return Args.Contains(token, StringComparer.OrdinalIgnoreCase); }
        }

        private static bool Same(string a, string b) { return string.Equals(a, b, StringComparison.OrdinalIgnoreCase); }

        private static Identity Find(int pid)
        {
            if (pid <= 0) return null;
            using (var query = new ManagementObjectSearcher("SELECT ExecutablePath,CommandLine,ParentProcessId,CreationDate FROM Win32_Process WHERE ProcessId=" + pid))
            using (var rows = query.Get())
            foreach (ManagementObject row in rows)
            using (row)
            {
                string cmd = row["CommandLine"] as string;
                string exe = row["ExecutablePath"] as string;
                if (string.IsNullOrEmpty(cmd) || string.IsNullOrEmpty(exe)) return null;
                int n;
                IntPtr ptr = CommandLineToArgvW(cmd, out n);
                if (ptr == IntPtr.Zero) return null;
                try
                {
                    string[] args = new string[n];
                    for (int i=0; i<n; ++i)
                        args[i] = Marshal.PtrToStringUni(Marshal.ReadIntPtr(ptr, i*IntPtr.Size)).Replace('/', Path.DirectorySeparatorChar);
                    return new Identity { Id=pid, Parent=Convert.ToInt32(row["ParentProcessId"]), Exe=exe, Args=args,
                        Born=ManagementDateTimeConverter.ToDateTime((string)row["CreationDate"]).ToUniversalTime() };
                }
                finally { LocalFree(ptr); }
            }
            return null;
        }

        private static int ReadPid(string file)
        {
            int id;
            return File.Exists(file) && int.TryParse(File.ReadLines(file).FirstOrDefault(), out id) && id > 0 ? id : 0;
        }

        private static string PidFile(bool web, string role)
        {
            return FileAt(@"run\" + (web ? "ui" : "api") + "-" + role + ".pid");
        }

        private static Identity FindWrapper(bool web)
        {
            Identity wrapper = Find(ReadPid(PidFile(web, "wrapper")));
            return wrapper != null && Same(wrapper.Exe, Pythonw) && wrapper.HasArg(FileAt(web ? "run_ui.py" : "run_server.py")) ? wrapper : null;
        }

        // Only accept the loopback listener. Never use the port or stale PID files alone to stop anything.
        private static int Listener(int port)
        {
            using (var query = new ManagementObjectSearcher(@"root\StandardCimv2",
                "SELECT LocalAddress,OwningProcess FROM MSFT_NetTCPConnection WHERE State=2 AND LocalPort=" + port))
            using (var rows = query.Get())
            foreach (ManagementObject row in rows)
            using (row)
            {
                if ((string)row["LocalAddress"] == "127.0.0.1") return Convert.ToInt32(row["OwningProcess"]);
                throw new ServiceError("端口 " + port + " 的监听地址与本机配置不符，已取消停止。");
            }
            return 0;
        }

        private static ServiceError Unverified(bool web)
        {
            return new ServiceError("无法核实" + (web ? "管理后台" : "记忆 API ") + "的进程归属，已取消停止。");
        }

        private static Identity Verify(bool web)
        {
            int id = Listener(web ? WebPort : ApiPort);
            Identity wrapper = FindWrapper(web);
            if (id == 0 && wrapper == null) return null;
            Identity leaf = Find(id);
            if (wrapper == null || leaf == null) throw Unverified(web);
            if (web)
            {
                if (!Same(Path.GetFileName(leaf.Exe), "node.exe") ||
                    !leaf.Args.Any(s => s.EndsWith(@"\@vectorize-io\hindsight-control-plane\standalone\server.js", StringComparison.OrdinalIgnoreCase)))
                    throw Unverified(true);
            }
            else if (!(leaf.HasArg(ApiExe) || leaf.HasArg(ApiHost))) throw Unverified(false);

            int child = ReadPid(PidFile(web, "child"));
            bool found = false;
            Identity current = leaf;
            for (int level = 0; current != null && level < 14; ++level)
            {
                if (current.Id == wrapper.Id && current.Born == wrapper.Born && found) return leaf;
                if (current.Id == child)
                    found = web ? Same(Path.GetFileName(current.Exe), "cmd.exe") &&
                        current.Args.Any(x => x.StartsWith(@"@vectorize-io\hindsight-control-plane@", StringComparison.OrdinalIgnoreCase))
                        : Same(current.Exe, ApiExe) || (Same(current.Exe, FileAt(@".venv\Scripts\python.exe")) && current.HasArg(ApiHost));
                Identity parent = Find(current.Parent);
                if (parent == null || parent.Born > current.Born) break;
                current = parent;
            }
            throw Unverified(web);
        }

        private static Identity Database()
        {
            if (!File.Exists(PgPid)) return null;
            var pg = Find(ReadPid(PgPid));
            if (pg != null && pg.Exe.StartsWith(FileAt(@"pg0-home\installation\"), StringComparison.OrdinalIgnoreCase)
                && Same(Path.GetFileName(pg.Exe), "postgres.exe"))
            {
                int data = Array.IndexOf(pg.Args, "-D");
                if (data >= 0 && data+1 < pg.Args.Length && Same(pg.Args[data+1], DataDir)) return pg;
            }
            throw new ServiceError("无法核实本机数据库进程，停止操作已取消。");
        }

        private static Process Pin(Identity expected)
        {
            var proc = Process.GetProcessById(expected.Id);
            try
            {
                // Hold a handle across verification and termination, even if this PID is subsequently reused.
                IntPtr handle = proc.Handle;
                if (proc.HasExited || !Same(proc.MainModule.FileName, expected.Exe) ||
                    Math.Abs((proc.StartTime.ToUniversalTime() - expected.Born).TotalMilliseconds) > 1)
                    throw new ServiceError("服务进程已变化，请重新检测后再试。");
                return proc;
            }
            catch { proc.Dispose(); throw; }
        }

        private static void StopOne(bool web, Identity leaf)
        {
            if (leaf == null) return;
            string[] files = { PidFile(web, "wrapper"), PidFile(web, "child") };
            int[] ids = files.Select(ReadPid).ToArray();
            using (var proc = Pin(leaf))
            {
                if (Listener(web ? WebPort : ApiPort) != leaf.Id) throw Unverified(web);
                if (!web && leaf.HasArg(ApiHost))
                {
                    using (var signal = EventWaitHandle.OpenExisting(@"Local\Hindsight.Stop." + leaf.Id)) signal.Set();
                }
                else
                {
                    // Legacy headless launchers have no Windows shutdown channel. Only stop the verified leaf.
                    proc.Kill();
                }
                if (!proc.WaitForExit(50000)) throw new ServiceError("服务仍在关闭，请稍后再试。");
            }
            for (int i=0; i<30 && FindWrapper(web)!=null; ++i) Thread.Sleep(150);
            if (FindWrapper(web) != null || Listener(web ? WebPort : ApiPort) != 0)
                throw new ServiceError("服务尚未完全退出，请稍后再试。");
            for (int i=0; i<files.Length; ++i)
                if (ids[i] > 0 && ReadPid(files[i]) == ids[i] && Find(ids[i]) == null) File.Delete(files[i]);
        }

        private static void StopDatabase(Identity original)
        {
            Identity pg = Database();
            if (pg == null) return; // The API may have already closed its own pg0 instance.
            if (original == null || pg.Id != original.Id || pg.Born != original.Born || Listener(ApiPort) != 0)
                throw new ServiceError("数据库状态已改变，未执行停止。");
            string ctl = Path.Combine(Path.GetDirectoryName(pg.Exe), "pg_ctl.exe");
            using (var db = Pin(pg))
            using (var proc = Process.Start(Hidden(ctl, "stop -D \"" + DataDir + "\" -m fast -w -t 30")))
                if (!proc.WaitForExit(35000) || proc.ExitCode != 0 || !db.WaitForExit(2000) || File.Exists(PgPid))
                    throw new ServiceError("数据库尚未确认关闭，请检查日志。");
        }

        internal static void Stop(bool verifyOnly)
        {
            FileStream gate;
            try { gate = LockStartup(); }
            catch (IOException) { throw new ServiceError("启动脚本仍在运行，请稍后重试。"); }
            using (gate)
            {
                Identity web = Verify(true), api = Verify(false), pg = Database();
                if (verifyOnly) return;
                StopOne(true, web);
                StopOne(false, api);
                StopDatabase(pg);
            }
        }
    }
}
