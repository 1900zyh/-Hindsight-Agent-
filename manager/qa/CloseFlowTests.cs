using System;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Automation;
using System.Windows.Media;
using System.Windows.Threading;

namespace HindsightDesktop
{
    internal static class CloseFlowTests
    {
        internal static async Task Run(Window owner,Action<bool,string> check)
        {
            int stops=0,closes=0,failures=0;
            DesktopCloseChoice choice=DesktopCloseChoice.Cancel;
            Func<DesktopCloseChoice> choose=delegate {return choice;};
            var flow=new DesktopCloseFlow(choose,delegate {return true;},
                delegate {++stops;return Task.FromResult(0);},delegate {++closes;},delegate {++failures;});
            await flow.RequestAsync();check(stops==0&&closes==0&&!flow.AllowClose&&!flow.InProgress,"cancel keeps window and services unchanged");
            choice=DesktopCloseChoice.CloseWindow;await flow.RequestAsync();
            check(stops==0&&closes==1&&flow.AllowClose,"close-only never calls service termination");
            await flow.RequestAsync();check(closes==1,"completed close is not repeated");
            choice=DesktopCloseChoice.StopServices;var completion=new TaskCompletionSource<int>();
            flow=new DesktopCloseFlow(choose,delegate {return true;},delegate {++stops;return completion.Task;},delegate {++closes;},delegate {++failures;});
            var pending=flow.RequestAsync();await flow.RequestAsync();
            check(stops==1&&closes==1&&flow.InProgress&&!flow.AllowClose,"stop waits for completion and coalesces repeated close");
            completion.SetResult(0);await pending;check(closes==2&&flow.AllowClose,"stop success closes after service completion");
            flow=new DesktopCloseFlow(choose,delegate {return false;},delegate {++stops;return Task.FromResult(0);},delegate {++closes;},delegate {++failures;});
            await flow.RequestAsync();check(stops==1&&closes==2&&!flow.AllowClose,"service startup blocks stop request");
            bool fail=true;flow=new DesktopCloseFlow(choose,delegate {return true;},delegate {
                ++stops;if(fail)throw new InvalidOperationException("synthetic stop failure");return Task.FromResult(0);
            },delegate {++closes;},delegate {++failures;});
            await flow.RequestAsync();check(failures==1&&closes==2&&!flow.AllowClose&&!flow.InProgress,"failed stop keeps window open with recovery available");
            fail=false;await flow.RequestAsync();check(stops==3&&closes==3&&flow.AllowClose,"failed stop can be retried without closing early");
            foreach(var id in new[]{"CancelClose","CloseWindow","StopServices","title-close"})
            {
                bool sawWarning=false,safeDefault=false;
                var activation=owner.Dispatcher.BeginInvoke(new Action(delegate {
                    foreach(Window dialog in Application.Current.Windows)
                    {
                        if(dialog.Title!="Hindsight - 退出选项")continue;
                        sawWarning=Text(dialog).Contains("可能中断");
                        var cancel=Find(dialog,"CancelClose");safeDefault=cancel!=null&&cancel.IsDefault&&cancel.IsCancel;
                        if(id=="title-close")dialog.Close();else Find(dialog,id).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                        break;
                    }
                }),DispatcherPriority.ApplicationIdle);
                var result=DesktopCloseDialog.Show(owner,true);
                await activation.Task;
                var expected=id=="CloseWindow"?DesktopCloseChoice.CloseWindow:id=="StopServices"?DesktopCloseChoice.StopServices:DesktopCloseChoice.Cancel;
                check(result==expected&&sawWarning&&safeDefault,"native exit dialog choice and safe default "+id);
            }
            bool stopDisabled=false;
            var disableCheck=owner.Dispatcher.BeginInvoke(new Action(delegate {
                foreach(Window dialog in Application.Current.Windows)if(dialog.Title=="Hindsight - 退出选项")
                {stopDisabled=!Find(dialog,"StopServices").IsEnabled;Find(dialog,"CancelClose").RaiseEvent(new RoutedEventArgs(Button.ClickEvent));break;}
            }),DispatcherPriority.ApplicationIdle);
            DesktopCloseDialog.Show(owner,false);await disableCheck.Task;check(stopDisabled,"native dialog disables service stop while startup is busy");
        }
        private static Button Find(DependencyObject root,string id)
        {
            var button=root as Button;if(button!=null&&AutomationProperties.GetAutomationId(button)==id)return button;
            for(int i=0;i<VisualTreeHelper.GetChildrenCount(root);++i){var result=Find(VisualTreeHelper.GetChild(root,i),id);if(result!=null)return result;}
            return null;
        }
        private static string Text(DependencyObject root)
        {
            var text=root as TextBlock;string result=text==null?"":text.Text;
            for(int i=0;i<VisualTreeHelper.GetChildrenCount(root);++i)result+=Text(VisualTreeHelper.GetChild(root,i));return result;
        }
    }
}
