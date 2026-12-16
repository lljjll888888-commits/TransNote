# Shared helper for the ui_*.ps1 verification scripts: find the REAL app window
# and bring it to the foreground.
#
# Why not $p.MainWindowHandle: .NET picks "a" top-level window, which is not
# always the app window. Measured 2026-09-27: after the real window was
# minimized, MainWindowHandle pointed at a 24x24 helper window at (0,0) -- so
# clicks landed on arbitrary screen points and PrintWindow captured a 24x24
# image, which looks exactly like "the app did not react".
# We enumerate the process's top-level windows and take the LARGEST one, then
# restore it if minimized.
#
# ASCII only: Windows PowerShell reads BOM-less .ps1 with the ANSI code page,
# so non-ASCII text inside a script corrupts parsing.
if (-not ("TN_UiWin" -as [type])) {
Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
public class TN_UiWin {
  public delegate bool EnumProc(IntPtr h, IntPtr l);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc cb, IntPtr l);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int cmd);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern bool AttachThreadInput(uint a, uint b, bool f);
  [DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();
  [DllImport("user32.dll")] public static extern int GetWindowTextW(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern bool GetWindowPlacement(IntPtr h, ref WINDOWPLACEMENT p);
  [DllImport("user32.dll")] public static extern IntPtr SetThreadDpiAwarenessContext(IntPtr c);
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
  [StructLayout(LayoutKind.Sequential)] public struct POINT { public int X, Y; }
  [StructLayout(LayoutKind.Sequential)]
  public struct WINDOWPLACEMENT {
    public uint length, flags, showCmd;
    public POINT ptMinPosition, ptMaxPosition;
    public RECT rcNormalPosition, rcDevice;
  }
  public static IntPtr PMv2 { get { return new IntPtr(-4); } }
  // Size the window WOULD have when restored. GetWindowRect on a minimized window
  // returns a ~276x45 strip parked at (-32000,-32000), so ranking by it picked a
  // hidden helper window instead of the real one (capture came out blank / 24x24).
  public static void RestoredSize(IntPtr h, out long area, out bool iconic) {
    iconic = IsIconic(h);
    RECT r;
    if (iconic) {
      WINDOWPLACEMENT wp = new WINDOWPLACEMENT();
      wp.length = (uint)Marshal.SizeOf(typeof(WINDOWPLACEMENT));
      if (GetWindowPlacement(h, ref wp)) { r = wp.rcNormalPosition; }
      else { GetWindowRect(h, out r); }
    } else {
      GetWindowRect(h, out r);
    }
    area = (long)Math.Abs(r.Right - r.Left) * Math.Abs(r.Bottom - r.Top);
  }
  // Largest (by restored size) top-level window of `want` -- prefers visible ones,
  // ignores the 0x0 / 24x24 helpers, and ranks minimized windows by their normal size.
  public static IntPtr Largest(uint want) {
    IntPtr best = IntPtr.Zero; long bestScore = -1;
    EnumWindows((h, l) => {
      uint pid; GetWindowThreadProcessId(h, out pid);
      if (pid != want) return true;
      long area; bool iconic;
      RestoredSize(h, out area, out iconic);
      if (area <= 0) return true;
      // visible beats invisible; among equals, bigger wins
      long score = area * (IsWindowVisible(h) ? 4 : 1);
      if (score > bestScore) { bestScore = score; best = h; }
      return true;
    }, IntPtr.Zero);
    return best;
  }
  // AttachThreadInput is the only reliable way past the foreground lock:
  // a background process may not SetForegroundWindow unless its input queue is
  // attached to the current foreground thread. Also restores a minimized window.
  public static void ForceForeground(IntPtr h) {
    if (IsIconic(h)) { ShowWindow(h, 9); System.Threading.Thread.Sleep(200); }  // 9 = SW_RESTORE
    IntPtr fg = GetForegroundWindow();
    uint fgPid;
    uint fgThread = GetWindowThreadProcessId(fg, out fgPid);
    uint me = GetCurrentThreadId();
    if (fgThread != me) { AttachThreadInput(fgThread, me, true); SetForegroundWindow(h); AttachThreadInput(fgThread, me, false); }
    else { SetForegroundWindow(h); }
  }
}
'@
}

# Returns the handle of the largest window of transnote-app (or IntPtr.Zero).
function Get-TnAppWindow {
    param([int]$ProcId = 0)
    [TN_UiWin]::SetThreadDpiAwarenessContext([TN_UiWin]::PMv2) | Out-Null
    if ($ProcId -eq 0) {
        $p = Get-Process -Name 'transnote-app' -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $p) { return [IntPtr]::Zero }
        $ProcId = $p.Id
    }
    return [TN_UiWin]::Largest([uint32]$ProcId)
}
