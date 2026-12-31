"""Message templating (with Spintax), campaign settings, and sent-history store."""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
import threading
import time
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from core.vn_parser import CustomerRecord, render_alias_template

SPINTAX_RE = re.compile(r"\[([^\[\]|]+(?:\|[^\[\]|]+)+)\]")
SUPPORTED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
MAX_IMAGES_PER_MESSAGE = 6


def list_images_in_folder(folder_path: str | Path) -> List[Path]:
    """Return sorted list of supported image files inside folder_path (or [file] if a single image file)."""
    raw = str(folder_path or "").strip()
    if not raw:
        return []
    try:
        p = Path(raw)
        if not p.exists():
            return []
        if p.is_file():
            return [p] if p.suffix.lower() in SUPPORTED_IMAGE_EXTENSIONS else []
        if not p.is_dir():
            return []
        files = [
            item for item in p.iterdir()
            if item.is_file()
            and not item.name.startswith(".")
            and item.suffix.lower() in SUPPORTED_IMAGE_EXTENSIONS
        ]
        return sorted(files, key=lambda item: item.name.lower())
    except OSError:
        return []


def select_images_from_folder(
    folder_path: str | Path,
    max_images: int = MAX_IMAGES_PER_MESSAGE,
    rng: Optional[random.Random] = None,
) -> List[Path]:
    """Select all images in folder if <= max_images, else random sample of max_images."""
    images = list_images_in_folder(folder_path)
    if max_images <= 0 or not images:
        return []
    if len(images) <= max_images:
        return images
    picker = rng or random
    return picker.sample(images, max_images)


def render_spintax(text: str, rng: Optional[random.Random] = None) -> str:
    """Resolve [opt1|opt2|opt3] blocks randomly for natural message variation."""
    r = rng or random
    out = text
    for _ in range(5):
        new_out = SPINTAX_RE.sub(lambda m: r.choice(m.group(1).split("|")), out)
        if new_out == out:
            break
        out = new_out
    return out


TOKEN_PATTERN = r"\{(?:ho_ten|ten|ten_zalo|danh_xung|gioi_tinh|sdt|ma_can|ghi_chu|nha_mang)\}"


def render_message(
    template: str,
    customer: CustomerRecord,
    use_spintax: bool = True,
    zalo_name: str = "",
) -> str:
    """Render personalized message cleanly synced with customer data ({gioi_tinh}, {ten_zalo}, {ma_can}, {ten}, {ho_ten}, ...)."""
    text = render_spintax(template) if use_spintax else template

    # Normalize accidental glued tokens/text like '{gioi_tinh}{ten}thông' -> '{gioi_tinh} {ten} thông'
    text = re.sub(rf"({TOKEN_PATTERN})(?=\{{)", r"\1 ", text)
    text = re.sub(rf"({TOKEN_PATTERN})(?=[A-Za-zÀ-ỹ0-9])", r"\1 ", text)
    text = re.sub(rf"(?<=[A-Za-zÀ-ỹ0-9])({TOKEN_PATTERN})", r" \1", text)

    raw_full = (customer.full_name or "").strip()
    raw_first = (customer.first_name or "").strip()
    raw_zalo = (zalo_name or "").strip() or (getattr(customer, "zalo_name", "") or "").strip()
    salutation = (customer.salutation or "").strip() or "Anh/Chị"
    has_name = bool(raw_full)
    effective_zalo = raw_zalo or raw_full

    sal_tok = r"\{(?:danh_xung|gioi_tinh)\}"

    # Smart handling of combined '{gioi_tinh}/{danh_xung} + {ten}/{ho_ten}'
    if not has_name:
        text = re.sub(rf"{sal_tok}[ \t]*\{{(?:ten|ho_ten)\}}", salutation, text)
        full_name = salutation
        first_name = salutation
    else:
        full_name = raw_full
        first_name = raw_first or raw_full

        # Avoid 'Chị Chị Lan' when full_name already starts with salutation
        if full_name.lower().startswith(salutation.lower() + " ") or full_name.lower() == salutation.lower():
            combined_full = full_name
        else:
            combined_full = f"{salutation} {full_name}"

        if first_name.lower() == salutation.lower():
            combined_first = salutation
        else:
            combined_first = f"{salutation} {first_name}"

        text = re.sub(rf"{sal_tok}[ \t]*\{{ho_ten\}}", lambda _m: combined_full, text)
        text = re.sub(rf"{sal_tok}[ \t]*\{{ten\}}", lambda _m: combined_first, text)

    # Smart handling of combined '{gioi_tinh}/{danh_xung} {ten_zalo}'
    if not effective_zalo:
        text = re.sub(rf"{sal_tok}[ \t]*\{{ten_zalo\}}", salutation, text)
        resolved_zalo = salutation
    else:
        resolved_zalo = effective_zalo
        if resolved_zalo.lower().startswith(salutation.lower() + " ") or resolved_zalo.lower() == salutation.lower():
            combined_zalo = resolved_zalo
        else:
            combined_zalo = f"{salutation} {resolved_zalo}"
        text = re.sub(rf"{sal_tok}[ \t]*\{{ten_zalo\}}", lambda _m: combined_zalo, text)

    replacements = {
        "{ho_ten}": full_name,
        "{ten}": first_name,
        "{ten_zalo}": resolved_zalo,
        "{danh_xung}": salutation,
        "{gioi_tinh}": salutation,
        "{sdt}": customer.phone,
        "{ma_can}": (customer.unit_code or "").strip(),
        "{ghi_chu}": (customer.note or "").strip(),
        "{nha_mang}": (customer.carrier or "").strip(),
    }
    for k, v in replacements.items():
        text = text.replace(k, v)

    # Clean double spaces created when optional fields like {ghi_chu} are empty, keeping newlines intact
    lines = [re.sub(r"[ \t]{2,}", " ", ln).rstrip() for ln in text.splitlines()]
    return "\n".join(lines).strip()


