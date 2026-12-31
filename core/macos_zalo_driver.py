"""Native macOS Zalo Desktop automation driver using AXUIElement + Quartz + NSPasteboard."""

from __future__ import annotations

import re
import threading
import time
import unicodedata
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from core.campaign_store import MAX_IMAGES_PER_MESSAGE, select_images_from_folder
from core.macos_input import (
    MAC_VK_A,
    MAC_VK_BACKSPACE,
    MAC_VK_ESCAPE,
    MAC_VK_F,
    MAC_VK_RETURN,
    MAC_VK_V,
    MacAXSnapshot,
    activate_macos_zalo,
    detect_macos_zalo_app_path,
    find_macos_zalo_window,
    is_accessibility_trusted,
    launch_macos_zalo,
    mac_ax_focus,
    mac_ax_press,
    mac_click_at,
    mac_enable_electron_accessibility,
    mac_get_clipboard_text,
    mac_move_cursor,
    mac_press_key,
    mac_scan_ax_tree,
    mac_send_cmd_hotkey,
    mac_set_clipboard_files,
    mac_set_clipboard_image,
    mac_set_clipboard_text,
)


def _norm_vi(text: str) -> str:
    return unicodedata.normalize("NFC", str(text or "")).strip().lower()


def _strip_pua(text: str) -> str:
    return "".join(ch for ch in str(text or "") if not (0xE000 <= ord(ch) <= 0xF8FF)).strip()


def _strip_accents(text: str) -> str:
    s = unicodedata.normalize("NFD", str(text or "").replace("đ", "d").replace("Đ", "D"))
    return "".join(ch for ch in s if unicodedata.category(ch) != "Mn").lower().strip()


