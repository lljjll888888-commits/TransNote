# Read the Windows Action Center (toast history) and print notifications that
# came from TransNote. Used to verify the recording notifications really fired.
# ASCII-only.
$ErrorActionPreference = 'Continue'

try {
    [void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
    [void][Windows.UI.Notifications.ToastNotification, Windows.UI.Notifications, ContentType = WindowsRuntime]
    [void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]
} catch {
    Write-Host ('WinRT unavailable: ' + $_.Exception.Message)
    exit 2
}

$notifier = [Windows.UI.Notifications.ToastNotificationManager]::History
$toasts = $notifier.GetHistory()

Write-Host ('toast history count: ' + $toasts.Count)

$found = 0
foreach ($t in $toasts) {
    $xml = $t.Content.GetXml()
    if ($xml -match 'TransNote|recording|录音') {
        $found++
        Write-Host '--- toast ---'
        Write-Host $xml
    }
}

if ($found -eq 0) {
    Write-Host 'no TransNote toasts in history'
} else {
    Write-Host ("matched toasts: " + $found)
}
