"""Modern PyQt6 main window for TOOL ZALO CÁ NHÂN."""

from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import List, Optional, Tuple

from PyQt6.QtCore import QThread, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QProgressDialog,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.auth_manager import (
    DEFAULT_GITHUB_REPO,
    LocalAuthSession,
    RemoteAuthConfig,
    SessionCheckResult,
    is_owner_master_edition,
    load_tracked_devices,
    send_device_checkin_async,
    sync_tracked_devices,
    validate_session_online,
)
from core.campaign_store import (
    MAX_IMAGES_PER_MESSAGE,
    CampaignSettings,
    CampaignState,
    DataStore,
    ensure_phone_in_alias_template,
    is_default_template,
    is_default_template_name,
    list_images_in_folder,
    render_message,
)
from core.campaign_worker import (
    CampaignWorkerThread,
    ZaloExistenceScanThread,
    ZaloScanResult,
    format_campaign_my_docs_report,
)
from core.exporter import (
    SendResultRow,
    export_contacts_vcf,
    export_remaining_customers_xlsx,
    export_report_xlsx,
)
from core.updater import read_local_manifest, resolve_effective_repo_and_branch
from core.vn_parser import (
    SUPPORTED_DATA_EXTENSIONS,
    CustomerRecord,
    MultiFileLoadResult,
    expand_input_data_paths,
    format_gender_display,
    load_customer_file,
    load_customer_files,
    merge_customer_lists,
    parse_pasted_text,
)
from core.win32_input import is_window_on_current_virtual_desktop
from core.zalo_driver import ZaloDriver, uia_com_scope
from ui.account_admin_dialog import AccountAdminDialog
from ui.calibration_dialog import CalibrationDialog
from ui.login_dialog import LoginDialog
from ui.update_dialog import UpdateDialog

APP_STYLESHEET = """
QMainWindow, QWidget {
    background-color: #F4F6FA;
    color: #1D2939;
    font-family: "Segoe UI", -apple-system, "SF Pro Text", "Helvetica Neue", Arial, sans-serif;
    font-size: 12px;
}
QGroupBox {
    background-color: #FFFFFF;
    border: 1px solid #E4E7EC;
    border-radius: 10px;
    margin-top: 10px;
    padding: 10px 8px 8px 8px;
    font-weight: 600;
    color: #101828;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
    color: #0068FF;
}
QScrollArea {
    background-color: transparent;
    border: none;
}
QScrollArea > QWidget > QWidget {
    background-color: #FFFFFF;
}
QScrollBar:vertical {
    background: #F8FAFC;
    width: 8px;
    margin: 0px;
    border-radius: 4px;
}
QScrollBar::handle:vertical {
    background: #CBD5E1;
    min-height: 24px;
    border-radius: 4px;
}
QScrollBar::handle:vertical:hover {
    background: #94A3B8;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}
QLineEdit, QPlainTextEdit, QComboBox, QSpinBox, QDoubleSpinBox {
    background-color: #FFFFFF;
    border: 1px solid #D0D5DD;
    border-radius: 6px;
    padding: 4px 8px;
    color: #101828;
}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {
    min-height: 20px;
}
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {
    border: 1.5px solid #0068FF;
}
QCheckBox {
    spacing: 6px;
    min-height: 20px;
    background-color: transparent;
}
QPushButton {
    background-color: #FFFFFF;
    border: 1px solid #D0D5DD;
    border-radius: 6px;
    padding: 5px 10px;
    min-height: 18px;
    font-weight: 500;
    color: #344054;
}
QPushButton:hover {
    background-color: #F2F4F7;
    border-color: #98A2B3;
}
QPushButton:disabled {
    background-color: #F9FAFB;
    color: #98A2B3;
    border-color: #EAECF0;
}
QPushButton#primaryBtn {
    background-color: #0068FF;
    color: #FFFFFF;
    border: none;
    font-weight: 700;
    padding: 6px 16px;
    min-height: 22px;
}
QPushButton#primaryBtn:hover {
    background-color: #0054D1;
}
QPushButton#primaryBtn:disabled {
    background-color: #93C5FD;
    color: #F8FAFC;
    border: none;
}
QPushButton#successBtn {
    background-color: #039855;
    color: #FFFFFF;
    border: none;
    font-weight: 700;
    padding: 6px 14px;
    min-height: 22px;
}
QPushButton#successBtn:hover {
    background-color: #027A48;
}
QPushButton#successBtn:disabled {
    background-color: #D1FADF;
    color: #667085;
    border: 1px solid #A6F4C5;
}
QPushButton#dangerBtn {
    background-color: #D92D20;
    color: #FFFFFF;
    border: none;
    font-weight: 700;
    padding: 6px 14px;
    min-height: 22px;
}
QPushButton#dangerBtn:hover {
    background-color: #B42318;
}
QPushButton#dangerBtn:disabled {
    background-color: #F2F4F7;
    color: #98A2B3;
    border: 1px solid #EAECF0;
}
QPushButton#tplSaveBtn {
    background-color: #EFF6FF;
    color: #175CD3;
    border: 1px solid #BFDBFE;
    border-radius: 6px;
    padding: 3px 8px;
    min-height: 18px;
    font-weight: 600;
    font-size: 11px;
}
QPushButton#tplSaveBtn:hover {
    background-color: #DBEAFE;
    border-color: #93C5FD;
}
QPushButton#tplUpdateBtn {
    background-color: #ECFDF3;
    color: #027A48;
    border: 1px solid #A6F4C5;
    border-radius: 6px;
    padding: 3px 8px;
    min-height: 18px;
    font-weight: 600;
    font-size: 11px;
}
QPushButton#tplUpdateBtn:hover {
    background-color: #D1FADF;
    border-color: #6CE9A6;
}
QPushButton#tplUpdateBtn:disabled {
    background-color: #F9FAFB;
    color: #98A2B3;
    border: 1px solid #EAECF0;
}
QPushButton#tplDeleteBtn {
    background-color: #FEF3F2;
    color: #B42318;
    border: 1px solid #FECDCA;
    border-radius: 6px;
    padding: 3px 8px;
    min-height: 18px;
    font-weight: 600;
    font-size: 11px;
}
QPushButton#tplDeleteBtn:hover {
    background-color: #FEE4E2;
    border-color: #FDA29B;
}
QPushButton#tplDeleteBtn:disabled {
    background-color: #F9FAFB;
    color: #98A2B3;
    border: 1px solid #EAECF0;
}
QPushButton#chipBtn {
    background-color: #EFF6FF;
    color: #0054D1;
    border: 1px solid #BFDBFE;
    border-radius: 10px;
    padding: 3px 8px;
    min-height: 16px;
    font-size: 11px;
}
QPushButton#chipBtn:hover {
    background-color: #DBEAFE;
}
QTableWidget {
    background-color: #FFFFFF;
    border: 1px solid #E4E7EC;
    border-radius: 8px;
    gridline-color: #F2F4F7;
    selection-background-color: #E8F2FF;
    selection-color: #101828;
}
QHeaderView::section {
    background-color: #F8FAFC;
    color: #475467;
    font-weight: 600;
    border: none;
    border-bottom: 1px solid #E4E7EC;
    padding: 6px;
}
QProgressBar {
    background-color: #EAECF0;
    border-radius: 6px;
    text-align: center;
    height: 16px;
    font-weight: 600;
    color: #101828;
}
QProgressBar::chunk {
    background-color: #0068FF;
    border-radius: 6px;
}
"""


class ZaloScanThread(QThread):
    """Background worker to scan Zalo connection, existing 'Phân loại' tags, or send a 'My Documents' report."""

    result_signal = pyqtSignal(object, str)

    def __init__(
        self,
        mode: str,
        zalo_exe_path: str,
        calibration: dict,
        background_mode: bool = True,
        payload_text: str = "",
    ):
        super().__init__()
        self.mode = mode
        self.zalo_exe_path = zalo_exe_path
        self.calibration = calibration
        self.background_mode = bool(background_mode)
        self.payload_text = payload_text or ""

    def run(self) -> None:
        drv = None
        try:
            with uia_com_scope():
                drv = ZaloDriver(
                    zalo_exe_path=self.zalo_exe_path,
                    calibration=self.calibration,
                    background_mode=self.background_mode,
                )
                try:
                    if self.mode == "labels":
                        labels = drv.scan_existing_labels()
                        self.result_signal.emit(labels, "")
                    elif self.mode == "my_docs_report":
                        ok, msg = drv.send_report_to_my_documents(self.payload_text)
                        self.result_signal.emit((ok, msg), "" if ok else msg)
                    else:
                        info = drv.test_connection()
                        self.result_signal.emit(info, "")
                finally:
                    drv.release_uia_objects()
        except Exception as exc:
            self.result_signal.emit(None, str(exc))


class FileImportThread(QThread):
    """Non-blocking background worker to load & normalize ANY number of Excel/CSV/TXT files cleanly."""

    progress_signal = pyqtSignal(int, int, str)
    finished_signal = pyqtSignal(object, str)

    def __init__(self, paths: List[Path], default_salutation: str = "Anh/Chị"):
        super().__init__()
        self.paths = list(paths)
        self.default_salutation = default_salutation
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        try:
            res = load_customer_files(
                self.paths,
                default_salutation=self.default_salutation,
                deduplicate=True,
                progress_cb=lambda idx, total, name: self.progress_signal.emit(idx, total, name),
                cancel_check=lambda: self._cancelled,
            )
            self.finished_signal.emit(res, "")
        except Exception as exc:
            self.finished_signal.emit(None, str(exc))


