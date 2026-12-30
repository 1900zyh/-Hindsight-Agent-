using System;
using System.Threading.Tasks;

namespace HindsightDesktop
{
    internal enum DesktopCloseChoice { Cancel, CloseWindow, StopServices }

    // Service termination is injected so acceptance never needs a real stop.
    internal sealed class DesktopCloseFlow
    {
        private readonly Func<DesktopCloseChoice> choose;
        private readonly Func<bool> canStop;
        private readonly Func<Task> stop;
        private readonly Action close;
        private readonly Action<Exception> failed;
        internal bool InProgress { get; private set; }
        internal bool AllowClose { get; private set; }

        internal DesktopCloseFlow(Func<DesktopCloseChoice> choose, Func<bool> canStop, Func<Task> stop, Action close, Action<Exception> failed)
        { this.choose=choose; this.canStop=canStop; this.stop=stop; this.close=close; this.failed=failed; }

        internal async Task RequestAsync()
        {
            if (InProgress || AllowClose) return;
            InProgress=true;
            try
            {
                var choice=choose();
                if (choice!=DesktopCloseChoice.CloseWindow && choice!=DesktopCloseChoice.StopServices) return;
                if (choice==DesktopCloseChoice.StopServices)
                {
                    if (!canStop()) return;
                    await stop();
                }
                AllowClose=true; close();
            }
            catch (Exception ex) { AllowClose=false; failed(ex); }
            finally { InProgress=false; }
        }
    }
}
