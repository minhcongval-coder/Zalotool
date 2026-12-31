"""Entry point for TOOL ZALO CÁ NHÂN."""

from __future__ import annotations

import ctypes
import faulthandler
import sys
import threading
import traceback
from pathlib import Path
from typing import Optional, Tuple

# Enable Per-Monitor DPI awareness on Windows before Qt initializes
if sys.platform == "win32":
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox

from core.auth_manager import (
    DEFAULT_GITHUB_REPO,
    LocalAuthSession,
    RemoteAuthConfig,
    is_owner_master_edition,
    load_local_session,
    validate_session_online,
)
from core.campaign_store import DataStore
from core.updater import read_local_manifest, resolve_effective_repo_and_branch
from ui.login_dialog import LoginDialog
from ui.main_window import MainWindow


def _install_crash_hooks(log_dir: Path) -> None:
    """Record unexpected Python/thread/native faults to reports/crash.log instead of dying silently under pythonw."""
    log_dir.mkdir(parents=True, exist_ok=True)
    crash_path = log_dir / "crash.log"
    native_path = log_dir / "native_crash.log"

    try:
        native_fh = native_path.open("a", encoding="utf-8")
        faulthandler.enable(file=native_fh, all_threads=True)
    except Exception:
        pass

    def _log_exc(prefix: str, exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            return
        err = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        try:
            with crash_path.open("a", encoding="utf-8") as f:
                f.write(f"\n=== {prefix} ===\n{err}\n")
        except Exception:
            pass

    sys.excepthook = lambda et, ev, tb: _log_exc("UNHANDLED EXCEPTION", et, ev, tb)
    threading.excepthook = lambda args: _log_exc(
        f"THREAD EXCEPTION ({args.thread.name if args.thread else 'unknown'})",
        args.exc_type,
        args.exc_value,
        args.exc_traceback,
    )


def _authenticate_before_launch(
    base_dir: Path,
) -> Tuple[bool, Optional[LocalAuthSession], Optional[RemoteAuthConfig], str]:
    """Enforce online account login on all non-master installations (fresh or updated from GitHub)."""
    if is_owner_master_edition(base_dir):
        return True, None, None, ""

    store = DataStore(base_dir / "data")
    settings = store.load_settings()
    manifest = read_local_manifest(base_dir)
    eff_repo, _ = resolve_effective_repo_and_branch(
        base_dir,
        settings_repo=settings.update_github_repo,
        settings_branch=settings.update_github_branch,
    )
    repo = eff_repo or DEFAULT_GITHUB_REPO
    tok = (settings.update_github_token or "").strip()

    notice_msg = ""
    prefill_user = ""
    saved = load_local_session(base_dir)
    if saved is not None:
        prefill_user = saved.username
        chk = validate_session_online(
            base_dir=base_dir,
            github_repo=repo,
            session=saved,
            app_version=manifest.version,
            token=tok,
            send_resume_ping=True,
        )
        if chk.valid and chk.session is not None:
            return True, chk.session, chk.remote_config, chk.etag
        if chk.status in ("password_changed", "blocked", "network_error") and chk.message:
            notice_msg = chk.message

    dlg = LoginDialog(
        base_dir=base_dir,
        github_repo=repo,
        token=tok,
        notice_message=notice_msg,
        prefill_username=prefill_user,
    )
    if dlg.exec() != QDialog.DialogCode.Accepted or dlg.authenticated_session is None:
        return False, None, None, ""

    return True, dlg.authenticated_session, dlg.remote_config, dlg.remote_etag


def main() -> int:
    base_dir = Path(__file__).resolve().parent
    log_dir = base_dir / "reports"
    _install_crash_hooks(log_dir)

    app = QApplication(sys.argv)
    app.setApplicationName("TOOL ZALO CÁ NHÂN")

    try:
        allowed, auth_session, remote_cfg, remote_etag = _authenticate_before_launch(base_dir)
        if not allowed:
            return 0
        win = MainWindow(
            base_dir=base_dir,
            auth_session=auth_session,
            remote_auth_config=remote_cfg,
            remote_auth_etag=remote_etag,
        )
        win.show()
        return app.exec()
    except Exception:
        err = traceback.format_exc()
        log_dir.mkdir(parents=True, exist_ok=True)
        (log_dir / "crash.log").write_text(err, encoding="utf-8")
        QMessageBox.critical(None, "Lỗi khởi động", f"Đã xảy ra lỗi:\n{err}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
