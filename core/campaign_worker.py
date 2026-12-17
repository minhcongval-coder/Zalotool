"""Background campaign runner with continuous checkpoint/resume, dedup, mandatory alias saving, and reporting."""

from __future__ import annotations

import math
import random
import threading
import time
import traceback
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, List, Optional, Set, Tuple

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
        skipped_dup_count = 0
        skipped_invalid_count = 0
        aborted_reason = ""
        limit_reached = False

        start_now = self._now()
        current_hour_key = (start_now.year, start_now.month, start_now.day, start_now.hour)
        hourly_done = 0
        consecutive_hourly_limits = 0
        consecutive_daily_limits = 0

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
                    lookup: LookupResult = self.driver.lookup_phone(cust.phone)
                    # Lookup completed cleanly -> counts 1 toward Zalo's hourly search quota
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
                    self.on_log(f"  -> Lỗi: {err}")
                except Exception as err:
                    fail_count += 1
                    actionable_done += 1
                    performed_network_action = True
                    err_trace = traceback.format_exc()
                    try:
                        reports_dir = self.store.data_dir.parent / "reports"
                        reports_dir.mkdir(parents=True, exist_ok=True)
                        (reports_dir / "worker_error.log").write_text(err_trace, encoding="utf-8")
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
                    (reports_dir / "worker_error.log").write_text(err_trace, encoding="utf-8")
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
