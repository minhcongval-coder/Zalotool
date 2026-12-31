"""DPI-aware Win32 window, clipboard, mouse, and keyboard input utilities."""

from __future__ import annotations

import ctypes
import io
import os
import sys
import time
from pathlib import Path
from typing import Optional, Tuple

IS_WINDOWS = sys.platform == "win32"

if IS_WINDOWS:
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    # DPI awareness
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass
else:
    from types import SimpleNamespace

    class _DummyWintypes:
        LONG = ctypes.c_long
        DWORD = ctypes.c_uint32
        WORD = ctypes.c_uint16
        UINT = ctypes.c_uint
        BOOL = ctypes.c_int
        HWND = ctypes.c_void_p
        HMENU = ctypes.c_void_p
        HINSTANCE = ctypes.c_void_p
        HANDLE = ctypes.c_void_p
        LPVOID = ctypes.c_void_p
        LPCWSTR = ctypes.c_wchar_p
        LPWSTR = ctypes.c_wchar_p
        WPARAM = ctypes.c_size_t
        LPARAM = ctypes.c_ssize_t
        SHORT = ctypes.c_short

    wintypes = _DummyWintypes()  # type: ignore[assignment]
    user32 = SimpleNamespace()  # type: ignore[assignment]
    kernel32 = SimpleNamespace()  # type: ignore[assignment]

SW_SHOWNOACTIVATE = 4
SW_SHOW = 5
SW_RESTORE = 9

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
HWND_BOTTOM = wintypes.HWND(1)
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

WM_ACTIVATE = 0x0006
WA_ACTIVE = 1
WM_SETFOCUS = 0x0007
WM_CONTEXTMENU = 0x007B
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_CHAR = 0x0102
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_PASTE = 0x0302

MK_LBUTTON = 0x0001
MK_RBUTTON = 0x0002
MAPVK_VK_TO_VSC = 0
SMTO_ABORTIFHUNG = 0x0002

VK_LBUTTON = 0x01
VK_RBUTTON = 0x02
VK_MBUTTON = 0x04
VK_LSHIFT = 0xA0
VK_RSHIFT = 0xA1
VK_LCONTROL = 0xA2
VK_RCONTROL = 0xA3
VK_LMENU = 0xA4
VK_RMENU = 0xA5

CF_UNICODETEXT = 13
CF_DIB = 8
CF_HDROP = 15
GMEM_MOVEABLE = 0x0002
GMEM_ZEROINIT = 0x0040

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010

KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

VK_BACK = 0x08
VK_TAB = 0x09
VK_RETURN = 0x0D
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12  # Alt
VK_ESCAPE = 0x1B
VK_END = 0x23
VK_DELETE = 0x2E
VK_A = 0x41
VK_C = 0x43
VK_F = 0x46
VK_I = 0x49
VK_V = 0x56
VK_1 = 0x31
VK_2 = 0x32
VK_F8 = 0x77

ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.DWORD),
        ("union", _INPUT_UNION),
    ]


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class POINT(ctypes.Structure):
    _fields_ = [
        ("x", wintypes.LONG),
        ("y", wintypes.LONG),
    ]


class DROPFILES(ctypes.Structure):
    _fields_ = [
        ("pFiles", wintypes.DWORD),
        ("pt", POINT),
        ("fNC", wintypes.BOOL),
        ("fWide", wintypes.BOOL),
    ]


class WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [
        ("length", wintypes.UINT),
        ("flags", wintypes.UINT),
        ("showCmd", wintypes.UINT),
        ("ptMinPosition", POINT),
        ("ptMaxPosition", POINT),
        ("rcNormalPosition", RECT),
    ]


# Configure Win32 function argtypes/restypes for 64-bit safety (Windows only)
KEYSTATE_256 = ctypes.c_ubyte * 256
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM) if IS_WINDOWS else None
if IS_WINDOWS:
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    kernel32.GlobalFree.restype = ctypes.c_void_p

    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = ctypes.c_void_p
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    user32.SendInput.restype = wintypes.UINT
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.DestroyWindow.restype = wintypes.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    user32.SetCursorPos.restype = wintypes.BOOL
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    user32.AttachThreadInput.restype = wintypes.BOOL
    user32.AllowSetForegroundWindow.argtypes = [wintypes.DWORD]
    user32.AllowSetForegroundWindow.restype = wintypes.BOOL
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.BringWindowToTop.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(POINT)]
    user32.ScreenToClient.restype = wintypes.BOOL
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    user32.GetKeyboardState.argtypes = [ctypes.POINTER(KEYSTATE_256)]
    user32.GetKeyboardState.restype = wintypes.BOOL
    user32.SetKeyboardState.argtypes = [ctypes.POINTER(KEYSTATE_256)]
    user32.SetKeyboardState.restype = wintypes.BOOL
    user32.SendMessageTimeoutW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    user32.SendMessageTimeoutW.restype = ctypes.c_size_t
    user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
    user32.MapVirtualKeyW.restype = wintypes.UINT
    user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowExW.restype = wintypes.HWND
    kernel32.GetCurrentThreadId.argtypes = []
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.GetWindowPlacement.argtypes = [wintypes.HWND, ctypes.POINTER(WINDOWPLACEMENT)]
    user32.GetWindowPlacement.restype = wintypes.BOOL
    user32.GetClipboardSequenceNumber.argtypes = []
    user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = wintypes.SHORT
    if hasattr(user32, "GetDpiForWindow"):
        user32.GetDpiForWindow.argtypes = [wintypes.HWND]
        user32.GetDpiForWindow.restype = wintypes.UINT
    if hasattr(user32, "GetDpiForSystem"):
        user32.GetDpiForSystem.argtypes = []
        user32.GetDpiForSystem.restype = wintypes.UINT


