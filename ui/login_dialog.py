"""Login gate dialog for friend installations and updated copies of TOOL ZALO CÁ NHÂN."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PyQt6.QtCore import QThread, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.auth_manager import (
    AuthVerifyResult,
    DEFAULT_GITHUB_REPO,
    LocalAuthSession,
    RemoteAuthConfig,
    authenticate_user,
    get_device_id,
)
from core.updater import read_local_manifest


class _LoginVerifyThread(QThread):
    done_signal = pyqtSignal(object)

    def __init__(
        self,
        base_dir: Path,
        github_repo: str,
        username: str,
        password: str,
        remember: bool,
        app_version: str,
        token: str = "",
        preview_mode: bool = False,
    ):
        super().__init__()
        self.base_dir = Path(base_dir)
        self.github_repo = github_repo
        self.username = username
        self.password = password
        self.remember = remember
        self.app_version = app_version
        self.token = token
        self.preview_mode = preview_mode

    def run(self) -> None:
        res = authenticate_user(
            base_dir=self.base_dir,
            github_repo=self.github_repo,
            username=self.username,
            password=self.password,
            remember=False if self.preview_mode else self.remember,
            app_version=self.app_version,
            token=self.token,
            send_telemetry=not self.preview_mode,
        )
        self.done_signal.emit(res)


class LoginDialog(QDialog):
    """Modern online-verified login gate required on all friend machines before opening MainWindow."""

    def __init__(
        self,
        base_dir: Path,
        github_repo: str = DEFAULT_GITHUB_REPO,
        token: str = "",
        notice_message: str = "",
        prefill_username: str = "",
        preview_mode: bool = False,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self.base_dir = Path(base_dir)
        self.manifest = read_local_manifest(self.base_dir)
        self.github_repo = (github_repo or "").strip() or (self.manifest.github_repo or "").strip() or DEFAULT_GITHUB_REPO
        self.token = (token or "").strip()
        self.preview_mode = bool(preview_mode)
        self.authenticated_session: Optional[LocalAuthSession] = None
        self.remote_config: Optional[RemoteAuthConfig] = None
        self.remote_etag: str = ""
        self._worker: Optional[_LoginVerifyThread] = None

        self.setWindowTitle(
            f"Đăng nhập — TOOL ZALO CÁ NHÂN v{self.manifest.version}"
            + (" (Chế độ xem thử)" if self.preview_mode else "")
        )
        self.setFixedWidth(440)
        self.setWindowFlags(
            self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint
        )
        self._build_ui(notice_message=notice_message, prefill_username=prefill_username)

    def _build_ui(self, notice_message: str = "", prefill_username: str = "") -> None:
        self.setStyleSheet(
            """
            QDialog { background-color: #F4F6FA; font-family: "Segoe UI", Arial, sans-serif; font-size: 12px; color: #1D2939; }
            QLineEdit { background: #FFFFFF; border: 1.5px solid #D0D5DD; border-radius: 7px; padding: 7px 10px; font-size: 13px; color: #101828; }
            QLineEdit:focus { border: 1.5px solid #0068FF; }
            QPushButton#loginBtn { background-color: #0068FF; color: #FFFFFF; border: none; border-radius: 7px; font-weight: 700; font-size: 13px; padding: 9px 16px; }
            QPushButton#loginBtn:hover { background-color: #0054D1; }
            QPushButton#loginBtn:disabled { background-color: #93C5FD; }
            QPushButton#cancelBtn { background-color: #FFFFFF; color: #344054; border: 1px solid #D0D5DD; border-radius: 7px; font-weight: 600; padding: 8px 14px; }
            QPushButton#cancelBtn:hover { background-color: #F2F4F7; }
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        # Hero Banner
        hero = QFrame()
        hero.setStyleSheet(
            "QFrame { background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #0054D1, stop:1 #0077FF); "
            "border-radius: 10px; }"
        )
        h_lay = QVBoxLayout(hero)
        h_lay.setContentsMargins(16, 14, 16, 14)
        h_lay.setSpacing(4)

        lbl_title = QLabel("🔐 ĐĂNG NHẬP TOOL ZALO CÁ NHÂN")
        lbl_title.setStyleSheet("color: #FFFFFF; font-size: 15px; font-weight: 800; background: transparent;")
        lbl_sub = QLabel(
            f"Phiên bản v{self.manifest.version} • Xác thực tài khoản bản quyền trực tuyến"
            + (" [XEM THỬ]" if self.preview_mode else "")
        )
        lbl_sub.setStyleSheet("color: #DBEAFE; font-size: 11px; font-weight: 500; background: transparent;")
        h_lay.addWidget(lbl_title)
        h_lay.addWidget(lbl_sub)
        root.addWidget(hero)

        # Optional notice banner (e.g. password changed by owner!)
        self.lbl_notice = QLabel(notice_message.strip())
        self.lbl_notice.setWordWrap(True)
        self.lbl_notice.setStyleSheet(
            "background: #FEF3C7; color: #92400E; border: 1px solid #FCD34D; "
            "border-radius: 7px; padding: 8px 10px; font-size: 11.5px; font-weight: 600;"
        )
        self.lbl_notice.setVisible(bool(notice_message.strip()))
        root.addWidget(self.lbl_notice)

        # Card body
        card = QFrame()
        card.setStyleSheet("QFrame { background: #FFFFFF; border: 1px solid #E4E7EC; border-radius: 10px; }")
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(16, 14, 16, 14)
        c_lay.setSpacing(8)

        lbl_u = QLabel("Tên đăng nhập (User):")
        lbl_u.setStyleSheet("font-weight: 600; color: #344054; background: transparent;")
        self.txt_username = QLineEdit()
        self.txt_username.setPlaceholderText("Nhập tài khoản do Chủ Tool cấp...")
        if prefill_username:
            self.txt_username.setText(prefill_username)
        self.txt_username.returnPressed.connect(self._focus_password_or_submit)
        c_lay.addWidget(lbl_u)
        c_lay.addWidget(self.txt_username)

        lbl_p = QLabel("Mật khẩu:")
        lbl_p.setStyleSheet("font-weight: 600; color: #344054; background: transparent; margin-top: 4px;")
        pwd_row = QHBoxLayout()
        pwd_row.setSpacing(6)
        self.txt_password = QLineEdit()
        self.txt_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.txt_password.setPlaceholderText("Nhập mật khẩu...")
        self.txt_password.returnPressed.connect(self._on_login_clicked)

        self.btn_toggle_pwd = QPushButton("👁")
        self.btn_toggle_pwd.setFixedSize(36, 36)
        self.btn_toggle_pwd.setCheckable(True)
        self.btn_toggle_pwd.setToolTip("Hiện / Ẩn mật khẩu")
        self.btn_toggle_pwd.setStyleSheet(
            "QPushButton { background: #F9FAFB; border: 1.5px solid #D0D5DD; border-radius: 7px; }"
            "QPushButton:checked { background: #EFF6FF; border-color: #0068FF; }"
        )
        self.btn_toggle_pwd.toggled.connect(
            lambda checked: self.txt_password.setEchoMode(
                QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
            )
        )
        pwd_row.addWidget(self.txt_password, stretch=1)
        pwd_row.addWidget(self.btn_toggle_pwd)
        c_lay.addWidget(lbl_p)
        c_lay.addLayout(pwd_row)

        self.chk_remember = QCheckBox("Ghi nhớ đăng nhập trên máy này (tự thoát nếu Chủ Tool đổi mật khẩu)")
        self.chk_remember.setChecked(True)
        self.chk_remember.setStyleSheet("color: #475467; font-size: 11px; margin-top: 2px; background: transparent;")
        if self.preview_mode:
            self.chk_remember.setChecked(False)
            self.chk_remember.setEnabled(False)
        c_lay.addWidget(self.chk_remember)

        # Inline error message label
        self.lbl_error = QLabel("")
        self.lbl_error.setWordWrap(True)
        self.lbl_error.setStyleSheet(
            "background: #FEF3F2; color: #B42318; border: 1px solid #FECDCA; "
            "border-radius: 6px; padding: 7px 9px; font-size: 11.5px; font-weight: 600;"
        )
        self.lbl_error.setVisible(False)
        c_lay.addWidget(self.lbl_error)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setFixedHeight(6)
        self.progress.setTextVisible(False)
        self.progress.setVisible(False)
        c_lay.addWidget(self.progress)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.btn_login = QPushButton("🔓 Đăng nhập && Mở Tool")
        self.btn_login.setObjectName("loginBtn")
        self.btn_login.clicked.connect(self._on_login_clicked)

        self.btn_cancel = QPushButton("Thoát")
        self.btn_cancel.setObjectName("cancelBtn")
        self.btn_cancel.clicked.connect(self.reject)

        btn_row.addWidget(self.btn_login, stretch=2)
        btn_row.addWidget(self.btn_cancel, stretch=1)
        c_lay.addLayout(btn_row)

        root.addWidget(card)

        # Subtle hardware ID footer
        dev_id = get_device_id()
        lbl_dev = QLabel(f"Mã thiết bị: {dev_id}  •  Cần kết nối Internet để xác thực mật khẩu mới nhất")
        lbl_dev.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_dev.setStyleSheet("color: #667085; font-size: 10.5px; background: transparent;")
        root.addWidget(lbl_dev)

        if prefill_username:
            self.txt_password.setFocus()
        else:
            self.txt_username.setFocus()

    def _focus_password_or_submit(self) -> None:
        if not self.txt_password.text():
            self.txt_password.setFocus()
        else:
            self._on_login_clicked()

    def _set_busy(self, busy: bool) -> None:
        self.txt_username.setEnabled(not busy)
        self.txt_password.setEnabled(not busy)
        self.btn_toggle_pwd.setEnabled(not busy)
        self.btn_login.setEnabled(not busy)
        self.btn_cancel.setEnabled(not busy)
        self.progress.setVisible(busy)
        self.btn_login.setText("⏳ Đang xác thực..." if busy else "🔓 Đăng nhập && Mở Tool")

    def _show_error(self, msg: str) -> None:
        self.lbl_error.setText(msg)
        self.lbl_error.setVisible(bool(msg))

    def _on_login_clicked(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        user = self.txt_username.text().strip()
        pwd = self.txt_password.text()
        if not user or not pwd:
            self._show_error("Vui lòng nhập đầy đủ Tên đăng nhập và Mật khẩu!")
            return

        self._show_error("")
        self._set_busy(True)

        th = _LoginVerifyThread(
            base_dir=self.base_dir,
            github_repo=self.github_repo,
            username=user,
            password=pwd,
            remember=self.chk_remember.isChecked(),
            app_version=self.manifest.version,
            token=self.token,
            preview_mode=self.preview_mode,
        )
        th.done_signal.connect(self._on_verify_finished)
        self._worker = th
        th.start()

    def _on_verify_finished(self, res: AuthVerifyResult) -> None:
        self._set_busy(False)
        if res.ok and res.session is not None:
            self.authenticated_session = res.session
            self.remote_config = res.remote_config
            self.remote_etag = res.etag
            self.accept()
            return

        self._show_error(res.message or "Đăng nhập không thành công. Vui lòng thử lại!")
        self.txt_password.selectAll()
        self.txt_password.setFocus()

    def closeEvent(self, event) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.wait(1500)
        super().closeEvent(event)
