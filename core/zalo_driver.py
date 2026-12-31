"""Windows UI Automation + smart anchor driver for Zalo PC (26.x Electron)."""

from __future__ import annotations

import contextlib
import ctypes
import gc
import os
import re
import subprocess
import sys
import threading
import time
import unicodedata
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

IS_WINDOWS = sys.platform == "win32"
IS_MACOS = sys.platform == "darwin"

if IS_WINDOWS:
    from ctypes import wintypes
    import uiautomation as uia
else:
    wintypes = None  # type: ignore[assignment]
    uia = None  # type: ignore[assignment]

from core.campaign_store import MAX_IMAGES_PER_MESSAGE, detect_zalo_exe_path, select_images_from_folder
from core.win32_input import (
    VK_1,
    VK_2,
    VK_A,
    VK_BACK,
    VK_CONTROL,
    VK_END,
    VK_ESCAPE,
    VK_I,
    VK_MENU,
    VK_RETURN,
    VK_V,
    bg_click_at,
    bg_move_cursor,
    bg_press_key,
    bg_send_hotkey,
    bg_send_wm_paste,
    bg_type_multiline_text,
    bg_type_text,
    bring_window_to_front,
    click_at,
    ensure_window_visible_no_activate,
    find_render_child_hwnd,
    find_zalo_hwnd,
    get_clipboard_sequence_number,
    get_clipboard_text,
    get_dpi_scale,
    get_foreground_window,
    get_window_normal_rect,
    get_window_rect,
    is_zalo_process_hwnd,
    move_cursor,
    paste_text,
    press_key,
    send_hotkey,
    set_clipboard_files,
    set_clipboard_image,
    set_clipboard_text,
)

WM_GETOBJECT = 0x003D
OBJID_CLIENT = -4
RPC_E_CHANGED_MODE = -2147417850

if IS_WINDOWS:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowExW.restype = wintypes.HWND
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
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
else:
    user32 = None  # type: ignore[assignment]

_UIA_COM_LOCK = threading.RLock()
_UIA_MTA_REFS = 0


def reset_uia_client() -> None:
    """Safely drop the cached uiautomation COM client singleton."""
    if not IS_WINDOWS or uia is None:
        return
    try:
        uia.uiautomation._AutomationClient._instance = None
    except Exception:
        pass


@contextlib.contextmanager
def uia_com_scope():
    """Initialize COM in MTA for UIAutomation on Windows; clean no-op on macOS/Linux."""
    if not IS_WINDOWS:
        yield
        return

    import comtypes

    global _UIA_MTA_REFS
    coinit_ok = False
    try:
        comtypes.CoInitializeEx(0)  # COINIT_MULTITHREADED avoids cross-thread STA RPC_E_DISCONNECTED
        coinit_ok = True
    except OSError as exc:
        if getattr(exc, "winerror", None) != RPC_E_CHANGED_MODE:
            try:
                comtypes.CoInitializeEx()
                coinit_ok = True
            except Exception:
                coinit_ok = False
    except Exception:
        coinit_ok = False

    if coinit_ok:
        with _UIA_COM_LOCK:
            _UIA_MTA_REFS += 1

    try:
        yield
    finally:
        if coinit_ok:
            with _UIA_COM_LOCK:
                _UIA_MTA_REFS = max(0, _UIA_MTA_REFS - 1)
                if _UIA_MTA_REFS == 0:
                    reset_uia_client()
                    gc.collect()
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass


class ZaloError(Exception):
    """Base error for Zalo automation."""


class ZaloNotRunningError(ZaloError):
    """Zalo window could not be found or opened."""


class ZaloNotLoggedInError(ZaloError):
    """Zalo is on login/QR/lock screen."""


class ZaloRateLimitError(ZaloError):
    """Zalo hourly/daily lookup or stranger-message limit hit."""

    def __init__(self, message: str, limit_kind: str = "generic"):
        super().__init__(message)
        self.limit_kind = limit_kind  # "hourly_search" | "daily_search" | "stranger_ban" | "generic"


class ZaloAbortedError(ZaloError):
    """User requested stop/pause."""


@dataclass
class LookupResult:
    found: bool
    display_name: str = ""
    gender: str = ""  # "Nam" | "Nữ" | "" read directly from Zalo Profile Card
    is_friend: bool = False
    request_pending: bool = False
    incoming_request: bool = False
    reason: str = ""


@dataclass
class SendMessageResult:
    success: bool
    blocked: bool = False
    reason: str = ""


