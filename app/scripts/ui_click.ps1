# Click a UI element by name substring. Tries InvokePattern first, falls back to
# a real mouse click at the element's center.
#
# Emits JSON: {"clicked":name,"how":"invoke|mouse","x":..,"y":..}
# Exits 0 on success, 3 if not found.
#
# ASCII-only; pass CJK names via -Name.
param(
    [Parameter(Mandatory = $true)][string]$Name,
    [int]$WaitSeconds = 2,
    [switch]$RightClick,
    # Prefer elements of this UIA control type (e.g. 'Button'). Needed because a
    # modal's body text often contains the same words as its confirm button, and
    # the text node comes first in the tree.
    [string]$PreferType = 'Button',
    # Exact name match instead of substring: clicking the tab '分析' must not hit
    # the topbar button '文件分析' (which comes first in the tree).
    [switch]$Exact
)

$ErrorActionPreference = 'Continue'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

if (-not ('TN_Mouse' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public class TN_Mouse {
    [DllImport("user32.dll")] public static extern bool SetCursorPos(int X, int Y);
    [DllImport("user32.dll")] public static extern void mouse_event(uint f, uint dx, uint dy, uint d, int e);
    public static void Click(int x, int y, bool right) {
        SetCursorPos(x, y);
        System.Threading.Thread.Sleep(140);
        uint down = right ? 0x0008u : 0x0002u;
        uint up   = right ? 0x0010u : 0x0004u;
        mouse_event(down, 0, 0, 0, 0);
        System.Threading.Thread.Sleep(70);
        mouse_event(up, 0, 0, 0, 0);
    }
}
'@
}

$root = [System.Windows.Automation.AutomationElement]::RootElement
$winCond = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::NameProperty, 'TransNote')
$win = $root.FindFirst([System.Windows.Automation.TreeScope]::Children, $winCond)
if ($null -eq $win) { Write-Output '{"error":"window not found"}'; exit 2 }

$all = $win.FindAll([System.Windows.Automation.TreeScope]::Descendants,
    [System.Windows.Automation.Condition]::TrueCondition)

$hit = $null
$fallback = $null
foreach ($e in $all) {
    $n = $e.Current.Name
    if (-not $n) { continue }
    if ($Exact) { if ($n -ne $Name) { continue } }
    elseif ($n -notlike ('*' + $Name + '*')) { continue }
    $t = $e.Current.ControlType.ProgrammaticName -replace 'ControlType\.', ''
    if ($PreferType -ne '' -and $t -eq $PreferType) { $hit = $e; break }
    if ($null -eq $fallback) { $fallback = $e }
}
if ($null -eq $hit) { $hit = $fallback }
if ($null -eq $hit) {
    Write-Output ('{"error":"not found","name":"' + $Name + '"}')
    exit 3
}

$r = $hit.Current.BoundingRectangle
if ($r.Width -le 0 -or $r.Height -le 0) {
    Write-Output ('{"error":"no rect","name":"' + $hit.Current.Name + '"}')
    exit 4
}
$x = [int]($r.X + $r.Width / 2)
$y = [int]($r.Y + $r.Height / 2)

$how = 'mouse'
if (-not $RightClick) {
    try {
        $inv = $hit.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
        $inv.Invoke()
        $how = 'invoke'
    } catch {
        $how = 'mouse'
    }
}
if ($how -eq 'mouse') {
    [TN_Mouse]::Click($x, $y, [bool]$RightClick)
}

Write-Output ('{"clicked":"' + $hit.Current.Name + '","how":"' + $how + '","x":' + $x + ',"y":' + $y + '}')
Start-Sleep -Seconds $WaitSeconds
exit 0
