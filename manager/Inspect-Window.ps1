# Read-only snapshot. Run from an interactive Windows session with the app open.
# A snapshot cannot exclude a briefly flashed console or a tab in Windows Terminal.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
if (-not ('HindsightInspection' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;

public static class HindsightInspection {
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hwnd);
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hwnd);
    [DllImport("user32.dll")] public static extern IntPtr GetWindow(IntPtr hwnd, int cmd);
    [DllImport("user32.dll")] public static extern int GetWindowLong(IntPtr hwnd, int index);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    public static extern IntPtr FindWindowEx(IntPtr parent, IntPtr after, string cls, string title);
    [DllImport("ntdll.dll")]
    static extern int NtQueryInformationProcess(IntPtr process, int infoClass, out IntPtr value, int size, out int length);

    [DllImport("user32.dll")]
    public static extern uint GetWindowThreadProcessId(IntPtr hwnd, out int processId);

    // Undocumented ProcessConsoleHostProcess is only a hint. Never treat a
    // nonzero host PID as evidence of a visible console window.
    public static long? ConsoleHostHint(IntPtr process) {
        IntPtr host; int length;
        if (NtQueryInformationProcess(process, 49, out host, IntPtr.Size, out length) != 0 || length != IntPtr.Size)
            return null;
        return host.ToInt64() & ~3L;
    }
}
'@
}

function Get-HindsightSubsystem([string] $Path) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return 'Missing' }
    $reader = [IO.BinaryReader]::new([IO.File]::OpenRead($Path))
    try {
        if ($reader.ReadUInt16() -ne 0x5A4D) { return 'Invalid' }
        $reader.BaseStream.Position = 0x3C
        $header = $reader.ReadUInt32()
        $reader.BaseStream.Position = $header
        if ($reader.ReadUInt32() -ne 0x4550) { return 'Invalid' }
        # Both PE32 and PE32+ store Subsystem at optional header offset 68.
        $reader.BaseStream.Position = $header + 24 + 68
        switch ($reader.ReadUInt16()) {
            2 { 'Windows GUI' }
            3 { 'Windows Console' }
            default { 'Other' }
        }
    } finally { $reader.Dispose() }
}

function Get-HindsightConsoleSnapshot($App) {
    $appId = $App.Id
    $hostHint = [HindsightInspection]::ConsoleHostHint($App.Handle)
    $parentHint = $null
    $parentId = (Get-CimInstance Win32_Process -Filter "ProcessId=$appId" -Property ParentProcessId).ParentProcessId
    if ($parentId) {
        $parent = Get-Process -Id $parentId -ErrorAction SilentlyContinue
        try {
            if ($parent -and $parent.StartTime -le $App.StartTime) {
                $parentHint = [HindsightInspection]::ConsoleHostHint($parent.Handle)
            }
        } catch { $parentHint = $null }
    }
    $childIds = @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$appId" -Property ProcessId,CreationDate |
        Where-Object { $_.CreationDate -ge $App.StartTime } | Select-Object -ExpandProperty ProcessId)
    $shared = $hostHint -gt 0 -and $hostHint -eq $parentHint
    $console = [IntPtr]::Zero
    $ownVisible = $false
    $parentVisible = $false
    $hintVisible = $false
    while (($console = [HindsightInspection]::FindWindowEx([IntPtr]::Zero, $console, 'ConsoleWindowClass', $null)) -ne [IntPtr]::Zero) {
        if (-not [HindsightInspection]::IsWindowVisible($console)) { continue }
        $ownerId = 0
        [void][HindsightInspection]::GetWindowThreadProcessId($console, [ref]$ownerId)
        if ($ownerId -eq $appId -or $ownerId -in $childIds) { $ownVisible = $true }
        if ($ownerId -eq $parentId -or $ownerId -eq $parentHint) { $parentVisible = $true }
        if ($ownerId -eq $hostHint) { $hintVisible = $true }
    }
    $association = if ($null -eq $hostHint) { 'Unknown' }
        elseif ($hostHint -eq 0) { 'No host reported' }
        elseif ($shared) { 'Same host as parent' }
        elseif ($hintVisible) { 'Host with visible classic console' }
        else { 'No visible classic console for host (possibly hidden or pseudoconsole)' }
    [pscustomobject]@{
        VisibleAppOrChildConsole = $ownVisible
        VisibleParentConsole = $parentVisible
        VisibleHostConsole = $hintVisible
        AssociationHint = $association
    }
}

