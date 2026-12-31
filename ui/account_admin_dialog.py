"""Owner-Only Account Monitoring, Device Tracking & Live Password Management Window."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import List, Optional

from PyQt6.QtCore import QThread, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.auth_manager import (
    AUTH_BRANCH,
    DEFAULT_GITHUB_REPO,
    DEFAULT_USERNAME,
    DeviceSyncResult,
    RemoteAuthConfig,
    TrackedDevice,
    admin_change_credentials,
    admin_remove_device,
    admin_set_device_blocked,
    admin_update_device_note,
    load_tracked_devices,
    sync_tracked_devices,
)
from core.campaign_store import CampaignSettings
from core.updater import resolve_effective_repo_and_branch
from ui.login_dialog import LoginDialog


class _SyncDevicesThread(QThread):
    done_signal = pyqtSignal(object)
    error_signal = pyqtSignal(str)

    def __init__(self, base_dir: Path, repo: str, token: str):
        super().__init__()
        self.base_dir = Path(base_dir)
        self.repo = repo
        self.token = token

    def run(self) -> None:
        try:
            res = sync_tracked_devices(base_dir=self.base_dir, github_repo=self.repo, token=self.token)
            self.done_signal.emit(res)
        except Exception as exc:
            self.error_signal.emit(str(exc))


class _ChangePasswordThread(QThread):
    done_signal = pyqtSignal(object)
    error_signal = pyqtSignal(str)

    def __init__(self, repo: str, token: str, new_user: str, new_pwd: str, notice: str):
        super().__init__()
        self.repo = repo
        self.token = token
        self.new_user = new_user
        self.new_pwd = new_pwd
        self.notice = notice

    def run(self) -> None:
        try:
            cfg = admin_change_credentials(
                github_repo=self.repo,
                token=self.token,
                new_username=self.new_user,
                new_password=self.new_pwd,
                owner_notice=self.notice,
            )
            self.done_signal.emit(cfg)
        except Exception as exc:
            self.error_signal.emit(str(exc))


class _ToggleBlockThread(QThread):
    done_signal = pyqtSignal(object, str, bool)
    error_signal = pyqtSignal(str)

    def __init__(self, base_dir: Path, repo: str, token: str, device_id: str, blocked: bool):
        super().__init__()
        self.base_dir = Path(base_dir)
        self.repo = repo
        self.token = token
        self.device_id = device_id
        self.blocked = blocked

    def run(self) -> None:
        try:
            cfg = admin_set_device_blocked(
                base_dir=self.base_dir,
                github_repo=self.repo,
                token=self.token,
                device_id=self.device_id,
                blocked=self.blocked,
            )
            self.done_signal.emit(cfg, self.device_id, self.blocked)
        except Exception as exc:
            self.error_signal.emit(str(exc))


def _compute_device_status_badge(dev: TrackedDevice, now: Optional[datetime] = None) -> tuple[str, str]:
    """Return (status_label, hex_color) for a tracked machine."""
    if dev.is_blocked:
        return "🔴 Đã khóa", "#B42318"
    if not dev.last_seen_at:
        return "⚪ Đã cài", "#475467"
    ref_now = now or datetime.now()
    try:
        last_dt = datetime.strptime(dev.last_seen_at[:19], "%Y-%m-%d %H:%M:%S")
        diff_mins = (ref_now - last_dt).total_seconds() / 60.0
        if diff_mins <= 45:
            return "🟢 Đang dùng", "#027A48"
        if last_dt.date() == ref_now.date():
            return "🔵 Hôm nay", "#175CD3"
    except Exception:
        pass
    return "⚪ Đã cài", "#475467"


class AccountAdminDialog(QDialog):
    """Owner-Only Window: monitor all installed friend PCs, lock/unlock devices, and rotate password live."""

    devices_count_changed = pyqtSignal(int)

    def __init__(
        self,
        base_dir: Path,
        settings: CampaignSettings,
        auto_sync: bool = True,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self.base_dir = Path(base_dir)
        self.settings = settings
        eff_repo, _ = resolve_effective_repo_and_branch(
            self.base_dir,
            settings_repo=self.settings.update_github_repo,
            settings_branch=self.settings.update_github_branch,
        )
        self.github_repo = eff_repo or DEFAULT_GITHUB_REPO
        self.github_token = (self.settings.update_github_token or "").strip()
        self.devices: List[TrackedDevice] = load_tracked_devices(self.base_dir)
        self.remote_config: Optional[RemoteAuthConfig] = None
        self._active_thread: Optional[QThread] = None

        self.setWindowTitle("Quản Lý Tài Khoản & Theo Dõi Máy Đã Cài (Chỉ Bản Chính)")
        self.setMinimumWidth(920)
        self.setMinimumHeight(580)
        self._build_ui()
        self._populate_table()
        self._refresh_kpi_cards()

        if auto_sync:
            self._on_sync_devices()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        # Header Banner (Owner Master exclusive styling)
        banner = QFrame()
        banner.setStyleSheet(
            "QFrame { background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #312E81, stop:1 #4F46E5); "
            "border-radius: 10px; }"
        )
        b_lay = QHBoxLayout(banner)
        b_lay.setContentsMargins(14, 10, 14, 10)
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        lbl_t = QLabel("👑 QUẢN LÝ TÀI KHOẢN && THEO DÕI MÁY ĐÃ CÀI TOOL")
        lbl_t.setStyleSheet("color: #FFFFFF; font-size: 14px; font-weight: 800; background: transparent;")
        lbl_s = QLabel(
            f"Chỉ hiển thị trên Bản Chính Chủ Tool • Đồng bộ trực tiếp qua GitHub ({self.github_repo} @ {AUTH_BRANCH})"
        )
        lbl_s.setStyleSheet("color: #E0E7FF; font-size: 11px; background: transparent;")
        title_box.addWidget(lbl_t)
        title_box.addWidget(lbl_s)

        self.lbl_auth_pill = QLabel(f"🔑 {DEFAULT_USERNAME} • MK v?")
        self.lbl_auth_pill.setStyleSheet(
            "background: rgba(255,255,255,0.16); color: #FFFFFF; border: 1px solid rgba(255,255,255,0.35); "
            "border-radius: 14px; padding: 5px 12px; font-weight: 700; font-size: 11.5px;"
        )
        b_lay.addLayout(title_box, stretch=1)
        b_lay.addWidget(self.lbl_auth_pill)
        root.addWidget(banner)

        # KPI Cards Row
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(8)
        self.kpi_total = self._make_kpi_card("💻 Tổng máy đã cài", "0", "#EEF2FF", "#3730A3")
        self.kpi_active = self._make_kpi_card("🟢 Đang hoạt động", "0", "#ECFDF3", "#027A48")
        self.kpi_blocked = self._make_kpi_card("🔒 Đang bị khóa", "0", "#FEF3F2", "#B42318")
        self.kpi_pwd_ver = self._make_kpi_card("🔑 Phiên bản Mật khẩu", "Chưa đồng bộ", "#FFFBEB", "#B45309")
        for card_w, _ in (self.kpi_total, self.kpi_active, self.kpi_blocked, self.kpi_pwd_ver):
            kpi_row.addWidget(card_w, stretch=1)
        root.addLayout(kpi_row)

        # Main Tabs
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_devices_tab(), "📋 Danh sách máy đã cài && đăng nhập")
        self.tabs.addTab(self._build_password_tab(), "🔑 Đổi mật khẩu && Phân quyền")
        root.addWidget(self.tabs, stretch=1)

        # Progress + Status bar
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setFixedHeight(8)
        self.progress.setTextVisible(False)
        root.addWidget(self.progress)

        foot = QHBoxLayout()
        self.lbl_status = QLabel("Sẵn sàng đồng bộ danh sách máy đã cài Tool.")
        self.lbl_status.setStyleSheet("color: #475467; font-size: 11px;")
        self.lbl_status.setWordWrap(True)
        self.btn_close = QPushButton("Đóng cửa sổ")
        self.btn_close.clicked.connect(self.accept)
        foot.addWidget(self.lbl_status, stretch=1)
        foot.addWidget(self.btn_close)
        root.addLayout(foot)

    def _make_kpi_card(self, title: str, value: str, bg: str, fg: str) -> tuple[QFrame, QLabel]:
        f = QFrame()
        f.setStyleSheet(f"QFrame {{ background: {bg}; border: 1px solid #E4E7EC; border-radius: 8px; }}")
        lay = QVBoxLayout(f)
        lay.setContentsMargins(10, 7, 10, 7)
        lay.setSpacing(2)
        lt = QLabel(title)
        lt.setStyleSheet(f"color: {fg}; font-size: 11px; font-weight: 600; background: transparent;")
        lv = QLabel(value)
        lv.setStyleSheet(f"color: {fg}; font-size: 16px; font-weight: 800; background: transparent;")
        lay.addWidget(lt)
        lay.addWidget(lv)
        return f, lv

    def _build_devices_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(7)

        tb = QHBoxLayout()
        tb.setSpacing(6)

        self.btn_sync = QPushButton("🔄 Quét && Làm mới ngay")
        self.btn_sync.setObjectName("primaryBtn")
        self.btn_sync.setMinimumHeight(30)
        self.btn_sync.clicked.connect(self._on_sync_devices)

        self.btn_note = QPushButton("✏ Đặt ghi chú tên")
        self.btn_note.setMinimumHeight(30)
        self.btn_note.clicked.connect(self._on_edit_device_note)

        self.btn_toggle_block = QPushButton("🔒 Khóa / Mở khóa máy")
        self.btn_toggle_block.setMinimumHeight(30)
        self.btn_toggle_block.clicked.connect(self._on_toggle_block_device)

        self.btn_remove = QPushButton("🗑 Xóa khỏi danh sách")
        self.btn_remove.setMinimumHeight(30)
        self.btn_remove.clicked.connect(self._on_remove_device)

        self.btn_preview_login = QPushButton("🧪 Xem thử màn hình đăng nhập")
        self.btn_preview_login.setMinimumHeight(30)
        self.btn_preview_login.setToolTip("Mở thử khung đăng nhập giống hệt màn hình bạn bè nhìn thấy")
        self.btn_preview_login.clicked.connect(self._on_preview_login_dialog)

        tb.addWidget(self.btn_sync)
        tb.addWidget(self.btn_note)
        tb.addWidget(self.btn_toggle_block)
        tb.addWidget(self.btn_remove)
        tb.addStretch()
        tb.addWidget(self.btn_preview_login)
        lay.addLayout(tb)

        self.tbl_devices = QTableWidget(0, 11)
        self.tbl_devices.setHorizontalHeaderLabels([
            "STT", "Trạng thái", "Tên máy tính", "User Windows", "Tài khoản",
            "Phiên bản", "Lần đầu cài", "Hoạt động gần nhất", "Lượt mở", "Ghi chú", "Mã máy",
        ])
        self.tbl_devices.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_devices.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl_devices.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_devices.verticalHeader().setVisible(False)
        self.tbl_devices.doubleClicked.connect(lambda _idx: self._on_edit_device_note())

        hdr = self.tbl_devices.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hdr.setStretchLastSection(True)
        for col, width in enumerate([40, 92, 120, 95, 110, 68, 128, 128, 62, 125, 145]):
            self.tbl_devices.setColumnWidth(col, width)

        lay.addWidget(self.tbl_devices, stretch=1)

        hint = QLabel(
            "💡 Mỗi khi bạn bè cài mới, mở tool hoặc đăng nhập trên máy khác, thông tin máy sẽ tự động gửi mã hóa về đây. "
            "Bấm đúp vào 1 dòng để đặt tên gợi nhớ (VD: 'Máy anh Nam', 'Máy chị Hoa')."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #475467; font-size: 11px;")
        lay.addWidget(hint)
        return w

    def _build_password_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(10)

        info_box = QLabel(
            "🛡 CƠ CHẾ ĐỔI MẬT KHẨU TỨC THỜI:\n"
            "• Mật khẩu được băm bảo mật PBKDF2-SHA256 (200.000 vòng) — tuyệt đối KHÔNG lộ mật khẩu gốc trên GitHub.\n"
            "• Ngay khi bạn bấm 'Đổi mật khẩu & Đồng bộ ngay', tất cả máy bạn bè đang dùng hoặc mở lại Tool đều BẮT BUỘC phải nhập mật khẩu mới mới mở được Tool!"
        )
        info_box.setWordWrap(True)
        info_box.setStyleSheet(
            "background: #EFF6FF; color: #1E3A8A; border: 1px solid #BFDBFE; "
            "border-radius: 8px; padding: 10px 12px; font-size: 11.5px; font-weight: 500;"
        )
        lay.addWidget(info_box)

        form_card = QFrame()
        form_card.setStyleSheet("QFrame { background: #FFFFFF; border: 1px solid #E4E7EC; border-radius: 8px; }")
        fc_lay = QVBoxLayout(form_card)
        fc_lay.setContentsMargins(14, 12, 14, 12)
        fc_lay.setSpacing(8)

        form = QFormLayout()
        form.setSpacing(8)

        self.txt_new_username = QLineEdit(DEFAULT_USERNAME)
        self.txt_new_username.setPlaceholderText("VD: MinhCongVippro")
        form.addRow("Tên đăng nhập (User):", self.txt_new_username)

        p1_row = QHBoxLayout()
        self.txt_new_password = QLineEdit()
        self.txt_new_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.txt_new_password.setPlaceholderText("Nhập mật khẩu mới (tối thiểu 6 ký tự)...")
        btn_eye1 = QPushButton("👁")
        btn_eye1.setFixedWidth(34)
        btn_eye1.setCheckable(True)
        btn_eye1.toggled.connect(
            lambda ch: self.txt_new_password.setEchoMode(
                QLineEdit.EchoMode.Normal if ch else QLineEdit.EchoMode.Password
            )
        )
        p1_row.addWidget(self.txt_new_password, stretch=1)
        p1_row.addWidget(btn_eye1)
        form.addRow("Mật khẩu mới:", p1_row)

        p2_row = QHBoxLayout()
        self.txt_confirm_password = QLineEdit()
        self.txt_confirm_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.txt_confirm_password.setPlaceholderText("Nhập lại mật khẩu mới để xác nhận...")
        btn_eye2 = QPushButton("👁")
        btn_eye2.setFixedWidth(34)
        btn_eye2.setCheckable(True)
        btn_eye2.toggled.connect(
            lambda ch: self.txt_confirm_password.setEchoMode(
                QLineEdit.EchoMode.Normal if ch else QLineEdit.EchoMode.Password
            )
        )
        p2_row.addWidget(self.txt_confirm_password, stretch=1)
        p2_row.addWidget(btn_eye2)
        form.addRow("Nhập lại mật khẩu mới:", p2_row)

        self.txt_owner_notice = QLineEdit()
        self.txt_owner_notice.setPlaceholderText("Tùy chọn — VD: Liên hệ Minh Công qua Zalo để nhận mật khẩu mới")
        form.addRow("Lời nhắn cho bạn bè:", self.txt_owner_notice)

        fc_lay.addLayout(form)

        self.btn_change_password = QPushButton("🚀 Đổi mật khẩu && Đồng bộ ngay lên GitHub")
        self.btn_change_password.setObjectName("primaryBtn")
        self.btn_change_password.setMinimumHeight(36)
        self.btn_change_password.clicked.connect(self._on_change_password)
        fc_lay.addWidget(self.btn_change_password)

        lay.addWidget(form_card)

        self.lbl_pwd_meta = QLabel("Đang chờ đồng bộ thông tin mật khẩu hiện tại từ GitHub...")
        self.lbl_pwd_meta.setWordWrap(True)
        self.lbl_pwd_meta.setStyleSheet("color: #475467; font-size: 11.5px; padding: 2px;")
        lay.addWidget(self.lbl_pwd_meta)
        lay.addStretch()
        return w

    def _set_busy(self, busy: bool, status_text: str = "") -> None:
        self.btn_sync.setEnabled(not busy)
        self.btn_note.setEnabled(not busy)
        self.btn_toggle_block.setEnabled(not busy)
        self.btn_remove.setEnabled(not busy)
        self.btn_change_password.setEnabled(not busy)
        self.btn_close.setEnabled(not busy)
        if busy:
            self.progress.setRange(0, 0)
        else:
            self.progress.setRange(0, 100)
            self.progress.setValue(100)
        if status_text:
            self.lbl_status.setText(status_text)

    def _populate_table(self) -> None:
        self.tbl_devices.setRowCount(len(self.devices))
        now = datetime.now()
        bold_font = QFont()
        bold_font.setBold(True)

        for idx, dev in enumerate(self.devices):
            status_txt, status_hex = _compute_device_status_badge(dev, now=now)
            if dev.failed_attempts > 0 and not dev.is_blocked:
                status_txt = f"{status_txt} (Sai:{dev.failed_attempts})"

            vals = [
                str(idx + 1),
                status_txt,
                dev.computer_name or "-",
                dev.windows_user or "-",
                dev.username or "-",
                f"v{dev.app_version}" if dev.app_version else "-",
                dev.first_seen_at or "-",
                dev.last_seen_at or "-",
                str(dev.login_count),
                dev.note or "",
                dev.device_id,
            ]
            for col, val in enumerate(vals):
                item = QTableWidgetItem(val)
                if col in (0, 5, 8):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if col == 1:
                    item.setForeground(QColor(status_hex))
                    item.setFont(bold_font)
                elif dev.is_blocked:
                    item.setForeground(QColor("#98A2B3"))
                self.tbl_devices.setItem(idx, col, item)

    def _refresh_kpi_cards(self) -> None:
        now = datetime.now()
        total = len(self.devices)
        active = sum(1 for d in self.devices if not d.is_blocked and _compute_device_status_badge(d, now=now)[0].startswith(("🟢", "🔵")))
        blocked = sum(1 for d in self.devices if d.is_blocked)

        self.kpi_total[1].setText(str(total))
        self.kpi_active[1].setText(str(active))
        self.kpi_blocked[1].setText(str(blocked))
        if self.remote_config is not None:
            ver_txt = f"v{self.remote_config.password_version}"
            self.kpi_pwd_ver[1].setText(ver_txt)
            self.lbl_auth_pill.setText(f"🔑 {self.remote_config.username} • MK {ver_txt}")
            self.txt_new_username.setText(self.remote_config.username)
            if self.remote_config.owner_notice and not self.txt_owner_notice.text().strip():
                self.txt_owner_notice.setText(self.remote_config.owner_notice)
            self.lbl_pwd_meta.setText(
                f"• Tài khoản đang áp dụng: {self.remote_config.username}\n"
                f"• Phiên bản mật khẩu hiện tại: v{self.remote_config.password_version}\n"
                f"• Cập nhật lần cuối: {self.remote_config.updated_at or '-'} (từ máy {self.remote_config.updated_by or '-'})\n"
                f"• Số máy đang bị khóa từ xa: {len(self.remote_config.blocked_devices)}"
            )
        self.devices_count_changed.emit(total)

    def _selected_device(self) -> Optional[TrackedDevice]:
        row = self.tbl_devices.currentRow()
        if 0 <= row < len(self.devices):
            return self.devices[row]
        return None

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def _on_sync_devices(self) -> None:
        if self._active_thread is not None and self._active_thread.isRunning():
            return
        self._set_busy(True, "Đang quét các máy bạn bè mới cài & đồng bộ cấu hình từ GitHub...")
        th = _SyncDevicesThread(self.base_dir, self.github_repo, self.github_token)
        th.done_signal.connect(self._on_sync_done)
        th.error_signal.connect(self._on_worker_error)
        self._active_thread = th
        th.start()

    def _on_sync_done(self, res: DeviceSyncResult) -> None:
        self.devices = res.devices
        self.remote_config = res.auth_config
        self._populate_table()
        self._refresh_kpi_cards()
        msg = (
            f"✅ Đã đồng bộ lúc {res.synced_at}: {len(self.devices)} máy đã ghi nhận"
            + (f" (+{res.new_devices_count} máy mới, +{res.new_events_count} lượt truy cập mới)" if res.new_events_count else "")
        )
        if res.warning:
            msg += f" | ⚠️ {res.warning}"
        self._set_busy(False, msg)

    def _on_edit_device_note(self) -> None:
        dev = self._selected_device()
        if dev is None:
            QMessageBox.information(self, "Chọn máy", "Hãy chọn 1 dòng máy trong bảng để đặt ghi chú.")
            return
        new_note, ok = QInputDialog.getText(
            self,
            "Đặt ghi chú người dùng",
            f"Nhập tên gợi nhớ cho máy '{dev.computer_name}' (Mã: {dev.device_id}):",
            text=dev.note,
        )
        if not ok:
            return
        if admin_update_device_note(self.base_dir, dev.device_id, new_note):
            dev.note = new_note.strip()
            self._populate_table()
            self.lbl_status.setText(f"Đã lưu ghi chú cho máy {dev.computer_name}.")

    def _on_toggle_block_device(self) -> None:
        if self._active_thread is not None and self._active_thread.isRunning():
            return
        dev = self._selected_device()
        if dev is None:
            QMessageBox.information(self, "Chọn máy", "Hãy chọn 1 dòng máy cần Khóa hoặc Mở khóa.")
            return
        if not self.github_token:
            QMessageBox.warning(
                self,
                "Thiếu GitHub Token",
                "Chưa có GitHub Token trong bản chính. Hãy mở nút 'Cập nhật' -> tab Chủ Tool để nhập Token.",
            )
            return

        target_block = not dev.is_blocked
        verb = "KHÓA quyền dùng Tool" if target_block else "MỞ KHÓA quyền dùng Tool"
        ans = QMessageBox.question(
            self,
            "Xác nhận phân quyền máy",
            f"Bạn có chắc muốn {verb} cho máy:\n"
            f"- Tên máy: {dev.computer_name} ({dev.windows_user})\n"
            f"- Mã máy : {dev.device_id}\n"
            + (f"- Ghi chú: {dev.note}\n" if dev.note else "")
            + "\nThay đổi sẽ đồng bộ ngay lập tức lên GitHub!",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return

        self._set_busy(True, f"Đang {'khóa' if target_block else 'mở khóa'} máy {dev.computer_name} trên GitHub...")
        th = _ToggleBlockThread(self.base_dir, self.github_repo, self.github_token, dev.device_id, target_block)
        th.done_signal.connect(self._on_toggle_block_done)
        th.error_signal.connect(self._on_worker_error)
        self._active_thread = th
        th.start()

    def _on_toggle_block_done(self, cfg: RemoteAuthConfig, device_id: str, blocked: bool) -> None:
        self.remote_config = cfg
        for d in self.devices:
            if d.device_id == device_id:
                d.is_blocked = blocked
        self._populate_table()
        self._refresh_kpi_cards()
        state_txt = "ĐÃ KHÓA" if blocked else "ĐÃ MỞ KHÓA"
        self._set_busy(False, f"✅ {state_txt} thành công máy {device_id} trên GitHub!")

    def _on_remove_device(self) -> None:
        dev = self._selected_device()
        if dev is None:
            QMessageBox.information(self, "Chọn máy", "Hãy chọn 1 dòng máy cần xóa khỏi bảng theo dõi.")
            return
        ans = QMessageBox.question(
            self,
            "Xóa khỏi danh sách theo dõi",
            f"Xóa dòng máy '{dev.computer_name}' ({dev.device_id}) khỏi bảng theo dõi?\n"
            "(Nếu máy đó mở Tool lại, máy sẽ tự xuất hiện lại trong bảng).",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        if admin_remove_device(self.base_dir, dev.device_id):
            self.devices = [d for d in self.devices if d.device_id != dev.device_id]
            self._populate_table()
            self._refresh_kpi_cards()
            self.lbl_status.setText(f"Đã xóa máy {dev.computer_name} khỏi danh sách theo dõi.")

    def _on_change_password(self) -> None:
        if self._active_thread is not None and self._active_thread.isRunning():
            return
        new_user = self.txt_new_username.text().strip()
        new_pwd = self.txt_new_password.text()
        confirm_pwd = self.txt_confirm_password.text()
        notice = self.txt_owner_notice.text().strip()

        if len(new_user) < 3:
            QMessageBox.warning(self, "Tên tài khoản không hợp lệ", "Tên đăng nhập phải có ít nhất 3 ký tự.")
            return
        if len(new_pwd) < 6:
            QMessageBox.warning(self, "Mật khẩu quá ngắn", "Mật khẩu mới phải có ít nhất 6 ký tự.")
            return
        if new_pwd != confirm_pwd:
            QMessageBox.warning(self, "Mật khẩu không khớp", "Mật khẩu mới và Nhập lại mật khẩu không giống nhau!")
            return
        if not self.github_token:
            QMessageBox.warning(
                self,
                "Thiếu GitHub Token",
                "Chưa có GitHub Token để đẩy mật khẩu mới lên GitHub. Hãy kiểm tra trong nút 'Cập nhật'.",
            )
            return

        ans = QMessageBox.question(
            self,
            "Xác nhận đổi mật khẩu toàn hệ thống",
            f"Bạn chuẩn bị đổi tài khoản đăng nhập Tool thành:\n"
            f"- Tên đăng nhập: {new_user}\n"
            f"- Mật khẩu mới : {'*' * len(new_pwd)} ({len(new_pwd)} ký tự)\n\n"
            "Tất cả các máy bạn bè sẽ BẮT BUỘC nhập mật khẩu mới này mới đăng nhập/dùng tiếp được Tool.\n"
            "Tiếp tục đổi và đồng bộ ngay lên GitHub?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return

        self._set_busy(True, "Đang mã hóa mật khẩu mới (PBKDF2-SHA256) & đồng bộ lên GitHub...")
        th = _ChangePasswordThread(self.github_repo, self.github_token, new_user, new_pwd, notice)
        th.done_signal.connect(self._on_change_password_done)
        th.error_signal.connect(self._on_worker_error)
        self._active_thread = th
        th.start()

    def _on_change_password_done(self, cfg: RemoteAuthConfig) -> None:
        self.remote_config = cfg
        self.txt_new_password.clear()
        self.txt_confirm_password.clear()
        self._refresh_kpi_cards()
        msg = (
            f"✅ ĐÃ ĐỔI MẬT KHẨU THÀNH CÔNG (Phiên bản MK v{cfg.password_version})!\n\n"
            f"- Tài khoản: {cfg.username}\n"
            f"- Đồng bộ lên GitHub ({self.github_repo} @ {AUTH_BRANCH}) thành công.\n"
            "- Từ giây phút này, mọi máy bạn bè đều phải nhập mật khẩu mới mới vào được Tool!"
        )
        self._set_busy(False, f"✅ Đã đổi mật khẩu thành công lên MK v{cfg.password_version}!")
        QMessageBox.information(self, "Đổi mật khẩu thành công", msg)

    def _on_preview_login_dialog(self) -> None:
        dlg = LoginDialog(
            base_dir=self.base_dir,
            github_repo=self.github_repo,
            token=self.github_token,
            prefill_username=(self.remote_config.username if self.remote_config else DEFAULT_USERNAME),
            preview_mode=True,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
            QMessageBox.information(
                self,
                "Kiểm tra đăng nhập OK",
                f"✅ Xác thực thành công với tài khoản '{dlg.authenticated_session.username}' "
                f"(MK v{dlg.authenticated_session.password_version})!\n"
                "(Chế độ xem thử hoạt động hoàn hảo giống hệt trên máy bạn bè).",
            )

    def _on_worker_error(self, err: str) -> None:
        self._set_busy(False, f"⚠️ Lỗi: {err}")
        QMessageBox.warning(self, "Thông báo đồng bộ", err)

    def closeEvent(self, event) -> None:
        if self._active_thread is not None and self._active_thread.isRunning():
            self._active_thread.wait(2000)
        super().closeEvent(event)
