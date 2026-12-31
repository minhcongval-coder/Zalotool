"""PyQt6 Update & Zero-Git GitHub Publish Dialog for TOOL ZALO CÁ NHÂN."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PyQt6.QtCore import QThread, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core.campaign_store import CampaignSettings, DataStore
from core.updater import (
    PublishResult,
    UpdateApplyResult,
    UpdateCheckResult,
    UpdaterError,
    check_github_update,
    download_and_apply_update,
    export_clean_share_archive,
    normalize_github_repo,
    publish_release_to_github,
    read_local_manifest,
    resolve_effective_repo_and_branch,
    suggest_next_version,
)


class _CheckUpdateThread(QThread):
    done_signal = pyqtSignal(object)
    error_signal = pyqtSignal(str)

    def __init__(self, base_dir: Path, repo: str, branch: str, token: str):
        super().__init__()
        self.base_dir = Path(base_dir)
        self.repo = repo
        self.branch = branch
        self.token = token

    def run(self) -> None:
        try:
            res = check_github_update(
                base_dir=self.base_dir,
                github_repo=self.repo,
                branch=self.branch,
                token=self.token,
            )
            self.done_signal.emit(res)
        except Exception as exc:
            self.error_signal.emit(str(exc))


class _ApplyUpdateThread(QThread):
    progress_signal = pyqtSignal(int, str)
    done_signal = pyqtSignal(object)
    error_signal = pyqtSignal(str)

    def __init__(self, base_dir: Path, check_result: UpdateCheckResult, token: str):
        super().__init__()
        self.base_dir = Path(base_dir)
        self.check_result = check_result
        self.token = token

    def run(self) -> None:
        try:
            res = download_and_apply_update(
                base_dir=self.base_dir,
                check_result=self.check_result,
                token=self.token,
                install_requirements=True,
                progress_cb=lambda pct, msg: self.progress_signal.emit(int(pct), str(msg)),
            )
            self.done_signal.emit(res)
        except Exception as exc:
            self.error_signal.emit(str(exc))


class _PublishGitHubThread(QThread):
    progress_signal = pyqtSignal(int, str)
    done_signal = pyqtSignal(object)
    error_signal = pyqtSignal(str)

    def __init__(
        self,
        base_dir: Path,
        repo: str,
        token: str,
        new_version: str,
        changelog: str,
        branch: str,
        create_release: bool,
    ):
        super().__init__()
        self.base_dir = Path(base_dir)
        self.repo = repo
        self.token = token
        self.new_version = new_version
        self.changelog = changelog
        self.branch = branch
        self.create_release = create_release

    def run(self) -> None:
        try:
            res = publish_release_to_github(
                base_dir=self.base_dir,
                github_repo=self.repo,
                token=self.token,
                new_version=self.new_version,
                changelog=self.changelog,
                branch=self.branch,
                create_github_release=self.create_release,
                progress_cb=lambda pct, msg: self.progress_signal.emit(int(pct), str(msg)),
            )
            self.done_signal.emit(res)
        except Exception as exc:
            self.error_signal.emit(str(exc))


class UpdateDialog(QDialog):
    """Dialog for checking/applying GitHub updates AND publishing clean updates without Git."""

    def __init__(
        self,
        base_dir: Path,
        settings: CampaignSettings,
        store: DataStore,
        is_owner: bool = True,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self.base_dir = Path(base_dir)
        self.settings = settings
        self.store = store
        self.is_owner = bool(is_owner)
        self.manifest = read_local_manifest(self.base_dir)
        self.last_check: Optional[UpdateCheckResult] = None
        self.restart_requested: bool = False
        self.version_changed: bool = False
        self._active_thread: Optional[QThread] = None

        self.setWindowTitle("Cập nhật Tool & Đồng bộ qua GitHub")
        self.setMinimumWidth(620)
        self.setMinimumHeight(520)

        self._build_ui()
        self._load_initial_values()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        # Header banner
        banner = QFrame()
        banner.setStyleSheet(
            "QFrame { background:#EFF8FF; border:1px solid #B2DDFF; border-radius:8px; }"
        )
        b_lay = QHBoxLayout(banner)
        b_lay.setContentsMargins(12, 8, 12, 8)
        self.lbl_cur_version = QLabel()
        self.lbl_cur_version.setStyleSheet(
            "font-size:13px; font-weight:700; color:#175CD3; border:none; background:transparent;"
        )
        lbl_safe = QLabel("🛡 Tự giữ nguyên 100% Data, Lịch sử & Cài đặt của bạn")
        lbl_safe.setStyleSheet("font-size:11px; color:#027A48; font-weight:600; border:none; background:transparent;")
        b_lay.addWidget(self.lbl_cur_version, stretch=1)
        b_lay.addWidget(lbl_safe)
        root.addWidget(banner)

        # Tabs (escape '&&' so Qt renders literal '&' instead of Alt-shortcut underline)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_client_update_tab(), "⬇ Kiểm tra && Cập nhật")
        self._admin_publish_tab = self._build_admin_publish_tab()
        if self.is_owner:
            self.tabs.addTab(self._admin_publish_tab, "🚀 Đẩy bản mới lên GitHub (Chủ Tool)")
        root.addWidget(self.tabs, stretch=1)

        # Progress bar + status
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(True)
        root.addWidget(self.progress)

        self.lbl_status = QLabel("Sẵn sàng kiểm tra phiên bản mới từ GitHub.")
        self.lbl_status.setStyleSheet("color:#475467; font-size:11px;")
        self.lbl_status.setWordWrap(True)
        root.addWidget(self.lbl_status)

        # Bottom close button
        foot = QHBoxLayout()
        foot.addStretch()
        self.btn_close = QPushButton("Đóng")
        self.btn_close.clicked.connect(self.accept)
        foot.addWidget(self.btn_close)
        root.addLayout(foot)

    def _build_client_update_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        form = QFormLayout()
        form.setSpacing(6)

        self.txt_repo = QLineEdit()
        self.txt_repo.setPlaceholderText("VD: ten-github/zalotool  (hoặc dán link https://github.com/ten-github/zalotool)")
        self.txt_repo.editingFinished.connect(self._sync_repo_from_client)
        form.addRow("Kho GitHub:", self.txt_repo)

        branch_row = QHBoxLayout()
        self.txt_branch = QLineEdit()
        self.txt_branch.setPlaceholderText("main")
        self.txt_branch.setMaximumWidth(140)
        self.txt_branch.editingFinished.connect(self._sync_repo_from_client)
        branch_row.addWidget(self.txt_branch)
        lbl_bhint = QLabel("(Mặc định: main)")
        lbl_bhint.setStyleSheet("color:#667085; font-size:11px;")
        branch_row.addWidget(lbl_bhint)
        branch_row.addStretch()
        form.addRow("Nhánh:", branch_row)

        tok_row = QHBoxLayout()
        self.txt_client_token = QLineEdit()
        self.txt_client_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.txt_client_token.setPlaceholderText("Để trống nếu kho GitHub là Công khai (Public)")
        self.txt_client_token.editingFinished.connect(self._sync_token_from_client)
        btn_eye = QPushButton("👁")
        btn_eye.setFixedWidth(34)
        btn_eye.setCheckable(True)
        btn_eye.setToolTip("Hiện / Ẩn Token")
        btn_eye.toggled.connect(
            lambda checked: self.txt_client_token.setEchoMode(
                QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
            )
        )
        tok_row.addWidget(self.txt_client_token, stretch=1)
        tok_row.addWidget(btn_eye)
        form.addRow("Token (tùy chọn):", tok_row)

        lay.addLayout(form)

        # Action row
        act_row = QHBoxLayout()
        self.btn_check = QPushButton("🔍 Kiểm tra bản mới")
        self.btn_check.setObjectName("primaryBtn")
        self.btn_check.setMinimumHeight(32)
        self.btn_check.clicked.connect(self._on_check_update)

        self.btn_apply = QPushButton("⬇ Tải && Cập nhật ngay")
        self.btn_apply.setObjectName("successBtn")
        self.btn_apply.setMinimumHeight(32)
        self.btn_apply.setEnabled(False)
        self.btn_apply.clicked.connect(self._on_apply_update)

        act_row.addWidget(self.btn_check, stretch=1)
        act_row.addWidget(self.btn_apply, stretch=1)
        lay.addLayout(act_row)

        self.chk_force_reinstall = QCheckBox("Cho phép tải lại ngay cả khi máy đang ở cùng số phiên bản")
        self.chk_force_reinstall.toggled.connect(self._refresh_apply_button_state)
        lay.addWidget(self.chk_force_reinstall)

        lay.addWidget(QLabel("Thông tin phiên bản & Nội dung cập nhật:"))
        self.txt_update_info = QPlainTextEdit()
        self.txt_update_info.setReadOnly(True)
        self.txt_update_info.setPlaceholderText(
            "Bấm '🔍 Kiểm tra bản mới' để kiểm tra phiên bản mới nhất trên GitHub..."
        )
        lay.addWidget(self.txt_update_info, stretch=1)
        return w

    def _build_admin_publish_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        note = QLabel(
            "Dành cho chủ Tool: Đẩy trực tiếp mã nguồn sạch lên GitHub KHÔNG CẦN CÀI GIT.\n"
            "Hệ thống tự động chặn đẩy dữ liệu cá nhân (data/, reports/, .xlsx, SĐT, Token)."
        )
        note.setWordWrap(True)
        note.setStyleSheet(
            "background:#FFFBEB; color:#92400E; border:1px solid #FDE68A; border-radius:6px; padding:6px 8px; font-size:11px;"
        )
        lay.addWidget(note)

        form = QFormLayout()
        form.setSpacing(6)

        self.txt_pub_repo = QLineEdit()
        self.txt_pub_repo.setPlaceholderText("VD: ten-github/zalotool")
        self.txt_pub_repo.editingFinished.connect(self._sync_repo_from_admin)
        form.addRow("Kho GitHub:", self.txt_pub_repo)

        ver_row = QHBoxLayout()
        self.txt_pub_version = QLineEdit()
        self.txt_pub_version.setMaximumWidth(140)
        self.txt_pub_version.setPlaceholderText("1.0.1")
        self.txt_pub_branch = QLineEdit()
        self.txt_pub_branch.setMaximumWidth(120)
        self.txt_pub_branch.setPlaceholderText("main")
        self.txt_pub_branch.editingFinished.connect(self._sync_repo_from_admin)
        ver_row.addWidget(self.txt_pub_version)
        ver_row.addWidget(QLabel("  Nhánh:"))
        ver_row.addWidget(self.txt_pub_branch)
        ver_row.addStretch()
        form.addRow("Phiên bản mới:", ver_row)

        ptok_row = QHBoxLayout()
        self.txt_pub_token = QLineEdit()
        self.txt_pub_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.txt_pub_token.setPlaceholderText("Dán GitHub Personal Access Token (quyền Contents: Read and write)")
        self.txt_pub_token.editingFinished.connect(self._sync_token_from_admin)
        btn_peye = QPushButton("👁")
        btn_peye.setFixedWidth(34)
        btn_peye.setCheckable(True)
        btn_peye.toggled.connect(
            lambda checked: self.txt_pub_token.setEchoMode(
                QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
            )
        )
        ptok_row.addWidget(self.txt_pub_token, stretch=1)
        ptok_row.addWidget(btn_peye)
        form.addRow("GitHub Token:", ptok_row)

        lay.addLayout(form)

        lay.addWidget(QLabel("Ghi chú cập nhật (hiện trên máy bạn bè khi kiểm tra bản mới):"))
        self.txt_pub_changelog = QPlainTextEdit()
        self.txt_pub_changelog.setMaximumHeight(90)
        self.txt_pub_changelog.setPlaceholderText(
            "VD: Sửa lỗi xóa hội thoại chặn người lạ, tối ưu tốc độ gửi ảnh..."
        )
        lay.addWidget(self.txt_pub_changelog)

        self.chk_create_release = QCheckBox("Đồng thời tạo GitHub Release (gắn thẻ vX.Y.Z)")
        self.chk_create_release.setChecked(True)
        lay.addWidget(self.chk_create_release)

        btn_row = QHBoxLayout()
        self.btn_publish = QPushButton("🚀 Đẩy bản cập nhật lên GitHub")
        self.btn_publish.setObjectName("primaryBtn")
        self.btn_publish.setMinimumHeight(34)
        self.btn_publish.clicked.connect(self._on_publish_github)

        self.btn_export_clean = QPushButton("📦 Xuất bản sạch gửi bạn bè")
        self.btn_export_clean.setMinimumHeight(34)
        self.btn_export_clean.clicked.connect(self._on_export_clean_archive)

        btn_row.addWidget(self.btn_publish, stretch=1)
        btn_row.addWidget(self.btn_export_clean, stretch=1)
        lay.addLayout(btn_row)

        guide = QLabel(
            "Cách làm 1 lần: (1) Vào github.com -> New repository (đặt tên VD: zalotool, chọn Public) "
            "-> (2) Vào Settings -> Developer settings -> Personal access tokens -> Fine-grained tokens -> "
            "chọn kho zalotool + cấp quyền Contents: Read and write -> (3) Dán tên kho & Token vào trên -> "
            "bấm 'Đẩy bản cập nhật lên GitHub' -> (4) Bấm 'Xuất bản sạch gửi bạn bè' (đã gắn sẵn link GitHub)."
        )
        guide.setWordWrap(True)
        guide.setStyleSheet("color:#475467; font-size:11px; padding-top:2px;")
        lay.addWidget(guide)
        return w

    def _load_initial_values(self) -> None:
        self.manifest = read_local_manifest(self.base_dir)
        eff_repo, eff_branch = resolve_effective_repo_and_branch(
            self.base_dir,
            settings_repo=self.settings.update_github_repo,
            settings_branch=self.settings.update_github_branch,
        )
        tok = (self.settings.update_github_token or "").strip()

        self.lbl_cur_version.setText(
            f"Phiên bản hiện tại: v{self.manifest.version}"
            + (f"  ({self.manifest.released_at})" if self.manifest.released_at else "")
        )
        self.txt_repo.setText(eff_repo)
        self.txt_branch.setText(eff_branch)
        self.txt_client_token.setText(tok)

        self.txt_pub_repo.setText(eff_repo)
        self.txt_pub_branch.setText(eff_branch)
        self.txt_pub_token.setText(tok)
        self.txt_pub_version.setText(
            self.manifest.version if not eff_repo else suggest_next_version(self.manifest.version)
        )
        if self.manifest.changelog:
            self.txt_update_info.setPlainText(
                f"Phiên bản đang cài: v{self.manifest.version}\n"
                f"Ngày phát hành: {self.manifest.released_at or '-'}\n"
                f"Kho GitHub: {eff_repo or '(Chưa cấu hình)'}\n\n"
                f"Ghi chú bản hiện tại:\n{self.manifest.changelog}"
            )

    def _persist_update_settings(self, repo: str, branch: str, token: str) -> None:
        self.settings.update_github_repo = repo.strip()
        self.settings.update_github_branch = branch.strip() or "main"
        self.settings.update_github_token = token.strip()
        try:
            self.store.save_settings(self.settings)
        except Exception:
            pass

    def _sync_repo_from_client(self) -> None:
        repo = self.txt_repo.text().strip()
        branch = self.txt_branch.text().strip() or "main"
        self.txt_pub_repo.setText(repo)
        self.txt_pub_branch.setText(branch)
        self._persist_update_settings(repo, branch, self.txt_client_token.text().strip())

    def _sync_repo_from_admin(self) -> None:
        repo = self.txt_pub_repo.text().strip()
        branch = self.txt_pub_branch.text().strip() or "main"
        self.txt_repo.setText(repo)
        self.txt_branch.setText(branch)
        self._persist_update_settings(repo, branch, self.txt_pub_token.text().strip())

    def _sync_token_from_client(self) -> None:
        tok = self.txt_client_token.text().strip()
        self.txt_pub_token.setText(tok)
        self._persist_update_settings(self.txt_repo.text().strip(), self.txt_branch.text().strip(), tok)

    def _sync_token_from_admin(self) -> None:
        tok = self.txt_pub_token.text().strip()
        self.txt_client_token.setText(tok)
        self._persist_update_settings(self.txt_pub_repo.text().strip(), self.txt_pub_branch.text().strip(), tok)

    def _set_busy(self, busy: bool, status_text: str = "") -> None:
        self.btn_check.setEnabled(not busy)
        self.btn_publish.setEnabled(not busy)
        self.btn_export_clean.setEnabled(not busy)
        self.btn_close.setEnabled(not busy)
        if busy:
            self.btn_apply.setEnabled(False)
        else:
            self._refresh_apply_button_state()
        if status_text:
            self.lbl_status.setText(status_text)

    def _refresh_apply_button_state(self) -> None:
        busy = self._active_thread is not None and self._active_thread.isRunning()
        can_apply = (
            not busy
            and self.last_check is not None
            and (self.last_check.has_update or self.chk_force_reinstall.isChecked())
        )
        self.btn_apply.setEnabled(can_apply)

    # ------------------------------------------------------------------
    # Client Tab Actions
    # ------------------------------------------------------------------
    def _on_check_update(self) -> None:
        repo_raw = self.txt_repo.text().strip()
        branch = self.txt_branch.text().strip() or "main"
        token = self.txt_client_token.text().strip()
        try:
            repo = normalize_github_repo(repo_raw)
        except UpdaterError as exc:
            QMessageBox.warning(self, "Thiếu kho GitHub", str(exc))
            return

        self.txt_repo.setText(repo)
        self.txt_pub_repo.setText(repo)
        self._persist_update_settings(repo, branch, token)

        self.progress.setRange(0, 0)  # indeterminate
        self._set_busy(True, f"Đang kiểm tra bản cập nhật mới từ GitHub ({repo} @ {branch})...")

        th = _CheckUpdateThread(self.base_dir, repo, branch, token)
        th.done_signal.connect(self._on_check_done)
        th.error_signal.connect(self._on_action_error)
        self._active_thread = th
        th.start()

    def _on_check_done(self, res: UpdateCheckResult) -> None:
        self.last_check = res
        self.progress.setRange(0, 100)
        self.progress.setValue(100)
        self._set_busy(False, res.message)

        badge = "🎉 ĐÃ CÓ PHIÊN BẢN MỚI!" if res.has_update else "✅ ĐANG DÙNG BẢN MỚI NHẤT"
        self.txt_update_info.setPlainText(
            f"{badge}\n"
            f"- Phiên bản máy bạn : v{res.current_version}\n"
            f"- Phiên bản GitHub  : v{res.latest_version}\n"
            f"- Ngày phát hành    : {res.released_at or '-'}\n"
            f"- Nguồn             : {res.repo} ({res.branch})\n\n"
            f"Nội dung cập nhật:\n{res.changelog}"
        )
        self._refresh_apply_button_state()

    def _on_apply_update(self) -> None:
        if self.last_check is None:
            return
        ans = QMessageBox.question(
            self,
            "Xác nhận cập nhật Tool",
            f"Cập nhật từ v{self.last_check.current_version} sang v{self.last_check.latest_version}?\n\n"
            "• Tự động sao lưu mã nguồn cũ vào thư mục reports/.\n"
            "• Giữ nguyên 100% Data khách hàng, Lịch sử, Cài đặt & Báo cáo của bạn.",
        )
        if ans != QMessageBox.StandardButton.Yes:
            return

        token = self.txt_client_token.text().strip()
        self.progress.setRange(0, 100)
        self.progress.setValue(5)
        self._set_busy(True, f"Đang tải và cài đặt phiên bản v{self.last_check.latest_version}...")

        th = _ApplyUpdateThread(self.base_dir, self.last_check, token)
        th.progress_signal.connect(self._on_progress)
        th.done_signal.connect(self._on_apply_done)
        th.error_signal.connect(self._on_action_error)
        self._active_thread = th
        th.start()

    def _on_apply_done(self, res: UpdateApplyResult) -> None:
        self.version_changed = True
        self.manifest = read_local_manifest(self.base_dir)
        self.lbl_cur_version.setText(
            f"Phiên bản hiện tại: v{self.manifest.version}"
            + (f"  ({self.manifest.released_at})" if self.manifest.released_at else "")
        )
        self.progress.setRange(0, 100)
        self.progress.setValue(100)
        self._set_busy(False, res.message)

        extra_pip = ""
        if res.requirements_changed:
            extra_pip = (
                "\n• Thư viện mới trong requirements.txt đã được tự động cài đặt."
                if res.pip_installed
                else "\n• Lưu ý: Có thư viện mới — hãy chạy lại '1_Cai_Dat_Moi_Truong.bat' nếu cần."
            )

        ans = QMessageBox.question(
            self,
            "Cập nhật thành công!",
            f"{res.message}\n"
            f"• Bản sao lưu cũ: {res.backup_dir}{extra_pip}\n\n"
            "Bạn có muốn khởi động lại Tool ngay để sử dụng phiên bản mới không?",
        )
        if ans == QMessageBox.StandardButton.Yes:
            self.restart_requested = True
            self.accept()

    # ------------------------------------------------------------------
    # Admin Publish Tab Actions
    # ------------------------------------------------------------------
    def _on_publish_github(self) -> None:
        repo_raw = self.txt_pub_repo.text().strip()
        branch = self.txt_pub_branch.text().strip() or "main"
        token = self.txt_pub_token.text().strip()
        new_ver = self.txt_pub_version.text().strip()
        changelog = self.txt_pub_changelog.toPlainText().strip()

        try:
            repo = normalize_github_repo(repo_raw)
        except UpdaterError as exc:
            QMessageBox.warning(self, "Thiếu kho GitHub", str(exc))
            return

        if not token:
            QMessageBox.warning(
                self,
                "Thiếu GitHub Token",
                "Vui lòng dán GitHub Personal Access Token (quyền Contents: Read and write) để đẩy bản mới lên GitHub.",
            )
            return

        self.txt_repo.setText(repo)
        self.txt_pub_repo.setText(repo)
        self.txt_client_token.setText(token)
        self._persist_update_settings(repo, branch, token)

        ans = QMessageBox.question(
            self,
            "Xác nhận đẩy bản cập nhật lên GitHub",
            f"Đẩy mã nguồn sạch phiên bản v{new_ver.lstrip('vV')} lên kho GitHub:\n"
            f"  {repo} (nhánh: {branch})\n\n"
            "• Tuyệt đối KHÔNG đẩy thư mục data/, reports/, SĐT hay Token của bạn.\n"
            "• Sau khi đẩy xong, tất cả máy tính khác bấm 'Cập nhật' sẽ nhận được ngay!",
        )
        if ans != QMessageBox.StandardButton.Yes:
            return

        self.progress.setRange(0, 100)
        self.progress.setValue(5)
        self._set_busy(True, f"Đang đẩy phiên bản v{new_ver.lstrip('vV')} lên GitHub ({repo})...")

        th = _PublishGitHubThread(
            base_dir=self.base_dir,
            repo=repo,
            token=token,
            new_version=new_ver,
            changelog=changelog,
            branch=branch,
            create_release=self.chk_create_release.isChecked(),
        )
        th.progress_signal.connect(self._on_progress)
        th.done_signal.connect(self._on_publish_done)
        th.error_signal.connect(self._on_action_error)
        self._active_thread = th
        th.start()

    def _on_publish_done(self, res: PublishResult) -> None:
        self.version_changed = True
        self.manifest = read_local_manifest(self.base_dir)
        self.lbl_cur_version.setText(
            f"Phiên bản hiện tại: v{self.manifest.version}"
            + (f"  ({self.manifest.released_at})" if self.manifest.released_at else "")
        )
        self.txt_pub_version.setText(suggest_next_version(self.manifest.version))
        self.progress.setRange(0, 100)
        self.progress.setValue(100)
        self._set_busy(False, f"Đã đẩy v{res.version} lên GitHub thành công!")

        QMessageBox.information(
            self,
            "Đẩy lên GitHub thành công!",
            f"{res.message}\n\n"
            f"Link GitHub: {res.release_url}\n"
            f"Mã Commit: {res.commit_sha[:10]}\n\n"
            "Mẹo: Nếu gửi cho máy MỚI CHƯA CÓ TOOL, bấm nút '📦 Xuất bản sạch gửi bạn bè' để tạo file nén đã gắn sẵn link GitHub này!",
        )

    def _on_export_clean_archive(self) -> None:
        repo_raw = self.txt_pub_repo.text().strip() or self.txt_repo.text().strip()
        branch = self.txt_pub_branch.text().strip() or "main"
        desktop = Path.home() / "Desktop"
        default_dst = str((desktop if desktop.is_dir() else self.base_dir) / "ZALOTOOL.rar")
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Lưu bản sạch ZALOTOOL gửi bạn bè",
            default_dst,
            "WinRAR (*.rar);;ZIP (*.zip)",
        )
        if not path:
            return
        try:
            out = export_clean_share_archive(
                base_dir=self.base_dir,
                output_path=Path(path),
                github_repo=repo_raw,
                branch=branch,
            )
            self.lbl_status.setText(f"Đã đóng gói bản sạch: {out}")
            QMessageBox.information(
                self,
                "Xuất bản sạch thành công",
                f"Đã tạo bản sạch KHÔNG chứa dữ liệu cá nhân tại:\n{out}\n\n"
                + (
                    f"Kho GitHub cập nhật gắn sẵn: {normalize_github_repo(repo_raw)}"
                    if repo_raw
                    else "Lưu ý: Chưa gắn tên kho GitHub (bạn có thể điền Kho GitHub trước rồi xuất lại để máy bạn bè tự nhận link cập nhật)."
                ),
            )
        except Exception as exc:
            QMessageBox.warning(self, "Lỗi xuất bản sạch", str(exc))

    def _on_progress(self, pct: int, msg: str) -> None:
        self.progress.setRange(0, 100)
        self.progress.setValue(max(0, min(100, pct)))
        self.lbl_status.setText(msg)

    def _on_action_error(self, err: str) -> None:
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self._set_busy(False, f"Lỗi: {err}")
        QMessageBox.warning(self, "Thông báo cập nhật", err)

    def closeEvent(self, event) -> None:
        if self._active_thread is not None and self._active_thread.isRunning():
            self._active_thread.wait(3000)
        super().closeEvent(event)