function Get-HindsightControls([IntPtr] $WindowHandle, [switch] $Taskbar) {
    $root = [System.Windows.Automation.AutomationElement]::FromHandle($WindowHandle)
    $property = [System.Windows.Automation.AutomationElement]::ControlTypeProperty
    $kinds = @([System.Windows.Automation.ControlType]::Button)
    if (-not $Taskbar) { $kinds += [System.Windows.Automation.ControlType]::Text }
    foreach ($kind in $kinds) {
        $filter = [System.Windows.Automation.PropertyCondition]::new($property, $kind)
        $elements = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $filter)
        foreach ($element in $elements) {
            $item = $element.Current
            if ($Taskbar -and $item.Name -notmatch '^Hindsight\b') { continue }
            if ($item.Name) {
                [pscustomobject]@{
                    Type = $kind.ProgrammaticName.Substring(12)
                    Name = $item.Name
                    Enabled = $item.IsEnabled
                    Offscreen = $item.IsOffscreen
                }
            }
        }
    }
}

$exe = Join-Path (Split-Path $PSScriptRoot -Parent) 'Hindsight.exe'
$apps = @(Get-Process -Name Hindsight -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe })
$windows = foreach ($app in $apps) {
    $hwnd = $app.MainWindowHandle
    $style = [HindsightInspection]::GetWindowLong($hwnd, -16)
    $exStyle = [HindsightInspection]::GetWindowLong($hwnd, -20)
    $owner = [HindsightInspection]::GetWindow($hwnd, 4)
    $controls = @()
    $uiaError = $null
    if ($hwnd -ne [IntPtr]::Zero) {
        try { $controls = @(Get-HindsightControls $hwnd) }
        catch { $uiaError = $_.Exception.GetType().Name }
    }
    [pscustomobject]@{
        PID = $app.Id
        Title = $app.MainWindowTitle
        Handle = $hwnd.ToInt64()
        Owner = $owner.ToInt64()
        Visible = [HindsightInspection]::IsWindowVisible($hwnd)
        Minimized = [HindsightInspection]::IsIconic($hwnd)
        CanMinimize = [bool]($style -band 0x20000)
        AppWindow = [bool]($exStyle -band 0x40000)
        ToolWindow = [bool]($exStyle -band 0x80)
        Console = Get-HindsightConsoleSnapshot $app
        Controls = $controls
        UIAError = $uiaError
    }
}

$taskbars = foreach ($class in 'Shell_TrayWnd','Shell_SecondaryTrayWnd') {
    $bar = [IntPtr]::Zero
    while (($bar = [HindsightInspection]::FindWindowEx([IntPtr]::Zero, $bar, $class, $null)) -ne [IntPtr]::Zero) {
        $matchesFound = @()
        $status = 'No matching button exposed by UI Automation'
        try {
            $matchesFound = @(Get-HindsightControls $bar -Taskbar)
            if ($matchesFound.Count) { $status = 'Matched' }
        } catch { $status = 'UI Automation unavailable: ' + $_.Exception.GetType().Name }
        [pscustomobject]@{ Class = $class; Status = $status; Buttons = $matchesFound }
    }
}
[pscustomobject]@{
    Subsystem = Get-HindsightSubsystem $exe
    ProcessCount = $apps.Count
    Windows = @($windows)
    TaskbarAvailable = $null -ne $taskbars
    Taskbars = @($taskbars)
} | ConvertTo-Json -Depth 6
