# Exercises real App.cs wiring against a separately compiled fake LocalServices.
[CmdletBinding()]
param([Parameter(Mandatory=$true)][string] $Executable)
$ErrorActionPreference='Stop'
$Executable=(Resolve-Path -LiteralPath $Executable).Path
if ([IO.Path]::GetFileName($Executable) -ne 'DesktopHostTests.exe') {throw '此测试只接受合成服务宿主。'}
$assembly=[Reflection.Assembly]::ReflectionOnlyLoadFrom($Executable)
$marker=@($assembly.GetCustomAttributesData() | Where-Object {
    $_.AttributeType.FullName -eq 'System.Reflection.AssemblyMetadataAttribute' -and $_.ConstructorArguments[0].Value -eq 'HindsightSyntheticServiceHost' -and $_.ConstructorArguments[1].Value -eq '1'
})
if($marker.Count -ne 1){throw '此程序不是已标记的合成服务宿主，未执行停止测试。'}
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
function Get-SyntheticWindow([int]$ProcessId,[string]$Title){
    $filter=New-Object Windows.Automation.PropertyCondition([Windows.Automation.AutomationElement]::ProcessIdProperty,$ProcessId)
    $items=[Windows.Automation.AutomationElement]::RootElement.FindAll([Windows.Automation.TreeScope]::Descendants,$filter)
    foreach($element in $items){if($element.Current.Name -eq $Title){return $element}}
    return $null
}
function Wait-SyntheticWindow([int]$ProcessId,[string]$Title){
    for($i=0;$i -lt 100;$i++){ $window=Get-SyntheticWindow $ProcessId $Title;if($window){return $window};Start-Sleep -Milliseconds 100 }
    throw ('未找到合成窗口 '+$Title)
}
function Invoke-SyntheticButton($Window,[string]$Id){
    $condition=New-Object Windows.Automation.PropertyCondition([Windows.Automation.AutomationElement]::AutomationIdProperty,$Id)
    $button=$Window.FindFirst([Windows.Automation.TreeScope]::Descendants,$condition)
    if(-not $button){throw ('未找到合成按钮 '+$Id)}
    ($button.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern)).Invoke()
}
$folder=Split-Path $Executable -Parent
$stopFile=Join-Path $folder 'qa-synthetic-stop.txt'
$failureFlag=Join-Path $folder 'qa-stop-failure.flag'
$before=@(Get-NetTCPConnection -State Listen -LocalPort 8888,9999 | Select-Object LocalPort,OwningProcess | Sort-Object LocalPort) | ConvertTo-Json -Compress
$app=$null
try{
    foreach($fail in @($false,$true)){
        if(Test-Path -LiteralPath $stopFile){Remove-Item -LiteralPath $stopFile}
        if($fail){Set-Content -LiteralPath $failureFlag -Value 'synthetic'}
        $app=Start-Process -FilePath $Executable -WorkingDirectory $folder -WindowStyle Hidden -PassThru
        $window=Wait-SyntheticWindow $app.Id 'Hindsight - 工作空间'
        ($window.GetCurrentPattern([Windows.Automation.WindowPattern]::Pattern)).Close()
        $dialog=Wait-SyntheticWindow $app.Id 'Hindsight - 退出选项'
        Invoke-SyntheticButton $dialog 'StopServices'
        if($fail){
            for($attempt=0;$attempt -lt 100;$attempt++){
                $noticeCondition=New-Object Windows.Automation.PropertyCondition([Windows.Automation.AutomationElement]::AutomationIdProperty,'NoticeText')
                $notice=$window.FindFirst([Windows.Automation.TreeScope]::Descendants,$noticeCondition)
                if($notice -and $notice.Current.Name -eq '合成停止失败，后台保持运行。'){break}
                Start-Sleep -Milliseconds 100
            }
            if(-not $notice -or $notice.Current.Name -ne '合成停止失败，后台保持运行。'){throw '停止失败未在主窗口显示原因。'}
            if(Get-SyntheticWindow $app.Id 'Hindsight - 服务管理'){throw '停止失败时打开了旧服务管理窗口。'}
            if($app.HasExited){throw '合成停止失败后主程序退出。'}
            if(-not (Test-Path -LiteralPath $stopFile)){throw '未调用合成停止函数。'}
            Write-Output 'PASS stop failure stays in main window with recovery controls'
            Remove-Item -LiteralPath $failureFlag
            ($window.GetCurrentPattern([Windows.Automation.WindowPattern]::Pattern)).Close()
            $dialog=Wait-SyntheticWindow $app.Id 'Hindsight - 退出选项'
            Invoke-SyntheticButton $dialog 'StopServices'
        }
        if(-not $app.WaitForExit(12000) -or $app.ExitCode -ne 0){throw '合成停止成功后没有退出桌面。'}
        $expected=if($fail){2}else{1}
        if(@(Get-Content -LiteralPath $stopFile).Count -ne $expected){throw '合成停止调用次数不符。'}
        Write-Output ('PASS stop-service choice follows App.cs termination flow, recovery='+$fail)
        $app=$null
    }
    $offlineFlag=Join-Path $folder 'qa-service-offline.flag'
    $startFailureFlag=Join-Path $folder 'qa-start-failure.flag'
    Set-Content -LiteralPath $offlineFlag -Value 'synthetic'
    Set-Content -LiteralPath $startFailureFlag -Value 'synthetic'
    $app=Start-Process -FilePath $Executable -WorkingDirectory $folder -WindowStyle Hidden -PassThru
    $window=Wait-SyntheticWindow $app.Id 'Hindsight - 工作空间'
    for($attempt=0;$attempt -lt 100;$attempt++){
        $noticeCondition=New-Object Windows.Automation.PropertyCondition([Windows.Automation.AutomationElement]::AutomationIdProperty,'NoticeText')
        $notice=$window.FindFirst([Windows.Automation.TreeScope]::Descendants,$noticeCondition)
        if($notice -and $notice.Current.Name -eq '合成启动失败，请重试。'){break}
        Start-Sleep -Milliseconds 100
    }
    if(-not $notice -or $notice.Current.Name -ne '合成启动失败，请重试。'){throw '合成启动失败未在主窗口显示原因。'}
    if(Get-SyntheticWindow $app.Id 'Hindsight - 服务管理'){throw '合成启动失败打开了旧服务管理窗口。'}
    Write-Output 'PASS startup failure is handled entirely in main window'
    Remove-Item -LiteralPath $startFailureFlag
    Invoke-SyntheticButton $window 'Retry'
    for($attempt=0;$attempt -lt 100;$attempt++){
        $logCondition=New-Object Windows.Automation.PropertyCondition([Windows.Automation.AutomationElement]::AutomationIdProperty,'hs-desktop-logs')
        $logButton=$window.FindFirst([Windows.Automation.TreeScope]::Descendants,$logCondition)
        if($logButton){break}
        Start-Sleep -Milliseconds 150
    }
    if(-not $logButton){throw '合成启动失败后重试未恢复工作空间。'}
    Write-Output 'PASS main retry recovers synthetic startup without opening extra window'
    ($window.GetCurrentPattern([Windows.Automation.WindowPattern]::Pattern)).Close()
    $dialog=Wait-SyntheticWindow $app.Id 'Hindsight - 退出选项'
    Invoke-SyntheticButton $dialog 'CloseWindow'
    if(-not $app.WaitForExit(12000) -or $app.ExitCode -ne 0){throw '合成重试后关闭失败。'}
    $app=$null
    $after=@(Get-NetTCPConnection -State Listen -LocalPort 8888,9999 | Select-Object LocalPort,OwningProcess | Sort-Object LocalPort) | ConvertTo-Json -Compress
    if($before -ne $after){throw '真实服务进程发生变化。'}
    Write-Output 'PASS simulated stop acceptance leaves real services unchanged'
}finally{
    foreach($name in @('qa-stop-failure.flag','qa-start-failure.flag','qa-service-offline.flag')){
        $path=Join-Path $folder $name;if(Test-Path -LiteralPath $path){Remove-Item -LiteralPath $path}
    }
    if($app -and -not $app.HasExited){
        $dialog=Get-SyntheticWindow $app.Id 'Hindsight - 退出选项'
        if(-not $dialog){$window=Get-SyntheticWindow $app.Id 'Hindsight - 工作空间';if($window){($window.GetCurrentPattern([Windows.Automation.WindowPattern]::Pattern)).Close();$dialog=Wait-SyntheticWindow $app.Id 'Hindsight - 退出选项'}}
        if($dialog){Invoke-SyntheticButton $dialog 'CloseWindow'}
    }
}
