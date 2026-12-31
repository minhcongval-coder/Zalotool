"""Native macOS Quartz / ApplicationServices (AXUIElement) / Cocoa (NSPasteboard) input & accessibility layer."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

IS_MACOS = sys.platform == "darwin"

# macOS virtual keycodes (Carbon / HIToolbox Events.h)
MAC_VK_A = 0x00
MAC_VK_F = 0x03
MAC_VK_V = 0x09
MAC_VK_C = 0x08
MAC_VK_I = 0x22
MAC_VK_RETURN = 0x24
MAC_VK_BACKSPACE = 0x33
MAC_VK_ESCAPE = 0x35
MAC_VK_F8 = 0x64
MAC_VK_END = 0x77


@dataclass
class MacAXSnapshot:
    name: str
    role: str
    dom_id: str
    value: str
    rect: Tuple[int, int, int, int]
    element: object = None

    @property
    def center(self) -> Tuple[int, int]:
        l, t, r, b = self.rect
        return (l + r) // 2, (t + b) // 2

    @property
    def width(self) -> int:
        return max(0, self.rect[2] - self.rect[0])

    @property
    def height(self) -> int:
        return max(0, self.rect[3] - self.rect[1])


# ----------------------------------------------------------------------
# Permissions & Zalo.app Detection
# ----------------------------------------------------------------------
def is_accessibility_trusted(prompt: bool = False) -> bool:
    """Check whether Python/Terminal has macOS Accessibility (Trợ năng) permission."""
    if not IS_MACOS:
        return False
    try:
        from ApplicationServices import AXIsProcessTrusted, AXIsProcessTrustedWithOptions

        if prompt:
            return bool(AXIsProcessTrustedWithOptions({"AXTrustedCheckOptionPrompt": True}))
        return bool(AXIsProcessTrusted())
    except Exception:
        return False


def detect_macos_zalo_app_path() -> str:
    """Locate Zalo.app on macOS."""
    for cand in (
        Path("/Applications/Zalo.app"),
        Path.home() / "Applications" / "Zalo.app",
    ):
        if cand.exists():
            return str(cand)
    return "/Applications/Zalo.app"


def launch_macos_zalo(app_path: str = "") -> bool:
    """Launch Zalo Desktop on macOS cleanly."""
    if not IS_MACOS:
        return False
    target = (app_path or "").strip() or detect_macos_zalo_app_path()
    try:
        if Path(target).exists():
            subprocess.Popen(["open", target])
        else:
            subprocess.Popen(["open", "-a", "Zalo"])
        return True
    except Exception:
        return False


def find_macos_zalo_window() -> Optional[Tuple[int, int, Tuple[int, int, int, int]]]:
    """Locate the main running Zalo.app window on macOS.

    Returns: (pid, window_number, (left, top, right, bottom)) or None.
    """
    if not IS_MACOS:
        return None
    try:
        import Quartz

        opts = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
        win_list = Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []
        candidates: List[Tuple[int, int, int, Tuple[int, int, int, int]]] = []
        for w in win_list:
            owner = str(w.get("kCGWindowOwnerName") or "").strip().lower()
            if owner != "zalo":
                continue
            layer = int(w.get("kCGWindowLayer") or 0)
            if layer != 0:
                continue
            b = w.get("kCGWindowBounds") or {}
            x = int(round(float(b.get("X", 0))))
            y = int(round(float(b.get("Y", 0))))
            width = int(round(float(b.get("Width", 0))))
            height = int(round(float(b.get("Height", 0))))
            if width < 360 or height < 280:
                continue
            pid = int(w.get("kCGWindowOwnerPID") or 0)
            wid = int(w.get("kCGWindowNumber") or 0)
            if pid > 0:
                candidates.append((width * height, pid, wid, (x, y, x + width, y + height)))
        if candidates:
            candidates.sort(reverse=True)
            _, pid, wid, rect = candidates[0]
            return pid, wid, rect
    except Exception:
        pass

    # Fallback: check via pgrep if Zalo is running minimized/hidden
    try:
        proc = subprocess.run(["pgrep", "-x", "Zalo"], capture_output=True, text=True, timeout=5)
        pids = [int(p) for p in (proc.stdout or "").split() if p.strip().isdigit()]
        if pids:
            return pids[0], pids[0], (80, 60, 1280, 800)
    except Exception:
        pass
    return None


def activate_macos_zalo(pid: int = 0) -> bool:
    """Bring Zalo.app forward cleanly so macOS Quartz events target Zalo reliably."""
    if not IS_MACOS:
        return False
    try:
        from AppKit import NSRunningApplication, NSApplicationActivateIgnoringOtherApps

        if pid > 0:
            app = NSRunningApplication.runningApplicationWithProcessIdentifier_(int(pid))
            if app is not None:
                app.activateWithOptions_(NSApplicationActivateIgnoringOtherApps)
                time.sleep(0.10)
                return True
    except Exception:
        pass
    try:
        subprocess.run(["osascript", "-e", 'tell application "Zalo" to activate'], timeout=5, capture_output=True)
        time.sleep(0.10)
        return True
    except Exception:
        return False


# ----------------------------------------------------------------------
# Native Clipboard (NSPasteboard for Text, Multi-File Batch & Single Image)
# ----------------------------------------------------------------------
def mac_get_clipboard_text() -> Optional[str]:
    if not IS_MACOS:
        return None
    try:
        from AppKit import NSPasteboard, NSPasteboardTypeString

        pb = NSPasteboard.generalPasteboard()
        val = pb.stringForType_(NSPasteboardTypeString)
        return str(val) if val is not None else None
    except Exception:
        pass
    try:
        proc = subprocess.run(["pbpaste"], capture_output=True, text=True, timeout=4)
        return proc.stdout if proc.returncode == 0 else None
    except Exception:
        return None


def mac_set_clipboard_text(text: str) -> bool:
    """Write exact UTF-8 multiline Vietnamese/emoji form text to macOS NSPasteboard."""
    if not IS_MACOS:
        return False
    normalized = str(text or "").replace("\r\n", "\n")
    try:
        from AppKit import NSPasteboard, NSPasteboardTypeString

        pb = NSPasteboard.generalPasteboard()
        pb.clearContents()
        ok = bool(pb.setString_forType_(normalized, NSPasteboardTypeString))
        if ok:
            return True
    except Exception:
        pass
    try:
        proc = subprocess.run(["pbcopy"], input=normalized.encode("utf-8"), timeout=4)
        return proc.returncode == 0
    except Exception:
        return False


def mac_set_clipboard_files(file_paths: List[str | Path]) -> bool:
    """Copy multiple image file URLs onto macOS NSPasteboard (Finder Cmd+C equivalent -> 1-shot batch Cmd+V!)."""
    if not IS_MACOS:
        return False
    resolved = [str(Path(p).resolve()) for p in (file_paths or []) if Path(p).is_file()]
    if not resolved:
        return False
    try:
        from AppKit import NSPasteboard
        from Foundation import NSURL

        pb = NSPasteboard.generalPasteboard()
        pb.clearContents()
        urls = [NSURL.fileURLWithPath_(p) for p in resolved]
        return bool(pb.writeObjects_(urls))
    except Exception:
        return False


def mac_set_clipboard_image(image_path: str | Path) -> bool:
    """Fallback single-image pasteboard copy via NSImage."""
    if not IS_MACOS:
        return False
    p = Path(image_path)
    if not p.is_file():
        return False
    try:
        from AppKit import NSImage, NSPasteboard

        img = NSImage.alloc().initWithContentsOfFile_(str(p.resolve()))
        if img is None:
            return False
        pb = NSPasteboard.generalPasteboard()
        pb.clearContents()
        return bool(pb.writeObjects_([img]))
    except Exception:
        return False


# ----------------------------------------------------------------------
# Native Quartz Mouse, Keyboard & Hotkey Events
# ----------------------------------------------------------------------
def mac_get_cursor_pos() -> Tuple[int, int]:
    if not IS_MACOS:
        return (0, 0)
    try:
        import Quartz

        ev = Quartz.CGEventCreate(None)
        pt = Quartz.CGEventGetLocation(ev)
        return int(round(pt.x)), int(round(pt.y))
    except Exception:
        return (0, 0)


def mac_is_f8_pressed() -> bool:
    if not IS_MACOS:
        return False
    try:
        import Quartz

        return bool(Quartz.CGEventSourceKeyState(Quartz.kCGEventSourceStateCombinedSessionState, MAC_VK_F8))
    except Exception:
        return False


def mac_move_cursor(x: int, y: int) -> None:
    if not IS_MACOS:
        return
    try:
        import Quartz

        ev = Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventMouseMoved, (float(x), float(y)), Quartz.kCGMouseButtonLeft)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
    except Exception:
        pass


def mac_click_at(x: int, y: int, button: str = "left", move_delay: float = 0.04) -> None:
    if not IS_MACOS:
        return
    try:
        import Quartz

        pt = (float(x), float(y))
        mac_move_cursor(x, y)
        if move_delay > 0:
            time.sleep(move_delay)
        if button == "right":
            down_t, up_t, btn = Quartz.kCGEventRightMouseDown, Quartz.kCGEventRightMouseUp, Quartz.kCGMouseButtonRight
        else:
            down_t, up_t, btn = Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp, Quartz.kCGMouseButtonLeft
        ev_down = Quartz.CGEventCreateMouseEvent(None, down_t, pt, btn)
        ev_up = Quartz.CGEventCreateMouseEvent(None, up_t, pt, btn)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev_down)
        time.sleep(0.03)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev_up)
    except Exception:
        pass


def mac_press_key(keycode: int, flags: int = 0) -> None:
    if not IS_MACOS:
        return
    try:
        import Quartz

        ev_down = Quartz.CGEventCreateKeyboardEvent(None, int(keycode), True)
        ev_up = Quartz.CGEventCreateKeyboardEvent(None, int(keycode), False)
        if flags:
            Quartz.CGEventSetFlags(ev_down, int(flags))
            Quartz.CGEventSetFlags(ev_up, int(flags))
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev_down)
        time.sleep(0.03)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev_up)
    except Exception:
        pass


def mac_send_cmd_hotkey(keycode: int) -> None:
    """Send Command+<key> (e.g. Cmd+V, Cmd+A, Cmd+F) via Quartz CGEvent."""
    if not IS_MACOS:
        return
    try:
        import Quartz

        mac_press_key(keycode, flags=int(Quartz.kCGEventFlagMaskCommand))
    except Exception:
        pass


# ----------------------------------------------------------------------
# Native macOS Accessibility Tree (AXUIElement) Inspector
# ----------------------------------------------------------------------
def _ax_attr(elem, attr_name: str):
    try:
        from ApplicationServices import AXUIElementCopyAttributeValue

        err, val = AXUIElementCopyAttributeValue(elem, attr_name, None)
        return val if err == 0 else None
    except Exception:
        return None


def _ax_rect(elem) -> Tuple[int, int, int, int]:
    try:
        from ApplicationServices import AXValueGetValue, kAXValueCGPointType, kAXValueCGSizeType

        pos_v = _ax_attr(elem, "AXPosition")
        size_v = _ax_attr(elem, "AXSize")
        if pos_v is None or size_v is None:
            return (0, 0, 0, 0)
        ok_p, pt = AXValueGetValue(pos_v, kAXValueCGPointType, None)
        ok_s, sz = AXValueGetValue(size_v, kAXValueCGSizeType, None)
        if not (ok_p and ok_s):
            return (0, 0, 0, 0)
        x, y = int(round(pt.x)), int(round(pt.y))
        w, h = int(round(sz.width)), int(round(sz.height))
        return (x, y, x + w, y + h)
    except Exception:
        return (0, 0, 0, 0)


def mac_enable_electron_accessibility(pid: int) -> None:
    """Enable AXManualAccessibility on Electron/Chromium apps so DOM nodes expose full AX attributes."""
    if not IS_MACOS or pid <= 0:
        return
    try:
        from ApplicationServices import AXUIElementCreateApplication, AXUIElementSetAttributeValue

        app_el = AXUIElementCreateApplication(int(pid))
        AXUIElementSetAttributeValue(app_el, "AXManualAccessibility", True)
        AXUIElementSetAttributeValue(app_el, "AXEnhancedUserInterface", True)
    except Exception:
        pass


def mac_ax_press(elem) -> bool:
    if not IS_MACOS or elem is None:
        return False
    try:
        from ApplicationServices import AXUIElementPerformAction

        return AXUIElementPerformAction(elem, "AXPress") == 0
    except Exception:
        return False


def mac_ax_focus(elem) -> bool:
    if not IS_MACOS or elem is None:
        return False
    try:
        from ApplicationServices import AXUIElementSetAttributeValue

        return AXUIElementSetAttributeValue(elem, "AXFocused", True) == 0
    except Exception:
        return False


def mac_scan_ax_tree(
    pid: int,
    max_nodes: int = 1200,
    max_depth: int = 24,
    region: Optional[Tuple[int, int, int, int]] = None,
    skip_dom_ids: Tuple[str, ...] = (),
) -> List[MacAXSnapshot]:
    """Breadth-first walk of Zalo Desktop's macOS Accessibility tree (exposes Electron DOM IDs, labels & bounds!)."""
    if not IS_MACOS or pid <= 0:
        return []
    try:
        from ApplicationServices import AXUIElementCreateApplication

        app_el = AXUIElementCreateApplication(int(pid))
        root = _ax_attr(app_el, "AXFocusedWindow") or _ax_attr(app_el, "AXMainWindow")
        if root is None:
            wins = _ax_attr(app_el, "AXWindows") or []
            root = wins[0] if wins else app_el
    except Exception:
        return []

    skip_set = {s.lower() for s in skip_dom_ids}
    out: List[MacAXSnapshot] = []
    q = deque([(root, 0)])
    visited = 0

    while q and visited < max_nodes:
        el, depth = q.popleft()
        visited += 1
        dom_id = str(_ax_attr(el, "AXDOMIdentifier") or "").strip()
        if dom_id and dom_id.lower() in skip_set:
            continue

        role = str(_ax_attr(el, "AXRole") or "").strip()
        title = str(_ax_attr(el, "AXTitle") or "").strip()
        desc = str(_ax_attr(el, "AXDescription") or "").strip()
        raw_val = _ax_attr(el, "AXValue")
        val_str = str(raw_val).strip() if isinstance(raw_val, str) else ""
        name = title or desc or val_str
        rect = _ax_rect(el)

        in_region = True
        if region is not None and rect != (0, 0, 0, 0):
            rl, rt, rr, rb = region
            cx, cy = (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2
            in_region = (rl <= cx <= rr) and (rt <= cy <= rb)

        if in_region and (name or dom_id or role in ("AXTextField", "AXTextArea", "AXButton", "AXPopUpButton")):
            out.append(
                MacAXSnapshot(
                    name=name,
                    role=role,
                    dom_id=dom_id,
                    value=val_str,
                    rect=rect,
                    element=el,
                )
            )

        if depth < max_depth:
            children = _ax_attr(el, "AXChildren")
            if children:
                for ch in children:
                    q.append((ch, depth + 1))
    return out
