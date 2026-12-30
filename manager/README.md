# Hindsight 独立桌面窗口

双击安装目录中的 Hindsight.exe 或桌面 Hindsight 快捷方式，直接打开工作空间。窗口使用 WPF 和 Microsoft Edge WebView2，复用已有的本机管理页面。首页、文档库、个人偏好和模型设置仍使用现有接口及数据。

## 使用方式

- 页面正常加载后，顶栏包含后退、前进、刷新、本机服务状态和查看日志，只保留一层主导航和一处品牌标识。点击原有 Hindsight 标识返回工作空间，F5 或 Ctrl+R 刷新当前页面。普通浏览器界面不变。
- 独立服务管理小窗口及入口已移除，旧窗口的 XAML 不再参与构建。
- 加载中、连接失败、缺少运行时或遇到未知页面时，保留原生备用工具栏。启动状态、失败原因、重新连接及查看日志都在主窗口显示。
- 点击工作空间窗口的关闭按钮或按 Alt+F4，弹出仅关闭窗口、停止服务并退出、取消三个选项。取消是默认操作，按 Escape 或关闭弹窗会返回工作空间。
- 仅关闭窗口退出桌面进程，后台服务继续运行。停止服务并退出会停止记忆接口、网页和数据库，弹窗明确提示正在进行的读写及提取任务可能中断。停止失败时保留主窗口并显示错误提示、重试和查看日志，不会假报成功。再次停止服务需重新点击窗口关闭按钮并明确选择。服务启动期间停止选项不可用。
- 重复打开同一安装目录中的程序会激活已有工作空间窗口。
- 启动沿用原管理器的检测和启动机制。正在运行的健康服务继续复用，状态定时检查不会主动重启服务。
- 无法连接、页面返回错误、显示进程退出或缺少运行时时，窗口显示中文提示和恢复操作。
- 页面内的普通内部链接留在桌面窗口。用户主动打开的外部 HTTP 或 HTTPS 链接交给系统默认浏览器，例如 GitHub。桌面窗口正常使用不需要打开外部浏览器。

## 运行依赖与本机状态

支持 Windows x64、.NET Framework 4.8 和 WebView2 Evergreen 运行时。本地记忆服务与网页服务仍需运行，现有控制台使用回环地址。WebView2 运行时可独立于完整 Edge 浏览器安装，缺失时窗口提供微软官方下载页入口，不会静默安装软件。

桌面显示沿用现有服务地址，不修改数据库、模型、智能体归属或偏好提取逻辑。个人偏好的真实提取由用户自行点击启动。

桌面 WebView2 的缓存、Cookie 和页面本地设置保存在当前 Windows 用户的 LocalApplicationData/Hindsight/Desktop/WebView2 目录，与外部浏览器的用户目录分开。该目录可能含私有状态，不应提交到 Git 或与其他用户共享。后台数据仍位于原有目录。

原生宿主不向页面开放宿主对象。顶栏使用受限 WebMessage 命令，只接收当前同源回环页面的后退、前进、刷新、打开固定日志目录与顶栏显示状态消息。已移除的服务管理命令会被拒绝。网页消息无法停止服务、执行任意命令或调用通用原生接口。停止服务仍通过原生弹窗中的明确选择触发。嵌入页面导航限定到配置的同源回环地址，不允许页面跳转至任意文件、系统协议或其他本机服务。外部链接只在用户主动点击时转交系统。

## 构建

在 Windows PowerShell 或 PowerShell 中，从仓库根目录执行以下命令。建议先构建到独立目录，验证通过后再部署。正在运行的桌面程序需要先关闭窗口，后台服务可继续运行。

```powershell
.\manager\Build.ps1 -OutputDirectory .\manager\bin -Tests
```

脚本使用系统 .NET Framework 编译器，固定 WebView2 SDK 为 1.0.3650.58，并校验 NuGet 包的 SHA-256。首次构建从微软官方 NuGet 包下载，后续使用本机缓存。SDK 缓存位于 LocalApplicationData/Hindsight/build-cache。支持通过 DependencyPackage 参数使用预先下载的相同版本包，或使用 Offline 参数禁止自动下载。

交付文件应同时包含 Hindsight.exe、Microsoft.Web.WebView2.Core.dll、Microsoft.Web.WebView2.Wpf.dll、WebView2Loader.dll 和 WebView2-LICENSE.txt。SDK 的许可证随 NuGet 包解压并保留在输出目录。运行时由微软单独提供。

## 验证

以下原生测试会创建短暂的桌面窗口，使用临时 WebView2 用户目录。默认测试拦截全部页面请求并返回合成内容，涵盖中文界面、导航、错误恢复、缺少运行时、服务不可用及关闭释放。测试不启动或停止后台服务。

```powershell
.\manager\bin\DesktopTests.exe
```

显式指定本机首页可验证真实部署页面。该模式阻断外部资源及写入操作，只允许 GET 和 summary、list 两种只读本机查询，不输出或保存记忆正文，不启动提取。

```powershell
.\manager\bin\DesktopTests.exe http://127.0.0.1:9999/dashboard
```

桌面入口与进程生命周期检查见 qa/Test-Lifecycle.ps1。执行前须确保两个已有服务健康运行。该检查只启动和关闭桌面窗口，确认服务 PID 保持不变，同时验证重复启动复用原窗口。不要对未完成的旧桌面会话运行该检查。

退出分支还可使用 qa/Test-StopChoice.ps1 验证。该脚本只接受带合成标记的 DesktopHostTests.exe，测试版本编译时使用 FakeLocalServices.cs 代替真实服务实现。它验证实际 App.cs 的停止成功、停止失败后重试，以及启动失败在主窗口提示和恢复的流程，真实后台保持不变。生产 Hindsight.exe 不包含这个替身，也不读取测试标记文件。

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\manager\qa\Test-StopChoice.ps1 -Executable .\manager\bin\DesktopHostTests.exe
```

## 参考

工具栏沿用当前蓝色界面的边框、圆角与间距，参考 shadcn/ui Sidebar 的导航分层，使用原生 WPF 控件实现，未复制其组件源码。

- [微软 WPF WebView2 入门](https://learn.microsoft.com/microsoft-edge/webview2/get-started/wpf)
- [微软 WebView2 运行时分发说明](https://learn.microsoft.com/microsoft-edge/webview2/concepts/distribution)
- [微软 WebView2 安全建议](https://learn.microsoft.com/microsoft-edge/webview2/concepts/security)
- [shadcn/ui Sidebar](https://ui.shadcn.com/docs/components/sidebar)