DEFAULT_TEMPLATES = [
    {
        "name": "Chăm sóc & Giới thiệu thông tin",
        "content": (
            "[Chào|Em chào|Xin chào] {gioi_tinh} {ten},\n"
            "Bên em xin gửi tới {gioi_tinh} thông tin ưu đãi & hỗ trợ mới nhất dành riêng cho khách hàng ({sdt}).\n"
            "Nếu {gioi_tinh} cần tư vấn thêm, nhắn lại giúp em nhé ạ!"
        ),
        "friend_greeting": "Em chào {gioi_tinh} {ten}, em xin phép kết bạn để tiện gửi thông tin hỗ trợ cho mình nhé!",
    },
    {
        "name": "Gửi thông báo / Cập nhật khách cũ",
        "content": (
            "Dạ [em chào|xin chào] {gioi_tinh} {ho_ten},\n"
            "Em gửi {gioi_tinh} thông tin cập nhật mới nhất bên em ạ.\n"
            "Chúc {gioi_tinh} một ngày làm việc hiệu quả!"
        ),
        "friend_greeting": "Chào {gioi_tinh} {ten}, kết bạn Zalo để em tiện hỗ trợ thông tin nhanh hơn ạ!",
    },
    {
        "name": "Mời nhận tài liệu / Báo giá",
        "content": (
            "[Em chào|Chào] {gioi_tinh} {ten} ạ,\n"
            "Em vừa gửi thông tin chi tiết theo yêu cầu của {gioi_tinh}. "
            "Nhờ {gioi_tinh} kiểm tra giúp em và phản hồi nếu cần điều chỉnh thêm nhé!"
        ),
        "friend_greeting": "Em là nhân viên hỗ trợ, xin phép kết bạn với {gioi_tinh} {ten} ạ!",
    },
]

DEFAULT_TEMPLATE_NAMES: Tuple[str, ...] = tuple(t["name"] for t in DEFAULT_TEMPLATES)
_DEFAULT_TEMPLATE_NAME_SET = {
    unicodedata.normalize("NFC", name).strip().lower() for name in DEFAULT_TEMPLATE_NAMES
}


def is_default_template_name(name: str) -> bool:
    """Return True if name matches any of the 3 protected initial default templates."""
    return unicodedata.normalize("NFC", str(name or "")).strip().lower() in _DEFAULT_TEMPLATE_NAME_SET


def is_default_template(template: Optional[Dict[str, object]]) -> bool:
    """Return True if template dict is one of the 3 protected initial default templates."""
    if not isinstance(template, dict):
        return False
    if template.get("is_default") is True:
        return True
    return is_default_template_name(str(template.get("name") or ""))


def ensure_default_templates(templates: Optional[List[Dict[str, str]]]) -> List[Dict[str, str]]:
    """Guarantee the 3 initial default templates always stay intact at indices 0..2,
    followed by user-saved custom templates in their original order."""
    raw_list = [dict(t) for t in (templates or []) if isinstance(t, dict) and str(t.get("name") or "").strip()]

    existing_defaults: Dict[str, Dict[str, str]] = {}
    custom: List[Dict[str, str]] = []
    seen_custom = set()

    for item in raw_list:
        name = unicodedata.normalize("NFC", str(item.get("name") or "")).strip()
        low = name.lower()
        if low in _DEFAULT_TEMPLATE_NAME_SET:
            if low not in existing_defaults:
                existing_defaults[low] = {
                    "name": name,
                    "content": str(item.get("content") or ""),
                    "friend_greeting": str(item.get("friend_greeting") or ""),
                }
        else:
            if low in seen_custom:
                continue
            seen_custom.add(low)
            cleaned: Dict[str, str] = {
                "name": name,
                "content": str(item.get("content") or ""),
                "friend_greeting": str(item.get("friend_greeting") or ""),
            }
            if "image_folder" in item:
                cleaned["image_folder"] = str(item.get("image_folder") or "").strip()
            custom.append(cleaned)

    defaults_out: List[Dict[str, str]] = []
    for base_tpl in DEFAULT_TEMPLATES:
        low = base_tpl["name"].strip().lower()
        if low in existing_defaults:
            defaults_out.append(existing_defaults[low])
        else:
            defaults_out.append(dict(base_tpl))

    return defaults_out + custom