class MacOSZaloDriver:
    """Native macOS driver implementing the exact ZaloDriver interface for MacBook (Intel & Apple Silicon)."""

    NOT_FOUND_MARKERS = (
        "chưa đăng ký tài khoản",
        "chưa kích hoạt tài khoản",
        "không tìm thấy tài khoản",
        "không tìm thấy kết quả",
        "không cho phép tìm kiếm",
        "số điện thoại chưa đăng ký",
        "không tồn tại",
        "phone number is not registered",
        "not found",
        "no result",
    )
    RATE_LIMIT_MARKERS = (
        "tìm kiếm quá nhiều",
        "thao tác quá nhanh",
        "quá số lần tìm kiếm",
        "vượt quá giới hạn",
        "tạm khóa tính năng",
        "bạn đã gửi quá nhiều",
        "vui lòng thử lại sau",
        "too many requests",
        "try again later",
    )
    HOURLY_SEARCH_LIMIT_MARKERS = (
        "tìm kiếm quá nhiều",
        "quá số lần tìm kiếm",
        "giới hạn tìm kiếm",
        "tìm kiếm nhiều lần",
        "vượt quá số lần tìm kiếm",
        "vượt quá giới hạn tìm kiếm",
    )
    DAILY_SEARCH_LIMIT_MARKERS = (
        "00:00",
        "0:00",
        "ngày mai",
        "trong ngày",
        "hôm nay",
        "24 giờ",
        "24h",
    )
    SEND_BLOCKED_MARKERS = (
        "chặn không nhận tin nhắn từ người lạ",
        "không nhận tin nhắn từ người lạ",
        "chặn tin nhắn từ người lạ",
        "chưa thể gửi tin nhắn đến người này",
        "người này không nhận tin nhắn",
        "stranger",
        "blocked",
    )
    GROUP_CHAT_MARKERS = (
        "thành viên",
        "cộng đồng",
        "trưởng nhóm",
        "phó nhóm",
        "nhóm chung",
        "members",
        "community",
    )
    SYSTEM_CHAT_MARKERS = (
        "my documents",
        "cloud của tôi",
        "zalo official",
        "truyền file",
        "trợ lý công dân số",
    )
    AVATAR_MONOGRAM_RE = re.compile(r"^(?:[A-ZÀ-Ỹ][0-9]|[0-9][A-ZÀ-Ỹ]|[A-ZÀ-Ỹ]{2})$")
    SEND_BTN_GLYPH = "\ued1f"

    def __init__(
        self,
        zalo_exe_path: str = "",
        calibration: Optional[Dict[str, List[float]]] = None,
        logger: Optional[Callable[[str], None]] = None,
        stop_event: Optional[threading.Event] = None,
        background_mode: bool = True,
    ):
        self.zalo_exe_path = (zalo_exe_path or "").strip() or detect_macos_zalo_app_path()
        self.calibration: Dict[str, List[float]] = calibration or {}
        self._log = logger or (lambda _msg: None)
        self.stop_event = stop_event
        self.background_mode = bool(background_mode)
        self._hwnd: int = 0  # Stores Zalo PID on macOS
        self._win_id: int = 0
        self._rect: Tuple[int, int, int, int] = (80, 60, 1280, 800)
        self._dpi: float = 1.0

    # ------------------------------------------------------------------
    # Lifecycle & Helpers
    # ------------------------------------------------------------------
    def _check_abort(self) -> None:
        if self.stop_event is not None and self.stop_event.is_set():
            from core.zalo_driver import ZaloAbortedError

            raise ZaloAbortedError("Đã dừng theo yêu cầu người dùng.")

    def _sleep(self, seconds: float) -> None:
        deadline = time.monotonic() + max(0.0, seconds)
        while time.monotonic() < deadline:
            self._check_abort()
            time.sleep(min(0.08, max(0.01, deadline - time.monotonic())))

    def release_uia_objects(self) -> None:
        pass

    def _ensure_mac_permissions(self) -> None:
        if not is_accessibility_trusted(prompt=False):
            is_accessibility_trusted(prompt=True)
            from core.zalo_driver import ZaloError

            raise ZaloError(
                "MacBook chưa cấp quyền Trợ năng (Accessibility) cho Tool!\n"
                "Hãy vào: Cài đặt hệ thống (System Settings) -> Quyền riêng tư & Bảo mật "
                "(Privacy & Security) -> Trợ năng (Accessibility) -> BẬT công tắc cho Terminal / Python, "
                "sau đó mở lại Tool."
            )

    def ensure_zalo_ready(self, launch_if_missing: bool = True) -> int:
        self._check_abort()
        self._ensure_mac_permissions()
        found = find_macos_zalo_window()
        if found is None and launch_if_missing:
            launch_macos_zalo(self.zalo_exe_path)
            deadline = time.monotonic() + 12.0
            while time.monotonic() < deadline:
                self._sleep(0.5)
                found = find_macos_zalo_window()
                if found is not None:
                    break
        if found is None:
            from core.zalo_driver import ZaloNotRunningError

            raise ZaloNotRunningError(
                "Không tìm thấy ứng dụng Zalo đang mở trên MacBook! "
                "Hãy mở Zalo trong /Applications/Zalo.app và đăng nhập trước."
            )
        pid, wid, rect = found
        self._hwnd = pid
        self._win_id = wid
        self._rect = rect
        mac_enable_electron_accessibility(pid)
        return pid

    def recover_ui_state(self) -> None:
        self.ensure_zalo_ready(launch_if_missing=False)
        self.close_modals()

    def _window_rect(self) -> Tuple[int, int, int, int]:
        found = find_macos_zalo_window()
        if found is not None:
            self._hwnd, self._win_id, self._rect = found
        return self._rect

    def _scan_ax(
        self,
        max_nodes: int = 1200,
        max_depth: int = 24,
        region: Optional[Tuple[int, int, int, int]] = None,
        skip_dom_ids: Tuple[str, ...] = (),
    ) -> List[MacAXSnapshot]:
        if not self._hwnd:
            self.ensure_zalo_ready(launch_if_missing=False)
        return mac_scan_ax_tree(
            self._hwnd,
            max_nodes=max_nodes,
            max_depth=max_depth,
            region=region,
            skip_dom_ids=skip_dom_ids,
        )

    def _find_by_dom_id(self, dom_id: str, snaps: Optional[List[MacAXSnapshot]] = None) -> Optional[MacAXSnapshot]:
        target = dom_id.strip().lower()
        pool = snaps if snaps is not None else self._scan_ax(max_nodes=1400, max_depth=26)
        for s in pool:
            if s.dom_id.lower() == target:
                return s
        return None

    def _find_exact(self, snaps: List[MacAXSnapshot], labels: Tuple[str, ...]) -> Optional[MacAXSnapshot]:
        wanted = {_norm_vi(x) for x in labels}
        for s in snaps:
            n = _norm_vi(_strip_pua(s.name))
            if n in wanted and s.rect != (0, 0, 0, 0):
                return s
        return None

    def _with_preserved_clipboard(self, action_fn: Callable[[], None], settle_wait: float = 0.28) -> None:
        prev = mac_get_clipboard_text()
        try:
            action_fn()
            if settle_wait > 0:
                time.sleep(settle_wait)
        finally:
            if prev is not None:
                try:
                    mac_set_clipboard_text(prev)
                except Exception:
                    pass

    def _paste_exact_text(self, text: str) -> None:
        """Paste exact multiline text form into focused Zalo field in ONE atomic Cmd+V (never types line-by-line!)."""
        activate_macos_zalo(self._hwnd)

        def _do():
            if mac_set_clipboard_text(text):
                time.sleep(0.04)
                mac_send_cmd_hotkey(MAC_VK_V)

        self._with_preserved_clipboard(_do, settle_wait=0.28)

    def _click_snap(self, snap: MacAXSnapshot, button: str = "left") -> None:
        activate_macos_zalo(self._hwnd)
        if button == "left" and snap.element is not None and snap.role in ("AXButton", "AXMenuItem", "AXLink"):
            if mac_ax_press(snap.element):
                return
        mac_click_at(*snap.center, button=button)

    def _rel_to_abs(self, key: str) -> Optional[Tuple[int, int]]:
        vals = self.calibration.get(key)
        if vals and len(vals) == 2:
            l, t, r, b = self._window_rect()
            return l + int(vals[0] * max(1, r - l)), t + int(vals[1] * max(1, b - t))
        return None

    def close_modals(self) -> None:
        if self._hwnd:
            activate_macos_zalo(self._hwnd)
            mac_press_key(MAC_VK_ESCAPE)
            time.sleep(0.12)

    # ------------------------------------------------------------------
    # Public Driver Interface
    # ------------------------------------------------------------------
    def test_connection(self) -> dict:
        pid = self.ensure_zalo_ready(launch_if_missing=False)
        rect = self._window_rect()
        snaps = self._scan_ax(max_nodes=800, max_depth=22)
        w, h = rect[2] - rect[0], rect[3] - rect[1]
        return {
            "hwnd": pid,
            "rect": rect,
            "size": (w, h),
            "compact_mode": w < 880,
            "dpi_scale": 1.0,
            "uia_nodes": len(snaps),
            "search_box_found": self._find_by_dom_id("contact-search-input", snaps) is not None,
            "add_friend_btn_found": self._find_by_dom_id("add-friend-btn", snaps) is not None,
            "label_filter_found": self._find_exact(snaps, ("phân loại", "labels", "tags")) is not None,
        }

    def scan_existing_labels(self) -> List[str]:
        self.ensure_zalo_ready(launch_if_missing=False)
        activate_macos_zalo(self._hwnd)
        snaps = self._scan_ax(max_nodes=1200, max_depth=24, skip_dom_ids=("messageView",))
        lbl_btn = self._find_exact(snaps, ("phân loại", "labels", "tags"))
        if lbl_btn is not None:
            self._click_snap(lbl_btn)
            self._sleep(0.45)
        else:
            pt = self._rel_to_abs("filter_label_btn")
            if pt:
                mac_click_at(*pt)
                self._sleep(0.45)
            else:
                return []

        menu_snaps = self._scan_ax(max_nodes=900, max_depth=24, skip_dom_ids=("messageView",))
        skip_words = {"phân loại", "quản lý thẻ phân loại", "tất cả", "chưa phân loại", "tin nhắn từ người lạ", "đóng"}
        found: List[str] = []
        seen = set()
        l, t, r, b = self._window_rect()
        for s in menu_snaps:
            txt = _strip_pua(s.name).strip()
            low = _norm_vi(txt)
            if not txt or len(txt) < 2 or len(txt) > 45 or low in skip_words:
                continue
            if s.rect[0] >= l + 40 and s.rect[2] <= l + 430 and s.rect[1] >= t + 85 and s.rect[3] <= b - 40:
                if low not in seen:
                    seen.add(low)
                    found.append(txt)
        self.close_modals()
        return found

    def _is_avatar_monogram(self, text: str) -> bool:
        t = _strip_pua(text).strip()
        return bool(t and len(t) == 2 and self.AVATAR_MONOGRAM_RE.fullmatch(t))

    def lookup_phone(self, phone: str):
        from core.zalo_driver import LookupResult, ZaloRateLimitError

        self.ensure_zalo_ready(launch_if_missing=False)
        activate_macos_zalo(self._hwnd)
        self.close_modals()
        self._sleep(0.15)

        snaps = self._scan_ax(max_nodes=1200, max_depth=24, skip_dom_ids=("messageView",))
        add_btn = self._find_by_dom_id("add-friend-btn", snaps)
        if add_btn is not None:
            self._click_snap(add_btn)
        else:
            cal = self._rel_to_abs("add_friend_btn")
            if cal:
                mac_click_at(*cal)
            else:
                l, t, _r, _b = self._window_rect()
                mac_click_at(l + 275, t + 56)
        self._sleep(0.45)

        # Paste phone into 'Thêm bạn' search input
        modal_snaps = self._scan_ax(max_nodes=900, max_depth=24, skip_dom_ids=("messageView", "conversationListId"))
        edit = next((s for s in modal_snaps if s.role in ("AXTextField", "AXComboBox")), None)
        if edit is not None:
            mac_click_at(*edit.center)
            self._sleep(0.12)
        mac_send_cmd_hotkey(MAC_VK_A)
        time.sleep(0.05)
        mac_press_key(MAC_VK_BACKSPACE)
        time.sleep(0.05)
        self._paste_exact_text(phone)
        self._sleep(0.18)
        mac_press_key(MAC_VK_RETURN)
        self._sleep(0.95)

        # Inspect search outcome inside modal
        deadline = time.monotonic() + 3.2
        while time.monotonic() < deadline:
            res_snaps = self._scan_ax(max_nodes=1100, max_depth=24, skip_dom_ids=("messageView", "conversationListId"))
            joined = " | ".join(_norm_vi(_strip_pua(s.name)) for s in res_snaps if s.name)
            for mk in self.RATE_LIMIT_MARKERS:
                if mk in joined:
                    kind = "daily_search" if any(dm in joined for dm in self.DAILY_SEARCH_LIMIT_MARKERS) else (
                        "hourly_search" if any(hm in joined for hm in self.HOURLY_SEARCH_LIMIT_MARKERS) else "stranger_ban"
                    )
                    self.close_modals()
                    raise ZaloRateLimitError(f"Zalo thông báo giới hạn: {mk}", limit_kind=kind)
            for mk in self.NOT_FOUND_MARKERS:
                if mk in joined:
                    self.close_modals()
                    return LookupResult(found=False, reason="Số điện thoại chưa đăng ký Zalo hoặc không tìm thấy")

            msg_btn = self._find_exact(res_snaps, ("nhắn tin", "chat"))
            if msg_btn is not None:
                is_friend = self._find_exact(res_snaps, ("kết bạn", "gửi kết bạn", "add friend")) is None
                # Extract real Zalo display name (ignoring 2-char avatar monograms) & gender
                disp_name = ""
                z_gender = ""
                skip_lbls = {
                    "thông tin tài khoản", "nhắn tin", "kết bạn", "gọi điện", "gửi kết bạn",
                    "thông tin cá nhân", "giới tính", "ngày sinh", "điện thoại", "nam", "nữ",
                }
                for idx, s in enumerate(res_snaps):
                    txt = _strip_pua(s.name).strip()
                    low = _norm_vi(txt)
                    if low == "nam":
                        z_gender = "Nam"
                    elif low == "nữ":
                        z_gender = "Nữ"
                    if (
                        not disp_name
                        and txt
                        and len(txt) >= 2
                        and len(txt) <= 60
                        and low not in skip_lbls
                        and not self._is_avatar_monogram(txt)
                        and s.rect[1] < msg_btn.rect[1]
                        and abs(s.center[0] - msg_btn.center[0]) <= 220
                    ):
                        disp_name = txt
                return LookupResult(found=True, display_name=disp_name, is_friend=is_friend, gender=z_gender)
            self._sleep(0.25)

        self.close_modals()
        return LookupResult(found=False, reason="Hết thời gian chờ kết quả tìm kiếm SĐT trên Zalo")

    def _inspect_active_chat_safety(self) -> Tuple[bool, str, str]:
        l, t, r, _b = self._window_rect()
        hdr_reg = (l + 300, t, r, t + 115)
        snaps = self._scan_ax(max_nodes=500, max_depth=22, region=hdr_reg, skip_dom_ids=("messageView", "conversationListId"))
        texts = [_strip_pua(s.name).strip() for s in snaps if _strip_pua(s.name).strip()]
        joined = " | ".join(_norm_vi(x) for x in texts)
        title = next((x for x in texts if len(x) >= 2 and not self._is_avatar_monogram(x)), "")
        for gm in self.GROUP_CHAT_MARKERS:
            if gm in joined:
                return False, f"Phát hiện nhóm chat ({gm}) — chặn tuyệt đối không gửi!", title
        for sm in self.SYSTEM_CHAT_MARKERS:
            if sm in joined:
                return False, f"Phát hiện hội thoại hệ thống ({sm}) — chặn gửi!", title
        return True, "", title

    def send_message_from_profile(
        self,
        message_text: str,
        image_path: str = "",
        image_paths: Optional[List[str | Path]] = None,
        expected_name: str = "",
    ):
        from core.zalo_driver import SendMessageResult

        self._check_abort()
        activate_macos_zalo(self._hwnd)
        modal_snaps = self._scan_ax(max_nodes=900, max_depth=24, skip_dom_ids=("messageView", "conversationListId"))
        msg_btn = self._find_exact(modal_snaps, ("nhắn tin", "chat"))
        if msg_btn is None:
            self.close_modals()
            return SendMessageResult(success=False, blocked=False, reason="Không tìm thấy nút 'Nhắn tin' trên hồ sơ Zalo")
        self._click_snap(msg_btn)
        self._sleep(0.55)

        is_safe, err, _cur_title = self._inspect_active_chat_safety()
        if not is_safe:
            return SendMessageResult(success=False, blocked=False, reason=f"An toàn: {err}")

        # Focus #richInput and PASTE exact full form in ONE shot via Cmd+V (never types paragraph-by-paragraph!)
        comp_snaps = self._scan_ax(max_nodes=900, max_depth=24, skip_dom_ids=("conversationListId",))
        inp = self._find_by_dom_id("richInput", comp_snaps) or self._find_by_dom_id("chat-input-content-id", comp_snaps)
        if inp is not None:
            mac_ax_focus(inp.element)
            mac_click_at(inp.rect[0] + min(120, max(20, inp.width // 3)), inp.center[1])
        else:
            l, _t, r, b = self._window_rect()
            mac_click_at((l + 360 + r) // 2, b - 60)
        self._sleep(0.15)

        self._paste_exact_text(message_text)
        self._sleep(0.25)
        mac_press_key(MAC_VK_RETURN)
        self._sleep(1.35)

        # Check stranger block / rate limit BEFORE uploading any images
        l, t, r, b = self._window_rect()
        chat_snaps = self._scan_ax(max_nodes=900, max_depth=26, region=(l + 300, t + 100, r, b))
        joined = " | ".join(_norm_vi(_strip_pua(s.name)) for s in chat_snaps if s.name)
        for mk in self.SEND_BLOCKED_MARKERS:
            if mk in joined:
                return SendMessageResult(success=False, blocked=True, reason="Người nhận chặn tin nhắn từ người lạ")

        # Send ALL images in 1 single batch via NSPasteboard multi-NSURL + Cmd+V!
        imgs: List[Path] = []
        if image_paths:
            imgs = [Path(p) for p in image_paths if Path(p).is_file()][:MAX_IMAGES_PER_MESSAGE]
        elif image_path:
            p = Path(image_path)
            imgs = select_images_from_folder(p, max_images=MAX_IMAGES_PER_MESSAGE) if p.is_dir() else ([p] if p.is_file() else [])

        if imgs:
            def _do_img_paste():
                if mac_set_clipboard_files(imgs):
                    time.sleep(0.06)
                    mac_send_cmd_hotkey(MAC_VK_V)
                else:
                    for im in imgs:
                        if mac_set_clipboard_image(im):
                            time.sleep(0.06)
                            mac_send_cmd_hotkey(MAC_VK_V)
                            time.sleep(0.35)

            self._with_preserved_clipboard(_do_img_paste, settle_wait=0.35)
            self._sleep(max(1.2, len(imgs) * 0.45))
            mac_press_key(MAC_VK_RETURN)
            self._sleep(0.65)

        return SendMessageResult(success=True, blocked=False, reason="Gửi tin nhắn thành công")

    def save_contact_alias(self, alias_text: str) -> Tuple[bool, str]:
        self._check_abort()
        activate_macos_zalo(self._hwnd)
        l, t, r, b = self._window_rect()
        hdr_snaps = self._scan_ax(max_nodes=800, max_depth=24, region=(l + 300, t, r, t + 120))
        ava = self._find_by_dom_id("ava_chat_box_view", hdr_snaps)
        if ava is not None:
            self._click_snap(ava)
        else:
            cal = self._rel_to_abs("chat_header_avatar")
            mac_click_at(*(cal or (l + 365, t + 56)))
        self._sleep(0.50)

        modal_snaps = self._scan_ax(max_nodes=900, max_depth=24, skip_dom_ids=("messageView", "conversationListId"))
        edit_btn = self._find_exact(modal_snaps, ("đặt tên gợi nhớ", "đổi tên gợi nhớ", "chỉnh sửa", "edit"))
        if edit_btn is None:
            # Look for pencil icon right of profile name
            edit_btn = next((s for s in modal_snaps if s.role == "AXButton" and 16 <= s.width <= 38 and 16 <= s.height <= 38), None)
        if edit_btn is None:
            self.close_modals()
            return False, "Không tìm thấy nút sửa Tên gợi nhớ trên Zalo Mac"

        self._click_snap(edit_btn)
        self._sleep(0.35)
        mac_send_cmd_hotkey(MAC_VK_A)
        time.sleep(0.05)
        mac_press_key(MAC_VK_BACKSPACE)
        time.sleep(0.05)
        self._paste_exact_text(alias_text)
        self._sleep(0.18)
        mac_press_key(MAC_VK_RETURN)
        self._sleep(0.35)
        self.close_modals()
        return True, f"Đã lưu tên gợi nhớ: {alias_text}"

    def assign_label(self, label_name: str, known_labels: Optional[List[str]] = None) -> Tuple[bool, str]:
        self._check_abort()
        target = _norm_vi(label_name)
        if not target:
            return False, "Chưa chọn tên Phân loại"
        activate_macos_zalo(self._hwnd)
        l, t, r, _b = self._window_rect()
        hdr_snaps = self._scan_ax(max_nodes=700, max_depth=24, region=(l + 300, t, r, t + 110))
        tag_btn = self._find_exact(hdr_snaps, ("phân loại", "gắn thẻ phân loại", "labels", "tags"))
        if tag_btn is not None:
            self._click_snap(tag_btn)
        else:
            cal = self._rel_to_abs("chat_label_btn")
            if cal:
                mac_click_at(*cal)
            else:
                return False, "Không thấy nút Phân loại trong khung chat Zalo Mac (hãy dùng Hiệu chỉnh UI)"
        self._sleep(0.45)

        pop_snaps = self._scan_ax(max_nodes=900, max_depth=24, skip_dom_ids=("messageView",))
        chosen = next((s for s in pop_snaps if _norm_vi(_strip_pua(s.name)) == target), None)
        if chosen is None:
            chosen = next((s for s in pop_snaps if target in _norm_vi(_strip_pua(s.name))), None)
        if chosen is None:
            self.close_modals()
            return False, f"Không tìm thấy phân loại '{label_name}' trên Zalo Mac"

        self._click_snap(chosen)
        self._sleep(0.35)
        self.close_modals()
        return True, f"Đã gắn phân loại: {label_name}"

    def add_friend_from_current_chat(self, greeting: str = "") -> Tuple[bool, str]:
        self._check_abort()
        activate_macos_zalo(self._hwnd)
        l, t, r, _b = self._window_rect()
        top_snaps = self._scan_ax(max_nodes=800, max_depth=24, region=(l + 300, t, r, t + 190))
        add_btn = self._find_exact(top_snaps, ("gửi kết bạn", "kết bạn", "add friend"))
        if add_btn is None:
            return True, "Đã gửi lời mời hoặc đã là bạn bè"
        self._click_snap(add_btn)
        self._sleep(0.50)

        modal_snaps = self._scan_ax(max_nodes=800, max_depth=24, skip_dom_ids=("messageView", "conversationListId"))
        if greeting.strip():
            ta = next((s for s in modal_snaps if s.role in ("AXTextArea", "AXTextField")), None)
            if ta is not None:
                mac_click_at(*ta.center)
                self._sleep(0.10)
                mac_send_cmd_hotkey(MAC_VK_A)
                time.sleep(0.05)
                mac_press_key(MAC_VK_BACKSPACE)
                time.sleep(0.05)
                self._paste_exact_text(greeting.strip())
                self._sleep(0.15)
        send_btn = self._find_exact(modal_snaps, ("kết bạn", "gửi kết bạn", "đồng ý", "add friend"))
        if send_btn is not None:
            self._click_snap(send_btn)
            self._sleep(0.40)
            return True, "Đã gửi lời mời kết bạn"
        self.close_modals()
        return False, "Không thấy nút xác nhận Kết bạn"

    def delete_current_conversation(self, expected_names: Tuple[str, ...] = ()) -> Tuple[bool, str]:
        self._check_abort()
        is_safe, err, _title = self._inspect_active_chat_safety()
        if not is_safe:
            return False, f"An toàn: {err}"
        activate_macos_zalo(self._hwnd)
        l, t, _r, b = self._window_rect()
        sb_snaps = self._scan_ax(max_nodes=700, max_depth=22, region=(l + 55, t + 110, l + 360, b - 10))
        norm_targets = [_norm_vi(x) for x in expected_names if x and len(x.strip()) >= 2]
        row_snap = None
        for s in sb_snaps:
            low = _norm_vi(_strip_pua(s.name))
            if any(nt in low or low in nt for nt in norm_targets if len(low) >= 2):
                row_snap = s
                break
        if row_snap is None:
            return False, "Không xác định được hội thoại khách để xóa trên thanh trái"

        mac_click_at(*row_snap.center, button="right")
        self._sleep(0.35)
        menu_snaps = self._scan_ax(max_nodes=800, max_depth=24, skip_dom_ids=("messageView",))
        del_item = self._find_exact(menu_snaps, ("xóa hội thoại", "xoá hội thoại", "delete conversation"))
        if del_item is None:
            self.close_modals()
            return False, "Không thấy mục 'Xóa hội thoại'"
        self._click_snap(del_item)
        self._sleep(0.40)

        confirm_snaps = self._scan_ax(max_nodes=700, max_depth=24, skip_dom_ids=("messageView", "conversationListId"))
        ok_btn = self._find_exact(confirm_snaps, ("xóa", "xoá", "delete"))
        if ok_btn is not None:
            self._click_snap(ok_btn)
            self._sleep(0.45)
            return True, "Đã xóa hội thoại chặn người lạ"
        self.close_modals()
        return False, "Không thấy nút xác nhận 'Xóa'"

    def send_report_to_my_documents(self, report_text: str) -> Tuple[bool, str]:
        msg = (report_text or "").strip()
        if not msg:
            return False, "Nội dung báo cáo trống."
        self.ensure_zalo_ready(launch_if_missing=False)
        activate_macos_zalo(self._hwnd)
        self.close_modals()
        mac_send_cmd_hotkey(MAC_VK_F)
        self._sleep(0.25)
        self._paste_exact_text("My Documents")
        self._sleep(0.55)
        l, t, _r, b = self._window_rect()
        snaps = self._scan_ax(max_nodes=700, max_depth=22, region=(l + 55, t + 85, l + 380, b - 20))
        row = self._find_exact(snaps, ("my documents", "cloud của tôi"))
        if row is None:
            self.close_modals()
            return False, "Không tìm thấy 'My Documents' / 'Cloud của tôi' trên Zalo Mac."
        self._click_snap(row)
        self._sleep(0.45)
        l, t, r, b = self._window_rect()
        mac_click_at((l + 360 + r) // 2, b - 60)
        self._sleep(0.15)
        self._paste_exact_text(msg)
        self._sleep(0.20)
        mac_press_key(MAC_VK_RETURN)
        return True, "Đã gửi báo cáo vào 'My Documents' trên Zalo Mac"
