# Build the WPF desktop host. SDK packages are cached outside the repository.
[CmdletBinding()]
param(
    [string] $OutputDirectory = (Split-Path $PSScriptRoot -Parent),
    [string] $DependencyPackage,
    [switch] $Offline,
    [switch] $Tests
)
$ErrorActionPreference = 'Stop'
$version = '1.0.3650.58'
$expected = '911A472128C82AC8BAA0C486C23342CC9DD6E7DC50D754E676726642CA065C60'
$fx = Join-Path $env:SystemRoot 'Microsoft.NET/Framework64/v4.0.30319'
if (-not $DependencyPackage) {
    $cache = Join-Path $env:LOCALAPPDATA ('Hindsight/build-cache/WebView2/' + $version)
    New-Item -ItemType Directory -Path $cache -Force | Out-Null
    $DependencyPackage = Join-Path $cache 'Microsoft.Web.WebView2.nupkg'
    if (-not (Test-Path -LiteralPath $DependencyPackage)) {
        if ($Offline) { throw 'WebView2 SDK 缓存缺失，请提供 -DependencyPackage 或允许构建脚本下载。' }
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        $uri = 'https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/' + $version + '/microsoft.web.webview2.' + $version + '.nupkg'
        Invoke-WebRequest -UseBasicParsing -Uri $uri -OutFile ($DependencyPackage + '.tmp')
        if ((Get-FileHash -LiteralPath ($DependencyPackage + '.tmp') -Algorithm SHA256).Hash -ne $expected) { throw 'WebView2 SDK 下载校验失败。' }
        Move-Item -LiteralPath ($DependencyPackage + '.tmp') -Destination $DependencyPackage
    }
}
if ((Get-FileHash -LiteralPath $DependencyPackage -Algorithm SHA256).Hash -ne $expected) { throw 'WebView2 SDK 包与固定版本校验值不符。' }
$OutputDirectory = [IO.Path]::GetFullPath($OutputDirectory)
New-Item -ItemType Directory -Path $OutputDirectory -Force | Out-Null
Add-Type -AssemblyName System.IO.Compression.FileSystem
$archive = [IO.Compression.ZipFile]::OpenRead($DependencyPackage)
try {
    $files = @{
        'lib/net462/Microsoft.Web.WebView2.Core.dll' = 'Microsoft.Web.WebView2.Core.dll'
        'lib/net462/Microsoft.Web.WebView2.Wpf.dll' = 'Microsoft.Web.WebView2.Wpf.dll'
        'build/native/x64/WebView2Loader.dll' = 'WebView2Loader.dll'
        'LICENSE.txt' = 'WebView2-LICENSE.txt'
    }
    foreach ($entry in $files.Keys) {
        $item = $archive.GetEntry($entry)
        if (-not $item) { throw ('WebView2 SDK 包缺少 ' + $entry) }
        [IO.Compression.ZipFileExtensions]::ExtractToFile($item, (Join-Path $OutputDirectory $files[$entry]), $true)
    }
} finally { $archive.Dispose() }
Push-Location $PSScriptRoot
try {
    $references = 'System.dll','System.Core.dll','System.Drawing.dll','System.Xaml.dll','System.Management.dll','System.Web.Extensions.dll','WPF/WindowsBase.dll','WPF/PresentationCore.dll','WPF/PresentationFramework.dll' |
        ForEach-Object { '/reference:' + (Join-Path $fx $_) }
    $references += '/reference:' + (Join-Path $OutputDirectory 'Microsoft.Web.WebView2.Core.dll')
    $references += '/reference:' + (Join-Path $OutputDirectory 'Microsoft.Web.WebView2.Wpf.dll')
    $assets = '/win32icon:Hindsight.ico','/win32manifest:app.manifest','/resource:Main.xaml,Main.xaml','/resource:Desktop.xaml,Desktop.xaml','/resource:Hindsight.ico,Hindsight.ico','/resource:DesktopHeader.js,DesktopHeader.js'
    $output = Join-Path $OutputDirectory 'Hindsight.exe'
    & (Join-Path $fx 'csc.exe') /nologo /target:winexe /platform:x64 /langversion:5 /codepage:65001 /utf8output /optimize+ /warn:4 @references @assets "/out:$output" App.cs LocalServices.cs DesktopWindow.cs DesktopPolicy.cs DesktopCloseFlow.cs DesktopCloseDialog.cs
    if ($LASTEXITCODE -ne 0) { throw 'Hindsight 桌面程序构建失败。' }
    if ($Tests) {
        $testOutput = Join-Path $OutputDirectory 'DesktopTests.exe'
        & (Join-Path $fx 'csc.exe') /nologo /target:exe /platform:x64 /langversion:5 /codepage:65001 /utf8output /optimize+ /warn:4 @references @assets /main:HindsightDesktop.DesktopTests "/out:$testOutput" DesktopWindow.cs DesktopPolicy.cs DesktopCloseFlow.cs DesktopCloseDialog.cs qa\DesktopTests.cs qa\CloseFlowTests.cs
        if ($LASTEXITCODE -ne 0) { throw 'Hindsight 桌面测试构建失败。' }
        $hostOutput = Join-Path $OutputDirectory 'DesktopHostTests.exe'
        & (Join-Path $fx 'csc.exe') /nologo /target:winexe /platform:x64 /langversion:5 /codepage:65001 /utf8output /optimize+ /warn:4 @references @assets "/out:$hostOutput" App.cs DesktopWindow.cs DesktopPolicy.cs DesktopCloseFlow.cs DesktopCloseDialog.cs qa\FakeLocalServices.cs
        if ($LASTEXITCODE -ne 0) { throw 'Hindsight 合成服务宿主构建失败。' }
    }
    Get-Item -LiteralPath $output | Select-Object FullName,Length,LastWriteTime
} finally { Pop-Location }