def ensure_phone_in_alias_template(template: str) -> str:
    """Guarantee alias template always saves BOTH customer name and phone number while preserving user order (incl. {ma_can})."""
    tpl = (template or "").strip()
    if not tpl:
        return "{ten_zalo} - {sdt}"
    has_name = "{ho_ten}" in tpl or "{ten}" in tpl or "{ten_zalo}" in tpl
    has_phone = "{sdt}" in tpl
    if not has_name and not has_phone:
        if "{ma_can}" in tpl:
            return f"{{ten_zalo}} - {{sdt}} - {tpl}"
        return "{ten_zalo} - {sdt}"
    if not has_phone:
        tpl = f"{tpl} - {{sdt}}"
    if not has_name:
        tpl = f"{{ten_zalo}} - {tpl}"
    return tpl


_INVALID_ZALO_ALIAS_NAMES = {
    "zalo",
    "danh sách bạn bè",
    "danh sách nhóm",
    "lời mời kết bạn",
    "thông tin tài khoản",
    "thông tin cá nhân",
    "thêm bạn",
    "người lạ",
    "tìm kiếm",
}


def format_zalo_alias(
    zalo_display_name: str,
    customer: CustomerRecord,
    template: str = "{ho_ten} - {sdt}",
    max_len: int = 40,
) -> str:
    """Format contact alias prioritizing customer's real Zalo name in exact user-selected order (e.g. 'Tên Zalo - SĐT - Mã căn')."""
    tpl = ensure_phone_in_alias_template(template)
    phone = (customer.phone or "").strip()
    unit_code = (customer.unit_code or "").strip()

    # Priority 1: Customer's real Zalo display name (cleaning duplicate phone/unit_code if already embedded)
    zname = " ".join((zalo_display_name or "").split()).strip()
    if zname and zname.lower() not in _INVALID_ZALO_ALIAS_NAMES and any(ch.isalpha() for ch in zname):
        if phone:
            # Remove duplicate phone from end/start of Zalo name so we don't produce 'Nguyễn An 0912345678 - 0912345678'
            compact_phone = "".join(ch for ch in phone if ch.isdigit())
            cleaned = re.sub(rf"[\s\-._()]*{re.escape(compact_phone)}[\s\-._()]*", " ", zname).strip(" -._()")
            zname = " ".join(cleaned.split()) if (cleaned and any(ch.isalpha() for ch in cleaned)) else ""
        if zname and unit_code and len(unit_code) >= 3 and "{ma_can}" in tpl:
            cleaned_u = re.sub(
                rf"[\s\-._()]*{re.escape(unit_code)}[\s\-._()]*",
                " ",
                zname,
                flags=re.IGNORECASE,
            ).strip(" -._()")
            if cleaned_u and any(ch.isalpha() for ch in cleaned_u):
                zname = " ".join(cleaned_u.split())
    else:
        zname = ""

    preferred_name = zname or (customer.full_name or "").strip() or "Khách hàng"
    preferred_first = preferred_name.split()[-1] if preferred_name.split() else "Khách"

    return render_alias_template(
        template=tpl,
        name_full=preferred_name,
        name_first=preferred_first,
        salutation=customer.salutation or "Anh/Chị",
        phone=phone,
        unit_code=unit_code,
        note=customer.note or "",
        max_len=max_len,
    )


