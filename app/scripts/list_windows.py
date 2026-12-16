"""枚举当前所有可见的顶层窗口及其所属进程。

用途：验证「启动 TransNote 时是否会弹出 PowerShell/控制台窗口」。
拖动前后各跑一次，对比结果即可。
"""
import ctypes
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)

WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]

import subprocess


def proc_name(pid):
    try:
        out = subprocess.run(
            ["cmd", "/c", f'tasklist /FI "PID eq {pid}" /NH /FO CSV'],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
        ).stdout
        first = out.strip().splitlines()[0] if out.strip() else ""
        return first.split(",")[0].strip('"')
    except Exception:
        return "?"


rows = []


def cb(hwnd, _lparam):
    if not user32.IsWindowVisible(hwnd):
        return True
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    cls = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, cls, 256)
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    title = buf.value
    if title or cls.value in ("ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS"):
        rows.append((pid.value, proc_name(pid.value), cls.value, title))
    return True


user32.EnumWindows(WNDENUMPROC(cb), 0)

print(f"可见顶层窗口共 {len(rows)} 个")
print()
interesting = [r for r in rows if r[1].lower().startswith(("powershell", "pwsh", "cmd", "conhost", "python", "windowsterminal"))]
if interesting:
    print("!! 与终端/Python 相关的窗口：")
    for pid, name, cls, title in interesting:
        print(f"   pid={pid:<8} {name:<20} [{cls}] {title!r}")
else:
    print("没有 PowerShell / cmd / conhost / python 的可见窗口")
print()
for pid, name, cls, title in rows:
    if "transnote" in name.lower() or "TransNote" in title:
        print(f"应用窗口: pid={pid} {name} [{cls}] {title!r}")