def get_cursor_pos() -> Tuple[int, int]:
    pt = POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return int(pt.x), int(pt.y)


def get_foreground_window() -> int:
    try:
        return int(user32.GetForegroundWindow() or 0)
    except Exception:
        return 0


def get_clipboard_sequence_number() -> int:
    try:
        return int(user32.GetClipboardSequenceNumber() or 0)
    except Exception:
        return 0


def get_window_process_name(hwnd: int) -> str:
    """Return lowercased executable basename owning hwnd (e.g. 'zalo.exe', 'chrome.exe')."""
    if not hwnd:
        return ""
    try:
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
        if not pid.value:
            return ""
        hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not hproc:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            sz = wintypes.DWORD(1024)
            if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(sz)):
                return os.path.basename(buf.value).lower()
        finally:
            kernel32.CloseHandle(hproc)
    except Exception:
        pass
    return ""


def is_zalo_process_hwnd(hwnd: int) -> bool:
    """Strictly verify hwnd belongs to the real Zalo PC desktop executable (NEVER Chrome/Edge/IDE tabs!)."""
    return get_window_process_name(hwnd) == "zalo.exe"


def get_window_normal_rect(hwnd: int) -> Tuple[int, int, int, int]:
    """Return restored rcNormalPosition of hwnd (works accurately even when window is minimized/IsIconic!)."""
    if not hwnd:
        return (0, 0, 0, 0)
    try:
        wp = WINDOWPLACEMENT()
        wp.length = ctypes.sizeof(WINDOWPLACEMENT)
        if user32.GetWindowPlacement(wintypes.HWND(hwnd), ctypes.byref(wp)):
            r = wp.rcNormalPosition
            return int(r.left), int(r.top), int(r.right), int(r.bottom)
    except Exception:
        pass
    return get_window_rect(hwnd)


def resolve_bg_input_hwnd(hwnd: int) -> int:
    """Route background Win32 input directly to Chromium's Chrome_RenderWidgetHostHWND child when available."""
    if not hwnd:
        return 0
    render_ch = find_render_child_hwnd(hwnd)
    return render_ch if render_ch else int(hwnd)


def is_window_on_current_virtual_desktop(hwnd: int) -> Optional[bool]:
    """Check via Windows IVirtualDesktopManager whether hwnd sits on the currently active Virtual Desktop.

    Returns True (same desktop), False (another desktop), or None if unavailable.
    """
    if not hwnd:
        return None
    try:
        import comtypes

        class _IVirtualDesktopManager(comtypes.IUnknown):
            _iid_ = comtypes.GUID("{A5CD92FF-29BE-454C-8D04-D82879FB3F1B}")
            _methods_ = [
                comtypes.COMMETHOD(
                    [],
                    ctypes.HRESULT,
                    "IsWindowOnCurrentVirtualDesktop",
                    (["in"], wintypes.HWND, "topLevelWindow"),
                    (["out"], ctypes.POINTER(wintypes.BOOL), "onCurrentDesktop"),
                ),
            ]

        clsid = comtypes.GUID("{AA509086-5CA9-4C25-8F95-589D3C07B48A}")
        vdm = comtypes.CoCreateInstance(clsid, interface=_IVirtualDesktopManager)
        return bool(vdm.IsWindowOnCurrentVirtualDesktop(wintypes.HWND(hwnd)))
    except Exception:
        return None


def ensure_window_visible_no_activate(hwnd: int) -> bool:
    """Keep target window usable WITHOUT stealing focus, covering user's browser, or switching Virtual Desktops."""
    if not hwnd:
        return False
    h = wintypes.HWND(hwnd)
    if not user32.IsWindow(h):
        return False
    # CRITICAL: If Zalo lives on another Virtual Desktop (e.g. Desktop 2 while user works on Desktop 1),
    # NEVER call ShowWindow/SW_RESTORE/SetForegroundWindow — doing so forces Windows to switch Virtual Desktops!
    if is_window_on_current_virtual_desktop(hwnd) is False:
        return True
    if user32.IsIconic(h) or not user32.IsWindowVisible(h):
        prev_fg = int(user32.GetForegroundWindow() or 0)
        user32.ShowWindow(h, SW_SHOWNOACTIVATE)
        # Immediately place restored window at the bottom of Z-order so it stays BEHIND the user's active web browser!
        try:
            user32.SetWindowPos(
                h,
                HWND_BOTTOM,
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
            )
        except Exception:
            pass
        # Electron/Chromium apps sometimes self-activate asynchronously right after unminimizing;
        # if Zalo grabbed foreground from the user's browser/app, push it back behind & restore focus!
        if prev_fg and prev_fg != int(hwnd):
            try:
                time.sleep(0.05)
                if int(user32.GetForegroundWindow() or 0) == int(hwnd):
                    user32.SetWindowPos(
                        h,
                        HWND_BOTTOM,
                        0,
                        0,
                        0,
                        0,
                        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
                    )
                    user32.SetForegroundWindow(wintypes.HWND(prev_fg))
            except Exception:
                pass
    return True


