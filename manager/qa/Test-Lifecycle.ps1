# Opt-in acceptance of the installed desktop entry. Never stops backend services.
[CmdletBinding()]
param([Parameter(Mandatory=$true)][string] $Executable)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$Executable = (Resolve-Path -LiteralPath $Executable).Path
function Get-HindsightServiceSnapshot {
    $snapshot = @{}
    foreach ($port in @(8888,9999)) {
        $listener = @(Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction Stop)
        if ($listener.Count -ne 1 -or $listener[0].LocalAddress -ne '127.0.0.1') { throw '验收要求两个既有服务在本机回环地址运行。' }
        $snapshot[[string]$port] = $listener[0].OwningProcess
    }
    return ($snapshot | ConvertTo-Json -Compress)
}
function Get-HindsightWindow([int] $ProcessId, [string] $Title) {
    $processFilter = New-Object Windows.Automation.PropertyCondition([Windows.Automation.AutomationElement]::ProcessIdProperty,$ProcessId)
    $windows = [Windows.Automation.AutomationElement]::RootElement.FindAll([Windows.Automation.TreeScope]::Descendants,$processFilter)
    foreach ($element in $windows) { if ($element.Current.Name -eq $Title) { return $element } }
    return $null
}
function Wait-HindsightWindow([int] $ProcessId, [string] $Title) {
    for ($attempt=0; $attempt -lt 100; $attempt++) {
        $window = Get-HindsightWindow $ProcessId $Title
        if ($window) { return $window }
        Start-Sleep -Milliseconds 150
    }
    throw ('未找到桌面窗口 ' + $Title)
}
function Invoke-HindsightButton($Window, [string] $AutomationId) {
    $condition = New-Object Windows.Automation.PropertyCondition([Windows.Automation.AutomationElement]::AutomationIdProperty,$AutomationId)
    $button = $Window.FindFirst([Windows.Automation.TreeScope]::Descendants,$condition)
    if (-not $button) { throw ('缺少按钮 ' + $AutomationId) }
    $pattern = $button.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern)
    $pattern.Invoke()
}
$active = @(Get-Process Hindsight -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $Executable })
if ($active.Count) { throw '该安装已有桌面窗口。请保留现有会话，在空闲时验收。' }
$before = Get-HindsightServiceSnapshot
$browserProcesses = @(Get-Process chrome,msedge,firefox -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id)
$app = $null
try {
    $app = Start-Process -FilePath $Executable -WorkingDirectory (Split-Path $Executable -Parent) -WindowStyle Hidden -PassThru
    $window = Wait-HindsightWindow $app.Id 'Hindsight - 工作空间'
    Write-Output 'PASS desktop entry opens independent workspace window'
    $statusCondition = New-Object Windows.Automation.PropertyCondition([Windows.Automation.AutomationElement]::AutomationIdProperty,'DesktopStatus')
    for ($attempt=0; $attempt -lt 100; $attempt++) {
        $status = $window.FindFirst([Windows.Automation.TreeScope]::Descendants,$statusCondition)
        if ($status -and $status.Current.Name -eq '本机服务运行中') { break }
        Start-Sleep -Milliseconds 150
    }
    if (-not $status -or $status.Current.Name -ne '本机服务运行中') { throw '桌面窗口未确认既有服务就绪。' }
    Write-Output 'PASS desktop host detects existing healthy services'
    $second = Start-Process -FilePath $Executable -WorkingDirectory (Split-Path $Executable -Parent) -WindowStyle Hidden -PassThru
    if (-not $second.WaitForExit(5000) -or $second.ExitCode -ne 0) { throw '重复启动未正常返回。' }
    $active = @(Get-Process Hindsight -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $Executable })
    if ($active.Count -ne 1 -or $active[0].Id -ne $app.Id) { throw '重复启动没有复用原窗口。' }
    Write-Output 'PASS repeated launch reuses original desktop process'
    Invoke-HindsightButton $window 'Services'
    $manager = Wait-HindsightWindow $app.Id 'Hindsight - 服务管理'
    Invoke-HindsightButton $manager 'CloseOnly'
    Start-Sleep -Milliseconds 200
    if ($app.HasExited) { throw '关闭服务管理窗口导致工作空间退出。' }
    Write-Output 'PASS closing service manager preserves workspace'
    Invoke-HindsightButton $window 'Services'
    $manager = Wait-HindsightWindow $app.Id 'Hindsight - 服务管理'
    $closePattern = $window.GetCurrentPattern([Windows.Automation.WindowPattern]::Pattern)
    $closePattern.Close()
    if (-not $app.WaitForExit(12000) -or $app.ExitCode -ne 0) { throw '关闭工作空间后桌面进程未正常退出。' }
    Write-Output 'PASS closing workspace exits desktop with service manager open'
    if ((Get-HindsightServiceSnapshot) -ne $before) { throw '后台服务进程与验收前不符。' }
    Write-Output 'PASS existing API and web service processes remain unchanged'
    $newBrowsers = @(Get-Process chrome,msedge,firefox -ErrorAction SilentlyContinue | Where-Object { $_.Id -notin $browserProcesses })
    if ($newBrowsers.Count) { throw '验收期间出现新的外部浏览器进程，请检查。' }
    Write-Output 'PASS desktop lifecycle launches no external browser process'
} finally {
    if ($app -and -not $app.HasExited) {
        $window = Get-HindsightWindow $app.Id 'Hindsight - 工作空间'
        if ($window) { ($window.GetCurrentPattern([Windows.Automation.WindowPattern]::Pattern)).Close() }
    }
}
