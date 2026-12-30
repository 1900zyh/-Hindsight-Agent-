using System;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Automation;
using System.Windows.Media;

namespace HindsightDesktop
{
    internal static class DesktopCloseDialog
    {
        internal static DesktopCloseChoice Show(Window owner, bool canStop)
        {
            var choice=DesktopCloseChoice.Cancel;
            var dialog=new Window { Title="Hindsight - 退出选项",Owner=owner,Width=560,SizeToContent=SizeToContent.Height,
                WindowStartupLocation=WindowStartupLocation.CenterOwner,ResizeMode=ResizeMode.NoResize,ShowInTaskbar=false,
                Background=Brushes.White,Foreground=new SolidColorBrush(Color.FromRgb(36,52,78)),FontFamily=owner.FontFamily,FontSize=13 };
            var body=new StackPanel { Margin=new Thickness(26,24,26,22) };dialog.Content=body;
            body.Children.Add(new TextBlock { Text="关闭 Hindsight",FontSize=21,FontWeight=FontWeights.SemiBold,Margin=new Thickness(0,0,0,12) });
            body.Children.Add(new TextBlock { Text="请选择关闭方式。仅关闭窗口会保留后台服务。",TextWrapping=TextWrapping.Wrap,Margin=new Thickness(0,0,0,12) });
            body.Children.Add(new TextBlock { Text="停止服务会关闭本机记忆接口、管理网页和数据库，正在进行的记忆读写及提取任务可能中断。",
                TextWrapping=TextWrapping.Wrap,Foreground=new SolidColorBrush(Color.FromRgb(148,83,24)),Margin=new Thickness(0,0,0,20) });
            if (!canStop) body.Children.Add(new TextBlock { Text="服务正在启动或停止，请等待完成后再停止服务。",TextWrapping=TextWrapping.Wrap,Margin=new Thickness(0,0,0,12) });
            var buttons=new StackPanel { Orientation=Orientation.Horizontal,HorizontalAlignment=HorizontalAlignment.Right };body.Children.Add(buttons);
            var only=Make(owner,"仅关闭窗口","CloseWindow");only.Background=new SolidColorBrush(Color.FromRgb(37,99,235));only.Foreground=Brushes.White;
            only.Click+=delegate {choice=DesktopCloseChoice.CloseWindow;dialog.Close();};buttons.Children.Add(only);
            var stop=Make(owner,"停止服务并退出","StopServices");stop.IsEnabled=canStop;stop.Foreground=new SolidColorBrush(Color.FromRgb(180,48,66));
            stop.Click+=delegate {choice=DesktopCloseChoice.StopServices;dialog.Close();};buttons.Children.Add(stop);
            var cancel=Make(owner,"取消","CancelClose");cancel.IsCancel=true;cancel.IsDefault=true;cancel.Click+=delegate {dialog.Close();};buttons.Children.Add(cancel);
            dialog.Loaded+=delegate {cancel.Focus();};dialog.ShowDialog();return choice;
        }
        private static Button Make(Window owner,string text,string id)
        {
            var button=new Button {Content=text,Height=36,Padding=new Thickness(13,0,13,0),Margin=new Thickness(4,0,0,0),
                Style=owner.TryFindResource(typeof(Button)) as Style};
            AutomationProperties.SetAutomationId(button,id);return button;
        }
    }
}
