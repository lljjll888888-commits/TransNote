"""按一次 Ctrl+Alt+R（用来验证全局录音快捷键）。

用 ctypes 直接调 keybd_event，避免 PowerShell 里嵌套 here-string 的引号地狱。
"""
import ctypes
import sys
import time

user32 = ctypes.windll.user32
KEYUP = 0x0002
VK_CONTROL = 0x11
VK_MENU = 0x12  # Alt
VK_R = 0x52


def press() -> None:
    user32.keybd_event(VK_CONTROL, 0, 0, 0)
    user32.keybd_event(VK_MENU, 0, 0, 0)
    time.sleep(0.08)
    user32.keybd_event(VK_R, 0, 0, 0)
    time.sleep(0.08)
    user32.keybd_event(VK_R, 0, KEYUP, 0)
    user32.keybd_event(VK_MENU, 0, KEYUP, 0)
    user32.keybd_event(VK_CONTROL, 0, KEYUP, 0)


if __name__ == "__main__":
    press()
    print("sent Ctrl+Alt+R")
    sys.exit(0)
