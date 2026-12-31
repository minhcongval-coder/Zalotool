"""Background campaign runner with continuous checkpoint/resume, dedup, mandatory alias saving, and reporting."""

from __future__ import annotations

import math
import random
import threading
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

from PyQt6.QtCore import QThread, pyqtSignal

from core.campaign_store import (
    MAX_IMAGES_PER_MESSAGE,
    CampaignSettings,
    CampaignState,
    DataStore,
    ensure_phone_in_alias_template,
    format_zalo_alias,
    list_images_in_folder,
    render_message,
    select_images_from_folder,
)
from core.exporter import SendResultRow
from core.vn_parser import (
    CustomerRecord,
    build_customer_record,
    gender_to_salutation,
    infer_vn_gender_from_name,
)
from core.zalo_driver import (
    LookupResult,
    SendMessageResult,
    ZaloAbortedError,
    ZaloDriver,
    ZaloError,
    ZaloNotLoggedInError,
    ZaloNotRunningError,
    ZaloRateLimitError,
    uia_com_scope,
)


def _is_history_sent(entry: Optional[dict]) -> bool:
    if not isinstance(entry, dict):
        return False
    return "thành công" in str(entry.get("status", "")).lower()


def _is_friend_action_ok(friend_status: str) -> bool:
    low = (friend_status or "").strip().lower()
    return (
        low.startswith("đã gửi lời mời")
        or low.startswith("đã đồng ý")
        or low.startswith("đã là bạn bè")
    )


def hour_bucket_reset(hour_key: Tuple[int, int, int, int], buffer_seconds: int = 15) -> datetime:
    """Return the exact next clock-hour reset timestamp for a (year, month, day, hour) bucket."""
    y, m, d, h = hour_key
    return datetime(y, m, d, h, 0, 0) + timedelta(hours=1, seconds=max(0, int(buffer_seconds)))


def next_clock_hour_reset(now: datetime, buffer_seconds: int = 15) -> datetime:
    """Return the next top-of-hour reset (e.g. 08:35:10 -> 09:00:15)."""
    return hour_bucket_reset((now.year, now.month, now.day, now.hour), buffer_seconds=buffer_seconds)


def next_midnight_reset(now: datetime, buffer_seconds: int = 30) -> datetime:
    """Return 00:00:30 of the next calendar day for Zalo daily phone-search quota reset."""
    next_day = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return next_day + timedelta(seconds=max(0, int(buffer_seconds)))


def _format_clock_countdown(total_seconds: int) -> str:
    rem = max(0, int(total_seconds))
    hours, rem = divmod(rem, 3600)
    mins, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def _format_duration_vi(total_seconds: int) -> str:
    rem = max(0, int(total_seconds))
    hours, rem = divmod(rem, 3600)
    mins, secs = divmod(rem, 60)
    parts: List[str] = []
    if hours > 0:
        parts.append(f"{hours} giờ")
    if mins > 0:
        parts.append(f"{mins} phút")
    if secs > 0 or not parts:
        parts.append(f"{secs} giây")
    return " ".join(parts)


def format_campaign_my_docs_report(
    *,
    reason: str,
    source_name: str,
    total_customers: int,
    next_index: int,
    ok_count: int,
    blocked_count: int,
    not_found_or_err_count: int,
    skipped_count: int,
    label_name: str = "",
    timestamp_dt: Optional[datetime] = None,
) -> str:
    """Format a clean Vietnamese campaign summary report for Zalo 'My Documents' / 'Cloud của tôi'.

    Intentionally avoids 10-digit phone numbers so Zalo never attaches a contact preview card.
    """
    now_s = (timestamp_dt or datetime.now()).strftime("%d/%m/%Y %H:%M:%S")
    src = (source_name or "").strip() or "Danh sách hiện tại"
    remaining = max(0, int(total_customers) - int(next_index))
    pos_line = (
        f"Đã đi hết {total_customers}/{total_customers} dòng data"
        if remaining == 0 and total_customers > 0
        else f"Dòng #{min(next_index + 1, max(1, total_customers))}/{total_customers} (Còn lại: {remaining} khách)"
    )
    lines = [
        "📊 BÁO CÁO TOOL ZALO CÁ NHÂN",
        f"🕒 Thời gian: {now_s}",
        f"📁 Data: {src} ({total_customers} khách)",
        f"📌 Trạng thái: {reason}",
        "----------------------------",
        f"✅ Gửi thành công: {ok_count}",
        f"🚫 Chặn người lạ: {blocked_count}",
        f"❌ Không có Zalo / Lỗi: {not_found_or_err_count}",
        f"⏭ Bỏ qua (trùng / SĐT sai / bạn bè): {skipped_count}",
        f"📍 Vị trí tiếp theo: {pos_line}",
    ]
    if (label_name or "").strip():
        lines.append(f"🏷 Phân loại: {label_name.strip()}")
    return "\n".join(lines)


def format_scan_my_docs_report(
    *,
    reason: str,
    source_name: str,
    found_count: int,
    not_found_count: int,
    invalid_removed_count: int,
    unchecked_count: int,
    kept_total: int,
    timestamp_dt: Optional[datetime] = None,
) -> str:
    """Format a clean Vietnamese Zalo-existence scan report for Zalo 'My Documents' / 'Cloud của tôi'."""
    now_s = (timestamp_dt or datetime.now()).strftime("%d/%m/%Y %H:%M:%S")
    src = (source_name or "").strip() or "Danh sách hiện tại"
    return "\n".join([
        "🔍 BÁO CÁO QUÉT DATA TỒN TẠI ZALO",
        f"🕒 Thời gian: {now_s}",
        f"📁 Data: {src}",
        f"📌 Trạng thái: {reason}",
        "----------------------------",
        f"✅ Có Zalo (giữ lại): {found_count}",
        f"❌ Không có Zalo (đã loại bỏ): {not_found_count}",
        f"🧹 SĐT sai chuẩn (đã loại bỏ): {invalid_removed_count}",
        f"⏳ Chưa quét (giữ lại quét tiếp): {unchecked_count}",
        f"📋 Tổng data còn lại: {kept_total} khách",
    ])


