#Requires -Version 5.1
<#
.SYNOPSIS
    安装 DSH Desktop 的独立个人偏好插件。
.DESCRIPTION
    在脚本所在目录创建或复用 .venv，安装依赖，再运行 setup_dsh.py install。
    -History 只安装历史导入依赖，不读取会话。-Semantic 只安装本地模型依赖。
    -ModelDir 或配置文件中的 modelDir 会自动启用 -Semantic，不会下载模型。
    -DryRun 仍会准备 Python 环境和依赖，仅检查 DSH 和 Hindsight 的安装条件。
.EXAMPLE
    .\install.ps1 -Config .\local.json -DryRun
.EXAMPLE
    .\install.ps1 -Python python.exe -History -NoShortcut
#>
[CmdletBinding()]
param(
    [ValidateNotNullOrEmpty()][string]$Python,
    [ValidateNotNullOrEmpty()][string]$Config,
    [ValidateNotNullOrEmpty()][string]$DshHome,
    [ValidateRange(1, 65535)][int]$ApiPort,
    [ValidateNotNullOrEmpty()][string]$ModelDir,
    [switch]$History,
    [switch]$Semantic,
    [switch]$NoShortcut,
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false

function Test-DshPythonVersion {
    param([string]$Executable, [string[]]$LauncherArgs = @())
    try {
        & $Executable @LauncherArgs -I -B -X utf8 -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>$null
        return $LASTEXITCODE -eq 0
    } catch {
        return $false
    }
}

function Format-DshArgument {
    param([string]$Value)
    return "'" + $Value.Replace("'", "''") + "'"
}

try {
    if ($env:OS -ne 'Windows_NT') {
        throw '请在 Windows PowerShell 或 Windows 上的 PowerShell 7 中运行。'
    }
    $venv = Join-Path $PSScriptRoot '.venv'
    $interpreter = Join-Path $venv 'Scripts\python.exe'
    $setup = Join-Path $PSScriptRoot 'setup_dsh.py'
    $requirements = @('requirements.txt')
    $installArgs = @('install')
    $check = '& ' + (Format-DshArgument $interpreter) + ' -I -B -X utf8 ' + (Format-DshArgument $setup) + ' check'
    $needModel = $Semantic -or $ModelDir
    if ($Config) {
        try {
            $settings = Get-Content -LiteralPath $Config -Raw -Encoding UTF8 | ConvertFrom-Json
        } catch {
            throw '无法读取配置，请检查 -Config 路径和 JSON 格式。'
        }
        $needModel = $needModel -or $settings.modelDir
        $installArgs += @('--config', $Config)
        $check += ' --config ' + (Format-DshArgument $Config)
    }
    if ($DshHome) {
        $installArgs += @('--dsh-home', $DshHome)
        $check += ' --dsh-home ' + (Format-DshArgument $DshHome)
    }
    if ($ApiPort) { $installArgs += @('--api-port', [string]$ApiPort) }
    if ($ModelDir) { $installArgs += @('--model-dir', $ModelDir) }
    if ($NoShortcut) { $installArgs += '--no-shortcut' }
    if ($DryRun) { $installArgs += '--dry-run' }
    if ($History) { $requirements += 'requirements-history.txt' }
    if ($needModel) { $requirements += 'requirements-semantic.txt' }
    $pipArgs = @()
    foreach ($name in $requirements) {
        $file = Join-Path $PSScriptRoot $name
        if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { throw "找不到 $name，请检查下载的项目。" }
        $pipArgs += @('-r', $file)
    }
    if (-not (Test-Path -LiteralPath $setup -PathType Leaf)) { throw '找不到 setup_dsh.py。' }

    $base = $null
    $launcherArgs = @()
    if ($Python) {
        if (Test-Path -LiteralPath $Python -PathType Leaf) {
            $base = (Get-Item -LiteralPath $Python).FullName
        } else {
            $base = (Get-Command -Name $Python -CommandType Application -ErrorAction SilentlyContinue |
                Select-Object -First 1).Source
        }
        if (-not $base -or -not (Test-DshPythonVersion $base)) {
            throw '请用 -Python 指定可运行的 Python 3.11 或更高版本的 python.exe。'
        }
    }
    if (-not (Test-Path -LiteralPath $venv)) {
        if (-not $base) {
            $launcher = (Get-Command -Name py.exe -CommandType Application -ErrorAction SilentlyContinue |
                Select-Object -First 1).Source
            if ($launcher -and (Test-DshPythonVersion $launcher @('-3'))) {
                $base = $launcher
                $launcherArgs = @('-3')
            } else {
                $base = (Get-Command -Name python.exe -CommandType Application -ErrorAction SilentlyContinue |
                    Select-Object -First 1).Source
                if (-not $base -or -not (Test-DshPythonVersion $base)) {
                    throw '需要 Python 3.11 或更高版本。安装后重试，或用 -Python 指定 python.exe。'
                }
            }
        }
        Write-Host '正在创建项目虚拟环境 .venv。'
        & $base @launcherArgs -I -B -X utf8 -m venv $venv
        if ($LASTEXITCODE -ne 0) { throw '虚拟环境创建失败，请检查 Python 的 venv 和 pip 组件。' }
    }

    # Never repair or clear an existing directory in place. Check both the
    # Windows filesystem objects and Python's own view of the environment.
    foreach ($path in @($venv, (Join-Path $venv 'pyvenv.cfg'), (Join-Path $venv 'Scripts'), $interpreter)) {
        $item = Get-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue
        if (-not $item -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw '已有 .venv 并非完整的独立虚拟环境，或包含重定向。已保留原文件，请换用干净目录。'
        }
    }
    $validate = @'
import pathlib, sys
path = pathlib.Path
venv = path(sys.argv[1])
cfg = (venv / 'pyvenv.cfg').read_text(encoding='utf-8').lower().replace(' ', '')
if (sys.version_info < (3, 11) or sys.prefix == sys.base_prefix or path(sys.prefix) != venv
        or 'include-system-site-packages=false' not in cfg.splitlines()):
    sys.exit(1)
if len(sys.argv) > 2 and path(bytes.fromhex(sys.argv[2]).decode()) != path(sys._base_executable):
    sys.exit(2)
'@
    $validateArgs = @($venv)
    if ($Python) {
        # A requested interpreter can itself be in a virtual environment.
        # ASCII hex avoids changing PowerShell's console encoding for Unicode paths.
        $selected = & $base -I -B -X utf8 -c 'import sys; print(sys._base_executable.encode().hex())'
        if ($LASTEXITCODE -ne 0 -or -not $selected) { throw '无法核实指定的 Python 解释器。' }
        $validateArgs += $selected
    }
    & $interpreter -I -B -X utf8 -c $validate @validateArgs
    if ($LASTEXITCODE -ne 0) {
        throw '已有 .venv 的隔离设置或 Python 版本、路径不匹配。已保留原环境，请换用干净目录。'
    }

    Write-Host '正在为 .venv 安装所选依赖。'
    # The user's global pip cache may be redirected to an unavailable volume.
    & $interpreter -I -B -X utf8 -m pip --isolated --require-virtualenv --disable-pip-version-check --no-cache-dir install @pipArgs
    if ($LASTEXITCODE -ne 0) { throw '依赖安装失败，尚未注册 DSH 插件。' }
    & $interpreter -I -B -X utf8 $setup @installArgs
    if ($LASTEXITCODE -ne 0) { throw '安装器未完成，请查看上方提示。' }
    if ($DryRun) {
        Write-Host '检查结束。正式安装时请移除 -DryRun。'
    } else {
        Write-Host '请用下方命令检查加载时间。如当前版本尚未加载，请保存工作后完全退出并重开 DSH Desktop。'
        Write-Host $check
    }
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
