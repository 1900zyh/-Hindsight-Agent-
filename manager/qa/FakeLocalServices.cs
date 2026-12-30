// Compiled only into DesktopHostTests.exe. This file contains no real service operations.
using System;
using System.Diagnostics;
using System.IO;

[assembly: System.Reflection.AssemblyMetadata("HindsightSyntheticServiceHost","1")]
namespace HindsightDesktop
{
    internal sealed class ServiceError:Exception {internal ServiceError(string text):base(text) {}}
    internal static class LocalServices
    {
        internal const int ApiPort=8888,WebPort=9999;
        internal const string Loopback="127.0.0.1:";
        internal static readonly string Root=AppDomain.CurrentDomain.BaseDirectory;
        internal static readonly string Dashboard="http://"+Loopback+WebPort+"/dashboard";
        internal static string FileAt(string path) {return Path.Combine(Root,path);}
        internal static bool Ready(bool web) {return !File.Exists(FileAt("qa-service-offline.flag"));}
        internal static bool StartInProgress() {return false;}
        internal static Process Start(bool api,bool web)
        {
            File.AppendAllText(FileAt("qa-synthetic-start.txt"),"simulated-start"+Environment.NewLine);
            if(File.Exists(FileAt("qa-start-failure.flag")))throw new ServiceError("合成启动失败，请重试。");
            string offline=FileAt("qa-service-offline.flag");if(File.Exists(offline))File.Delete(offline);
            return null;
        }
        internal static void Stop(bool verifyOnly)
        {
            File.AppendAllText(FileAt("qa-synthetic-stop.txt"),"simulated-stop"+Environment.NewLine);
            if(File.Exists(FileAt("qa-stop-failure.flag")))throw new ServiceError("合成停止失败，后台保持运行。");
        }
    }
}
