# Measure the analysis header inside the webview by executing JS through the
# DevTools protocol-free route: we ask the page to report layout via the
# window title trick is not available, so instead we use a tiny injected page?
# -- Not possible without devtools. This script instead reports the *client*
# rect and the UIA bounding rect of the panel, so we can tell whether the
# reported overflow is real or an automation artefact.
#
# ASCII-only.
param([string]$Out = '')

$ErrorActionPreference = 'Continue'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public class TN_Geom {
    [DllImport("user32.dll")] public static extern bool GetClientRect(IntPtr h, out RECT r);
    [DllImport("user32.dll")] public static extern bool ClientToScreen(IntPtr h, ref POINT p);
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
    [StructLayout(LayoutKind.Sequential)] public struct POINT { public int X, Y; }
}
'@

$p = Get-Process -Name 'transnote-app' -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $p) { Write-Host 'app not running'; exit 2 }
$h = $p.MainWindowHandle

$r = New-Object TN_Geom+RECT
[TN_Geom]::GetClientRect($h, [ref]$r) | Out-Null
$o = New-Object TN_Geom+POINT
[TN_Geom]::ClientToScreen($h, [ref]$o) | Out-Null
$cw = $r.Right - $r.Left
$ch = $r.Bottom - $r.Top
Write-Host ("client ${cw}x${ch} at ({0},{1})" -f $o.X, $o.Y)

$root = [System.Windows.Automation.AutomationElement]::RootElement
$cond = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::NameProperty, 'TransNote')
$win = $root.FindFirst([System.Windows.Automation.TreeScope]::Children, $cond)
$all = $win.FindAll([System.Windows.Automation.TreeScope]::Descendants,
    [System.Windows.Automation.Condition]::TrueCondition)

# 面板根（AnalysisPanel 的第一个 tab 的父级）不好拿，就直接列出
# list elements, compare right edge with client width
$limit = $o.X + $cw
Write-Host ("client right edge = $limit")
foreach ($e in $all) {
    $n = $e.Current.Name
    if (-not $n) { continue }
    if ($n -notmatch '生成|章节|术语表|摘要|已生成') { continue }
    $b = $e.Current.BoundingRectangle
    $right = [int]($b.X + $b.Width)
    $flag = if ($right -gt $limit) { '  OVERFLOW' } else { '' }
    Write-Host ("  [{0,-7}] x={1,6} w={2,6} right={3,6}  {4}{5}" -f `
        ($e.Current.ControlType.ProgrammaticName -replace 'ControlType\.',''), `
        [int]$b.X, [int]$b.Width, $right, $n.Substring(0, [Math]::Min(14, $n.Length)), $flag)
}