def _make_lparam(x: int, y: int) -> int:
    return ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)


def bg_move_cursor(hwnd: int, screen_x: int, screen_y: int) -> bool:
    """Send WM_MOUSEMOVE directly to Chromium render child (or hwnd) WITHOUT moving the physical mouse cursor."""
    if not hwnd:
        return False
    target = resolve_bg_input_hwnd(hwnd)
    h = wintypes.HWND(target)
    pt = POINT(int(screen_x), int(screen_y))
    if not user32.ScreenToClient(h, ctypes.byref(pt)):
        return False
    lp = _make_lparam(pt.x, pt.y)
    user32.PostMessageW(h, WM_MOUSEMOVE, 0, lp)
    return True


_ISOLATED_CLEAR_VKS = (
    VK_CONTROL, VK_LCONTROL, VK_RCONTROL,
    VK_SHIFT, VK_LSHIFT, VK_RSHIFT,
    VK_MENU, VK_LMENU, VK_RMENU,
    VK_LBUTTON, VK_RBUTTON, VK_MBUTTON,
)


def has_physical_modifier_pressed() -> bool:
    """Return True if the user is physically holding Ctrl, Shift, or Alt (e.g. while working in Chrome/Office)."""
    try:
        for vk in (
            VK_CONTROL, VK_LCONTROL, VK_RCONTROL,
            VK_SHIFT, VK_LSHIFT, VK_RSHIFT,
            VK_MENU, VK_LMENU, VK_RMENU,
        ):
            if int(user32.GetAsyncKeyState(int(vk)) or 0) & 0x8000:
                return True
    except Exception:
        pass
    return False


def bg_click_at(
    hwnd: int,
    screen_x: int,
    screen_y: int,
    button: str = "left",
    activate: bool = False,
) -> bool:
    """Click client coordinates inside Chromium render child (or hwnd) WITHOUT stealing focus, mouse, or user modifiers."""
    if not hwnd:
        return False
    target = resolve_bg_input_hwnd(hwnd)
    is_render_child = target != int(hwnd)
    h = wintypes.HWND(target)
    pt = POINT(int(screen_x), int(screen_y))
    if not user32.ScreenToClient(h, ctypes.byref(pt)):
        return False
    lp = _make_lparam(pt.x, pt.y)

    # ISOLATION: If user is holding Shift/Ctrl/Alt in another app right now, isolate Zalo's thread keyboard state
    # and send synchronously so Chromium NEVER misinterprets a normal click as Ctrl+Click / Shift+Click!
    if has_physical_modifier_pressed():
        cur_tid = kernel32.GetCurrentThreadId()
        target_tid = user32.GetWindowThreadProcessId(h, None)
        attached = False
        orig_state = KEYSTATE_256()
        got_state = False
        try:
            if target_tid and target_tid != cur_tid:
                attached = bool(user32.AttachThreadInput(cur_tid, target_tid, True))
            got_state = bool(user32.GetKeyboardState(ctypes.byref(orig_state)))
            clean_state = KEYSTATE_256(*orig_state) if got_state else KEYSTATE_256()
            for clear_vk in _ISOLATED_CLEAR_VKS:
                clean_state[clear_vk] = 0
            user32.SetKeyboardState(ctypes.byref(clean_state))

            res = ctypes.c_size_t()
            if activate:
                if not is_render_child:
                    user32.SendMessageTimeoutW(h, WM_ACTIVATE, WA_ACTIVE, 0, SMTO_ABORTIFHUNG, 400, ctypes.byref(res))
                user32.SendMessageTimeoutW(h, WM_SETFOCUS, 0, 0, SMTO_ABORTIFHUNG, 400, ctypes.byref(res))
            user32.SendMessageTimeoutW(h, WM_MOUSEMOVE, 0, lp, SMTO_ABORTIFHUNG, 400, ctypes.byref(res))
            time.sleep(0.015)
            if button == "right":
                user32.SendMessageTimeoutW(h, WM_RBUTTONDOWN, MK_RBUTTON, lp, SMTO_ABORTIFHUNG, 600, ctypes.byref(res))
                time.sleep(0.03)
                user32.SendMessageTimeoutW(h, WM_RBUTTONUP, 0, lp, SMTO_ABORTIFHUNG, 600, ctypes.byref(res))
                time.sleep(0.04)
                screen_lp = _make_lparam(int(screen_x), int(screen_y))
                user32.PostMessageW(h, WM_CONTEXTMENU, int(target), screen_lp)
            else:
                user32.SendMessageTimeoutW(h, WM_LBUTTONDOWN, MK_LBUTTON, lp, SMTO_ABORTIFHUNG, 600, ctypes.byref(res))
                time.sleep(0.03)
                user32.SendMessageTimeoutW(h, WM_LBUTTONUP, 0, lp, SMTO_ABORTIFHUNG, 600, ctypes.byref(res))
            return True
        except Exception:
            pass
        finally:
            if got_state:
                try:
                    user32.SetKeyboardState(ctypes.byref(orig_state))
                except Exception:
                    pass
            if attached:
                try:
                    user32.AttachThreadInput(cur_tid, target_tid, False)
                except Exception:
                    pass

    if activate:
        if not is_render_child:
            user32.PostMessageW(h, WM_ACTIVATE, WA_ACTIVE, 0)
        user32.PostMessageW(h, WM_SETFOCUS, 0, 0)
    user32.PostMessageW(h, WM_MOUSEMOVE, 0, lp)
    time.sleep(0.015)
    if button == "right":
        user32.PostMessageW(h, WM_RBUTTONDOWN, MK_RBUTTON, lp)
        time.sleep(0.03)
        user32.PostMessageW(h, WM_RBUTTONUP, 0, lp)
        time.sleep(0.04)
        # CRITICAL: On Windows, DefWindowProc generates WM_CONTEXTMENU from physical GetMessagePos(),
        # NOT PostMessageW's client coords! Explicitly posting WM_CONTEXTMENU with exact screen (x, y)
        # makes Chromium/Electron fire React's onContextMenu on the exact target row without moving user's mouse!
        screen_lp = _make_lparam(int(screen_x), int(screen_y))
        user32.PostMessageW(h, WM_CONTEXTMENU, int(target), screen_lp)
    else:
        user32.PostMessageW(h, WM_LBUTTONDOWN, MK_LBUTTON, lp)
        time.sleep(0.03)
        user32.PostMessageW(h, WM_LBUTTONUP, 0, lp)
    return True


