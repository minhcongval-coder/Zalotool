"""Dialog to diagnose Zalo PC UIA connection and optionally calibrate anchor points."""

from __future__ import annotations

import ctypes
import sys
import threading
from typing import Dict, List

from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtWidgets import (
    QDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from core.win32_input import VK_F8, get_cursor_pos, get_window_rect
from core.zalo_driver import ZaloDriver, uia_com_scope

IS_WINDOWS = sys.platform == "win32"
IS_MACOS = sys.platform == "darwin"
user32 = ctypes.WinDLL("user32", use_last_error=True) if IS_WINDOWS else None


CALIBRATION_TARGETS = [
    ("add_friend_btn", "Nút 'Thêm bạn' (cạnh ô Tìm kiếm)", "Mở Zalo -> đưa chuột vào icon Thêm bạn (+👤) -> bấm phím F8"),
    ("filter_label_btn", "Nút lọc 'Phân loại' (danh sách chat)", "Đưa chuột vào chữ 'Phân loại ▾' phía trên danh sách chat -> bấm phím F8"),
    ("chat_label_btn", "Nút thẻ 'Phân loại' (trong khung chat)", "Mở 1 đoạn chat -> đưa chuột vào icon Phân loại dưới tên khách -> bấm phím F8"),
    ("chat_header_avatar", "Avatar đầu khung chat (mở hồ sơ)", "Mở 1 đoạn chat -> đưa chuột vào ảnh đại diện góc trên khung chat -> bấm phím F8"),
]


class CalibrationDialog(QDialog):
    """Allows live testing of Zalo connection and optional F8 coordinate calibration."""

    def __init__(self, zalo_exe_path: str, calibration: Dict[str, List[float]], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Kiểm tra & Hiệu chỉnh giao diện Zalo PC")
        self.setMinimumWidth(640)
        self.zalo_exe_path = zalo_exe_path
        self.calibration: Dict[str, List[float]] = {k: list(v) for k, v in (calibration or {}).items()}
        self._active_key: str | None = None
        self._active_hwnd: int = 0

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(80)
        self._poll_timer.timeout.connect(self._poll_f8)

        self._build_ui()
        self._refresh_labels()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        intro = QLabel(
            "Tool tự động nhận diện nút bấm trên Zalo PC bằng Windows UI Automation.\n"
            "Bạn chỉ cần hiệu chỉnh thủ công bằng phím F8 nếu giao diện Zalo của bạn bị lệch hoặc thay đổi vị trí."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        # Connection test box
        conn_box = QGroupBox("1. Kiểm tra kết nối Zalo PC")
        conn_lay = QVBoxLayout(conn_box)
        self.lbl_conn_status = QLabel("Chưa kiểm tra.")
        self.lbl_conn_status.setWordWrap(True)
        btn_test = QPushButton("Kiểm tra kết nối Zalo ngay")
        btn_test.clicked.connect(self._run_connection_test)
        conn_lay.addWidget(self.lbl_conn_status)
        conn_lay.addWidget(btn_test)
        layout.addWidget(conn_box)

        # Calibration box
        cal_box = QGroupBox("2. Hiệu chỉnh tọa độ tương đối (tùy chọn)")
        grid = QGridLayout(cal_box)
        self._value_labels: Dict[str, QLabel] = {}

        for row, (key, title, tip) in enumerate(CALIBRATION_TARGETS):
            lbl_title = QLabel(f"<b>{title}</b><br><span style='color:#667085;font-size:11px'>{tip}</span>")
            lbl_title.setWordWrap(True)
            lbl_val = QLabel("Tự động (Mặc định)")
            self._value_labels[key] = lbl_val

            btn_cap = QPushButton("Bắt bằng F8")
            btn_cap.clicked.connect(lambda _chk=False, k=key, t=title: self._start_capture(k, t))
            btn_clr = QPushButton("Xóa")
            btn_clr.clicked.connect(lambda _chk=False, k=key: self._clear_key(k))

            grid.addWidget(lbl_title, row, 0)
            grid.addWidget(lbl_val, row, 1)
            grid.addWidget(btn_cap, row, 2)
            grid.addWidget(btn_clr, row, 3)

        self.lbl_capture_hint = QLabel("")
        self.lbl_capture_hint.setStyleSheet("color: #0068FF; font-weight: bold;")
        grid.addWidget(self.lbl_capture_hint, len(CALIBRATION_TARGETS), 0, 1, 4)
        layout.addWidget(cal_box)

        # Footer
        foot = QHBoxLayout()
        btn_reset = QPushButton("Đặt lại tất cả mặc định")
        btn_reset.clicked.connect(self._reset_all)
        btn_save = QPushButton("Lưu cấu hình")
        btn_save.setStyleSheet("background-color:#0068FF;color:white;font-weight:bold;padding:6px 18px;border-radius:6px;")
        btn_save.clicked.connect(self.accept)
        btn_cancel = QPushButton("Đóng")
        btn_cancel.clicked.connect(self.reject)
        foot.addWidget(btn_reset)
        foot.addStretch()
        foot.addWidget(btn_cancel)
        foot.addWidget(btn_save)
        layout.addLayout(foot)

    def _refresh_labels(self) -> None:
        for key, _title, _tip in CALIBRATION_TARGETS:
            val = self.calibration.get(key)
            if val and len(val) == 2:
                self._value_labels[key].setText(f"({val[0]:.3f}, {val[1]:.3f})")
            else:
                self._value_labels[key].setText("Tự động (UIA)")

    def _run_in_uia_thread(self, fn):
        """Run a short UIA probe on a clean MTA worker thread to keep Qt main STA untouched."""
        outcome: Dict[str, object] = {}

        def _worker() -> None:
            with uia_com_scope():
                drv = ZaloDriver(zalo_exe_path=self.zalo_exe_path, calibration=self.calibration)
                try:
                    outcome["value"] = fn(drv)
                except Exception as exc:
                    outcome["error"] = exc
                finally:
                    drv.release_uia_objects()

        t = threading.Thread(target=_worker, daemon=True)
        t.start()
        t.join(timeout=25.0)
        if t.is_alive():
            raise TimeoutError("Hết thời gian chờ kết nối tới cửa sổ Zalo PC.")
        if "error" in outcome:
            raise outcome["error"]  # type: ignore[misc]
        return outcome.get("value")

    def _run_connection_test(self) -> None:
        try:
            info = self._run_in_uia_thread(lambda drv: drv.test_connection())
            self._active_hwnd = info["hwnd"]
            self.lbl_conn_status.setText(
                f"✅ Đã kết nối Zalo PC (HWND={hex(info['hwnd'])}, DPI={info['dpi_scale']}x, "
                f"Kích thước={info['rect'][2]-info['rect'][0]}x{info['rect'][3]-info['rect'][1]})\n"
                f"• UIA Nodes quét được: {info['uia_nodes']}\n"
                f"• Ô Tìm kiếm: {'OK' if info['search_box_found'] else 'Dùng phím tắt Ctrl+F'} | "
                f"Nút Thêm bạn: {'OK' if info['add_friend_btn_found'] else 'Dùng neo cạnh Tìm kiếm'} | "
                f"Bộ lọc Phân loại: {'OK' if info['label_filter_found'] else 'Dùng neo/menu'}"
            )
        except Exception as exc:
            self.lbl_conn_status.setText(f"❌ Chưa kết nối được: {exc}")

    def _start_capture(self, key: str, title: str) -> None:
        try:
            def _probe(drv: ZaloDriver) -> int:
                drv.ensure_zalo_ready()
                return drv._hwnd

            self._active_hwnd = int(self._run_in_uia_thread(_probe))
        except Exception as exc:
            QMessageBox.warning(self, "Chưa mở Zalo", str(exc))
            return

        self._active_key = key
        self.lbl_capture_hint.setText(f"⏳ Đang chờ bấm F8 cho: {title}...")
        self._poll_timer.start()

    def _poll_f8(self) -> None:
        if not self._active_key or not self._active_hwnd:
            self._poll_timer.stop()
            return
        pressed = False
        if IS_WINDOWS and user32 is not None:
            pressed = bool(user32.GetAsyncKeyState(VK_F8) & 0x8000)
        elif IS_MACOS:
            from core.macos_input import mac_is_f8_pressed

            pressed = mac_is_f8_pressed()
        if pressed:
            self._poll_timer.stop()
            if IS_MACOS:
                from core.macos_input import find_macos_zalo_window, mac_get_cursor_pos

                x, y = mac_get_cursor_pos()
                found = find_macos_zalo_window()
                l, t, r, b = found[2] if found else (0, 0, 1280, 800)
            else:
                x, y = get_cursor_pos()
                l, t, r, b = get_window_rect(self._active_hwnd)
            w = max(1, r - l)
            h = max(1, b - t)
            rx = round((x - l) / w, 4)
            ry = round((y - t) / h, 4)
            self.calibration[self._active_key] = [rx, ry]
            self.lbl_capture_hint.setText(f"✅ Đã lưu tọa độ tương đối ({rx:.3f}, {ry:.3f}) cho {self._active_key}!")
            self._active_key = None
            self._refresh_labels()
            self.raise_()
            self.activateWindow()

    def _clear_key(self, key: str) -> None:
        self.calibration.pop(key, None)
        self._refresh_labels()

    def _reset_all(self) -> None:
        self.calibration.clear()
        self._refresh_labels()
        self.lbl_capture_hint.setText("Đã đặt lại tất cả về chế độ Tự động.")

    def closeEvent(self, event) -> None:
        self._poll_timer.stop()
        super().closeEvent(event)
