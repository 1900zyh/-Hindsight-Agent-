# Build only the desktop manager with the installed .NET Framework compiler.
$ErrorActionPreference = 'Stop'
$fx = Join-Path $env:SystemRoot 'Microsoft.NET/Framework64/v4.0.30319'
$output = Join-Path (Split-Path $PSScriptRoot -Parent) 'Hindsight.exe'
Push-Location $PSScriptRoot
try {
    $references = 'System.dll','System.Core.dll','System.Xaml.dll','System.Management.dll','System.Web.Extensions.dll','WPF/WindowsBase.dll','WPF/PresentationCore.dll','WPF/PresentationFramework.dll' |
        ForEach-Object { '/reference:' + (Join-Path $fx $_) }
    $assets = '/win32icon:Hindsight.ico','/win32manifest:app.manifest','/resource:Main.xaml,Main.xaml','/resource:Hindsight.ico,Hindsight.ico'
    & (Join-Path $fx 'csc.exe') /nologo /target:winexe /platform:x64 /langversion:5 /codepage:65001 /utf8output /optimize+ /warn:4 @references @assets "/out:$output" App.cs LocalServices.cs
    if ($LASTEXITCODE -ne 0) { throw 'Hindsight desktop build failed' }
    Get-Item -LiteralPath $output | Select-Object FullName,Length,LastWriteTime
} finally { Pop-Location }