class CampaignRunner:
    """Core campaign execution engine (testable independently of Qt GUI)."""

    def __init__(
        self,
        customers: List[CustomerRecord],
        message_template: str,
        settings: CampaignSettings,
        store: DataStore,
        driver: Optional[ZaloDriver] = None,
        known_labels: Optional[List[str]] = None,
        start_index: Optional[int] = None,
        campaign_state: Optional[CampaignState] = None,
        persist_checkpoint_in_dry_run: bool = False,
        now_fn: Optional[Callable[[], datetime]] = None,
        on_log: Optional[Callable[[str], None]] = None,
        on_row_update: Optional[Callable[[int, SendResultRow], None]] = None,
        on_progress: Optional[Callable[[int, int], None]] = None,
        on_countdown: Optional[Callable[[int, str], None]] = None,
        on_checkpoint: Optional[Callable[[int, int], None]] = None,
        on_finished: Optional[Callable[[str, List[SendResultRow]], None]] = None,
    ):
        self.customers = customers
        self.message_template = message_template
        self.settings = settings
        self.store = store
        self.known_labels = known_labels or []
        self.campaign_state = campaign_state
        self.persist_checkpoint_in_dry_run = persist_checkpoint_in_dry_run
        self._now: Callable[[], datetime] = now_fn or datetime.now

        if start_index is not None:
            self.start_index = min(max(0, int(start_index)), len(self.customers))
        elif campaign_state is not None:
            self.start_index = min(max(0, int(campaign_state.next_index)), len(self.customers))
        else:
            self.start_index = 0

        self.last_checkpoint_index: int = self.start_index
        self.stop_event = threading.Event()
        self.pause_event = threading.Event()  # set = paused
        self.skip_wait_event = threading.Event()

        self.on_log = on_log or (lambda s: None)
        self.on_row_update = on_row_update or (lambda idx, row: None)
        self.on_progress = on_progress or (lambda done, total: None)
        self.on_countdown = on_countdown or (lambda secs, msg: None)
        self.on_checkpoint = on_checkpoint or (lambda next_idx, total: None)
        self.on_finished = on_finished or (lambda summary, rows: None)

        self.driver = driver or ZaloDriver(
            zalo_exe_path=settings.zalo_exe_path,
            calibration=settings.calibration,
            log_cb=self.on_log,
            stop_check=self.is_stopped,
            background_mode=settings.background_mode,
        )
        self.results: List[SendResultRow] = []

    def is_stopped(self) -> bool:
        return self.stop_event.is_set()

    def request_stop(self) -> None:
        self.stop_event.set()
        self.pause_event.clear()
        self.skip_wait_event.set()

    def set_paused(self, paused: bool) -> None:
        if paused:
            self.pause_event.set()
        else:
            self.pause_event.clear()

    def skip_current_wait(self) -> None:
        self.skip_wait_event.set()

    def _wait_if_paused(self) -> None:
        while self.pause_event.is_set() and not self.stop_event.is_set():
            self.on_countdown(-1, "Đang tạm dừng...")
            time.sleep(0.2)

    def _sleep_countdown(self, total_seconds: int, reason_prefix: str) -> None:
        self.skip_wait_event.clear()
        remaining = max(0, int(total_seconds))
        while remaining > 0 and not self.stop_event.is_set():
            self._wait_if_paused()
            if self.stop_event.is_set() or self.skip_wait_event.is_set():
                break
            self.on_countdown(remaining, f"{reason_prefix}: {_format_clock_countdown(remaining)}")
            time.sleep(1.0)
            remaining -= 1
        self.on_countdown(0, "")

    def _sleep_until(self, target_dt: datetime, reason_prefix: str) -> None:
        """Wall-clock accurate countdown until target_dt (zero drift over multi-hour / overnight waits)."""
        self.skip_wait_event.clear()
        initial_rem = int(math.ceil((target_dt - self._now()).total_seconds()))
        if initial_rem <= 0:
            return
        if self.settings.dry_run:
            sim_secs = min(initial_rem, 5)
            self.on_log(
                f"  -> [Giả lập] Rút gọn thời gian nghỉ còn {sim_secs} giây "
                f"(chạy thật sẽ nghỉ tới {target_dt.strftime('%H:%M:%S %d/%m')})."
            )
            self._sleep_countdown(sim_secs, f"{reason_prefix} (giả lập)")
            return

        # Release cached UIA COM objects before long waits so Zalo reconnects cleanly after waking up
        if initial_rem > 60 and hasattr(self.driver, "release_uia_objects"):
            try:
                self.driver.release_uia_objects()
            except Exception:
                pass

        while not self.stop_event.is_set():
            self._wait_if_paused()
            if self.stop_event.is_set() or self.skip_wait_event.is_set():
                break
            remaining = int(math.ceil((target_dt - self._now()).total_seconds()))
            if remaining <= 0:
                break
            self.on_countdown(remaining, f"{reason_prefix}: {_format_clock_countdown(remaining)}")
            time.sleep(1.0)
        self.on_countdown(0, "")

    def _advance_checkpoint(self, row_idx: int, res_row: SendResultRow) -> None:
        """Persist cursor atomically after a row finishes (or is cleanly skipped)."""
        next_idx = min(row_idx + 1, len(self.customers))
        self.last_checkpoint_index = next_idx
        if self.campaign_state is not None and (not self.settings.dry_run or self.persist_checkpoint_in_dry_run):
            self.campaign_state.total_customers = len(self.customers)
            self.campaign_state.next_index = next_idx
            self.campaign_state.row_statuses[str(row_idx)] = {
                "msg_status": res_row.msg_status,
                "label_status": res_row.label_status,
                "friend_status": res_row.friend_status,
                "alias_status": res_row.alias_status,
                "timestamp": res_row.timestamp,
            }
            self.store.save_checkpoint(self.campaign_state)
        self.on_checkpoint(next_idx, len(self.customers))

    def _enrich_customer_with_zalo_name(
        self,
        cust: CustomerRecord,
        zalo_display_name: str,
        zalo_gender: str = "",
    ) -> CustomerRecord:
        """Enrich customer with live Zalo display name ({ten_zalo}) and live Zalo gender ({gioi_tinh}: Nam->Anh, Nữ->Chị)."""
        zname = (zalo_display_name or "").strip()
        if zname.lower() in {
            "zalo",
            "danh sách bạn bè",
            "danh sách nhóm",
            "lời mời kết bạn",
            "thông tin tài khoản",
            "thông tin cá nhân",
            "thêm bạn",
        }:
            zname = ""

        z_gender = (zalo_gender or "").strip()
        if z_gender.lower() in ("nam", "male"):
            z_gender = "Nam"
        elif z_gender.lower() in ("nữ", "nu", "female"):
            z_gender = "Nữ"
        else:
            z_gender = ""

        effective_gender = z_gender or (getattr(cust, "gender", "") or "").strip()
        if not effective_gender and zname:
            effective_gender = infer_vn_gender_from_name(zname)

        if z_gender:
            # Live Zalo profile gender always wins for {gioi_tinh}/{danh_xung}!
            effective_sal = gender_to_salutation(z_gender, default_salutation=self.settings.default_salutation)
        elif effective_gender and cust.salutation in ("", self.settings.default_salutation):
            effective_sal = gender_to_salutation(effective_gender, default_salutation=self.settings.default_salutation)
        else:
            effective_sal = cust.salutation or self.settings.default_salutation

        effective_zalo = zname or (getattr(cust, "zalo_name", "") or "").strip()

        if cust.full_name.strip():
            # Preserve exact Excel name, while attaching real Zalo name ({ten_zalo}) and live Zalo gender ({gioi_tinh})!
            enriched = CustomerRecord.from_dict(cust.to_dict())
            enriched.zalo_name = effective_zalo
            enriched.gender = effective_gender
            enriched.salutation = effective_sal
            return enriched

        if not effective_zalo:
            enriched = CustomerRecord.from_dict(cust.to_dict())
            enriched.gender = effective_gender
            enriched.salutation = effective_sal
            return enriched

        explicit_sal = "" if effective_sal == self.settings.default_salutation else effective_sal
        enriched = build_customer_record(
            raw_name=effective_zalo,
            raw_phone=cust.phone,
            note=cust.note,
            salutation_raw=explicit_sal,
            default_salutation=self.settings.default_salutation,
            unit_code=cust.unit_code,
            zalo_name=effective_zalo,
            gender_raw=effective_gender,
        )
        if enriched.is_valid:
            enriched.extra = dict(cust.extra)
            return enriched
        return cust

    def run(self) -> List[SendResultRow]:
        total_customers = len(self.customers)
        if total_customers == 0 or self.start_index >= total_customers:
            msg = (
                "Danh sách hiện tại đã chạy hết toàn bộ khách hàng! "
                "(Bấm 'Chạy lại từ đầu' nếu bạn muốn kiểm tra lại từ dòng #1)."
                if total_customers > 0
                else "Không có khách hàng nào trong danh sách."
            )
            self.on_progress(total_customers, max(1, total_customers))
            self.on_log(msg)
            self.on_finished(msg, self.results)
            return self.results

        history = self.store.load_history()
        # Pre-seed seen_phones with all valid phones already before start_index so duplicates never slip across resume!
        seen_phones: Set[str] = {
            c.phone for c in self.customers[: self.start_index] if c.is_valid and c.phone
        }

        # Mandatory: Saving Customer Name + Phone is ALWAYS enabled and includes {sdt}
        effective_alias_template = ensure_phone_in_alias_template(self.settings.alias_template)
        mandatory_save_alias = True

        # Estimate target rows for progress bar
        remaining_slice = self.customers[self.start_index :]
        remaining_total = len(remaining_slice)
        if self.settings.max_per_run > 0:
            # Count how many valid non-duplicate rows remain up to max_per_run
            est_seen = set(seen_phones)
            est_actionable = 0
            for c in remaining_slice:
                if not c.is_valid or not c.phone:
                    continue
                if c.phone in est_seen:
                    continue
                if self.settings.skip_already_sent_history and not self.settings.dry_run and _is_history_sent(history.get(c.phone)):
                    est_seen.add(c.phone)
                    continue
                est_seen.add(c.phone)
                est_actionable += 1
            progress_total = min(self.settings.max_per_run, est_actionable) if est_actionable > 0 else remaining_total
        else:
            progress_total = remaining_total

        self.on_progress(0, max(1, progress_total))

        mode_label = "CHẠY THỬ (GIẢ LẬP - KHÔNG GỬI THẬT)" if self.settings.dry_run else "CHẠY THẬT TRÊN ZALO PC"
        resume_note = (
            f"Tiếp tục từ dòng #{self.start_index + 1}/{total_customers}"
            if self.start_index > 0
            else f"Bắt đầu từ dòng #1/{total_customers}"
        )
        limit_note = (
            f"Giới hạn {self.settings.max_per_run} khách/lượt"
            if self.settings.max_per_run > 0
            else "Chạy liên tục hết danh sách"
        )
        hourly_enabled = bool(self.settings.hourly_repeat_enabled and int(self.settings.hourly_quota or 0) > 0)
        hourly_quota = max(1, int(self.settings.hourly_quota or 50))
        hourly_note = (
            f"Lặp theo giờ: {hourly_quota} data/giờ -> nghỉ tới đầu giờ sau"
            + (" (tự chờ 00:00 ngày sau nếu giới hạn ngày)" if self.settings.auto_wait_midnight_on_daily_limit else "")
            if hourly_enabled
            else "Lặp theo khung giờ: Tắt"
        )
        bg_note = "Chạy ngầm (không chiếm chuột)" if self.settings.background_mode else "Chế độ trực tiếp"
        self.on_log(f"=== [{mode_label}] {resume_note} ({limit_note} | {bg_note}) ===")
        self.on_log(f"=== {hourly_note} ===")
        self.on_log(
            f"=== Quy trình bắt buộc: Tìm SĐT -> Chặn tuyệt đối nhóm chat -> Gửi tin+ảnh (1 lần) -> "
            f"Lưu tên+SĐT ({effective_alias_template}) -> "
            f"Phân loại ({self.settings.label_name if self.settings.enable_label else 'Tắt'}) -> "
            f"Kết bạn ({'Bật' if self.settings.enable_add_friend else 'Tắt'}) ==="
        )

        sent_in_session = 0
        actionable_done = 0
        ok_count = 0
        fail_count = 0
        blocked_count = 0
        skipped_dup_count = 0
        skipped_invalid_count = 0
        skipped_friend_count = 0
        aborted_reason = ""
        limit_reached = False
        hit_rate_limit = False
        last_my_docs_sig: Optional[Tuple[int, int, int, str]] = None

        def _send_my_docs_report(reason_text: str, sig_kind: str) -> None:
            nonlocal last_my_docs_sig
            if not getattr(self.settings, "auto_report_my_documents", True) or self.settings.dry_run:
                return
            if not hasattr(self.driver, "send_report_to_my_documents"):
                return
            sig = (self.last_checkpoint_index, ok_count, fail_count, sig_kind)
            if last_my_docs_sig == sig:
                return
            src_name = self.campaign_state.source_name if self.campaign_state else ""
            lbl_used = self.settings.label_name.strip() if self.settings.enable_label else ""
            not_found_or_err = max(0, fail_count - blocked_count)
            skipped_all = skipped_dup_count + skipped_invalid_count + skipped_friend_count
            report_msg = format_campaign_my_docs_report(
                reason=reason_text,
                source_name=src_name,
                total_customers=total_customers,
                next_index=self.last_checkpoint_index,
                ok_count=ok_count,
                blocked_count=blocked_count,
                not_found_or_err_count=not_found_or_err,
                skipped_count=skipped_all,
                label_name=lbl_used,
                timestamp_dt=self._now(),
            )
            try:
                rep_ok, rep_msg = self.driver.send_report_to_my_documents(report_msg)
                if rep_ok:
                    last_my_docs_sig = sig
                    self.on_log(f"📨 {rep_msg}")
                else:
                    self.on_log(f"⚠️ Chưa gửi được báo cáo My Documents: {rep_msg}")
            except Exception as rep_err:
                self.on_log(f"⚠️ Lỗi gửi báo cáo My Documents: {rep_err}")

        start_now = self._now()
        current_hour_key = (start_now.year, start_now.month, start_now.day, start_now.hour)
        hourly_done = 0
        consecutive_hourly_limits = 0
        consecutive_daily_limits = 0
        consecutive_ui_errors = 0

        row_idx = self.start_index
        while row_idx < total_customers:
            if self.stop_event.is_set():
                aborted_reason = "Đã dừng theo yêu cầu."
                break
            self._wait_if_paused()
            if self.stop_event.is_set():
                aborted_reason = "Đã dừng theo yêu cầu."
                break

            cust = self.customers[row_idx]
            now_dt = self._now()
            now_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")

            # 1) Invalid Vietnamese phone -> skip immediately & advance checkpoint (does not consume hourly quota)
            if not cust.is_valid or not cust.phone:
                skipped_invalid_count += 1
                res_row = SendResultRow(
                    index=row_idx + 1,
                    full_name=cust.full_name or cust.raw_name,
                    phone=cust.phone or cust.raw_phone,
                    carrier=cust.carrier,
                    msg_status="Bỏ qua (SĐT sai chuẩn)",
                    label_status="-",
                    friend_status="-",
                    alias_status="-",
                    timestamp=now_dt.strftime("%H:%M:%S"),
                    detail=cust.parse_note or "SĐT không hợp lệ",
                )
                self.results.append(res_row)
                self.on_row_update(row_idx, res_row)
                self._advance_checkpoint(row_idx, res_row)
                if self.settings.max_per_run <= 0:
                    self.on_progress(row_idx - self.start_index + 1, progress_total)
                row_idx += 1
                continue

            # 2) Duplicate phone inside dataset (including across resume boundaries) -> SKIP, never send!
            if cust.phone in seen_phones:
                skipped_dup_count += 1
                res_row = SendResultRow(
                    index=row_idx + 1,
                    full_name=cust.full_name or cust.raw_name,
                    phone=cust.phone,
                    carrier=cust.carrier,
                    msg_status="Bỏ qua (Số trùng trong danh sách)",
                    label_status="-",
                    friend_status="-",
                    alias_status="-",
                    timestamp=now_dt.strftime("%H:%M:%S"),
                    detail="Số điện thoại trùng lặp — bỏ qua không gửi tin nhắn",
                )
                self.results.append(res_row)
                self.on_row_update(row_idx, res_row)
                self._advance_checkpoint(row_idx, res_row)
                self.on_log(f"[Dòng #{row_idx + 1}] ⏭ Bỏ qua số trùng trong danh sách: {cust.phone}")
                if self.settings.max_per_run <= 0:
                    self.on_progress(row_idx - self.start_index + 1, progress_total)
                row_idx += 1
                continue

            # 3) Duplicate phone already sent in history -> SKIP, never send!
            prev = history.get(cust.phone)
            if self.settings.skip_already_sent_history and not self.settings.dry_run and _is_history_sent(prev):
                seen_phones.add(cust.phone)
                skipped_dup_count += 1
                res_row = SendResultRow(
                    index=row_idx + 1,
                    full_name=cust.full_name or prev.get("name", ""),
                    phone=cust.phone,
                    carrier=cust.carrier,
                    msg_status="Bỏ qua (Đã gửi trước đó)",
                    label_status=prev.get("label_name", "-"),
                    friend_status="Đã xử lý" if prev.get("friend_added") else "-",
                    alias_status=prev.get("alias_saved", "-"),
                    timestamp=prev.get("timestamp", "-"),
                    detail="Số trùng trong lịch sử đã gửi — bỏ qua không gửi tin nhắn",
                )
                self.results.append(res_row)
                self.on_row_update(row_idx, res_row)
                self._advance_checkpoint(row_idx, res_row)
                self.on_log(f"[Dòng #{row_idx + 1}] ⏭ Bỏ qua số đã gửi trước đó: {cust.phone}")
                if self.settings.max_per_run <= 0:
                    self.on_progress(row_idx - self.start_index + 1, progress_total)
                row_idx += 1
                continue

            # 4) Enforce optional per-run cap BEFORE touching row_idx so checkpoint remains right at row_idx!
            if self.settings.max_per_run > 0 and actionable_done >= self.settings.max_per_run:
                limit_reached = True
                break

            # 5) Natural clock-hour rollover check (e.g. started at 08:45, clock passed 09:00 before hitting 50)
            if hourly_enabled:
                now_hour_key = (now_dt.year, now_dt.month, now_dt.day, now_dt.hour)
                if now_hour_key != current_hour_key:
                    current_hour_key = now_hour_key
                    hourly_done = 0

            seen_phones.add(cust.phone)

            all_folder_imgs = list_images_in_folder(self.settings.image_folder)
            selected_images = select_images_from_folder(
                self.settings.image_folder,
                max_images=MAX_IMAGES_PER_MESSAGE,
            )

            slot_tag = f" | Khung {current_hour_key[3]:02d}h: {hourly_done + 1}/{hourly_quota}" if hourly_enabled else ""
            unit_tag = f" | Mã căn: {cust.unit_code}" if cust.unit_code else ""
            self.on_log(
                f"[Dòng #{row_idx + 1}/{total_customers}{slot_tag}{unit_tag}] Đang xử lý: "
                f"{cust.full_name or 'Khách'} ({cust.phone})..."
            )
            if selected_images:
                self.on_log(
                    f"  -> Đính kèm {len(selected_images)}/{len(all_folder_imgs)} ảnh từ thư mục "
                    f"'{Path(self.settings.image_folder).name}'"
                )

            performed_network_action = False
            not_found_pause = False

            if self.settings.dry_run:
                time.sleep(0.25)
                personalized_msg = render_message(self.message_template, cust, use_spintax=True)
                alias_str = cust.format_alias(effective_alias_template)
                lbl_res = (
                    f"Giả lập: Đã thêm vào '{self.settings.label_name}'"
                    if (self.settings.enable_label and self.settings.label_name)
                    else "Tắt"
                )
                fr_res = "Giả lập: Đã gửi lời mời kết bạn" if self.settings.enable_add_friend else "Tắt"
                al_res = f"Giả lập: Đã lưu {alias_str}"
                img_note = f" | Ảnh: {len(selected_images)} ảnh" if selected_images else ""
                res_row = SendResultRow(
                    index=row_idx + 1,
                    full_name=cust.full_name or "Khách hàng",
                    phone=cust.phone,
                    carrier=cust.carrier,
                    msg_status="Thành công (Giả lập)",
                    label_status=lbl_res,
                    friend_status=fr_res,
                    alias_status=al_res,
                    timestamp=now_str,
                    detail=f"Xem trước tin: {personalized_msg[:60]}...{img_note}",
                    unit_code=cust.unit_code,
                )
                ok_count += 1
                sent_in_session += 1
                actionable_done += 1
                hourly_done += 1
                performed_network_action = True
                self.results.append(res_row)
                self.on_row_update(row_idx, res_row)
                self._advance_checkpoint(row_idx, res_row)
                self.on_log(f"  -> [Giả lập OK] {cust.phone} | Lưu tên+SĐT: {alias_str}{img_note}")
            else:
                try:
                    try:
                        lookup: LookupResult = self.driver.lookup_phone(cust.phone)
                    except (ZaloRateLimitError, ZaloNotLoggedInError, ZaloNotRunningError, ZaloAbortedError):
                        raise
                    except ZaloError as first_lookup_err:
                        # Auto-recover once on transient UI/window/focus drift (e.g. Zalo resized/minimized/stuck modal)
                        self.on_log(
                            f"  -> 🔄 Gặp lỗi thao tác ({first_lookup_err}) — tự kết nối lại & dọn giao diện Zalo, thử lại 1 lần..."
                        )
                        if hasattr(self.driver, "recover_ui_state"):
                            try:
                                self.driver.recover_ui_state()
                            except (ZaloNotLoggedInError, ZaloNotRunningError, ZaloAbortedError):
                                raise
                            except Exception:
                                if hasattr(self.driver, "release_uia_objects"):
                                    try:
                                        self.driver.release_uia_objects()
                                    except Exception:
                                        pass
                        elif hasattr(self.driver, "release_uia_objects"):
                            try:
                                self.driver.release_uia_objects()
                            except Exception:
                                pass
                        time.sleep(0.45)
                        lookup = self.driver.lookup_phone(cust.phone)

                    # Lookup completed cleanly -> reset consecutive UI-error counter & count 1 toward hourly search quota
                    consecutive_ui_errors = 0
                    hourly_done += 1
                    consecutive_hourly_limits = 0
                    consecutive_daily_limits = 0

                    if not lookup.found:
                        fail_count += 1
                        actionable_done += 1
                        # User requirement: when phone is not registered/not found on Zalo,
                        # pause 3-5 seconds (NOT the full send interval) then take the next row!
                        performed_network_action = False
                        not_found_pause = True
                        res_row = SendResultRow(
                            index=row_idx + 1,
                            full_name=cust.full_name or lookup.display_name,
                            phone=cust.phone,
                            carrier=cust.carrier,
                            msg_status="Chưa đăng ký / Không tìm thấy",
                            label_status="-",
                            friend_status="-",
                            alias_status="-",
                            timestamp=now_str,
                            detail=lookup.reason,
                        )
                        self.store.record_sent(cust.phone, cust.full_name, res_row.msg_status, detail=lookup.reason)
                        history[cust.phone] = {"status": res_row.msg_status}
                        self.results.append(res_row)
                        self.on_row_update(row_idx, res_row)
                        self._advance_checkpoint(row_idx, res_row)
                        self.on_log(f"  -> ⏭ Không tìm thấy trên Zalo — nghỉ 3-5s rồi chuyển data tiếp: {lookup.reason}")
                    elif self.settings.skip_if_already_friend and lookup.is_friend:
                        self.driver.close_modals()
                        actionable_done += 1
                        skipped_friend_count += 1
                        performed_network_action = False
                        not_found_pause = False
                        res_row = SendResultRow(
                            index=row_idx + 1,
                            full_name=cust.full_name or lookup.display_name,
                            phone=cust.phone,
                            carrier=cust.carrier,
                            msg_status="Bỏ qua (Đã là bạn bè)",
                            label_status="-",
                            friend_status="Đã là bạn bè",
                            alias_status="-",
                            timestamp=now_str,
                            detail="Bật chế độ bỏ qua bạn bè",
                        )
                        self.results.append(res_row)
                        self.on_row_update(row_idx, res_row)
                        self._advance_checkpoint(row_idx, res_row)
                        self.on_log("  -> Bỏ qua vì đã là bạn bè.")
                    else:
                        # Enrich customer with live Zalo display name ({ten_zalo}) & live Zalo gender ({gioi_tinh}: Nam->Anh, Nữ->Chị)
                        lookup_gender = getattr(lookup, "gender", "") or ""
                        effective_cust = self._enrich_customer_with_zalo_name(
                            cust,
                            lookup.display_name,
                            zalo_gender=lookup_gender,
                        )
                        # Sync live Zalo gender & Zalo name back onto the active customer record for GUI table display
                        if effective_cust.gender:
                            cust.gender = effective_cust.gender
                            cust.salutation = effective_cust.salutation
                        if effective_cust.zalo_name:
                            cust.zalo_name = effective_cust.zalo_name
                        if lookup_gender or lookup.display_name:
                            g_info = f" | Giới tính Zalo: {lookup_gender} ({effective_cust.salutation})" if lookup_gender else ""
                            self.on_log(f"  -> Hồ sơ Zalo: {lookup.display_name or cust.full_name}{g_info}")
                        personalized_msg = render_message(
                            self.message_template,
                            effective_cust,
                            use_spintax=True,
                            zalo_name=lookup.display_name,
                        )
                        friend_greet = render_message(
                            self.settings.friend_greeting_template,
                            effective_cust,
                            use_spintax=True,
                            zalo_name=lookup.display_name,
                        )
                        # Always prioritize customer's real Zalo name: 'Tên Zalo của khách - SĐT'
                        alias_str = format_zalo_alias(lookup.display_name, effective_cust, effective_alias_template)

                        try:
                            send_res: SendMessageResult = self.driver.send_message_from_profile(
                                personalized_msg,
                                image_paths=selected_images,
                                expected_name=lookup.display_name,
                            )
                        except TypeError:
                            try:
                                send_res = self.driver.send_message_from_profile(
                                    personalized_msg,
                                    image_paths=selected_images,
                                )
                            except TypeError:
                                send_res = self.driver.send_message_from_profile(
                                    personalized_msg,
                                    image_path=str(selected_images[0]) if selected_images else "",
                                )

                        if not send_res.success:
                            fail_count += 1
                            actionable_done += 1
                            is_safety_abort = (send_res.reason or "").lower().startswith("an toàn:")
                            is_stranger_blocked = bool(send_res.blocked)
                            # On blocked stranger or safety abort: pause 3-5s instead of full 1-5 min send interval!
                            performed_network_action = not (is_safety_abort or is_stranger_blocked)
                            not_found_pause = is_safety_abort or is_stranger_blocked

                            if is_stranger_blocked:
                                blocked_count += 1
                                status_txt = "Chặn người lạ (Đã lưu DS)"
                                try:
                                    self.store.record_blocked_stranger(
                                        phone=cust.phone,
                                        full_name=effective_cust.full_name or cust.raw_name,
                                        zalo_name=lookup.display_name or "",
                                        carrier=cust.carrier,
                                        reason=send_res.reason,
                                        source_name=self.campaign_state.source_name if self.campaign_state else "",
                                    )
                                except Exception:
                                    pass
                                # Auto-delete the blocked conversation on Zalo sidebar ('Xóa hội thoại') so inbox stays clean!
                                del_note = ""
                                if hasattr(self.driver, "delete_active_conversation"):
                                    try:
                                        del_ok, del_msg = self.driver.delete_active_conversation(
                                            target_name=lookup.display_name or effective_cust.full_name or ""
                                        )
                                        if del_ok:
                                            status_txt = "Chặn người lạ (Đã lưu DS & Xóa chat)"
                                            del_note = f" | {del_msg}"
                                            self.on_log(f"  -> 🗑 {del_msg}")
                                        else:
                                            del_note = f" | Chưa xóa: {del_msg}"
                                            self.on_log(f"  -> ⚠️ Chưa xóa được hội thoại: {del_msg}")
                                    except Exception as del_err:
                                        self.on_log(f"  -> ⚠️ Bỏ qua xóa hội thoại do lỗi: {del_err}")
                            elif is_safety_abort:
                                status_txt = "Chặn an toàn (Không gửi nhóm)"
                                del_note = ""
                            else:
                                status_txt = "Thất bại (Chặn người lạ / Lỗi)"
                                del_note = ""

                            res_row = SendResultRow(
                                index=row_idx + 1,
                                full_name=effective_cust.full_name or lookup.display_name,
                                phone=cust.phone,
                                carrier=cust.carrier,
                                msg_status=status_txt,
                                label_status="Không gắn (chặn người lạ)" if is_stranger_blocked else "Không gắn (gửi lỗi)",
                                friend_status="Không kết bạn (chặn người lạ)" if is_stranger_blocked else "Không kết bạn (gửi lỗi)",
                                alias_status="Không lưu (chặn người lạ)" if is_stranger_blocked else "Không lưu (gửi lỗi)",
                                timestamp=now_str,
                                detail=f"{send_res.reason}{del_note}",
                            )
                            self.store.record_sent(
                                cust.phone,
                                effective_cust.full_name,
                                res_row.msg_status,
                                detail=send_res.reason,
                            )
                            history[cust.phone] = {"status": res_row.msg_status}
                            self.results.append(res_row)
                            self.on_row_update(row_idx, res_row)
                            self._advance_checkpoint(row_idx, res_row)
                            if is_stranger_blocked:
                                self.on_log(
                                    f"  -> 🚫 Khách chặn người lạ ({cust.phone}) — đã lưu vào danh sách báo cáo Chặn người lạ, nghỉ 3-5s chuyển khách tiếp."
                                )
                            else:
                                self.on_log(f"  -> Thất bại: {send_res.reason}")
                        else:
                            ok_count += 1
                            sent_in_session += 1
                            actionable_done += 1
                            performed_network_action = True

                            # Post-send Step 1: MANDATORY Save Name + Phone ('Đặt tên gợi nhớ') & Auto Add Friend
                            fr_status, al_status = self.driver.add_friend_and_save_alias(
                                already_friend=lookup.is_friend,
                                request_pending=lookup.request_pending,
                                enable_add_friend=self.settings.enable_add_friend,
                                friend_greeting=friend_greet,
                                enable_save_alias=mandatory_save_alias,
                                alias_name=alias_str,
                            )

                            # Post-send Step 2: Add customer into requested 'Phân loại' tag on Zalo
                            lbl_status = "Tắt"
                            if self.settings.enable_label and self.settings.label_name.strip():
                                lbl_ok, lbl_msg = self.driver.assign_label(
                                    self.settings.label_name.strip(),
                                    known_labels=self.known_labels,
                                )
                                lbl_status = lbl_msg
                                if not lbl_ok:
                                    self.on_log(f"  -> ⚠️ Cảnh báo gắn Phân loại: {lbl_msg}")

                            # Always persist customer Name + Phone into master deduplicated contact book (.vcf + .json)
                            try:
                                self.store.record_saved_contact(
                                    phone=cust.phone,
                                    full_name=effective_cust.full_name or "Khách hàng",
                                    alias=alias_str,
                                    label_name=lbl_status,
                                    zalo_alias_status=al_status,
                                )
                            except Exception:
                                pass

                            friend_ok = _is_friend_action_ok(fr_status)
                            zalo_detail = f"Zalo: {lookup.display_name}" if lookup.display_name else f"SĐT: {cust.phone}"
                            if effective_cust.unit_code:
                                zalo_detail = f"Mã căn: {effective_cust.unit_code} | {zalo_detail}"

                            res_row = SendResultRow(
                                index=row_idx + 1,
                                full_name=effective_cust.full_name or lookup.display_name or "Khách hàng",
                                phone=cust.phone,
                                carrier=cust.carrier,
                                msg_status="Gửi thành công",
                                label_status=lbl_status,
                                friend_status=fr_status,
                                alias_status=al_status,
                                timestamp=now_str,
                                detail=zalo_detail,
                                unit_code=effective_cust.unit_code,
                            )
                            self.store.record_sent(
                                phone=cust.phone,
                                name=res_row.full_name,
                                status="Gửi thành công",
                                label_name=lbl_status,
                                friend_added=friend_ok,
                                alias_saved=al_status,
                                detail=res_row.detail,
                            )
                            history[cust.phone] = {
                                "phone": cust.phone,
                                "name": res_row.full_name,
                                "status": "Gửi thành công",
                                "label_name": lbl_status,
                                "friend_added": friend_ok,
                                "alias_saved": al_status,
                                "timestamp": now_str,
                            }
                            self.results.append(res_row)
                            self.on_row_update(row_idx, res_row)
                            self._advance_checkpoint(row_idx, res_row)
                            self.on_log(
                                f"  -> [THÀNH CÔNG] Phân loại: {lbl_status} | "
                                f"Lưu tên+SĐT: {al_status} | Kết bạn: {fr_status}"
                            )

                except ZaloAbortedError:
                    # Do NOT advance checkpoint — this customer was interrupted and will be resumed next time!
                    seen_phones.discard(cust.phone)
                    aborted_reason = f"Đã dừng theo yêu cầu tại dòng #{row_idx + 1} (đã lưu vị trí chạy tiếp)."
                    break
                except ZaloRateLimitError as rate_err:
                    # Do NOT advance checkpoint — row_idx stays right here for exact retry/resume!
                    seen_phones.discard(cust.phone)
                    limit_kind = getattr(rate_err, "limit_kind", "generic")

                    # A) Hourly phone-search limit hit early -> auto-rest until top of next clock hour and RETRY row_idx!
                    if (
                        hourly_enabled
                        and limit_kind == "hourly_search"
                        and consecutive_hourly_limits == 0
                        and consecutive_daily_limits == 0
                    ):
                        consecutive_hourly_limits += 1
                        target_reset = next_clock_hour_reset(self._now(), buffer_seconds=15)
                        wait_secs = max(1, int(math.ceil((target_reset - self._now()).total_seconds())))
                        self.on_log(
                            f"⏰ {rate_err} Nghỉ {_format_duration_vi(wait_secs)} chờ reset giờ Zalo "
                            f"đến {target_reset.strftime('%H:%M:%S')} rồi chạy tiếp từ dòng #{row_idx + 1}..."
                        )
                        self._sleep_until(
                            target_reset,
                            f"⏰ Zalo giới hạn giờ — chờ reset {target_reset.strftime('%H:%M')}",
                        )
                        if self.stop_event.is_set():
                            aborted_reason = f"Đã dừng theo yêu cầu tại dòng #{row_idx + 1} (đã lưu vị trí chạy tiếp)."
                            break
                        now_after = self._now()
                        current_hour_key = (now_after.year, now_after.month, now_after.day, now_after.hour)
                        hourly_done = 0
                        self.on_log(
                            f"🔄 Đã reset khung giờ ({now_after.strftime('%H:%M')}) — tiếp tục thử lại dòng #{row_idx + 1}..."
                        )
                        continue

                    # B) Daily search limit (or consecutive hourly limit right after reset) -> wait until 00:00 next day!
                    hit_rate_limit = True
                    is_daily_limit = limit_kind == "daily_search" or (
                        limit_kind == "hourly_search"
                        and (consecutive_hourly_limits >= 1 or consecutive_daily_limits >= 1)
                    )
                    if hourly_enabled and is_daily_limit and self.settings.auto_wait_midnight_on_daily_limit:
                        if consecutive_daily_limits >= 1:
                            aborted_reason = (
                                f"{rate_err} (Zalo vẫn báo giới hạn sau 00:00 — dừng an toàn tại dòng #{row_idx + 1})."
                            )
                            self.on_log(f"!!! DỪNG AN TOÀN: {aborted_reason}")
                            break
                        consecutive_daily_limits += 1
                        consecutive_hourly_limits = 0
                        target_midnight = next_midnight_reset(self._now(), buffer_seconds=30)
                        wait_secs = max(1, int(math.ceil((target_midnight - self._now()).total_seconds())))
                        self.on_log(
                            f"🌙 Zalo đạt giới hạn tìm kiếm trong ngày tại dòng #{row_idx + 1}! "
                            f"Tự động nghỉ {_format_duration_vi(wait_secs)} đến "
                            f"{target_midnight.strftime('%H:%M:%S ngày %d/%m/%Y')} rồi tiếp tục chạy..."
                        )
                        _send_my_docs_report(
                            f"Zalo đạt giới hạn tìm kiếm ngày — nghỉ chờ reset 00:00 ngày {target_midnight.strftime('%d/%m')}",
                            sig_kind="daily_limit",
                        )
                        self._sleep_until(
                            target_midnight,
                            f"🌙 Chờ Zalo reset 00:00 ngày {target_midnight.strftime('%d/%m')}",
                        )
                        if self.stop_event.is_set():
                            aborted_reason = f"Đã dừng theo yêu cầu tại dòng #{row_idx + 1} (đã lưu vị trí chạy tiếp)."
                            break
                        now_after = self._now()
                        current_hour_key = (now_after.year, now_after.month, now_after.day, now_after.hour)
                        hourly_done = 0
                        self.on_log(
                            f"🌅 Đã sang ngày mới ({now_after.strftime('%d/%m/%Y %H:%M')}) — "
                            f"Zalo reset lượt tìm kiếm! Tiếp tục chạy từ dòng #{row_idx + 1}..."
                        )
                        continue

                    # C) Stranger-message restriction OR repeat/midnight auto-wait OFF -> stop safely & preserve checkpoint!
                    aborted_reason = f"{rate_err} (Đã lưu vị trí dừng tại dòng #{row_idx + 1} để chạy tiếp sau)."
                    self.on_log(f"!!! DỪNG AN TOÀN: {aborted_reason}")
                    break
                except (ZaloNotLoggedInError, ZaloNotRunningError) as fatal_err:
                    # Do NOT advance checkpoint — resume starts right back at row_idx!
                    seen_phones.discard(cust.phone)
                    aborted_reason = f"{fatal_err} (Đã lưu vị trí dừng tại dòng #{row_idx + 1} để chạy tiếp sau)."
                    self.on_log(f"!!! DỪNG AN TOÀN: {aborted_reason}")
                    break
                except ZaloError as err:
                    consecutive_ui_errors += 1
                    if consecutive_ui_errors >= 3:
                        # Circuit breaker: NEVER burn through 20 customers in a row on repeated UI failure!
                        # Preserve exact checkpoint at row_idx so zero customers are lost!
                        seen_phones.discard(cust.phone)
                        aborted_reason = (
                            f"Dừng an toàn sau {consecutive_ui_errors} lỗi thao tác liên tiếp ({err}). "
                            f"Đã giữ nguyên vị trí dòng #{row_idx + 1} để chạy tiếp sau khi kiểm tra Zalo!"
                        )
                        self.on_log(f"!!! DỪNG AN TOÀN: {aborted_reason}")
                        break
                    fail_count += 1
                    actionable_done += 1
                    performed_network_action = True
                    res_row = SendResultRow(
                        index=row_idx + 1,
                        full_name=cust.full_name,
                        phone=cust.phone,
                        carrier=cust.carrier,
                        msg_status="Lỗi thao tác",
                        label_status="-",
                        friend_status="-",
                        alias_status="-",
                        timestamp=now_str,
                        detail=str(err),
                    )
                    self.results.append(res_row)
                    self.on_row_update(row_idx, res_row)
                    self._advance_checkpoint(row_idx, res_row)
                    self.on_log(f"  -> Lỗi ({consecutive_ui_errors}/3): {err}")
                except Exception as err:
                    fail_count += 1
                    actionable_done += 1
                    performed_network_action = True
                    err_trace = traceback.format_exc()
                    try:
                        reports_dir = self.store.data_dir.parent / "reports"
                        reports_dir.mkdir(parents=True, exist_ok=True)
                        with (reports_dir / "worker_error.log").open("a", encoding="utf-8") as ef:
                            ef.write(f"\n=== [{now_str}] ===\n{err_trace}\n")
                    except Exception:
                        pass
                    res_row = SendResultRow(
                        index=row_idx + 1,
                        full_name=cust.full_name,
                        phone=cust.phone,
                        carrier=cust.carrier,
                        msg_status="Lỗi hệ thống",
                        label_status="-",
                        friend_status="-",
                        alias_status="-",
                        timestamp=now_str,
                        detail=f"{type(err).__name__}: {err}",
                    )
                    self.results.append(res_row)
                    self.on_row_update(row_idx, res_row)
                    self._advance_checkpoint(row_idx, res_row)
                    self.on_log(f"  -> ⚠️ Lỗi không mong muốn ({type(err).__name__}): {err}")

            # Update progress
            if self.settings.max_per_run > 0:
                self.on_progress(actionable_done, max(1, progress_total))
            else:
                self.on_progress(row_idx - self.start_index + 1, max(1, progress_total))

            # Advance cursor to next row before evaluating post-row wait
            row_idx += 1

            # Check if we just finished the last allowed item for this run before sleeping
            has_more_rows = row_idx < total_customers
            hit_cap = self.settings.max_per_run > 0 and actionable_done >= self.settings.max_per_run
            if hit_cap:
                limit_reached = True
                break

            # Hourly Quota Repeat Schedule (e.g. 50 data in 08:00 -> rest until 09:00:15 -> repeat 09h -> 10h -> ...)
            if hourly_enabled and hourly_done >= hourly_quota and has_more_rows and not self.stop_event.is_set():
                target_reset = hour_bucket_reset(current_hour_key, buffer_seconds=15)
                wait_secs = int(math.ceil((target_reset - self._now()).total_seconds()))
                slot_from = f"{current_hour_key[3]:02d}:00"
                slot_to = f"{target_reset.hour:02d}:00"
                if wait_secs > 0:
                    self.on_log(
                        f"⏰ Đã hoàn thành {hourly_done}/{hourly_quota} data khách trong khung giờ {slot_from}–{slot_to}! "
                        f"Nghỉ ngơi {_format_duration_vi(wait_secs)} đến {target_reset.strftime('%H:%M:%S')} "
                        f"rồi chạy tiếp {hourly_quota} data từ dòng #{row_idx + 1}/{total_customers}."
                    )
                    self._sleep_until(target_reset, f"⏰ Đủ {hourly_done}/{hourly_quota} data — nghỉ chờ {slot_to}")
                if not self.stop_event.is_set():
                    now_after = self._now()
                    current_hour_key = (now_after.year, now_after.month, now_after.day, now_after.hour)
                    hourly_done = 0
                    self.on_log(
                        f"🔄 Bắt đầu khung giờ mới ({now_after.strftime('%H:%M')}) — "
                        f"tiếp tục chạy tối đa {hourly_quota} data khách từ dòng #{row_idx + 1}/{total_customers}!"
                    )
                continue

            # Wait interval before next customer:
            # - If phone was NOT found on Zalo -> short safe pause 3-5s then continue next lookup!
            # - If message was sent -> normal configured anti-spam interval / batch pause.
            if not_found_pause and has_more_rows and not self.stop_event.is_set():
                wait_nf = random.randint(3, 5)
                self._sleep_countdown(wait_nf, "Không tìm thấy SĐT — tìm khách tiếp sau")
            elif performed_network_action and has_more_rows and not self.stop_event.is_set():
                if (
                    self.settings.batch_pause_enabled
                    and self.settings.batch_size > 0
                    and sent_in_session > 0
                    and (sent_in_session % self.settings.batch_size == 0)
                ):
                    batch_secs = max(5, int(self.settings.batch_pause_minutes * 60))
                    self.on_log(f"--- Nghỉ giải lao an toàn theo lô ({self.settings.batch_pause_minutes} phút) ---")
                    self._sleep_countdown(batch_secs, "Nghỉ giải lao chống khóa")
                else:
                    base_secs = max(1, int(round(self.settings.interval_minutes * 60)))
                    jitter = (
                        random.randint(-self.settings.jitter_seconds, self.settings.jitter_seconds)
                        if self.settings.jitter_seconds > 0
                        else 0
                    )
                    wait_secs = max(2 if not self.settings.dry_run else 1, base_secs + jitter)
                    if self.settings.dry_run:
                        wait_secs = min(wait_secs, 3)  # Keep dry-run brisk while still showing countdown
                    self._sleep_countdown(wait_secs, "Chờ gửi khách tiếp theo")

        resume_summary = ""
        if self.last_checkpoint_index < total_customers:
            resume_summary = f" | Đã lưu vị trí chạy tiếp: dòng #{self.last_checkpoint_index + 1}/{total_customers}"
        elif total_customers > 0:
            resume_summary = f" | Đã đi hết {total_customers}/{total_customers} dòng data"

        if limit_reached and not aborted_reason:
            aborted_reason = f"Đạt giới hạn {self.settings.max_per_run} khách/lượt."

        # Auto-report final status to Zalo 'My Documents' / 'Cloud của tôi' when finished or rate-limited
        if not self.stop_event.is_set() and (
            actionable_done > 0
            or self.last_checkpoint_index >= total_customers
            or hit_rate_limit
        ):
            final_reason = (
                aborted_reason
                if aborted_reason
                else (
                    "Đã hoàn tất chạy hết danh sách khách hàng"
                    if self.last_checkpoint_index >= total_customers
                    else "Hoàn tất lượt chạy chiến dịch"
                )
            )
            _send_my_docs_report(final_reason, sig_kind="daily_limit" if hit_rate_limit else "finished")

        summary = (
            f"Hoàn tất! Thành công: {ok_count} | Thất bại/Không tìm thấy: {fail_count}"
            + (f" | Bỏ qua trùng: {skipped_dup_count}" if skipped_dup_count else "")
            + (f" | Bỏ qua SĐT sai: {skipped_invalid_count}" if skipped_invalid_count else "")
            + resume_summary
            + (f" | Ghi chú: {aborted_reason}" if aborted_reason else "")
        )
        self.on_log(f"=== {summary} ===")
        self.on_finished(summary, self.results)
        return self.results


