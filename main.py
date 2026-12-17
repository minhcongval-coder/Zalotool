"""Entry point for TOOL ZALO CÁ NHÂN."""

from __future__ import annotations

import ctypes
import faulthandler
import sys
import threading
import traceback
from pathlib import Path

# Enable Per-Monitor DPI awareness before Qt initializes
try:
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

from PyQt6.QtWidgets import QApplication, QMessageBox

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


def main() -> int:
    base_dir = Path(__file__).resolve().parent
    log_dir = base_dir / "reports"
    _install_crash_hooks(log_dir)

    app = QApplication(sys.argv)
    app.setApplicationName("TOOL ZALO CÁ NHÂN")

    try:
        win = MainWindow(base_dir=base_dir)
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