def bg_press_key(hwnd: int, vk: int, use_render_child: bool = True) -> bool:
    """Send a key press directly to Chromium render child (or hwnd) WITHOUT stealing focus or being affected by user's keys."""
    if not hwnd:
        return False
    target = resolve_bg_input_hwnd(hwnd) if use_render_child else int(hwnd)
    is_render_child = target != int(hwnd)
    h = wintypes.HWND(target)
    scan = int(user32.MapVirtualKeyW(int(vk), MAPVK_VK_TO_VSC)) & 0xFF
    ext = 1 if vk in (VK_END, VK_DELETE) else 0
    lp_down = 1 | (scan << 16) | (ext << 24)
    lp_up = 1 | (scan << 16) | (ext << 24) | (1 << 30) | (1 << 31)

    # ISOLATION: If user is holding Shift/Ctrl/Alt in another app (e.g. typing CAPS or Ctrl+C in Chrome),
    # isolate Zalo's thread keyboard state synchronously so Enter NEVER turns into Shift+Enter or Esc into Ctrl+Esc!
    if has_physical_modifier_pressed():
        cur_tid = kernel32.GetCurrentThreadId()
        target_tid = user32.GetWindowThreadProcessId(h, None)
        attached = False
        orig_state = KEYSTATE_256()
        got_state = False
        try:
            if target_tid and target_tid != cur_tid:
                attached = bool(user32.AttachThreadInput(cur_tid, target_tid, True))
            got_state = bool(user32.GetKeyboardState(ctypes.byref(orig_state)))
            clean_state = KEYSTATE_256(*orig_state) if got_state else KEYSTATE_256()
            for clear_vk in _ISOLATED_CLEAR_VKS:
                clean_state[clear_vk] = 0
            user32.SetKeyboardState(ctypes.byref(clean_state))

            res = ctypes.c_size_t()
            if not is_render_child:
                user32.SendMessageTimeoutW(h, WM_ACTIVATE, WA_ACTIVE, 0, SMTO_ABORTIFHUNG, 400, ctypes.byref(res))
            user32.SendMessageTimeoutW(h, WM_SETFOCUS, 0, 0, SMTO_ABORTIFHUNG, 400, ctypes.byref(res))
            user32.SendMessageTimeoutW(h, WM_KEYDOWN, int(vk), lp_down, SMTO_ABORTIFHUNG, 800, ctypes.byref(res))
            time.sleep(0.02)
            user32.SendMessageTimeoutW(h, WM_KEYUP, int(vk), lp_up, SMTO_ABORTIFHUNG, 800, ctypes.byref(res))
            return True
        except Exception:
            pass
        finally:
            if got_state:
                try:
                    user32.SetKeyboardState(ctypes.byref(orig_state))
                except Exception:
                    pass
            if attached:
                try:
                    user32.AttachThreadInput(cur_tid, target_tid, False)
                except Exception:
                    pass

    if not is_render_child:
        user32.PostMessageW(h, WM_ACTIVATE, WA_ACTIVE, 0)
    user32.PostMessageW(h, WM_SETFOCUS, 0, 0)
    user32.PostMessageW(h, WM_KEYDOWN, int(vk), lp_down)
    time.sleep(0.02)
    user32.PostMessageW(h, WM_KEYUP, int(vk), lp_up)
    return True