class CampaignWorkerThread(QThread):
    """PyQt6 background thread wrapper for CampaignRunner."""

    log_signal = pyqtSignal(str)
    row_signal = pyqtSignal(int, object)
    progress_signal = pyqtSignal(int, int)
    countdown_signal = pyqtSignal(int, str)
    checkpoint_signal = pyqtSignal(int, int)
    finished_signal = pyqtSignal(str, list)

    def __init__(
        self,
        customers: List[CustomerRecord],
        message_template: str,
        settings: CampaignSettings,
        store: DataStore,
        known_labels: Optional[List[str]] = None,
        start_index: Optional[int] = None,
        campaign_state: Optional[CampaignState] = None,
        persist_checkpoint_in_dry_run: bool = False,
    ):
        super().__init__()
        self.runner = CampaignRunner(
            customers=customers,
            message_template=message_template,
            settings=settings,
            store=store,
            known_labels=known_labels,
            start_index=start_index,
            campaign_state=campaign_state,
            persist_checkpoint_in_dry_run=persist_checkpoint_in_dry_run,
            on_log=self.log_signal.emit,
            on_row_update=self.row_signal.emit,
            on_progress=self.progress_signal.emit,
            on_countdown=self.countdown_signal.emit,
            on_checkpoint=self.checkpoint_signal.emit,
            on_finished=self.finished_signal.emit,
        )

    def run(self) -> None:
        with uia_com_scope():
            try:
                self.runner.run()
            except Exception as exc:
                err_trace = traceback.format_exc()
                try:
                    reports_dir = self.runner.store.data_dir.parent / "reports"
                    reports_dir.mkdir(parents=True, exist_ok=True)
                    with (reports_dir / "worker_error.log").open("a", encoding="utf-8") as ef:
                        ef.write(f"\n=== [{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] ===\n{err_trace}\n")
                except Exception:
                    pass
                self.log_signal.emit(f"!!! Lỗi luồng chạy ({type(exc).__name__}): {exc}")
                self.finished_signal.emit(f"Chiến dịch dừng do lỗi: {exc}", list(self.runner.results))
            finally:
                try:
                    self.runner.driver.release_uia_objects()
                except Exception:
                    pass

    def stop(self) -> None:
        self.runner.request_stop()

    def set_paused(self, paused: bool) -> None:
        self.runner.set_paused(paused)

    def skip_wait(self) -> None:
        self.runner.skip_current_wait()