def _write_json_atomic(path: Path, payload: object) -> None:
    """Write JSON atomically via temp file + os.replace with retry for transient Windows file locks."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    tmp.write_text(text, encoding="utf-8")
    last_exc: Optional[Exception] = None
    for attempt in range(6):
        try:
            os.replace(tmp, path)
            return
        except PermissionError as exc:
            last_exc = exc
            time.sleep(0.03 * (attempt + 1))
    try:
        if tmp.exists():
            tmp.unlink()
    except Exception:
        pass
    if last_exc is not None:
        raise last_exc


@dataclass
class CampaignState:
    """Persistent checkpoint tracking exact resume cursor across interruptions/restarts."""

    dataset_id: str = ""
    source_name: str = ""
    source_path: str = ""
    total_customers: int = 0
    next_index: int = 0
    row_statuses: Dict[str, Dict[str, str]] = field(default_factory=dict)
    updated_at: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "CampaignState":
        valid = {k: v for k, v in (data or {}).items() if k in cls.__dataclass_fields__}
        st = cls(**valid)
        if not isinstance(st.row_statuses, dict):
            st.row_statuses = {}
        st.next_index = max(0, int(st.next_index or 0))
        st.total_customers = max(0, int(st.total_customers or 0))
        return st


def detect_zalo_exe_path() -> str:
    """Dynamically locate Zalo Desktop on Windows (Zalo.exe) OR macOS (/Applications/Zalo.app)."""
    import sys as _sys

    if _sys.platform == "darwin":
        for cand in (
            Path("/Applications/Zalo.app"),
            Path.home() / "Applications" / "Zalo.app",
        ):
            try:
                if cand.exists():
                    return str(cand)
            except Exception:
                continue
        return "/Applications/Zalo.app"

    candidates: List[Path] = []
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app:
        candidates.append(Path(local_app) / "Programs" / "Zalo" / "Zalo.exe")
    candidates.extend([
        Path.home() / "AppData" / "Local" / "Programs" / "Zalo" / "Zalo.exe",
        Path(r"C:\Program Files (x86)\Zalo\Zalo.exe"),
        Path(r"C:\Program Files\Zalo\Zalo.exe"),
    ])
    for cand in candidates:
        try:
            if cand.is_file():
                return str(cand)
        except Exception:
            continue
    return str(candidates[0])


@dataclass
class CampaignSettings:
    interval_minutes: float = 2.0
    jitter_seconds: int = 15
    batch_pause_enabled: bool = True
    batch_size: int = 10
    batch_pause_minutes: float = 5.0
    max_per_run: int = 0  # 0 = Chạy liên tục hết danh sách (Không giới hạn)
    hourly_repeat_enabled: bool = False  # Lặp theo khung giờ Zalo (VD: 8h -> 9h -> 10h...)
    hourly_quota: int = 50  # Số data khách xử lý tối đa mỗi khung giờ trước khi nghỉ chờ đầu giờ sau
    auto_wait_midnight_on_daily_limit: bool = True  # Tự nghỉ đến 00:00 ngày sau khi Zalo giới hạn tìm kiếm ngày
    enable_label: bool = True
    label_name: str = ""
    enable_add_friend: bool = True
    friend_greeting_template: str = "Em chào {danh_xung} {ten}, em xin phép kết bạn để tiện gửi thông tin hỗ trợ cho mình nhé!"
    enable_save_alias: bool = True
    alias_template: str = "{ten_zalo} - {sdt}"
    skip_already_sent_history: bool = True
    skip_if_already_friend: bool = False
    background_mode: bool = True
    auto_report_my_documents: bool = True  # Tự động gửi báo cáo vào 'My Documents' / 'Cloud của tôi' khi xong hoặc chạm giới hạn 00:00
    dry_run: bool = False
    image_folder: str = ""
    last_import_dir: str = ""
    selected_template_name: str = ""
    default_salutation: str = "Anh/Chị"
    zalo_exe_path: str = field(default_factory=detect_zalo_exe_path)
    calibration: Dict[str, List[float]] = field(default_factory=dict)
    update_github_repo: str = ""
    update_github_branch: str = "main"
    update_github_token: str = ""


class DataStore:
    """Manages templates, settings, calibration, sent-history, checkpoint state, and saved contacts."""

    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.settings_path = self.data_dir / "settings.json"
        self.templates_path = self.data_dir / "templates.json"
        self.history_path = self.data_dir / "history.json"
        self.labels_cache_path = self.data_dir / "zalo_labels.json"
        self.active_customers_path = self.data_dir / "active_customers.json"
        self.campaign_state_path = self.data_dir / "campaign_state.json"
        self.checkpoints_index_path = self.data_dir / "dataset_checkpoints.json"
        self.saved_contacts_path = self.data_dir / "saved_contacts.json"
        self.blocked_strangers_path = self.data_dir / "blocked_strangers.json"
        self.zalo_check_cache_path = self.data_dir / "zalo_check_cache.json"

    def load_settings(self) -> CampaignSettings:
        if not self.settings_path.exists():
            s = CampaignSettings()
            self.save_settings(s)
            return s
        try:
            raw = json.loads(self.settings_path.read_text(encoding="utf-8"))
            valid_fields = {k: v for k, v in raw.items() if k in CampaignSettings.__dataclass_fields__}
            # Migrate legacy single-file image_path -> parent image_folder automatically
            if not valid_fields.get("image_folder") and raw.get("image_path"):
                try:
                    legacy = Path(str(raw["image_path"]))
                    if legacy.is_dir():
                        valid_fields["image_folder"] = str(legacy)
                    elif legacy.parent.is_dir():
                        valid_fields["image_folder"] = str(legacy.parent)
                except OSError:
                    pass
            s = CampaignSettings(**valid_fields)
            # Mandatory: saving Customer Name + Phone is always enforced
            s.enable_save_alias = True
            s.alias_template = ensure_phone_in_alias_template(s.alias_template)
            s.hourly_quota = max(1, int(s.hourly_quota or 50))
            try:
                zalo_ok = bool(s.zalo_exe_path) and Path(s.zalo_exe_path).is_file()
            except OSError:
                zalo_ok = False
            if not zalo_ok:
                detected = detect_zalo_exe_path()
                try:
                    detected_ok = Path(detected).is_file()
                except OSError:
                    detected_ok = False
                if detected_ok or not s.zalo_exe_path:
                    s.zalo_exe_path = detected
            return s
        except Exception:
            return CampaignSettings()

    def save_settings(self, settings: CampaignSettings) -> None:
        settings.enable_save_alias = True
        settings.alias_template = ensure_phone_in_alias_template(settings.alias_template)
        settings.hourly_quota = max(1, int(settings.hourly_quota or 50))
        _write_json_atomic(self.settings_path, asdict(settings))

    def load_templates(self) -> List[Dict[str, str]]:
        if not self.templates_path.exists():
            defaults = ensure_default_templates(DEFAULT_TEMPLATES)
            self.save_templates(defaults)
            return defaults
        try:
            data = json.loads(self.templates_path.read_text(encoding="utf-8"))
            if isinstance(data, list) and data:
                return ensure_default_templates(data)
        except Exception:
            pass
        return ensure_default_templates(DEFAULT_TEMPLATES)

    def save_templates(self, templates: List[Dict[str, str]]) -> List[Dict[str, str]]:
        normalized = ensure_default_templates(templates)
        _write_json_atomic(self.templates_path, normalized)
        return normalized

    def add_template(
        self,
        templates: List[Dict[str, str]],
        name: str,
        content: str,
        friend_greeting: str = "",
        image_folder: Optional[str] = None,
    ) -> Tuple[List[Dict[str, str]], int]:
        """Add a new custom saved template. Rejects empty fields or default/duplicate names."""
        clean_name = str(name or "").strip()
        clean_content = str(content or "").strip()
        if not clean_name:
            raise ValueError("Vui lòng nhập tên mẫu tin nhắn.")
        if not clean_content:
            raise ValueError("Vui lòng nhập nội dung tin nhắn trước khi lưu mẫu.")
        if is_default_template_name(clean_name):
            raise ValueError("Không thể đặt trùng tên hoặc ghi đè 3 mẫu mặc định ban đầu. Vui lòng chọn tên khác.")

        normalized = ensure_default_templates(templates)
        low_target = clean_name.lower()
        for existing in normalized:
            if str(existing.get("name") or "").strip().lower() == low_target:
                raise ValueError(f"Mẫu '{clean_name}' đã tồn tại.")

        entry: Dict[str, str] = {
            "name": clean_name,
            "content": clean_content,
            "friend_greeting": str(friend_greeting or "").strip(),
        }
        if image_folder is not None:
            entry["image_folder"] = str(image_folder).strip()

        normalized.append(entry)
        saved = self.save_templates(normalized)
        return saved, len(saved) - 1

    def update_template(
        self,
        templates: List[Dict[str, str]],
        index: int,
        content: str,
        friend_greeting: str = "",
        image_folder: Optional[str] = None,
        new_name: Optional[str] = None,
    ) -> Tuple[List[Dict[str, str]], int]:
        """Update an existing custom saved template. Strictly blocks modifying the 3 initial default templates."""
        normalized = ensure_default_templates(templates)
        if not (0 <= index < len(normalized)):
            raise ValueError("Không tìm thấy mẫu cần cập nhật.")
        target = normalized[index]
        if is_default_template(target):
            raise ValueError(
                "Không được phép cập nhật 3 mẫu mặc định ban đầu. Hãy bấm 'Lưu mẫu mới' để tạo bản mẫu riêng."
            )

        clean_content = str(content or "").strip()
        if not clean_content:
            raise ValueError("Nội dung tin nhắn không được để trống.")

        clean_name = str(new_name if new_name is not None else target.get("name") or "").strip()
        if not clean_name:
            raise ValueError("Tên mẫu không được để trống.")
        if is_default_template_name(clean_name):
            raise ValueError("Không thể đổi tên trùng với 3 mẫu mặc định ban đầu. Vui lòng chọn tên khác.")

        low_name = clean_name.lower()
        for i, existing in enumerate(normalized):
            if i != index and str(existing.get("name") or "").strip().lower() == low_name:
                raise ValueError(f"Tên mẫu '{clean_name}' đã tồn tại. Vui lòng chọn tên khác.")

        updated_entry: Dict[str, str] = {
            "name": clean_name,
            "content": clean_content,
            "friend_greeting": str(friend_greeting or "").strip(),
        }
        if image_folder is not None:
            updated_entry["image_folder"] = str(image_folder).strip()
        elif "image_folder" in target:
            updated_entry["image_folder"] = str(target.get("image_folder") or "").strip()

        normalized[index] = updated_entry
        saved = self.save_templates(normalized)
        return saved, index

    def delete_template(
        self,
        templates: List[Dict[str, str]],
        index: int,
    ) -> Tuple[List[Dict[str, str]], str]:
        """Delete a custom saved template. Strictly blocks deleting the 3 initial default templates."""
        normalized = ensure_default_templates(templates)
        if not (0 <= index < len(normalized)):
            raise ValueError("Không tìm thấy mẫu cần xóa.")
        target = normalized[index]
        if is_default_template(target):
            raise ValueError("Không được phép xóa 3 mẫu mặc định ban đầu.")

        deleted_name = str(target.get("name") or "").strip()
        del normalized[index]
        saved = self.save_templates(normalized)
        return saved, deleted_name

    def load_history(self) -> Dict[str, dict]:
        if not self.history_path.exists():
            return {}
        try:
            data = json.loads(self.history_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def record_sent(
        self,
        phone: str,
        name: str,
        status: str,
        label_name: str = "",
        friend_added: bool = False,
        alias_saved: str = "",
        detail: str = "",
    ) -> None:
        history = self.load_history()
        history[phone] = {
            "phone": phone,
            "name": name,
            "status": status,
            "label_name": label_name,
            "friend_added": friend_added,
            "alias_saved": alias_saved,
            "detail": detail,
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        _write_json_atomic(self.history_path, history)

    def clear_history(self) -> None:
        if self.history_path.exists():
            self.history_path.unlink()

    # ------------------------------------------------------------------
    # Persistent Active Dataset & Atomic Checkpoint / Resume
    # ------------------------------------------------------------------
    @staticmethod
    def compute_dataset_id(customers: List[CustomerRecord]) -> str:
        h = hashlib.sha256()
        for c in customers:
            h.update(f"{c.phone or c.raw_phone}|{c.full_name or c.raw_name}\n".encode("utf-8", errors="ignore"))
        return h.hexdigest()[:16]

    def _load_checkpoints_index(self) -> Dict[str, dict]:
        if not self.checkpoints_index_path.exists():
            return {}
        try:
            data = json.loads(self.checkpoints_index_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def save_active_dataset(
        self,
        customers: List[CustomerRecord],
        source_name: str = "",
        source_path: str = "",
        dup_count: int = 0,
        preserve_if_same: bool = True,
    ) -> CampaignState:
        """Persist imported/pasted customer list and restore or initialize its resume checkpoint."""
        ds_id = self.compute_dataset_id(customers)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        _write_json_atomic(
            self.active_customers_path,
            {
                "dataset_id": ds_id,
                "source_name": source_name,
                "source_path": source_path,
                "dup_count": int(dup_count),
                "saved_at": now,
                "customers": [c.to_dict() for c in customers],
            },
        )

        # If this exact dataset was previously run and interrupted, restore its saved cursor
        existing: Optional[CampaignState] = None
        if preserve_if_same and customers:
            cur_state = self.load_checkpoint()
            if cur_state and cur_state.dataset_id == ds_id and cur_state.total_customers == len(customers):
                existing = cur_state
            else:
                idx_map = self._load_checkpoints_index()
                raw_saved = idx_map.get(ds_id)
                if isinstance(raw_saved, dict):
                    cand = CampaignState.from_dict(raw_saved)
                    if cand.total_customers == len(customers):
                        existing = cand

        if existing is not None:
            existing.source_name = source_name or existing.source_name
            existing.source_path = source_path or existing.source_path
            existing.next_index = min(existing.next_index, len(customers))
            existing.updated_at = now
            self.save_checkpoint(existing)
            return existing

        state = CampaignState(
            dataset_id=ds_id,
            source_name=source_name,
            source_path=source_path,
            total_customers=len(customers),
            next_index=0,
            row_statuses={},
            updated_at=now,
        )
        self.save_checkpoint(state)
        return state

    def load_active_dataset(self) -> Tuple[List[CustomerRecord], Optional[CampaignState], int]:
        """Load persisted customer queue + checkpoint on startup. Returns (customers, state, dup_count)."""
        if not self.active_customers_path.exists():
            return [], None, 0
        try:
            raw = json.loads(self.active_customers_path.read_text(encoding="utf-8"))
            items = raw.get("customers", [])
            customers = [CustomerRecord.from_dict(x) for x in items if isinstance(x, dict)]
            dup_count = int(raw.get("dup_count", 0) or 0)
            ds_id = str(raw.get("dataset_id", "") or self.compute_dataset_id(customers))
            state = self.load_checkpoint()
            if state is None or state.dataset_id != ds_id or state.total_customers != len(customers):
                state = CampaignState(
                    dataset_id=ds_id,
                    source_name=str(raw.get("source_name", "")),
                    source_path=str(raw.get("source_path", "")),
                    total_customers=len(customers),
                    next_index=0,
                    row_statuses={},
                    updated_at=str(raw.get("saved_at", "")),
                )
            else:
                state.next_index = min(max(0, state.next_index), len(customers))
            return customers, state, dup_count
        except Exception:
            return [], None, 0

    def load_checkpoint(self) -> Optional[CampaignState]:
        if not self.campaign_state_path.exists():
            return None
        try:
            raw = json.loads(self.campaign_state_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return CampaignState.from_dict(raw)
        except Exception:
            pass
        return None

    def save_checkpoint(self, state: CampaignState) -> None:
        state.updated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        payload = state.to_dict()
        _write_json_atomic(self.campaign_state_path, payload)
        if state.dataset_id:
            idx_map = self._load_checkpoints_index()
            idx_map[state.dataset_id] = payload
            # Keep last 20 datasets in checkpoint history
            if len(idx_map) > 20:
                keys_by_time = sorted(idx_map.keys(), key=lambda k: idx_map[k].get("updated_at", ""))
                for old_k in keys_by_time[:-20]:
                    idx_map.pop(old_k, None)
            _write_json_atomic(self.checkpoints_index_path, idx_map)

    def reset_checkpoint(self, state: Optional[CampaignState] = None) -> Optional[CampaignState]:
        target = state or self.load_checkpoint()
        if target is None:
            return None
        target.next_index = 0
        target.row_statuses = {}
        self.save_checkpoint(target)
        return target

    def clear_active_dataset(self) -> None:
        for p in (self.active_customers_path, self.campaign_state_path):
            if p.exists():
                p.unlink()

    # ------------------------------------------------------------------
    # Persistent Master Contact Directory (Tên Khách + SĐT backup)
    # ------------------------------------------------------------------
    def load_saved_contacts(self) -> Dict[str, dict]:
        if not self.saved_contacts_path.exists():
            return {}
        try:
            data = json.loads(self.saved_contacts_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def record_saved_contact(
        self,
        phone: str,
        full_name: str,
        alias: str,
        label_name: str = "",
        zalo_alias_status: str = "",
        vcf_path: Optional[Path] = None,
    ) -> Path:
        """Persist customer Name + Phone into deduplicated master contact book & vCard."""
        contacts = self.load_saved_contacts()
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        clean_name = (full_name or "").strip() or "Khách hàng"
        clean_alias = (alias or "").strip() or f"{clean_name} - {phone}"
        if phone and phone not in clean_alias:
            clean_alias = f"{clean_alias} - {phone}"
        contacts[phone] = {
            "phone": phone,
            "full_name": clean_name,
            "alias": clean_alias,
            "label_name": label_name,
            "zalo_alias_status": zalo_alias_status,
            "timestamp": now,
        }
        _write_json_atomic(self.saved_contacts_path, contacts)

        dest_vcf = Path(vcf_path) if vcf_path else (self.data_dir.parent / "reports" / "Danh_ba_Khach_Zalo_Tong.vcf")
        dest_vcf.parent.mkdir(parents=True, exist_ok=True)
        blocks: List[str] = []
        for entry in contacts.values():
            fn = str(entry.get("alias") or f"{entry.get('full_name', 'Khách hàng')} - {entry.get('phone', '')}").strip()
            ph = str(entry.get("phone") or "").strip()
            if not ph:
                continue
            note_lbl = str(entry.get("label_name") or "").strip()
            ts = str(entry.get("timestamp") or "").strip()
            blocks.append(
                "\n".join([
                    "BEGIN:VCARD",
                    "VERSION:3.0",
                    f"FN:{fn}",
                    f"N:;{fn};;;",
                    f"TEL;TYPE=CELL:{ph}",
                    f"NOTE:Zalo Tool - {note_lbl} ({ts})",
                    "END:VCARD",
                ])
            )
        tmp_vcf = dest_vcf.with_suffix(".vcf.tmp")
        tmp_vcf.write_text("\n".join(blocks), encoding="utf-8")
        os.replace(tmp_vcf, dest_vcf)
        return dest_vcf

    # ------------------------------------------------------------------
    # Persistent 'Chặn người lạ' phone store + Excel export
    # ------------------------------------------------------------------
    def load_blocked_strangers(self) -> Dict[str, dict]:
        if not self.blocked_strangers_path.exists():
            return {}
        try:
            data = json.loads(self.blocked_strangers_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
        return {}

    def record_blocked_stranger(
        self,
        phone: str,
        full_name: str = "",
        zalo_name: str = "",
        carrier: str = "",
        reason: str = "Chặn không nhận tin nhắn từ người lạ",
        source_name: str = "",
    ) -> None:
        if not phone:
            return
        blocked = self.load_blocked_strangers()
        blocked[phone] = {
            "phone": phone,
            "full_name": full_name or "",
            "zalo_name": zalo_name or "",
            "carrier": carrier or "",
            "reason": reason or "Chặn không nhận tin nhắn từ người lạ",
            "source_name": source_name or "",
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        _write_json_atomic(self.blocked_strangers_path, blocked)
        try:
            self.export_blocked_strangers_report()
        except Exception:
            pass

    def export_blocked_strangers_report(self, dest_xlsx: Optional[Path] = None) -> Path:
        from core.exporter import export_blocked_strangers_xlsx

        records = self.load_blocked_strangers()
        if dest_xlsx is None:
            dest_xlsx = self.data_dir.parent / "reports" / "Danh_sach_Chan_Nguoi_La.xlsx"
        return export_blocked_strangers_xlsx(records, dest_xlsx)

    @staticmethod
    def _clean_labels(labels: List[str]) -> List[str]:
        ignore = {
            "theo trạng thái",
            "theo thẻ phân loại",
            "phân loại",
            "quản lý thẻ phân loại",
            "tất cả",
            "chưa đọc",
            "tin nhắn từ người lạ",
            "ưu tiên",
            "khác",
            "gửi sticker",
            "gửi hình ảnh",
            "đính kèm file",
            "gửi danh thiếp",
            "biểu cảm",
            "gửi nhanh",
            "tạo nhắc hẹn",
            "giao việc",
            "gửi định dạng tin nhắn",
        }
        ignore_substrings = (
            "chụp kèm với cửa sổ zalo",
            "nhập @, tin nhắn tới",
            "alt + ctrl +",
            "quản lý thẻ phân loại",
        )
        out: List[str] = []
        seen = set()
        for raw in labels:
            s = "".join(
                ch for ch in str(raw)
                if not (0xE000 <= ord(ch) <= 0xF8FF or ord(ch) >= 0xF0000)
            )
            s = " ".join(s.split()).strip()
            if not s or not any(ch.isalnum() for ch in s):
                continue
            low = s.lower()
            if low in ignore or any(sub in low for sub in ignore_substrings) or low in seen:
                continue
            seen.add(low)
            out.append(s)
        return out

    def load_cached_labels(self) -> List[str]:
        if not self.labels_cache_path.exists():
            return ["Khách hàng", "Ưu tiên", "Công việc", "Trả lời sau"]
        try:
            data = json.loads(self.labels_cache_path.read_text(encoding="utf-8"))
            if isinstance(data, list) and data:
                cleaned = self._clean_labels([str(x) for x in data])
                if cleaned:
                    return cleaned
        except Exception:
            pass
        return ["Khách hàng", "Ưu tiên", "Công việc", "Trả lời sau"]

    def save_cached_labels(self, labels: List[str]) -> None:
        clean = self._clean_labels([str(x) for x in labels])
        _write_json_atomic(self.labels_cache_path, clean)

    # ------------------------------------------------------------------
    # Persistent Zalo Phone-Existence Check Cache (zero wasted quota on resume!)
    # ------------------------------------------------------------------
    def load_zalo_check_cache(self) -> Dict[str, dict]:
        if not self.zalo_check_cache_path.exists():
            return {}
        try:
            data = json.loads(self.zalo_check_cache_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
        return {}

    def save_zalo_check_cache(self, cache: Dict[str, dict]) -> None:
        _write_json_atomic(self.zalo_check_cache_path, cache)

    def record_zalo_check(
        self,
        phone: str,
        exists: bool,
        zalo_name: str = "",
        gender: str = "",
        is_friend: bool = False,
        reason: str = "",
        cache: Optional[Dict[str, dict]] = None,
        flush: bool = True,
    ) -> Dict[str, dict]:
        data = cache if isinstance(cache, dict) else self.load_zalo_check_cache()
        if not phone:
            return data
        data[phone] = {
            "phone": phone,
            "exists": bool(exists),
            "zalo_name": (zalo_name or "").strip(),
            "gender": (gender or "").strip(),
            "is_friend": bool(is_friend),
            "reason": (reason or "").strip(),
            "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        if flush:
            _write_json_atomic(self.zalo_check_cache_path, data)
        return data

    def clear_zalo_check_cache(self) -> None:
        if self.zalo_check_cache_path.exists():
            self.zalo_check_cache_path.unlink()