def bg_send_hotkey(hwnd: int, *vks: int, use_render_child: bool = True) -> bool:
    """Send a modifier+key chord (e.g. Ctrl+V, Shift+Enter) directly to Zalo WITHOUT interfering with user's typing."""
    if not IS_WINDOWS or not hwnd or not vks:
        return False
    if len(vks) == 1:
        return bg_press_key(hwnd, vks[0], use_render_child=use_render_child)

    target = resolve_bg_input_hwnd(hwnd) if use_render_child else int(hwnd)
    is_render_child = target != int(hwnd)
    h = wintypes.HWND(target)
    modifiers = vks[:-1]
    key_vk = int(vks[-1])

    cur_tid = kernel32.GetCurrentThreadId()
    target_tid = user32.GetWindowThreadProcessId(h, None)
    attached = False
    orig_state = KEYSTATE_256()
    got_state = False

    try:
        if target_tid and target_tid != cur_tid:
            attached = bool(user32.AttachThreadInput(cur_tid, target_tid, True))
        got_state = bool(user32.GetKeyboardState(ctypes.byref(orig_state)))
        mod_state = KEYSTATE_256(*orig_state) if got_state else KEYSTATE_256()
        # ISOLATION: Explicitly clear ALL modifier & mouse button states first so user holding Shift/Ctrl/Alt
        # or dragging mouse in Chrome can NEVER corrupt Zalo's Ctrl+V or Shift+Enter chord!
        for clear_vk in _ISOLATED_CLEAR_VKS:
            mod_state[clear_vk] = 0
        for mod_vk in modifiers:
            m = int(mod_vk)
            if 0 <= m < 256:
                mod_state[m] = 0x80
            if m == VK_CONTROL:
                mod_state[VK_LCONTROL] = 0x80
            elif m == VK_SHIFT:
                mod_state[VK_LSHIFT] = 0x80
            elif m == VK_MENU:
                mod_state[VK_LMENU] = 0x80
        user32.SetKeyboardState(ctypes.byref(mod_state))

        res = ctypes.c_size_t()
        if not is_render_child:
            user32.SendMessageTimeoutW(h, WM_ACTIVATE, WA_ACTIVE, 0, SMTO_ABORTIFHUNG, 400, ctypes.byref(res))
        user32.SendMessageTimeoutW(h, WM_SETFOCUS, 0, 0, SMTO_ABORTIFHUNG, 400, ctypes.byref(res))

        # Send modifier KEYDOWN first so Chromium's internal accelerator/modifier tracker sees it
        for mod_vk in modifiers:
            m = int(mod_vk)
            m_scan = int(user32.MapVirtualKeyW(m, MAPVK_VK_TO_VSC)) & 0xFF
            user32.SendMessageTimeoutW(h, WM_KEYDOWN, m, 1 | (m_scan << 16), SMTO_ABORTIFHUNG, 400, ctypes.byref(res))

        scan = int(user32.MapVirtualKeyW(key_vk, MAPVK_VK_TO_VSC)) & 0xFF
        ext = 1 if key_vk in (VK_END, VK_DELETE) else 0
        lp_down = 1 | (scan << 16) | (ext << 24)
        lp_up = 1 | (scan << 16) | (ext << 24) | (1 << 30) | (1 << 31)

        user32.SendMessageTimeoutW(h, WM_KEYDOWN, key_vk, lp_down, SMTO_ABORTIFHUNG, 1200, ctypes.byref(res))
        time.sleep(0.03)
        user32.SendMessageTimeoutW(h, WM_KEYUP, key_vk, lp_up, SMTO_ABORTIFHUNG, 1200, ctypes.byref(res))

        for mod_vk in reversed(modifiers):
            m = int(mod_vk)
            m_scan = int(user32.MapVirtualKeyW(m, MAPVK_VK_TO_VSC)) & 0xFF
            m_up = 1 | (m_scan << 16) | (1 << 30) | (1 << 31)
            user32.SendMessageTimeoutW(h, WM_KEYUP, m, m_up, SMTO_ABORTIFHUNG, 400, ctypes.byref(res))
        return True
    except Exception:
        return False
    finally:
        if got_state:
            try:
                user32.SetKeyboardState(ctypes.byref(orig_state))
            except Exception:
                pass
        if attached:
            try:
                user32.AttachThreadInput(cur_tid, target_tid, False)
            except Exception:
                pass


def bg_send_wm_paste(hwnd: int, use_render_child: bool = True) -> bool:
    """Send Win32 WM_PASTE directly to Zalo Chromium window for 1-shot clipboard paste."""
    if not IS_WINDOWS or not hwnd:
        return False
    target = resolve_bg_input_hwnd(hwnd) if use_render_child else int(hwnd)
    h = wintypes.HWND(target)
    try:
        res = ctypes.c_size_t()
        user32.SendMessageTimeoutW(h, WM_PASTE, 0, 0, SMTO_ABORTIFHUNG, 600, ctypes.byref(res))
        return True
    except Exception:
        return False