# ----------------------------------------------------------------------
# Ultra-Fast Zalo Phone-Existence Scanner (Filter Active Zalo Accounts Only)
# ----------------------------------------------------------------------
@dataclass
class ZaloScanResult:
    kept_customers: List[CustomerRecord] = field(default_factory=list)
    kept_original_indices: List[int] = field(default_factory=list)
    found_count: int = 0
    not_found_count: int = 0
    invalid_removed_count: int = 0
    duplicate_removed_count: int = 0
    unchecked_count: int = 0
    from_cache_count: int = 0
    hit_daily_limit: bool = False
    stopped_early: bool = False
    dry_run: bool = False
    summary: str = ""


class ZaloExistenceScanner:
    """High-speed Zalo phone existence filter — keeps ONLY phones with active Zalo accounts (+ unchecked if paused early).

    Key optimizations:
    - Instant 0-quota pre-filter for invalid VN phones, duplicate phones, and previously verified phones in cache/history.
    - Reuses open 'Thêm bạn' modal via driver.lookup_phone_fast(keep_modal_open=True) with 0s inter-phone delay.
    - Enriches every found customer with real Zalo display name ({ten_zalo}) and live Zalo gender ({gioi_tinh}: Nam/Nữ).
    - Auto-saves check progress to zalo_check_cache.json so stopping/restarting resumes with ZERO wasted quota.
    - Respects hourly reset / daily 00:00 reset and sends summary report to Zalo 'My Documents' / 'Cloud của tôi'.
    """

    def __init__(
        self,
        customers: List[CustomerRecord],
        settings: CampaignSettings,
        store: DataStore,
        source_name: str = "",
        driver: Optional[ZaloDriver] = None,
        now_fn: Optional[Callable[[], datetime]] = None,
        on_log: Optional[Callable[[str], None]] = None,
        on_row_checked: Optional[Callable[[int, str, Optional[bool], CustomerRecord], None]] = None,
        on_progress: Optional[Callable[[int, int, int, int, int], None]] = None,
        on_countdown: Optional[Callable[[int, str], None]] = None,
        on_finished: Optional[Callable[[ZaloScanResult], None]] = None,
    ):
        self.customers = [CustomerRecord.from_dict(c.to_dict()) for c in customers]
        self.settings = settings
        self.store = store
        self.source_name = source_name or ""
        self._now: Callable[[], datetime] = now_fn or datetime.now
        self.stop_event = threading.Event()
        self.skip_wait_event = threading.Event()

        self.on_log = on_log or (lambda s: None)
        self.on_row_checked = on_row_checked or (lambda idx, st, found, cust: None)
        self.on_progress = on_progress or (lambda done, total, f_cnt, nf_cnt, inv_cnt: None)
        self.on_countdown = on_countdown or (lambda secs, msg: None)
        self.on_finished = on_finished or (lambda res: None)

        self.driver = driver or ZaloDriver(
            zalo_exe_path=settings.zalo_exe_path,
            calibration=settings.calibration,
            log_cb=self.on_log,
            stop_check=self.is_stopped,
            background_mode=settings.background_mode,
        )

    def is_stopped(self) -> bool:
        return self.stop_event.is_set()

    def request_stop(self) -> None:
        self.stop_event.set()
        self.skip_wait_event.set()

    def skip_current_wait(self) -> None:
        self.skip_wait_event.set()

    def _sleep_until(self, target_dt: datetime, reason_prefix: str) -> None:
        self.skip_wait_event.clear()
        initial_rem = int(math.ceil((target_dt - self._now()).total_seconds()))
        if initial_rem <= 0:
            return
        if self.settings.dry_run:
            return
        if initial_rem > 60 and hasattr(self.driver, "release_uia_objects"):
            try:
                self.driver.release_uia_objects()
            except Exception:
                pass
        while not self.stop_event.is_set() and not self.skip_wait_event.is_set():
            rem = int(math.ceil((target_dt - self._now()).total_seconds()))
            if rem <= 0:
                break
            self.on_countdown(rem, f"{reason_prefix}: {_format_clock_countdown(rem)}")
            time.sleep(1.0)
        self.on_countdown(0, "")

    def _apply_found_metadata(
        self,
        cust: CustomerRecord,
        zalo_name: str = "",
        zalo_gender: str = "",
        is_friend: bool = False,
    ) -> None:
        zname = (zalo_name or "").strip()
        if zname and zname.lower() not in {
            "zalo",
            "thông tin tài khoản",
            "thông tin cá nhân",
            "thêm bạn",
        }:
            cust.zalo_name = zname
            if not cust.full_name.strip():
                cust.full_name = zname
                parts = zname.split()
                cust.first_name = parts[-1] if parts else zname

        zg = (zalo_gender or "").strip()
        if zg.lower() in ("nam", "male"):
            zg = "Nam"
        elif zg.lower() in ("nữ", "nu", "female"):
            zg = "Nữ"
        else:
            zg = ""

        if zg:
            cust.gender = zg
            cust.salutation = gender_to_salutation(zg, default_salutation=self.settings.default_salutation)
        elif not cust.gender and cust.zalo_name:
            inferred = infer_vn_gender_from_name(cust.zalo_name)
            if inferred:
                cust.gender = inferred
                if cust.salutation in ("", self.settings.default_salutation):
                    cust.salutation = gender_to_salutation(inferred, default_salutation=self.settings.default_salutation)

        cust.extra["zalo_verified"] = True
        if is_friend:
            cust.extra["zalo_is_friend"] = True

    def run(self) -> ZaloScanResult:
        total = len(self.customers)
        if total == 0:
            res = ZaloScanResult(summary="Không có khách hàng nào để quét Zalo.", dry_run=self.settings.dry_run)
            self.on_finished(res)
            return res

        cache = {} if self.settings.dry_run else self.store.load_zalo_check_cache()
        history = {} if self.settings.dry_run else self.store.load_history()
        blocked = {} if self.settings.dry_run else self.store.load_blocked_strangers()

        # row_states[i]: "invalid" | "duplicate" | "found" | "not_found" | "unchecked"
        row_states: List[str] = ["unchecked"] * total
        seen_phones: Set[str] = set()
        to_check_indices: List[int] = []

        found_cnt = 0
        not_found_cnt = 0
        invalid_cnt = 0
        dup_cnt = 0
        from_cache_cnt = 0

        # Phase 0: Instant zero-quota pre-filtering & cache/history resolution
        for idx, cust in enumerate(self.customers):
            if not cust.is_valid or not cust.phone:
                row_states[idx] = "invalid"
                invalid_cnt += 1
                self.on_row_checked(idx, "❌ SĐT sai (sẽ loại)", False, cust)
                continue
            if cust.phone in seen_phones:
                row_states[idx] = "duplicate"
                dup_cnt += 1
                self.on_row_checked(idx, "⏭ Trùng SĐT (sẽ loại)", False, cust)
                continue
            seen_phones.add(cust.phone)

            cached = cache.get(cust.phone)
            if isinstance(cached, dict) and "exists" in cached:
                from_cache_cnt += 1
                if cached.get("exists"):
                    row_states[idx] = "found"
                    found_cnt += 1
                    self._apply_found_metadata(
                        cust,
                        zalo_name=str(cached.get("zalo_name") or ""),
                        zalo_gender=str(cached.get("gender") or ""),
                        is_friend=bool(cached.get("is_friend")),
                    )
                    self.on_row_checked(idx, "✅ Có Zalo (đã quét)", True, cust)
                else:
                    row_states[idx] = "not_found"
                    not_found_cnt += 1
                    self.on_row_checked(idx, "❌ Không có Zalo (sẽ loại)", False, cust)
                continue

            # Cross-check sent history & blocked strangers (0 Zalo search quota!)
            prev = history.get(cust.phone)
            blk = blocked.get(cust.phone)
            prev_st = str(prev.get("status", "")).lower() if isinstance(prev, dict) else ""
            if blk is not None or any(k in prev_st for k in ("thành công", "chặn người lạ", "đã là bạn bè")):
                from_cache_cnt += 1
                row_states[idx] = "found"
                found_cnt += 1
                blk_zname = str(blk.get("zalo_name") or "") if isinstance(blk, dict) else ""
                self._apply_found_metadata(cust, zalo_name=blk_zname)
                self.on_row_checked(idx, "✅ Có Zalo (từ lịch sử)", True, cust)
                continue
            if "chưa đăng ký" in prev_st or "không tìm thấy" in prev_st:
                from_cache_cnt += 1
                row_states[idx] = "not_found"
                not_found_cnt += 1
                self.on_row_checked(idx, "❌ Không có Zalo (từ lịch sử)", False, cust)
                continue

            to_check_indices.append(idx)

        done_cnt = found_cnt + not_found_cnt + invalid_cnt + dup_cnt
        self.on_progress(done_cnt, total, found_cnt, not_found_cnt, invalid_cnt + dup_cnt)
        mode_tag = "GIẢ LẬP" if self.settings.dry_run else "SIÊU TỐC TRÊN ZALO PC"
        self.on_log(
            f"=== 🔍 QUÉT DATA TỒN TẠI ZALO ({mode_tag}): Tổng {total} dòng | "
            f"SĐT sai: {invalid_cnt} | Trùng: {dup_cnt} | Từ bộ nhớ đệm: {from_cache_cnt} | "
            f"Cần quét trực tiếp: {len(to_check_indices)} ==="
        )

        hourly_enabled = bool(self.settings.hourly_repeat_enabled and int(self.settings.hourly_quota or 0) > 0)
        hourly_quota = max(1, int(self.settings.hourly_quota or 50))
        start_now = self._now()
        current_hour_key = (start_now.year, start_now.month, start_now.day, start_now.hour)
        hourly_done = 0
        consecutive_hourly_limits = 0
        consecutive_daily_limits = 0
        consecutive_ui_errors = 0
        hit_daily_limit = False
        stopped_early = False
        stop_reason = ""
        dirty_cache_count = 0
        my_docs_sent = False

        def _build_current_counts() -> Tuple[int, int]:
            unchk = sum(1 for st in row_states if st == "unchecked")
            kept_n = sum(1 for st in row_states if st in ("found", "unchecked"))
            return unchk, kept_n

        def _send_scan_my_docs(reason_text: str) -> None:
            nonlocal my_docs_sent
            if my_docs_sent or self.settings.dry_run or not getattr(self.settings, "auto_report_my_documents", True):
                return
            if not hasattr(self.driver, "send_report_to_my_documents"):
                return
            unchk, kept_n = _build_current_counts()
            msg = format_scan_my_docs_report(
                reason=reason_text,
                source_name=self.source_name,
                found_count=found_cnt,
                not_found_count=not_found_cnt,
                invalid_removed_count=invalid_cnt + dup_cnt,
                unchecked_count=unchk,
                kept_total=kept_n,
                timestamp_dt=self._now(),
            )
            try:
                ok_rep, rep_msg = self.driver.send_report_to_my_documents(msg)
                if ok_rep:
                    my_docs_sent = True
                    self.on_log(f"📨 {rep_msg}")
                else:
                    self.on_log(f"⚠️ Chưa gửi được báo cáo My Documents: {rep_msg}")
            except Exception as rep_err:
                self.on_log(f"⚠️ Lỗi gửi báo cáo My Documents: {rep_err}")

        # Phase 1: High-speed live Zalo lookup loop
        q_pos = 0
        try:
            while q_pos < len(to_check_indices):
                if self.stop_event.is_set():
                    stopped_early = True
                    stop_reason = "Đã dừng quét theo yêu cầu."
                    break

                now_dt = self._now()
                if hourly_enabled:
                    now_hk = (now_dt.year, now_dt.month, now_dt.day, now_dt.hour)
                    if now_hk != current_hour_key:
                        current_hour_key = now_hk
                        hourly_done = 0

                idx = to_check_indices[q_pos]
                cust = self.customers[idx]

                if self.settings.dry_run:
                    time.sleep(0.02)
                    # Deterministic dry-run preview (approx 75% exists so user can preview clearly)
                    sim_exists = (int(cust.phone[-2:]) % 4) != 0 if cust.phone[-2:].isdigit() else True
                    if sim_exists:
                        row_states[idx] = "found"
                        found_cnt += 1
                        self._apply_found_metadata(cust, zalo_name=cust.full_name or f"Zalo {cust.phone[-4:]}")
                        self.on_row_checked(idx, "✅ Có Zalo (Giả lập)", True, cust)
                    else:
                        row_states[idx] = "not_found"
                        not_found_cnt += 1
                        self.on_row_checked(idx, "❌ Không có Zalo (Giả lập)", False, cust)
                    done_cnt += 1
                    self.on_progress(done_cnt, total, found_cnt, not_found_cnt, invalid_cnt + dup_cnt)
                    q_pos += 1
                    continue

                try:
                    def _do_scan_lookup():
                        if hasattr(self.driver, "lookup_phone_fast"):
                            return self.driver.lookup_phone_fast(cust.phone, keep_modal_open=True)
                        res_lk = self.driver.lookup_phone(cust.phone)
                        if hasattr(self.driver, "close_modals"):
                            self.driver.close_modals()
                        return res_lk

                    try:
                        lookup = _do_scan_lookup()
                    except (ZaloRateLimitError, ZaloNotLoggedInError, ZaloNotRunningError, ZaloAbortedError):
                        raise
                    except ZaloError as first_scan_err:
                        self.on_log(
                            f"  [#{idx + 1}] 🔄 Gặp lỗi thao tác ({first_scan_err}) — tự kết nối lại Zalo và thử quét lại 1 lần..."
                        )
                        if hasattr(self.driver, "recover_ui_state"):
                            try:
                                self.driver.recover_ui_state()
                            except (ZaloNotLoggedInError, ZaloNotRunningError, ZaloAbortedError):
                                raise
                            except Exception:
                                if hasattr(self.driver, "release_uia_objects"):
                                    try:
                                        self.driver.release_uia_objects()
                                    except Exception:
                                        pass
                        elif hasattr(self.driver, "release_uia_objects"):
                            try:
                                self.driver.release_uia_objects()
                            except Exception:
                                pass
                        time.sleep(0.45)
                        lookup = _do_scan_lookup()

                    hourly_done += 1
                    consecutive_hourly_limits = 0
                    consecutive_daily_limits = 0
                    consecutive_ui_errors = 0

                    if lookup.found:
                        row_states[idx] = "found"
                        found_cnt += 1
                        self._apply_found_metadata(
                            cust,
                            zalo_name=lookup.display_name,
                            zalo_gender=getattr(lookup, "gender", "") or "",
                            is_friend=lookup.is_friend,
                        )
                        self.store.record_zalo_check(
                            cust.phone,
                            exists=True,
                            zalo_name=lookup.display_name,
                            gender=getattr(lookup, "gender", "") or "",
                            is_friend=lookup.is_friend,
                            reason=lookup.reason,
                            cache=cache,
                            flush=False,
                        )
                        g_txt = f" ({cust.gender})" if cust.gender else ""
                        self.on_row_checked(idx, "✅ Có Zalo", True, cust)
                        self.on_log(
                            f"  [#{idx + 1}] ✅ CÓ ZALO: {cust.phone} -> {lookup.display_name or cust.full_name}{g_txt}"
                        )
                    else:
                        row_states[idx] = "not_found"
                        not_found_cnt += 1
                        self.store.record_zalo_check(
                            cust.phone,
                            exists=False,
                            reason=lookup.reason,
                            cache=cache,
                            flush=False,
                        )
                        self.on_row_checked(idx, "❌ Không có Zalo", False, cust)
                        self.on_log(f"  [#{idx + 1}] ❌ KHÔNG CÓ ZALO (loại): {cust.phone}")

                    dirty_cache_count += 1
                    if dirty_cache_count >= 5:
                        self.store.save_zalo_check_cache(cache)
                        dirty_cache_count = 0

                    done_cnt += 1
                    self.on_progress(done_cnt, total, found_cnt, not_found_cnt, invalid_cnt + dup_cnt)
                    q_pos += 1

                    # Optional hourly quota pacing when enabled (keeps account safe during multi-thousand scans)
                    if hourly_enabled and hourly_done >= hourly_quota and q_pos < len(to_check_indices):
                        if dirty_cache_count > 0:
                            self.store.save_zalo_check_cache(cache)
                            dirty_cache_count = 0
                        if hasattr(self.driver, "close_modals"):
                            self.driver.close_modals()
                        target_reset = hour_bucket_reset(current_hour_key, buffer_seconds=15)
                        wait_secs = int(math.ceil((target_reset - self._now()).total_seconds()))
                        if wait_secs > 0:
                            self.on_log(
                                f"⏰ Đã quét {hourly_done}/{hourly_quota} SĐT trong khung giờ — "
                                f"nghỉ chờ reset giờ Zalo tới {target_reset.strftime('%H:%M:%S')} rồi quét tiếp..."
                            )
                            self._sleep_until(target_reset, f"⏰ Quét Zalo: nghỉ chờ reset {target_reset.strftime('%H:%M')}")
                        if not self.stop_event.is_set():
                            now_after = self._now()
                            current_hour_key = (now_after.year, now_after.month, now_after.day, now_after.hour)
                            hourly_done = 0

                except ZaloAbortedError:
                    stopped_early = True
                    stop_reason = "Đã dừng quét theo yêu cầu."
                    break
                except ZaloRateLimitError as rate_err:
                    if dirty_cache_count > 0:
                        self.store.save_zalo_check_cache(cache)
                        dirty_cache_count = 0
                    limit_kind = getattr(rate_err, "limit_kind", "generic")

                    if (
                        hourly_enabled
                        and limit_kind == "hourly_search"
                        and consecutive_hourly_limits == 0
                        and consecutive_daily_limits == 0
                    ):
                        consecutive_hourly_limits += 1
                        target_reset = next_clock_hour_reset(self._now(), buffer_seconds=15)
                        self.on_log(
                            f"⏰ {rate_err} Nghỉ chờ reset giờ Zalo tới {target_reset.strftime('%H:%M:%S')} rồi quét tiếp..."
                        )
                        self._sleep_until(target_reset, f"⏰ Quét Zalo giới hạn giờ — chờ {target_reset.strftime('%H:%M')}")
                        if self.stop_event.is_set():
                            stopped_early = True
                            stop_reason = "Đã dừng quét theo yêu cầu."
                            break
                        now_after = self._now()
                        current_hour_key = (now_after.year, now_after.month, now_after.day, now_after.hour)
                        hourly_done = 0
                        continue

                    is_daily = limit_kind == "daily_search" or (
                        limit_kind == "hourly_search" and (consecutive_hourly_limits >= 1 or consecutive_daily_limits >= 1)
                    )
                    if is_daily:
                        hit_daily_limit = True
                        if hourly_enabled and self.settings.auto_wait_midnight_on_daily_limit and consecutive_daily_limits == 0:
                            consecutive_daily_limits += 1
                            consecutive_hourly_limits = 0
                            target_midnight = next_midnight_reset(self._now(), buffer_seconds=30)
                            self.on_log(
                                f"🌙 Zalo đạt giới hạn tìm kiếm ngày khi đang quét! "
                                f"Gửi báo cáo vào My Documents và tự nghỉ tới {target_midnight.strftime('%H:%M:%S %d/%m')}..."
                            )
                            _send_scan_my_docs(
                                f"Zalo đạt giới hạn tìm kiếm ngày — nghỉ chờ reset 00:00 ngày {target_midnight.strftime('%d/%m')}"
                            )
                            self._sleep_until(target_midnight, f"🌙 Chờ Zalo reset 00:00 ngày {target_midnight.strftime('%d/%m')}")
                            if self.stop_event.is_set():
                                stopped_early = True
                                stop_reason = "Đã dừng quét theo yêu cầu."
                                break
                            now_after = self._now()
                            current_hour_key = (now_after.year, now_after.month, now_after.day, now_after.hour)
                            hourly_done = 0
                            my_docs_sent = False
                            continue

                    stop_reason = str(rate_err)
                    self.on_log(f"!!! DỪNG QUÉT AN TOÀN: {stop_reason}")
                    break
                except (ZaloNotLoggedInError, ZaloNotRunningError) as fatal_err:
                    stop_reason = str(fatal_err)
                    self.on_log(f"!!! DỪNG QUÉT: {stop_reason}")
                    break
                except Exception as err:
                    consecutive_ui_errors += 1
                    # Keep row unchecked on unexpected transient error so zero good data is wrongly deleted
                    self.on_log(f"  [#{idx + 1}] ⚠️ Lỗi tạm thời khi quét {cust.phone} (giữ lại): {err}")
                    if consecutive_ui_errors >= 3:
                        stop_reason = f"Dừng quét an toàn sau {consecutive_ui_errors} lỗi thao tác liên tiếp ({err})."
                        self.on_log(f"!!! DỪNG QUÉT AN TOÀN: {stop_reason}")
                        break
                    q_pos += 1
        finally:
            if not self.settings.dry_run:
                if dirty_cache_count > 0:
                    try:
                        self.store.save_zalo_check_cache(cache)
                    except Exception:
                        pass
                try:
                    if hasattr(self.driver, "close_modals"):
                        self.driver.close_modals()
                except Exception:
                    pass

        kept_customers: List[CustomerRecord] = []
        kept_indices: List[int] = []
        unchecked_cnt = 0
        for idx, st in enumerate(row_states):
            if st == "found":
                kept_customers.append(self.customers[idx])
                kept_indices.append(idx)
            elif st == "unchecked":
                unchecked_cnt += 1
                kept_customers.append(self.customers[idx])
                kept_indices.append(idx)

        if not stopped_early and (hit_daily_limit or unchecked_cnt == 0 or found_cnt > 0 or not_found_cnt > 0):
            final_reason = (
                stop_reason
                if stop_reason
                else (
                    "Đã quét xong 100% data và lọc sạch chỉ giữ lại các SĐT có Zalo"
                    if unchecked_cnt == 0
                    else "Hoàn tất lượt quét data có Zalo"
                )
            )
            _send_scan_my_docs(final_reason)

        summary = (
            f"Quét Zalo hoàn tất! ✅ Có Zalo: {found_cnt} | ❌ Đã loại không có Zalo: {not_found_cnt}"
            + (f" | 🧹 Loại SĐT sai/trùng: {invalid_cnt + dup_cnt}" if (invalid_cnt + dup_cnt) else "")
            + (f" | ⏳ Còn chưa quét: {unchecked_cnt}" if unchecked_cnt else "")
            + f" -> Còn lại: {len(kept_customers)} data sạch"
            + (f" ({stop_reason})" if stop_reason else "")
        )
        self.on_log(f"=== {summary} ===")

        result = ZaloScanResult(
            kept_customers=kept_customers,
            kept_original_indices=kept_indices,
            found_count=found_cnt,
            not_found_count=not_found_cnt,
            invalid_removed_count=invalid_cnt,
            duplicate_removed_count=dup_cnt,
            unchecked_count=unchecked_cnt,
            from_cache_count=from_cache_cnt,
            hit_daily_limit=hit_daily_limit,
            stopped_early=stopped_early,
            dry_run=self.settings.dry_run,
            summary=summary,
        )
        self.on_finished(result)
        return result