@dataclass
class UIElementSnapshot:
    control: object
    name: str
    control_type: str
    automation_id: str
    class_name: str
    rect: Tuple[int, int, int, int]  # left, top, right, bottom

    @property
    def center(self) -> Tuple[int, int]:
        return ((self.rect[0] + self.rect[2]) // 2, (self.rect[1] + self.rect[3]) // 2)

    @property
    def width(self) -> int:
        return self.rect[2] - self.rect[0]

    @property
    def height(self) -> int:
        return self.rect[3] - self.rect[1]


def _norm_vi(text: str) -> str:
    s = unicodedata.normalize("NFC", text or "").strip().lower()
    return " ".join(s.split())


def _strip_accents(text: str) -> str:
    s = _norm_vi(text).replace("đ", "d")
    s = unicodedata.normalize("NFD", s)
    return "".join(ch for ch in s if unicodedata.category(ch) != "Mn")


def _strip_pua(text: str) -> str:
    """Strip Private Use Area icon font glyphs used by Zalo PC."""
    cleaned = "".join(
        ch for ch in (text or "")
        if not (0xE000 <= ord(ch) <= 0xF8FF or ord(ch) >= 0xF0000)
    )
    return " ".join(cleaned.split()).strip()


def _is_meaningful_label(text: str) -> bool:
    s = _strip_pua(text)
    if not s or len(s) > 45:
        return False
    return any(ch.isalnum() for ch in s)


def _rect_tuple(r) -> Tuple[int, int, int, int]:
    return (int(r.left), int(r.top), int(r.right), int(r.bottom))


class ZaloDriver:
    """Automates the user's logged-in Zalo PC Desktop app via Windows UIA + smart anchors."""

    NOT_FOUND_MARKERS = (
        "chưa đăng ký tài khoản",
        "không cho phép tìm kiếm",
        "has not been linked to an account",
        "does not allow searching",
        "số điện thoại không hợp lệ",
        "số điện thoại này không hợp lệ",
        "phone number is not valid",
        "không tìm thấy",
    )
    LOOKUP_LIMIT_MARKERS = (
        "hết số lần kiểm tra số điện thoại",
        "tìm kiếm quá số lần cho phép",
        "tìm số điện thoại quá nhiều lần",
        "searching phone numbers too many times",
        "reached the limit of search",
    )
    GROUP_CHAT_MEMBER_RE = re.compile(r"\b\d+\s*(?:thành\s*viên|members?)\b", re.IGNORECASE)
    GROUP_CHAT_EXACT_AIDS = (
        "btn_grp_addmem",
        "group-member",
        "group-info",
        "group-board",
    )
    GROUP_CHAT_MARKERS = (
        "thông tin nhóm",
        "quản lý nhóm",
        "thành viên nhóm",
        "bảng tin nhóm",
        "thêm thành viên",
        "thêm bạn vào nhóm",
        "trưởng nhóm",
        "phó nhóm",
        "thông tin cộng đồng",
        "quản lý cộng đồng",
        "group info",
        "manage group",
        "group board",
        "add member",
    )
    MY_DOCUMENTS_TITLES = (
        "my documents",
        "cloud của tôi",
        "my cloud",
        "truyền file",
        "file transfer",
    )
    SYSTEM_CHAT_MARKERS = (
        "cloud của tôi",
        "my cloud",
        "my documents",
        "truyền file",
        "file transfer",
        "tài khoản chính thức",
        "official account",
        "zalo official",
        "zalopay",
        "zalo pay",
    )
    SEND_BLOCKED_MARKERS = (
        "chặn không nhận tin nhắn từ người lạ",
        "bạn chưa thể gửi tin nhắn đến người",
        "chưa thể gửi tin nhắn đến người này",
        "không nhận tin nhắn từ người lạ",
        "đã chặn tin nhắn từ bạn",
        "không thể gửi tin nhắn đến người này",
        "không thể nhắn tin cho người lạ",
        "chặn tin nhắn từ người lạ",
        "chưa đồng ý yêu cầu kết bạn từ bạn",
        "hiện tại tôi không muốn nhận tin nhắn",
        "người này đã bị chặn",
        "nội dung không phù hợp",
        "gửi lỗi",
    )
    RATE_LIMIT_MARKERS = (
        "đang bị cấm nhắn tin cho người lạ",
        "hiện tại bạn không thể nhắn tin cho người lạ",
        "đạt giới hạn trả lời người lạ",
        "giới hạn nhận tin nhắn người lạ",
        "vượt quá số lượt",
    )
    ALIAS_UNSUPPORTED_MARKERS = (
        "không thể đặt tên gợi nhớ cho người lạ",
    )
    ALIAS_LIMIT_MARKERS = (
        "đặt tên gợi nhớ vượt giới hạn",
        "đạt giới hạn số lượt đặt tên gợi nhớ",
    )
    ALIAS_DISABLED_MARKERS = (
        "tính năng đặt tên gợi nhớ hiện tại không khả dụng",
    )
    ALIAS_SUCCESS_MARKERS = (
        "đổi tên gợi nhớ thành công",
    )
    SKIP_BLOAT_AIDS = ("conversationListId", "conversationList", "messageView")
    HEADER_TAG_GLYPHS = ("\uecb2", "\ued60", "\ueda2", "\ueda3")
    ADD_FRIEND_GLYPH = "\uec88"  # outline-add-new-contact-2 (btn_Main_AddFrd)
    SEND_BTN_GLYPH = "\ued1f"    # Sent-msg_24_Line (send-msg-btn)
    CLOSE_PREVIEW_GLYPHS = ("\uea9f", "\ueaa1", "\uea9e", "\ueaa0")  # Close_24_Line, fa-close, close_18, close_24
    MODAL_BACK_GLYPHS = ("\ueab6", "\ueab7", "\uea7a", "\uea7b", "\uec4a", "\ue993", "\ueb07")
    COMPACT_BACK_GLYPH = "\uec06"  # Compact 1-pane #header Back button to uncover sidebarNav/conversationListId
    VN_TEXT_PHONE_RE = re.compile(r"(?<!\d)(?:\+?84|0)[\s.\-]*\d{2,3}[\s.\-]*\d{3}[\s.\-]*\d{3,4}(?!\d)")
    # Zalo 26.x edit/pencil icon font glyphs (Edit_1_24_Line=\ueaee, icon-outline-edit=\uebc4, etc.)
    EDIT_ALIAS_GLYPHS = (
        "\ueaee", "\ueaef", "\uebc4", "\uece1", "\uece2",
        "\ueaf1", "\ueaf2", "\ueb66", "\ued48", "\ued49",
    )
    CHECK_GLYPHS = (
        "\uea7b", "\uea7c", "\uea7d", "\uea7e", "\uea7f",
        "\uea80", "\uea81", "\uea82", "\uea83", "\uea84", "\uea85",
    )
    NON_LABEL_NAMES = {
        "phân loại",
        "theo trạng thái",
        "theo thẻ phân loại",
        "quản lý thẻ phân loại",
        "danh sách thẻ phân loại",
        "tất cả",
        "chưa đọc",
        "tin nhắn từ người lạ",
        "ưu tiên",
        "khác",
        "thêm phân loại",
        "đóng",
        "hủy",
        "lưu",
        "xác nhận",
        "gửi sticker",
        "gửi hình ảnh",
        "đính kèm file",
        "gửi danh thiếp",
        "biểu cảm",
        "gửi nhanh",
        "tạo nhắc hẹn",
        "giao việc",
        "gửi định dạng tin nhắn",
    }
    NON_LABEL_SUBSTRINGS = (
        "chụp kèm với cửa sổ zalo",
        "nhập @, tin nhắn tới",
        "alt + ctrl +",
        "quản lý",
    )
    PROFILE_CHROME_TEXTS = {
        "zalo",
        "thông tin tài khoản",
        "thông tin cá nhân",
        "thông tin",
        "nhắn tin",
        "kết bạn",
        "gửi kết bạn",
        "gọi điện",
        "hủy",
        "đồng ý",
        "chấp nhận",
        "từ chối",
        "thu hồi lời mời",
        "hủy kết bạn",
        "thêm bạn",
        "tìm kiếm",
        "chia sẻ",
        "chia sẻ danh thiếp",
        "chỉnh sửa",
        "đặt tên gợi nhớ",
        "tên gợi nhớ",
        "số điện thoại",
        "điện thoại",
        "giới tính",
        "ngày sinh",
        "nam",
        "nữ",
        "hình ảnh",
        "nhóm chung",
        "danh sách nhóm chung",
        "chặn tin nhắn và cuộc gọi",
        "bỏ chặn",
        "báo xấu",
        "xóa khỏi danh sách bạn bè",
        "người lạ",
        "tài khoản chính thức",
        "xác nhận",
        "lưu",
        "đóng",
        "quay lại",
        "danh sách bạn bè",
        "danh sách nhóm",
        "danh sách nhóm và cộng đồng",
        "lời mời kết bạn",
        "lời mời vào nhóm và cộng đồng",
        "tin nhắn",
        "danh bạ",
        "công cụ",
        "cloud của tôi",
        "cài đặt",
        "bạn bè",
        "nhóm",
        "cộng đồng",
        "tất cả",
        "chưa đọc",
        "phân loại",
        "ưu tiên",
        "khác",
        "bạn có thể quen",
        "có thể bạn quen",
        "kết quả gần nhất",
        "kết quả tìm kiếm",
        "tìm bạn qua số điện thoại",
        "gần đây",
    }

    def __init__(
        self,
        zalo_exe_path: Optional[str] = None,
        calibration: Optional[Dict[str, List[float]]] = None,
        log_cb: Optional[Callable[[str], None]] = None,
        stop_check: Optional[Callable[[], bool]] = None,
        background_mode: bool = True,
    ):
        self.zalo_exe_path = zalo_exe_path if zalo_exe_path is not None else detect_zalo_exe_path()
        self.calibration: Dict[str, List[float]] = dict(calibration or {})
        self.log_cb = log_cb or (lambda msg: None)
        self.stop_check = stop_check or (lambda: False)
        self.background_mode: bool = bool(background_mode)
        self._hwnd: int = 0
        self._win_ctrl: Optional[uia.WindowControl] = None
        self._dpi: float = 1.0
        self._last_lookup_had_not_found_toast: bool = False

    def _check_abort(self) -> None:
        if self.stop_check():
            raise ZaloAbortedError("Đã dừng theo yêu cầu người dùng.")

    def _sleep(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self._check_abort()
            time.sleep(min(0.1, max(0.01, end - time.monotonic())))

    def _wait_until(
        self,
        predicate: Callable[[], bool],
        timeout_s: float,
        interval_s: float = 0.14,
    ) -> bool:
        """Poll predicate() responsively until True or timeout_s elapses (speeds up transitions safely)."""
        steps = max(1, int(round(timeout_s / max(0.05, interval_s))))
        for _ in range(steps):
            self._sleep(interval_s)
            if predicate():
                return True
        return bool(predicate())

    def _log(self, msg: str) -> None:
        self.log_cb(msg)

    # ------------------------------------------------------------------
    # Window discovery & Chromium accessibility activation
    # ------------------------------------------------------------------
    def release_uia_objects(self) -> None:
        """Drop held UIA COM control references before COM apartment uninitialization."""
        self._win_ctrl = None

    def _find_zalo_window_control(self) -> Optional[uia.WindowControl]:
        """Strictly locate the real Zalo.exe main window — NEVER Chrome/Edge/IDE tabs with 'Zalo' in title!"""
        for attempt in range(2):
            try:
                # Tier 0: Process-verified HWND lookup (handles minimized, small, and behind-browser Zalo.exe!)
                hwnd = find_zalo_hwnd()
                if hwnd:
                    try:
                        ctrl = uia.ControlFromHandle(hwnd)
                        if ctrl is not None:
                            return ctrl
                    except Exception:
                        pass

                # Tier 1: Direct UIA root scan with strict Zalo.exe process verification
                root = uia.GetRootControl()
                best_ctrl = None
                best_area = -1
                for child in root.GetChildren():
                    try:
                        cls = child.ClassName or ""
                        name = (child.Name or "").strip()
                        if cls != "Chrome_WidgetWin_1" or "zalo" not in name.lower():
                            continue
                        if name.lower() == "shared worker":
                            continue
                        ch_hwnd = int(child.NativeWindowHandle or 0)
                        if not ch_hwnd or not is_zalo_process_hwnd(ch_hwnd):
                            continue
                        nl, nt, nr, nb = get_window_normal_rect(ch_hwnd)
                        rect = child.BoundingRectangle
                        eff_w = max(nr - nl, rect.width())
                        eff_h = max(nb - nt, rect.height())
                        if eff_w >= 360 and eff_h >= 280:
                            area = eff_w * eff_h
                            if area > best_area:
                                best_area = area
                                best_ctrl = child
                    except Exception:
                        continue
                return best_ctrl
            except Exception:
                if attempt == 0:
                    self._win_ctrl = None
                    reset_uia_client()
                    gc.collect()
                    continue
                return None
        return None

    def _wake_chromium_uia(self, hwnd: int) -> None:
        try:
            if not hwnd:
                return
            child = user32.FindWindowExW(wintypes.HWND(hwnd), None, "Chrome_RenderWidgetHostHWND", None)
            if child:
                res = ctypes.c_size_t()
                user32.SendMessageTimeoutW(
                    wintypes.HWND(child),
                    WM_GETOBJECT,
                    0,
                    OBJID_CLIENT,
                    2,
                    800,
                    ctypes.byref(res),
                )
        except Exception:
            pass

    def ensure_zalo_ready(self) -> Tuple[int, int, int, int]:
        """Find or wake the real Zalo.exe window (any size, minimized, or behind browser) and verify logged-in state."""
        self._check_abort()
        # Step 1: Locate real Zalo.exe HWND first (even if minimized/tray!) and silently unminimize behind user's browser
        zalo_hwnd = find_zalo_hwnd()
        if zalo_hwnd:
            if self.background_mode:
                ensure_window_visible_no_activate(zalo_hwnd)
            else:
                bring_window_to_front(zalo_hwnd)
            self._sleep(0.35)

        win = self._find_zalo_window_control()
        if win is None and zalo_hwnd:
            self._sleep(0.5)
            win = self._find_zalo_window_control()

        if win is None:
            exe = Path(self.zalo_exe_path)
            if exe.exists():
                self._log("Đang mở cửa sổ Zalo PC...")
                clean_env = os.environ.copy()
                clean_env.pop("ELECTRON_RUN_AS_NODE", None)
                subprocess.Popen(
                    [str(exe)],
                    cwd=str(exe.parent),
                    env=clean_env,
                    creationflags=0x00000008,  # DETACHED_PROCESS
                    close_fds=True,
                )
                for _ in range(32):
                    self._sleep(0.5)
                    zh = find_zalo_hwnd()
                    if zh and self.background_mode:
                        ensure_window_visible_no_activate(zh)
                    win = self._find_zalo_window_control()
                    if win is not None:
                        break
        if win is None:
            raise ZaloNotRunningError(
                "Không tìm thấy cửa sổ Zalo PC! Hãy mở ứng dụng Zalo và đăng nhập trước khi chạy."
            )

        try:
            hwnd = int(win.NativeWindowHandle)
        except Exception as exc:
            raise ZaloNotRunningError(f"Mất kết nối cửa sổ Zalo PC: {exc}") from exc
        if not hwnd or not user32.IsWindow(wintypes.HWND(hwnd)):
            raise ZaloNotRunningError("Cửa sổ Zalo PC chưa sẵn sàng hoặc đã đóng.")

        self._hwnd = hwnd
        self._win_ctrl = win
        self._dpi = get_dpi_scale(hwnd)
        if self.background_mode:
            ensure_window_visible_no_activate(hwnd)
        else:
            bring_window_to_front(hwnd)
        self._wake_chromium_uia(hwnd)

        # Wait for Zalo cold-start / auto-login splash / Chromium UIA tree to be genuinely ready
        shell_snaps: List[UIElementSnapshot] = []
        ready_confirmed = False
        for idx in range(24):
            self._sleep(0.28 if idx < 4 else 0.45)
            if not user32.IsWindow(wintypes.HWND(self._hwnd)):
                re_win = self._find_zalo_window_control()
                if re_win is None:
                    raise ZaloNotRunningError("Cửa sổ Zalo PC đã đóng trong lúc chờ khởi động.")
                try:
                    self._hwnd = int(re_win.NativeWindowHandle)
                    self._win_ctrl = re_win
                    self._dpi = get_dpi_scale(self._hwnd)
                    if self.background_mode:
                        ensure_window_visible_no_activate(self._hwnd)
                    else:
                        bring_window_to_front(self._hwnd)
                except Exception as exc:
                    raise ZaloNotRunningError(f"Mất kết nối cửa sổ Zalo PC: {exc}") from exc
            if idx % 2 == 0:
                self._wake_chromium_uia(self._hwnd)

            shell_snaps = self._scan_elements(
                max_nodes=550,
                skip_aids=("conversationListId", "conversationList", "messageView"),
            )
            aids = {s.automation_id for s in shell_snaps if s.automation_id}
            texts = [s.name for s in shell_snaps if s.name]
            joined = " | ".join(texts).lower()

            if "passcode" in aids or "nhập mã khóa" in joined:
                raise ZaloNotLoggedInError(
                    "Zalo đang khóa mã PIN ('Nhập mã khóa'). Vui lòng nhập mã khóa mở Zalo trên màn hình trước!"
                )
            if "quét mã qr" in joined or ("đăng nhập zalo" in joined and "tìm kiếm" not in joined):
                raise ZaloNotLoggedInError("Zalo đang ở màn hình đăng nhập. Vui lòng đăng nhập tài khoản trước!")
            if "loading-page" in aids or "đang đăng nhập" in joined:
                continue
            if (
                {"contact-search-input", "sidebarNav", "main-tab", "header", "chatInput", "chatViewContainer"} & aids
                or "tìm kiếm" in joined
                or "phân loại" in joined
            ):
                ready_confirmed = True
                break

        if not ready_confirmed:
            raise ZaloNotRunningError(
                "Zalo PC chưa tải xong giao diện hoặc đang bị ẩn không đọc được UIA. Hãy kiểm tra cửa sổ Zalo đang mở!"
            )

        rect = get_window_rect(self._hwnd)
        if rect[2] <= rect[0] or rect[3] <= rect[1] or rect[0] <= -16000:
            raise ZaloNotRunningError("Không đọc được kích thước cửa sổ Zalo PC (cửa sổ đang bị thu nhỏ).")
        return rect

    # ------------------------------------------------------------------
    # Dynamic Responsive Layout Helpers (Full 2-Pane AND Small/Compact 1-Pane!)
    # ------------------------------------------------------------------
    def _is_compact_layout(self) -> bool:
        """Return True when Zalo PC is in narrow/small 1-pane overlay layout (CSS width < ~900px)."""
        try:
            l, _t, r, _b = self._window_rect()
        except Exception:
            return False
        w = max(1, r - l)
        dpi = max(0.75, float(self._dpi or 1.0))
        css_w = w / dpi
        if self._win_ctrl is not None:
            hdr = self._find_by_automation_id("header", max_depth=26)
            if hdr is not None and hdr.width > 0:
                # In 2-pane desktop layout, #header starts after the ~340 CSS px sidebar (rel_x >= ~300*dpi).
                # In 1-pane compact layout, #header starts right beside the ~70 CSS px blue rail (rel_x <= ~170*dpi)!
                if (hdr.rect[0] - l) <= int(180 * dpi):
                    return True
                if (hdr.rect[0] - l) >= int(260 * dpi):
                    return False
        return css_w < 905.0

    def _chat_pane_left(self, l: int, r: int) -> int:
        """Return the real left X edge of Zalo's chat pane (adapts automatically to small/compact windows!)."""
        dpi = max(0.75, float(self._dpi or 1.0))
        if self._win_ctrl is not None:
            for aid in ("chatViewContainer", "header", "chatInput"):
                snap = self._find_by_automation_id(aid, max_depth=26)
                if snap is not None and snap.width > 0 and snap.rect[0] >= l:
                    return max(l + int(45 * dpi), snap.rect[0] - int(4 * dpi))
        w = max(1, r - l)
        if (w / dpi) < 905.0:
            return l + int(72 * dpi)
        return l + int(280 * dpi)

    def _sidebar_pane_right(self, l: int, r: int) -> int:
        """Return the real right X edge of Zalo's sidebar/conversation list (full window width in compact mode!)."""
        dpi = max(0.75, float(self._dpi or 1.0))
        if self._win_ctrl is not None:
            for aid in ("conversationListId", "sidebarNav"):
                snap = self._find_by_automation_id(aid, max_depth=26)
                if snap is not None and snap.width > 0 and snap.rect[2] > l:
                    return min(r, snap.rect[2] + int(12 * dpi))
        w = max(1, r - l)
        if (w / dpi) < 905.0:
            return r
        return min(r, l + int(460 * dpi))

    def _ensure_compact_sidebar_visible(self) -> bool:
        """In small 1-pane compact mode, click #header's Back button (\\uec06) silently so sidebarNav is uncovered."""
        if not self._is_compact_layout():
            return True
        if self._win_ctrl is None:
            return True
        hdr = self._find_by_automation_id("header", max_depth=26)
        if hdr is None or hdr.control is None:
            return True  # Sidebar is already uncovered!

        hdr_snaps = self._scan_from_control(hdr.control, max_nodes=250, max_depth=18)
        back_btn = next(
            (
                s for s in hdr_snaps
                if self.COMPACT_BACK_GLYPH in (s.name or "")
                or any(g in (s.name or "") for g in self.MODAL_BACK_GLYPHS)
                or _norm_vi(_strip_pua(s.name)) in ("quay lại", "back")
            ),
            None,
        )
        if back_btn is None:
            ava = next((s for s in hdr_snaps if s.automation_id == "ava_chat_box_view"), None)
            if ava is not None:
                cands = [
                    s for s in hdr_snaps
                    if s is not ava
                    and s.rect[2] <= ava.rect[0] + int(6 * self._dpi)
                    and int(12 * self._dpi) <= s.width <= int(72 * self._dpi)
                    and int(12 * self._dpi) <= s.height <= int(72 * self._dpi)
                ]
                if cands:
                    cands.sort(key=lambda s: s.width * s.height)
                    back_btn = cands[0]

        if back_btn is None:
            return False

        def _sidebar_uncovered() -> bool:
            return self._find_by_automation_id("header", max_depth=24) is None

        if self._use_bg_win32() and back_btn.control is not None:
            if self._invoke_uia_control(back_btn.control, allow_legacy_default=True):
                if self._wait_until(_sidebar_uncovered, 0.75, 0.10):
                    return True
        self._click_snapshot(back_btn)
        return self._wait_until(_sidebar_uncovered, 0.75, 0.10)

    def _window_rect(self) -> Tuple[int, int, int, int]:
        if self._hwnd:
            return get_window_rect(self._hwnd)
        raise ZaloNotRunningError("Chưa kết nối tới cửa sổ Zalo.")

    def _rel_to_abs(self, key: str) -> Optional[Tuple[int, int]]:
        coords = self.calibration.get(key)
        if not coords or len(coords) != 2:
            return None
        l, t, r, b = self._window_rect()
        return (int(l + coords[0] * (r - l)), int(t + coords[1] * (b - t)))

    def _abs_to_rel(self, x: int, y: int) -> List[float]:
        l, t, r, b = self._window_rect()
        w = max(1, r - l)
        h = max(1, b - t)
        return [round((x - l) / w, 4), round((y - t) / h, 4)]

    # ------------------------------------------------------------------
    # Fast bounded UIA tree scanner (with native AutomationId & modal root lookup)
    # ------------------------------------------------------------------
    def _snap_from_control(self, ctrl) -> Optional[UIElementSnapshot]:
        try:
            rect = _rect_tuple(ctrl.BoundingRectangle)
            if rect[2] <= rect[0] or rect[3] <= rect[1]:
                return None
            return UIElementSnapshot(
                control=ctrl,
                name=(ctrl.Name or "").strip(),
                control_type=ctrl.ControlTypeName or "",
                automation_id=ctrl.AutomationId or "",
                class_name=ctrl.ClassName or "",
                rect=rect,
            )
        except Exception:
            return None

    def _scan_from_control(
        self,
        root_ctrl,
        max_nodes: int = 900,
        max_depth: int = 24,
        region: Optional[Tuple[int, int, int, int]] = None,
        skip_aids: Tuple[str, ...] = (),
    ) -> List[UIElementSnapshot]:
        if not root_ctrl:
            return []
        results: List[UIElementSnapshot] = []
        queue = deque([(root_ctrl, 0)])
        visited = 0

        while queue and visited < max_nodes:
            ctrl, depth = queue.popleft()
            visited += 1
            try:
                children = ctrl.GetChildren()
            except Exception:
                continue
            for ch in children:
                try:
                    aid = ch.AutomationId or ""
                    if skip_aids and aid in skip_aids:
                        continue
                    rect = _rect_tuple(ch.BoundingRectangle)
                    if rect[2] <= rect[0] or rect[3] <= rect[1]:
                        # Container wrappers like cocos-main-view can report (0,0,0,0) while holding visible children
                        if depth + 1 < max_depth:
                            queue.append((ch, depth + 1))
                        continue
                    if region is not None:
                        if rect[2] < region[0] or rect[0] > region[2] or rect[3] < region[1] or rect[1] > region[3]:
                            continue
                    snap = UIElementSnapshot(
                        control=ch,
                        name=(ch.Name or "").strip(),
                        control_type=ch.ControlTypeName or "",
                        automation_id=aid,
                        class_name=ch.ClassName or "",
                        rect=rect,
                    )
                    results.append(snap)
                    if depth + 1 < max_depth:
                        queue.append((ch, depth + 1))
                except Exception:
                    continue
        return results

    def _scan_elements(
        self,
        max_nodes: int = 700,
        max_depth: int = 24,
        region: Optional[Tuple[int, int, int, int]] = None,
        skip_aids: Tuple[str, ...] = (),
    ) -> List[UIElementSnapshot]:
        return self._scan_from_control(
            self._win_ctrl,
            max_nodes=max_nodes,
            max_depth=max_depth,
            region=region,
            skip_aids=skip_aids,
        )

    def _find_control_bfs(
        self,
        aids: str | Tuple[str, ...],
        max_nodes: int = 3500,
        max_depth: int = 28,
        skip_aids: Tuple[str, ...] = (),
    ) -> Optional[UIElementSnapshot]:
        """Fast bounded BFS lookup by AutomationId(s) that skips heavy conversation/message lists."""
        if not aids or not self._win_ctrl:
            return None
        target_set = {aids} if isinstance(aids, str) else set(aids)
        queue = deque([(self._win_ctrl, 0)])
        visited = 0
        while queue and visited < max_nodes:
            ctrl, depth = queue.popleft()
            visited += 1
            try:
                children = ctrl.GetChildren()
            except Exception:
                continue
            for ch in children:
                try:
                    ch_aid = ch.AutomationId or ""
                    if ch_aid in target_set:
                        snap = self._snap_from_control(ch)
                        if snap is not None:
                            return snap
                        # Even if wrapper rect is (0,0,0,0), still return a snapshot carrying the control
                        return UIElementSnapshot(
                            control=ch,
                            name=(ch.Name or "").strip(),
                            control_type=ch.ControlTypeName or "",
                            automation_id=ch_aid,
                            class_name=ch.ClassName or "",
                            rect=(0, 0, 0, 0),
                        )
                    if skip_aids and ch_aid in skip_aids:
                        continue
                    if depth + 1 < max_depth:
                        queue.append((ch, depth + 1))
                except Exception:
                    continue
        return None

    def _find_by_automation_id(self, aid: str, max_depth: int = 28) -> Optional[UIElementSnapshot]:
        """Locate a Zalo DOM element by HTML id (UIA AutomationId) fast without crawling bloat lists."""
        if not aid:
            return None
        if self._win_ctrl is not None:
            return self._find_control_bfs(
                aid,
                max_nodes=3500,
                max_depth=max_depth,
                skip_aids=self.SKIP_BLOAT_AIDS,
            )
        # Fallback for mocked unit tests where _win_ctrl is None
        snaps = self._scan_ui(max_nodes=1200, max_depth=max_depth)
        return next((s for s in snaps if s.automation_id == aid), None)

    def _find_modal_root(self) -> Optional[UIElementSnapshot]:
        """Locate Zalo's active modal dialog across BOTH ModalV2 (zl-modal__dialog-body -> parent) and ModalV1 (zl-modal)."""
        if self._win_ctrl is None:
            return None
        snap = self._find_control_bfs(
            ("zl-modal__dialog-body", "zl-modal"),
            max_nodes=3500,
            max_depth=28,
            skip_aids=self.SKIP_BLOAT_AIDS,
        )
        if snap is None:
            return None
        # For ModalV2 ('zl-modal__dialog-body'), step up 1 parent to '.zl-modal__dialog' so we capture
        # Header ('Thêm bạn' / 'Thông tin tài khoản') + Body + Footer ('Hủy' / 'Tìm kiếm' / 'Xác nhận')
        # WITHOUT leaking a single pixel of the background chat window!
        if snap.automation_id == "zl-modal__dialog-body" and snap.control is not None:
            try:
                parent = snap.control.GetParentControl()
                if parent is not None:
                    p_snap = self._snap_from_control(parent)
                    if p_snap is not None:
                        try:
                            l, _t, r, _b = self._window_rect()
                            win_w = max(1, r - l)
                        except Exception:
                            win_w = 10**9
                        if 0 < p_snap.width < (win_w - 40):
                            return p_snap
            except Exception:
                pass
        return snap

    def _is_zl_modal_open(self) -> bool:
        """Return True only if Zalo's modal container (ModalV2 or ModalV1) is actively mounted."""
        if self._win_ctrl is not None:
            return self._find_modal_root() is not None
        return bool(self._scan_modal(max_nodes=400, max_depth=20))

    def _scan_modal(
        self,
        max_nodes: int = 1200,
        max_depth: int = 26,
        allow_region_fallback: Optional[bool] = None,
    ) -> List[UIElementSnapshot]:
        """Scan ONLY inside Zalo's active modal (ModalV2 .zl-modal__dialog or ModalV1 #zl-modal) without background leakage."""
        if self._win_ctrl is not None:
            modal_snap = self._find_modal_root()
            if modal_snap is not None and modal_snap.control is not None:
                inner = self._scan_from_control(modal_snap.control, max_nodes=max_nodes, max_depth=max_depth)
                if modal_snap.width > 0 and modal_snap.height > 0:
                    return [modal_snap] + inner
                if inner:
                    return inner
            # On live Zalo PC, NEVER silently scan the background chat window behind a missing modal!
            if not allow_region_fallback:
                return []
        if allow_region_fallback is False:
            return []
        return self._scan_ui(max_nodes=max_nodes, max_depth=max_depth, region=self._modal_region())

    def _find_exact_in_snaps(
        self,
        snaps: List[UIElementSnapshot],
        names: Tuple[str, ...],
        control_types: Optional[Tuple[str, ...]] = None,
    ) -> Optional[UIElementSnapshot]:
        """Exact normalized match ONLY (never substring) — prevents matching background text or tooltips."""
        norm_targets = {_norm_vi(n) for n in names if n}
        if not norm_targets:
            return None
        for s in snaps:
            if control_types and s.control_type not in control_types:
                continue
            if _norm_vi(_strip_pua(s.name)) in norm_targets or _norm_vi(s.name) in norm_targets:
                return s
        return None

    def _find_in_snaps(
        self,
        snaps: List[UIElementSnapshot],
        names: Tuple[str, ...],
        control_types: Optional[Tuple[str, ...]] = None,
        exact_first: bool = True,
    ) -> Optional[UIElementSnapshot]:
        norm_targets = [_norm_vi(n) for n in names if n]
        if not norm_targets:
            for s in snaps:
                if control_types and s.control_type not in control_types:
                    continue
                return s
            return None
        if exact_first:
            for s in snaps:
                if control_types and s.control_type not in control_types:
                    continue
                if _norm_vi(_strip_pua(s.name)) in norm_targets or _norm_vi(s.name) in norm_targets:
                    return s
        for s in snaps:
            if control_types and s.control_type not in control_types:
                continue
            low_raw = _norm_vi(s.name)
            low_clean = _norm_vi(_strip_pua(s.name))
            if any(t in low_raw or t in low_clean for t in norm_targets):
                return s
        return None

    def _scan_ui(
        self,
        max_nodes: int = 750,
        max_depth: int = 24,
        region: Optional[Tuple[int, int, int, int]] = None,
    ) -> List[UIElementSnapshot]:
        """Scan UIA elements while skipping heavy conversation/message lists when unmocked."""
        try:
            return self._scan_elements(
                max_nodes=max_nodes,
                max_depth=max_depth,
                region=region,
                skip_aids=self.SKIP_BLOAT_AIDS,
            )
        except TypeError:
            return self._scan_elements(max_nodes=max_nodes, max_depth=max_depth, region=region)

    def _scan_popovers(
        self,
        max_nodes: int = 1800,
        max_depth: int = 24,
        region: Optional[Tuple[int, int, int, int]] = None,
    ) -> List[UIElementSnapshot]:
        """Fast portal-first scan for Zalo popovers/context menus (.zmenu-body) mounted at the end of <body>.

        Visiting top-level children in reverse order while skipping heavy main-app containers ensures
        'Phân loại' dropdowns and right-click menus ('Xóa hội thoại' / 'Đặt tên gợi nhớ') are found in <20ms
        even when the right-hand 'Thông tin hội thoại' panel is open!
        """
        if self._win_ctrl is None:
            return self._scan_ui(max_nodes=max_nodes, max_depth=max_depth, region=region)
        skip_set = set(self.SKIP_BLOAT_AIDS) | {"chatInput", "group-media"}
        results: List[UIElementSnapshot] = []
        queue = deque([(self._win_ctrl, 0)])
        visited = 0
        while queue and visited < max_nodes:
            ctrl, depth = queue.popleft()
            visited += 1
            try:
                children = ctrl.GetChildren()
            except Exception:
                continue
            iter_children = reversed(children) if depth <= 6 else children
            for ch in iter_children:
                try:
                    aid = ch.AutomationId or ""
                    if aid in skip_set:
                        continue
                    rect = _rect_tuple(ch.BoundingRectangle)
                    if rect[2] <= rect[0] or rect[3] <= rect[1]:
                        if depth + 1 < max_depth:
                            queue.append((ch, depth + 1))
                        continue
                    if region is not None:
                        if rect[2] < region[0] or rect[0] > region[2] or rect[3] < region[1] or rect[1] > region[3]:
                            continue
                    results.append(
                        UIElementSnapshot(
                            control=ch,
                            name=(ch.Name or "").strip(),
                            control_type=ch.ControlTypeName or "",
                            automation_id=aid,
                            class_name=ch.ClassName or "",
                            rect=rect,
                        )
                    )
                    if depth + 1 < max_depth:
                        queue.append((ch, depth + 1))
                except Exception:
                    continue
        return results

    def _collect_texts(
        self,
        max_nodes: int = 600,
        region: Optional[Tuple[int, int, int, int]] = None,
        skip_aids: Optional[Tuple[str, ...]] = None,
    ) -> List[str]:
        effective_skip = self.SKIP_BLOAT_AIDS if skip_aids is None else skip_aids
        if effective_skip == self.SKIP_BLOAT_AIDS:
            snaps = self._scan_ui(max_nodes=max_nodes, region=region)
        elif effective_skip:
            try:
                snaps = self._scan_elements(max_nodes=max_nodes, region=region, skip_aids=effective_skip)
            except TypeError:
                snaps = self._scan_elements(max_nodes=max_nodes, region=region)
        else:
            snaps = self._scan_elements(max_nodes=max_nodes, region=region)
        seen = set()
        out: List[str] = []
        for s in snaps:
            if s.name and s.name not in seen:
                seen.add(s.name)
                out.append(s.name)
        return out

    def _find_best_control(
        self,
        names: Tuple[str, ...],
        control_types: Optional[Tuple[str, ...]] = None,
        region: Optional[Tuple[int, int, int, int]] = None,
        exact_first: bool = True,
        max_nodes: int = 800,
        skip_aids: Tuple[str, ...] = (),
    ) -> Optional[UIElementSnapshot]:
        if skip_aids == self.SKIP_BLOAT_AIDS:
            snaps = self._scan_ui(max_nodes=max_nodes, region=region)
        elif skip_aids:
            try:
                snaps = self._scan_elements(max_nodes=max_nodes, region=region, skip_aids=skip_aids)
            except TypeError:
                snaps = self._scan_elements(max_nodes=max_nodes, region=region)
        else:
            snaps = self._scan_ui(max_nodes=max_nodes, region=region)
        norm_targets = [_norm_vi(n) for n in names if n]

        if not norm_targets:
            for s in snaps:
                if control_types and s.control_type not in control_types:
                    continue
                return s
            return None

        if exact_first:
            for s in snaps:
                if control_types and s.control_type not in control_types:
                    continue
                if _norm_vi(s.name) in norm_targets:
                    return s

        for s in snaps:
            if control_types and s.control_type not in control_types:
                continue
            low = _norm_vi(s.name)
            if any(t in low for t in norm_targets):
                return s
        return None

    # ------------------------------------------------------------------
    # Mouse-Free / Background Win32 + UIA Input Engine (never hijacks user's mouse!)
    # ------------------------------------------------------------------
    def _use_bg_win32(self) -> bool:
        """True on live Zalo PC when background_mode is enabled (0 physical mouse movement!)."""
        return bool(self.background_mode and self._hwnd and self._win_ctrl is not None)

    def _invoke_uia_control(self, ctrl, allow_legacy_default: bool = False) -> bool:
        """Trigger native Chromium DOM click via UIA InvokePattern (or LegacyIAccessible DoDefaultAction) without touching mouse or focus."""
        cur = ctrl
        max_steps = 4 if allow_legacy_default else 3
        max_w = int(220 * self._dpi) if allow_legacy_default else int(420 * self._dpi)
        max_h = int(72 * self._dpi) if allow_legacy_default else int(96 * self._dpi)
        for _ in range(max_steps):
            if cur is None:
                return False
            try:
                inv = cur.GetInvokePattern()
                if inv is not None:
                    inv.Invoke()
                    return True
            except Exception:
                pass
            if allow_legacy_default:
                try:
                    leg = cur.GetLegacyIAccessiblePattern()
                    if leg is not None:
                        default_action = (getattr(leg, "DefaultAction", "") or "").strip()
                        if default_action:
                            leg.DoDefaultAction()
                            return True
                except Exception:
                    pass
            try:
                parent = cur.GetParentControl()
                if parent is None:
                    break
                pr = _rect_tuple(parent.BoundingRectangle)
                pw, ph = pr[2] - pr[0], pr[3] - pr[1]
                if pw <= 0 or ph <= 0 or pw > max_w or ph > max_h:
                    break
                cur = parent
            except Exception:
                break
        return False

    def _click_point(self, x: int, y: int, button: str = "left") -> None:
        """Click (x, y) inside Zalo without moving user's cursor or activating window when background_mode is active."""
        if self._use_bg_win32():
            bg_click_at(self._hwnd, x, y, button=button)
            return
        click_at(x, y, button=button)

    def _hover_point(self, x: int, y: int) -> None:
        """Hover (x, y) inside Zalo without moving user's cursor when background_mode is active."""
        if self._use_bg_win32():
            bg_move_cursor(self._hwnd, x, y)
            return
        move_cursor(x, y)

    def _click_snapshot(self, snap: UIElementSnapshot, button: str = "left") -> None:
        if self._use_bg_win32():
            if (
                button == "left"
                and snap.control is not None
                and snap.control_type in ("ButtonControl", "MenuItemControl", "HyperlinkControl", "TabItemControl")
                and self._invoke_uia_control(snap.control, allow_legacy_default=True)
            ):
                return
            cx, cy = snap.center
            bg_click_at(self._hwnd, cx, cy, button=button)
            return
        cx, cy = snap.center
        click_at(cx, cy, button=button)

    def _press_zalo_key(self, vk: int) -> None:
        """Send a key press directly to Zalo without global SendInput when background_mode is active."""
        if self._use_bg_win32():
            bg_press_key(self._hwnd, vk)
            return
        press_key(vk)

    def _send_zalo_hotkey(self, *vks: int) -> None:
        """Send a hotkey directly to Zalo WITHOUT popping the window to front or moving the mouse."""
        if self._use_bg_win32():
            bg_send_hotkey(self._hwnd, *vks)
            return
        send_hotkey(*vks)

    def _with_preserved_clipboard(self, action_fn: Callable[[], None], settle_wait: float = 0.24) -> None:
        """Run a background clipboard paste on Zalo WITHOUT stealing focus and never clobbering user's new Ctrl+C!

        Holds the pasted payload on clipboard for `settle_wait` (~240ms) so Electron/Chromium's asynchronous
        background renderer ALWAYS completes reading CF_UNICODETEXT / CF_HDROP before previous clipboard is restored!
        """
        prev_clip = get_clipboard_text()
        seq_after_action = None
        try:
            action_fn()
            seq_after_action = get_clipboard_sequence_number()
            if settle_wait > 0:
                time.sleep(settle_wait)
        finally:
            if prev_clip is not None:
                try:
                    # Only restore old clipboard if user did NOT copy something new in Chrome during the micro-paste!
                    cur_seq = get_clipboard_sequence_number()
                    if seq_after_action is None or cur_seq == seq_after_action or cur_seq == 0:
                        set_clipboard_text(prev_clip)
                except Exception:
                    pass

    def _click_popover_item(self, snap: UIElementSnapshot) -> None:
        """Click an item inside an open Zalo dropdown popover/context menu silently without dismissing it first."""
        if not self._use_bg_win32():
            self._click_snapshot(snap)
            return
        cx, cy = snap.center
        # Send direct mouse click with activate=False FIRST so open .zmenu-body popovers/context menus
        # fire React synthetic onClick reliably without WM_ACTIVATE closing them beforehand!
        bg_click_at(self._hwnd, cx, cy, button="left", activate=False)

    def _read_edit_value(self, ctrl) -> Optional[str]:
        if ctrl is None:
            return None
        try:
            vp = ctrl.GetValuePattern()
            if vp is not None:
                return str(vp.Value or "")
        except Exception:
            pass
        return None

    def _fill_input_text(
        self,
        edit_snap: Optional[UIElementSnapshot],
        text: str,
        fallback_pt: Optional[Tuple[int, int]] = None,
        fast: bool = False,
    ) -> None:
        """Clear and enter text into a single-line input (phone, alias, greeting) silently without popping window or moving mouse."""
        focus_wait = 0.06 if fast else 0.14
        type_wait = 0.06 if fast else 0.14
        if not self._use_bg_win32():
            if edit_snap is not None:
                self._click_snapshot(edit_snap)
                self._sleep(focus_wait)
            elif fallback_pt is not None:
                click_at(*fallback_pt)
                self._sleep(focus_wait)
            send_hotkey(VK_CONTROL, VK_A)
            time.sleep(0.04 if fast else 0.06)
            press_key(VK_BACK)
            time.sleep(0.04 if fast else 0.08)
            paste_text(text)
            return

        # 100% Silent background path: focus purely via PostMessage click (NEVER UIA SetFocus — SetFocus switches Virtual Desktops!)
        if edit_snap is not None:
            bg_click_at(self._hwnd, *edit_snap.center)
            self._sleep(focus_wait)
        elif fallback_pt is not None:
            bg_click_at(self._hwnd, *fallback_pt)
            self._sleep(focus_wait)

        # Clear existing text cleanly via ValuePattern + End + Backspace
        existing = self._read_edit_value(edit_snap.control) if edit_snap is not None else None
        if edit_snap is not None and edit_snap.control is not None:
            try:
                vp = edit_snap.control.GetValuePattern()
                if vp is not None and existing:
                    vp.SetValue("")
            except Exception:
                pass
        clear_n = max(len(existing or ""), 14) if existing is None else len(existing)
        if clear_n > 0:
            bg_press_key(self._hwnd, VK_END)
            for _ in range(min(clear_n + 2, 48)):
                bg_press_key(self._hwnd, VK_BACK)
            time.sleep(0.02 if fast else 0.04)

        # Type directly into Zalo via WM_CHAR (zero clipboard, zero mouse, zero window pop!)
        bg_type_text(self._hwnd, text)
        self._sleep(type_wait)

        # Self-verification: if Chromium didn't accept WM_CHAR, sync via ValuePattern or silent bg Ctrl+V (ZERO window pop!)
        if edit_snap is not None and edit_snap.control is not None:
            cur_val = self._read_edit_value(edit_snap.control)
            target_digits = "".join(ch for ch in text if ch.isdigit())
            ok = (cur_val is not None) and (
                text.strip() in cur_val
                or (len(target_digits) >= 8 and target_digits in "".join(ch for ch in cur_val if ch.isdigit()))
            )
            if cur_val is not None and not ok:
                try:
                    vp = edit_snap.control.GetValuePattern()
                    if vp is not None:
                        vp.SetValue(text)
                        bg_type_text(self._hwnd, " ")
                        bg_press_key(self._hwnd, VK_BACK)
                        self._sleep(0.10)
                        cur_val = self._read_edit_value(edit_snap.control)
                        ok = (cur_val is not None) and (
                            text.strip() in cur_val
                            or (len(target_digits) >= 8 and target_digits in "".join(ch for ch in cur_val if ch.isdigit()))
                        )
                except Exception:
                    pass
            if cur_val is not None and not ok:
                def _silent_bg_paste():
                    if set_clipboard_text(text):
                        bg_click_at(self._hwnd, *edit_snap.center, activate=False)
                        time.sleep(0.05)
                        bg_send_hotkey(self._hwnd, VK_CONTROL, VK_A)
                        time.sleep(0.04)
                        bg_press_key(self._hwnd, VK_BACK)
                        time.sleep(0.04)
                        bg_send_hotkey(self._hwnd, VK_CONTROL, VK_V)

                self._with_preserved_clipboard(_silent_bg_paste)

    def _composer_has_pasted_text(self) -> bool:
        """Return True when #richInput holds pasted text (Zalo shows the blue Send glyph \ued1f or non-empty input)."""
        _comp, snaps = self._scan_composer(max_nodes=450, max_depth=20)
        if any(self.SEND_BTN_GLYPH in (s.name or "") for s in snaps):
            return True
        for s in snaps:
            if s.automation_id in ("richInput", "chat-input-content-id") and s.control is not None:
                val = self._read_edit_value(s.control)
                if val and val.strip():
                    return True
        return False

    def _wait_composer_has_text(self, timeout: float = 0.65) -> bool:
        """Poll composer briefly until Chromium finishes rendering the pasted exact-form message."""
        if self._composer_has_pasted_text():
            return True
        deadline = time.monotonic() + max(0.0, timeout)
        while time.monotonic() < deadline:
            self._sleep(0.14)
            if self._composer_has_pasted_text():
                return True
        return False

    def _paste_via_composer_context_menu(self, message_text: str) -> bool:
        """Pure-clipboard 1-shot fallback: right-click #richInput and click 'Dán'/'Paste' (NEVER types line-by-line!)."""
        inp = self._find_by_automation_id("richInput", max_depth=26) or self._find_by_automation_id(
            "chat-input-content-id", max_depth=26
        )
        if inp is None:
            return False
        click_x = inp.rect[0] + min(int(120 * self._dpi), max(20, inp.width // 3))
        click_y = inp.center[1]
        pasted_holder = [False]

        def _do_ctx_paste():
            if not set_clipboard_text(message_text):
                return
            seq_set = get_clipboard_sequence_number()
            bg_click_at(self._hwnd, click_x, click_y, button="right")
            self._sleep(0.28)
            snaps = self._scan_window(max_nodes=850, max_depth=24)
            paste_item = self._find_exact_in_snaps(snaps, ("dán", "paste", "dán văn bản thuần", "paste as plain text"))
            if paste_item is None:
                self._press_zalo_key(VK_ESCAPE)
                return
            cur_seq = get_clipboard_sequence_number()
            if seq_set and cur_seq and cur_seq != seq_set:
                self._press_zalo_key(VK_ESCAPE)
                return
            self._click_popover_item(paste_item)
            pasted_holder[0] = True

        self._with_preserved_clipboard(_do_ctx_paste, settle_wait=0.30)
        return pasted_holder[0]

    def _paste_into_chat_composer_text(self, message_text: str) -> bool:
        """Paste the ENTIRE formatted message into #richInput in ONE atomic clipboard paste (NEVER types line-by-line!).

        Preserves exact multiline form, bullet points, blank lines, and emojis cleanly with 0 focus steal
        and 0 user-clipboard leakage.
        """
        if not self._use_bg_win32():
            paste_text(message_text)
            return True

        # Focus chat composer FIRST (BEFORE touching clipboard!) so clipboard hold window is minimal
        self._focus_chat_composer()
        self._sleep(0.10)

        # Tier 1: Atomic silent background Ctrl+V on render child with clipboard sequence guard & 260ms hold
        def _silent_paste_tier1():
            for _attempt in range(2):
                if not set_clipboard_text(message_text):
                    return
                seq_set = get_clipboard_sequence_number()
                time.sleep(0.025)
                cur_seq = get_clipboard_sequence_number()
                if seq_set and cur_seq and cur_seq != seq_set:
                    continue
                bg_send_hotkey(self._hwnd, VK_CONTROL, VK_V)
                return

        self._with_preserved_clipboard(_silent_paste_tier1, settle_wait=0.26)
        self._sleep(0.22)
        if self._wait_composer_has_text(timeout=0.55):
            return True

        # Tier 2: Re-focus #richInput + clear any partial state + top-level Ctrl+V & WM_PASTE (still 1-shot exact form!)
        self._focus_chat_composer()
        self._sleep(0.10)

        def _silent_paste_tier2():
            for _attempt in range(2):
                if not set_clipboard_text(message_text):
                    return
                seq_set = get_clipboard_sequence_number()
                time.sleep(0.025)
                cur_seq = get_clipboard_sequence_number()
                if seq_set and cur_seq and cur_seq != seq_set:
                    continue
                bg_send_hotkey(self._hwnd, VK_CONTROL, VK_V, use_render_child=False)
                time.sleep(0.04)
                bg_send_wm_paste(self._hwnd, use_render_child=True)
                return

        self._with_preserved_clipboard(_silent_paste_tier2, settle_wait=0.30)
        self._sleep(0.24)
        if self._wait_composer_has_text(timeout=0.65):
            return True

        # Tier 3: Silent Right-Click -> 'Dán' / 'Paste' menu on #richInput (pure 1-shot paste, NEVER line-by-line typing!)
        self._paste_via_composer_context_menu(message_text)
        self._sleep(0.24)
        return self._wait_composer_has_text(timeout=0.65)

    def _paste_into_chat_composer_files(self, file_paths: List[Path]) -> bool:
        """Paste CF_HDROP image batch into #richInput 100% silently in background (atomic sequence guard, ZERO window pop!)."""
        if not self._use_bg_win32():
            if not set_clipboard_files(file_paths):
                return False
            self._sleep(0.08)
            send_hotkey(VK_CONTROL, VK_V)
            return True

        # Focus composer BEFORE touching clipboard so user's clipboard isn't held during UIA lookup!
        self._focus_chat_composer()
        self._sleep(0.10)
        ok_holder = [False]

        def _do_paste():
            for _attempt in range(2):
                if not set_clipboard_files(file_paths):
                    return
                seq_set = get_clipboard_sequence_number()
                time.sleep(0.03)
                cur_seq = get_clipboard_sequence_number()
                if seq_set and cur_seq and cur_seq != seq_set:
                    continue
                bg_send_hotkey(self._hwnd, VK_CONTROL, VK_V)
                ok_holder[0] = True
                return

        self._with_preserved_clipboard(_do_paste)
        return ok_holder[0]

    def _paste_into_chat_composer_image(self, img_file: Path) -> bool:
        """Paste single CF_DIB fallback image into #richInput 100% silently in background (atomic sequence guard!)."""
        if not self._use_bg_win32():
            self._focus_chat_composer()
            if not set_clipboard_image(img_file):
                return False
            send_hotkey(VK_CONTROL, VK_V)
            return True

        self._focus_chat_composer()
        self._sleep(0.08)
        ok_holder = [False]

        def _do_paste():
            for _attempt in range(2):
                if not set_clipboard_image(img_file):
                    return
                seq_set = get_clipboard_sequence_number()
                time.sleep(0.03)
                cur_seq = get_clipboard_sequence_number()
                if seq_set and cur_seq and cur_seq != seq_set:
                    continue
                bg_send_hotkey(self._hwnd, VK_CONTROL, VK_V)
                ok_holder[0] = True
                return

        self._with_preserved_clipboard(_do_paste)
        return ok_holder[0]

    def close_modals(self) -> None:
        self._clear_modals()

    def _clear_modals(self) -> None:
        self._press_zalo_key(VK_ESCAPE)
        time.sleep(0.10)
        if self._win_ctrl is not None and self._hwnd and self._is_zl_modal_open():
            # Fallback 1: Send Escape directly to top-level Chrome_WidgetWin_1 if render child ignored it
            if self._use_bg_win32():
                try:
                    bg_press_key(self._hwnd, VK_ESCAPE, use_render_child=False)
                except TypeError:
                    bg_press_key(self._hwnd, VK_ESCAPE)
                time.sleep(0.12)
            # Fallback 2: Click/invoke explicit Close (X / 'Đóng' / 'Hủy') button inside stuck modal
            if self._is_zl_modal_open():
                modal_snaps = self._scan_modal(max_nodes=800, max_depth=24)
                close_btn = next(
                    (
                        s for s in modal_snaps
                        if any(g in (s.name or "") for g in self.CLOSE_PREVIEW_GLYPHS)
                        or _norm_vi(_strip_pua(s.name)) in ("đóng", "hủy", "huỷ", "close", "cancel")
                    ),
                    None,
                )
                if close_btn is not None:
                    self._click_snapshot(close_btn)
                    time.sleep(0.16)

    def recover_ui_state(self) -> None:
        """Self-heal Zalo UI/UIA connection after any transient failure (resized, minimized, stuck modal, or wrong tab)."""
        try:
            self._clear_modals()
        except Exception:
            pass
        self.release_uia_objects()
        reset_uia_client()
        gc.collect()
        self._sleep(0.35)
        self.ensure_zalo_ready()
        self._clear_modals()
        # Ensure Zalo is back on Messages tab (Alt+1) if neither search box nor chat header is visible
        if self._win_ctrl is not None:
            has_shell = (
                self._find_by_automation_id("contact-search-input", max_depth=24) is not None
                or self._find_by_automation_id("header", max_depth=24) is not None
            )
            if not has_shell:
                self._send_zalo_hotkey(VK_MENU, VK_1)
                self._sleep(0.35)

    # ------------------------------------------------------------------
    # Connection diagnostic & Label scanner
    # ------------------------------------------------------------------
    def test_connection(self) -> dict:
        """Verify connection to real Zalo.exe and detect visible anchor controls (supports small & full windows)."""
        l, t, r, b = self.ensure_zalo_ready()
        compact = self._is_compact_layout()
        snaps = self._scan_elements(
            max_nodes=850,
            skip_aids=self.SKIP_BLOAT_AIDS,
        )
        top_bar = (l, t, r, t + int(165 * self._dpi))
        search_box = next(
            (s for s in snaps if s.automation_id == "contact-search-input"),
            None,
        ) or self._find_best_control(
            ("tìm kiếm", "search"),
            control_types=("EditControl",),
            region=top_bar,
            max_nodes=850,
            skip_aids=self.SKIP_BLOAT_AIDS,
        )
        add_btn = self._find_best_control(
            (self.ADD_FRIEND_GLYPH, "thêm bạn", "add friend"),
            region=top_bar,
            max_nodes=850,
            skip_aids=self.SKIP_BLOAT_AIDS,
        )
        label_filter = self._find_best_control(
            ("phân loại", "labels", "classify"),
            region=(l, t + int(60 * self._dpi), r, t + int(220 * self._dpi)),
            max_nodes=850,
            skip_aids=self.SKIP_BLOAT_AIDS,
        )
        return {
            "hwnd": self._hwnd,
            "rect": (l, t, r, b),
            "size": (r - l, b - t),
            "compact_mode": compact,
            "dpi_scale": round(self._dpi, 2),
            "uia_nodes": len(snaps),
            "search_box_found": search_box is not None,
            "add_friend_btn_found": add_btn is not None,
            "label_filter_found": label_filter is not None,
        }

    def _extract_labels_from_popover_snaps(
        self,
        snaps: List[UIElementSnapshot],
        l: int,
        t: int,
        b: int,
        anchor_btn: Optional[UIElementSnapshot] = None,
    ) -> Tuple[List[str], Optional[UIElementSnapshot]]:
        """Extract clean 'Phân loại' tag names from an open Zalo popover snapshot list."""
        tag_hdr = next((s for s in snaps if _norm_vi(_strip_pua(s.name)) == "theo thẻ phân loại"), None)
        mgr_item = next(
            (s for s in snaps if any(k in _norm_vi(_strip_pua(s.name)) for k in ("quản lý thẻ phân loại", "manage labels"))),
            None,
        )

        if tag_hdr is not None:
            y_min = tag_hdr.rect[3] - 2
            x_min = tag_hdr.rect[0] - int(90 * self._dpi)
            x_max = tag_hdr.rect[2] + int(220 * self._dpi)
        elif mgr_item is not None:
            y_min = max(t + int(60 * self._dpi), mgr_item.rect[1] - int(560 * self._dpi))
            x_min = mgr_item.rect[0] - int(90 * self._dpi)
            x_max = mgr_item.rect[2] + int(120 * self._dpi)
        else:
            y_min = anchor_btn.rect[3] + 6 if anchor_btn is not None else t + int(130 * self._dpi)
            if anchor_btn is not None:
                x_min = max(l + int(40 * self._dpi), anchor_btn.rect[0] - int(180 * self._dpi))
                x_max = anchor_btn.rect[2] + int(220 * self._dpi)
            else:
                x_min = l + int(60 * self._dpi)
                x_max = l + int(440 * self._dpi)

        y_max = mgr_item.rect[1] + 2 if mgr_item is not None else min(b - int(60 * self._dpi), y_min + int(460 * self._dpi))

        # Sort top-to-bottom by Y coordinate so scanned labels preserve exact Zalo display order
        ordered_snaps = sorted(snaps, key=lambda s: (s.rect[1], s.rect[0]))
        labels: List[str] = []
        seen = set()
        for s in ordered_snaps:
            if s is tag_hdr or s is mgr_item:
                continue
            cx, cy = s.center
            if not (x_min <= cx <= x_max and y_min <= cy <= y_max):
                continue
            clean = _strip_pua(s.name)
            if not _is_meaningful_label(clean):
                continue
            low = _norm_vi(clean)
            if low in self.NON_LABEL_NAMES or any(sub in low for sub in self.NON_LABEL_SUBSTRINGS) or low in seen:
                continue
            if s.control_type in ("MenuItemControl", "TextControl", "ButtonControl", "ListItemControl", "GroupControl"):
                seen.add(low)
                labels.append(clean)
        return labels, mgr_item

    def scan_existing_labels(self) -> List[str]:
        """Read ALL existing 'Phân loại' tags from the user's open Zalo PC app (works in full & compact small windows!)."""
        l, t, r, b = self.ensure_zalo_ready()
        self._clear_modals()

        # In compact 1-pane mode, 'Phân loại' sits near the right edge of the window (up to r), not just l+500*dpi!
        sb_right = self._sidebar_pane_right(l, r)
        filter_region = (l, t + int(60 * self._dpi), max(sb_right, min(r, l + int(500 * self._dpi))), t + int(220 * self._dpi))
        lbl_btn = self._find_best_control(
            ("phân loại", "labels", "classify"),
            region=filter_region,
            max_nodes=850,
            skip_aids=self.SKIP_BLOAT_AIDS,
        )
        if lbl_btn is None:
            # Switch to Messages tab (Alt+1) so filter bar becomes visible
            self._send_zalo_hotkey(VK_MENU, VK_1)
            self._sleep(0.30)
            lbl_btn = self._find_best_control(
                ("phân loại", "labels", "classify"),
                region=filter_region,
                max_nodes=850,
                skip_aids=self.SKIP_BLOAT_AIDS,
            )

        popup_region = (l + int(40 * self._dpi), t + int(100 * self._dpi), max(sb_right, min(r, l + int(500 * self._dpi))), b - int(20 * self._dpi))

        def _scan_filter_popover() -> List[UIElementSnapshot]:
            if self._win_ctrl is not None:
                ps = self._scan_popovers(max_nodes=2200, max_depth=26, region=popup_region)
                if any(
                    any(k in _norm_vi(_strip_pua(s.name)) for k in ("theo thẻ phân loại", "quản lý thẻ phân loại", "manage labels"))
                    for s in ps
                    if s.name
                ):
                    return ps
            return self._scan_ui(max_nodes=1100, region=popup_region)

        def _filter_popup_opened(snaps_list: List[UIElementSnapshot]) -> bool:
            return any(
                any(k in _norm_vi(_strip_pua(s.name)) for k in ("theo thẻ phân loại", "quản lý thẻ phân loại", "manage labels"))
                for s in snaps_list
                if s.name
            )

        # Open sidebar 'Phân loại ∨' filter dropdown: prefer zero-occlusion UIA DoDefaultAction in compact/bg mode!
        cal = self._rel_to_abs("filter_label_btn")
        target_pt = lbl_btn.center if lbl_btn is not None else (cal if cal else (l + int(295 * self._dpi), t + int(102 * self._dpi)))

        snaps: List[UIElementSnapshot] = []
        if lbl_btn is not None and self._use_bg_win32() and lbl_btn.control is not None:
            if self._invoke_uia_control(lbl_btn.control, allow_legacy_default=True):
                self._sleep(0.35)
                snaps = _scan_filter_popover()

        if not _filter_popup_opened(snaps):
            if self._is_compact_layout():
                self._ensure_compact_sidebar_visible()
            if lbl_btn is not None:
                self._click_snapshot(lbl_btn)
            else:
                self._click_point(*target_pt)
            self._sleep(0.35)
            snaps = _scan_filter_popover()

        if not _filter_popup_opened(snaps) and self._use_bg_win32():
            bg_click_at(self._hwnd, *target_pt, button="left", activate=False)
            self._sleep(0.38)
            snaps = _scan_filter_popover()
        if not _filter_popup_opened(snaps) and self._use_bg_win32():
            bg_click_at(self._hwnd, *target_pt, button="left", activate=True)
            self._sleep(0.38)
            snaps = _scan_filter_popover()

        labels, mgr_item = self._extract_labels_from_popover_snaps(snaps, l, t, b, anchor_btn=lbl_btn)
        seen = {_norm_vi(x) for x in labels}

        # Also inspect "Quản lý thẻ phân loại" modal so scrolled/overflow tags are NEVER missed!
        if mgr_item is not None:
            opened_mgr = False
            if self._use_bg_win32() and mgr_item.control is not None:
                opened_mgr = self._invoke_uia_control(mgr_item.control, allow_legacy_default=True)
            if not opened_mgr:
                self._click_popover_item(mgr_item)
            self._sleep(0.45)
            modal_snaps = (
                self._scan_modal(max_nodes=1400, max_depth=26)
                or (self._scan_popovers(max_nodes=2200, max_depth=26, region=self._modal_region()) if self._win_ctrl is not None else [])
                or self._scan_ui(max_nodes=1200, region=self._modal_region())
            )
            list_hdr = next((s for s in modal_snaps if "danh sách thẻ phân loại" in _norm_vi(_strip_pua(s.name))), None)
            if list_hdr is None and opened_mgr:
                self._click_popover_item(mgr_item)
                self._sleep(0.45)
                modal_snaps = (
                    self._scan_modal(max_nodes=1400, max_depth=26)
                    or (self._scan_popovers(max_nodes=2200, max_depth=26, region=self._modal_region()) if self._win_ctrl is not None else [])
                    or self._scan_ui(max_nodes=1200, region=self._modal_region())
                )
                list_hdr = next((s for s in modal_snaps if "danh sách thẻ phân loại" in _norm_vi(_strip_pua(s.name))), None)
            if list_hdr is not None:
                m_ymin = list_hdr.rect[3] - 2
                add_btn = next((s for s in modal_snaps if "thêm phân loại" in _norm_vi(_strip_pua(s.name))), None)
                m_ymax = add_btn.rect[1] if add_btn is not None else self._modal_region()[3]
                for s in modal_snaps:
                    if not (m_ymin <= s.center[1] <= m_ymax):
                        continue
                    clean = _strip_pua(s.name)
                    if not _is_meaningful_label(clean):
                        continue
                    low = _norm_vi(clean)
                    if (
                        low in self.NON_LABEL_NAMES
                        or any(sub in low for sub in self.NON_LABEL_SUBSTRINGS)
                        or low in seen
                        or low.isdigit()
                        or "hội thoại" in low
                        or "quản lý" in low
                    ):
                        continue
                    if s.control_type in ("TextControl", "ListItemControl", "GroupControl"):
                        seen.add(low)
                        labels.append(clean)
            self._press_zalo_key(VK_ESCAPE)
            self._sleep(0.14)

        self._press_zalo_key(VK_ESCAPE)
        self._sleep(0.12)

        # Fallback Strategy B: If sidebar filter yielded 0 labels, try active chat #header tag icon popover!
        if not labels and self._win_ctrl is not None:
            chat_left = self._chat_pane_left(l, r)
            header_region = (chat_left, t + int(16 * self._dpi), r - int(60 * self._dpi), t + int(145 * self._dpi))
            hdr_btn, hdr_pt = self._find_header_label_target(header_region, "", known_labels=None)
            if hdr_btn is not None:
                self._click_snapshot(hdr_btn)
                self._sleep(0.35)
                if not self._is_label_popover_open() and self._use_bg_win32():
                    bg_click_at(self._hwnd, *hdr_btn.center, button="left", activate=True)
                    self._sleep(0.35)
            elif hdr_pt is not None:
                self._click_point(*hdr_pt)
                self._sleep(0.35)
            if self._is_label_popover_open():
                hdr_pop = self._scan_popovers(max_nodes=2200, max_depth=26)
                extra_lbls, _ = self._extract_labels_from_popover_snaps(hdr_pop, l, t, b)
                for lb in extra_lbls:
                    low = _norm_vi(lb)
                    if low not in seen:
                        seen.add(low)
                        labels.append(lb)
                self._press_zalo_key(VK_ESCAPE)
                self._sleep(0.12)

        return labels

    # ------------------------------------------------------------------
    # Step 1: Open Add Friend & Lookup Phone Number (NEVER uses Ctrl+F!)
    # ------------------------------------------------------------------
    def _close_in_chat_search(self) -> None:
        """Close the right-hand 'Tìm kiếm trong trò chuyện' panel if it is open so it never steals focus."""
        try:
            l, t, r, b = self._window_rect()
        except Exception:
            return
        right_top = (max(l, r - int(440 * self._dpi)), t, r, t + int(125 * self._dpi))
        snaps = self._scan_ui(max_nodes=350, max_depth=18, region=right_top)
        hdr = next((s for s in snaps if "tìm kiếm trong trò chuyện" in _norm_vi(_strip_pua(s.name))), None)
        if hdr is None:
            return
        close_btn = next(
            (
                s for s in snaps
                if any(g in (s.name or "") for g in self.CLOSE_PREVIEW_GLYPHS)
                and abs(s.center[1] - hdr.center[1]) <= int(24 * self._dpi)
                and s.rect[0] >= hdr.rect[2] - int(10 * self._dpi)
            ),
            None,
        )
        if close_btn is not None:
            self._click_snapshot(close_btn)
        else:
            self._click_point(r - int(22 * self._dpi), hdr.center[1])
        self._sleep(0.2)

    def _open_add_friend_modal(self) -> None:
        l, t, r, b = self._window_rect()
        self._clear_modals()
        self._sleep(0.18)
        self._close_in_chat_search()

        # Locate '+👤' Add Friend button across FULL top bar (in compact/small windows it shifts right to x~r-70!)
        # NEVER press Ctrl+F because Ctrl+F inside chat opens 'Tìm kiếm trong trò chuyện'!
        search_box = self._find_by_automation_id("contact-search-input", max_depth=26)
        add_target_snap: Optional[UIElementSnapshot] = None
        if self._win_ctrl is not None:
            cand_add = self._find_by_automation_id("btn_Main_AddFrd", max_depth=26)
            if cand_add is not None and cand_add.automation_id == "btn_Main_AddFrd":
                add_target_snap = cand_add
        add_target_pt: Optional[Tuple[int, int]] = None

        if search_box is not None:
            btn_reg = (
                search_box.rect[2] - int(4 * self._dpi),
                max(t, search_box.rect[1] - int(18 * self._dpi)),
                min(r, search_box.rect[2] + int(115 * self._dpi)),
                search_box.rect[3] + int(18 * self._dpi),
            )
            if add_target_snap is None:
                add_target_snap = self._find_best_control(
                    (self.ADD_FRIEND_GLYPH, "thêm bạn", "add friend"),
                    region=btn_reg,
                    max_nodes=350,
                )
            add_target_pt = (min(r - int(12 * self._dpi), search_box.rect[2] + int(24 * self._dpi)), search_box.center[1])

        if add_target_snap is None:
            top_bar = (l, t, r, t + int(165 * self._dpi))
            add_target_snap = self._find_best_control(
                (self.ADD_FRIEND_GLYPH, "thêm bạn", "thêm bạn bằng số điện thoại", "add friend"),
                region=top_bar,
                max_nodes=650,
            )

        # Tier 1 (GOLD STANDARD for compact 1-pane Zalo where chatViewContainer overlays sidebarNav):
        # UIA LegacyIAccessible.DoDefaultAction fires DOM click directly EVEN WHILE chatViewContainer covers sidebar!
        compact_mode = self._is_compact_layout()
        if compact_mode and self._use_bg_win32() and add_target_snap is not None and add_target_snap.control is not None:
            if self._invoke_uia_control(add_target_snap.control, allow_legacy_default=True):
                if self._wait_until(self._is_add_friend_modal_open, 0.70, 0.10):
                    return

        # Tier 2: In compact 1-pane mode, uncover sidebarNav via Back (\uec06) so coordinate click hits '+👤' cleanly!
        if compact_mode:
            if self._ensure_compact_sidebar_visible():
                if add_target_snap is None:
                    top_bar = (l, t, r, t + int(165 * self._dpi))
                    add_target_snap = self._find_best_control(
                        (self.ADD_FRIEND_GLYPH, "thêm bạn", "add friend"),
                        region=top_bar,
                        max_nodes=650,
                    )

        # Tier 3: Direct click on located '+👤' control (or right beside #contact-search-input)
        if add_target_snap is not None:
            self._click_snapshot(add_target_snap)
            if self._wait_until(self._is_add_friend_modal_open, 0.75, 0.12):
                return
            # Fallback to direct UIA LegacyIAccessible.DoDefaultAction if wide-mode click didn't open modal
            if not compact_mode and self._use_bg_win32() and add_target_snap.control is not None:
                if self._invoke_uia_control(add_target_snap.control, allow_legacy_default=True):
                    if self._wait_until(self._is_add_friend_modal_open, 0.70, 0.10):
                        return
        elif add_target_pt is not None:
            self._click_point(*add_target_pt)
            if self._wait_until(self._is_add_friend_modal_open, 0.75, 0.12):
                return

        # Tier 4: Calibrated or standard relative offset (top-left search bar +👤 icon)
        cal = self._rel_to_abs("add_friend_btn")
        fallback_pt = cal if cal else (
            add_target_pt if add_target_pt is not None else (l + int(312 * self._dpi), t + int(56 * self._dpi))
        )
        self._click_point(*fallback_pt)
        if self._wait_until(self._is_add_friend_modal_open, 0.70, 0.12):
            return

        # Tier 5 (silent retry in background_mode — NEVER calls SetForegroundWindow / never pops Zalo on screen!)
        if self._use_bg_win32():
            pt_to_click = add_target_snap.center if add_target_snap is not None else fallback_pt
            bg_click_at(self._hwnd, *pt_to_click)
            if self._wait_until(self._is_add_friend_modal_open, 0.70, 0.12):
                return

        # Tier 6: Alt+2 (Contacts) -> "Thêm bạn bằng số điện thoại"
        self._send_zalo_hotkey(VK_MENU, VK_2)
        self._sleep(0.45)
        alt_btn = self._find_best_control(("thêm bạn bằng số điện thoại",), max_nodes=700)
        if alt_btn:
            if self._use_bg_win32() and alt_btn.control is not None:
                self._invoke_uia_control(alt_btn.control, allow_legacy_default=True)
            else:
                self._click_snapshot(alt_btn)
            if self._wait_until(self._is_add_friend_modal_open, 0.75, 0.12):
                return

        if not self._is_add_friend_modal_open():
            # Restore Messages tab (Alt+1) before raising so Zalo is never left stranded on Contacts tab!
            self._send_zalo_hotkey(VK_MENU, VK_1)
            self._sleep(0.18)
            raise ZaloError("Không mở được cửa sổ 'Thêm bạn' trên Zalo. Hãy dùng nút 'Hiệu chỉnh UI Zalo'.")

    def _modal_region(self) -> Tuple[int, int, int, int]:
        l, t, r, b = self._window_rect()
        cx, cy = (l + r) // 2, (t + b) // 2
        hw, hh = int(280 * self._dpi), int(340 * self._dpi)
        return (max(l, cx - hw), max(t, cy - hh), min(r, cx + hw), min(b, cy + hh))

    def _is_add_friend_modal_open(self) -> bool:
        snaps = self._scan_modal(max_nodes=800, max_depth=24)
        if not snaps:
            return False
        texts = [_norm_vi(_strip_pua(s.name)) for s in snaps if s.name]
        # Never confuse the Profile Card ('Thông tin tài khoản') with the 'Thêm bạn' search modal
        if any("thông tin tài khoản" in x for x in texts):
            return False
        has_add_title = any("thêm bạn" in x or "add friend" in x for x in texts)
        has_phone_or_search = (
            any("số điện thoại" in x or "tìm kiếm" in x or "search" in x for x in texts)
            or any(s.control_type == "EditControl" for s in snaps)
        )
        return has_add_title and has_phone_or_search

    def _is_profile_card_snaps(self, snaps: List[UIElementSnapshot]) -> bool:
        """Return True ONLY when snaps represent Zalo's 'Thông tin tài khoản' Profile Card (not 'Thêm bạn')."""
        if not snaps:
            return False
        norm_texts = [_norm_vi(_strip_pua(s.name)) for s in snaps if s.name]
        if any(
            k in t
            for t in norm_texts
            for k in ("đặt tên gợi nhớ", "một cái tên dễ nhớ", "hiển thị riêng với bạn")
        ):
            return False
        has_profile_hdr = any(
            t in ("thông tin tài khoản", "profile", "thông tin cá nhân")
            or "thông tin tài khoản" in t
            for t in norm_texts
        )
        has_add_friend_form = (
            any(t in ("thêm bạn", "add friend") for t in norm_texts)
            and any(s.control_type == "EditControl" for s in snaps)
            and not has_profile_hdr
        )
        return has_profile_hdr and not has_add_friend_form

    @staticmethod
    def _classify_lookup_limit_kind(text: str) -> str:
        """Distinguish Zalo's hourly phone-search limit vs daily phone-search limit."""
        low = (text or "").lower()
        if any(
            k in low
            for k in (
                "1 giờ",
                "một giờ",
                "trong giờ",
                "giờ này",
                "1 hour",
                "an hour",
                "per hour",
                "hourly",
            )
        ):
            return "hourly_search"
        if any(
            k in low
            for k in (
                "trong ngày",
                "hôm nay",
                "ngày mai",
                "0:00",
                "00:00",
                "24 giờ",
                "24h",
                "hết số lần kiểm tra số điện thoại",
                "per day",
                "today",
                "daily",
            )
        ):
            return "daily_search"
        return "hourly_search"

    def lookup_phone(self, phone: str) -> LookupResult:
        """Open Add Friend modal, search phone number, and strictly inspect Profile Card + floating toasts."""
        self.ensure_zalo_ready()
        self._open_add_friend_modal()

        # Find phone Edit control strictly inside zl-modal
        modal_snaps = self._scan_modal(max_nodes=900, max_depth=24)
        phone_edit = (
            self._find_in_snaps(
                modal_snaps,
                ("số điện thoại", "nhập số điện thoại"),
                control_types=("EditControl",),
                exact_first=False,
            )
            or self._find_in_snaps(
                modal_snaps,
                ("",),
                control_types=("EditControl",),
                exact_first=False,
            )
        )
        l, t, r, b = self._window_rect()
        fallback_input_pt = (
            (l + r) // 2,
            max(t + int(95 * self._dpi), (t + b) // 2 - min(int(110 * self._dpi), max(40, (b - t) // 4))),
        )
        self._fill_input_text(phone_edit, phone, fallback_pt=fallback_input_pt)
        self._sleep(0.14)

        search_btn = self._find_exact_in_snaps(
            modal_snaps,
            ("tìm kiếm", "search"),
            control_types=("ButtonControl", "TextControl"),
        )
        if search_btn is not None:
            self._click_snapshot(search_btn)
        else:
            self._press_zalo_key(VK_RETURN)

        # Poll up to 5.5s (fast 0.18s cadence): inspect BOTH zl-modal AND floating ZToastManagerHolder toasts!
        # (Zalo renders 'Số điện thoại chưa đăng ký...' & hourly/daily search limits as floating toasts OUTSIDE zl-modal!)
        deadline = time.monotonic() + 5.5
        while time.monotonic() < deadline:
            self._sleep(0.18)
            cur_snaps = self._scan_modal(max_nodes=1200, max_depth=26)
            modal_texts = [s.name for s in cur_snaps if s.name]
            try:
                toast_texts = self._collect_texts(max_nodes=450, skip_aids=self.SKIP_BLOAT_AIDS)
            except Exception:
                toast_texts = []
            combined_joined = " | ".join(modal_texts + toast_texts).lower()

            for marker in self.LOOKUP_LIMIT_MARKERS:
                if marker in combined_joined:
                    limit_kind = self._classify_lookup_limit_kind(combined_joined)
                    self._clear_modals()
                    self._clear_modals()
                    if limit_kind == "daily_search":
                        raise ZaloRateLimitError(
                            "Zalo thông báo đã đạt giới hạn tìm kiếm SĐT trong ngày (reset lúc 00:00 ngày sau)!",
                            limit_kind="daily_search",
                        )
                    raise ZaloRateLimitError(
                        "Zalo thông báo đã đạt giới hạn tìm kiếm SĐT trong 1 giờ!",
                        limit_kind="hourly_search",
                    )

            for marker in self.NOT_FOUND_MARKERS:
                if marker in combined_joined:
                    self._clear_modals()
                    self._clear_modals()
                    return LookupResult(found=False, reason="SĐT chưa đăng ký Zalo hoặc chặn tìm kiếm")

            # STRICT check: MUST be on 'Thông tin tài khoản' Profile Card inside zl-modal with an EXACT 'Nhắn tin' button!
            # Never match 'Thêm bạn' recent searches or background chat window text!
            if self._is_profile_card_snaps(cur_snaps):
                msg_btn = self._find_exact_in_snaps(cur_snaps, ("nhắn tin", "chat"))
                if msg_btn is not None:
                    modal_joined = " | ".join(modal_texts).lower()
                    has_add = self._find_exact_in_snaps(cur_snaps, ("kết bạn", "gửi kết bạn", "add friend")) is not None
                    has_call = self._find_exact_in_snaps(cur_snaps, ("gọi điện", "call")) is not None
                    has_accept = self._find_exact_in_snaps(cur_snaps, ("đồng ý", "chấp nhận")) is not None
                    pending = any(
                        k in modal_joined
                        for k in ("thu hồi lời mời", "hủy kết bạn", "đã gửi yêu cầu", "đã gửi lời mời")
                    )
                    is_friend = has_call and not has_add and not has_accept and not pending

                    name_snap = self._find_profile_name_snapshot(cur_snaps)
                    display_name = (
                        _strip_pua(name_snap.name)
                        if name_snap is not None
                        else self._extract_profile_display_name(modal_texts)
                    )
                    profile_gender = self._extract_profile_gender(cur_snaps, modal_texts)

                    return LookupResult(
                        found=True,
                        display_name=display_name,
                        gender=profile_gender,
                        is_friend=is_friend,
                        request_pending=pending,
                        incoming_request=has_accept,
                        reason="Tìm thấy tài khoản Zalo",
                    )

        self._clear_modals()
        self._clear_modals()
        return LookupResult(found=False, reason="Không tìm thấy SĐT trên Zalo (hết thời gian chờ)")

    def _has_not_found_toast(self) -> bool:
        """Return True if a previous 'SĐT chưa đăng ký / không tìm thấy' floating toast is still on screen."""
        try:
            texts = self._collect_texts(max_nodes=320, skip_aids=self.SKIP_BLOAT_AIDS)
        except Exception:
            return False
        joined = " | ".join(texts).lower()
        return any(mk in joined for mk in self.NOT_FOUND_MARKERS)

    def _return_from_profile_to_add_friend(self, profile_snaps: List[UIElementSnapshot]) -> bool:
        """Click the Back arrow ('←') in 'Thông tin tài khoản' to jump straight back to 'Thêm bạn' in ~0.15s."""
        back_snap = self._find_in_snaps(
            profile_snaps,
            ("quay lại", "back") + self.MODAL_BACK_GLYPHS,
            exact_first=True,
        )
        if back_snap is None:
            # Geometric locate: Back button sits immediately to the left of 'Thông tin tài khoản' header text
            hdr = self._find_in_snaps(profile_snaps, ("thông tin tài khoản", "profile"))
            if hdr is not None:
                tol_y = int(22 * self._dpi)
                left_cands = [
                    s for s in profile_snaps
                    if s is not hdr
                    and abs(s.center[1] - hdr.center[1]) <= tol_y
                    and s.rect[2] <= hdr.rect[0] + int(8 * self._dpi)
                    and 8 <= s.width <= int(54 * self._dpi)
                    and 8 <= s.height <= int(54 * self._dpi)
                ]
                if left_cands:
                    left_cands.sort(key=lambda s: abs(s.rect[2] - hdr.rect[0]))
                    back_snap = left_cands[0]

        if back_snap is not None:
            self._click_snapshot(back_snap)
            if self._wait_until(self._is_add_friend_modal_open, 0.55, 0.08):
                return True
        return False

    def lookup_phone_fast(self, phone: str, keep_modal_open: bool = True) -> LookupResult:
        """High-speed Zalo phone existence check keeping 'Thêm bạn' modal open across consecutive lookups.

        Safety invariants:
        - Never misreads a previous phone's fading NOT_FOUND toast (waits for toast clear before clicking Search).
        - Never misreads a previous phone's Profile Card (guarantees 'Thêm bạn' modal is active before searching).
        - Immediately detects Zalo hourly/daily search limits (raising ZaloRateLimitError with exact limit_kind).
        - Captures real Zalo display_name + gender ('Nam'/'Nữ') + is_friend on every found account.
        """
        self.ensure_zalo_ready()
        self._check_abort()

        # Reuse already-open 'Thêm bạn' modal to eliminate ~1.2s modal-reopen overhead per phone!
        if not self._is_add_friend_modal_open():
            self._open_add_friend_modal()

        modal_snaps = self._scan_modal(max_nodes=700, max_depth=24)
        phone_edit = (
            self._find_in_snaps(
                modal_snaps,
                ("số điện thoại", "nhập số điện thoại"),
                control_types=("EditControl",),
                exact_first=False,
            )
            or self._find_in_snaps(
                modal_snaps,
                ("",),
                control_types=("EditControl",),
                exact_first=False,
            )
        )
        l, t, r, b = self._window_rect()
        fallback_input_pt = (
            (l + r) // 2,
            max(t + int(95 * self._dpi), (t + b) // 2 - min(int(110 * self._dpi), max(40, (b - t) // 4))),
        )
        self._fill_input_text(phone_edit, phone, fallback_pt=fallback_input_pt, fast=True)

        # Overlap typing with previous NOT_FOUND toast fade-out so Phone #2 never trips on Phone #1's stale toast!
        if self._last_lookup_had_not_found_toast:
            self._wait_until(lambda: not self._has_not_found_toast(), 2.8, 0.10)
            self._last_lookup_had_not_found_toast = False

        search_btn = self._find_exact_in_snaps(
            modal_snaps,
            ("tìm kiếm", "search"),
            control_types=("ButtonControl", "TextControl"),
        )
        if search_btn is not None:
            self._click_snapshot(search_btn)
        else:
            self._press_zalo_key(VK_RETURN)

        # Ultra-responsive 0.10s polling up to 4.5s
        deadline = time.monotonic() + 4.5
        while time.monotonic() < deadline:
            self._sleep(0.10)
            cur_snaps = self._scan_modal(max_nodes=900, max_depth=26)
            modal_texts = [s.name for s in cur_snaps if s.name]
            try:
                toast_texts = self._collect_texts(max_nodes=350, skip_aids=self.SKIP_BLOAT_AIDS)
            except Exception:
                toast_texts = []
            combined_joined = " | ".join(modal_texts + toast_texts).lower()

            # Priority 1: Hourly/daily phone-search limit
            for marker in self.LOOKUP_LIMIT_MARKERS:
                if marker in combined_joined:
                    limit_kind = self._classify_lookup_limit_kind(combined_joined)
                    self._last_lookup_had_not_found_toast = False
                    self._clear_modals()
                    self._clear_modals()
                    if limit_kind == "daily_search":
                        raise ZaloRateLimitError(
                            "Zalo thông báo đã đạt giới hạn tìm kiếm SĐT trong ngày (reset lúc 00:00 ngày sau)!",
                            limit_kind="daily_search",
                        )
                    raise ZaloRateLimitError(
                        "Zalo thông báo đã đạt giới hạn tìm kiếm SĐT trong 1 giờ!",
                        limit_kind="hourly_search",
                    )

            # Priority 2: Confirmed Profile Card ('Thông tin tài khoản' + exact 'Nhắn tin')
            if self._is_profile_card_snaps(cur_snaps):
                msg_btn = self._find_exact_in_snaps(cur_snaps, ("nhắn tin", "chat"))
                if msg_btn is not None:
                    modal_joined = " | ".join(modal_texts).lower()
                    has_add = self._find_exact_in_snaps(cur_snaps, ("kết bạn", "gửi kết bạn", "add friend")) is not None
                    has_call = self._find_exact_in_snaps(cur_snaps, ("gọi điện", "call")) is not None
                    has_accept = self._find_exact_in_snaps(cur_snaps, ("đồng ý", "chấp nhận")) is not None
                    pending = any(
                        k in modal_joined
                        for k in ("thu hồi lời mời", "hủy kết bạn", "đã gửi yêu cầu", "đã gửi lời mời")
                    )
                    is_friend = has_call and not has_add and not has_accept and not pending

                    name_snap = self._find_profile_name_snapshot(cur_snaps)
                    display_name = (
                        _strip_pua(name_snap.name)
                        if name_snap is not None
                        else self._extract_profile_display_name(modal_texts)
                    )
                    profile_gender = self._extract_profile_gender(cur_snaps, modal_texts)
                    self._last_lookup_had_not_found_toast = False

                    if keep_modal_open:
                        if not self._return_from_profile_to_add_friend(cur_snaps):
                            self._clear_modals()
                    else:
                        self._clear_modals()

                    return LookupResult(
                        found=True,
                        display_name=display_name,
                        gender=profile_gender,
                        is_friend=is_friend,
                        request_pending=pending,
                        incoming_request=has_accept,
                        reason="Tìm thấy tài khoản Zalo",
                    )

            # Priority 3: Not registered / privacy search blocked
            for marker in self.NOT_FOUND_MARKERS:
                if marker in combined_joined:
                    self._last_lookup_had_not_found_toast = True
                    if not keep_modal_open:
                        self._clear_modals()
                        self._clear_modals()
                    return LookupResult(found=False, reason="SĐT chưa đăng ký Zalo hoặc chặn tìm kiếm")

        self._last_lookup_had_not_found_toast = False
        self._clear_modals()
        self._clear_modals()
        return LookupResult(found=False, reason="Không tìm thấy SĐT trên Zalo (hết thời gian chờ)")

    def _extract_profile_gender(
        self,
        modal_snaps: List[UIElementSnapshot],
        modal_texts: List[str],
    ) -> str:
        """Read customer's real Zalo gender ('Nam' or 'Nữ') from the open 'Thông tin tài khoản' Profile Modal."""
        def _parse_gender_val(txt: str) -> str:
            low = _norm_vi(_strip_pua(txt))
            if low in ("nam", "male", "giới tính: nam", "giới tính nam", "gender: male"):
                return "Nam"
            if low in ("nữ", "nu", "female", "giới tính: nữ", "giới tính nữ", "gender: female"):
                return "Nữ"
            return ""

        # 1) Combined single text node (e.g. 'Giới tính: Nam' / 'Giới tính: Nữ')
        for s in modal_snaps:
            g = _parse_gender_val(s.name)
            if g and ("giới tính" in _norm_vi(_strip_pua(s.name)) or "gender" in _norm_vi(_strip_pua(s.name))):
                return g

        # 2) Exact row geometry: label 'Giới tính' + value 'Nam'/'Nữ' on the same row to the right (or directly below)
        lbl_snap = next(
            (s for s in modal_snaps if _norm_vi(_strip_pua(s.name)) in ("giới tính", "giới tính:", "gender", "gender:")),
            None,
        )
        if lbl_snap is not None:
            row_tol = int(24 * self._dpi)
            for s in modal_snaps:
                if s is lbl_snap:
                    continue
                g = _parse_gender_val(s.name)
                if not g:
                    continue
                if abs(s.center[1] - lbl_snap.center[1]) <= row_tol and s.center[0] >= lbl_snap.rect[0]:
                    return g
                if 0 <= (s.center[1] - lbl_snap.center[1]) <= int(36 * self._dpi):
                    return g

        # 3) Sequential text fallback in modal_texts ('Giới tính' followed immediately by 'Nam' / 'Nữ')
        cleaned_texts = [_norm_vi(_strip_pua(t)) for t in modal_texts if _strip_pua(t)]
        for i, txt in enumerate(cleaned_texts):
            if txt in ("giới tính", "giới tính:", "gender", "gender:") and i + 1 < len(cleaned_texts):
                g = _parse_gender_val(cleaned_texts[i + 1])
                if g:
                    return g
        return ""

    def _is_valid_profile_display_name(self, text: str) -> bool:
        clean = _strip_pua(text)
        if not clean:
            return False
        low = _norm_vi(clean)
        if low in self.PROFILE_CHROME_TEXTS:
            return False
        if any(
            marker in low
            for marker in (
                "nhóm chung",
                "chặn tin nhắn",
                "xóa khỏi danh sách",
                "chia sẻ danh thiếp",
                "thông tin tài khoản",
                "thông tin cá nhân",
                "yêu cầu kết bạn",
                "gửi tin nhắn",
                "chỉnh sửa",
                "nhập @",
                "danh sách bạn bè",
                "lời mời kết bạn",
                "số điện thoại",
                "đặt tên gợi nhớ",
                "hiển thị riêng",
            )
        ):
            return False
        digits_only = "".join(ch for ch in clean if ch.isdigit())
        compact = clean.replace(" ", "").replace("+", "").replace("-", "").replace(".", "")
        if len(digits_only) >= 8 and len(digits_only) >= len(compact):
            return False
        if "tháng" in low and any(ch.isdigit() for ch in low):
            return False
        return 2 <= len(clean) <= 50 and any(ch.isalpha() for ch in clean)

    @staticmethod
    def _is_avatar_monogram(text: str) -> bool:
        """Detect Zalo's 2-char default circular avatar initials (e.g. 'L0', 'V0', 'A0', 'N0', 'DV', 'TC', 'NA', 'TH')."""
        clean = _strip_pua(text)
        if not clean or len(clean) > 2 or " " in clean:
            return False
        if any(ch.isdigit() for ch in clean):
            return True
        return bool(re.fullmatch(r"[A-ZĐÀ-Ỹ][A-Z0-9ĐÀ-Ỹ]", clean))

    def _is_avatar_circle_snap(self, snap: UIElementSnapshot) -> bool:
        clean = _strip_pua(snap.name)
        if not clean or len(clean) > 2:
            return False
        if self._is_avatar_monogram(clean):
            return True
        return bool(
            snap.width >= int(40 * self._dpi)
            and snap.height >= int(40 * self._dpi)
            and snap.width <= int(88 * self._dpi)
            and snap.height <= int(88 * self._dpi)
            and abs(snap.width - snap.height) <= int(10 * self._dpi)
        )

    def _find_profile_name_snapshot(self, modal_snaps: List[UIElementSnapshot]) -> Optional[UIElementSnapshot]:
        """Locate the narrowest UIElementSnapshot displaying the user's real name inside Profile Modal (zl-modal).

        Never picks a 2-char default avatar monogram ('L0', 'V0', 'A0', 'DV', 'TH') over the real display name!
        """
        if not modal_snaps:
            return None
        title_hdr = self._find_in_snaps(modal_snaps, ("thông tin tài khoản",))
        action_btn = self._find_in_snaps(modal_snaps, ("nhắn tin", "kết bạn", "gọi điện"))

        y_min = title_hdr.rect[3] if title_hdr is not None else 0
        y_max = action_btn.rect[1] if action_btn is not None else 10**9

        # Candidates geometrically between 'Thông tin tài khoản' header and 'Nhắn tin'/'Kết bạn' action buttons
        band_cands: List[UIElementSnapshot] = []
        for s in modal_snaps:
            if not s.name or not self._is_valid_profile_display_name(s.name):
                continue
            cy = s.center[1]
            if y_min < cy < y_max:
                band_cands.append(s)

        non_mono_band = [s for s in band_cands if not self._is_avatar_circle_snap(s)]
        if non_mono_band:
            non_mono_band.sort(
                key=lambda s: (
                    0 if s.control_type == "TextControl" else 1,
                    0 if (0 < s.height <= int(48 * self._dpi)) else 1,
                    s.width,
                    s.height,
                )
            )
            return non_mono_band[0]

        # Check full modal_snaps for a real non-monogram name before ever falling back to a 2-char avatar circle!
        fallback_cands = [s for s in modal_snaps if s.name and self._is_valid_profile_display_name(s.name)]
        non_mono_fb = [s for s in fallback_cands if not self._is_avatar_circle_snap(s)]
        if non_mono_fb:
            non_mono_fb.sort(
                key=lambda s: (
                    0 if s.control_type == "TextControl" else 1,
                    s.width,
                    s.height,
                )
            )
            return non_mono_fb[0]

        # Never return a synthetic avatar monogram ('L0', 'A0', 'N0', 'V0', 'DV') as customer's display name!
        safe_remaining = [s for s in (band_cands or fallback_cands) if not self._is_avatar_monogram(s.name)]
        return safe_remaining[0] if safe_remaining else None

    def _extract_profile_display_name(self, texts: List[str]) -> str:
        """Extract the real Zalo user display name from Profile modal texts (ignoring 'Zalo', monograms, and UI chrome)."""
        for tx in texts:
            clean = _strip_pua(tx)
            if clean and self._is_valid_profile_display_name(clean) and not self._is_avatar_monogram(clean):
                return clean
        return ""

    # ------------------------------------------------------------------
    # Safety Guard: ABSOLUTE Group-Chat & System-Chat Blocker
    # ------------------------------------------------------------------
    def _check_snaps_for_group_or_system(self, snaps: List[UIElementSnapshot]) -> Optional[str]:
        """Return a Vietnamese block reason if snaps indicate a Zalo Group Chat, Community, Cloud, or OA.

        Carefully ignores 1-on-1 personal chat UI elements like 'group-media' (Ảnh/Video) and 'Tạo nhóm chat'.
        """
        for s in snaps:
            aid_low = (s.automation_id or "").lower()
            if aid_low in self.GROUP_CHAT_EXACT_AIDS:
                return f"Phát hiện nhóm chat Zalo ({s.automation_id})"
            clean = _strip_pua(s.name)
            if not clean:
                continue
            low = _norm_vi(clean)
            # Ignore 1-on-1 personal chat button tooltip ('Tạo nhóm chat' / 'Tạo nhóm với ...')
            if low.startswith("tạo nhóm"):
                continue
            if self.GROUP_CHAT_MEMBER_RE.search(low) or low in ("thành viên", "members", "member"):
                return f"Phát hiện nhóm chat Zalo ('{clean}') — tuyệt đối không gửi vào nhóm!"
            for mk in self.GROUP_CHAT_MARKERS:
                if mk in low:
                    return f"Phát hiện nhóm chat Zalo ('{clean}') — tuyệt đối không gửi vào nhóm!"
            for mk in self.SYSTEM_CHAT_MARKERS:
                if mk in low:
                    return f"Phát hiện hội thoại hệ thống/Cloud/OA ('{clean}') — tuyệt đối không gửi!"
        return None

    def _scan_active_chat_header(self) -> List[UIElementSnapshot]:
        """Scan Zalo's active chat header (#header) cleanly without touching sidebar or message bubbles."""
        hdr = self._find_by_automation_id("header", max_depth=26)
        if hdr is not None and hdr.control is not None and self._win_ctrl is not None:
            return [hdr] + self._scan_from_control(hdr.control, max_nodes=350, max_depth=16)
        try:
            l, t, r, _b = self._window_rect()
        except Exception:
            return []
        chat_left = self._chat_pane_left(l, r)
        header_reg = (chat_left, t, r, t + int(145 * self._dpi))
        return self._scan_ui(max_nodes=450, max_depth=18, region=header_reg)

    def _extract_active_chat_title(self, header_snaps: List[UIElementSnapshot]) -> str:
        """Extract the conversation title displayed in the active chat header."""
        skip_exact = {
            "người lạ",
            "phân loại",
            "tìm kiếm",
            "thông tin hội thoại",
            "thông tin nhóm",
            "thêm thành viên",
            "cuộc gọi thoại",
            "cuộc gọi video",
        }
        cands: List[UIElementSnapshot] = []
        for s in header_snaps:
            clean = _strip_pua(s.name)
            if not clean or len(clean) < 2 or len(clean) > 80:
                continue
            low = _norm_vi(clean)
            if low in skip_exact:
                continue
            if self.GROUP_CHAT_MEMBER_RE.search(low) or "nhóm chung" in low or "truy cập" in low or "hoạt động" in low:
                continue
            if any(mk in low for mk in self.GROUP_CHAT_MARKERS):
                continue
            if s.control_type in ("TextControl", "HeaderControl", "ButtonControl", "GroupControl"):
                cands.append(s)
        if not cands:
            return ""
        # Title sits topmost inside the chat header
        cands.sort(key=lambda s: (s.rect[1], 0 if s.control_type == "TextControl" else 1, s.rect[0]))
        return _strip_pua(cands[0].name)

    def _inspect_active_chat_safety(self) -> Tuple[bool, str, str]:
        """Verify active open chat is a personal 1-on-1 chat (NEVER a Group, Community, Cloud, or OA).

        Returns: (is_safe_personal_chat, block_reason, active_header_title)
        """
        header_snaps = self._scan_active_chat_header()
        title = self._extract_active_chat_title(header_snaps)

        block_reason = self._check_snaps_for_group_or_system(header_snaps)
        if block_reason:
            return False, block_reason, title

        # Also inspect the right-hand info panel (e.g. 'Thông tin nhóm', 'Thành viên nhóm', '4 thành viên') when live
        if self._win_ctrl is not None and not self._is_compact_layout():
            try:
                l, t, r, _b = self._window_rect()
                chat_left = self._chat_pane_left(l, r)
                right_panel = (max(chat_left, r - int(390 * self._dpi)), t, r, t + int(420 * self._dpi))
                rp_snaps = self._scan_ui(max_nodes=350, max_depth=16, region=right_panel)
                rp_block = self._check_snaps_for_group_or_system(rp_snaps)
                if rp_block:
                    return False, rp_block, title
            except Exception:
                pass

        return True, "", title

    # ------------------------------------------------------------------
    # Step 2: Open chat from profile -> Send Text (dismiss phone contact card!) -> Send all Images in 1 batch
    # ------------------------------------------------------------------
    def _scan_composer(self, max_nodes: int = 650, max_depth: int = 22) -> Tuple[Optional[UIElementSnapshot], List[UIElementSnapshot]]:
        """Scan ONLY Zalo's full chat composer container (#chatInput: heading contact-preview + text input + bottom image tray)."""
        for aid in ("chatInput", "chat-box-input-container-id"):
            comp = self._find_by_automation_id(aid, max_depth=26)
            if comp is not None and comp.control is not None and self._win_ctrl is not None:
                return comp, self._scan_from_control(comp.control, max_nodes=max_nodes, max_depth=max_depth)
        l, t, r, b = self._window_rect()
        chat_left = self._chat_pane_left(l, r)
        comp_reg = (chat_left, max(t, b - int(380 * self._dpi)), r, b)
        return None, self._scan_ui(max_nodes=max_nodes, max_depth=max_depth, region=comp_reg)

    def _extract_embedded_phones(self, text: str) -> List[str]:
        """Extract normalized 0xxxxxxxxx phone digits present inside a message body (e.g. hotline)."""
        found: List[str] = []
        for m in self.VN_TEXT_PHONE_RE.finditer(text or ""):
            digits = "".join(ch for ch in m.group(0) if ch.isdigit())
            if digits.startswith("84") and len(digits) in (10, 11):
                digits = "0" + digits[2:]
            if len(digits) in (10, 11) and digits.startswith("0") and digits not in found:
                found.append(digits)
        return found

    def _find_contact_preview_controls(
        self,
        snaps: List[UIElementSnapshot],
        embedded_phones: List[str],
    ) -> Tuple[Optional[UIElementSnapshot], Optional[UIElementSnapshot], Optional[UIElementSnapshot]]:
        """Locate (input_snap, preview_phone_snap, close_x_snap) inside #chatInput without matching the message body."""
        input_snap = next(
            (
                s for s in snaps
                if s.automation_id in ("richInput", "chat-input-content-id", "chat-input-container-id")
                or (s.automation_id or "").startswith("richInput")
            ),
            None,
        ) or next((s for s in snaps if s.control_type == "EditControl"), None)
        input_top = input_snap.rect[1] if input_snap is not None else None

        # 1) Standalone short phone label inside .preview-contact (span.user-preview__phone renders '0xxxxxxxxx')
        phone_snap: Optional[UIElementSnapshot] = None
        for s in snaps:
            if s.control_type == "EditControl":
                continue
            if input_top is not None and s.center[1] >= input_top:
                continue
            clean = _strip_pua(s.name)
            if not clean or len(clean) > 20:
                continue
            s_digits = "".join(ch for ch in clean if ch.isdigit())
            if s_digits and len(s_digits) in (10, 11) and s_digits in embedded_phones:
                phone_snap = s
                break

        # 2) Close_24_Line (\uea9f) or fa-close (\ueaa1) inside .preview-contact above the input box
        close_snap: Optional[UIElementSnapshot] = None
        for s in snaps:
            if input_top is not None and s.center[1] >= input_top:
                continue
            if any(g in (s.name or "") for g in self.CLOSE_PREVIEW_GLYPHS):
                if phone_snap is None:
                    close_snap = s
                    break
                if abs(s.center[1] - phone_snap.center[1]) <= int(42 * self._dpi) and s.center[0] > phone_snap.rect[0]:
                    close_snap = s
                    break

        return input_snap, phone_snap, close_snap

    def _dismiss_composer_contact_preview(self, message_text: str) -> bool:
        """Dismiss Zalo's auto-attached contact card preview (e.g. hotline phone -> 'Tên liên hệ / 090xxxxxxx' + X)."""
        embedded_phones = self._extract_embedded_phones(message_text)
        if not embedded_phones:
            return False

        # Poll fast up to 2.8s for Zalo's async contact-preview card (exits immediately once detected & confirmed gone!)
        deadline = time.monotonic() + 2.8
        dismissed = False
        while time.monotonic() < deadline:
            self._sleep(0.15)
            comp_snap, snaps = self._scan_composer(max_nodes=650, max_depth=22)
            if not snaps:
                continue

            input_snap, phone_snap, close_snap = self._find_contact_preview_controls(snaps, embedded_phones)
            if close_snap is None and phone_snap is None:
                continue

            if close_snap is not None:
                self._click_snapshot(close_snap)
            elif phone_snap is not None:
                # Geometric fallback: Close_24_Line X sits at CSS top:8px right:8px inside .preview-contact
                l, _t, r, _b = self._window_rect()
                if comp_snap is not None and comp_snap.width > 0:
                    right_edge = comp_snap.rect[2]
                elif input_snap is not None:
                    right_edge = min(r, input_snap.rect[2] + int(45 * self._dpi))
                else:
                    right_edge = r
                self._click_point(right_edge - int(28 * self._dpi), phone_snap.center[1] - int(14 * self._dpi))

            self._sleep(0.24)
            dismissed = True

            # Verify preview card completely disappeared; if still visible, retry with geometric X click
            comp2, snaps2 = self._scan_composer(max_nodes=550, max_depth=22)
            _inp2, phone2, close2 = self._find_contact_preview_controls(snaps2, embedded_phones)
            if close2 is None and phone2 is None:
                self._log("  -> Đã tắt thẻ danh thiếp SĐT tự đính kèm trước khi gửi tin nhắn.")
                break

            if close2 is not None:
                self._click_snapshot(close2)
            elif phone2 is not None:
                l, _t, r, _b = self._window_rect()
                right_edge = comp2.rect[2] if (comp2 is not None and comp2.width > 0) else r
                self._click_point(right_edge - int(28 * self._dpi), phone2.center[1] - int(14 * self._dpi))
            self._sleep(0.24)

        return dismissed

    def _get_image_tray_state(self) -> Tuple[bool, int, bool]:
        """Inspect Zalo's multi-image preview tray ('N ảnh' + 'Xoá tất cả'). Returns (tray_open, loaded_count, is_loading)."""
        _comp, snaps = self._scan_composer(max_nodes=550, max_depth=20)
        if not snaps:
            return False, 0, False

        tray_open = False
        delete_all_y: Optional[int] = None
        for s in snaps:
            low = _norm_vi(_strip_pua(s.name))
            if low in ("xoá tất cả", "xóa tất cả"):
                tray_open = True
                delete_all_y = s.center[1]
                break

        if not tray_open:
            return False, 0, False

        loaded_count = 0
        has_photo_word = False
        # Inspect header row aligned with 'Xoá tất cả' (input-preview-area-header)
        for s in snaps:
            if delete_all_y is not None and abs(s.center[1] - delete_all_y) > int(22 * self._dpi):
                continue
            clean = _strip_pua(s.name)
            low = _norm_vi(clean)
            if not low or low in ("xoá tất cả", "xóa tất cả"):
                continue
            m = re.match(r"^(\d+)\s*ảnh\b", low)
            if m:
                loaded_count = max(loaded_count, int(m.group(1)))
                has_photo_word = True
            elif low.isdigit():
                loaded_count = max(loaded_count, int(low))
            elif "ảnh" in low:
                has_photo_word = True

        # While Zalo's preview tray is loading thumbnails, input-preview-area-header renders loading span (no count+ảnh yet)
        is_loading = tray_open and (loaded_count == 0 or not has_photo_word)
        return tray_open, loaded_count, is_loading

    def _clear_stale_image_tray(self) -> None:
        """Click 'Xoá tất cả' if stale unsent images are left in the composer before starting a new message."""
        _comp, snaps = self._scan_composer(max_nodes=450, max_depth=18)
        del_all = next(
            (s for s in snaps if _norm_vi(_strip_pua(s.name)) in ("xoá tất cả", "xóa tất cả")),
            None,
        )
        if del_all is not None:
            self._click_snapshot(del_all)
            self._sleep(0.25)

    def _click_send_button_if_visible(self) -> bool:
        """Click Zalo's blue Send button (Sent-msg_24_Line=\ued1f / 'Gửi') inside the composer if visible."""
        _comp, snaps = self._scan_composer(max_nodes=500, max_depth=20)
        send_btn = next(
            (
                s for s in snaps
                if self.SEND_BTN_GLYPH in (s.name or "")
                or _norm_vi(_strip_pua(s.name)) in ("gửi", "send")
            ),
            None,
        )
        if send_btn is not None:
            self._click_snapshot(send_btn)
            return True
        return False

    def _send_composer_and_verify(self, expect_tray_clear: bool = False) -> None:
        """Trigger send ONCE and verify the composer / image tray actually cleared (never stuck unsent!)."""
        if self._use_bg_win32():
            # In mouse-free background mode, clicking the blue Send button (\ued1f) via Invoke/PostMessage is 100% silent!
            if not self._click_send_button_if_visible():
                self._press_zalo_key(VK_RETURN)
        else:
            press_key(VK_RETURN)

        if not expect_tray_clear:
            self._sleep(0.45)
            # If the blue Send button (\ued1f) is still visible, retry sending cleanly!
            _comp, snaps = self._scan_composer(max_nodes=450, max_depth=20)
            still_has_send = any(self.SEND_BTN_GLYPH in (s.name or "") for s in snaps)
            if still_has_send:
                if not self._click_send_button_if_visible():
                    self._press_zalo_key(VK_RETURN)
                self._sleep(0.45)
            return

        # For image album batch: wait up to 4.5s for 'Xoá tất cả' tray to disappear; retry Send click once if stuck
        deadline = time.monotonic() + 4.5
        retried_click = False
        while time.monotonic() < deadline:
            self._sleep(0.3)
            tray_open, _cnt, _loading = self._get_image_tray_state()
            if not tray_open:
                return
            if not retried_click and (deadline - time.monotonic()) < 3.2:
                retried_click = True
                if not self._click_send_button_if_visible():
                    self._focus_chat_composer()
                    self._press_zalo_key(VK_RETURN)

    def _scan_recent_message_bubbles(self, max_nodes: int = 550, max_depth: int = 28) -> List[str]:
        """Scan visible message bubbles bottom-up directly inside #messageView (newest bottom bubbles FIRST!)."""
        if self._win_ctrl is None:
            return []
        try:
            l, t, r, b = self._window_rect()
        except Exception:
            return []

        msg_view = self._find_control_bfs(
            ("messageView", "messageViewContainer", "messageViewScroll"),
            max_nodes=3000,
            max_depth=26,
            skip_aids=("conversationListId", "conversationList"),
        )
        if msg_view is None or msg_view.control is None:
            return []

        # Cover full visible chat pane below header (LIFO pops newest bottom-most bubbles FIRST!)
        vis_top = t + int(60 * self._dpi)
        vis_left = msg_view.rect[0] if msg_view.width > 0 else self._chat_pane_left(l, r)

        out: List[str] = []
        seen = set()
        # Use LIFO stack pushing children in DOM order -> pops bottom-most (newest!) children FIRST!
        stack: List[Tuple[object, int]] = [(msg_view.control, 0)]
        visited = 0
        while stack and visited < max_nodes:
            ctrl, depth = stack.pop()
            visited += 1
            try:
                children = ctrl.GetChildren()
            except Exception:
                continue
            for ch in children:
                try:
                    rect = _rect_tuple(ch.BoundingRectangle)
                    is_zero = rect[2] <= rect[0] or rect[3] <= rect[1]
                    if not is_zero:
                        # Skip scrolled-out elements above header, below window, or left of chat pane
                        if rect[3] < vis_top or rect[2] < vis_left or rect[1] > b:
                            continue
                        name = (ch.Name or "").strip()
                        if name and name not in seen:
                            seen.add(name)
                            out.append(name)
                    if depth + 1 < max_depth:
                        stack.append((ch, depth + 1))
                except Exception:
                    continue
        return out

    @staticmethod
    def _sidebar_name_matches(row_low: str, norm_targets: List[str]) -> bool:
        """Match a sidebar conversation title (possibly truncated with '...') against expected customer names."""
        if not row_low or not norm_targets:
            return False
        trimmed = row_low.rstrip(".… ").strip()
        for target in norm_targets:
            if row_low == target:
                return True
            if len(target) >= 3 and (target in row_low or (len(trimmed) >= 3 and target.startswith(trimmed))):
                return True
            if len(row_low) >= 4 and row_low in target:
                return True
        return False

    def _scan_sidebar_blocked_snippet(self, expected_names: Tuple[str, ...] = ()) -> List[str]:
        """Read blocked-stranger snippet ONLY from the CURRENT customer's sidebar row in #conversationListId.

        CRITICAL: Never return snippets belonging to older unrelated blocked chats sitting in the sidebar!
        """
        if self._win_ctrl is None:
            return []
        try:
            l, t, r, b = self._window_rect()
        except Exception:
            return []
        conv_list = self._find_control_bfs(
            ("conversationListId", "conversationList"),
            max_nodes=2500,
            max_depth=24,
            skip_aids=("messageView",),
        )
        if conv_list is None or conv_list.control is None:
            return []
        sb_right = min(r, conv_list.rect[2] + int(8 * self._dpi)) if conv_list.width > 0 else self._sidebar_pane_right(l, r)
        conv_reg = (
            l + int(55 * self._dpi),
            t + int(115 * self._dpi),
            sb_right,
            max(t + int(260 * self._dpi), b - int(6 * self._dpi)),
        )
        snaps = self._scan_from_control(conv_list.control, max_nodes=450, max_depth=18, region=conv_reg)
        if not snaps:
            return []

        norm_targets = [
            _norm_vi(x)
            for x in expected_names
            if x and len(x.strip()) >= 2 and not any(mk in _norm_vi(x) for mk in self.SYSTEM_CHAT_MARKERS)
        ]
        # Collect Y-bands of rows matching the CURRENT customer (by name or IsSelected)
        active_row_ys: List[int] = []
        for s in snaps:
            low = _norm_vi(_strip_pua(s.name))
            if low and any(mk in low for mk in self.SYSTEM_CHAT_MARKERS):
                continue
            if norm_targets and self._sidebar_name_matches(low, norm_targets):
                active_row_ys.append(s.center[1])
                continue
            if s.control_type in ("ListItemControl", "DataItemControl", "GroupControl"):
                try:
                    sp = s.control.GetSelectionItemPattern()
                    if sp is not None and sp.IsSelected:
                        active_row_ys.append(s.center[1])
                except Exception:
                    pass

        if not active_row_ys:
            return []

        row_tol = int(48 * self._dpi)
        out: List[str] = []
        for s in snaps:
            if not s.name:
                continue
            low = _norm_vi(_strip_pua(s.name))
            if any(mk in low for mk in self.SEND_BLOCKED_MARKERS):
                if any(abs(s.center[1] - ry) <= row_tol for ry in active_row_ys):
                    out.append(s.name)
        return out

    def _check_chat_send_errors(
        self,
        chat_region: Tuple[int, int, int, int],
        include_bottom_msg_view: bool = False,
        expected_names: Tuple[str, ...] = (),
    ) -> Optional[SendMessageResult]:
        """Inspect Zalo (#messageView bottom bubbles + active sidebar row + toasts) for rate-limit or stranger-block errors."""
        texts = self._collect_texts(max_nodes=550, region=chat_region if not include_bottom_msg_view else None)
        if include_bottom_msg_view:
            # 1) Direct bottom-up full-depth scan inside #messageView (catches STR_SEND_MSG_ERR_122 100%!)
            try:
                texts.extend(self._scan_recent_message_bubbles(max_nodes=550, max_depth=28))
            except Exception:
                pass
            # 2) Also check visible bottom chat region fallback (for mocked tests where _win_ctrl is None)
            if self._win_ctrl is None:
                l, _t, r, b = self._window_rect()
                bottom_chat = (self._chat_pane_left(l, r), b - int(420 * self._dpi), r, b)
                try:
                    texts.extend(
                        self._collect_texts(
                            max_nodes=320,
                            region=bottom_chat,
                            skip_aids=("conversationListId", "conversationList"),
                        )
                    )
                except Exception:
                    pass
            # 3) Secondary redundancy: check ONLY the current customer's sidebar preview row
            try:
                texts.extend(self._scan_sidebar_blocked_snippet(expected_names=expected_names))
            except Exception:
                pass

        joined = " | ".join(texts).lower()
        for mk in self.RATE_LIMIT_MARKERS:
            if mk in joined:
                raise ZaloRateLimitError(f"Zalo cảnh báo giới hạn: {mk}", limit_kind="stranger_ban")
        for mk in self.SEND_BLOCKED_MARKERS:
            if mk in joined:
                return SendMessageResult(success=False, blocked=True, reason=f"Gửi thất bại ({mk})")
        return None

    def _send_images_in_single_batch(self, images_to_send: List[Path]) -> None:
        """Upload ALL selected images into Zalo's preview tray, wait until all finish loading, then send ONCE."""
        expected = len(images_to_send)
        if expected == 0:
            return

        self._log(f"  -> Đang tải lên {expected} ảnh vào khay để gửi gọn trong 1 lần...")
        self._focus_chat_composer()

        # Strategy A: Copy all file paths at once via Windows CF_HDROP (1 single Ctrl+V, zero mouse move!)
        hdrop_loaded = False
        if self._paste_into_chat_composer_files(images_to_send):
            probe_deadline = time.monotonic() + 2.4
            while time.monotonic() < probe_deadline:
                self._sleep(0.16)
                tray_open, cnt, is_loading = self._get_image_tray_state()
                if tray_open and (cnt > 0 or is_loading):
                    hdrop_loaded = True
                    break

        # Strategy B: Seamless CF_DIB fallback — accumulate ALL images into the SAME tray without pressing Enter!
        if not hdrop_loaded:
            pasted_any = False
            for img_file in images_to_send:
                self._check_abort()
                if self._paste_into_chat_composer_image(img_file):
                    pasted_any = True
                    self._sleep(0.32)
                else:
                    self._log(f"  -> ⚠️ Bỏ qua ảnh không đọc/copy được: {img_file.name}")
            if not pasted_any:
                return

        # Wait until ALL expected images finish uploading/rendering in the tray before pressing Send ONCE!
        upload_deadline = time.monotonic() + max(10.0, expected * 2.5)
        last_cnt = 0
        stable_since = time.monotonic()
        while time.monotonic() < upload_deadline:
            self._check_abort()
            tray_open, cnt, is_loading = self._get_image_tray_state()
            if not tray_open:
                # In mocked tests without a real UIA tray, exit loop promptly after 1 check
                if last_cnt == 0:
                    break
                return
            if cnt >= expected and not is_loading:
                break
            if cnt != last_cnt:
                last_cnt = cnt
                stable_since = time.monotonic()
            elif cnt > 0 and not is_loading and (time.monotonic() - stable_since) >= 1.8:
                # All readable images settled even if 1 image was rejected by Zalo
                break
            self._sleep(0.18)

        self._sleep(0.20)
        self._focus_chat_composer()
        self._send_composer_and_verify(expect_tray_clear=True)
        self._log(f"  -> Đã gửi trọn bộ {expected} ảnh trong 1 lần!")

    def send_message_from_profile(
        self,
        message_text: str,
        image_path: str = "",
        image_paths: Optional[List[str | Path]] = None,
        expected_name: str = "",
    ) -> SendMessageResult:
        """Click 'Nhắn tin' on Profile modal -> verify personal 1-on-1 chat (NEVER group!) -> send clean text -> send all images in 1 batch."""
        self._check_abort()
        reg = self._modal_region()

        # Snapshot active chat title BEFORE clicking 'Nhắn tin' so we can detect failed transitions
        _prev_safe, _prev_err, prev_title = self._inspect_active_chat_safety()

        modal_snaps = self._scan_modal(max_nodes=900, max_depth=24)
        # Reject if still stuck on 'Thêm bạn' search modal instead of 'Thông tin tài khoản' Profile Card
        modal_norm = [_norm_vi(_strip_pua(s.name)) for s in modal_snaps if s.name]
        if (
            any(t in ("thêm bạn", "add friend") for t in modal_norm)
            and any(s.control_type == "EditControl" for s in modal_snaps)
            and not any("thông tin tài khoản" in t or t == "profile" for t in modal_norm)
        ):
            self._clear_modals()
            return SendMessageResult(
                success=False,
                blocked=False,
                reason="An toàn: Hồ sơ khách hàng chưa mở (đang ở cửa sổ Tìm bạn) — hủy gửi để tránh gửi nhầm!",
            )

        if self._win_ctrl is not None:
            # Live Zalo PC: STRICTLY require 'Thông tin tài khoản' Profile Card + EXACT 'Nhắn tin' button inside zl-modal
            # Allow 1 short retry if Chromium background UIA was mid-repaint right after lookup_phone!
            if not self._is_profile_card_snaps(modal_snaps):
                self._sleep(0.25)
                modal_snaps = self._scan_modal(max_nodes=900, max_depth=24)
            if not self._is_profile_card_snaps(modal_snaps):
                self._clear_modals()
                return SendMessageResult(
                    success=False,
                    blocked=False,
                    reason="An toàn: Không xác nhận được thẻ 'Thông tin tài khoản' — hủy gửi để tránh gửi nhầm!",
                )
            msg_btn = self._find_exact_in_snaps(modal_snaps, ("nhắn tin", "chat"))
        else:
            msg_btn = self._find_exact_in_snaps(modal_snaps, ("nhắn tin", "chat"))
            if msg_btn is None and not modal_snaps:
                msg_btn = self._find_best_control(("nhắn tin", "chat"), region=reg, max_nodes=600)

        if msg_btn is None:
            self._clear_modals()
            return SendMessageResult(
                success=False,
                blocked=False,
                reason="An toàn: Không tìm thấy nút 'Nhắn tin' trong hồ sơ khách hàng — hủy gửi!",
            )

        self._click_snapshot(msg_btn)

        # On live Zalo PC, VERIFY clicking 'Nhắn tin' actually closed the Profile Modal and entered chat
        if self._win_ctrl is not None:
            closed_ok = False
            for retry in range(2):
                if self._wait_until(lambda: not self._is_zl_modal_open(), 1.6 if retry == 0 else 1.2, 0.14):
                    closed_ok = True
                    break
                if retry == 0:
                    self._click_snapshot(msg_btn)
            if not closed_ok:
                self._clear_modals()
                self._clear_modals()
                return SendMessageResult(
                    success=False,
                    blocked=False,
                    reason="An toàn: Bấm 'Nhắn tin' nhưng hồ sơ không chuyển sang khung chat — hủy gửi!",
                )
            self._sleep(0.22)
        else:
            self._sleep(0.45)

        self._close_in_chat_search()
        l, t, r, b = self._window_rect()
        chat_left = self._chat_pane_left(l, r)
        chat_region = (chat_left, t, r, b)

        # ABSOLUTE SAFETY GUARD: NEVER send text or images to any Zalo Group Chat, Community, Cloud, or OA!
        is_safe, safety_err, cur_title = self._inspect_active_chat_safety()
        if not is_safe:
            self._log(f"  -> 🛑 CHẶN AN TOÀN: {safety_err}")
            return SendMessageResult(success=False, blocked=False, reason=f"An toàn: {safety_err}")

        # Stale-conversation check: when Zalo is in background (throttled repaint), give #header up to 1.6s to switch!
        if prev_title and cur_title and expected_name and not self._is_avatar_monogram(expected_name):
            prev_n = _norm_vi(prev_title)
            exp_n = _norm_vi(expected_name)
            exp_plain = _strip_accents(expected_name)

            def _is_still_stale(title_val: str) -> bool:
                cur_n = _norm_vi(title_val)
                cur_plain = _strip_accents(title_val)
                return bool(
                    cur_n == prev_n
                    and exp_n
                    and (exp_n not in cur_n and cur_n not in exp_n)
                    and (not exp_plain or (exp_plain not in cur_plain and cur_plain not in exp_plain))
                )

            if _is_still_stale(cur_title) and self._win_ctrl is not None:
                deadline_hdr = time.monotonic() + 1.6
                while time.monotonic() < deadline_hdr and _is_still_stale(cur_title):
                    self._sleep(0.16)
                    is_safe, safety_err, cur_title = self._inspect_active_chat_safety()
                    if not is_safe:
                        self._log(f"  -> 🛑 CHẶN AN TOÀN: {safety_err}")
                        return SendMessageResult(success=False, blocked=False, reason=f"An toàn: {safety_err}")

            if _is_still_stale(cur_title):
                msg_abort = f"Khung chat chưa chuyển sang '{expected_name}' (vẫn đang ở '{cur_title}') — hủy gửi an toàn!"
                self._log(f"  -> 🛑 CHẶN AN TOÀN: {msg_abort}")
                return SendMessageResult(success=False, blocked=False, reason=f"An toàn: {msg_abort}")

        # Check immediate stranger-block / rate-limit state before typing
        pre_err = self._check_chat_send_errors(chat_region, include_bottom_msg_view=False)
        if pre_err is not None:
            return SendMessageResult(success=False, blocked=True, reason="Người nhận chặn tin nhắn từ người lạ")

        # Resolve image attachments (folder -> up to 6 images, or explicit list, or legacy single image)
        images_to_send: List[Path] = []
        if image_paths:
            for item in image_paths:
                p = Path(item)
                if p.is_file():
                    images_to_send.append(p)
            images_to_send = images_to_send[:MAX_IMAGES_PER_MESSAGE]
        elif image_path:
            p = Path(image_path)
            if p.is_dir():
                images_to_send = select_images_from_folder(p, max_images=MAX_IMAGES_PER_MESSAGE)
            elif p.is_file():
                images_to_send = [p]

        # Clear any leftover unsent tray items before composing text
        self._clear_stale_image_tray()

        # STEP A: Paste EXACT formatted text message in 1 shot (NEVER typed paragraph-by-paragraph!)
        # and auto-dismiss Zalo's phone contact card preview before sending!
        self._focus_chat_composer()
        pasted_ok = self._paste_into_chat_composer_text(message_text)
        if self._win_ctrl is not None and pasted_ok is False:
            self._log("  -> ⚠️ Không dán được đúng form nội dung vào ô nhập Zalo — dừng, không thực hiện bước tiếp theo!")
            return SendMessageResult(
                success=False,
                blocked=False,
                reason="Không dán được đúng form tin nhắn vào ô nhập Zalo — bỏ qua các bước tiếp theo",
            )
        if self._dismiss_composer_contact_preview(message_text):
            self._focus_chat_composer()
        else:
            self._sleep(0.25)
        self._send_composer_and_verify(expect_tray_clear=False)

        # Verify text send didn't hit stranger block / rate limit BEFORE uploading any images!
        # Fast adaptive check: exits early ONLY on confirmed 'đã nhận'/'đã xem' delivery, else polls full ~2.55s to catch slow stranger blocks!
        active_names = tuple(x for x in (cur_title, expected_name) if x)
        if self._win_ctrl is not None:
            for step_idx, wait_step in enumerate((0.45, 0.60, 0.70, 0.80)):
                self._sleep(wait_step)
                text_err = self._check_chat_send_errors(
                    chat_region,
                    include_bottom_msg_view=True,
                    expected_names=active_names,
                )
                if text_err is not None:
                    return text_err
                # Fast-path: if Zalo already confirmed 'Đã nhận' / 'Đã xem' on bottom bubble, proceed immediately to images!
                if step_idx >= 1:
                    try:
                        recent_bubbles = " | ".join(self._scan_recent_message_bubbles(max_nodes=180, max_depth=24)).lower()
                        if any(k in recent_bubbles for k in ("đã nhận", "đã xem")) and not any(
                            mk in recent_bubbles for mk in self.SEND_BLOCKED_MARKERS
                        ):
                            break
                    except Exception:
                        pass
        else:
            self._sleep(0.6)
            text_err = self._check_chat_send_errors(
                chat_region,
                include_bottom_msg_view=True,
                expected_names=active_names,
            )
            if text_err is not None:
                return text_err

        # STEP B: Send ALL selected images TOGETHER in 1 single batch after text succeeds!
        if images_to_send:
            # Re-verify active chat is STILL personal before uploading any image
            still_safe, img_safety_err, _ = self._inspect_active_chat_safety()
            if not still_safe:
                self._log(f"  -> 🛑 CHẶN AN TOÀN TRƯỚC KHI GỬI ẢNH: {img_safety_err}")
                return SendMessageResult(success=False, blocked=False, reason=f"An toàn: {img_safety_err}")
            self._send_images_in_single_batch(images_to_send)
            self._sleep(0.55)
            img_err = self._check_chat_send_errors(
                chat_region,
                include_bottom_msg_view=True,
                expected_names=active_names,
            )
            if img_err is not None:
                return img_err

        return SendMessageResult(success=True, blocked=False, reason="Gửi tin nhắn thành công")

    def _focus_chat_composer(self) -> None:
        """Focus Zalo's exact chat text composer (#chat-input-content-id / #richInput) across BOTH full and small compact windows."""
        l, t, r, b = self._window_rect()
        min_composer_x = l + int(32 * self._dpi)

        # Tier 1: Exact native UIA AutomationId of Zalo's editable composer input
        # NOTE: NEVER call UIA inp.control.SetFocus() in background_mode (SetFocus forces Windows to jump Virtual Desktops!)
        for aid in ("richInput", "chat-input-content-id", "chat-input-container-id"):
            inp = self._find_by_automation_id(aid, max_depth=26)
            if inp is not None and inp.rect[0] >= min_composer_x:
                # Click near middle-left of the input box (safe even when image tray sits below it)
                self._click_point(inp.rect[0] + min(int(120 * self._dpi), max(20, inp.width // 3)), inp.center[1])
                self._sleep(0.14)
                return

        # Tier 2: Zalo PC shortcut Ctrl+I focuses chat-input-content-id (only when foreground/classic mode)
        if not self._use_bg_win32():
            send_hotkey(VK_CONTROL, VK_I)
            self._sleep(0.18)
            try:
                focused = uia.GetFocusedControl()
                f_name = _norm_vi(focused.Name or "")
                rect = _rect_tuple(focused.BoundingRectangle)
                if (
                    "từ khóa" not in f_name
                    and rect[0] >= min_composer_x
                    and rect[1] >= b - int(320 * self._dpi)
                ):
                    return
            except Exception:
                pass

        cal = self._rel_to_abs("chat_input")
        if cal:
            self._click_point(*cal)
        else:
            chat_left = self._chat_pane_left(l, r)
            self._click_point((chat_left + r) // 2, b - int(65 * self._dpi))
        self._sleep(0.15)

    # ------------------------------------------------------------------
    # Step 3: Add customer to existing "Phân loại" in Zalo
    # ------------------------------------------------------------------
    def _is_checked_item(self, snap: UIElementSnapshot) -> bool:
        try:
            tp = snap.control.GetTogglePattern()
            if tp is not None and tp.ToggleState == 1:
                return True
        except Exception:
            pass
        try:
            lp = snap.control.GetLegacyIAccessiblePattern()
            if lp is not None and (lp.State & 0x10):  # STATE_SYSTEM_CHECKED
                return True
        except Exception:
            pass
        return False

    def _has_row_checkmark(self, chosen: UIElementSnapshot, snaps: List[UIElementSnapshot]) -> bool:
        """Detect Zalo's custom left checkmark icon glyph in zmenu-item rows."""
        cy = chosen.center[1]
        tol = max(14, int(18 * self._dpi))
        for s in snaps:
            if s.name in self.CHECK_GLYPHS and abs(s.center[1] - cy) <= tol and s.rect[0] <= chosen.rect[2]:
                return True
        return False

    def _find_active_conv_point(
        self,
        l: int,
        t: int,
        b: Optional[int] = None,
        expected_names: Tuple[str, ...] = (),
    ) -> Optional[Tuple[int, int]]:
        """Safely locate the currently active personal conversation row across the FULL left sidebar height (full & compact)."""
        try:
            _wl, _wt, r, wb = self._window_rect()
            if b is None:
                b = wb
        except Exception:
            r = l + int(1280 * self._dpi)
            if b is None:
                b = t + int(760 * self._dpi)
        sb_right = self._sidebar_pane_right(l, r)
        conv_reg = (
            l + int(55 * self._dpi),
            t + int(115 * self._dpi),
            sb_right,
            max(t + int(280 * self._dpi), b - int(6 * self._dpi)),
        )
        snaps: List[UIElementSnapshot] = []
        if self._win_ctrl is not None:
            conv_list = self._find_control_bfs(
                ("conversationListId", "conversationList"),
                max_nodes=2500,
                max_depth=24,
                skip_aids=("messageView",),
            )
            if conv_list is not None and conv_list.control is not None:
                snaps = self._scan_from_control(conv_list.control, max_nodes=850, max_depth=20, region=conv_reg)
        if not snaps:
            try:
                snaps = self._scan_elements(max_nodes=850, max_depth=20, region=conv_reg, skip_aids=("messageView",))
            except TypeError:
                snaps = self._scan_elements(max_nodes=850, region=conv_reg)

        # Priority 1: Match active chat's display name in sidebar (works even below 5+ pinned group chats!)
        norm_targets = [
            _norm_vi(x)
            for x in expected_names
            if x and len(x.strip()) >= 2 and not any(mk in _norm_vi(x) for mk in self.SYSTEM_CHAT_MARKERS)
        ]
        if norm_targets:
            for s in snaps:
                low = _norm_vi(_strip_pua(s.name))
                if not low or any(mk in low for mk in self.SYSTEM_CHAT_MARKERS):
                    continue
                if self._sidebar_name_matches(low, norm_targets):
                    return s.center

        # Priority 2: Selected conversation item in sidebar (never Cloud / My Documents / groups)
        for s in snaps:
            if s.control_type in ("ListItemControl", "DataItemControl", "GroupControl"):
                low = _norm_vi(_strip_pua(s.name))
                if any(mk in low for mk in self.SYSTEM_CHAT_MARKERS) or self.GROUP_CHAT_MEMBER_RE.search(low):
                    continue
                try:
                    sp = s.control.GetSelectionItemPattern()
                    if sp is not None and sp.IsSelected:
                        return s.center
                except Exception:
                    pass

        # On live Zalo PC, NEVER blindly click t+160 (which hits pinned Group Chats at the top of sidebar!)
        if self._win_ctrl is not None:
            return None
        return (l + int(220 * self._dpi), t + int(160 * self._dpi))

    def _scan_chat_header_direct(self, header_region: Tuple[int, int, int, int]) -> List[UIElementSnapshot]:
        """Scan directly inside #header (bypassing shallow depth=14 window scans) with region fallback."""
        if self._win_ctrl is not None:
            hdr = self._find_by_automation_id("header", max_depth=28)
            if hdr is not None and hdr.control is not None:
                inner = self._scan_from_control(hdr.control, max_nodes=450, max_depth=22)
                if inner:
                    return inner
        return self._scan_ui(max_nodes=700, max_depth=18, region=header_region)

    def _find_header_label_target(
        self,
        header_region: Tuple[int, int, int, int],
        target: str,
        known_labels: Optional[List[str]] = None,
    ) -> Tuple[Optional[UIElementSnapshot], Optional[Tuple[int, int]]]:
        """Locate the chat header 'Phân loại' tag button by direct #header scan, glyphs, labels, or subtitle geometry."""
        primary_anchors = ("phân loại",) + self.HEADER_TAG_GLYPHS
        if self._win_ctrl is not None:
            hdr_snaps = self._scan_chat_header_direct(header_region)
            btn = self._find_in_snaps(hdr_snaps, primary_anchors)
            if btn is None:
                for s in hdr_snaps:
                    aid_cls = f"{s.automation_id} {s.class_name}".lower()
                    if any(k in aid_cls for k in ("tag", "label-btn", "label_btn", "phan-loai")):
                        btn = s
                        break
            if btn is None:
                fallback_names = tuple([target] + [x for x in (known_labels or []) if x])
                if fallback_names:
                    btn = self._find_in_snaps(hdr_snaps, fallback_names)
            if btn is not None:
                return btn, None

            # Geometric anchor right beside 'Không có nhóm chung' / 'nhóm chung' / 'NGƯỜI LẠ' inside #header
            sub_anchor = None
            for s in hdr_snaps:
                low = _norm_vi(_strip_pua(s.name))
                if "nhóm chung" in low:
                    sub_anchor = s
                    break
            if sub_anchor is None:
                for s in hdr_snaps:
                    if _norm_vi(_strip_pua(s.name)) == "người lạ":
                        sub_anchor = s
                        break
            if sub_anchor is not None:
                sy = sub_anchor.center[1]
                # Check any small icon control immediately to the right of the subtitle anchor on the same row
                right_icons = [
                    s for s in hdr_snaps
                    if s is not sub_anchor
                    and abs(s.center[1] - sy) <= int(18 * self._dpi)
                    and (sub_anchor.rect[2] - int(2 * self._dpi)) <= s.rect[0] <= (sub_anchor.rect[2] + int(85 * self._dpi))
                    and int(10 * self._dpi) <= s.width <= int(64 * self._dpi)
                    and int(10 * self._dpi) <= s.height <= int(40 * self._dpi)
                ]
                if right_icons:
                    right_icons.sort(key=lambda s: s.rect[0])
                    return right_icons[0], None
                return None, (sub_anchor.rect[2] + int(22 * self._dpi), sy)

        # Standard / mocked-test lookup
        lbl_btn = self._find_best_control(primary_anchors, region=header_region, max_nodes=700)
        if lbl_btn is None:
            fallback_names = [target] + [x for x in (known_labels or []) if x]
            lbl_btn = self._find_best_control(tuple(fallback_names), region=header_region, max_nodes=700)
        return lbl_btn, None

    def _header_label_state(self, header_region: Tuple[int, int, int, int], target_norm: str, target_plain: str) -> str:
        """Inspect chat header label badge: 'target', 'other', 'empty', or 'unknown' (supports small-window ellipsis truncation!)."""
        snaps = self._scan_chat_header_direct(header_region) if self._win_ctrl is not None else self._scan_ui(max_nodes=650, region=header_region)
        has_outline = any(s.name in ("\uecb2", "\ueda3") for s in snaps)
        has_solid = any(s.name in ("\ued60", "\ueda2") for s in snaps)
        for s in snaps:
            clean = _strip_pua(s.name)
            if not clean:
                continue
            cn = _norm_vi(clean)
            cp = _strip_accents(clean)
            if cn == target_norm or cp == target_plain:
                return "target"
            # Small/compact Zalo windows truncate long label names in #header with '...' (e.g. 'SPAM Khu Đông...')
            trimmed = clean.rstrip(".… ").strip()
            if len(trimmed) >= 4 and (clean.endswith("...") or clean.endswith("…") or has_solid):
                tn = _norm_vi(trimmed)
                tp = _strip_accents(trimmed)
                if (len(tn) >= 4 and target_norm.startswith(tn)) or (len(tp) >= 4 and target_plain.startswith(tp)):
                    return "target"
        if has_solid:
            return "other"
        if has_outline:
            return "empty"
        return "unknown"

    def assign_label(self, label_name: str, known_labels: Optional[List[str]] = None) -> Tuple[bool, str]:
        """Assign the currently open chat conversation to an existing 'Phân loại' tag with verification."""
        target = label_name.strip()
        if not target:
            return False, "Chưa chọn tên Phân loại"

        self._check_abort()
        l, t, r, b = self._window_rect()
        chat_left = self._chat_pane_left(l, r)
        hdr_right = max(chat_left + int(90 * self._dpi), r - int(60 * self._dpi))
        header_region = (chat_left, t + int(16 * self._dpi), min(r, hdr_right), t + int(145 * self._dpi))
        target_norm = _norm_vi(target)
        target_plain = _strip_accents(target)

        # Pre-check: NEVER tag a Group Chat / Community / Cloud / OA!
        pre_snaps = self._scan_chat_header_direct(header_region) if self._win_ctrl is not None else self._scan_ui(max_nodes=650, region=header_region)
        grp_err = self._check_snaps_for_group_or_system(pre_snaps)
        if grp_err:
            self._log(f"  -> 🛑 CHẶN GẮN PHÂN LOẠI: {grp_err}")
            return False, f"An toàn: {grp_err}"
        active_title = self._extract_active_chat_title(pre_snaps)
        if self._win_ctrl is not None:
            is_safe, safety_err, safe_title = self._inspect_active_chat_safety()
            if not is_safe:
                self._log(f"  -> 🛑 CHẶN GẮN PHÂN LOẠI: {safety_err}")
                return False, f"An toàn: {safety_err}"
            if safe_title:
                active_title = safe_title

        had_solid_before = any(s.name in ("\ued60", "\ueda2") for s in pre_snaps)
        # If solid-tag + target label are already shown in header, avoid toggling off!
        if had_solid_before and any(
            _norm_vi(_strip_pua(s.name)) == target_norm or _strip_accents(_strip_pua(s.name)) == target_plain
            for s in pre_snaps
        ):
            return True, f"Đã có sẵn trong '{target}'"

        last_err = "Không mở được menu 'Phân loại' trên Zalo (hãy kiểm tra bằng nút Hiệu chỉnh UI)"
        for attempt in range(2):
            opened = False
            # Strategy 1: Direct #header tag icon (\uecb2/\ued60/\ueda3), label badge, or subtitle geometry
            lbl_btn, lbl_pt = self._find_header_label_target(header_region, target, known_labels)
            if lbl_btn is not None:
                if self._use_bg_win32() and lbl_btn.control is not None:
                    if self._invoke_uia_control(lbl_btn.control, allow_legacy_default=True):
                        opened = self._wait_until(self._is_label_popover_open, 0.55, 0.14)
                if not opened:
                    self._click_snapshot(lbl_btn)
                    opened = self._wait_until(self._is_label_popover_open, 0.55, 0.14)
                if not opened and self._use_bg_win32():
                    bg_click_at(self._hwnd, *lbl_btn.center, button="left", activate=True)
                    opened = self._wait_until(self._is_label_popover_open, 0.55, 0.14)
            elif lbl_pt is not None:
                self._click_point(*lbl_pt)
                opened = self._wait_until(self._is_label_popover_open, 0.55, 0.14)

            # Strategy 2: Calibrated chat label badge
            if not opened:
                cal = self._rel_to_abs("chat_label_btn")
                if cal:
                    self._click_point(*cal)
                    opened = self._wait_until(self._is_label_popover_open, 0.55, 0.14)

            # Strategy 3: Right-click the exact active conversation in left sidebar -> "Phân loại"
            if not opened:
                if self._is_compact_layout():
                    self._ensure_compact_sidebar_visible()
                conv_pt = self._find_active_conv_point(l, t, b, expected_names=(active_title,))
                if conv_pt is not None:
                    self._click_point(conv_pt[0], conv_pt[1], button="right")
                    self._sleep(0.5)
                    ctx_snaps = self._scan_popovers(max_nodes=1600, max_depth=24) if self._win_ctrl is not None else []
                    ctx_lbl = (
                        self._find_in_snaps(ctx_snaps, ("phân loại",))
                        or self._find_best_control(("phân loại",), max_nodes=750)
                    )
                    if ctx_lbl is not None:
                        self._click_popover_item(ctx_lbl)
                        self._sleep(0.5)
                        opened = self._is_label_popover_open()
                    else:
                        self._press_zalo_key(VK_ESCAPE)

            if not opened:
                continue

            # Select matching label inside open popover (portal-first scan so right info panel never starves it!)
            snaps = self._scan_popovers(max_nodes=1800, max_depth=24) if self._win_ctrl is not None else self._scan_ui(max_nodes=950)
            mgr = next(
                (s for s in snaps if any(k in _norm_vi(_strip_pua(s.name)) for k in ("quản lý thẻ phân loại", "manage labels"))),
                None,
            )
            if mgr is not None:
                px_min = mgr.rect[0] - int(90 * self._dpi)
                px_max = mgr.rect[2] + int(90 * self._dpi)
                py_max = mgr.rect[1]
                pop_candidates = [
                    s for s in snaps
                    if s is not mgr and px_min <= s.center[0] <= px_max and s.center[1] < py_max
                ]
            else:
                pop_candidates = snaps

            chosen: Optional[UIElementSnapshot] = None
            for s in pop_candidates:
                if _norm_vi(_strip_pua(s.name)) == target_norm:
                    chosen = s
                    break
            if chosen is None:
                for s in pop_candidates:
                    if _strip_accents(_strip_pua(s.name)) == target_plain:
                        chosen = s
                        break
            if chosen is None and pop_candidates is not snaps:
                for s in snaps:
                    if _norm_vi(_strip_pua(s.name)) == target_norm or _strip_accents(_strip_pua(s.name)) == target_plain:
                        chosen = s
                        break

            if chosen is None:
                self._press_zalo_key(VK_ESCAPE)
                return False, f"Không tìm thấy thẻ Phân loại '{target}' trong tài khoản Zalo"

            if self._is_checked_item(chosen) or self._has_row_checkmark(chosen, snaps):
                self._press_zalo_key(VK_ESCAPE)
                return True, f"Đã có sẵn trong '{target}'"

            self._click_popover_item(chosen)
            # Wait responsively for popover to close after selection; on live multi-select popovers that stay open,
            # verify the row got checked (fallback to UIA DoDefaultAction if background click missed) BEFORE closing!
            popover_closed = self._wait_until(lambda: not self._is_label_popover_open(), 0.50, 0.14)
            confirmed_checked_in_popover = False
            if not popover_closed:
                if self._win_ctrl is not None:
                    re_snaps = self._scan_popovers(max_nodes=1800, max_depth=24)
                    re_chosen = next(
                        (
                            s for s in re_snaps
                            if _norm_vi(_strip_pua(s.name)) == target_norm or _strip_accents(_strip_pua(s.name)) == target_plain
                        ),
                        None,
                    )
                    if re_chosen is not None and (self._is_checked_item(re_chosen) or self._has_row_checkmark(re_chosen, re_snaps)):
                        confirmed_checked_in_popover = True
                    elif self._use_bg_win32() and chosen.control is not None:
                        if self._invoke_uia_control(chosen.control, allow_legacy_default=True):
                            self._sleep(0.20)
                            if not self._is_label_popover_open():
                                popover_closed = True
                            else:
                                re_snaps2 = self._scan_popovers(max_nodes=1800, max_depth=24)
                                re_chosen2 = next(
                                    (
                                        s for s in re_snaps2
                                        if _norm_vi(_strip_pua(s.name)) == target_norm
                                        or _strip_accents(_strip_pua(s.name)) == target_plain
                                    ),
                                    None,
                                )
                                if re_chosen2 is not None and (
                                    self._is_checked_item(re_chosen2) or self._has_row_checkmark(re_chosen2, re_snaps2)
                                ):
                                    confirmed_checked_in_popover = True
                if not popover_closed:
                    self._press_zalo_key(VK_ESCAPE)
                    self._sleep(0.14)

            if confirmed_checked_in_popover:
                return True, f"Đã thêm vào '{target}'"

            # Verify assignment in chat header (poll briefly on live Zalo so background Chromium finishes painting the badge!)
            state = self._header_label_state(header_region, target_norm, target_plain)
            if self._win_ctrl is not None and state not in ("target", "unknown"):
                deadline_lbl = time.monotonic() + 0.85
                while time.monotonic() < deadline_lbl and state not in ("target", "unknown"):
                    self._sleep(0.15)
                    state = self._header_label_state(header_region, target_norm, target_plain)

            if state in ("target", "unknown"):
                return True, f"Đã thêm vào '{target}'"
            # In narrow/compact windows, Zalo shows ONLY the solid colored tag icon (\ued60/\ueda2) without full text:
            # transitioning empty -> solid immediately after clicking our target label confirms assignment!
            if state == "other" and not had_solid_before and self._win_ctrl is not None:
                return True, f"Đã thêm vào '{target}'"
            last_err = f"Đã chọn '{target}' nhưng chưa xác nhận được thẻ hiển thị trên Zalo (thử lại lần {attempt + 1})"

        return False, last_err

    def _is_label_popover_open(self) -> bool:
        if self._win_ctrl is not None:
            snaps = self._scan_popovers(max_nodes=1800, max_depth=24)
            if any(
                any(k in _norm_vi(_strip_pua(s.name)) for k in ("quản lý thẻ phân loại", "manage labels"))
                for s in snaps
                if s.name
            ):
                return True
        try:
            texts = [_norm_vi(x) for x in self._collect_texts(max_nodes=750, skip_aids=self.SKIP_BLOAT_AIDS)]
        except TypeError:
            texts = [_norm_vi(x) for x in self._collect_texts(max_nodes=750)]
        return any("quản lý thẻ phân loại" in x or "manage labels" in x for x in texts)

    # ------------------------------------------------------------------
    # Auto Delete Conversation ('Xóa hội thoại') when stranger blocks messages
    # ------------------------------------------------------------------
    def _find_blocked_conversation_point(
        self,
        l: int,
        t: int,
        b: int,
        expected_names: Tuple[str, ...],
    ) -> Optional[Tuple[int, int]]:
        """Positively locate the blocked stranger's conversation row in the left sidebar (#conversationListId)."""
        try:
            _wl, _wt, r, _wb = self._window_rect()
        except Exception:
            r = l + int(1280 * self._dpi)
        sb_right = self._sidebar_pane_right(l, r)
        conv_reg = (
            l + int(55 * self._dpi),
            t + int(115 * self._dpi),
            sb_right,
            max(t + int(260 * self._dpi), b - int(6 * self._dpi)),
        )
        snaps: List[UIElementSnapshot] = []
        if self._win_ctrl is not None:
            conv_list = self._find_control_bfs(
                ("conversationListId", "conversationList"),
                max_nodes=2500,
                max_depth=24,
                skip_aids=("messageView",),
            )
            if conv_list is not None and conv_list.control is not None:
                snaps = self._scan_from_control(conv_list.control, max_nodes=750, max_depth=20, region=conv_reg)
        if not snaps:
            try:
                snaps = self._scan_elements(max_nodes=850, max_depth=20, region=conv_reg, skip_aids=("messageView",))
            except TypeError:
                snaps = self._scan_elements(max_nodes=850, max_depth=20, region=conv_reg)

        if not snaps:
            return None

        row_tol = int(48 * self._dpi)
        blocked_snips = [
            s
            for s in snaps
            if any(
                mk in _norm_vi(_strip_pua(s.name))
                for mk in (
                    "bạn chưa thể gửi tin nhắn",
                    "chặn không nhận tin nhắn",
                    "không nhận tin nhắn từ người lạ",
                )
            )
        ]
        norm_targets = [
            _norm_vi(x)
            for x in expected_names
            if x and len(x.strip()) >= 2 and not any(mk in _norm_vi(x) for mk in self.SYSTEM_CHAT_MARKERS)
        ]
        name_matches = [
            s
            for s in snaps
            if norm_targets
            and not any(mk in _norm_vi(_strip_pua(s.name)) for mk in self.SYSTEM_CHAT_MARKERS)
            and self._sidebar_name_matches(_norm_vi(_strip_pua(s.name)), norm_targets)
        ]

        # Priority 1 (Gold standard): Sidebar row matching BOTH current customer's name AND blocked-stranger snippet!
        for ns in name_matches:
            if any(abs(bs.center[1] - ns.center[1]) <= row_tol for bs in blocked_snips):
                return ns.center

        # Priority 2: Sidebar row matching current customer's exact/truncated name (excluding Cloud/My Documents)
        if name_matches:
            return name_matches[0].center

        # Priority 3: Selected conversation item in sidebar ONLY if it ALSO carries a blocked snippet (or no target names exist)
        # Never accidentally match an unrelated adjacent personal chat auto-selected after deletion!
        for s in snaps:
            if s.control_type in ("ListItemControl", "DataItemControl", "GroupControl"):
                low = _norm_vi(_strip_pua(s.name))
                if any(mk in low for mk in self.SYSTEM_CHAT_MARKERS) or self.GROUP_CHAT_MEMBER_RE.search(low):
                    continue
                if norm_targets and not any(abs(bs.center[1] - s.center[1]) <= row_tol for bs in blocked_snips):
                    continue
                try:
                    sp = s.control.GetSelectionItemPattern()
                    if sp is not None and sp.IsSelected:
                        return s.center
                except Exception:
                    pass

        # Priority 4: Fresh blocked snippet ('vài giây' / '1 phút') right after send (never deletes stale older chats)
        fresh_snaps = [
            s
            for s in snaps
            if _norm_vi(_strip_pua(s.name)) in ("vài giây", "1 phút", "just now", "1 min")
        ]
        for bs in blocked_snips:
            if any(abs(fs.center[1] - bs.center[1]) <= row_tol for fs in fresh_snaps):
                return bs.center
        return None

    def _is_blocked_conversation_still_present(
        self,
        l: int,
        t: int,
        b: int,
        expected_names: Tuple[str, ...],
    ) -> bool:
        """Strictly verify whether the specific blocked conversation STILL exists in #conversationListId.

        Never returns True just because Zalo auto-selected a different adjacent conversation after deletion!
        """
        try:
            _wl, _wt, r, _wb = self._window_rect()
        except Exception:
            r = l + int(1280 * self._dpi)
        sb_right = self._sidebar_pane_right(l, r)
        conv_reg = (
            l + int(55 * self._dpi),
            t + int(115 * self._dpi),
            sb_right,
            max(t + int(260 * self._dpi), b - int(6 * self._dpi)),
        )
        snaps: List[UIElementSnapshot] = []
        if self._win_ctrl is not None:
            conv_list = self._find_control_bfs(
                ("conversationListId", "conversationList"),
                max_nodes=2500,
                max_depth=24,
                skip_aids=("messageView",),
            )
            if conv_list is not None and conv_list.control is not None:
                snaps = self._scan_from_control(conv_list.control, max_nodes=750, max_depth=20, region=conv_reg)
        if not snaps:
            try:
                snaps = self._scan_elements(max_nodes=850, max_depth=20, region=conv_reg, skip_aids=("messageView",))
            except TypeError:
                snaps = self._scan_elements(max_nodes=850, max_depth=20, region=conv_reg)
        if not snaps:
            return False

        norm_targets = [
            _norm_vi(x)
            for x in expected_names
            if x and len(x.strip()) >= 2 and not any(mk in _norm_vi(x) for mk in self.SYSTEM_CHAT_MARKERS)
        ]
        if norm_targets:
            for s in snaps:
                low = _norm_vi(_strip_pua(s.name))
                if not low or any(mk in low for mk in self.SYSTEM_CHAT_MARKERS):
                    continue
                if self._sidebar_name_matches(low, norm_targets):
                    return True
            return False

        # Fallback only when customer has no readable name: check for fresh blocked snippet
        row_tol = int(48 * self._dpi)
        blocked_snips = [
            s
            for s in snaps
            if any(
                mk in _norm_vi(_strip_pua(s.name))
                for mk in ("bạn chưa thể gửi tin nhắn", "chặn không nhận tin nhắn", "không nhận tin nhắn từ người lạ")
            )
        ]
        fresh_snaps = [
            s for s in snaps if _norm_vi(_strip_pua(s.name)) in ("vài giây", "1 phút", "just now", "1 min")
        ]
        return any(any(abs(fs.center[1] - bs.center[1]) <= row_tol for fs in fresh_snaps) for bs in blocked_snips)

    def _find_sidebar_row_more_point(self, l: int, t: int, b: int, row_y: int) -> Optional[Tuple[int, int]]:
        """Locate the hover '...' (More) button on a specific sidebar row inside #conversationListId."""
        try:
            _wl, _wt, r, _wb = self._window_rect()
        except Exception:
            r = l + int(1280 * self._dpi)
        sb_right = self._sidebar_pane_right(l, r)
        row_reg = (
            max(l + int(160 * self._dpi), sb_right - int(220 * self._dpi)),
            max(t + int(110 * self._dpi), row_y - int(28 * self._dpi)),
            sb_right,
            min(b, row_y + int(28 * self._dpi)),
        )
        snaps: List[UIElementSnapshot] = []
        if self._win_ctrl is not None:
            conv_list = self._find_control_bfs(
                ("conversationListId", "conversationList"),
                max_nodes=2500,
                max_depth=24,
                skip_aids=("messageView",),
            )
            if conv_list is not None and conv_list.control is not None:
                snaps = self._scan_from_control(conv_list.control, max_nodes=450, max_depth=20, region=row_reg)
        if not snaps:
            return None
        # Priority 1: Explicit More/Menu button or '...' icon on that row
        for s in snaps:
            aid_cls = f"{s.automation_id} {s.class_name}".lower()
            low = _norm_vi(_strip_pua(s.name))
            if (
                any(k in aid_cls for k in ("more", "menu", "conv-action"))
                or low in ("thêm", "more", "tùy chọn", "...")
                or (s.control_type == "ButtonControl" and int(12 * self._dpi) <= s.width <= int(48 * self._dpi))
            ):
                return s.center
        # Priority 2: Timestamp slot ('vài giây' / '1 phút') where Zalo swaps in the '...' More button on hover
        for s in snaps:
            low = _norm_vi(_strip_pua(s.name))
            if low in ("vài giây", "1 phút", "just now", "1 min"):
                return s.center
        return None

    DELETE_CONFIRM_BODY_MARKERS = (
        "toàn bộ nội dung trò chuyện",
        "toàn bộ nội dung",
        "bạn có chắc chắn muốn xóa",
        "chắc chắn muốn xóa",
        "sẽ bị xóa vĩnh viễn",
        "lịch sử trò chuyện",
        "lịch sử trò chuyền",
        "xóa lịch sử",
        "không thể khôi phục",
        "delete this chat",
        "permanently deleted",
    )
    DELETE_CONFIRM_GROUP_DANGER_MARKERS = (
        "giải tán nhóm",
        "rời nhóm",
        "delete group",
        "leave group",
    )

    def _find_delete_confirm_button(self, modal_snaps: List[UIElementSnapshot]) -> Optional[UIElementSnapshot]:
        """Locate the red 'Xóa' confirmation button in Zalo's delete dialog — NEVER matching the top 'Xác nhận' title!

        Zalo PC 26.11.12 confirmation dialog structure:
          Header (top-left):  'Xác nhận'  (FORBIDDEN — modal title, not a button!)
          Body (middle):      'Toàn bộ nội dung trò chuyện sẽ bị xóa vĩnh viễn. Bạn có chắc chắn muốn xóa?'
          Footer (bottom):    ['Không']   ['Xóa'] (red button to the right of 'Không')
        """
        if not modal_snaps:
            return None

        valid_snaps = [s for s in modal_snaps if s.width > 0 and s.height > 0]
        if not valid_snaps:
            valid_snaps = list(modal_snaps)

        # Anchor 1: Confirmation body text ('Toàn bộ nội dung trò chuyện sẽ bị xóa vĩnh viễn...')
        body_snap: Optional[UIElementSnapshot] = None
        for s in valid_snaps:
            low = _norm_vi(_strip_pua(s.name))
            if low and any(mk in low for mk in self.DELETE_CONFIRM_BODY_MARKERS):
                body_snap = s
                break

        ys_top = [s.rect[1] for s in valid_snaps if s.height > 0]
        ys_bot = [s.rect[3] for s in valid_snaps if s.height > 0]
        modal_mid_y = ((min(ys_top) + max(ys_bot)) // 2) if (ys_top and ys_bot) else 0
        body_y_min = body_snap.rect[1] if body_snap is not None else 0
        body_y_bot = body_snap.rect[3] if body_snap is not None else 0

        def _is_button_sized(s: UIElementSnapshot) -> bool:
            return s.width <= int(260 * self._dpi) and s.height <= int(90 * self._dpi)

        def _pick_best(cands: List[UIElementSnapshot]) -> Optional[UIElementSnapshot]:
            sized = [c for c in cands if _is_button_sized(c)] or list(cands)
            if not sized:
                return None
            type_rank = {"ButtonControl": 0, "GroupControl": 1, "TextControl": 2}
            sized.sort(
                key=lambda s: (
                    type_rank.get(s.control_type, 3),
                    -s.rect[1],
                    -s.rect[0],
                    s.width * s.height,
                )
            )
            return sized[0]

        # Anchor 2: Cancel button ('Không' / 'Hủy' / 'Cancel') in the lower section of the dialog
        cancel_cands = [
            s
            for s in valid_snaps
            if _norm_vi(_strip_pua(s.name)) in ("không", "hủy", "huỷ", "cancel")
            and _is_button_sized(s)
            and (body_snap is None or s.center[1] >= body_y_min)
        ]
        cancel_snap = _pick_best(cancel_cands)

        row_tol = int(28 * self._dpi)
        delete_labels = ("xóa", "xoá", "delete")

        # Tier 1 (Gold standard): Exact 'Xóa' / 'Delete' on the SAME horizontal row & to the RIGHT of 'Không'/'Hủy'
        if cancel_snap is not None:
            same_row_del = [
                s
                for s in valid_snaps
                if _norm_vi(_strip_pua(s.name)) in delete_labels
                and abs(s.center[1] - cancel_snap.center[1]) <= row_tol
                and s.center[0] > cancel_snap.center[0]
            ]
            if same_row_del:
                return _pick_best(same_row_del)

        # Tier 2: Exact 'Xóa' / 'Delete' strictly BELOW body text (or lower half of modal)
        lower_del = [
            s
            for s in valid_snaps
            if _norm_vi(_strip_pua(s.name)) in delete_labels
            and (
                (body_snap is not None and s.center[1] > body_y_min)
                or (body_snap is None and (cancel_snap is None or abs(s.center[1] - cancel_snap.center[1]) <= int(40 * self._dpi)))
            )
        ]
        if lower_del:
            return _pick_best(lower_del)

        # Tier 3: Alternative footer confirm labels ('Xác nhận' / 'Đồng ý' / 'Xóa hội thoại') — STRICTLY BELOW body text
        # so the top-left modal title 'Xác nhận' is 100% IMPOSSIBLE to match!
        alt_labels = ("xác nhận", "đồng ý", "ok", "yes", "xóa hội thoại", "xoá hội thoại")
        if cancel_snap is not None:
            same_row_alt = [
                s
                for s in valid_snaps
                if _norm_vi(_strip_pua(s.name)) in alt_labels
                and abs(s.center[1] - cancel_snap.center[1]) <= row_tol
                and s.center[0] > cancel_snap.center[0]
            ]
            if same_row_alt:
                return _pick_best(same_row_alt)

        if body_snap is not None:
            below_body_alt = [
                s
                for s in valid_snaps
                if _norm_vi(_strip_pua(s.name)) in alt_labels
                and s.rect[1] >= body_y_bot - int(4 * self._dpi)
            ]
            if below_body_alt:
                return _pick_best(below_body_alt)
        else:
            # Simplified mock modal without body text: only accept ButtonControl in lower half
            lower_btn_alt = [
                s
                for s in valid_snaps
                if s.control_type == "ButtonControl"
                and _norm_vi(_strip_pua(s.name)) in alt_labels
                and s.center[1] >= modal_mid_y
            ]
            if lower_btn_alt:
                return _pick_best(lower_btn_alt)

        # Tier 4 (Geometric fallback): If 'Không' + delete body exist, grab the button immediately right of 'Không'
        # even if Chromium UIA exposed an empty Name on the red danger button!
        if cancel_snap is not None and body_snap is not None:
            right_btns = [
                s
                for s in valid_snaps
                if s is not cancel_snap
                and abs(s.center[1] - cancel_snap.center[1]) <= int(24 * self._dpi)
                and (cancel_snap.rect[2] - int(6 * self._dpi)) <= s.rect[0] <= (cancel_snap.rect[2] + int(90 * self._dpi))
                and int(24 * self._dpi) <= s.width <= int(180 * self._dpi)
                and int(20 * self._dpi) <= s.height <= int(68 * self._dpi)
                and _norm_vi(_strip_pua(s.name)) not in ("không", "hủy", "huỷ", "cancel", "đóng", "close")
            ]
            if right_btns:
                return _pick_best(right_btns)

        return None

    def _scan_delete_confirm_modal(self) -> List[UIElementSnapshot]:
        """Scan Zalo's delete-conversation confirmation dialog across ModalV1 (#zl-modal), ModalV2, and ConfirmManagerV2 (zl-dlg)."""
        modal_snaps = self._scan_modal(max_nodes=1200, max_depth=26)
        if modal_snaps:
            joined = " | ".join(_norm_vi(_strip_pua(s.name)) for s in modal_snaps if s.name)
            if any(k in joined for k in self.DELETE_CONFIRM_GROUP_DANGER_MARKERS):
                return modal_snaps
            if self._find_delete_confirm_button(modal_snaps) is not None:
                return modal_snaps
            if self._win_ctrl is None:
                return modal_snaps

        if self._win_ctrl is not None:
            confirm_markers = self.DELETE_CONFIRM_BODY_MARKERS + ("xóa hội thoại", "xoá hội thoại")
            for reg in (self._modal_region(), None):
                portal_snaps = self._scan_popovers(max_nodes=2600, max_depth=28, region=reg)
                if not portal_snaps:
                    continue
                joined = " | ".join(_norm_vi(_strip_pua(s.name)) for s in portal_snaps if s.name)
                if any(k in joined for k in self.DELETE_CONFIRM_GROUP_DANGER_MARKERS):
                    return portal_snaps
                if any(k in joined for k in confirm_markers) and self._find_delete_confirm_button(portal_snaps) is not None:
                    return portal_snaps
        return []

    def _is_delete_confirm_modal_open(self) -> bool:
        if self._win_ctrl is not None:
            return bool(self._scan_delete_confirm_modal())
        return bool(self._is_zl_modal_open())

    def _wait_delete_confirm_modal_closed(self, timeout_s: float = 0.85) -> bool:
        """Poll until the delete confirmation dialog disappears."""
        steps = max(2, int(round(timeout_s / 0.22)))
        for _ in range(steps):
            self._sleep(0.22)
            if not self._is_delete_confirm_modal_open():
                return True
        return not self._is_delete_confirm_modal_open()

    def delete_active_conversation(self, target_name: str = "") -> Tuple[bool, str]:
        """Right-click the blocked stranger's conversation in sidebar -> 'Xóa hội thoại' -> confirm 'Xóa' -> VERIFY gone!

        HARD SAFETY GUARD: NEVER deletes any Group Chat, Community, Cloud, My Documents, or OA!
        """
        self._check_abort()
        is_safe, safety_err, active_title = self._inspect_active_chat_safety()
        if not is_safe:
            self._log(f"  -> 🛑 CHẶN XÓA HỘI THOẠI: {safety_err}")
            return False, f"An toàn: {safety_err}"

        l, t, r, b = self._window_rect()
        # In compact 1-pane mode, uncover sidebarNav via Back (\uec06) AFTER safety check passes so sidebar row can be deleted!
        if self._is_compact_layout():
            self._ensure_compact_sidebar_visible()
        sb_right = self._sidebar_pane_right(l, r)
        menu_reg = (l + int(40 * self._dpi), t + int(70 * self._dpi), max(sb_right, min(r, l + int(520 * self._dpi))), b)
        del_targets = ("xóa hội thoại", "xoá hội thoại", "delete conversation")
        last_err = "Không xác định chính xác dòng hội thoại bị chặn để xóa (bỏ qua an toàn)"

        for full_try in range(2):
            pt = self._find_blocked_conversation_point(l, t, b, (active_title, target_name))
            if pt is None:
                if full_try > 0:
                    return True, "Đã xóa hội thoại chặn người lạ"
                return False, last_err

            # Step 1: Open conversation menu on the blocked stranger's row:
            #   Attempt 0: Right-click + WM_CONTEXTMENU(screen_x, screen_y) on the exact row
            #   Attempt 1: Hover row -> Left-click the row's '...' (More) button fallback (100% pure left-click!)
            del_item = None
            for attempt in range(2):
                if attempt == 0:
                    self._click_point(pt[0], pt[1], button="right")
                    self._sleep(0.55)
                else:
                    self._hover_point(pt[0], pt[1])
                    self._sleep(0.28)
                    more_pt = self._find_sidebar_row_more_point(l, t, b, pt[1])
                    if more_pt is not None:
                        self._click_point(more_pt[0], more_pt[1], button="left")
                    else:
                        self._click_point(pt[0], pt[1], button="right")
                    self._sleep(0.6)
                if self._win_ctrl is not None:
                    pop_snaps = self._scan_popovers(max_nodes=1800, max_depth=24, region=menu_reg)
                    del_item = self._find_in_snaps(pop_snaps, del_targets)
                if del_item is None:
                    del_item = (
                        self._find_best_control(del_targets, region=menu_reg, max_nodes=850)
                        or self._find_best_control(del_targets, max_nodes=850)
                    )
                if del_item is not None:
                    break
            if del_item is None:
                self._press_zalo_key(VK_ESCAPE)
                last_err = "Không thấy mục 'Xóa hội thoại' trong menu chuột phải"
                continue

            # Step 2: Click 'Xóa hội thoại' and WAIT until confirmation modal ACTUALLY opens!
            self._click_popover_item(del_item)
            modal_snaps: List[UIElementSnapshot] = []
            for _ in range(4):
                self._sleep(0.35)
                modal_snaps = self._scan_delete_confirm_modal()
                if modal_snaps:
                    break

            # Fallback clicks if context menu item didn't open the confirmation modal on the first click
            if not modal_snaps and self._use_bg_win32():
                if del_item.control is not None and self._invoke_uia_control(del_item.control, allow_legacy_default=True):
                    self._sleep(0.55)
                    modal_snaps = self._scan_delete_confirm_modal()
                if not modal_snaps:
                    bg_click_at(self._hwnd, *del_item.center, button="left", activate=True)
                    self._sleep(0.55)
                    modal_snaps = self._scan_delete_confirm_modal()

            if not modal_snaps:
                # Never silently claim success unless the row actually disappeared from sidebar!
                self._press_zalo_key(VK_ESCAPE)
                if self._win_ctrl is not None:
                    self._sleep(0.45)
                    if not self._is_blocked_conversation_still_present(l, t, b, (active_title, target_name)):
                        return True, "Đã xóa hội thoại chặn người lạ"
                last_err = "Đã bấm 'Xóa hội thoại' nhưng hộp thoại xác nhận chưa mở"
                continue

            # Let Zalo's modal zoomIn animation finish completely before reading final button coordinates!
            if self._win_ctrl is not None:
                self._sleep(0.28)
                settled = self._scan_delete_confirm_modal()
                if settled:
                    modal_snaps = settled

            modal_joined = " | ".join(_norm_vi(_strip_pua(s.name)) for s in modal_snaps if s.name)
            # Extra safety: NEVER confirm if modal says 'giải tán nhóm' or 'rời nhóm'!
            if any(k in modal_joined for k in self.DELETE_CONFIRM_GROUP_DANGER_MARKERS):
                self._clear_modals()
                return False, "An toàn: Phát hiện hộp thoại xóa nhóm — đã hủy xóa!"

            # Step 3: Strictly locate the red 'Xóa' confirm button (NEVER top-left 'Xác nhận' title!)
            confirm_btn = self._find_delete_confirm_button(modal_snaps)
            if confirm_btn is None:
                self._clear_modals()
                last_err = "Không tìm thấy nút xác nhận 'Xóa' trong hộp thoại xóa hội thoại"
                continue

            self._log(
                f"  -> Hộp thoại xác nhận đã mở -> bấm nút '{confirm_btn.name or 'Xóa'}' "
                f"({confirm_btn.control_type} @ {confirm_btn.center})..."
            )

            # Escalate across 5 zero-mouse-steal click channels, stopping IMMEDIATELY once modal closes!
            # Channel 1: Silent left-click (activate=False) — proven reliable on Zalo popovers/dialogs without focus disruption
            if self._use_bg_win32():
                bg_click_at(self._hwnd, *confirm_btn.center, button="left", activate=False)
            else:
                self._click_snapshot(confirm_btn)
            modal_closed = self._wait_delete_confirm_modal_closed(0.85)

            # Channel 2: Native Chromium UIA InvokePattern / LegacyIAccessible.DoDefaultAction on button or parent z--btn--v2
            if not modal_closed and self._use_bg_win32():
                fresh_snaps = self._scan_delete_confirm_modal()
                fresh_btn = self._find_delete_confirm_button(fresh_snaps) or confirm_btn
                confirm_btn = fresh_btn
                if confirm_btn.control is not None and self._invoke_uia_control(confirm_btn.control, allow_legacy_default=True):
                    modal_closed = self._wait_delete_confirm_modal_closed(0.85)

            # Channel 3: Background left-click with WM_ACTIVATE + WM_SETFOCUS
            if not modal_closed and self._use_bg_win32():
                bg_click_at(self._hwnd, *confirm_btn.center, button="left", activate=True)
                modal_closed = self._wait_delete_confirm_modal_closed(0.85)

            # Channel 4: Direct click on Chromium's child Chrome_RenderWidgetHostHWND (if distinct from top-level HWND)
            if not modal_closed and self._use_bg_win32():
                render_hwnd = find_render_child_hwnd(self._hwnd)
                if render_hwnd and render_hwnd != self._hwnd:
                    bg_click_at(render_hwnd, *confirm_btn.center, button="left", activate=False)
                    modal_closed = self._wait_delete_confirm_modal_closed(0.8)

            # Channel 5: Enter key fallback only while confirm dialog is still open
            if not modal_closed:
                self._press_zalo_key(VK_RETURN)
                modal_closed = self._wait_delete_confirm_modal_closed(0.7)

            if not modal_closed:
                self._clear_modals()
                last_err = (
                    f"Đã bấm nút '{confirm_btn.name or 'Xóa'}' ({confirm_btn.control_type}) "
                    "nhưng hộp thoại xác nhận chưa đóng"
                )
                continue

            if self._win_ctrl is None:
                return True, "Đã xóa hội thoại chặn người lạ"

            # Step 4: Poll up to 2.4s to VERIFY the blocked conversation ACTUALLY vanished from #conversationListId!
            deleted_confirmed = False
            for _ in range(6):
                self._sleep(0.4)
                if not self._is_blocked_conversation_still_present(l, t, b, (active_title, target_name)):
                    deleted_confirmed = True
                    break

            if deleted_confirmed:
                self._log("  -> ✅ Đã xác nhận hội thoại chặn người lạ đã bị xóa khỏi Zalo!")
                return True, "Đã xóa hội thoại chặn người lạ"
            last_err = "Đã bấm xác nhận xóa nhưng hội thoại vẫn còn trên Zalo"

        return False, last_err

    # ------------------------------------------------------------------
    # Step 4 & 5: Save Contact Name + Phone (Alias) & Auto Add Friend
    # ------------------------------------------------------------------
    def _find_header_avatar_snapshot(self) -> Optional[UIElementSnapshot]:
        """Locate the clickable chat header avatar (Zalo 26.x id='ava_chat_box_view') via native UIA first."""
        # Tier 0: Direct native AutomationId lookup (instant, bypasses depth/node limits)
        ava = self._find_by_automation_id("ava_chat_box_view", max_depth=28)
        if ava is not None:
            return ava

        hdr = self._find_by_automation_id("header", max_depth=28)
        if hdr is not None:
            if hdr.control is not None and self._win_ctrl is not None:
                hdr_snaps = self._scan_from_control(hdr.control, max_nodes=250, max_depth=14)
                inner_ava = next((s for s in hdr_snaps if s.automation_id == "ava_chat_box_view"), None)
                if inner_ava is not None:
                    return inner_ava
                for s in hdr_snaps:
                    if (
                        s.control_type in ("ImageControl", "ButtonControl")
                        and hdr.rect[0] <= s.rect[0] <= hdr.rect[0] + int(95 * self._dpi)
                        and int(24 * self._dpi) <= s.width <= int(76 * self._dpi)
                        and int(24 * self._dpi) <= s.height <= int(76 * self._dpi)
                    ):
                        return s
            return hdr

        l, t, r, b = self._window_rect()
        chat_left = self._chat_pane_left(l, r)
        header_reg = (chat_left, t, r - int(60 * self._dpi), t + int(135 * self._dpi))
        snaps = self._scan_ui(max_nodes=750, region=header_reg)
        ava2 = next((s for s in snaps if s.automation_id == "ava_chat_box_view"), None)
        if ava2 is not None:
            return ava2
        return next((s for s in snaps if s.automation_id == "header"), None)

    def _open_profile_from_chat_header(self) -> bool:
        """Open the active contact's Profile Modal ('Thông tin tài khoản') from the chat header."""
        if self._is_profile_modal_open():
            return True

        l, t, r, b = self._window_rect()
        attempts: List[Tuple[str, Tuple[int, int]]] = []

        # Tier 1: Exact Zalo DOM id='ava_chat_box_view' or left avatar slot inside id='header'
        ava_or_hdr = self._find_header_avatar_snapshot()
        if ava_or_hdr is not None:
            if self._use_bg_win32() and ava_or_hdr.automation_id == "ava_chat_box_view" and ava_or_hdr.control is not None:
                if self._invoke_uia_control(ava_or_hdr.control, allow_legacy_default=True):
                    if self._wait_until(self._is_profile_modal_open, 0.85, 0.14):
                        return True
            if ava_or_hdr.automation_id == "header":
                attempts.append((
                    "header_left",
                    (ava_or_hdr.rect[0] + int(36 * self._dpi), (ava_or_hdr.rect[1] + ava_or_hdr.rect[3]) // 2),
                ))
            else:
                attempts.append(("ava_chat_box_view", ava_or_hdr.center))

        # Tier 2: Calibrated avatar point
        cal = self._rel_to_abs("chat_header_avatar")
        if cal:
            attempts.append(("calibrated", cal))

        # Tier 3: Relative to chat header tag/stranger anchor or default offset
        chat_left = self._chat_pane_left(l, r)
        hdr_right = min(r, max(chat_left + int(90 * self._dpi), r - int(80 * self._dpi)))
        header_reg = (chat_left, t, hdr_right, t + int(130 * self._dpi))
        anchor = self._find_best_control(
            ("phân loại", "người lạ") + self.HEADER_TAG_GLYPHS,
            region=header_reg,
            max_nodes=600,
        )
        if anchor is not None:
            attempts.append(("anchor_left", (max(chat_left + int(24 * self._dpi), anchor.rect[0] - int(36 * self._dpi)), t + int(56 * self._dpi))))
        attempts.append(("default_offset", (chat_left + int(75 * self._dpi), t + int(56 * self._dpi))))

        tried_pts: List[Tuple[int, int]] = []
        for _tag, pt in attempts:
            if any(abs(pt[0] - px) <= 8 and abs(pt[1] - py) <= 8 for px, py in tried_pts):
                continue
            tried_pts.append(pt)
            self._click_point(*pt)
            if self._wait_until(self._is_profile_modal_open, 0.90, 0.16):
                return True
        return False

    def _find_edit_alias_in_snaps(self, snaps: List[UIElementSnapshot]) -> Optional[UIElementSnapshot]:
        """Find Zalo's edit-alias pencil button inside a snapshot list by AutomationId, PUA glyph, or text."""
        for s in snaps:
            aid_low = (s.automation_id or "").lower()
            if "editalias" in aid_low or "edit_alias" in aid_low:
                return s
        for glyph in self.EDIT_ALIAS_GLYPHS:
            for s in snaps:
                if glyph in (s.name or ""):
                    return s

        targets = ("đặt tên gợi nhớ", "chỉnh sửa", "sửa tên gợi nhớ")
        for s in snaps:
            low = _norm_vi(_strip_pua(s.name))
            if low in targets:
                return s
        for s in snaps:
            low = _norm_vi(_strip_pua(s.name))
            if any(t in low for t in ("đặt tên gợi nhớ", "chỉnh sửa")):
                return s
        return None

    def _find_edit_alias_control(self, region: Tuple[int, int, int, int], max_nodes: int = 900) -> Optional[UIElementSnapshot]:
        """Find Zalo's edit-alias pencil button in a given region."""
        snaps = self._scan_ui(max_nodes=max_nodes, max_depth=24, region=region)
        return self._find_edit_alias_in_snaps(snaps)

    def _click_profile_edit_alias_button(self) -> bool:
        """Click the 'Đặt tên gợi nhớ' pencil icon inside open Profile Modal (zl-modal) via glyph, text, or geometry."""
        modal_snaps = self._scan_modal(max_nodes=1400, max_depth=26)

        # 1) Direct glyph (\ueaee = Edit_1_24_Line) / AutomationId / 'Chỉnh sửa'
        edit_btn = self._find_edit_alias_in_snaps(modal_snaps)
        if edit_btn is not None:
            if self._use_bg_win32() and edit_btn.control is not None:
                if self._invoke_uia_control(edit_btn.control, allow_legacy_default=True):
                    if self._wait_until(self._is_alias_popup_open, 0.65, 0.14):
                        return True
            self._click_snapshot(edit_btn)
            if self._wait_until(self._is_alias_popup_open, 0.65, 0.14):
                return True
            if self._use_bg_win32():
                bg_click_at(self._hwnd, *edit_btn.center, button="left", activate=False)
                if self._wait_until(self._is_alias_popup_open, 0.65, 0.14):
                    return True

        # 2) Geometric detection right next to customer displayName in pi-mini-info-section
        # In Zalo 26.11.12 DOM: <div class="truncate">{name}</div> + <div class="ml-8 ... small icon-only" data-id="btn_UserProfile_EditAlias">
        name_snap = self._find_profile_name_snapshot(modal_snaps)
        if name_snap is not None:
            ny = name_snap.center[1]
            # First check any small UIA sibling button right of name_snap on the same row
            right_btns = [
                s for s in modal_snaps
                if s is not name_snap
                and abs(s.center[1] - ny) <= int(22 * self._dpi)
                and (name_snap.rect[2] - int(4 * self._dpi)) <= s.rect[0] <= (name_snap.rect[2] + int(85 * self._dpi))
                and int(12 * self._dpi) <= s.width <= int(48 * self._dpi)
                and int(12 * self._dpi) <= s.height <= int(48 * self._dpi)
            ]
            if right_btns:
                # Rightmost small button on the name row is btn_UserProfile_EditAlias (even if a badge sits before it)
                right_btns.sort(key=lambda s: s.rect[2], reverse=True)
                self._click_snapshot(right_btns[0])
                self._sleep(0.55)
                if self._is_alias_popup_open():
                    return True

            # Direct CSS offset fallback: ml-8 (8px) + half of 24px button (12px) = +20px right of name edge
            self._click_point(name_snap.rect[2] + int(20 * self._dpi), ny)
            self._sleep(0.55)
            if self._is_alias_popup_open():
                return True

        return False

    def _submit_open_alias_dialog(self, alias_name: str) -> Tuple[bool, str]:
        """Type alias_name into the open 'Đặt tên gợi nhớ' modal (zl-modal), confirm, and verify outcome."""
        target_alias = alias_name.strip()
        modal_reg = self._modal_region()
        modal_snaps = self._scan_modal(max_nodes=1200, max_depth=26)

        alias_edit = (
            self._find_in_snaps(modal_snaps, ("",), control_types=("EditControl",), exact_first=False)
            or self._find_best_control(("",), control_types=("EditControl",), region=modal_reg, exact_first=False, max_nodes=650)
        )
        self._fill_input_text(alias_edit, target_alias)
        self._sleep(0.25)

        save_btn = (
            self._find_in_snaps(modal_snaps, ("xác nhận", "lưu"))
            or self._find_best_control(("xác nhận", "lưu"), region=modal_reg, max_nodes=650)
        )
        if save_btn is not None:
            self._click_snapshot(save_btn)
        else:
            self._press_zalo_key(VK_RETURN)

        popup_closed = self._wait_until(lambda: not self._is_alias_popup_open(), 0.90, 0.16)
        win_txt = " | ".join(self._collect_texts(max_nodes=650)).lower()

        if any(m in win_txt for m in self.ALIAS_UNSUPPORTED_MARKERS):
            self._clear_modals()
            return False, "Zalo chặn đổi tên người lạ (đã lưu sổ danh bạ)"
        if any(m in win_txt for m in self.ALIAS_LIMIT_MARKERS):
            self._clear_modals()
            return False, "Đạt giới hạn đổi tên gợi nhớ (đã lưu sổ danh bạ)"
        if any(m in win_txt for m in self.ALIAS_DISABLED_MARKERS):
            self._clear_modals()
            return False, "Tính năng tên gợi nhớ tạm khóa (đã lưu sổ danh bạ)"
        if any(m in win_txt for m in self.ALIAS_SUCCESS_MARKERS):
            return True, f"Đã lưu: {target_alias}"

        # If alias dialog is still open (click didn't submit), press Enter once more and recheck
        if not popup_closed:
            self._press_zalo_key(VK_RETURN)
            popup_closed = self._wait_until(lambda: not self._is_alias_popup_open(), 0.80, 0.16)
            win_txt = " | ".join(self._collect_texts(max_nodes=650)).lower()
            if any(m in win_txt for m in self.ALIAS_UNSUPPORTED_MARKERS):
                self._clear_modals()
                return False, "Zalo chặn đổi tên người lạ (đã lưu sổ danh bạ)"
            if any(m in win_txt for m in self.ALIAS_LIMIT_MARKERS):
                self._clear_modals()
                return False, "Đạt giới hạn đổi tên gợi nhớ (đã lưu sổ danh bạ)"
            if not popup_closed:
                self._clear_modals()
                return False, "Chưa xác nhận được lưu tên trên Zalo (đã lưu sổ danh bạ)"

        return True, f"Đã lưu: {target_alias}"

    def save_alias(self, alias_name: str, profile_already_open: bool = False) -> Tuple[bool, str]:
        """Save contact alias ('Tên Khách + SĐT') in Zalo 'Đặt tên gợi nhớ' via 3 resilient strategies."""
        target_alias = (alias_name or "").strip()
        if not target_alias:
            return False, "Thiếu tên gợi nhớ"

        self._check_abort()
        if not profile_already_open and self._win_ctrl is not None:
            is_safe, safety_err, active_title = self._inspect_active_chat_safety()
            if not is_safe:
                self._log(f"  -> 🛑 CHẶN ĐẶT TÊN GỢI NHỚ: {safety_err}")
                return False, f"An toàn: {safety_err}"
        else:
            active_title = self._extract_active_chat_title(self._scan_active_chat_header()) if self._win_ctrl is not None else ""
        l, t, r, b = self._window_rect()
        alias_opened = False

        # Strategy 1: Open Profile Modal (zl-modal) -> click pencil icon (\ueaee / 'Chỉnh sửa' / geometric next to name)
        if profile_already_open or self._is_profile_modal_open() or self._open_profile_from_chat_header():
            alias_opened = self._click_profile_edit_alias_button()
            if alias_opened:
                self._log(f"  -> Đã mở 'Đặt tên gợi nhớ' (từ Hồ sơ Zalo) -> lưu: {target_alias}")

        # Strategy 2: Always-visible [✏️] edit pencil inside right-hand 'Thông tin hội thoại' panel (zero hover needed!)
        if not alias_opened and self._win_ctrl is not None and not self._is_compact_layout():
            if self._is_profile_modal_open():
                self._clear_modals()
                self._sleep(0.25)
            rp_left = max(l + int(240 * self._dpi), r - int(410 * self._dpi))
            if rp_left < r - int(80 * self._dpi):
                rp_reg = (
                    rp_left,
                    t + int(60 * self._dpi),
                    r,
                    t + int(360 * self._dpi),
                )
                rp_snaps = self._scan_popovers(max_nodes=1200, max_depth=24, region=rp_reg)
                rp_edit = self._find_edit_alias_in_snaps(rp_snaps)
                if rp_edit is not None:
                    self._click_snapshot(rp_edit)
                    self._sleep(0.55)
                    alias_opened = self._is_alias_popup_open()
                    if not alias_opened and self._use_bg_win32():
                        bg_click_at(self._hwnd, *rp_edit.center, button="left", activate=True)
                        self._sleep(0.55)
                        alias_opened = self._is_alias_popup_open()
                if not alias_opened and active_title:
                    # Geometric fallback: [✏️] sits right next to contact display name in 'Thông tin hội thoại'
                    title_norm = _norm_vi(active_title)
                    rp_name = next(
                        (
                            s for s in rp_snaps
                            if s.rect[1] >= t + int(110 * self._dpi)
                            and _norm_vi(_strip_pua(s.name)) == title_norm
                        ),
                        None,
                    )
                    if rp_name is not None:
                        self._click_point(rp_name.rect[2] + int(22 * self._dpi), rp_name.center[1])
                        self._sleep(0.55)
                        alias_opened = self._is_alias_popup_open()
                if alias_opened:
                    self._log(f"  -> Đã mở 'Đặt tên gợi nhớ' (từ Thông tin hội thoại) -> lưu: {target_alias}")

        # Strategy 3: Hover over chat header title (.main-title-container:hover > .edit-icon = \uebc4)
        if not alias_opened:
            if self._is_profile_modal_open():
                self._clear_modals()
                self._sleep(0.25)
            ava_or_hdr = self._find_header_avatar_snapshot()
            chat_left = self._chat_pane_left(l, r)
            hdr_right = min(r, max(chat_left + int(90 * self._dpi), r - int(80 * self._dpi)))
            header_reg = (chat_left, t, hdr_right, t + int(115 * self._dpi))
            if ava_or_hdr is not None:
                if ava_or_hdr.automation_id == "ava_chat_box_view":
                    hover_x = ava_or_hdr.rect[2] + int(65 * self._dpi)
                    hover_y = ava_or_hdr.rect[1] + int(18 * self._dpi)
                else:
                    hover_x = ava_or_hdr.rect[0] + int(115 * self._dpi)
                    hover_y = ava_or_hdr.rect[1] + int(24 * self._dpi)
            else:
                hover_x = chat_left + int(140 * self._dpi)
                hover_y = t + int(46 * self._dpi)
            self._hover_point(hover_x, hover_y)
            self._sleep(0.35)
            hdr_edit = None
            hdr_snap = self._find_by_automation_id("header", max_depth=28)
            if hdr_snap is not None and hdr_snap.control is not None and self._win_ctrl is not None:
                hdr_snaps = self._scan_from_control(hdr_snap.control, max_nodes=300, max_depth=18)
                hdr_edit = self._find_edit_alias_in_snaps(hdr_snaps)
            if hdr_edit is None:
                hdr_edit = self._find_edit_alias_control(header_reg, max_nodes=900)
            if hdr_edit is not None:
                self._click_snapshot(hdr_edit)
                self._sleep(0.55)
                alias_opened = self._is_alias_popup_open()
                if alias_opened:
                    self._log(f"  -> Đã mở 'Đặt tên gợi nhớ' (từ Header chat) -> lưu: {target_alias}")

        # Strategy 4: Switch to Messages tab (Alt+1) -> Right-click exact active conversation -> 'Đặt tên gợi nhớ'
        if not alias_opened:
            if self._is_compact_layout():
                self._ensure_compact_sidebar_visible()
            else:
                self._send_zalo_hotkey(VK_MENU, VK_1)
                self._sleep(0.3)
            conv_pt = self._find_active_conv_point(l, t, b, expected_names=(active_title,))
            if conv_pt is not None:
                self._click_point(conv_pt[0], conv_pt[1], button="right")
                self._sleep(0.5)
                ctx_snaps = self._scan_popovers(max_nodes=1600, max_depth=24) if self._win_ctrl is not None else []
                ctx_alias = (
                    self._find_in_snaps(ctx_snaps, ("đặt tên gợi nhớ",))
                    or self._find_best_control(("đặt tên gợi nhớ",), max_nodes=900)
                )
                if ctx_alias is not None:
                    self._click_popover_item(ctx_alias)
                    self._sleep(0.55)
                    alias_opened = self._is_alias_popup_open()
                    if alias_opened:
                        self._log(f"  -> Đã mở 'Đặt tên gợi nhớ' (từ Menu hội thoại) -> lưu: {target_alias}")
                else:
                    self._press_zalo_key(VK_ESCAPE)
                    self._sleep(0.15)

        if not alias_opened:
            return False, "Không mở được ô Đặt tên gợi nhớ trên Zalo (đã lưu sổ danh bạ)"

        return self._submit_open_alias_dialog(target_alias)

    def _add_friend_from_open_modal_or_banner(self, friend_greeting: str) -> str:
        """Send or accept friend request via open Profile Modal (zl-modal) or chat stranger banner."""
        l, t, r, b = self._window_rect()
        modal_reg = self._modal_region()

        profile_open = self._is_profile_modal_open() or self._open_profile_from_chat_header()
        if profile_open:
            modal_snaps = self._scan_modal(max_nodes=1200, max_depth=26)
            accept_btn = self._find_in_snaps(modal_snaps, ("đồng ý", "chấp nhận"))
            if accept_btn is not None:
                self._click_snapshot(accept_btn)
                self._sleep(0.8)
                return "Đã đồng ý kết bạn"

            modal_texts = " | ".join(s.name for s in modal_snaps if s.name).lower()
            if any(k in modal_texts for k in ("thu hồi lời mời", "hủy kết bạn", "đã gửi yêu cầu", "đã gửi lời mời")):
                return "Đã gửi lời mời trước đó"

            add_btn = self._find_in_snaps(modal_snaps, ("kết bạn", "gửi kết bạn"))
            if add_btn is not None:
                return self._confirm_add_friend_modal(add_btn, friend_greeting, modal_reg)

            if self._find_in_snaps(modal_snaps, ("gọi điện", "call")) is not None:
                return "Đã là bạn bè"

            # Close modal before attempting banner fallback
            self._clear_modals()
            self._sleep(0.2)

        # Fallback Strategy 2: Stranger banner inside chat pane (do NOT skip messageView!)
        chat_left = self._chat_pane_left(l, r)
        banner_reg = (chat_left, t + int(60 * self._dpi), r, t + int(250 * self._dpi))
        banner_texts = " | ".join(
            self._collect_texts(
                max_nodes=450,
                region=banner_reg,
                skip_aids=("conversationListId", "conversationList"),
            )
        ).lower()
        if "đã gửi yêu cầu kết bạn" in banner_texts:
            return "Đã gửi lời mời trước đó"

        banner_accept = self._find_best_control(
            ("đồng ý", "chấp nhận"),
            region=banner_reg,
            max_nodes=450,
            skip_aids=("conversationListId", "conversationList"),
        )
        if banner_accept is not None:
            self._click_snapshot(banner_accept)
            self._sleep(0.8)
            return "Đã đồng ý kết bạn"

        banner_add = self._find_best_control(
            ("gửi kết bạn", "kết bạn"),
            region=banner_reg,
            max_nodes=450,
            skip_aids=("conversationListId", "conversationList"),
        )
        if banner_add is not None:
            return self._confirm_add_friend_modal(banner_add, friend_greeting, modal_reg)

        return "Không mở được hồ sơ để kết bạn" if not profile_open else "Không thấy nút Kết bạn"

    def _confirm_add_friend_modal(
        self,
        trigger_btn: UIElementSnapshot,
        friend_greeting: str,
        modal_reg: Tuple[int, int, int, int],
    ) -> str:
        """Click Add Friend trigger, fill optional greeting text, and click confirm inside zl-modal."""
        self._click_snapshot(trigger_btn)
        self._sleep(0.65)
        modal_snaps = self._scan_modal(max_nodes=1200, max_depth=26)
        if friend_greeting.strip():
            greet_box = (
                self._find_in_snaps(modal_snaps, ("",), control_types=("EditControl",), exact_first=False)
                or self._find_best_control(("",), control_types=("EditControl",), region=modal_reg, exact_first=False, max_nodes=550)
            )
            if greet_box is not None:
                self._fill_input_text(greet_box, friend_greeting.strip())
                self._sleep(0.2)
        confirm_add = (
            self._find_in_snaps(modal_snaps, ("kết bạn", "gửi kết bạn"))
            or self._find_best_control(("kết bạn", "gửi kết bạn"), region=modal_reg, max_nodes=550)
        )
        if confirm_add is not None:
            self._click_snapshot(confirm_add)
        self._wait_until(lambda: not self._is_zl_modal_open(), 0.90, 0.16)
        win_txt = " | ".join(self._collect_texts(max_nodes=550)).lower()
        if "vượt quá" in win_txt or "giới hạn" in win_txt:
            return "Đạt giới hạn kết bạn Zalo"
        return "Đã gửi lời mời kết bạn"

    def add_friend_and_save_alias(
        self,
        already_friend: bool,
        request_pending: bool,
        enable_add_friend: bool,
        friend_greeting: str,
        enable_save_alias: bool,
        alias_name: str,
    ) -> Tuple[str, str]:
        """Execute post-send Save Alias ('Tên Khách + SĐT') FIRST while profile is open, then Add Friend."""
        friend_status = "Đã là bạn bè" if already_friend else ("Đã gửi lời mời trước đó" if request_pending else "Không thực hiện")
        alias_status = "Không thực hiện"

        need_friend = enable_add_friend and not already_friend and not request_pending
        need_alias = enable_save_alias and bool((alias_name or "").strip())
        if not need_friend and not need_alias:
            return friend_status, alias_status

        self._check_abort()

        if self._win_ctrl is not None:
            is_safe, safety_err, _ = self._inspect_active_chat_safety()
            if not is_safe:
                self._log(f"  -> 🛑 CHẶN LƯU TÊN / KẾT BẠN: {safety_err}")
                return f"An toàn: {safety_err}", f"An toàn: {safety_err}"

        # Open Profile Modal once from active chat header (0 phone-search quota!)
        profile_open = self._open_profile_from_chat_header()

        # 1) Mandatory Step: Save Alias ('Đặt tên gợi nhớ': Tên Khách + SĐT) FIRST
        if need_alias:
            self._check_abort()
            _ok_alias, alias_status = self.save_alias(alias_name.strip(), profile_already_open=profile_open)

        # 2) Auto Add Friend (uses still-open Profile Modal if back on PERSONAL_HOME, else re-opens or uses banner)
        if need_friend:
            self._check_abort()
            friend_status = self._add_friend_from_open_modal_or_banner(friend_greeting)

        # Cleanly close any open modals and allow close animation to finish before assign_label
        self._clear_modals()
        self._clear_modals()
        self._sleep(0.22)
        return friend_status, alias_status

    def _is_profile_modal_open(self) -> bool:
        snaps = self._scan_modal(max_nodes=900, max_depth=24)
        return self._is_profile_card_snaps(snaps)

    def _is_alias_popup_open(self) -> bool:
        snaps = self._scan_modal(max_nodes=900, max_depth=24)
        texts = " | ".join(_norm_vi(_strip_pua(s.name)) for s in snaps if s.name)
        if any(
            k in texts
            for k in (
                "đặt tên gợi nhớ",
                "tên gợi nhớ",
                "một cái tên dễ nhớ",
                "hiển thị riêng với bạn",
            )
        ):
            return True
        has_edit = any(s.control_type == "EditControl" for s in snaps)
        return has_edit and ("xác nhận" in texts)

    # ------------------------------------------------------------------
    # Dedicated Self-Report Channel: Send Campaign/Scan Report to 'My Documents' / 'Cloud của tôi'
    # ------------------------------------------------------------------
    @classmethod
    def _is_my_documents_title(cls, title: str) -> bool:
        low = _norm_vi(_strip_pua(title))
        if not low:
            return False
        return any(low == t or low.startswith(t + " ") for t in cls.MY_DOCUMENTS_TITLES)

    def _verify_my_documents_header(self, header_snaps: List[UIElementSnapshot]) -> Tuple[bool, str]:
        """Strictly verify active #header belongs ONLY to 'My Documents' / 'Cloud của tôi' (NEVER a group/customer chat)."""
        if not header_snaps:
            return False, ""
        for s in header_snaps:
            aid_low = (s.automation_id or "").lower()
            if aid_low in self.GROUP_CHAT_EXACT_AIDS:
                return False, ""
            clean = _strip_pua(s.name)
            low = _norm_vi(clean)
            if not low or low.startswith("tạo nhóm"):
                continue
            if self.GROUP_CHAT_MEMBER_RE.search(low) or any(mk in low for mk in self.GROUP_CHAT_MARKERS):
                return False, ""
        title = self._extract_active_chat_title(header_snaps)
        if self._is_my_documents_title(title):
            return True, title
        for s in header_snaps:
            clean = _strip_pua(s.name)
            if self._is_my_documents_title(clean):
                return True, clean
        return False, title

    def _find_my_documents_in_snaps(
        self,
        snaps: List[UIElementSnapshot],
        exclude_edit: bool = True,
    ) -> Optional[UIElementSnapshot]:
        for s in snaps:
            if exclude_edit and s.control_type == "EditControl":
                continue
            if s.automation_id == "contact-search-input":
                continue
            if self._is_my_documents_title(s.name):
                return s
        return None

    def _open_my_documents_chat(self) -> Tuple[bool, str]:
        """Open user's own 'My Documents' / 'Cloud của tôi' chat without using phone-search quota."""
        l, t, r, b = self.ensure_zalo_ready()
        self._clear_modals()
        self._close_in_chat_search()

        # Check 0: Already open on My Documents / Cloud của tôi?
        ok, active_title = self._verify_my_documents_header(self._scan_active_chat_header())
        if ok:
            return True, active_title

        def _is_opened() -> bool:
            matched, _ = self._verify_my_documents_header(self._scan_active_chat_header())
            return matched

        # Strategy 1A: Leftmost blue navigation rail Cloud icon ('Cloud của tôi' / 'My Documents')
        rail_reg = (l, t + int(60 * self._dpi), l + int(76 * self._dpi), b - int(35 * self._dpi))
        rail_snaps = self._scan_ui(max_nodes=250, max_depth=16, region=rail_reg)
        rail_btn = self._find_my_documents_in_snaps(rail_snaps)
        if rail_btn is not None:
            self._click_snapshot(rail_btn)
            if self._wait_until(_is_opened, 0.85, 0.12):
                _, active_title = self._verify_my_documents_header(self._scan_active_chat_header())
                return True, active_title

        # Strategy 1B: Visible 'My Documents' / 'Cloud của tôi' conversation row in #conversationListId
        if self._is_compact_layout():
            self._ensure_compact_sidebar_visible()
        sb_right = self._sidebar_pane_right(l, r)
        conv_snaps: List[UIElementSnapshot] = []
        if self._win_ctrl is not None:
            conv_list = self._find_control_bfs(
                ("conversationListId", "conversationList"),
                max_nodes=2500,
                max_depth=24,
                skip_aids=("messageView",),
            )
            if conv_list is not None and conv_list.control is not None:
                conv_reg = (l + int(55 * self._dpi), t + int(95 * self._dpi), sb_right, b - int(10 * self._dpi))
                conv_snaps = self._scan_from_control(conv_list.control, max_nodes=450, max_depth=18, region=conv_reg)
        else:
            conv_reg = (l + int(55 * self._dpi), t + int(95 * self._dpi), sb_right, b - int(10 * self._dpi))
            conv_snaps = self._scan_ui(max_nodes=450, max_depth=18, region=conv_reg)

        row_item = self._find_my_documents_in_snaps(conv_snaps)
        if row_item is not None:
            if self._use_bg_win32() and row_item.control is not None:
                self._invoke_uia_control(row_item.control, allow_legacy_default=True)
                if self._wait_until(_is_opened, 0.70, 0.12):
                    _, active_title = self._verify_my_documents_header(self._scan_active_chat_header())
                    return True, active_title
            self._click_snapshot(row_item)
            if not self._wait_until(_is_opened, 0.85, 0.12) and self._use_bg_win32():
                bg_click_at(self._hwnd, *row_item.center, button="left", activate=False)
                self._wait_until(_is_opened, 0.85, 0.12)
            ok, active_title = self._verify_my_documents_header(self._scan_active_chat_header())
            if ok:
                return True, active_title

        # Strategy 2: Local sidebar search (#contact-search-input) — ZERO phone lookup quota used!
        search_box = self._find_by_automation_id("contact-search-input", max_depth=24)
        if search_box is None:
            top_left = (l + int(50 * self._dpi), t, sb_right, t + int(145 * self._dpi))
            search_box = self._find_best_control(
                ("tìm kiếm", "search"),
                control_types=("EditControl",),
                region=top_left,
                max_nodes=350,
            )

        if search_box is not None:
            sidebar_reg = (l + int(55 * self._dpi), t + int(85 * self._dpi), sb_right, b - int(20 * self._dpi))
            for query in ("My Documents", "Cloud của tôi"):
                self._check_abort()
                self._fill_input_text(search_box, query, fast=True)
                self._sleep(0.45)

                if self._win_ctrl is not None:
                    res_snaps = self._scan_elements(
                        max_nodes=550,
                        max_depth=20,
                        region=sidebar_reg,
                        skip_aids=("messageView",),
                    )
                else:
                    res_snaps = self._scan_ui(max_nodes=550, max_depth=20, region=sidebar_reg)

                found_item = self._find_my_documents_in_snaps(res_snaps)
                if found_item is not None:
                    if self._use_bg_win32() and found_item.control is not None:
                        self._invoke_uia_control(found_item.control, allow_legacy_default=True)
                        if self._wait_until(_is_opened, 0.70, 0.12):
                            _, active_title = self._verify_my_documents_header(self._scan_active_chat_header())
                            return True, active_title
                    self._click_snapshot(found_item)
                    if not self._wait_until(_is_opened, 0.90, 0.12) and self._use_bg_win32():
                        bg_click_at(self._hwnd, *found_item.center, button="left", activate=False)
                        self._wait_until(_is_opened, 0.90, 0.12)
                    ok, active_title = self._verify_my_documents_header(self._scan_active_chat_header())
                    if ok:
                        # Close search bar cleanly if 'Đóng' is still visible
                        close_srch = self._find_best_control(
                            ("đóng", "close"),
                            region=(l + int(180 * self._dpi), t, sb_right, t + int(145 * self._dpi)),
                            max_nodes=250,
                        )
                        if close_srch is not None:
                            self._click_snapshot(close_srch)
                            self._sleep(0.15)
                        return True, active_title

            # Cleanly exit search mode if not found
            self._press_zalo_key(VK_ESCAPE)
            self._sleep(0.15)

        return False, ""

    def send_report_to_my_documents(self, report_text: str) -> Tuple[bool, str]:
        """Send a campaign/scan summary report strictly into the logged-in Zalo account's 'My Documents' / 'Cloud của tôi'."""
        msg = (report_text or "").strip()
        if not msg:
            return False, "Nội dung báo cáo trống."

        opened, active_title = self._open_my_documents_chat()
        if not opened:
            return False, "Không mở được hội thoại 'My Documents' / 'Cloud của tôi' trên Zalo đang chạy."

        # Double-verify #header right before pasting/sending so it is IMPOSSIBLE to send a report into any group or customer chat!
        hdr_ok, verified_title = self._verify_my_documents_header(self._scan_active_chat_header())
        if not hdr_ok:
            return False, (
                f"An toàn: Hội thoại đang mở ('{verified_title}') không phải 'My Documents' / 'Cloud của tôi' — đã hủy gửi báo cáo!"
            )

        self._clear_stale_image_tray()
        self._focus_chat_composer()
        self._sleep(0.10)
        self._paste_into_chat_composer_text(msg)
        self._sleep(0.15)
        self._send_composer_and_verify(expect_tray_clear=False)
        target_label = verified_title or active_title or "My Documents"
        return True, f"Đã gửi báo cáo vào '{target_label}' trên Zalo"


Win32ZaloDriver = ZaloDriver

if IS_MACOS:
    from core.macos_zalo_driver import MacOSZaloDriver

    ZaloDriver = MacOSZaloDriver  # type: ignore[misc,assignment]