def bg_type_text(hwnd: int, text: str, pace_seconds: float = 0.0) -> bool:
    """Send UTF-16 text directly to Chromium render child (or hwnd) via WM_CHAR WITHOUT clipboard or focus stealing."""
    if not hwnd or not text:
        return False
    target = resolve_bg_input_hwnd(hwnd)
    is_render_child = target != int(hwnd)
    h = wintypes.HWND(target)
    if not is_render_child:
        user32.PostMessageW(h, WM_ACTIVATE, WA_ACTIVE, 0)
    user32.PostMessageW(h, WM_SETFOCUS, 0, 0)
    for ch in text.replace("\r\n", "\n"):
        utf16 = ch.encode("utf-16-le")
        for i in range(0, len(utf16), 2):
            cu = int.from_bytes(utf16[i:i + 2], "little")
            user32.PostMessageW(h, WM_CHAR, cu, 1)
        # Zalo's #richInput remounts DOM when converting emoji glyphs (e.g. ✅, 🎁, 👉, 🔥) to <img>;
        # wait briefly after emojis so React finishes remounting and never drops subsequent characters!
        if ord(ch) >= 0x2600 or len(utf16) > 2:
            time.sleep(0.095)
        elif pace_seconds > 0:
            time.sleep(pace_seconds)
    time.sleep(0.05)
    return True


def bg_type_multiline_text(hwnd: int, text: str) -> bool:
    """Type multiline Vietnamese/emoji text directly into Zalo in background using paced WM_CHAR + Shift+Enter."""
    if not hwnd or not text:
        return False
    lines = text.replace("\r\n", "\n").split("\n")
    for idx, line in enumerate(lines):
        if line:
            bg_type_text(hwnd, line, pace_seconds=0.012)
        if idx < len(lines) - 1:
            bg_send_hotkey(hwnd, VK_SHIFT, VK_RETURN)
            time.sleep(0.055)
    time.sleep(0.06)
    return True


def get_window_rect(hwnd: int) -> Tuple[int, int, int, int]:
    r = RECT()
    user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(r))
    return int(r.left), int(r.top), int(r.right), int(r.bottom)


def get_dpi_scale(hwnd: int = 0) -> float:
    try:
        if hwnd and hasattr(user32, "GetDpiForWindow"):
            dpi = user32.GetDpiForWindow(wintypes.HWND(hwnd))
            if dpi > 0:
                return dpi / 96.0
        if hasattr(user32, "GetDpiForSystem"):
            dpi = user32.GetDpiForSystem()
            if dpi > 0:
                return dpi / 96.0
    except Exception:
        pass
    return 1.0


def bring_window_to_front(hwnd: int) -> bool:
    """Safely restore and focus a Windows HWND across foreground lock protections."""
    if not hwnd:
        return False
    h = wintypes.HWND(hwnd)
    if not user32.IsWindow(h):
        return False
    if not user32.IsWindowVisible(h):
        user32.ShowWindow(h, SW_SHOW)
    if user32.IsIconic(h):
        user32.ShowWindow(h, SW_RESTORE)

    try:
        user32.AllowSetForegroundWindow(wintypes.DWORD(-1))
    except Exception:
        pass

    fg = user32.GetForegroundWindow()
    if fg == hwnd:
        return True

    cur_tid = kernel32.GetCurrentThreadId()
    fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    attached = False
    if fg_tid and fg_tid != cur_tid:
        attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
    try:
        user32.BringWindowToTop(h)
        user32.ShowWindow(h, SW_SHOW)
        ok = bool(user32.SetForegroundWindow(h))
        if not ok:
            # Alt key tap trick unlocks Windows foreground lock cleanly
            press_key(VK_MENU)
            ok = bool(user32.SetForegroundWindow(h))
        return ok
    finally:
        if attached:
            user32.AttachThreadInput(cur_tid, fg_tid, False)


def _send_inputs(inputs: list[INPUT]) -> None:
    arr = (INPUT * len(inputs))(*inputs)
    user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))