class PasteDataDialog(QDialog):
    """Quick dialog for pasting raw VN customer lists in any format."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Dán nhanh danh sách khách hàng")
        self.setMinimumSize(560, 380)
        lay = QVBoxLayout(self)

        hint = QLabel(
            "Dán danh sách khách hàng vào ô dưới (tự động nhận diện SĐT & Tên chuẩn Việt Nam).\n"
            "Hỗ trợ mọi định dạng: copy từ Excel, 'Nguyễn Văn An - 0912345678', '0912.345.678 | Chị Hoa', '+84987654321 Anh Minh'..."
        )
        hint.setWordWrap(True)
        lay.addWidget(hint)

        self.editor = QPlainTextEdit()
        self.editor.setPlaceholderText(
            "Ví dụ:\n"
            "Nguyễn Văn An - 0912345678\n"
            "Chị Trần Thị Hoa | 0987.654.321 | Khách VIP\n"
            "+84 901 234 567	Anh Minh"
        )
        lay.addWidget(self.editor)

        btns = QHBoxLayout()
        btns.addStretch()
        b_cancel = QPushButton("Hủy")
        b_cancel.clicked.connect(self.reject)
        b_ok = QPushButton("Phân tích && Nhập danh sách")
        b_ok.setObjectName("primaryBtn")
        b_ok.clicked.connect(self.accept)
        btns.addWidget(b_cancel)
        btns.addWidget(b_ok)
        lay.addLayout(btns)


class _AuthSessionGuardThread(QThread):
    """Background session validator checking for live Owner password changes or device lockouts."""

    checked_signal = pyqtSignal(object)

    def __init__(
        self,
        base_dir: Path,
        repo: str,
        session: LocalAuthSession,
        app_version: str,
        token: str = "",
        etag: str = "",
    ):
        super().__init__()
        self.base_dir = Path(base_dir)
        self.repo = repo
        self.session = session
        self.app_version = app_version
        self.token = token
        self.etag = etag

    def run(self) -> None:
        res = validate_session_online(
            base_dir=self.base_dir,
            github_repo=self.repo,
            session=self.session,
            app_version=self.app_version,
            token=self.token,
            etag=self.etag,
            send_resume_ping=False,
        )
        self.checked_signal.emit(res)


class _OwnerSilentSyncThread(QThread):
    """Owner-only silent cloud check-in harvester updating header badge count in background."""

    synced_signal = pyqtSignal(int)

    def __init__(self, base_dir: Path, repo: str, token: str):
        super().__init__()
        self.base_dir = Path(base_dir)
        self.repo = repo
        self.token = token

    def run(self) -> None:
        try:
            res = sync_tracked_devices(base_dir=self.base_dir, github_repo=self.repo, token=self.token, timeout=12)
            self.synced_signal.emit(len(res.devices))
        except Exception:
            pass


class MainWindow(QMainWindow):
    """Main desktop application window for TOOL ZALO CÁ NHÂN."""

    def __init__(
        self,
        base_dir: Path,
        auth_session: Optional[LocalAuthSession] = None,
        remote_auth_config: Optional[RemoteAuthConfig] = None,
        remote_auth_etag: str = "",
    ):
        super().__init__()
        self.base_dir = Path(base_dir)
        self.data_dir = self.base_dir / "data"
        self.reports_dir = self.base_dir / "reports"
        self.reports_dir.mkdir(parents=True, exist_ok=True)

        self.store = DataStore(self.data_dir)
        self.settings: CampaignSettings = self.store.load_settings()
        self.templates = self.store.load_templates()
        self.cached_labels: List[str] = self.store.load_cached_labels()
        self.app_version: str = read_local_manifest(self.base_dir).version

        # Owner Master Edition vs Friend Client Edition
        self._is_owner_master: bool = is_owner_master_edition(self.base_dir)
        self.auth_session: Optional[LocalAuthSession] = auth_session
        self._remote_auth_config: Optional[RemoteAuthConfig] = remote_auth_config
        self._remote_auth_etag: str = str(remote_auth_etag or "")
        self._auth_guard_thread: Optional[_AuthSessionGuardThread] = None
        self._owner_sync_thread: Optional[_OwnerSilentSyncThread] = None
        self._auth_guard_timer: Optional[QTimer] = None
        self._owner_sync_timer: Optional[QTimer] = None
        self._last_heartbeat_ts: float = time.monotonic()
        self._auth_relogin_open: bool = False
        self.btn_account_monitor: Optional[QPushButton] = None

        self.customers: List[CustomerRecord] = []
        self.campaign_state: Optional[CampaignState] = None
        self._dup_count: int = 0
        self.result_rows: List[SendResultRow] = []
        self.worker: Optional[CampaignWorkerThread] = None
        self.scan_thread: Optional[ZaloScanThread] = None
        self.exist_scan_thread: Optional[ZaloExistenceScanThread] = None
        self.import_thread: Optional[FileImportThread] = None
        self._import_progress_dlg: Optional[QProgressDialog] = None
        self._pending_import_append: bool = False
        self._is_paused = False
        self._ok_count = 0
        self._fail_count = 0

        self.setWindowTitle(f"TOOL ZALO CÁ NHÂN v{self.app_version} — Gửi Tin, Phân Loại & Kết Bạn Tự Động")
        self.setAcceptDrops(True)
        self._fit_window_to_screen()
        self.setStyleSheet(APP_STYLESHEET)

        self._build_ui()
        self._apply_settings_to_ui()
        self._load_templates_into_ui(
            selected_name=self.settings.selected_template_name or None,
            preserve_saved_fields=True,
        )

        # Automatically restore last loaded customer queue & exact resume position if interrupted
        self._restore_saved_session()
        self._setup_auth_background_timers()

    def _fit_window_to_screen(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            target_w = min(1320, max(960, avail.width() - 16))
            target_h = min(760, max(560, avail.height() - 36))
            self.resize(target_w, target_h)
            x = avail.x() + max(0, (avail.width() - target_w) // 2)
            y = avail.y() + max(0, (avail.height() - target_h) // 2)
            self.move(x, y)
        else:
            self.resize(1240, 640)

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(8, 6, 8, 6)
        root.setSpacing(6)

        # Header Bar
        header = QFrame()
        header.setStyleSheet("QFrame { background-color: #FFFFFF; border: 1px solid #E4E7EC; border-radius: 10px; }")
        h_lay = QHBoxLayout(header)
        h_lay.setContentsMargins(12, 6, 12, 6)
        h_lay.setSpacing(8)

        title_col = QVBoxLayout()
        title_col.setSpacing(1)
        lbl_title = QLabel("TOOL ZALO CÁ NHÂN")
        lbl_title.setStyleSheet("font-size: 15px; font-weight: 800; color: #0068FF; border: none; background: transparent;")
        lbl_sub = QLabel("Chuẩn hóa SĐT VN • Gửi theo lịch • Gắn Phân loại • Kết bạn & Lưu tên gợi nhớ")
        lbl_sub.setStyleSheet("font-size: 11px; color: #667085; border: none; background: transparent;")
        title_col.addWidget(lbl_title)
        title_col.addWidget(lbl_sub)
        h_lay.addLayout(title_col, stretch=1)

        # Red-box Header Control: Auto Report to Zalo 'My Documents' / 'Cloud của tôi' when finished or 00:00 limited
        self.report_capsule = QFrame()
        self.report_capsule.setStyleSheet(
            "QFrame { background-color: #ECFDF3; border: 1px solid #A6F4C5; border-radius: 12px; }"
        )
        rep_lay = QHBoxLayout(self.report_capsule)
        rep_lay.setContentsMargins(8, 2, 4, 2)
        rep_lay.setSpacing(4)
        self.chk_auto_report_my_docs = QCheckBox("📨 BC My Documents")
        self.chk_auto_report_my_docs.setStyleSheet(
            "font-weight: 700; font-size: 11px; color: #027A48; background: transparent; border: none;"
        )
        self.chk_auto_report_my_docs.setToolTip(
            "Tự động gửi báo cáo tổng kết vào 'My Documents' / 'Cloud của tôi' trên Zalo chính đang chạy "
            "khi chạy xong hoặc khi bị hạn chế tìm kiếm đến 00:00."
        )
        self.chk_auto_report_my_docs.toggled.connect(self._on_auto_report_toggled)
        self.btn_send_report_now = QPushButton("📤")
        self.btn_send_report_now.setFixedSize(26, 22)
        self.btn_send_report_now.setStyleSheet(
            "QPushButton { background: #FFFFFF; border: 1px solid #A6F4C5; border-radius: 8px; padding: 0px; font-size: 11px; }"
            "QPushButton:hover { background: #D1FADF; }"
        )
        self.btn_send_report_now.setToolTip(
            "Gửi ngay 1 báo cáo trạng thái hiện tại vào 'My Documents' trên Zalo (hoạt động cả khi bị chặn tìm SĐT đến 00:00)"
        )
        self.btn_send_report_now.clicked.connect(self._on_send_my_docs_report_now)
        rep_lay.addWidget(self.chk_auto_report_my_docs)
        rep_lay.addWidget(self.btn_send_report_now)

        self.lbl_zalo_badge = QLabel("⚪ Chưa kiểm tra Zalo")
        self.lbl_zalo_badge.setStyleSheet(
            "background:#F2F4F7; color:#344054; border-radius:12px; padding:4px 10px; font-weight:600; border:none;"
        )
        self.btn_check_zalo = QPushButton("🔌 Kiểm tra Zalo")
        self.btn_check_zalo.clicked.connect(self._on_test_zalo_connection)
        self.btn_calibrate = QPushButton("🎯 Hiệu chỉnh UI")
        self.btn_calibrate.clicked.connect(self._on_open_calibration)
        self.btn_update = QPushButton(f"⬆ Cập nhật v{self.app_version}")
        self.btn_update.setToolTip(
            "Kiểm tra & cập nhật phiên bản mới từ GitHub (hoặc đẩy bản mới lên GitHub)"
            if self._is_owner_master
            else "Kiểm tra & cập nhật phiên bản mới từ GitHub"
        )
        self.btn_update.clicked.connect(self._on_open_update)

        # OWNER-ONLY button: NEVER created or visible on friends' installations!
        if self._is_owner_master:
            saved_dev_cnt = len(load_tracked_devices(self.base_dir))
            badge_suffix = f" ({saved_dev_cnt})" if saved_dev_cnt else ""
            self.btn_account_monitor = QPushButton(f"🛡 Quản lý TK{badge_suffix}")
            self.btn_account_monitor.setStyleSheet(
                "QPushButton { background-color: #EEF2FF; color: #3730A3; border: 1.5px solid #A5B4FC; "
                "border-radius: 6px; padding: 5px 10px; font-weight: 700; }"
                "QPushButton:hover { background-color: #E0E7FF; border-color: #6366F1; }"
            )
            self.btn_account_monitor.setToolTip(
                "Chỉ hiện trên Bản Chính: Theo dõi danh sách máy bạn bè đã cài Tool, khóa/mở máy và đổi mật khẩu đồng bộ tức thì."
            )
            self.btn_account_monitor.clicked.connect(self._on_open_account_monitor)

        self.btn_sample = QPushButton("📄 Nạp Data Mẫu")
        self.btn_sample.clicked.connect(self._on_load_sample)

        h_lay.addWidget(self.report_capsule)
        h_lay.addWidget(self.lbl_zalo_badge)
        h_lay.addWidget(self.btn_check_zalo)
        h_lay.addWidget(self.btn_calibrate)
        h_lay.addWidget(self.btn_update)
        if self.btn_account_monitor is not None:
            h_lay.addWidget(self.btn_account_monitor)
        h_lay.addWidget(self.btn_sample)
        root.addWidget(header)

        # Vertical splitter: Top Workspace | Bottom Results & Log
        v_split = QSplitter(Qt.Orientation.Vertical)
        v_split.setChildrenCollapsible(False)

        # Top 3-column workspace
        top_widget = QWidget()
        top_lay = QHBoxLayout(top_widget)
        top_lay.setContentsMargins(0, 0, 0, 0)
        top_lay.setSpacing(8)

        top_lay.addWidget(self._build_customer_panel(), stretch=11)
        top_lay.addWidget(self._build_message_panel(), stretch=10)
        top_lay.addWidget(self._build_settings_panel(), stretch=12)

        v_split.addWidget(top_widget)
        v_split.addWidget(self._build_execution_panel())
        v_split.setSizes([425, 185])

        root.addWidget(v_split, stretch=1)

    def _build_customer_panel(self) -> QGroupBox:
        box = QGroupBox("1. Data Khách Hàng (Chuẩn Việt Nam)")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(8, 10, 8, 8)
        lay.setSpacing(6)

        btn_grid = QGridLayout()
        btn_grid.setSpacing(6)
        self.btn_import = QPushButton("📂 Nhập nhiều Excel / CSV")
        self.btn_import.setMinimumHeight(28)
        self.btn_import.setToolTip(
            "Chọn 1 hoặc kéo chuột quét chọn NHIỀU file Excel (.xlsx, .xls), CSV, TXT cùng lúc.\n"
            "Mẹo: Bạn cũng có thể kéo thả trực tiếp nhiều file Excel từ máy tính vào cửa sổ tool!"
        )
        self.btn_import.clicked.connect(self._on_import_file)
        self.btn_paste = QPushButton("📋 Dán nhanh Data")
        self.btn_paste.setMinimumHeight(28)
        self.btn_paste.clicked.connect(self._on_paste_data)
        self.btn_clean = QPushButton("🧹 Lọc bỏ SĐT sai")
        self.btn_clean.setMinimumHeight(28)
        self.btn_clean.clicked.connect(self._on_remove_invalid)
        self.btn_clear = QPushButton("🗑 Xóa danh sách")
        self.btn_clear.setMinimumHeight(28)
        self.btn_clear.clicked.connect(self._on_clear_customers)

        btn_grid.addWidget(self.btn_import, 0, 0)
        btn_grid.addWidget(self.btn_paste, 0, 1)
        btn_grid.addWidget(self.btn_clean, 1, 0)
        btn_grid.addWidget(self.btn_clear, 1, 1)
        lay.addLayout(btn_grid)

        # Green-box Panel 1 Action: Ultra-Fast Zalo Data Existence Scanner (keeps ONLY active Zalo numbers!)
        zalo_scan_row = QHBoxLayout()
        zalo_scan_row.setSpacing(6)
        self.btn_scan_zalo_data = QPushButton("🔍 Quét Data có Zalo (Lọc siêu tốc)")
        self.btn_scan_zalo_data.setMinimumHeight(29)
        self.btn_scan_zalo_data.setStyleSheet(
            "QPushButton { background-color: #ECFDF3; color: #027A48; border: 1.5px solid #6CE9A6; "
            "border-radius: 6px; font-weight: 700; padding: 4px 10px; }"
            "QPushButton:hover { background-color: #D1FADF; border-color: #12B76A; }"
            "QPushButton:disabled { background-color: #F2F4F7; color: #98A2B3; border-color: #EAECF0; }"
        )
        self.btn_scan_zalo_data.setToolTip(
            "Quét tốc độ cao toàn bộ danh sách trên Zalo PC: tự lọc bỏ SĐT sai chuẩn và loại bỏ các số không có Zalo, "
            "chỉ giữ lại các khách có Zalo kèm Tên Zalo & Giới tính thật (tự lưu bộ nhớ đệm tránh quét trùng)."
        )
        self.btn_scan_zalo_data.clicked.connect(self._on_start_zalo_data_scan)

        self.btn_stop_scan_zalo = QPushButton("⏹ Dừng quét")
        self.btn_stop_scan_zalo.setObjectName("dangerBtn")
        self.btn_stop_scan_zalo.setMinimumHeight(29)
        self.btn_stop_scan_zalo.setVisible(False)
        self.btn_stop_scan_zalo.clicked.connect(self._on_stop_zalo_data_scan)

        zalo_scan_row.addWidget(self.btn_scan_zalo_data, stretch=1)
        zalo_scan_row.addWidget(self.btn_stop_scan_zalo)
        lay.addLayout(zalo_scan_row)

        self.lbl_data_stats = QLabel("Chưa có dữ liệu khách hàng. Hãy nhập file Excel/CSV hoặc dán danh sách.")
        self.lbl_data_stats.setWordWrap(True)
        self.lbl_data_stats.setStyleSheet("color: #475467; font-size: 11px; padding: 1px 0; background: transparent;")
        lay.addWidget(self.lbl_data_stats)

        resume_row = QHBoxLayout()
        resume_row.setSpacing(6)
        self.lbl_resume_status = QLabel("📌 Vị trí chạy: Chưa nạp data")
        self.lbl_resume_status.setWordWrap(True)
        self.lbl_resume_status.setStyleSheet(
            "color: #0B3B8C; font-size: 11px; font-weight: 600; background: #EFF6FF; "
            "border: 1px solid #BFDBFE; border-radius: 6px; padding: 4px 8px;"
        )
        self.btn_reset_cursor = QPushButton("↺ Từ #1")
        self.btn_reset_cursor.setToolTip("Đặt lại vị trí chạy về dòng #1 (các số đã gửi trong lịch sử vẫn tự bỏ qua)")
        self.btn_reset_cursor.setMinimumHeight(26)
        self.btn_reset_cursor.setEnabled(False)
        self.btn_reset_cursor.clicked.connect(self._on_reset_checkpoint)
        resume_row.addWidget(self.lbl_resume_status, stretch=1)
        resume_row.addWidget(self.btn_reset_cursor)
        lay.addLayout(resume_row)

        self.tbl_customers = QTableWidget(0, 8)
        self.tbl_customers.setMinimumHeight(130)
        self.tbl_customers.setHorizontalHeaderLabels([
            "STT", "Họ tên chuẩn", "Giới tính", "SĐT chuẩn VN", "Mã căn", "Nhà mạng", "Tên lưu gợi nhớ", "Trạng thái"
        ])
        self.tbl_customers.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_customers.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_customers.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.tbl_customers.verticalHeader().setVisible(False)
        hdr = self.tbl_customers.horizontalHeader()
        hdr.setMinimumSectionSize(42)
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hdr.setStretchLastSection(True)
        for col, width in enumerate([44, 122, 78, 98, 90, 72, 145, 92]):
            self.tbl_customers.setColumnWidth(col, width)
        self.tbl_customers.itemSelectionChanged.connect(self._update_preview)
        lay.addWidget(self.tbl_customers, stretch=1)

        return box

    def _build_message_panel(self) -> QGroupBox:
        box = QGroupBox("2. Nội Dung Tin Nhắn Gửi Khách")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(8, 10, 8, 8)
        lay.setSpacing(6)

        tpl_row = QHBoxLayout()
        tpl_row.setSpacing(6)
        self.cmb_templates = QComboBox()
        self.cmb_templates.setMinimumHeight(28)
        self.cmb_templates.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_templates.setMinimumContentsLength(10)
        self.cmb_templates.currentIndexChanged.connect(self._on_template_selected)
        lbl_tpl = QLabel("Mẫu:")
        lbl_tpl.setStyleSheet("background: transparent;")
        tpl_row.addWidget(lbl_tpl)
        tpl_row.addWidget(self.cmb_templates, stretch=1)
        lay.addLayout(tpl_row)

        tpl_act_row = QHBoxLayout()
        tpl_act_row.setSpacing(5)
        self.btn_save_tpl = QPushButton("💾 Lưu mẫu mới")
        self.btn_save_tpl.setObjectName("tplSaveBtn")
        self.btn_save_tpl.setMinimumHeight(25)
        self.btn_save_tpl.setToolTip("Lưu nội dung hiện tại thành một mẫu mới (giữ nguyên 3 mẫu mặc định ban đầu)")
        self.btn_save_tpl.clicked.connect(self._on_save_template)

        self.btn_update_tpl = QPushButton("✏ Cập nhật")
        self.btn_update_tpl.setObjectName("tplUpdateBtn")
        self.btn_update_tpl.setMinimumHeight(25)
        self.btn_update_tpl.clicked.connect(self._on_update_template)

        self.btn_delete_tpl = QPushButton("🗑 Xóa mẫu")
        self.btn_delete_tpl.setObjectName("tplDeleteBtn")
        self.btn_delete_tpl.setMinimumHeight(25)
        self.btn_delete_tpl.clicked.connect(self._on_delete_template)

        tpl_act_row.addWidget(self.btn_save_tpl, stretch=1)
        tpl_act_row.addWidget(self.btn_update_tpl, stretch=1)
        tpl_act_row.addWidget(self.btn_delete_tpl, stretch=1)
        lay.addLayout(tpl_act_row)

        # Variable insertion chips (clean 3-col grid with '+ Giới tính', '+ Mã căn', and '+ Tên Zalo')
        chip_grid = QGridLayout()
        chip_grid.setSpacing(5)
        tokens = [
            ("+ Giới tính", "{gioi_tinh}", "Chèn Giới tính / Xưng hô (Anh/Chị — tự nhận từ dữ liệu Excel & tự đồng bộ theo Giới tính Zalo của khách)"),
            ("+ {ten}", "{ten}", "Chèn tên riêng của khách hàng"),
            ("+ {ho_ten}", "{ho_ten}", "Chèn họ tên đầy đủ của khách hàng"),
            ("+ {sdt}", "{sdt}", "Chèn số điện thoại chuẩn VN"),
            ("+ Mã căn", "{ma_can}", "Chèn biến {ma_can} — hiển thị đúng Mã căn sản phẩm của khách hàng trong data nhập vào"),
            ("+ {ghi_chu}", "{ghi_chu}", "Chèn cột Ghi chú của khách hàng"),
        ]
        for idx, (label, token, tip) in enumerate(tokens):
            b = QPushButton(label)
            b.setObjectName("chipBtn")
            b.setMinimumHeight(24)
            b.setToolTip(tip)
            if token == "{ma_can}":
                b.setStyleSheet(
                    "background-color: #ECFDF3; color: #027A48; border: 1px solid #A6F4C5; "
                    "border-radius: 12px; padding: 3px 9px; font-size: 11px; font-weight: 700;"
                )
                self.btn_chip_unit_code = b
            elif token == "{gioi_tinh}":
                self.btn_chip_gender = b
            b.clicked.connect(lambda _chk=False, t=token: self._insert_token(t))
            chip_grid.addWidget(b, idx // 3, idx % 3)

        btn_spintax = QPushButton("+ SpinText")
        btn_spintax.setObjectName("chipBtn")
        btn_spintax.setMinimumHeight(24)
        btn_spintax.setToolTip("Chèn cụm xoay vòng nội dung ngẫu nhiên [Chào|Em chào|Xin chào]")
        btn_spintax.clicked.connect(lambda _chk=False: self._insert_token("[Chào|Em chào|Xin chào]"))

        self.btn_chip_zalo_name = QPushButton("+ Tên Zalo")
        self.btn_chip_zalo_name.setObjectName("chipBtn")
        self.btn_chip_zalo_name.setMinimumHeight(24)
        self.btn_chip_zalo_name.setStyleSheet(
            "background-color: #EFF8FF; color: #175CD3; border: 1px solid #B2DDFF; "
            "border-radius: 12px; padding: 3px 9px; font-size: 11px; font-weight: 700;"
        )
        self.btn_chip_zalo_name.setToolTip(
            "Chèn biến {ten_zalo} — tự động nhận diện Tên Zalo thật của khách (hoặc cột Tên Zalo / Họ tên từ data nhập vào)"
        )
        self.btn_chip_zalo_name.clicked.connect(lambda _chk=False: self._insert_token("{ten_zalo}"))

        chip_grid.addWidget(btn_spintax, 2, 0)
        chip_grid.addWidget(self.btn_chip_zalo_name, 2, 1, 1, 2)
        lay.addLayout(chip_grid)

        lbl_unit_tip = QLabel("💡 {gioi_tinh}: khớp Giới tính Zalo | {ten_zalo}: Tên Zalo khách | 🏠 {ma_can}: Mã căn")
        lbl_unit_tip.setStyleSheet("color:#027A48; font-size:11px; background:transparent;")
        lay.addWidget(lbl_unit_tip)

        self.txt_message = QPlainTextEdit()
        self.txt_message.setMinimumHeight(76)
        self.txt_message.setPlaceholderText("Nhập nội dung tin nhắn gửi tới khách hàng...")
        self.txt_message.textChanged.connect(self._update_preview)
        lay.addWidget(self.txt_message, stretch=3)

        # Image folder attachment row (all images up to 6, random 6 if > 6)
        img_row = QHBoxLayout()
        img_row.setSpacing(6)
        self.txt_image_folder = QLineEdit()
        self.txt_image_folder.setMinimumHeight(28)
        self.txt_image_folder.setPlaceholderText("Chọn thư mục ảnh gửi kèm (tối đa 6 ảnh random)...")
        self.txt_image_folder.setReadOnly(True)
        btn_pick_img = QPushButton("📁 Chọn thư mục ảnh")
        btn_pick_img.setMinimumHeight(28)
        btn_pick_img.clicked.connect(self._on_pick_image_folder)
        btn_clr_img = QPushButton("✕")
        btn_clr_img.setFixedSize(34, 28)
        btn_clr_img.setStyleSheet("padding: 2px;")
        btn_clr_img.clicked.connect(self._on_clear_image_folder)
        img_row.addWidget(self.txt_image_folder, stretch=1)
        img_row.addWidget(btn_pick_img)
        img_row.addWidget(btn_clr_img)
        lay.addLayout(img_row)

        self.lbl_image_info = QLabel("📷 Chưa chọn thư mục ảnh (tùy chọn, tối đa 6 ảnh/khách).")
        self.lbl_image_info.setStyleSheet("color:#667085; font-size:11px; background:transparent;")
        lay.addWidget(self.lbl_image_info)

        lbl_prev = QLabel("Xem trước tin nhắn & tên lưu:")
        lbl_prev.setStyleSheet("background: transparent;")
        lay.addWidget(lbl_prev)
        self.txt_preview = QPlainTextEdit()
        self.txt_preview.setReadOnly(True)
        self.txt_preview.setMinimumHeight(62)
        self.txt_preview.setMaximumHeight(88)
        self.txt_preview.setStyleSheet("background-color:#F8FAFC; color:#344054; border:1px dashed #CBD5E1;")
        lay.addWidget(self.txt_preview, stretch=1)

        return box

    def _build_settings_panel(self) -> QGroupBox:
        box = QGroupBox("3. Lịch Gửi && Tự Động Hóa Zalo")
        outer = QVBoxLayout(box)
        outer.setContentsMargins(4, 8, 4, 4)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        content = QWidget()
        content.setStyleSheet("background-color: #FFFFFF;")
        lay = QVBoxLayout(content)
        lay.setContentsMargins(4, 2, 6, 4)
        lay.setSpacing(4)

        # Compact Timing Grid (fits clearly without vertical squishing on laptops)
        row_int = QHBoxLayout()
        row_int.setSpacing(6)
        lbl_int = QLabel("Khoảng cách:")
        self.spn_interval_min = QDoubleSpinBox()
        self.spn_interval_min.setRange(0.1, 60.0)
        self.spn_interval_min.setSingleStep(0.5)
        self.spn_interval_min.setDecimals(1)
        self.spn_interval_min.setSuffix(" phút")
        self.spn_interval_min.setMinimumHeight(28)
        self.spn_interval_min.setMinimumWidth(86)
        self.spn_interval_min.valueChanged.connect(self._update_interval_hint)
        self.lbl_interval_sec = QLabel("(= 2 phút 00 giây)")
        self.lbl_interval_sec.setStyleSheet("color:#667085;")
        row_int.addWidget(lbl_int)
        row_int.addWidget(self.spn_interval_min)
        row_int.addWidget(self.lbl_interval_sec)
        row_int.addStretch()
        lay.addLayout(row_int)

        row_jit = QHBoxLayout()
        row_jit.setSpacing(6)
        self.spn_jitter = QSpinBox()
        self.spn_jitter.setRange(0, 120)
        self.spn_jitter.setSuffix(" giây")
        self.spn_jitter.setMinimumHeight(28)
        self.spn_jitter.setMinimumWidth(84)
        row_jit.addWidget(QLabel("Độ lệch ±:"))
        row_jit.addWidget(self.spn_jitter)
        row_jit.addStretch()
        lay.addLayout(row_jit)

        row_max = QHBoxLayout()
        row_max.setSpacing(6)
        self.spn_max_run = QSpinBox()
        self.spn_max_run.setRange(0, 100000)
        self.spn_max_run.setSpecialValueText("Liên tục (Hết data)")
        self.spn_max_run.setSuffix(" khách")
        self.spn_max_run.setToolTip("Đặt 0 = Chạy liên tục hết danh sách (tự lưu vị trí nếu gián đoạn)")
        self.spn_max_run.setMinimumHeight(28)
        self.spn_max_run.setMinimumWidth(140)
        row_max.addWidget(QLabel("Giới hạn lượt:"))
        row_max.addWidget(self.spn_max_run)
        row_max.addStretch()
        lay.addLayout(row_max)

        batch_row = QHBoxLayout()
        batch_row.setSpacing(5)
        self.chk_batch_pause = QCheckBox("Nghỉ mỗi")
        self.spn_batch_size = QSpinBox()
        self.spn_batch_size.setRange(2, 100)
        self.spn_batch_size.setMinimumHeight(28)
        self.spn_batch_size.setMinimumWidth(56)
        self.spn_batch_pause_min = QDoubleSpinBox()
        self.spn_batch_pause_min.setRange(0.5, 60.0)
        self.spn_batch_pause_min.setDecimals(1)
        self.spn_batch_pause_min.setSuffix(" phút")
        self.spn_batch_pause_min.setMinimumHeight(28)
        self.spn_batch_pause_min.setMinimumWidth(82)
        batch_row.addWidget(self.chk_batch_pause)
        batch_row.addWidget(self.spn_batch_size)
        batch_row.addWidget(QLabel("khách, nghỉ"))
        batch_row.addWidget(self.spn_batch_pause_min)
        batch_row.addStretch()
        lay.addLayout(batch_row)

        # Hourly Quota + Clock-Hour Reset + Midnight Auto-Reset card
        hourly_card = QFrame()
        hourly_card.setStyleSheet(
            "QFrame { background-color: #F0F7FF; border: 1px solid #BFDBFE; border-radius: 8px; }"
        )
        hourly_lay = QVBoxLayout(hourly_card)
        hourly_lay.setContentsMargins(8, 6, 8, 6)
        hourly_lay.setSpacing(4)

        hourly_row = QHBoxLayout()
        hourly_row.setSpacing(6)
        self.chk_hourly_repeat = QCheckBox("⏰ Lặp theo giờ Zalo: mỗi giờ")
        self.chk_hourly_repeat.setStyleSheet("font-weight:700; color:#0B3B8C; background:transparent;")
        self.chk_hourly_repeat.setToolTip(
            "Chạy đủ số data khách đã chọn trong khung giờ hiện tại rồi tự nghỉ đến đầu giờ kế tiếp "
            "(VD: 8h -> 9h -> 10h -> 11h...) để khớp lịch reset lượt tìm kiếm của Zalo."
        )
        self.spn_hourly_quota = QSpinBox()
        self.spn_hourly_quota.setRange(1, 500)
        self.spn_hourly_quota.setSuffix(" data")
        self.spn_hourly_quota.setMinimumHeight(27)
        self.spn_hourly_quota.setMinimumWidth(84)
        self.spn_hourly_quota.setToolTip("Số lượng data khách tìm/xử lý tối đa trong mỗi khung 1 giờ (khuyến nghị 30–50 data/giờ)")
        self.chk_hourly_repeat.toggled.connect(self._update_hourly_hint)
        self.spn_hourly_quota.valueChanged.connect(self._update_hourly_hint)
        hourly_row.addWidget(self.chk_hourly_repeat)
        hourly_row.addWidget(self.spn_hourly_quota)
        hourly_row.addStretch()
        hourly_lay.addLayout(hourly_row)

        self.chk_wait_midnight = QCheckBox("🌙 Giới hạn ngày -> nghỉ tới 00:00 chạy tiếp")
        self.chk_wait_midnight.setStyleSheet("color:#1E40AF; font-size:11px; font-weight:600; background:transparent;")
        self.chk_wait_midnight.setToolTip(
            "Khi Zalo báo hết lượt tìm kiếm trong ngày, tool tự gửi báo cáo vào My Documents (nếu bật) "
            "và đếm ngược nghỉ tới 00:00 ngày hôm sau rồi tiếp tục chạy từ đúng vị trí đang dừng."
        )
        hourly_lay.addWidget(self.chk_wait_midnight)

        self.lbl_hourly_hint = QLabel("")
        self.lbl_hourly_hint.setWordWrap(True)
        self.lbl_hourly_hint.setStyleSheet("color:#475467; font-size:11px; background:transparent; border:none;")
        hourly_lay.addWidget(self.lbl_hourly_hint)
        lay.addWidget(hourly_card)

        # Post-send actions
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet("color:#EAECF0;")
        lay.addWidget(sep)

        self.chk_enable_label = QCheckBox("Thêm khách gửi thành công vào 'Phân loại' Zalo:")
        self.chk_enable_label.setStyleSheet("font-weight:600; color:#0B3B8C;")
        lay.addWidget(self.chk_enable_label)

        lbl_row = QHBoxLayout()
        lbl_row.setSpacing(6)
        self.cmb_zalo_label = QComboBox()
        self.cmb_zalo_label.setEditable(True)
        self.cmb_zalo_label.setMinimumHeight(29)
        self.cmb_zalo_label.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_zalo_label.setMinimumContentsLength(6)
        self.cmb_zalo_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.cmb_zalo_label.lineEdit().setPlaceholderText("Chọn hoặc gõ tay đúng tên Phân loại trên Zalo...")
        self.btn_scan_labels = QPushButton("🔄 Quét từ Zalo")
        self.btn_scan_labels.setMinimumHeight(29)
        self.btn_scan_labels.setMinimumWidth(112)
        self.btn_scan_labels.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.btn_scan_labels.setToolTip("Quét toàn bộ thẻ Phân loại hiện có trên ứng dụng Zalo PC đang mở")
        self.btn_scan_labels.clicked.connect(self._on_scan_zalo_labels)
        lbl_row.addWidget(self.cmb_zalo_label, stretch=1)
        lbl_row.addWidget(self.btn_scan_labels)
        lay.addLayout(lbl_row)

        self.lbl_label_note = QLabel("")
        self.lbl_label_note.setWordWrap(True)
        self.lbl_label_note.setStyleSheet("color:#475467; font-size:11px; padding-left:2px;")
        lay.addWidget(self.lbl_label_note)

        self.chk_add_friend = QCheckBox("Tự động Kết bạn nếu gửi tin nhắn thành công")
        self.chk_add_friend.setStyleSheet("font-weight:600; color:#0B3B8C;")
        lay.addWidget(self.chk_add_friend)

        self.txt_friend_greet = QLineEdit()
        self.txt_friend_greet.setMinimumHeight(29)
        self.txt_friend_greet.setPlaceholderText("Lời chào kết bạn (hỗ trợ {gioi_tinh}, {ten}, {ten_zalo})...")
        lay.addWidget(self.txt_friend_greet)

        self.chk_save_alias = QCheckBox("BẮT BUỘC: Lưu Tên Zalo + SĐT + Mã căn:")
        self.chk_save_alias.setStyleSheet("font-weight:700; color:#027A48;")
        self.chk_save_alias.setChecked(True)
        self.chk_save_alias.setEnabled(False)
        self.chk_save_alias.setToolTip(
            "Bắt buộc luôn lưu Tên Zalo + SĐT (kèm Mã căn nếu chọn) trên Zalo khi gửi thành công "
            "và tự động lưu dự phòng vào Sổ danh bạ (.vcf)"
        )
        lay.addWidget(self.chk_save_alias)

        self.cmb_alias_fmt = QComboBox()
        self.cmb_alias_fmt.setEditable(True)
        self.cmb_alias_fmt.setMinimumHeight(29)
        self.cmb_alias_fmt.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cmb_alias_fmt.setMinimumContentsLength(10)
        self.cmb_alias_fmt.addItems([
            "{ten_zalo} - {sdt} - {ma_can}",
            "{ten_zalo} - {ma_can} - {sdt}",
            "{ma_can} - {ten_zalo} - {sdt}",
            "{sdt} - {ten_zalo} - {ma_can}",
            "{ten_zalo} - {sdt}",
            "{ho_ten} - {sdt} - {ma_can}",
            "{ho_ten} - {sdt}",
            "{sdt} - {ho_ten}",
        ])
        self.cmb_alias_fmt.currentTextChanged.connect(self._refresh_customer_table_aliases)
        lay.addWidget(self.cmb_alias_fmt)

        # Ordered alias token builder chips (click in ANY order: Tên Zalo / SĐT / Mã căn, or reset & rebuild)
        alias_chip_row = QHBoxLayout()
        alias_chip_row.setSpacing(4)
        self.btn_alias_add_zalo = QPushButton("+ Tên Zalo")
        self.btn_alias_add_zalo.setObjectName("chipBtn")
        self.btn_alias_add_zalo.setMinimumHeight(24)
        self.btn_alias_add_zalo.setToolTip("Thêm {ten_zalo} vào thứ tự đặt tên gợi nhớ")
        self.btn_alias_add_zalo.clicked.connect(lambda _chk=False: self._append_alias_token("{ten_zalo}"))

        self.btn_alias_add_phone = QPushButton("+ SĐT")
        self.btn_alias_add_phone.setObjectName("chipBtn")
        self.btn_alias_add_phone.setMinimumHeight(24)
        self.btn_alias_add_phone.setToolTip("Thêm {sdt} vào thứ tự đặt tên gợi nhớ")
        self.btn_alias_add_phone.clicked.connect(lambda _chk=False: self._append_alias_token("{sdt}"))

        self.btn_alias_add_unit = QPushButton("+ Mã căn")
        self.btn_alias_add_unit.setObjectName("chipBtn")
        self.btn_alias_add_unit.setMinimumHeight(24)
        self.btn_alias_add_unit.setStyleSheet(
            "background-color: #ECFDF3; color: #027A48; border: 1px solid #A6F4C5; "
            "border-radius: 12px; padding: 3px 8px; font-size: 11px; font-weight: 700;"
        )
        self.btn_alias_add_unit.setToolTip("Thêm {ma_can} vào thứ tự đặt tên gợi nhớ (giữ nguyên 100% mã căn)")
        self.btn_alias_add_unit.clicked.connect(lambda _chk=False: self._append_alias_token("{ma_can}"))

        self.btn_alias_clear = QPushButton("↺ Ghép lại")
        self.btn_alias_clear.setMinimumHeight(24)
        self.btn_alias_clear.setStyleSheet(
            "background-color: #F2F4F7; color: #344054; border: 1px solid #D0D5DD; "
            "border-radius: 12px; padding: 3px 8px; font-size: 11px; font-weight: 600;"
        )
        self.btn_alias_clear.setToolTip("Xóa ô mẫu để bấm chọn lại thứ tự Tên Zalo / SĐT / Mã căn theo ý muốn")
        self.btn_alias_clear.clicked.connect(self._on_clear_alias_template)

        alias_chip_row.addWidget(self.btn_alias_add_zalo)
        alias_chip_row.addWidget(self.btn_alias_add_phone)
        alias_chip_row.addWidget(self.btn_alias_add_unit)
        alias_chip_row.addWidget(self.btn_alias_clear)
        alias_chip_row.addStretch()
        lay.addLayout(alias_chip_row)

        self.lbl_alias_preview = QLabel("")
        self.lbl_alias_preview.setWordWrap(True)
        self.lbl_alias_preview.setStyleSheet("color:#027A48; font-size:11px; font-weight:600; padding-left:2px; background:transparent;")
        lay.addWidget(self.lbl_alias_preview)

        # Safety toggles
        self.chk_background_mode = QCheckBox("🛡 Chạy ngầm độc lập (khung nhỏ / không chiếm chuột & phím)")
        self.chk_background_mode.setStyleSheet("color:#027A48; font-weight:600;")
        self.chk_background_mode.setToolTip(
            "Chạy ngầm trực tiếp vào cửa sổ Zalo.exe (hỗ trợ cả Zalo mở khung nhỏ, nằm sau trình duyệt web hoặc Desktop riêng): "
            "không chiếm chuột, không ảnh hưởng bàn phím khi bạn lướt web làm việc khác."
        )
        self.chk_skip_history = QCheckBox("Bỏ qua SĐT đã gửi trong lịch sử")
        self.chk_skip_friends = QCheckBox("Bỏ qua nếu đã là bạn bè trên Zalo")
        self.chk_dry_run = QCheckBox("🧪 Chế độ Chạy Thử (Giả lập — không gửi thật)")
        self.chk_dry_run.setStyleSheet("color:#B54708; font-weight:600;")

        hist_row = QHBoxLayout()
        hist_row.setSpacing(6)
        hist_row.addWidget(self.chk_skip_history, stretch=1)
        self.btn_clr_hist = QPushButton("Xóa lịch sử")
        self.btn_clr_hist.setMinimumHeight(28)
        self.btn_clr_hist.clicked.connect(self._on_clear_history)
        hist_row.addWidget(self.btn_clr_hist)

        lay.addWidget(self.chk_background_mode)
        lay.addLayout(hist_row)
        lay.addWidget(self.chk_skip_friends)
        lay.addWidget(self.chk_dry_run)
        lay.addStretch()

        for chk in (
            self.chk_wait_midnight,
            self.chk_enable_label,
            self.chk_add_friend,
            self.chk_save_alias,
            self.chk_background_mode,
            self.chk_skip_history,
            self.chk_skip_friends,
            self.chk_dry_run,
        ):
            chk.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

        scroll.setWidget(content)
        outer.addWidget(scroll)
        return box

    def _build_execution_panel(self) -> QGroupBox:
        box = QGroupBox("4. Điều Khiển, Theo Dõi && Báo Cáo")
        box.setMinimumHeight(165)
        lay = QVBoxLayout(box)
        lay.setContentsMargins(8, 10, 8, 8)
        lay.setSpacing(6)

        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(6)
        self.btn_start = QPushButton("▶ BẮT ĐẦU GỬI")
        self.btn_start.setObjectName("primaryBtn")
        self.btn_start.setMinimumHeight(32)
        self.btn_start.clicked.connect(self._on_start_campaign)

        self.btn_pause = QPushButton("⏸ Tạm dừng")
        self.btn_pause.setMinimumHeight(28)
        self.btn_pause.setEnabled(False)
        self.btn_pause.clicked.connect(self._on_toggle_pause)

        self.btn_skip_wait = QPushButton("⏭ Gửi ngay")
        self.btn_skip_wait.setToolTip("Bỏ qua thời gian chờ (kể cả chờ reset giờ) và chạy khách tiếp theo ngay")
        self.btn_skip_wait.setMinimumHeight(28)
        self.btn_skip_wait.setEnabled(False)
        self.btn_skip_wait.clicked.connect(self._on_skip_wait)

        self.btn_stop = QPushButton("⏹ Dừng")
        self.btn_stop.setObjectName("dangerBtn")
        self.btn_stop.setMinimumHeight(32)
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self._on_stop_campaign)

        self.lbl_countdown = QLabel("Trạng thái: Sẵn sàng")
        self.lbl_countdown.setStyleSheet("font-weight:700; color:#0068FF; padding:0 8px; background: transparent;")

        self.lbl_kpi = QLabel("Thành công: 0 | Thất bại: 0")
        self.lbl_kpi.setStyleSheet("font-weight:600; color:#344054; background: transparent;")

        btn_export_xlsx = QPushButton("📊 Xuất Excel")
        btn_export_xlsx.setToolTip(
            "Xuất file Excel danh sách data khách hàng còn lại chưa chạy hết (kèm Mã căn, có thể nhập lại trực tiếp vào tool)"
        )
        btn_export_xlsx.setMinimumHeight(28)
        btn_export_xlsx.clicked.connect(self._on_export_excel)
        self.btn_export_blocked = QPushButton("🚫 Chặn người lạ (0)")
        self.btn_export_blocked.setToolTip("Xuất danh sách các SĐT có Zalo nhưng chặn tin nhắn từ người lạ đã lưu trong tool")
        self.btn_export_blocked.setMinimumHeight(28)
        self.btn_export_blocked.clicked.connect(self._on_export_blocked_strangers)
        btn_export_vcf = QPushButton("📇 Xuất Danh bạ (.vcf)")
        btn_export_vcf.setMinimumHeight(28)
        btn_export_vcf.clicked.connect(self._on_export_vcf)

        ctrl_row.addWidget(self.btn_start)
        ctrl_row.addWidget(self.btn_pause)
        ctrl_row.addWidget(self.btn_skip_wait)
        ctrl_row.addWidget(self.btn_stop)
        ctrl_row.addWidget(self.lbl_countdown)
        ctrl_row.addStretch()
        ctrl_row.addWidget(self.lbl_kpi)
        ctrl_row.addWidget(btn_export_xlsx)
        ctrl_row.addWidget(self.btn_export_blocked)
        ctrl_row.addWidget(btn_export_vcf)
        lay.addLayout(ctrl_row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setValue(0)
        lay.addWidget(self.progress_bar)

        tabs = QTabWidget()
        self.tbl_results = QTableWidget(0, 10)
        self.tbl_results.setHorizontalHeaderLabels([
            "STT", "Tên khách hàng", "SĐT chuẩn VN", "Nhà mạng",
            "Gửi tin", "Phân loại", "Kết bạn", "Lưu tên gợi nhớ", "Thời gian", "Chi tiết"
        ])
        self.tbl_results.verticalHeader().setVisible(False)
        self.tbl_results.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        rhdr = self.tbl_results.horizontalHeader()
        for col in range(10):
            mode = QHeaderView.ResizeMode.Stretch if col in (1, 5, 7, 9) else QHeaderView.ResizeMode.ResizeToContents
            rhdr.setSectionResizeMode(col, mode)

        self.txt_log = QPlainTextEdit()
        self.txt_log.setReadOnly(True)
        self.txt_log.setMaximumBlockCount(5000)
        self.txt_log.setFont(QFont("Consolas", 10))
        self.txt_log.setStyleSheet("background:#0F172A; color:#E2E8F0; border-radius:6px; padding:6px;")

        tabs.addTab(self.tbl_results, "📋 Kết quả chi tiết")
        tabs.addTab(self.txt_log, "🖥 Nhật ký hoạt động")
        lay.addWidget(tabs)

        return box

    # ------------------------------------------------------------------
    # Settings & Templates Sync
    # ------------------------------------------------------------------
    def _apply_settings_to_ui(self) -> None:
        s = self.settings
        self.spn_interval_min.setValue(s.interval_minutes)
        self.spn_jitter.setValue(s.jitter_seconds)
        self.chk_batch_pause.setChecked(s.batch_pause_enabled)
        self.spn_batch_size.setValue(s.batch_size)
        self.spn_batch_pause_min.setValue(s.batch_pause_minutes)
        self.spn_max_run.setValue(s.max_per_run)
        self.chk_hourly_repeat.setChecked(s.hourly_repeat_enabled)
        self.spn_hourly_quota.setValue(max(1, int(s.hourly_quota or 50)))
        self.chk_wait_midnight.setChecked(s.auto_wait_midnight_on_daily_limit)

        self.chk_enable_label.setChecked(s.enable_label)
        self.cmb_zalo_label.clear()
        self.cmb_zalo_label.addItems(self.cached_labels)
        if s.label_name:
            self.cmb_zalo_label.setCurrentText(s.label_name)
        self._update_label_note(self.cached_labels, from_scan=self.store.labels_cache_path.exists())

        self.chk_add_friend.setChecked(s.enable_add_friend)
        self.txt_friend_greet.setText(s.friend_greeting_template)
        self.txt_friend_greet.setCursorPosition(0)
        self.chk_save_alias.setChecked(True)
        self.cmb_alias_fmt.setCurrentText(ensure_phone_in_alias_template(s.alias_template))

        self.chk_background_mode.setChecked(s.background_mode)
        self.chk_auto_report_my_docs.blockSignals(True)
        self.chk_auto_report_my_docs.setChecked(getattr(s, "auto_report_my_documents", True))
        self.chk_auto_report_my_docs.blockSignals(False)
        self._update_auto_report_capsule_style(self.chk_auto_report_my_docs.isChecked())
        self.chk_skip_history.setChecked(s.skip_already_sent_history)
        self.chk_skip_friends.setChecked(s.skip_if_already_friend)
        self.chk_dry_run.setChecked(s.dry_run)
        self.txt_image_folder.setText(s.image_folder)
        self._update_image_folder_info()
        self._update_interval_hint()
        self._update_hourly_hint()
        self._refresh_blocked_count_button()

    def _collect_settings_from_ui(self) -> CampaignSettings:
        s = self.settings
        s.interval_minutes = float(self.spn_interval_min.value())
        s.jitter_seconds = int(self.spn_jitter.value())
        s.batch_pause_enabled = self.chk_batch_pause.isChecked()
        s.batch_size = int(self.spn_batch_size.value())
        s.batch_pause_minutes = float(self.spn_batch_pause_min.value())
        s.max_per_run = int(self.spn_max_run.value())
        s.hourly_repeat_enabled = self.chk_hourly_repeat.isChecked()
        s.hourly_quota = max(1, int(self.spn_hourly_quota.value()))
        s.auto_wait_midnight_on_daily_limit = self.chk_wait_midnight.isChecked()
        s.enable_label = self.chk_enable_label.isChecked()
        s.label_name = self.cmb_zalo_label.currentText().strip()
        s.enable_add_friend = self.chk_add_friend.isChecked()
        s.friend_greeting_template = self.txt_friend_greet.text().strip()
        s.enable_save_alias = True
        s.alias_template = ensure_phone_in_alias_template(self.cmb_alias_fmt.currentText())
        s.background_mode = self.chk_background_mode.isChecked()
        s.auto_report_my_documents = self.chk_auto_report_my_docs.isChecked()
        s.skip_already_sent_history = self.chk_skip_history.isChecked()
        s.skip_if_already_friend = self.chk_skip_friends.isChecked()
        s.dry_run = self.chk_dry_run.isChecked()
        s.image_folder = self.txt_image_folder.text().strip()
        cur_tpl = self._current_template()
        if cur_tpl is not None:
            s.selected_template_name = str(cur_tpl.get("name") or "").strip()
        return s

    def _current_template(self) -> Optional[dict]:
        idx = self.cmb_templates.currentIndex()
        if 0 <= idx < len(self.templates):
            return self.templates[idx]
        return None

    def _sync_template_action_buttons(self) -> None:
        tpl = self._current_template()
        is_custom = tpl is not None and not is_default_template(tpl)
        self.btn_update_tpl.setEnabled(is_custom)
        self.btn_delete_tpl.setEnabled(is_custom)
        if is_custom and tpl is not None:
            name = str(tpl.get("name") or "").strip()
            self.btn_update_tpl.setToolTip(
                f"Cập nhật nội dung, lời chào, thư mục ảnh hoặc đổi tên mẫu '{name}'"
            )
            self.btn_delete_tpl.setToolTip(
                f"Xóa mẫu '{name}' khỏi danh sách đã lưu (3 mẫu mặc định ban đầu luôn giữ nguyên)"
            )
        else:
            self.btn_update_tpl.setToolTip(
                "3 mẫu mặc định ban đầu được khóa bảo vệ — không thể cập nhật (bấm 'Lưu mẫu mới' để tạo mẫu riêng)"
            )
            self.btn_delete_tpl.setToolTip(
                "3 mẫu mặc định ban đầu được khóa bảo vệ — không thể xóa"
            )

    def _load_templates_into_ui(
        self,
        selected_name: Optional[str] = None,
        preserve_saved_fields: bool = False,
    ) -> None:
        self.cmb_templates.blockSignals(True)
        self.cmb_templates.clear()
        for t in self.templates:
            raw_name = str(t.get("name") or "Mẫu").strip()
            display = f"🔒 {raw_name}" if is_default_template(t) else raw_name
            self.cmb_templates.addItem(display, raw_name)

        target_idx = 0
        if selected_name:
            want_low = selected_name.strip().lower()
            for i, t in enumerate(self.templates):
                if str(t.get("name") or "").strip().lower() == want_low:
                    target_idx = i
                    break

        if self.templates:
            self.cmb_templates.setCurrentIndex(target_idx)
        self.cmb_templates.blockSignals(False)

        if self.templates:
            self._on_template_selected(target_idx, preserve_saved_fields=preserve_saved_fields)
        else:
            self._sync_template_action_buttons()

    def _on_template_selected(self, idx: int, preserve_saved_fields: bool = False) -> None:
        if 0 <= idx < len(self.templates):
            t = self.templates[idx]
            self.txt_message.setPlainText(t.get("content", ""))
            if t.get("friend_greeting") and (
                not preserve_saved_fields or not self.txt_friend_greet.text().strip()
            ):
                self.txt_friend_greet.setText(t["friend_greeting"])
                self.txt_friend_greet.setCursorPosition(0)
            if "image_folder" in t and (
                not preserve_saved_fields or not self.txt_image_folder.text().strip()
            ):
                self.txt_image_folder.setText(str(t.get("image_folder") or "").strip())
                self._update_image_folder_info()
            self.settings.selected_template_name = str(t.get("name") or "").strip()
            self._sync_template_action_buttons()
            self._update_preview()
        else:
            self._sync_template_action_buttons()

    def _on_save_template(self) -> None:
        content = self.txt_message.toPlainText().strip()
        if not content:
            QMessageBox.warning(self, "Trống nội dung", "Vui lòng nhập nội dung tin nhắn trước khi lưu mẫu.")
            return
        name, ok = QInputDialog.getText(self, "Lưu mẫu tin nhắn mới", "Nhập tên mẫu mới:")
        if not ok:
            return
        clean_name = name.strip()
        if not clean_name:
            QMessageBox.warning(self, "Thiếu tên mẫu", "Vui lòng nhập tên cho mẫu tin nhắn mới.")
            return
        if is_default_template_name(clean_name):
            QMessageBox.warning(
                self,
                "Không thể ghi đè mẫu mặc định",
                "Không được phép đặt trùng tên hoặc cập nhật 3 mẫu mặc định ban đầu.\n"
                "Vui lòng đặt một tên khác cho mẫu mới của bạn.",
            )
            return

        # If a custom saved template with the same name already exists, offer updating it directly
        existing_idx = next(
            (
                i
                for i, t in enumerate(self.templates)
                if str(t.get("name") or "").strip().lower() == clean_name.lower()
            ),
            None,
        )
        friend_greet = self.txt_friend_greet.text().strip()
        img_folder = self.txt_image_folder.text().strip()

        if existing_idx is not None:
            existing_name = str(self.templates[existing_idx].get("name") or clean_name).strip()
            ans = QMessageBox.question(
                self,
                "Mẫu đã tồn tại",
                f"Mẫu '{existing_name}' đã có trong danh sách đã lưu.\n"
                "Bạn có muốn cập nhật nội dung mới vào mẫu này không?",
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
            try:
                self.templates, _ = self.store.update_template(
                    self.templates,
                    existing_idx,
                    content=content,
                    friend_greeting=friend_greet,
                    image_folder=img_folder,
                    new_name=existing_name,
                )
            except ValueError as exc:
                QMessageBox.warning(self, "Không thể cập nhật mẫu", str(exc))
                return
            self._load_templates_into_ui(selected_name=existing_name)
            self.store.save_settings(self._collect_settings_from_ui())
            self._append_log(f"✏ Đã cập nhật mẫu tin nhắn: {existing_name}")
            return

        try:
            self.templates, _ = self.store.add_template(
                self.templates,
                name=clean_name,
                content=content,
                friend_greeting=friend_greet,
                image_folder=img_folder,
            )
        except ValueError as exc:
            QMessageBox.warning(self, "Không thể lưu mẫu", str(exc))
            return

        self._load_templates_into_ui(selected_name=clean_name)
        self.store.save_settings(self._collect_settings_from_ui())
        self._append_log(f"💾 Đã lưu mẫu tin nhắn mới: {clean_name}")

    def _on_update_template(self) -> None:
        idx = self.cmb_templates.currentIndex()
        if not (0 <= idx < len(self.templates)):
            return
        cur = self.templates[idx]
        if is_default_template(cur):
            QMessageBox.warning(
                self,
                "Không thể cập nhật mẫu mặc định",
                "Không được phép cập nhật 3 mẫu mặc định ban đầu.\n"
                "Hãy bấm '💾 Lưu mẫu mới' nếu bạn muốn lưu nội dung chỉnh sửa thành mẫu riêng.",
            )
            return
        content = self.txt_message.toPlainText().strip()
        if not content:
            QMessageBox.warning(self, "Trống nội dung", "Vui lòng nhập nội dung tin nhắn trước khi cập nhật mẫu.")
            return

        cur_name = str(cur.get("name") or "").strip()
        new_name, ok = QInputDialog.getText(
            self,
            "Cập nhật mẫu đã lưu",
            f"Cập nhật mẫu '{cur_name}' (giữ nguyên hoặc đổi tên mới):",
            text=cur_name,
        )
        if not ok:
            return

        clean_new_name = new_name.strip()
        try:
            self.templates, _ = self.store.update_template(
                self.templates,
                idx,
                content=content,
                friend_greeting=self.txt_friend_greet.text().strip(),
                image_folder=self.txt_image_folder.text().strip(),
                new_name=clean_new_name,
            )
        except ValueError as exc:
            QMessageBox.warning(self, "Không thể cập nhật mẫu", str(exc))
            return

        self._load_templates_into_ui(selected_name=clean_new_name)
        self.store.save_settings(self._collect_settings_from_ui())
        if clean_new_name != cur_name:
            self._append_log(f"✏ Đã cập nhật & đổi tên mẫu '{cur_name}' -> '{clean_new_name}'")
        else:
            self._append_log(f"✏ Đã cập nhật mẫu tin nhắn: {clean_new_name}")

    def _on_delete_template(self) -> None:
        idx = self.cmb_templates.currentIndex()
        if not (0 <= idx < len(self.templates)):
            return
        cur = self.templates[idx]
        if is_default_template(cur):
            QMessageBox.warning(
                self,
                "Không thể xóa mẫu mặc định",
                "Không được phép xóa 3 mẫu mặc định ban đầu.",
            )
            return

        cur_name = str(cur.get("name") or "").strip()
        ans = QMessageBox.question(
            self,
            "Xác nhận xóa mẫu",
            f"Bạn có chắc muốn xóa mẫu '{cur_name}' không?\n"
            "(3 mẫu mặc định ban đầu luôn được giữ nguyên.)",
        )
        if ans != QMessageBox.StandardButton.Yes:
            return

        try:
            self.templates, deleted_name = self.store.delete_template(self.templates, idx)
        except ValueError as exc:
            QMessageBox.warning(self, "Không thể xóa mẫu", str(exc))
            return

        next_idx = min(idx, len(self.templates) - 1)
        next_name = str(self.templates[next_idx].get("name") or "").strip() if self.templates else ""
        self._load_templates_into_ui(selected_name=next_name)
        self.store.save_settings(self._collect_settings_from_ui())
        self._append_log(f"🗑 Đã xóa mẫu tin nhắn: {deleted_name}")

    def _insert_token(self, token: str) -> None:
        cursor = self.txt_message.textCursor()
        full_text = self.txt_message.toPlainText()
        start = min(cursor.selectionStart(), cursor.selectionEnd())
        end = max(cursor.selectionStart(), cursor.selectionEnd())

        prefix = ""
        suffix = ""
        if start > 0:
            prev_ch = full_text[start - 1]
            if not prev_ch.isspace() and prev_ch not in "([\"'/-":
                prefix = " "
        if end < len(full_text):
            next_ch = full_text[end]
            if next_ch.isalnum() or next_ch in "{[":
                suffix = " "

        cursor.insertText(f"{prefix}{token}{suffix}")
        self.txt_message.setFocus()

    def _update_interval_hint(self) -> None:
        secs = int(round(self.spn_interval_min.value() * 60))
        mins, rem = divmod(secs, 60)
        self.lbl_interval_sec.setText(f"(= {mins} phút {rem:02d} giây)")

    def _update_hourly_hint(self) -> None:
        enabled = self.chk_hourly_repeat.isChecked()
        quota = int(self.spn_hourly_quota.value())
        self.spn_hourly_quota.setEnabled(enabled)
        self.chk_wait_midnight.setEnabled(enabled)
        if enabled:
            self.lbl_hourly_hint.setText(
                f"VD: 08:00 chạy xong {quota} data lúc 08:35 -> tự nghỉ tới 09:00 chạy tiếp {quota} data "
                "(lặp 8h–9h–10h... tới khi Zalo giới hạn đến 00:00 ngày sau)."
            )
            self.lbl_hourly_hint.setStyleSheet("color:#1E3A8A; font-size:11px; background:transparent; border:none;")
        else:
            self.lbl_hourly_hint.setText("Đang tắt — bật để tự lặp theo từng khung giờ tròn của Zalo (8h, 9h, 10h...).")
            self.lbl_hourly_hint.setStyleSheet("color:#667085; font-size:11px; background:transparent; border:none;")

    # ------------------------------------------------------------------
    # Data Loading, Persistent Checkpoint Restore & Preview
    # ------------------------------------------------------------------
    def _restore_saved_session(self) -> None:
        customers, state, dup_count = self.store.load_active_dataset()
        if not customers:
            self._append_log("Sẵn sàng! Hãy nhập file Excel/CSV/TXT hoặc dán danh sách khách hàng để bắt đầu.")
            self._update_resume_banner()
            return
        self.customers = customers
        self.campaign_state = state
        self._dup_count = dup_count
        self._populate_customer_table()
        self._update_data_stats()
        self._update_resume_banner()
        self._update_preview()
        next_idx = state.next_index if state else 0
        src = (state.source_name if state and state.source_name else "dữ liệu đã lưu")
        if 0 < next_idx < len(customers):
            nxt = customers[next_idx]
            self.tbl_customers.selectRow(next_idx)
            self.tbl_customers.scrollToItem(self.tbl_customers.item(next_idx, 0))
            self._append_log(
                f"📌 Đã khôi phục '{src}' ({len(customers)} khách) — "
                f"Sẵn sàng chạy tiếp từ dòng #{next_idx + 1} ({nxt.full_name or 'Khách'} - {nxt.phone or nxt.raw_phone})."
            )
        elif next_idx >= len(customers):
            self._append_log(f"📌 Đã khôi phục '{src}' ({len(customers)} khách) — Đã chạy hết danh sách trước đó.")
        else:
            self._append_log(f"📌 Đã khôi phục '{src}' ({len(customers)} khách) — Sẵn sàng bắt đầu từ dòng #1.")

    def _update_data_stats(self) -> None:
        if not self.customers:
            self.lbl_data_stats.setText("Chưa có dữ liệu khách hàng. Hãy nhập file Excel/CSV hoặc dán danh sách.")
            return
        valid_cnt = sum(1 for c in self.customers if c.is_valid)
        invalid_cnt = len(self.customers) - valid_cnt
        unit_cnt = sum(1 for c in self.customers if (c.unit_code or "").strip())
        verified_cnt = sum(1 for c in self.customers if c.extra.get("zalo_verified"))
        src_prefix = ""
        if self.campaign_state and self.campaign_state.source_name:
            src_prefix = f"[{self.campaign_state.source_name}] "
        unit_part = f" | 🏠 Mã căn: {unit_cnt}" if unit_cnt > 0 else ""
        zalo_part = f" | 🟢 Có Zalo: {verified_cnt}" if verified_cnt > 0 else ""
        self.lbl_data_stats.setText(
            f"{src_prefix}Tổng: {len(self.customers)} khách | ✅ Hợp lệ VN: {valid_cnt} | "
            f"❌ Sai SĐT: {invalid_cnt} | Đã lọc trùng: {self._dup_count}{zalo_part}{unit_part}"
        )
        if self.campaign_state and self.campaign_state.source_path:
            self.lbl_data_stats.setToolTip(self.campaign_state.source_path)
        else:
            self.lbl_data_stats.setToolTip("")

    def _update_resume_banner(self) -> None:
        total = len(self.customers)
        if total == 0:
            self.lbl_resume_status.setText("📌 Vị trí chạy: Chưa nạp data")
            self.btn_reset_cursor.setEnabled(False)
            self.btn_start.setText("▶ BẮT ĐẦU GỬI")
            return
        next_idx = self.campaign_state.next_index if self.campaign_state else 0
        next_idx = min(max(0, next_idx), total)
        self.btn_reset_cursor.setEnabled(next_idx > 0 and not (self.worker and self.worker.isRunning()))
        if next_idx == 0:
            first = self.customers[0]
            self.lbl_resume_status.setText(
                f"📌 Sẵn sàng chạy liên tục từ dòng #1/{total} ({first.full_name or 'Khách'} - {first.phone or first.raw_phone})"
            )
            self.btn_start.setText("▶ BẮT ĐẦU GỬI")
        elif next_idx < total:
            nxt = self.customers[next_idx]
            self.lbl_resume_status.setText(
                f"📌 Đã lưu vị trí: {next_idx}/{total} — Tiếp theo: Dòng #{next_idx + 1} "
                f"({nxt.full_name or 'Khách'} - {nxt.phone or nxt.raw_phone})"
            )
            self.btn_start.setText(f"▶ TIẾP TỤC TỪ #{next_idx + 1}")
        else:
            self.lbl_resume_status.setText(f"✅ Đã chạy hết {total}/{total} dòng data (bấm 'Từ #1' để chạy lại).")
            self.btn_start.setText("▶ BẮT ĐẦU GỬI")

    def _set_customers(
        self,
        records: List[CustomerRecord],
        dup_count: int = 0,
        source_name: str = "",
        source_path: str = "",
        persist: bool = True,
        preserve_if_same: bool = True,
    ) -> None:
        self.customers = records
        self._dup_count = dup_count
        if persist:
            if records:
                self.campaign_state = self.store.save_active_dataset(
                    records,
                    source_name=source_name,
                    source_path=source_path,
                    dup_count=dup_count,
                    preserve_if_same=preserve_if_same,
                )
            else:
                self.store.clear_active_dataset()
                self.campaign_state = None
        self._populate_customer_table()
        self._update_data_stats()
        self._update_resume_banner()
        if self.campaign_state and 0 < self.campaign_state.next_index < len(self.customers):
            idx = self.campaign_state.next_index
            self.tbl_customers.selectRow(idx)
            self.tbl_customers.scrollToItem(self.tbl_customers.item(idx, 0))
        self._update_preview()

    def _populate_customer_table(self) -> None:
        alias_fmt = ensure_phone_in_alias_template(self.cmb_alias_fmt.currentText())
        row_statuses = self.campaign_state.row_statuses if self.campaign_state else {}
        next_idx = self.campaign_state.next_index if self.campaign_state else 0
        history = self.store.load_history()

        self.tbl_customers.setUpdatesEnabled(False)
        try:
            self.tbl_customers.setRowCount(len(self.customers))
            for i, c in enumerate(self.customers):
                alias_val = c.format_alias(alias_fmt) if c.is_valid else "-"
                saved_st = row_statuses.get(str(i))
                if saved_st and saved_st.get("msg_status"):
                    status_val = saved_st["msg_status"]
                elif not c.is_valid:
                    status_val = f"Lỗi: {c.parse_note}"
                elif c.phone and "thành công" in str(history.get(c.phone, {}).get("status", "")).lower():
                    status_val = "Đã gửi (Bỏ qua trùng)"
                elif i < next_idx:
                    status_val = "Đã qua"
                elif i == next_idx and next_idx > 0:
                    status_val = "⏭ Chờ chạy tiếp"
                elif c.extra.get("zalo_verified"):
                    status_val = "✅ Có Zalo"
                else:
                    status_val = "Hợp lệ"

                vals = [
                    str(i + 1),
                    c.full_name or "(Chưa có tên)",
                    format_gender_display(getattr(c, "gender", ""), c.salutation),
                    c.phone or c.raw_phone,
                    c.unit_code or "-",
                    c.carrier or "-",
                    alias_val,
                    status_val,
                ]
                st_low = status_val.lower()
                for col, text in enumerate(vals):
                    item = QTableWidgetItem(text)
                    if not c.is_valid:
                        item.setBackground(QColor("#FEF3F2"))
                        item.setForeground(QColor("#B42318"))
                    elif "thành công" in st_low or "đã gửi" in st_low or ("có zalo" in st_low and "không có zalo" not in st_low):
                        item.setBackground(QColor("#ECFDF3"))
                        item.setForeground(QColor("#027A48"))
                    elif "không có zalo" in st_low:
                        item.setBackground(QColor("#FEF3F2"))
                        item.setForeground(QColor("#B42318"))
                    elif "bỏ qua" in st_low or "chưa đăng ký" in st_low or "thất bại" in st_low:
                        item.setBackground(QColor("#FFFAEB"))
                        item.setForeground(QColor("#B54708"))
                    elif i == next_idx and next_idx > 0:
                        item.setBackground(QColor("#EFF6FF"))
                        item.setForeground(QColor("#0054D1"))
                    self.tbl_customers.setItem(i, col, item)
        finally:
            self.tbl_customers.setUpdatesEnabled(True)

    def _append_alias_token(self, token: str) -> None:
        """Append alias token ({ten_zalo}, {sdt}, {ma_can}) in the exact order clicked by the user."""
        cur = self.cmb_alias_fmt.currentText().strip()
        if token in cur:
            self._update_preview()
            return
        if token == "{ten_zalo}" and "{ho_ten}" in cur:
            new_val = cur.replace("{ho_ten}", "{ten_zalo}")
        elif not cur:
            new_val = token
        else:
            cleaned = cur.rstrip(" -|/")
            new_val = f"{cleaned} - {token}"
        self.cmb_alias_fmt.setCurrentText(new_val)

    def _on_clear_alias_template(self) -> None:
        """Clear the alias format box so user can click + Tên Zalo / + SĐT / + Mã căn in any desired order."""
        self.cmb_alias_fmt.setCurrentText("")
        self.cmb_alias_fmt.setFocus()

    def _refresh_customer_table_aliases(self) -> None:
        raw_fmt = self.cmb_alias_fmt.currentText().strip()
        alias_fmt = ensure_phone_in_alias_template(raw_fmt) if raw_fmt else "{ten_zalo} - {sdt} - {ma_can}"
        self.tbl_customers.setUpdatesEnabled(False)
        try:
            for i, c in enumerate(self.customers):
                if c.is_valid and self.tbl_customers.item(i, 6):
                    self.tbl_customers.item(i, 6).setText(c.format_alias(alias_fmt))
        finally:
            self.tbl_customers.setUpdatesEnabled(True)
        self._update_preview()

    def _update_preview(self) -> None:
        row = self.tbl_customers.currentRow()
        if 0 <= row < len(self.customers):
            sample = self.customers[row]
        elif self.customers:
            next_idx = self.campaign_state.next_index if self.campaign_state else 0
            sample = self.customers[next_idx] if 0 <= next_idx < len(self.customers) else self.customers[0]
        else:
            sample = CustomerRecord(
                raw_name="Nguyễn Văn An",
                raw_phone="0912345678",
                phone="0912345678",
                full_name="Nguyễn Văn An",
                first_name="An",
                salutation="Anh",
                carrier="VinaPhone",
                unit_code="S1.02-1205",
                note="Khách VIP",
            )
        msg = render_message(self.txt_message.toPlainText(), sample, use_spintax=True)
        raw_alias_fmt = self.cmb_alias_fmt.currentText().strip()
        effective_alias_fmt = ensure_phone_in_alias_template(raw_alias_fmt)
        alias_preview = sample.format_alias(effective_alias_fmt)
        auto_zalo_hint = (
            " (ưu tiên Tên Zalo thật khi gửi)"
            if ("{ten_zalo}" in effective_alias_fmt or not sample.full_name.strip())
            else ""
        )
        unit_hint = f" | Mã căn: {sample.unit_code}" if (sample.unit_code or "").strip() else ""
        self.txt_preview.setPlainText(f"[Bắt buộc lưu tên + SĐT: {alias_preview}{auto_zalo_hint}{unit_hint}]\n{msg}")

        if hasattr(self, "lbl_alias_preview"):
            if not raw_alias_fmt:
                self.lbl_alias_preview.setText("👆 Bấm lần lượt + Tên Zalo, + SĐT, + Mã căn theo thứ tự bạn muốn lưu")
                self.lbl_alias_preview.setStyleSheet("color:#B54708; font-size:11px; font-weight:600; padding-left:2px; background:transparent;")
            else:
                step_preview = sample.format_alias(raw_alias_fmt)
                self.lbl_alias_preview.setText(f"👁 Mẫu lưu: {step_preview}")
                self.lbl_alias_preview.setStyleSheet("color:#027A48; font-size:11px; font-weight:600; padding-left:2px; background:transparent;")

    def _is_task_running(self) -> bool:
        return bool(
            (self.worker and self.worker.isRunning())
            or (self.exist_scan_thread and self.exist_scan_thread.isRunning())
            or (self.import_thread and self.import_thread.isRunning())
        )

    def _set_data_controls_enabled(self, enabled: bool) -> None:
        for btn in (
            self.btn_import,
            self.btn_paste,
            self.btn_clean,
            self.btn_clear,
            self.btn_sample,
            self.btn_check_zalo,
            self.btn_calibrate,
            self.btn_scan_labels,
            self.btn_clr_hist,
            self.btn_send_report_now,
        ):
            btn.setEnabled(enabled)

    def _guard_if_running(self, action_label: str) -> bool:
        if self._is_task_running():
            QMessageBox.warning(
                self,
                "Đang chạy tiến trình",
                f"Vui lòng bấm 'Dừng' tiến trình hiện tại trước khi {action_label}.",
            )
            return True
        return False

    def _default_import_directory(self) -> str:
        saved_dir = (self.settings.last_import_dir or "").strip()
        if saved_dir:
            try:
                if Path(saved_dir).is_dir():
                    return saved_dir
            except OSError:
                pass
        desktop = Path.home() / "Desktop"
        try:
            if desktop.is_dir():
                return str(desktop)
        except OSError:
            pass
        return str(self.data_dir)

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            raw_paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
            expanded, _ = expand_input_data_paths(raw_paths)
            if expanded:
                event.acceptProposedAction()
                return
        event.ignore()

    def dropEvent(self, event) -> None:
        if not event.mimeData().hasUrls():
            event.ignore()
            return
        raw_paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        if not raw_paths:
            event.ignore()
            return
        event.acceptProposedAction()
        if self._guard_if_running("nhập danh sách khách hàng mới"):
            return
        self._import_customer_paths(raw_paths)

    def _on_import_file(self) -> None:
        if self._guard_if_running("nhập danh sách khách hàng mới"):
            return
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Chọn 1 hoặc kéo chuột quét chọn NHIỀU file Data Khách Hàng",
            self._default_import_directory(),
            "Dữ liệu khách hàng (*.xlsx *.xlsm *.xls *.csv *.tsv *.txt);;File Excel (*.xlsx *.xlsm *.xls);;CSV / TXT (*.csv *.tsv *.txt);;Tất cả (*.*)",
        )
        if not paths:
            return
        self._import_customer_paths(paths)

    def _ask_append_or_replace_mode(self, file_count: int) -> Optional[bool]:
        """When customers are already loaded, let user choose Append (preserve checkpoint!) vs Replace vs Cancel."""
        if not self.customers:
            return False
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("Gộp thêm hay thay thế danh sách?")
        box.setText(
            f"Bạn đang có sẵn {len(self.customers)} khách hàng trong danh sách.\n"
            f"Bạn muốn xử lý {file_count} file vừa chọn như thế nào?"
        )
        btn_append = box.addButton("➕ Gộp thêm (giữ tiến độ cũ)", QMessageBox.ButtonRole.AcceptRole)
        btn_replace = box.addButton("🔄 Thay thế danh sách mới", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("Hủy", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(btn_append)
        box.exec()
        clicked = box.clickedButton()
        if clicked is btn_append:
            return True
        if clicked is btn_replace:
            return False
        return None

    def _import_customer_paths(
        self,
        raw_paths: List[str] | List[Path],
        append_mode: Optional[bool] = None,
        synchronous: bool = False,
    ) -> None:
        expanded, skipped_locks = expand_input_data_paths(raw_paths)
        if not expanded:
            QMessageBox.warning(
                self,
                "Không có file hợp lệ",
                "Không tìm thấy file Excel (.xlsx, .xls), CSV hoặc TXT hợp lệ nào trong các mục bạn chọn.\n"
                + (f"(Đã bỏ qua {len(skipped_locks)} file tạm đang mở của Excel.)" if skipped_locks else ""),
            )
            return

        # Remember last picked directory for convenience next time
        try:
            parent_dir = str(expanded[0].parent)
            if parent_dir and parent_dir != self.settings.last_import_dir:
                self.settings.last_import_dir = parent_dir
                self.store.save_settings(self._collect_settings_from_ui())
        except Exception:
            pass

        if append_mode is None:
            append_mode = self._ask_append_or_replace_mode(len(expanded))
            if append_mode is None:
                return

        if synchronous or len(expanded) == 1:
            try:
                res = load_customer_files(
                    expanded,
                    default_salutation=self.settings.default_salutation,
                    deduplicate=True,
                )
                if skipped_locks:
                    res.skipped_lock_files.extend(skipped_locks)
                self._apply_multi_file_import_result(res, append_mode=bool(append_mode))
            except Exception as exc:
                QMessageBox.critical(self, "Lỗi đọc file", str(exc))
            return

        # Async non-blocking multi-file import with live progress dialog for >= 2 files!
        self._pending_import_append = bool(append_mode)
        self._set_data_controls_enabled(False)
        self.btn_start.setEnabled(False)
        self.btn_scan_zalo_data.setEnabled(False)
        dlg = QProgressDialog(
            f"Đang đọc & chuẩn hóa dữ liệu Việt Nam (0/{len(expanded)} file)...",
            "Hủy",
            0,
            len(expanded),
            self,
        )
        dlg.setWindowTitle("Đang nhập nhiều file dữ liệu")
        dlg.setWindowModality(Qt.WindowModality.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.setMinimumWidth(420)
        dlg.setValue(0)
        self._import_progress_dlg = dlg

        th = FileImportThread(expanded, default_salutation=self.settings.default_salutation)
        self.import_thread = th
        dlg.canceled.connect(th.cancel)
        th.progress_signal.connect(self._on_import_progress)
        th.finished_signal.connect(lambda result, err: self._on_import_finished(result, err, skipped_locks))
        th.start()

    def _on_import_progress(self, cur: int, total: int, fname: str) -> None:
        if self._import_progress_dlg is not None:
            self._import_progress_dlg.setMaximum(max(1, total))
            self._import_progress_dlg.setValue(max(0, cur - 1))
            self._import_progress_dlg.setLabelText(f"Đang đọc & chuẩn hóa file {cur}/{total}:\n{fname}")

    def _on_import_finished(self, result: Optional[MultiFileLoadResult], err: str, extra_locks: List[str]) -> None:
        if self._import_progress_dlg is not None:
            try:
                self._import_progress_dlg.close()
            except Exception:
                pass
            self._import_progress_dlg = None
        self.import_thread = None
        self._set_data_controls_enabled(True)
        self.btn_start.setEnabled(True)
        self.btn_scan_zalo_data.setEnabled(True)
        if err or result is None:
            QMessageBox.critical(self, "Lỗi đọc file", err or "Không đọc được các file đã chọn.")
            return
        if extra_locks:
            result.skipped_lock_files.extend(extra_locks)
        self._apply_multi_file_import_result(result, append_mode=self._pending_import_append)

    def _apply_multi_file_import_result(self, res: MultiFileLoadResult, append_mode: bool = False) -> None:
        if not res.records:
            err_lines = [f"- {fn}: {msg}" for fn, msg in res.failed_files[:8]]
            empty_lines = [f"- {fn} (không có dữ liệu)" for fn in res.empty_files[:8]]
            detail = "\n".join(err_lines + empty_lines)
            QMessageBox.warning(
                self,
                "Không có dữ liệu khách hàng",
                "Không đọc được dòng khách hàng nào từ các file đã chọn.\n"
                "Danh sách hiện tại của bạn vẫn được giữ nguyên."
                + (f"\n\nChi tiết:\n{detail}" if detail else ""),
            )
            return

        new_valid = sum(1 for r in res.records if r.is_valid)
        new_invalid = len(res.records) - new_valid
        full_paths_tip = "\n".join(res.source_paths)

        if append_mode and self.customers:
            old_next = self.campaign_state.next_index if self.campaign_state else 0
            old_statuses = dict(self.campaign_state.row_statuses) if self.campaign_state else {}
            old_src = (self.campaign_state.source_name if self.campaign_state else "").strip()
            old_path = (self.campaign_state.source_path if self.campaign_state else "").strip()

            merged, added_cnt, cross_dups = merge_customer_lists(self.customers, res.records, deduplicate=True)
            total_dups = self._dup_count + res.total_duplicates + cross_dups
            combined_src = f"{old_src} + {res.source_label}" if old_src else res.source_label
            if len(combined_src) > 64:
                combined_src = combined_src[:61].rstrip(" +,") + "..."
            combined_path = f"{old_path}\n{full_paths_tip}".strip() if old_path else full_paths_tip

            self._set_customers(
                merged,
                total_dups,
                source_name=combined_src,
                source_path=combined_path,
                preserve_if_same=False,
            )
            if self.campaign_state is not None and (old_next > 0 or old_statuses):
                self.campaign_state.next_index = min(old_next, len(self.customers))
                self.campaign_state.row_statuses = old_statuses
                self.store.save_checkpoint(self.campaign_state)
                self._populate_customer_table()
                self._update_resume_banner()
                if 0 < self.campaign_state.next_index < len(self.customers):
                    idx = self.campaign_state.next_index
                    self.tbl_customers.selectRow(idx)
                    self.tbl_customers.scrollToItem(self.tbl_customers.item(idx, 0))

            self._append_log(
                f"➕ Đã gộp thêm {len(res.loaded_files)} file ({res.source_label}): "
                f"+{added_cnt} khách mới (Hợp lệ file mới: {new_valid} | Sai SĐT: {new_invalid} | "
                f"Trùng lọc bỏ: {res.total_duplicates + cross_dups}) -> Tổng danh sách: {len(self.customers)} khách."
            )
        else:
            self._set_customers(
                res.records,
                res.total_duplicates,
                source_name=res.source_label,
                source_path=full_paths_tip,
                preserve_if_same=True,
            )
            resume_msg = ""
            if self.campaign_state and self.campaign_state.next_index > 0:
                resume_msg = f" -> Khôi phục vị trí chạy tiếp tại dòng #{self.campaign_state.next_index + 1}!"
            self._append_log(
                f"📂 Đã nhập {len(res.loaded_files)} file ({res.source_label}): {len(res.records)} khách "
                f"(Hợp lệ VN: {new_valid} | SĐT sai/nước ngoài: {new_invalid} | Lọc trùng: {res.total_duplicates}).{resume_msg}"
            )

        # Report per-file breakdown when multiple files were loaded
        if len(res.loaded_files) > 1:
            parts = [f"{fn} ({v}/{t} hợp lệ)" for fn, t, v in res.loaded_files[:12]]
            more = f" ... (+{len(res.loaded_files) - 12} file khác)" if len(res.loaded_files) > 12 else ""
            self._append_log("  -> Chi tiết từng file: " + ", ".join(parts) + more)

        if res.failed_files or res.empty_files:
            notes = [f"❌ {fn}: {msg}" for fn, msg in res.failed_files] + [f"⚠️ {fn}: không có dữ liệu" for fn in res.empty_files]
            self._append_log("  -> Lưu ý file chưa nạp được: " + " | ".join(notes[:6]))
            QMessageBox.warning(
                self,
                "Một số file chưa đọc được",
                f"Đã nạp thành công {len(res.loaded_files)} file ({len(res.records)} khách).\n"
                "Các file sau bị lỗi hoặc trống dữ liệu (đã tự bỏ qua):\n\n"
                + "\n".join(notes[:12]),
            )

    def _on_paste_data(self) -> None:
        if self._guard_if_running("dán danh sách khách hàng mới"):
            return
        dlg = PasteDataDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            txt = dlg.editor.toPlainText()
            records, dups = parse_pasted_text(txt, default_salutation=self.settings.default_salutation)
            if not records:
                QMessageBox.warning(
                    self,
                    "Chưa có dữ liệu dán",
                    "Không thấy dòng khách hàng nào trong ô dán nhanh.\nDanh sách hiện tại vẫn được giữ nguyên.",
                )
                return
            self._set_customers(records, dups, source_name="Dữ liệu dán nhanh", preserve_if_same=True)
            self._append_log(f"Đã phân tích dữ liệu dán: {len(records)} khách (lọc trùng {dups}).")

    def _on_load_sample(self) -> None:
        if self._guard_if_running("nạp Data mẫu"):
            return
        sample_path = self.data_dir / "mau_data_khach_hang.xlsx"
        if not sample_path.exists():
            QMessageBox.information(
                self,
                "Bản sạch chưa có Data mẫu",
                "Đây là bản sạch không kèm danh sách khách hàng.\n"
                "Hãy bấm '📂 Nhập nhiều Excel / CSV' hoặc '📋 Dán nhanh Data' để nạp danh sách khách hàng của bạn.",
            )
            return
        try:
            records, dups = load_customer_file(sample_path, default_salutation=self.settings.default_salutation)
        except Exception as exc:
            QMessageBox.critical(self, "Lỗi đọc file Data mẫu", str(exc))
            return
        self._set_customers(
            records,
            dups,
            source_name=sample_path.name,
            source_path=str(sample_path),
            preserve_if_same=True,
        )
        resume_msg = ""
        if self.campaign_state and self.campaign_state.next_index > 0:
            resume_msg = f" (tiếp tục từ dòng #{self.campaign_state.next_index + 1})"
        self._append_log(f"Đã nạp dữ liệu '{sample_path.name}': {len(records)} khách (lọc trùng {dups}){resume_msg}.")

    def _on_remove_invalid(self) -> None:
        if self._guard_if_running("lọc bỏ SĐT sai"):
            return
        if not self.customers:
            return
        valid_pairs = [(i, c) for i, c in enumerate(self.customers) if c.is_valid]
        removed = len(self.customers) - len(valid_pairs)
        if removed == 0:
            self._append_log("Danh sách hiện không có SĐT sai chuẩn nào (giữ nguyên vị trí chạy).")
            return
        old_next = self.campaign_state.next_index if self.campaign_state else 0
        old_statuses = dict(self.campaign_state.row_statuses) if self.campaign_state else {}
        src_name = self.campaign_state.source_name if self.campaign_state else ""
        src_path = self.campaign_state.source_path if self.campaign_state else ""
        new_next = sum(1 for orig_i, _ in valid_pairs if orig_i < old_next)
        new_statuses = {
            str(new_i): old_statuses[str(orig_i)]
            for new_i, (orig_i, _) in enumerate(valid_pairs)
            if str(orig_i) in old_statuses
        }
        valid = [c for _, c in valid_pairs]
        self._set_customers(valid, self._dup_count, source_name=src_name, source_path=src_path, preserve_if_same=False)
        if self.campaign_state is not None and (0 < new_next <= len(self.customers) or new_statuses):
            self.campaign_state.next_index = min(new_next, len(self.customers))
            self.campaign_state.row_statuses = new_statuses
            self.store.save_checkpoint(self.campaign_state)
            self._populate_customer_table()
            self._update_resume_banner()
            if 0 < new_next < len(self.customers):
                self.tbl_customers.selectRow(new_next)
                self.tbl_customers.scrollToItem(self.tbl_customers.item(new_next, 0))
        self._append_log(f"Đã xóa {removed} dòng sai SĐT (giữ nguyên tiến độ chạy).")

    def _on_clear_customers(self) -> None:
        if self._guard_if_running("xóa danh sách khách hàng"):
            return
        if not self.customers:
            return
        ans = QMessageBox.question(
            self,
            "Xác nhận xóa danh sách",
            f"Bạn có chắc muốn xóa toàn bộ {len(self.customers)} khách hàng đang nạp khỏi danh sách không?\n"
            "(Lịch sử SĐT đã gửi và danh sách Chặn người lạ vẫn được giữ nguyên.)",
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self._set_customers([], 0)
        self.progress_bar.setMaximum(100)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("%p%")
        self._append_log("🗑 Đã xóa danh sách khách hàng đang nạp.")

    def _on_reset_checkpoint(self) -> None:
        if self._guard_if_running("đặt lại vị trí chạy"):
            return
        if not self.customers or not self.campaign_state:
            return
        ans = QMessageBox.question(
            self,
            "Đặt lại vị trí chạy",
            "Bạn muốn đặt lại vị trí chạy về dòng #1 của danh sách hiện tại?\n"
            "(Các số điện thoại đã gửi thành công trong lịch sử vẫn tự động bỏ qua không gửi trùng.)",
        )
        if ans == QMessageBox.StandardButton.Yes:
            self.store.reset_checkpoint(self.campaign_state)
            self._populate_customer_table()
            self._update_resume_banner()
            self._append_log("Đã đặt lại vị trí chạy về dòng #1 (giữ nguyên lịch sử chống gửi trùng).")

    def _on_pick_image_folder(self) -> None:
        start_dir = self.txt_image_folder.text().strip() or str(self.base_dir)
        folder = QFileDialog.getExistingDirectory(self, "Chọn thư mục chứa ảnh gửi kèm", start_dir)
        if folder:
            self.txt_image_folder.setText(folder)
            self._update_image_folder_info()

    def _on_clear_image_folder(self) -> None:
        self.txt_image_folder.clear()
        self._update_image_folder_info()

    def _update_image_folder_info(self) -> None:
        folder = self.txt_image_folder.text().strip()
        self.txt_image_folder.setToolTip(folder)
        if not folder:
            self.lbl_image_info.setText("📷 Chưa chọn thư mục ảnh (tùy chọn, tối đa 6 ảnh/khách).")
            self.lbl_image_info.setStyleSheet("color:#667085; font-size:11px; background:transparent;")
            return
        p = Path(folder)
        try:
            exists = p.exists()
        except OSError:
            self.lbl_image_info.setText("⚠️ Không thể truy cập thư mục ảnh (hãy chọn lại thư mục).")
            self.lbl_image_info.setStyleSheet("color:#B42318; font-size:11px; background:transparent;")
            return
        if not exists:
            self.lbl_image_info.setText("⚠️ Thư mục ảnh không tồn tại.")
            self.lbl_image_info.setStyleSheet("color:#B42318; font-size:11px; background:transparent;")
            return
        imgs = list_images_in_folder(p)
        cnt = len(imgs)
        if cnt == 0:
            self.lbl_image_info.setText("⚠️ Thư mục chưa có file ảnh (.jpg, .png, .webp, .bmp).")
            self.lbl_image_info.setStyleSheet("color:#B54708; font-size:11px; background:transparent;")
        elif cnt <= MAX_IMAGES_PER_MESSAGE:
            self.lbl_image_info.setText(f"📷 Thư mục có {cnt} ảnh -> sẽ gửi cả {cnt} ảnh cho mỗi khách.")
            self.lbl_image_info.setStyleSheet("color:#027A48; font-size:11px; background:transparent;")
        else:
            self.lbl_image_info.setText(
                f"📷 Thư mục có {cnt} ảnh -> tự động chọn ngẫu nhiên {MAX_IMAGES_PER_MESSAGE} ảnh/khách."
            )
            self.lbl_image_info.setStyleSheet("color:#027A48; font-size:11px; background:transparent;")

    # ------------------------------------------------------------------
    # Zalo Diagnostics & Label Scanning
    # ------------------------------------------------------------------
    def _on_test_zalo_connection(self) -> None:
        if self._guard_if_running("kiểm tra kết nối Zalo"):
            return
        if self.scan_thread and self.scan_thread.isRunning():
            return
        self.lbl_zalo_badge.setText("⏳ Đang kiểm tra Zalo...")
        self._collect_settings_from_ui()
        self.scan_thread = ZaloScanThread(
            "conn",
            self.settings.zalo_exe_path,
            self.settings.calibration,
            background_mode=self.settings.background_mode,
        )
        self.scan_thread.result_signal.connect(self._on_conn_test_done)
        self.scan_thread.start()

    def _on_conn_test_done(self, info, err: str) -> None:
        if err or not info:
            self.lbl_zalo_badge.setText("❌ Chưa kết nối được Zalo")
            self.lbl_zalo_badge.setStyleSheet(
                "background:#FEF3F2; color:#B42318; border-radius:12px; padding:4px 10px; font-weight:600; border:none;"
            )
            QMessageBox.warning(self, "Kết nối Zalo", f"Không kết nối được Zalo PC:\n{err}")
            return
        sz = info.get("size")
        mode_tag = "Khung nhỏ" if info.get("compact_mode") else "Toàn khung"
        sz_txt = f" {sz[0]}x{sz[1]} ({mode_tag})" if sz else ""
        self.lbl_zalo_badge.setText(f"🟢 Zalo OK ({mode_tag})")
        self.lbl_zalo_badge.setStyleSheet(
            "background:#ECFDF3; color:#027A48; border-radius:12px; padding:4px 10px; font-weight:600; border:none;"
        )
        self._append_log(
            f"Kết nối Zalo.exe OK: HWND={hex(info['hwnd'])},{sz_txt}, DPI={info['dpi_scale']}x, UIA={info['uia_nodes']} nodes."
        )

    def _update_label_note(self, labels: List[str], from_scan: bool = False) -> None:
        if not labels:
            self.lbl_label_note.setText("Chưa có thẻ Phân loại — bấm 'Quét từ Zalo' hoặc gõ tay đúng tên thẻ trên Zalo.")
            self.lbl_label_note.setToolTip("")
            return
        prefix = "📋 Phân loại từ Zalo" if from_scan else "📋 Phân loại gợi ý"
        joined = ", ".join(labels)
        self.lbl_label_note.setText(f"{prefix} ({len(labels)}): {joined} (có thể gõ tay nếu chưa thấy)")
        self.lbl_label_note.setToolTip("\n".join(labels))

    def _on_scan_zalo_labels(self) -> None:
        if self._guard_if_running("quét danh sách Phân loại từ Zalo"):
            return
        if self.scan_thread and self.scan_thread.isRunning():
            return
        self._collect_settings_from_ui()
        self.btn_scan_labels.setEnabled(False)
        self.btn_scan_labels.setText("⏳ Đang quét...")
        self.lbl_label_note.setText("⏳ Đang kết nối App Zalo trên máy và quét tất cả thẻ Phân loại...")
        self._append_log("Đang quét danh sách 'Phân loại' hiện có từ ứng dụng Zalo PC...")
        self.scan_thread = ZaloScanThread(
            "labels",
            self.settings.zalo_exe_path,
            self.settings.calibration,
            background_mode=self.settings.background_mode,
        )
        self.scan_thread.result_signal.connect(self._on_scan_labels_done)
        self.scan_thread.start()

    def _on_scan_labels_done(self, labels, err: str) -> None:
        self.btn_scan_labels.setEnabled(True)
        self.btn_scan_labels.setText("🔄 Quét từ Zalo")
        if err or labels is None:
            self.lbl_label_note.setText(f"❌ Lỗi quét Phân loại: {err}")
            QMessageBox.warning(self, "Quét Phân loại", f"Không quét được Phân loại từ Zalo:\n{err}")
            return
        if not labels:
            self.lbl_label_note.setText("⚠️ Không thấy thẻ Phân loại nào trong tài khoản Zalo.")
            QMessageBox.information(
                self, "Quét Phân loại", "Không thấy thẻ Phân loại nào trên Zalo (bạn có thể gõ tay tên thẻ hoặc tạo mới trên Zalo)."
            )
            return
        current = self.cmb_zalo_label.currentText().strip()
        self.cached_labels = labels
        self.store.save_cached_labels(labels)
        self.cmb_zalo_label.clear()
        self.cmb_zalo_label.addItems(labels)
        if current in labels:
            self.cmb_zalo_label.setCurrentText(current)
        else:
            self.cmb_zalo_label.setCurrentIndex(0)
        self._update_label_note(labels, from_scan=True)
        self.settings.label_name = self.cmb_zalo_label.currentText().strip()
        self.store.save_settings(self.settings)
        self._append_log(f"Đã quét {len(labels)} thẻ Phân loại từ Zalo: {', '.join(labels)}")

    def _on_open_calibration(self) -> None:
        if self._guard_if_running("hiệu chỉnh giao diện Zalo"):
            return
        self._collect_settings_from_ui()
        dlg = CalibrationDialog(self.settings.zalo_exe_path, self.settings.calibration, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.settings.calibration = dlg.calibration
            self.store.save_settings(self.settings)
            self._append_log("Đã lưu cấu hình hiệu chỉnh tọa độ UI Zalo.")

    def _on_open_update(self) -> None:
        if (self.worker and self.worker.isRunning()) or (self.exist_scan_thread and self.exist_scan_thread.isRunning()):
            QMessageBox.warning(
                self,
                "Đang chạy tiến trình",
                "Vui lòng bấm 'Dừng' tiến trình hiện tại trước khi kiểm tra hoặc cập nhật Tool.",
            )
            return
        self._collect_settings_from_ui()
        dlg = UpdateDialog(
            base_dir=self.base_dir,
            settings=self.settings,
            store=self.store,
            is_owner=self._is_owner_master,
            parent=self,
        )
        dlg.exec()
        self.app_version = read_local_manifest(self.base_dir).version
        self.btn_update.setText(f"⬆ Cập nhật v{self.app_version}")
        self.setWindowTitle(f"TOOL ZALO CÁ NHÂN v{self.app_version} — Gửi Tin, Phân Loại & Kết Bạn Tự Động")
        if dlg.version_changed:
            self._append_log(f"🔄 Phiên bản hiện tại đã được cập nhật: v{self.app_version}")
        if dlg.restart_requested:
            self.store.save_settings(self._collect_settings_from_ui())
            try:
                py_exe = Path(sys.executable)
                pyw_exe = py_exe.with_name("pythonw.exe")
                launch_exe = str(pyw_exe if pyw_exe.is_file() else py_exe)
                subprocess.Popen(
                    [launch_exe, str(self.base_dir / "main.py")],
                    cwd=str(self.base_dir),
                    close_fds=True,
                )
            except Exception as exc:
                self._append_log(f"⚠️ Không tự mở lại được Tool ({exc}) — hãy mở lại thủ công.")
            QApplication.quit()

    def _on_clear_history(self) -> None:
        if self._guard_if_running("xóa lịch sử đã gửi"):
            return
        if QMessageBox.question(
            self, "Xóa lịch sử đã gửi", "Bạn có chắc muốn xóa lịch sử SĐT đã gửi để gửi lại từ đầu?"
        ) == QMessageBox.StandardButton.Yes:
            self.store.clear_history()
            self._populate_customer_table()
            self._append_log("Đã xóa lịch sử SĐT đã gửi.")

    # ------------------------------------------------------------------
    # Auto Report to Zalo 'My Documents' & High-Speed Zalo Data Existence Scanner
    # ------------------------------------------------------------------
    def _update_auto_report_capsule_style(self, enabled: bool) -> None:
        if enabled:
            self.report_capsule.setStyleSheet(
                "QFrame { background-color: #ECFDF3; border: 1px solid #A6F4C5; border-radius: 12px; }"
            )
            self.chk_auto_report_my_docs.setStyleSheet(
                "font-weight: 700; font-size: 11px; color: #027A48; background: transparent; border: none;"
            )
        else:
            self.report_capsule.setStyleSheet(
                "QFrame { background-color: #F2F4F7; border: 1px solid #D0D5DD; border-radius: 12px; }"
            )
            self.chk_auto_report_my_docs.setStyleSheet(
                "font-weight: 600; font-size: 11px; color: #667085; background: transparent; border: none;"
            )

    def _on_auto_report_toggled(self, checked: bool) -> None:
        self._update_auto_report_capsule_style(checked)
        self.settings.auto_report_my_documents = bool(checked)
        self.store.save_settings(self.settings)
        state_txt = "BẬT (tự động báo cáo khi xong hoặc khi chạm giới hạn 00:00)" if checked else "TẮT"
        self._append_log(f"📨 Báo cáo vào 'My Documents' trên Zalo: {state_txt}.")

    def _on_send_my_docs_report_now(self) -> None:
        if (
            (self.worker and self.worker.isRunning())
            or (self.exist_scan_thread and self.exist_scan_thread.isRunning())
            or (self.scan_thread and self.scan_thread.isRunning())
        ):
            QMessageBox.information(
                self,
                "Đang chạy tiến trình",
                "Đang có tiến trình thao tác trên Zalo — báo cáo sẽ tự gửi vào 'My Documents' khi hoàn tất hoặc chạm giới hạn 00:00.",
            )
            return
        self._collect_settings_from_ui()
        src_name = self.campaign_state.source_name if self.campaign_state else ""
        next_idx = self.campaign_state.next_index if self.campaign_state else 0
        lbl_used = self.settings.label_name.strip() if self.settings.enable_label else ""
        report_msg = format_campaign_my_docs_report(
            reason="Báo cáo kiểm tra thủ công từ Tool",
            source_name=src_name,
            total_customers=len(self.customers),
            next_index=next_idx,
            ok_count=self._ok_count,
            blocked_count=len(self.store.load_blocked_strangers()),
            not_found_or_err_count=self._fail_count,
            skipped_count=0,
            label_name=lbl_used,
        )
        self.btn_send_report_now.setEnabled(False)
        self._append_log("📨 Đang gửi báo cáo vào 'My Documents' / 'Cloud của tôi' trên Zalo...")
        self.scan_thread = ZaloScanThread(
            "my_docs_report",
            self.settings.zalo_exe_path,
            self.settings.calibration,
            background_mode=self.settings.background_mode,
            payload_text=report_msg,
        )
        self.scan_thread.result_signal.connect(self._on_send_my_docs_done)
        self.scan_thread.start()

    def _on_send_my_docs_done(self, result, err: str) -> None:
        self.btn_send_report_now.setEnabled(True)
        if err or not result or not result[0]:
            msg = err or (result[1] if isinstance(result, tuple) else "Không gửi được báo cáo.")
            self._append_log(f"⚠️ Gửi báo cáo My Documents thất bại: {msg}")
            QMessageBox.warning(self, "Báo cáo My Documents", f"Chưa gửi được báo cáo vào My Documents:\n{msg}")
            return
        ok_msg = result[1]
        self._append_log(f"📨 {ok_msg}")
        QMessageBox.information(self, "Báo cáo My Documents", f"✅ {ok_msg}!")

    def _on_start_zalo_data_scan(self) -> None:
        if (self.exist_scan_thread and self.exist_scan_thread.isRunning()) or (self.worker and self.worker.isRunning()):
            return
        if not self.customers:
            QMessageBox.warning(
                self,
                "Chưa có Data",
                "Vui lòng nhập file Excel/CSV/TXT hoặc dán danh sách khách hàng trước khi quét Data có Zalo!",
            )
            return

        s = self._collect_settings_from_ui()
        self.store.save_settings(s)

        self.btn_scan_zalo_data.setEnabled(False)
        self.btn_scan_zalo_data.setText("⏳ Đang quét Data Zalo...")
        self.btn_stop_scan_zalo.setVisible(True)
        self.btn_stop_scan_zalo.setEnabled(True)
        self.btn_start.setEnabled(False)
        self.btn_reset_cursor.setEnabled(False)
        self.btn_skip_wait.setEnabled(True)
        self._set_data_controls_enabled(False)
        self.progress_bar.setMaximum(max(1, len(self.customers)))
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("%p%")
        self.lbl_countdown.setText("🔍 Đang quét toàn bộ data có Zalo (tốc độ cao nhất)...")

        src_name = self.campaign_state.source_name if self.campaign_state else ""
        self.exist_scan_thread = ZaloExistenceScanThread(
            customers=list(self.customers),
            settings=s,
            store=self.store,
            source_name=src_name,
        )
        self.exist_scan_thread.log_signal.connect(self._append_log)
        self.exist_scan_thread.row_checked_signal.connect(self._on_zalo_scan_row_checked)
        self.exist_scan_thread.progress_signal.connect(self._on_zalo_scan_progress)
        self.exist_scan_thread.countdown_signal.connect(self._on_worker_countdown)
        self.exist_scan_thread.finished_signal.connect(self._on_zalo_scan_finished)
        self.exist_scan_thread.finished.connect(self._on_zalo_scan_thread_cleanup)
        self.exist_scan_thread.start()

    def _on_stop_zalo_data_scan(self) -> None:
        if self.exist_scan_thread and self.exist_scan_thread.isRunning():
            self.exist_scan_thread.stop()
            self.btn_stop_scan_zalo.setEnabled(False)
            self._append_log("Đang dừng quét Data có Zalo (giữ nguyên các số chưa quét)...")

    def _on_zalo_scan_row_checked(
        self,
        row_idx: int,
        status_text: str,
        found: Optional[bool],
        updated_cust: CustomerRecord,
    ) -> None:
        if 0 <= row_idx < len(self.customers):
            self.customers[row_idx] = updated_cust
        if 0 <= row_idx < self.tbl_customers.rowCount():
            name_item = self.tbl_customers.item(row_idx, 1)
            if name_item is not None and updated_cust.full_name:
                name_item.setText(updated_cust.full_name)
            g_item = self.tbl_customers.item(row_idx, 2)
            if g_item is not None:
                g_item.setText(format_gender_display(getattr(updated_cust, "gender", ""), updated_cust.salutation))
            st_item = self.tbl_customers.item(row_idx, 7)
            if st_item is not None:
                st_item.setText(status_text)
                if found is True:
                    st_item.setBackground(QColor("#ECFDF3"))
                    st_item.setForeground(QColor("#027A48"))
                elif found is False:
                    st_item.setBackground(QColor("#FEF3F2"))
                    st_item.setForeground(QColor("#B42318"))

    def _on_zalo_scan_progress(
        self,
        done: int,
        total: int,
        found_cnt: int,
        not_found_cnt: int,
        invalid_cnt: int,
    ) -> None:
        self.progress_bar.setMaximum(max(1, total))
        self.progress_bar.setValue(done)
        pct = int(done * 100 / max(1, total))
        self.progress_bar.setFormat(
            f"Quét Zalo: {done}/{total} ({pct}%) | Có Zalo: {found_cnt} | Loại: {not_found_cnt + invalid_cnt}"
        )
        self.lbl_kpi.setText(f"Có Zalo: {found_cnt} | Loại: {not_found_cnt + invalid_cnt}")

    def _on_zalo_scan_finished(self, result: ZaloScanResult) -> None:
        self.btn_scan_zalo_data.setEnabled(True)
        self.btn_scan_zalo_data.setText("🔍 Quét Data có Zalo (Lọc siêu tốc)")
        self.btn_stop_scan_zalo.setVisible(False)
        self.btn_start.setEnabled(True)
        self.btn_skip_wait.setEnabled(False)
        self._set_data_controls_enabled(True)
        self.lbl_countdown.setText("Trạng thái: Đã quét xong Data Zalo")

        if not result.dry_run:
            old_next = self.campaign_state.next_index if self.campaign_state else 0
            src_name = self.campaign_state.source_name if self.campaign_state else ""
            src_path = self.campaign_state.source_path if self.campaign_state else ""
            new_next = sum(1 for orig_i in result.kept_original_indices if orig_i < old_next)
            self._set_customers(
                result.kept_customers,
                dup_count=self._dup_count + result.duplicate_removed_count,
                source_name=src_name,
                source_path=src_path,
                preserve_if_same=False,
            )
            if self.campaign_state is not None and 0 < new_next <= len(self.customers):
                self.campaign_state.next_index = new_next
                self.store.save_checkpoint(self.campaign_state)
                self._populate_customer_table()
                self._update_resume_banner()
                if new_next < len(self.customers):
                    self.tbl_customers.selectRow(new_next)
                    self.tbl_customers.scrollToItem(self.tbl_customers.item(new_next, 0))
        else:
            self._update_data_stats()
            self._update_resume_banner()

        on_cur_desktop = None
        if self.settings.background_mode:
            try:
                on_cur_desktop = is_window_on_current_virtual_desktop(int(self.winId()))
            except Exception:
                on_cur_desktop = None
        if on_cur_desktop is False:
            self._append_log(f"✅ {result.summary}")
        else:
            dry_note = "\n\n(Chế độ Giả lập: chưa xóa dữ liệu gốc của bạn)" if result.dry_run else ""
            QMessageBox.information(self, "Hoàn tất Quét Data có Zalo", f"{result.summary}{dry_note}")

    def _on_zalo_scan_thread_cleanup(self) -> None:
        if not self.btn_scan_zalo_data.isEnabled():
            self.btn_scan_zalo_data.setEnabled(True)
            self.btn_scan_zalo_data.setText("🔍 Quét Data có Zalo (Lọc siêu tốc)")
            self.btn_stop_scan_zalo.setVisible(False)
            if not (self.worker and self.worker.isRunning()):
                self.btn_start.setEnabled(True)
                self.btn_skip_wait.setEnabled(False)
                self._set_data_controls_enabled(True)
            self._update_resume_banner()

    # ------------------------------------------------------------------
    # Campaign Execution
    # ------------------------------------------------------------------
    def _on_start_campaign(self) -> None:
        if (self.worker and self.worker.isRunning()) or (self.exist_scan_thread and self.exist_scan_thread.isRunning()):
            return
        if not self.customers:
            QMessageBox.warning(self, "Chưa có Data", "Vui lòng nhập file khách hàng hoặc nạp Data mẫu trước!")
            return
        msg_tpl = self.txt_message.toPlainText().strip()
        if not msg_tpl:
            QMessageBox.warning(self, "Chưa có Nội dung", "Vui lòng nhập nội dung tin nhắn cần gửi!")
            return

        s = self._collect_settings_from_ui()
        if s.image_folder and not s.dry_run:
            imgs = list_images_in_folder(s.image_folder)
            if not imgs:
                ans_img = QMessageBox.question(
                    self,
                    "Thư mục ảnh trống hoặc không tồn tại",
                    f"Thư mục ảnh đã chọn:\n{s.image_folder}\nhiện không tồn tại hoặc không có file ảnh hợp lệ.\n\n"
                    "Bạn có muốn tiếp tục gửi CHỈ tin nhắn chữ (không kèm ảnh) không?",
                )
                if ans_img != QMessageBox.StandardButton.Yes:
                    return
        if s.enable_label and not s.dry_run:
            if not s.label_name:
                ans = QMessageBox.question(
                    self,
                    "Chưa chọn Phân loại",
                    "Bạn đang bật 'Thêm vào Phân loại Zalo' nhưng chưa chọn tên Phân loại.\nTiếp tục chạy mà không gắn Phân loại?",
                )
                if ans != QMessageBox.StandardButton.Yes:
                    return
                s.enable_label = False
                self.chk_enable_label.setChecked(False)
            elif (
                self.store.labels_cache_path.exists()
                and self.cached_labels
                and s.label_name.strip().lower() not in [x.strip().lower() for x in self.cached_labels]
            ):
                # Allow user-typed label matching their Zalo app cleanly without blocking
                self._append_log(f"📋 Sử dụng tên Phân loại nhập tay: '{s.label_name.strip()}' (khớp trực tiếp trên Zalo).")

        if self.campaign_state is None:
            self.campaign_state = self.store.save_active_dataset(self.customers, preserve_if_same=True)
        if self.campaign_state.next_index >= len(self.customers):
            ans = QMessageBox.question(
                self,
                "Đã chạy hết danh sách",
                "Danh sách hiện tại đã đi hết toàn bộ khách hàng.\n"
                "Bạn có muốn chạy lại từ dòng #1 không?\n"
                "(Các số đã gửi thành công trong lịch sử vẫn tự động bỏ qua không gửi trùng.)",
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
            self.store.reset_checkpoint(self.campaign_state)
            self._populate_customer_table()
            self._update_resume_banner()

        self.store.save_settings(s)
        self.result_rows = []
        self.tbl_results.setRowCount(0)
        self._ok_count = 0
        self._fail_count = 0
        self.lbl_kpi.setText("Thành công: 0 | Thất bại: 0")
        self.progress_bar.setMaximum(100)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("%p%")
        self._is_paused = False
        self.btn_pause.setText("⏸ Tạm dừng")

        self.btn_start.setEnabled(False)
        self.btn_scan_zalo_data.setEnabled(False)
        self.btn_reset_cursor.setEnabled(False)
        self.btn_pause.setEnabled(True)
        self.btn_skip_wait.setEnabled(True)
        self.btn_stop.setEnabled(True)
        self._set_data_controls_enabled(False)

        self.worker = CampaignWorkerThread(
            customers=list(self.customers),
            message_template=msg_tpl,
            settings=s,
            store=self.store,
            known_labels=self.cached_labels,
            start_index=self.campaign_state.next_index,
            campaign_state=self.campaign_state,
        )
        self.worker.log_signal.connect(self._append_log)
        self.worker.row_signal.connect(self._on_worker_row)
        self.worker.progress_signal.connect(self._on_worker_progress)
        self.worker.countdown_signal.connect(self._on_worker_countdown)
        self.worker.checkpoint_signal.connect(self._on_worker_checkpoint)
        self.worker.finished_signal.connect(self._on_worker_finished)
        self.worker.finished.connect(self._on_worker_thread_cleanup)
        self.worker.start()

    def _on_worker_checkpoint(self, next_idx: int, _total: int) -> None:
        if self.campaign_state is not None and not self.settings.dry_run:
            self.campaign_state.next_index = next_idx
        self._update_resume_banner()

    def _on_worker_thread_cleanup(self) -> None:
        """Safety fallback to restore buttons if worker finishes unexpectedly."""
        if not self.btn_start.isEnabled():
            self.btn_start.setEnabled(True)
            self.btn_scan_zalo_data.setEnabled(True)
            self.btn_pause.setEnabled(False)
            self.btn_skip_wait.setEnabled(False)
            self.btn_stop.setEnabled(False)
            self._set_data_controls_enabled(True)
            self._update_resume_banner()

    def _on_toggle_pause(self) -> None:
        if not self.worker:
            return
        self._is_paused = not self._is_paused
        self.worker.set_paused(self._is_paused)
        self.btn_pause.setText("▶ Tiếp tục" if self._is_paused else "⏸ Tạm dừng")
        self._append_log("Đã tạm dừng chiến dịch." if self._is_paused else "Tiếp tục chiến dịch...")

    def _on_skip_wait(self) -> None:
        if self.worker and self.worker.isRunning():
            self.worker.skip_wait()
            self._append_log("Bỏ qua thời gian chờ — gửi khách tiếp theo ngay.")
        elif self.exist_scan_thread and self.exist_scan_thread.isRunning():
            self.exist_scan_thread.skip_wait()
            self._append_log("Bỏ qua thời gian chờ — tiếp tục quét data Zalo ngay.")

    def _on_stop_campaign(self) -> None:
        if self.worker:
            self.worker.stop()
            self._append_log("Đang dừng chiến dịch...")
            self.btn_stop.setEnabled(False)

    def _on_worker_row(self, row_idx: int, row: SendResultRow) -> None:
        self.result_rows.append(row)
        r = self.tbl_results.rowCount()
        self.tbl_results.insertRow(r)
        vals = [
            str(row.index), row.full_name, row.phone, row.carrier,
            row.msg_status, row.label_status, row.friend_status,
            row.alias_status, row.timestamp, row.detail,
        ]
        low = row.msg_status.lower()
        is_ok = "thành công" in low or "giả lập" in low
        is_fail = "thất bại" in low or "chặn" in low or "lỗi" in low or "chưa đăng ký" in low
        if is_ok:
            self._ok_count += 1
        elif is_fail:
            self._fail_count += 1
        self.lbl_kpi.setText(f"Thành công: {self._ok_count} | Thất bại: {self._fail_count}")

        for c, text in enumerate(vals):
            it = QTableWidgetItem(text)
            if c == 4:
                if is_ok:
                    it.setBackground(QColor("#ECFDF3"))
                    it.setForeground(QColor("#027A48"))
                elif is_fail:
                    it.setBackground(QColor("#FEF3F2"))
                    it.setForeground(QColor("#B42318"))
            elif c == 5:
                llow = text.lower()
                if "đã thêm" in llow or "đã có sẵn" in llow or "giả lập: đã thêm" in llow:
                    it.setBackground(QColor("#ECFDF3"))
                    it.setForeground(QColor("#027A48"))
                elif "không" in llow or "chưa xác nhận" in llow:
                    it.setBackground(QColor("#FEF3F2"))
                    it.setForeground(QColor("#B42318"))
            elif c == 7:
                alow = text.lower()
                if "đã lưu" in alow and "không mở" not in alow and "chưa xác nhận" not in alow:
                    it.setBackground(QColor("#ECFDF3"))
                    it.setForeground(QColor("#027A48"))
                elif "không" in alow or "chặn" in alow or "giới hạn" in alow or "chưa xác nhận" in alow:
                    it.setBackground(QColor("#FFFAEB"))
                    it.setForeground(QColor("#B54708"))
            self.tbl_results.setItem(r, c, it)
        self.tbl_results.scrollToBottom()

        # Sync live Tên, Giới tính (col 2), Tên gợi nhớ (col 6) & Trạng thái (col 7) back into Panel 1 table
        if 0 <= row_idx < self.tbl_customers.rowCount():
            if 0 <= row_idx < len(self.customers):
                cust_obj = self.customers[row_idx]
                g_item = self.tbl_customers.item(row_idx, 2)
                if g_item is not None:
                    g_item.setText(format_gender_display(getattr(cust_obj, "gender", ""), cust_obj.salutation))
                if cust_obj.is_valid:
                    al_item = self.tbl_customers.item(row_idx, 6)
                    if al_item is not None:
                        alias_fmt = ensure_phone_in_alias_template(self.cmb_alias_fmt.currentText())
                        al_item.setText(cust_obj.format_alias(alias_fmt))
            st_item = self.tbl_customers.item(row_idx, 7)
            if st_item is not None:
                st_item.setText(row.msg_status)
                if is_ok:
                    st_item.setBackground(QColor("#ECFDF3"))
                    st_item.setForeground(QColor("#027A48"))
                elif is_fail:
                    st_item.setBackground(QColor("#FEF3F2"))
                    st_item.setForeground(QColor("#B42318"))
                else:
                    st_item.setBackground(QColor("#FFFAEB"))
                    st_item.setForeground(QColor("#B54708"))
        if "chặn người lạ" in low:
            self._refresh_blocked_count_button()

    def _on_worker_progress(self, done: int, total: int) -> None:
        self.progress_bar.setMaximum(max(1, total))
        self.progress_bar.setValue(done)
        self.progress_bar.setFormat(f"{done}/{total} khách ({int(done * 100 / max(1, total))}%)")

    def _on_worker_countdown(self, _secs: int, msg: str) -> None:
        self.lbl_countdown.setText(msg if msg else "Đang thực thi trên Zalo...")

    def _on_worker_finished(self, summary: str, rows: list) -> None:
        self.btn_start.setEnabled(True)
        self.btn_scan_zalo_data.setEnabled(True)
        self.btn_pause.setEnabled(False)
        self.btn_skip_wait.setEnabled(False)
        self.btn_stop.setEnabled(False)
        self._set_data_controls_enabled(True)
        self.lbl_countdown.setText("Trạng thái: Hoàn tất")
        self._update_resume_banner()
        self._refresh_blocked_count_button()
        # Auto-save backup Excel report if any results exist
        if rows:
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            auto_path = self.reports_dir / f"Bao_cao_Zalo_{ts}.xlsx"
            try:
                export_report_xlsx(rows, auto_path)
                self._append_log(f"Đã tự động lưu báo cáo Excel tại: {auto_path}")
            except Exception:
                pass
        # Avoid popping modal QMessageBox when tool is on another Virtual Desktop (prevents Windows Desktop jump!)
        on_cur_desktop = None
        if self.settings.background_mode:
            try:
                on_cur_desktop = is_window_on_current_virtual_desktop(int(self.winId()))
            except Exception:
                on_cur_desktop = None
        if on_cur_desktop is False:
            self._append_log(f"✅ {summary}")
        else:
            QMessageBox.information(self, "Hoàn tất chiến dịch", summary)

    # ------------------------------------------------------------------
    # Exporting & Logging
    # ------------------------------------------------------------------
    def _get_remaining_customers(self) -> Tuple[List[CustomerRecord], int]:
        """Return (remaining_unprocessed_customers, start_row_number_1based) from current checkpoint cursor."""
        if not self.customers:
            return [], 1
        next_idx = self.campaign_state.next_index if self.campaign_state else 0
        next_idx = min(max(0, int(next_idx)), len(self.customers))
        return list(self.customers[next_idx:]), next_idx + 1

    def _on_export_excel(self) -> None:
        if not self.customers:
            QMessageBox.information(
                self,
                "Chưa có dữ liệu",
                "Chưa có danh sách khách hàng. Hãy nhập file Excel/CSV hoặc dán data trước khi xuất.",
            )
            return

        remaining, start_row = self._get_remaining_customers()
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        if remaining:
            default_name = str(self.reports_dir / f"Data_con_lai_chua_chay_{ts}.xlsx")
            path, _ = QFileDialog.getSaveFileName(
                self,
                "Lưu file Excel data còn lại chưa chạy",
                default_name,
                "Excel (*.xlsx)",
            )
            if not path:
                return
            src_name = self.campaign_state.source_name if self.campaign_state else ""
            try:
                out = export_remaining_customers_xlsx(
                    remaining,
                    path,
                    start_row_number=start_row,
                    source_name=src_name,
                    result_rows=self.result_rows or None,
                )
            except Exception as exc:
                QMessageBox.critical(
                    self,
                    "Lỗi xuất file Excel",
                    f"Không lưu được file Excel (có thể file đang được mở ở chương trình khác):\n{exc}",
                )
                return
            end_row = start_row + len(remaining) - 1
            valid_rem = sum(1 for c in remaining if c.is_valid)
            unit_rem = sum(1 for c in remaining if (c.unit_code or "").strip())
            unit_info = f" | Có mã căn: {unit_rem}" if unit_rem else ""
            summary_msg = (
                f"Đã xuất {len(remaining)} data còn lại chưa chạy "
                f"(từ dòng #{start_row} đến #{end_row} | Hợp lệ VN: {valid_rem}{unit_info})"
            )
            self._append_log(f"📊 {summary_msg}: {out}")
            QMessageBox.information(self, "Xuất data còn lại thành công", f"{summary_msg}\n\nFile đã lưu:\n{out}")
            return

        # All rows already finished (0 remaining): offer exporting the session report if available
        if self.result_rows:
            default_name = str(self.reports_dir / f"Bao_cao_Zalo_{ts}.xlsx")
            path, _ = QFileDialog.getSaveFileName(self, "Lưu báo cáo Excel (đã chạy hết data)", default_name, "Excel (*.xlsx)")
            if path:
                try:
                    out = export_report_xlsx(self.result_rows, path)
                except Exception as exc:
                    QMessageBox.critical(
                        self,
                        "Lỗi xuất báo cáo Excel",
                        f"Không lưu được báo cáo (có thể file đang được mở trong Excel):\n{exc}",
                    )
                    return
                self._append_log(f"Danh sách đã chạy hết 100% — đã xuất báo cáo kết quả Excel: {out}")
                QMessageBox.information(
                    self,
                    "Xuất thành công",
                    f"Danh sách đã chạy hết 100% (0 data còn lại).\nĐã lưu báo cáo kết quả tại:\n{out}",
                )
            return

        QMessageBox.information(
            self,
            "Đã chạy hết danh sách",
            f"Toàn bộ {len(self.customers)}/{len(self.customers)} dòng data đã chạy xong, không còn data chưa chạy.",
        )

    def _refresh_blocked_count_button(self) -> None:
        try:
            n = len(self.store.load_blocked_strangers())
            self.btn_export_blocked.setText(f"🚫 Chặn người lạ ({n})")
        except Exception:
            pass

    def _on_export_blocked_strangers(self) -> None:
        records = self.store.load_blocked_strangers()
        if not records:
            QMessageBox.information(
                self,
                "Chưa có SĐT chặn người lạ",
                "Hiện chưa ghi nhận khách hàng nào chặn tin nhắn từ người lạ trong dữ liệu của tool.",
            )
            return
        default_name = str(self.reports_dir / f"Danh_sach_Chan_Nguoi_La_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx")
        path, _ = QFileDialog.getSaveFileName(self, "Xuất danh sách khách Chặn người lạ", default_name, "Excel (*.xlsx)")
        if path:
            try:
                out = self.store.export_blocked_strangers_report(Path(path))
            except Exception as exc:
                QMessageBox.critical(
                    self,
                    "Lỗi xuất file Excel",
                    f"Không lưu được file danh sách Chặn người lạ (có thể file đang mở trong Excel):\n{exc}",
                )
                return
            self._append_log(f"Đã xuất báo cáo {len(records)} SĐT chặn người lạ: {out}")
            QMessageBox.information(self, "Xuất thành công", f"Đã xuất {len(records)} SĐT chặn người lạ:\n{out}")

    def _on_export_vcf(self) -> None:
        ok_rows = [
            r for r in self.result_rows
            if "thành công" in (r.msg_status or "").lower() or "giả lập" in (r.msg_status or "").lower()
        ]
        if not ok_rows:
            QMessageBox.information(self, "Chưa có kết quả", "Chưa có khách hàng gửi thành công để xuất danh bạ.")
            return
        default_name = str(self.reports_dir / f"Danh_ba_Zalo_{datetime.now().strftime('%Y%m%d_%H%M%S')}.vcf")
        path, _ = QFileDialog.getSaveFileName(self, "Lưu file Danh bạ vCard (.vcf)", default_name, "vCard (*.vcf)")
        if path:
            alias_fmt = self.cmb_alias_fmt.currentText().strip() or "{ho_ten} - {sdt}"
            try:
                out = export_contacts_vcf(ok_rows, path, alias_template=alias_fmt)
            except Exception as exc:
                QMessageBox.critical(self, "Lỗi xuất danh bạ", f"Không lưu được file danh bạ .vcf:\n{exc}")
                return
            self._append_log(f"Đã xuất danh bạ vCard ({len(ok_rows)} liên hệ): {out}")
            QMessageBox.information(self, "Xuất thành công", f"Đã lưu {len(ok_rows)} liên hệ vào danh bạ:\n{out}")

    # ------------------------------------------------------------------
    # Owner Account Monitoring Window & Friend Live Session Guard
    # ------------------------------------------------------------------
    def _effective_auth_repo(self) -> str:
        eff_repo, _ = resolve_effective_repo_and_branch(
            self.base_dir,
            settings_repo=self.settings.update_github_repo,
            settings_branch=self.settings.update_github_branch,
        )
        return eff_repo or DEFAULT_GITHUB_REPO

    def _update_owner_monitor_badge(self, count: int) -> None:
        if self.btn_account_monitor is not None:
            suffix = f" ({count})" if count > 0 else ""
            self.btn_account_monitor.setText(f"🛡 Quản lý TK{suffix}")

    def _setup_auth_background_timers(self) -> None:
        is_offscreen = os.environ.get("QT_QPA_PLATFORM", "").lower() == "offscreen"
        if is_offscreen:
            return
        if self._is_owner_master:
            self._owner_sync_timer = QTimer(self)
            self._owner_sync_timer.setInterval(180_000)  # 3 minutes
            self._owner_sync_timer.timeout.connect(self._run_owner_silent_sync)
            self._owner_sync_timer.start()
            QTimer.singleShot(2500, self._run_owner_silent_sync)
        elif self.auth_session is not None:
            self._auth_guard_timer = QTimer(self)
            self._auth_guard_timer.setInterval(180_000)  # 3 minutes (HTTP 304 ETag = 0 rate limit!)
            self._auth_guard_timer.timeout.connect(self._run_friend_session_guard)
            self._auth_guard_timer.start()

    def _run_owner_silent_sync(self) -> None:
        if not self._is_owner_master:
            return
        if self._owner_sync_thread is not None and self._owner_sync_thread.isRunning():
            return
        th = _OwnerSilentSyncThread(
            base_dir=self.base_dir,
            repo=self._effective_auth_repo(),
            token=(self.settings.update_github_token or "").strip(),
        )
        th.synced_signal.connect(self._update_owner_monitor_badge)
        self._owner_sync_thread = th
        th.start()

    def _on_open_account_monitor(self) -> None:
        if not self._is_owner_master:
            return
        self._collect_settings_from_ui()
        dlg = AccountAdminDialog(base_dir=self.base_dir, settings=self.settings, auto_sync=True, parent=self)
        dlg.devices_count_changed.connect(self._update_owner_monitor_badge)
        dlg.exec()

    def _run_friend_session_guard(self) -> None:
        if self._is_owner_master or self.auth_session is None or self._auth_relogin_open:
            return
        if self._auth_guard_thread is not None and self._auth_guard_thread.isRunning():
            return
        th = _AuthSessionGuardThread(
            base_dir=self.base_dir,
            repo=self._effective_auth_repo(),
            session=self.auth_session,
            app_version=self.app_version,
            token=(self.settings.update_github_token or "").strip(),
            etag=self._remote_auth_etag,
        )
        th.checked_signal.connect(self._on_friend_session_checked)
        self._auth_guard_thread = th
        th.start()

    def _on_friend_session_checked(self, res: SessionCheckResult) -> None:
        if res.etag:
            self._remote_auth_etag = res.etag
        if res.remote_config is not None:
            self._remote_auth_config = res.remote_config
        if res.valid:
            # Periodic 30-minute heartbeat so Owner sees live active status
            now_mono = time.monotonic()
            if (now_mono - self._last_heartbeat_ts) >= 1800 and self.auth_session is not None:
                self._last_heartbeat_ts = now_mono
                send_device_checkin_async(
                    self._effective_auth_repo(),
                    self._remote_auth_config,
                    self.auth_session.username,
                    app_version=self.app_version,
                    event="heartbeat",
                )
            return
        if res.status == "network_error":
            # Transient Wi-Fi blip while running — keep working and check again next tick
            return
        if res.status in ("password_changed", "blocked", "no_session"):
            self._force_friend_relogin(res.message)

    def _force_friend_relogin(self, reason_msg: str) -> None:
        if self._is_owner_master or self._auth_relogin_open:
            return
        self._auth_relogin_open = True
        try:
            # Safely halt any active automation while preserving checkpoint!
            if self.worker and self.worker.isRunning():
                self.worker.stop()
                self.worker.wait(2500)
            if self.exist_scan_thread and self.exist_scan_thread.isRunning():
                self.exist_scan_thread.stop()
                self.exist_scan_thread.wait(2500)

            prefill = self.auth_session.username if self.auth_session else ""
            dlg = LoginDialog(
                base_dir=self.base_dir,
                github_repo=self._effective_auth_repo(),
                token=(self.settings.update_github_token or "").strip(),
                notice_message=reason_msg or "Mật khẩu đăng nhập vừa được thay đổi. Vui lòng đăng nhập lại!",
                prefill_username=prefill,
                parent=self,
            )
            if dlg.exec() == QDialog.DialogCode.Accepted and dlg.authenticated_session is not None:
                self.auth_session = dlg.authenticated_session
                if dlg.remote_config is not None:
                    self._remote_auth_config = dlg.remote_config
                if dlg.remote_etag:
                    self._remote_auth_etag = dlg.remote_etag
                self._append_log("🔓 Đã xác thực lại bằng mật khẩu mới thành công.")
                return

            # Cancelled / failed re-auth -> exit immediately
            QApplication.quit()
        finally:
            self._auth_relogin_open = False

    def _append_log(self, msg: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.txt_log.appendPlainText(f"[{stamp}] {msg}")

    def closeEvent(self, event) -> None:
        running_worker = bool(self.worker and self.worker.isRunning())
        running_scan = bool(self.exist_scan_thread and self.exist_scan_thread.isRunning())
        if running_worker or running_scan:
            ans = QMessageBox.question(
                self, "Đang chạy tiến trình", "Tool đang thao tác trên Zalo. Bạn có muốn dừng và thoát không?"
            )
            if ans != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            if running_worker:
                self.worker.stop()
                self.worker.wait(2500)
            if running_scan:
                self.exist_scan_thread.stop()
                self.exist_scan_thread.wait(2500)
        if self._auth_guard_timer is not None:
            self._auth_guard_timer.stop()
        if self._owner_sync_timer is not None:
            self._owner_sync_timer.stop()
        if self._auth_guard_thread and self._auth_guard_thread.isRunning():
            self._auth_guard_thread.wait(1500)
        if self._owner_sync_thread and self._owner_sync_thread.isRunning():
            self._owner_sync_thread.wait(1500)
        if self.scan_thread and self.scan_thread.isRunning():
            self.scan_thread.wait(2500)
        if self.import_thread and self.import_thread.isRunning():
            self.import_thread.cancel()
            self.import_thread.wait(2500)
        self.store.save_settings(self._collect_settings_from_ui())
        super().closeEvent(event)
