# Probe the TransNote window: find an element by name substring and/or print a
# UI Automation snapshot at a screen point. All output is JSON to stdout so a
# caller can pick out coordinates.
#
# ASCII-only. CJK comes in through parameters (PowerShell corrupts CJK literals
# inside BOM-less .ps1 files).
#
# Usage:
#   powershell -File ui_probe.ps1 -Find 'zztest'
#   powershell -File ui_probe.ps1 -AtX 180 -AtY 520
param(
    [string]$Find = '',
    [int]$AtX = -1,
    [int]$AtY = -1,
    [switch]$Dump
)

$ErrorActionPreference = 'Continue'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

$out = @()

function SafeInt([double]$v) {
    if ([double]::IsNaN($v) -or [double]::IsInfinity($v)) { return -1 }
    if ($v -gt 100000) { return -1 }
    if ($v -lt -100000) { return -1 }
    return [int]$v
}

$root = [System.Windows.Automation.AutomationElement]::RootElement
$winCond = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::NameProperty, 'TransNote')
$win = $root.FindFirst([System.Windows.Automation.TreeScope]::Children, $winCond)
if ($null -eq $win) { Write-Output '{"error":"window not found"}'; exit 2 }

if ($AtX -ge 0 -and $AtY -ge 0) {
    $pt = New-Object System.Windows.Point($AtX, $AtY)
    $el = [System.Windows.Automation.AutomationElement]::FromPoint($pt)
    while ($el -ne $null) {
        $r = $el.Current.BoundingRectangle
        $out += [pscustomobject]@{
            name = $el.Current.Name
            type = ($el.Current.ControlType.ProgrammaticName -replace 'ControlType\.', '')
            x    = (SafeInt $r.X)
            y    = (SafeInt $r.Y)
            w    = (SafeInt $r.Width)
            h    = (SafeInt $r.Height)
            depth = 'ancestor'
        }
        $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
        $el = $walker.GetParent($el)
        if ($el -eq $win) { break }
    }
    $out | ConvertTo-Json -Compress
    exit 0
}

$all = $win.FindAll([System.Windows.Automation.TreeScope]::Descendants,
    [System.Windows.Automation.Condition]::TrueCondition)

foreach ($e in $all) {
    $n = $e.Current.Name
    $t = $e.Current.ControlType.ProgrammaticName -replace 'ControlType\.', ''
    if (-not $Dump) {
        if (-not $n) { continue }
        if ($Find -ne '' -and $n -notlike ('*' + $Find + '*')) { continue }
    }
    $r = $e.Current.BoundingRectangle
    $out += [pscustomobject]@{
        name = $n
        type = $t
        x    = (SafeInt $r.X)
        y    = (SafeInt $r.Y)
        w    = (SafeInt $r.Width)
        h    = (SafeInt $r.Height)
    }
}

$out | ConvertTo-Json -Compress