def find_zalo_hwnd() -> Optional[int]:
    """Find the real Zalo.exe main Electron window (works when small, behind browser, minimized, or in tray).

    CRITICAL: Strictly verifies owning executable == 'zalo.exe' so browser tabs (Chrome/Edge) or IDEs
    with 'Zalo' in their window title are NEVER mistaken for Zalo PC!
    """
    candidates: list[tuple[int, int, int, int, int]] = []

    def _cb(hwnd, _lparam):
        try:
            cls_buf = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd, cls_buf, 128)
            if cls_buf.value != "Chrome_WidgetWin_1":
                return True
            ihwnd = int(hwnd)
            if not is_zalo_process_hwnd(ihwnd):
                return True
            txt_buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, txt_buf, 256)
            title = (txt_buf.value or "").strip()
            tlow = title.lower()
            # Ignore internal Electron background worker / splash windows
            if tlow == "shared worker" or (tlow and "zalo" not in tlow):
                return True
            nl, nt, nr, nb = get_window_normal_rect(ihwnd)
            nw, nh = max(0, nr - nl), max(0, nb - nt)
            # Also check current rect in case GetWindowPlacement wasn't initialized
            cl, ct, cr, cb = get_window_rect(ihwnd)
            cw, ch = max(0, cr - cl), max(0, cb - ct)
            eff_w = max(nw, cw)
            eff_h = max(nh, ch)
            # Main Zalo window is at least 360x280 (ignores tiny 528x125 splash/popup helpers)
            if eff_w < 360 or eff_h < 280:
                return True
            has_render = 1 if find_render_child_hwnd(ihwnd) else 0
            is_vis = 1 if user32.IsWindowVisible(hwnd) else 0
            title_ok = 1 if tlow.startswith("zalo") else 0
            area = eff_w * eff_h
            candidates.append((has_render, is_vis, title_ok, area, ihwnd))
        except Exception:
            pass
        return True

    try:
        user32.EnumWindows(WNDENUMPROC(_cb), 0)
    except Exception:
        return None
    if not candidates:
        return None
    candidates.sort(reverse=True)
    return candidates[0][4]


def find_render_child_hwnd(parent_hwnd: int) -> int:
    """Locate Chromium/Electron's Chrome_RenderWidgetHostHWND child window if present."""
    if not parent_hwnd:
        return 0
    try:
        ch = user32.FindWindowExW(wintypes.HWND(parent_hwnd), None, "Chrome_RenderWidgetHostHWND", None)
        return int(ch or 0)
    except Exception:
        return 0


def move_cursor(x: int, y: int) -> None:
    """Move cursor smoothly to (x, y) to trigger hover-only UI buttons (e.g. Zalo chat header edit icon)."""
    user32.SetCursorPos(int(x), int(y))


def click_at(x: int, y: int, button: str = "left", move_delay: float = 0.06) -> None:
    user32.SetCursorPos(int(x), int(y))
    if move_delay > 0:
        time.sleep(move_delay)
    if button == "right":
        down_flag, up_flag = MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
    else:
        down_flag, up_flag = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP

    inp_down = INPUT(type=INPUT_MOUSE)
    inp_down.union.mi = MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=down_flag, time=0, dwExtraInfo=0)
    inp_up = INPUT(type=INPUT_MOUSE)
    inp_up.union.mi = MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=up_flag, time=0, dwExtraInfo=0)
    _send_inputs([inp_down])
    time.sleep(0.03)
    _send_inputs([inp_up])


def press_key(vk: int) -> None:
    down = INPUT(type=INPUT_KEYBOARD)
    down.union.ki = KEYBDINPUT(wVk=vk, wScan=0, dwFlags=0, time=0, dwExtraInfo=0)
    up = INPUT(type=INPUT_KEYBOARD)
    up.union.ki = KEYBDINPUT(wVk=vk, wScan=0, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)
    _send_inputs([down, up])


def send_hotkey(*vks: int) -> None:
    downs = []
    ups = []
    for vk in vks:
        d = INPUT(type=INPUT_KEYBOARD)
        d.union.ki = KEYBDINPUT(wVk=vk, wScan=0, dwFlags=0, time=0, dwExtraInfo=0)
        downs.append(d)
    for vk in reversed(vks):
        u = INPUT(type=INPUT_KEYBOARD)
        u.union.ki = KEYBDINPUT(wVk=vk, wScan=0, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)
        ups.append(u)
    _send_inputs(downs)
    time.sleep(0.04)
    _send_inputs(ups)


def _create_msg_hwnd() -> Optional[wintypes.HWND]:
    try:
        return user32.CreateWindowExW(0, "STATIC", "", 0, 0, 0, 0, 0, wintypes.HWND(-3), None, None, None)
    except Exception:
        return None


def set_clipboard_text(text: str) -> bool:
    """Thread-safe Unicode clipboard write with dedicated HWND_MESSAGE owner & retry loop."""
    normalized = text.replace("\r\n", "\n").replace("\n", "\r\n")
    raw = (normalized + "\x00").encode("utf-16-le")
    owner = _create_msg_hwnd()
    try:
        for _ in range(12):
            if user32.OpenClipboard(owner):
                h_mem = None
                try:
                    user32.EmptyClipboard()
                    h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(raw))
                    if not h_mem:
                        return False
                    ptr = kernel32.GlobalLock(h_mem)
                    if not ptr:
                        kernel32.GlobalFree(h_mem)
                        return False
                    try:
                        ctypes.memmove(ptr, raw, len(raw))
                    finally:
                        kernel32.GlobalUnlock(h_mem)
                    if not user32.SetClipboardData(CF_UNICODETEXT, h_mem):
                        kernel32.GlobalFree(h_mem)
                        return False
                    h_mem = None  # Owned by Windows clipboard now
                    return True
                finally:
                    user32.CloseClipboard()
            time.sleep(0.03)
        return False
    finally:
        if owner:
            user32.DestroyWindow(owner)