class ZaloExistenceScanThread(QThread):
    """PyQt6 background thread wrapper for high-speed ZaloExistenceScanner."""

    log_signal = pyqtSignal(str)
    row_checked_signal = pyqtSignal(int, str, object, object)
    progress_signal = pyqtSignal(int, int, int, int, int)
    countdown_signal = pyqtSignal(int, str)
    finished_signal = pyqtSignal(object)

    def __init__(
        self,
        customers: List[CustomerRecord],
        settings: CampaignSettings,
        store: DataStore,
        source_name: str = "",
    ):
        super().__init__()
        self.scanner = ZaloExistenceScanner(
            customers=customers,
            settings=settings,
            store=store,
            source_name=source_name,
            on_log=self.log_signal.emit,
            on_row_checked=self.row_checked_signal.emit,
            on_progress=self.progress_signal.emit,
            on_countdown=self.countdown_signal.emit,
            on_finished=self.finished_signal.emit,
        )

    def run(self) -> None:
        with uia_com_scope():
            try:
                self.scanner.run()
            except Exception as exc:
                self.log_signal.emit(f"!!! Lỗi luồng quét data Zalo ({type(exc).__name__}): {exc}")
                self.finished_signal.emit(
                    ZaloScanResult(
                        kept_customers=list(self.scanner.customers),
                        kept_original_indices=list(range(len(self.scanner.customers))),
                        unchecked_count=len(self.scanner.customers),
                        stopped_early=True,
                        dry_run=self.scanner.settings.dry_run,
                        summary=f"Quét Zalo dừng do lỗi: {exc}",
                    )
                )
            finally:
                try:
                    self.scanner.driver.release_uia_objects()
                except Exception:
                    pass

    def stop(self) -> None:
        self.scanner.request_stop()

    def skip_wait(self) -> None:
        self.scanner.skip_current_wait()
