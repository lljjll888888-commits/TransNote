# -*- coding: utf-8 -*-
"""把 TransNote 主窗口摆正（1600x1000）、提到最前，并报出**DPI 感知**下的真实矩形。

为什么不用 app/scripts/ui_fix_window.ps1：先前的 PowerShell 版在混合 DPI 下
GetWindowRect 读到的是 1600x32767 这种垃圾值（脚本头部也写了这个坑），
而且 SetForegroundWindow 从后台进程调用经常静默失败。
这里用 ctypes + SetProcessDpiAwareness，读到的是物理像素；窗口矩形与点击坐标才对得上。

用法：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\ui_place_window.py [--x 60 --y 40 --w 1600 --h 1000]
"""
import argparse
import ctypes
import ctypes.wintypes as wt
import sys
import time

user32 = ctypes.windll.user32
user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2

SW_RESTORE = 9
HWND_TOP = 0
SWP_SHOWWINDOW = 0x0040
SWP_NOACTIVATE = 0x0010


class RECT(ctypes.Structure):
    _fields_ = [("Left", wt.LONG), ("Top", wt.LONG), ("Right", wt.LONG), ("Bottom", wt.LONG)]


def find_window(needle="TransNote"):
    found = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def cb(hwnd, _lp):
        if not user32.IsWindowVisible(hwnd):
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        if needle.lower() in buf.value.lower():
            found.append((hwnd, buf.value))
        return True

    user32.EnumWindows(cb, 0)
    return found


def rect_of(hwnd):
    r = RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--x", type=int, default=60)
    ap.add_argument("--y", type=int, default=40)
    ap.add_argument("--w", type=int, default=1600)
    ap.add_argument("--h", type=int, default=1000)
    a = ap.parse_args()

    wins = find_window("TransNote")
    if not wins:
        print("找不到 TransNote 窗口（程序没开？）")
        return 2
    hwnd, title = wins[0]
    b = rect_of(hwnd)
    print(f"窗口 {title!r} hwnd={hwnd}")
    print(f"摆之前：({b.Left},{b.Top}) {b.Right - b.Left}x{b.Bottom - b.Top}")

    user32.ShowWindow(hwnd, SW_RESTORE)
    time.sleep(0.3)
    user32.SetWindowPos(hwnd, HWND_TOP, a.x, a.y, a.w, a.h, SWP_SHOWWINDOW)
    time.sleep(0.6)
    user32.BringWindowToTop(hwnd)
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.6)

    a2 = rect_of(hwnd)
    print(f"摆之后：({a2.Left},{a2.Top}) {a2.Right - a2.Left}x{a2.Bottom - a2.Top}")
    fg = user32.GetForegroundWindow()
    print(f"当前前台窗口：{fg}（TransNote={hwnd}，{'是' if fg == hwnd else '否（被别的窗口挡着，截图会拍到别的）'}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