def get_clipboard_text() -> Optional[str]:
    for _ in range(12):
        if user32.OpenClipboard(None):
            try:
                handle = user32.GetClipboardData(CF_UNICODETEXT)
                if not handle:
                    return None
                ptr = kernel32.GlobalLock(handle)
                if not ptr:
                    return None
                try:
                    return ctypes.wstring_at(ptr)
                finally:
                    kernel32.GlobalUnlock(handle)
            finally:
                user32.CloseClipboard()
        time.sleep(0.03)
    return None


def set_clipboard_files(file_paths: list[str | Path]) -> bool:
    """Copy multiple file paths onto Windows clipboard as CF_HDROP (same as Ctrl+C in File Explorer)."""
    resolved: list[str] = []
    for item in file_paths or []:
        p = Path(item)
        if p.is_file():
            resolved.append(str(p.resolve()))
    if not resolved:
        return False

    # UTF-16LE null-terminated list of paths ending with an extra double-null
    files_blob = ("\x00".join(resolved) + "\x00\x00").encode("utf-16-le")
    header = DROPFILES(pFiles=ctypes.sizeof(DROPFILES), pt=POINT(0, 0), fNC=0, fWide=1)
    payload = bytes(header) + files_blob

    owner = _create_msg_hwnd()
    try:
        for _ in range(12):
            if user32.OpenClipboard(owner):
                h_mem = None
                try:
                    user32.EmptyClipboard()
                    h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE | GMEM_ZEROINIT, len(payload))
                    if not h_mem:
                        return False
                    ptr = kernel32.GlobalLock(h_mem)
                    if not ptr:
                        kernel32.GlobalFree(h_mem)
                        return False
                    try:
                        ctypes.memmove(ptr, payload, len(payload))
                    finally:
                        kernel32.GlobalUnlock(h_mem)
                    if not user32.SetClipboardData(CF_HDROP, h_mem):
                        kernel32.GlobalFree(h_mem)
                        return False
                    h_mem = None  # Owned by Windows clipboard now
                    return True
                finally:
                    user32.CloseClipboard()
            time.sleep(0.03)
        return False
    finally:
        if owner:
            user32.DestroyWindow(owner)


def set_clipboard_image(image_path: str | Path) -> bool:
    """Copy an image file onto Windows clipboard as CF_DIB for pasting into Zalo."""
    try:
        from PIL import Image, ImageOps

        with Image.open(image_path) as raw_img:
            img = ImageOps.exif_transpose(raw_img).convert("RGB")
            buf = io.BytesIO()
            img.save(buf, "BMP")
        dib_bytes = buf.getvalue()[14:]  # Strip 14-byte BITMAPFILEHEADER -> BITMAPINFOHEADER + pixels
    except Exception:
        return False

    owner = _create_msg_hwnd()
    try:
        for _ in range(12):
            if user32.OpenClipboard(owner):
                h_mem = None
                try:
                    user32.EmptyClipboard()
                    h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(dib_bytes))
                    if not h_mem:
                        return False
                    ptr = kernel32.GlobalLock(h_mem)
                    if not ptr:
                        kernel32.GlobalFree(h_mem)
                        h_mem = None
                        return False
                    try:
                        ctypes.memmove(ptr, dib_bytes, len(dib_bytes))
                    finally:
                        kernel32.GlobalUnlock(h_mem)
                    if not user32.SetClipboardData(CF_DIB, h_mem):
                        kernel32.GlobalFree(h_mem)
                        h_mem = None
                        return False
                    h_mem = None  # Owned by Windows clipboard now
                    return True
                finally:
                    user32.CloseClipboard()
            time.sleep(0.03)
        return False
    finally:
        if owner:
            user32.DestroyWindow(owner)


def type_unicode_text(text: str) -> None:
    """Fallback direct UTF-16 SendInput typing (with Shift+Enter for newlines)."""
    lines = text.replace("\r\n", "\n").split("\n")
    for line_idx, line in enumerate(lines):
        if line:
            utf16 = line.encode("utf-16-le")
            inputs: list[INPUT] = []
            for i in range(0, len(utf16), 2):
                code_unit = int.from_bytes(utf16[i:i + 2], "little")
                d = INPUT(type=INPUT_KEYBOARD)
                d.union.ki = KEYBDINPUT(wVk=0, wScan=code_unit, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=0)
                u = INPUT(type=INPUT_KEYBOARD)
                u.union.ki = KEYBDINPUT(wVk=0, wScan=code_unit, dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)
                inputs.extend([d, u])
            # Send in chunks of 80 events
            for start in range(0, len(inputs), 80):
                _send_inputs(inputs[start:start + 80])
                time.sleep(0.015)
        if line_idx < len(lines) - 1:
            send_hotkey(VK_SHIFT, VK_RETURN)
            time.sleep(0.03)


def paste_text(text: str) -> None:
    if set_clipboard_text(text):
        time.sleep(0.06)
        send_hotkey(VK_CONTROL, VK_V)
        time.sleep(0.12)
        return
    # Fallback if Windows clipboard is locked/unavailable
    type_unicode_text(text)
    time.sleep(0.1)
