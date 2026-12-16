# Toggle a checkbox in the TransNote window by index (0-based) using keyboard.
#
# UI Automation has no TogglePattern wrapper in this PowerShell surface, so:
#   1. move keyboard focus onto the checkbox via SetFocus()
#   2. send Space
# Prints the before/after toggle state.
#
# ASCII-only.
param(
    [Parameter(Mandatory = $true)][int]$Index,
    [int]$WaitSeconds = 2
)

$ErrorActionPreference = 'Continue'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public class TN_Focus {
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int c);
}
'@

$root = [System.Windows.Automation.AutomationElement]::RootElement
$cond = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::NameProperty, 'TransNote')
$win = $root.FindFirst([System.Windows.Automation.TreeScope]::Children, $cond)
if ($null -eq $win) { Write-Output '{"error":"window not found"}'; exit 2 }

# 让窗口在前台，键盘事件才会进到它
try {
    $h = [IntPtr]$win.Current.NativeWindowHandle
    [TN_Focus]::ShowWindow($h, 9) | Out-Null
    [TN_Focus]::SetForegroundWindow($h) | Out-Null
    Start-Sleep -Milliseconds 400
} catch { }

$all = $win.FindAll([System.Windows.Automation.TreeScope]::Descendants,
    [System.Windows.Automation.Condition]::TrueCondition)

$boxes = @()
foreach ($e in $all) {
    if ($e.Current.ControlType.ProgrammaticName -eq 'ControlType.CheckBox') { $boxes += $e }
}

if ($Index -ge $boxes.Count) {
    Write-Output ('{"error":"index out of range","count":' + $boxes.Count + '}')
    exit 3
}

$box = $boxes[$Index]
if (-not $box.Current.IsEnabled) {
    Write-Output ('{"error":"checkbox disabled","index":' + $Index + '}')
    exit 4
}

$before = $null
try { $before = $box.GetCurrentPropertyValue([System.Windows.Automation.TogglePattern]::ToggleStateProperty) } catch { }

$box.SetFocus()
Start-Sleep -Milliseconds 350

Add-Type -AssemblyName System.Windows.Forms
[System.Windows.Forms.SendKeys]::SendWait(' ')

Start-Sleep -Seconds $WaitSeconds

# 重新取一次（状态变化后元素可能被替换）
$all2 = $win.FindAll([System.Windows.Automation.TreeScope]::Descendants,
    [System.Windows.Automation.Condition]::TrueCondition)
$boxes2 = @()
foreach ($e in $all2) {
    if ($e.Current.ControlType.ProgrammaticName -eq 'ControlType.CheckBox') { $boxes2 += $e }
}
$after = $null
try { $after = $boxes2[$Index].GetCurrentPropertyValue([System.Windows.Automation.TogglePattern]::ToggleStateProperty) } catch { }

Write-Output ('{"index":' + $Index + ',"before":"' + $before + '","after":"' + $after + '"}')
