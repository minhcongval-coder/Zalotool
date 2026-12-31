"""Secure authentication, PBKDF2 password sync, Owner Master guard, and device tracking for TOOL ZALO CÁ NHÂN."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import platform
import secrets
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from core.updater import GITHUB_API_BASE, GITHUB_RAW_BASE, USER_AGENT, UpdaterError, normalize_github_repo

AUTH_BRANCH = "auth-state"
AUTH_CONFIG_FILENAME = "auth_config.json"
DEFAULT_USERNAME = "MinhCongVippro"
DEFAULT_GITHUB_REPO = "minhcongval-coder/zalotool"
PBKDF2_ITERATIONS = 200_000
NTFY_BASE_URL = "https://ntfy.sh"

OWNER_MASTER_FILE = "owner_master.json"
AUTH_SESSION_FILE = "auth_session.json"
DEVICES_REGISTRY_FILE = "devices_registry.json"

_CHECKIN_PREFIX = "TZ1:"
_MAX_SEEN_EVENT_IDS = 2500


class AuthError(Exception):
    """User-facing Vietnamese error for login, verification, or admin sync."""


# ----------------------------------------------------------------------
# Password Hashing (PBKDF2-HMAC-SHA256 — NEVER stores plaintext!)
# ----------------------------------------------------------------------
def hash_password(password: str, salt_hex: Optional[str] = None, iterations: int = PBKDF2_ITERATIONS) -> str:
    """Return salted PBKDF2-HMAC-SHA256 password digest string."""
    pwd = str(password or "")
    if not pwd:
        raise ValueError("Mật khẩu không được để trống.")
    salt_bytes = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pwd.encode("utf-8"), salt_bytes, int(iterations))
    return f"pbkdf2_sha256${int(iterations)}${salt_bytes.hex()}${dk.hex()}"


def verify_password(password: str, password_hash: str) -> bool:
    """Constant-time verification of password against PBKDF2-HMAC-SHA256 hash."""
    raw = str(password_hash or "").strip()
    parts = raw.split("$")
    if len(parts) != 4 or parts[0] != "pbkdf2_sha256":
        return False
    try:
        iterations = int(parts[1])
        salt_bytes = bytes.fromhex(parts[2])
        expected_dk = bytes.fromhex(parts[3])
    except Exception:
        return False
    if iterations < 10_000 or not salt_bytes or not expected_dk:
        return False
    actual_dk = hashlib.pbkdf2_hmac("sha256", str(password or "").encode("utf-8"), salt_bytes, iterations)
    return hmac.compare_digest(actual_dk, expected_dk)


# ----------------------------------------------------------------------
# Hardware Fingerprint & Device Metadata
# ----------------------------------------------------------------------
def _read_windows_machine_guid() -> str:
    """Read stable Windows MachineGuid from registry (fallback gracefully on non-Windows)."""
    try:
        import winreg

        for access in (
            winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0),
            winreg.KEY_READ,
        ):
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0, access) as key:
                    val, _ = winreg.QueryValueEx(key, "MachineGuid")
                    guid = str(val or "").strip()
                    if guid:
                        return guid
            except OSError:
                continue
    except Exception:
        pass
    return ""


def _read_macos_hardware_uuid() -> str:
    """Read stable macOS IOPlatformUUID via ioreg so MacBooks get a hardware-bound device_id."""
    if os.name == "nt":
        return ""
    try:
        import re as _re
        import subprocess as _sp

        proc = _sp.run(
            ["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        m = _re.search(r'"IOPlatformUUID"\s*=\s*"([^"]+)"', proc.stdout or "")
        if m:
            return m.group(1).strip()
    except Exception:
        pass
    return ""


def get_device_id() -> str:
    """Compute a stable, hardware-bound 16-char uppercase machine ID (e.g. 'A3F9-82C1-4E0B-7D12')."""
    guid = _read_windows_machine_guid()
    mac_uuid = "" if guid else _read_macos_hardware_uuid()
    host = (socket.gethostname() or "").strip().lower()
    arch = (platform.machine() or "").strip().lower()
    if guid:
        seed = f"tzcn-win-guid|{guid.lower()}|{arch}"
    elif mac_uuid:
        seed = f"tzcn-mac-uuid|{mac_uuid.lower()}|{arch}"
    else:
        seed = f"tzcn-fallback|{host}|{platform.node().lower()}|{arch}"
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16].upper()
    return f"{digest[0:4]}-{digest[4:8]}-{digest[8:12]}-{digest[12:16]}"


def get_device_metadata() -> Dict[str, str]:
    """Collect clean machine identification metadata (zero personal Zalo data)."""
    try:
        comp = socket.gethostname() or os.environ.get("COMPUTERNAME", "") or "Unknown-PC"
    except Exception:
        comp = os.environ.get("COMPUTERNAME", "Unknown-PC")
    try:
        win_user = os.getlogin()
    except Exception:
        win_user = os.environ.get("USERNAME", "") or os.environ.get("USER", "") or "Unknown"
    os_info = f"{platform.system()} {platform.release()}".strip()
    return {
        "device_id": get_device_id(),
        "computer_name": str(comp).strip()[:64],
        "windows_user": str(win_user).strip()[:64],
        "os_info": str(os_info).strip()[:64],
    }


# ----------------------------------------------------------------------
# Owner Master Edition Guard (Hardware-Bound Local-Only Key in data/)
# ----------------------------------------------------------------------
def _compute_owner_binding_sig(secret_salt: str, owner_device_id: str) -> str:
    return hmac.new(
        secret_salt.encode("utf-8"),
        f"tzcn-owner-master-v1|{owner_device_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def init_owner_master_file(base_dir: Path, label: str = "Bản chính Chủ Tool") -> Path:
    """Create hardware-bound data/owner_master.json ONLY on the Owner's master machine.

    Because data/ is excluded from GitHub publishing & clean archive export AND this file is
    cryptographically bound to this PC's MachineGuid, friend PCs NEVER gain Owner features.
    """
    data_dir = Path(base_dir) / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    dev = get_device_metadata()
    secret_salt = secrets.token_hex(32)
    payload = {
        "role": "owner_master",
        "owner_device_id": dev["device_id"],
        "computer_name": dev["computer_name"],
        "label": str(label or "Bản chính Chủ Tool"),
        "secret_salt": secret_salt,
        "binding_sig": _compute_owner_binding_sig(secret_salt, dev["device_id"]),
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    dst = data_dir / OWNER_MASTER_FILE
    tmp = dst.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, dst)
    return dst


def is_owner_master_edition(base_dir: Path) -> bool:
    """Return True ONLY on the Owner's verified master PC (never on friends' PCs)."""
    dst = Path(base_dir) / "data" / OWNER_MASTER_FILE
    if not dst.is_file():
        return False
    try:
        raw = json.loads(dst.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return False
        if raw.get("role") != "owner_master":
            return False
        owner_dev = str(raw.get("owner_device_id") or "").strip().upper()
        salt = str(raw.get("secret_salt") or "").strip()
        sig = str(raw.get("binding_sig") or "").strip()
        if not owner_dev or not salt or not sig:
            return False
        if owner_dev != get_device_id():
            return False
        expected = _compute_owner_binding_sig(salt, owner_dev)
        return hmac.compare_digest(sig, expected)
    except Exception:
        return False


# ----------------------------------------------------------------------
# Authenticated Transport Cipher (Encrypt-then-MAC, stdlib-only!)
# ----------------------------------------------------------------------
def _derive_telemetry_keys(repo: str, topic: str) -> Tuple[bytes, bytes]:
    seed = f"tzcn-telemetry-v1|{repo.strip().lower()}|{topic.strip()}".encode("utf-8")
    enc_key = hashlib.sha256(seed + b"|enc").digest()
    mac_key = hashlib.sha256(seed + b"|mac").digest()
    return enc_key, mac_key


def _ctr_xor(data: bytes, enc_key: bytes, nonce: bytes) -> bytes:
    out = bytearray(len(data))
    offset = 0
    counter = 0
    while offset < len(data):
        block = hashlib.sha256(enc_key + nonce + counter.to_bytes(4, "big")).digest()
        chunk = data[offset : offset + len(block)]
        for i, b in enumerate(chunk):
            out[offset + i] = b ^ block[i]
        offset += len(chunk)
        counter += 1
    return bytes(out)


def encrypt_checkin_payload(payload: dict, repo: str, topic: str) -> str:
    """Encrypt & HMAC-sign a check-in JSON dictionary so relays only see opaque ciphertext."""
    enc_key, mac_key = _derive_telemetry_keys(repo, topic)
    plain = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    nonce = secrets.token_bytes(16)
    ct = _ctr_xor(plain, enc_key, nonce)
    tag = hmac.new(mac_key, nonce + ct, hashlib.sha256).digest()[:16]
    blob = base64.urlsafe_b64encode(nonce + ct + tag).decode("ascii")
    return _CHECKIN_PREFIX + blob


def decrypt_checkin_payload(token_text: str, repo: str, topic: str) -> Optional[dict]:
    """Verify HMAC tag and decrypt a check-in event; returns None if tampered or invalid."""
    raw = str(token_text or "").strip()
    if not raw.startswith(_CHECKIN_PREFIX):
        return None
    try:
        blob = base64.urlsafe_b64decode(raw[len(_CHECKIN_PREFIX) :].encode("ascii"))
        if len(blob) < 33:
            return None
        nonce = blob[:16]
        tag = blob[-16:]
        ct = blob[16:-16]
        enc_key, mac_key = _derive_telemetry_keys(repo, topic)
        expected_tag = hmac.new(mac_key, nonce + ct, hashlib.sha256).digest()[:16]
        if not hmac.compare_digest(tag, expected_tag):
            return None
        plain = _ctr_xor(ct, enc_key, nonce)
        parsed = json.loads(plain.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


# ----------------------------------------------------------------------
# Data Models
# ----------------------------------------------------------------------
@dataclass
class RemoteAuthConfig:
    schema_version: int = 1
    username: str = DEFAULT_USERNAME
    password_hash: str = ""
    password_version: int = 1
    updated_at: str = ""
    updated_by: str = ""
    blocked_devices: List[str] = field(default_factory=list)
    telemetry_topic: str = ""
    custom_telemetry_url: str = ""
    owner_notice: str = ""

    def to_dict(self) -> dict:
        return {
            "schema_version": int(self.schema_version or 1),
            "username": str(self.username or DEFAULT_USERNAME).strip(),
            "password_hash": str(self.password_hash or "").strip(),
            "password_version": int(self.password_version or 1),
            "updated_at": str(self.updated_at or "").strip(),
            "updated_by": str(self.updated_by or "").strip(),
            "blocked_devices": sorted({str(d).strip().upper() for d in (self.blocked_devices or []) if str(d).strip()}),
            "telemetry_topic": str(self.telemetry_topic or "").strip(),
            "custom_telemetry_url": str(self.custom_telemetry_url or "").strip(),
            "owner_notice": str(self.owner_notice or "").strip(),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "RemoteAuthConfig":
        raw = data if isinstance(data, dict) else {}
        blocked = [str(d).strip().upper() for d in (raw.get("blocked_devices") or []) if str(d).strip()]
        return cls(
            schema_version=int(raw.get("schema_version") or 1),
            username=str(raw.get("username") or DEFAULT_USERNAME).strip(),
            password_hash=str(raw.get("password_hash") or "").strip(),
            password_version=int(raw.get("password_version") or 1),
            updated_at=str(raw.get("updated_at") or "").strip(),
            updated_by=str(raw.get("updated_by") or "").strip(),
            blocked_devices=sorted(set(blocked)),
            telemetry_topic=str(raw.get("telemetry_topic") or "").strip(),
            custom_telemetry_url=str(raw.get("custom_telemetry_url") or "").strip(),
            owner_notice=str(raw.get("owner_notice") or "").strip(),
        )


@dataclass
class LocalAuthSession:
    username: str
    password_version: int
    session_sig: str
    device_id: str
    remember: bool = True
    logged_in_at: str = ""
    is_owner: bool = False

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> Optional["LocalAuthSession"]:
        if not isinstance(data, dict):
            return None
        try:
            return cls(
                username=str(data.get("username") or "").strip(),
                password_version=int(data.get("password_version") or 0),
                session_sig=str(data.get("session_sig") or "").strip(),
                device_id=str(data.get("device_id") or "").strip().upper(),
                remember=bool(data.get("remember", True)),
                logged_in_at=str(data.get("logged_in_at") or "").strip(),
                is_owner=bool(data.get("is_owner", False)),
            )
        except Exception:
            return None


@dataclass
class TrackedDevice:
    device_id: str
    computer_name: str = ""
    windows_user: str = ""
    os_info: str = ""
    username: str = ""
    app_version: str = ""
    first_seen_at: str = ""
    last_seen_at: str = ""
    last_event: str = ""
    login_count: int = 0
    failed_attempts: int = 0
    note: str = ""
    is_blocked: bool = False

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> Optional["TrackedDevice"]:
        if not isinstance(data, dict):
            return None
        dev_id = str(data.get("device_id") or "").strip().upper()
        if not dev_id:
            return None
        return cls(
            device_id=dev_id,
            computer_name=str(data.get("computer_name") or "").strip(),
            windows_user=str(data.get("windows_user") or "").strip(),
            os_info=str(data.get("os_info") or "").strip(),
            username=str(data.get("username") or "").strip(),
            app_version=str(data.get("app_version") or "").strip(),
            first_seen_at=str(data.get("first_seen_at") or "").strip(),
            last_seen_at=str(data.get("last_seen_at") or "").strip(),
            last_event=str(data.get("last_event") or "").strip(),
            login_count=int(data.get("login_count") or 0),
            failed_attempts=int(data.get("failed_attempts") or 0),
            note=str(data.get("note") or "").strip(),
            is_blocked=bool(data.get("is_blocked", False)),
        )


@dataclass
class AuthVerifyResult:
    ok: bool
    status: str  # "ok" | "invalid_credentials" | "blocked" | "network_error"
    message: str = ""
    session: Optional[LocalAuthSession] = None
    remote_config: Optional[RemoteAuthConfig] = None
    etag: str = ""


@dataclass
class SessionCheckResult:
    valid: bool
    status: str  # "valid" | "no_session" | "password_changed" | "blocked" | "network_error"
    message: str = ""
    session: Optional[LocalAuthSession] = None
    remote_config: Optional[RemoteAuthConfig] = None
    etag: str = ""


@dataclass
class DeviceSyncResult:
    devices: List[TrackedDevice] = field(default_factory=list)
    auth_config: Optional[RemoteAuthConfig] = None
    new_events_count: int = 0
    new_devices_count: int = 0
    synced_at: str = ""
    warning: str = ""


# ----------------------------------------------------------------------
# Local Session Storage Helpers
# ----------------------------------------------------------------------
def _compute_session_sig(device_id: str, username: str, password_version: int, password_hash: str) -> str:
    return hmac.new(
        f"tzcn-session-v1|{device_id.upper()}".encode("utf-8"),
        f"{username.strip().lower()}|{int(password_version)}|{password_hash.strip()}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def save_local_session(base_dir: Path, session: LocalAuthSession) -> Path:
    data_dir = Path(base_dir) / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    dst = data_dir / AUTH_SESSION_FILE
    tmp = dst.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(session.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, dst)
    return dst


def load_local_session(base_dir: Path) -> Optional[LocalAuthSession]:
    dst = Path(base_dir) / "data" / AUTH_SESSION_FILE
    if not dst.is_file():
        return None
    try:
        raw = json.loads(dst.read_text(encoding="utf-8"))
        return LocalAuthSession.from_dict(raw)
    except Exception:
        return None


def clear_local_session(base_dir: Path) -> None:
    dst = Path(base_dir) / "data" / AUTH_SESSION_FILE
    try:
        if dst.is_file():
            dst.unlink()
    except OSError:
        pass


# ----------------------------------------------------------------------
# GitHub auth-state Control Plane Helpers
# ----------------------------------------------------------------------
def _gh_headers(token: str = "", accept: str = "application/vnd.github+json", etag: str = "") -> Dict[str, str]:
    hdrs = {
        "User-Agent": USER_AGENT,
        "Accept": accept,
        "X-GitHub-Api-Version": "2022-11-28",
    }
    tok = (token or "").strip()
    if tok:
        hdrs["Authorization"] = f"Bearer {tok}"
    if etag:
        hdrs["If-None-Match"] = etag
    return hdrs


def _gh_json_request(
    url: str,
    method: str = "GET",
    token: str = "",
    json_body: Optional[dict] = None,
    timeout: int = 18,
) -> dict:
    data = json.dumps(json_body).encode("utf-8") if json_body is not None else None
    hdrs = _gh_headers(token=token)
    if data is not None:
        hdrs["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return json.loads(raw.decode("utf-8")) if raw else {}
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            parsed = json.loads(exc.read().decode("utf-8", errors="replace"))
            body = str(parsed.get("message") or "").strip()
        except Exception:
            pass
        if exc.code == 401:
            raise AuthError("GitHub Token không hợp lệ hoặc đã hết hạn (401).") from exc
        if exc.code == 403:
            raise AuthError(f"Không đủ quyền ghi lên GitHub (403{': ' + body if body else ''}).") from exc
        if exc.code == 404:
            raise AuthError(f"Không tìm thấy dữ liệu xác thực trên GitHub (404{': ' + body if body else ''}).") from exc
        raise AuthError(f"Lỗi GitHub HTTP {exc.code}{': ' + body if body else ''}.") from exc
    except urllib.error.URLError as exc:
        raise AuthError(f"Không kết nối được tới máy chủ xác thực GitHub ({exc.reason}).") from exc
    except TimeoutError as exc:
        raise AuthError("Quá thời gian kết nối tới máy chủ xác thực GitHub.") from exc


def fetch_remote_auth_config(
    github_repo: str = DEFAULT_GITHUB_REPO,
    token: str = "",
    etag: str = "",
    timeout: int = 15,
) -> Tuple[Optional[RemoteAuthConfig], str, bool]:
    """Fetch auth_config.json from GitHub branch 'auth-state'.

    Supports HTTP 304 ETag caching (consumes 0 GitHub API rate-limit when unchanged!) and
    falls back cleanly to raw.githubusercontent.com if unauthenticated API hits 403/429.
    Returns: (config_or_None_if_304, new_etag, not_modified)
    """
    try:
        repo = normalize_github_repo(github_repo or DEFAULT_GITHUB_REPO)
    except UpdaterError as exc:
        raise AuthError(str(exc)) from exc

    api_url = (
        f"{GITHUB_API_BASE}/repos/{repo}/contents/{AUTH_CONFIG_FILENAME}"
        f"?ref={urllib.parse.quote(AUTH_BRANCH, safe='')}"
    )
    req = urllib.request.Request(
        api_url,
        headers=_gh_headers(token=token, accept="application/vnd.github.raw+json", etag=etag),
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            new_etag = str(resp.headers.get("ETag") or "").strip()
            raw_bytes = resp.read()
            cfg = RemoteAuthConfig.from_dict(json.loads(raw_bytes.decode("utf-8")))
            return cfg, new_etag, False
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            return None, etag, True
        if exc.code in (403, 429) and not (token or "").strip():
            # Fallback to raw.githubusercontent.com with cache-busting timestamp
            raw_url = (
                f"{GITHUB_RAW_BASE}/{repo}/{urllib.parse.quote(AUTH_BRANCH, safe='')}/"
                f"{AUTH_CONFIG_FILENAME}?t={int(time.time())}"
            )
            try:
                rreq = urllib.request.Request(raw_url, headers={"User-Agent": USER_AGENT}, method="GET")
                with urllib.request.urlopen(rreq, timeout=timeout) as rresp:
                    raw_bytes = rresp.read()
                    cfg = RemoteAuthConfig.from_dict(json.loads(raw_bytes.decode("utf-8")))
                    return cfg, "", False
            except Exception as raw_exc:
                raise AuthError(f"Không tải được cấu hình xác thực từ GitHub: {raw_exc}") from raw_exc
        if exc.code == 404:
            raise AuthError(
                f"Chưa khởi tạo dữ liệu đăng nhập trên GitHub ({repo} @ {AUTH_BRANCH}). "
                "Chủ Tool cần mở Quản lý Tài khoản để khởi tạo."
            ) from exc
        raise AuthError(f"Lỗi máy chủ xác thực GitHub (HTTP {exc.code}).") from exc
    except urllib.error.URLError as exc:
        raise AuthError(f"Không có kết nối Internet để xác thực tài khoản ({exc.reason}).") from exc
    except TimeoutError as exc:
        raise AuthError("Quá thời gian kết nối tới máy chủ xác thực. Vui lòng thử lại.") from exc
    except json.JSONDecodeError as exc:
        raise AuthError("Dữ liệu xác thực trên GitHub bị sai định dạng JSON.") from exc


def push_remote_auth_config(
    github_repo: str,
    token: str,
    config: RemoteAuthConfig,
    commit_message: str = "Update auth configuration",
    timeout: int = 20,
) -> str:
    """Create or update auth_config.json on dedicated orphan branch 'auth-state' (never touches 'main'!)."""
    tok = (token or "").strip()
    if not tok:
        raise AuthError("Thiếu GitHub Token trong bản chính để đồng bộ mật khẩu lên GitHub.")
    try:
        repo = normalize_github_repo(github_repo or DEFAULT_GITHUB_REPO)
    except UpdaterError as exc:
        raise AuthError(str(exc)) from exc

    payload_bytes = (json.dumps(config.to_dict(), ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    payload_b64 = base64.b64encode(payload_bytes).decode("ascii")

    # Check if auth-state branch already exists
    ref_url = f"{GITHUB_API_BASE}/repos/{repo}/git/ref/heads/{urllib.parse.quote(AUTH_BRANCH, safe='')}"
    branch_exists = False
    try:
        _gh_json_request(ref_url, token=tok, timeout=timeout)
        branch_exists = True
    except AuthError as exc:
        if "404" not in str(exc):
            raise

    if not branch_exists:
        # Bootstrap a brand-new clean orphan branch 'auth-state' containing ONLY auth_config.json!
        blob = _gh_json_request(
            f"{GITHUB_API_BASE}/repos/{repo}/git/blobs",
            method="POST",
            token=tok,
            json_body={"content": payload_b64, "encoding": "base64"},
            timeout=timeout,
        )
        blob_sha = str(blob.get("sha") or "")
        tree = _gh_json_request(
            f"{GITHUB_API_BASE}/repos/{repo}/git/trees",
            method="POST",
            token=tok,
            json_body={
                "tree": [
                    {"path": AUTH_CONFIG_FILENAME, "mode": "100644", "type": "blob", "sha": blob_sha}
                ]
            },
            timeout=timeout,
        )
        tree_sha = str(tree.get("sha") or "")
        commit = _gh_json_request(
            f"{GITHUB_API_BASE}/repos/{repo}/git/commits",
            method="POST",
            token=tok,
            json_body={"message": commit_message, "tree": tree_sha, "parents": []},
            timeout=timeout,
        )
        commit_sha = str(commit.get("sha") or "")
        _gh_json_request(
            f"{GITHUB_API_BASE}/repos/{repo}/git/refs",
            method="POST",
            token=tok,
            json_body={"ref": f"refs/heads/{AUTH_BRANCH}", "sha": commit_sha},
            timeout=timeout,
        )
        return commit_sha

    # Update auth_config.json on existing auth-state branch via Contents API
    contents_url = f"{GITHUB_API_BASE}/repos/{repo}/contents/{AUTH_CONFIG_FILENAME}"
    existing_sha = ""
    try:
        meta = _gh_json_request(
            f"{contents_url}?ref={urllib.parse.quote(AUTH_BRANCH, safe='')}",
            token=tok,
            timeout=timeout,
        )
        existing_sha = str(meta.get("sha") or "")
    except AuthError as exc:
        if "404" not in str(exc):
            raise

    body = {
        "message": commit_message,
        "content": payload_b64,
        "branch": AUTH_BRANCH,
    }
    if existing_sha:
        body["sha"] = existing_sha

    resp = _gh_json_request(contents_url, method="PUT", token=tok, json_body=body, timeout=timeout)
    return str((resp.get("commit") or {}).get("sha") or "")


def ensure_initial_auth_config_on_github(
    github_repo: str,
    token: str,
    initial_username: str,
    initial_password: str,
    force_reset: bool = False,
) -> RemoteAuthConfig:
    """Ensure auth-state/auth_config.json exists on GitHub; creates with salted PBKDF2 hash if missing."""
    existing: Optional[RemoteAuthConfig] = None
    if not force_reset:
        try:
            existing, _, _ = fetch_remote_auth_config(github_repo=github_repo, token=token)
            if existing and existing.password_hash:
                return existing
        except AuthError:
            existing = None

    dev = get_device_metadata()
    topic = (existing.telemetry_topic if existing and existing.telemetry_topic else f"tzcn_sync_{secrets.token_hex(16)}")
    cfg = RemoteAuthConfig(
        schema_version=1,
        username=str(initial_username or DEFAULT_USERNAME).strip(),
        password_hash=hash_password(initial_password),
        password_version=max(1, (existing.password_version + 1) if existing else 1),
        updated_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        updated_by=dev["computer_name"],
        blocked_devices=list(existing.blocked_devices) if existing else [],
        telemetry_topic=topic,
        custom_telemetry_url=existing.custom_telemetry_url if existing else "",
        owner_notice=existing.owner_notice if existing else "",
    )
    push_remote_auth_config(
        github_repo=github_repo,
        token=token,
        config=cfg,
        commit_message=f"Initialize auth config v{cfg.password_version}",
    )
    return cfg


# ----------------------------------------------------------------------
# Device Telemetry Check-in (Encrypted Event Bus + Local Permanent Store)
# ----------------------------------------------------------------------
def send_device_checkin(
    github_repo: str,
    remote_config: Optional[RemoteAuthConfig],
    username: str,
    app_version: str = "",
    event: str = "login_ok",
    timeout: int = 8,
) -> bool:
    """Send an encrypted check-in ping so the Owner's Master PC sees this machine in real time."""
    if remote_config is None:
        return False
    topic = (remote_config.telemetry_topic or "").strip()
    custom_url = (remote_config.custom_telemetry_url or "").strip()
    if not topic and not custom_url:
        return False

    try:
        repo = normalize_github_repo(github_repo or DEFAULT_GITHUB_REPO)
    except Exception:
        repo = DEFAULT_GITHUB_REPO

    meta = get_device_metadata()
    payload = {
        "device_id": meta["device_id"],
        "computer_name": meta["computer_name"],
        "windows_user": meta["windows_user"],
        "os_info": meta["os_info"],
        "username": str(username or "").strip()[:64],
        "app_version": str(app_version or "").strip()[:32],
        "event": str(event or "login_ok").strip()[:32],
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }

    sent_any = False
    if topic:
        try:
            enc_body = encrypt_checkin_payload(payload, repo=repo, topic=topic).encode("utf-8")
            url = f"{NTFY_BASE_URL}/{urllib.parse.quote(topic, safe='')}"
            req = urllib.request.Request(
                url,
                data=enc_body,
                headers={"User-Agent": USER_AGENT, "Content-Type": "text/plain; charset=utf-8"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if 200 <= int(resp.status) < 300:
                    sent_any = True
        except Exception:
            pass

    if custom_url and custom_url.lower().startswith(("https://", "http://")):
        try:
            enc_str = encrypt_checkin_payload(payload, repo=repo, topic=topic or "custom")
            body = json.dumps({"payload": enc_str, "device_id": meta["device_id"], "event": payload["event"]}).encode("utf-8")
            req = urllib.request.Request(
                custom_url,
                data=body,
                headers={"User-Agent": USER_AGENT, "Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if 200 <= int(resp.status) < 300:
                    sent_any = True
        except Exception:
            pass

    return sent_any


def send_device_checkin_async(
    github_repo: str,
    remote_config: Optional[RemoteAuthConfig],
    username: str,
    app_version: str = "",
    event: str = "login_ok",
) -> None:
    """Fire-and-forget background thread wrapper so login/startup UI never blocks on telemetry."""
    th = threading.Thread(
        target=send_device_checkin,
        args=(github_repo, remote_config, username, app_version, event),
        daemon=True,
    )
    th.start()


def _load_registry_raw(base_dir: Path) -> Tuple[Dict[str, TrackedDevice], List[str]]:
    dst = Path(base_dir) / "data" / DEVICES_REGISTRY_FILE
    if not dst.is_file():
        return {}, []
    try:
        raw = json.loads(dst.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {}, []
        devices: Dict[str, TrackedDevice] = {}
        for item in raw.get("devices") or []:
            td = TrackedDevice.from_dict(item)
            if td is not None:
                devices[td.device_id] = td
        seen_ids = [str(x) for x in (raw.get("seen_event_ids") or []) if str(x)]
        return devices, seen_ids[-_MAX_SEEN_EVENT_IDS:]
    except Exception:
        return {}, []


def _save_registry_raw(base_dir: Path, devices: Dict[str, TrackedDevice], seen_event_ids: List[str]) -> Path:
    data_dir = Path(base_dir) / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    dst = data_dir / DEVICES_REGISTRY_FILE
    ordered = sorted(
        devices.values(),
        key=lambda d: (d.last_seen_at or "", d.first_seen_at or "", d.computer_name.lower()),
        reverse=True,
    )
    payload = {
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "devices": [d.to_dict() for d in ordered],
        "seen_event_ids": seen_event_ids[-_MAX_SEEN_EVENT_IDS:],
    }
    tmp = dst.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, dst)
    return dst


def load_tracked_devices(base_dir: Path) -> List[TrackedDevice]:
    """Load persisted tracked devices from Owner's local data/devices_registry.json."""
    devices, _ = _load_registry_raw(base_dir)
    return sorted(
        devices.values(),
        key=lambda d: (d.last_seen_at or "", d.first_seen_at or "", d.computer_name.lower()),
        reverse=True,
    )


def _merge_checkin_event(
    devices: Dict[str, TrackedDevice],
    ev: dict,
    blocked_set: set,
) -> bool:
    """Merge a single decrypted check-in dict into devices map. Returns True if newly discovered device."""
    dev_id = str(ev.get("device_id") or "").strip().upper()
    if not dev_id:
        return False
    ts = str(ev.get("ts") or datetime.now().strftime("%Y-%m-%d %H:%M:%S")).strip()
    event_kind = str(ev.get("event") or "login_ok").strip()
    is_new = dev_id not in devices
    rec = devices.get(dev_id) or TrackedDevice(device_id=dev_id, first_seen_at=ts)

    if ev.get("computer_name"):
        rec.computer_name = str(ev["computer_name"]).strip()[:64]
    if ev.get("windows_user"):
        rec.windows_user = str(ev["windows_user"]).strip()[:64]
    if ev.get("os_info"):
        rec.os_info = str(ev["os_info"]).strip()[:64]
    if ev.get("username"):
        rec.username = str(ev["username"]).strip()[:64]
    if ev.get("app_version"):
        rec.app_version = str(ev["app_version"]).strip()[:32]

    if not rec.first_seen_at or (ts and ts < rec.first_seen_at):
        rec.first_seen_at = ts
    if not rec.last_seen_at or (ts and ts >= rec.last_seen_at):
        rec.last_seen_at = ts
        rec.last_event = event_kind

    if event_kind in ("login_ok", "session_resume"):
        rec.login_count += 1
    elif event_kind in ("login_fail", "blocked_attempt"):
        rec.failed_attempts += 1

    rec.is_blocked = dev_id in blocked_set
    devices[dev_id] = rec
    return is_new


def poll_ntfy_checkin_events(repo: str, topic: str, timeout: int = 12) -> List[Tuple[str, dict]]:
    """Poll encrypted check-in events from ntfy.sh cache and return [(event_id, payload_dict), ...]."""
    clean_topic = (topic or "").strip()
    if not clean_topic:
        return []
    url = f"{NTFY_BASE_URL}/{urllib.parse.quote(clean_topic, safe='')}/json?poll=1&since=all"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT}, method="GET")
    results: List[Tuple[str, dict]] = []
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw_text = resp.read().decode("utf-8", errors="replace")
    for line in raw_text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        if not isinstance(obj, dict) or obj.get("event") != "message":
            continue
        ev_id = str(obj.get("id") or "").strip()
        msg_txt = str(obj.get("message") or "").strip()
        decoded = decrypt_checkin_payload(msg_txt, repo=repo, topic=clean_topic)
        if decoded is not None:
            results.append((ev_id, decoded))
    return results


def sync_tracked_devices(
    base_dir: Path,
    github_repo: str = DEFAULT_GITHUB_REPO,
    token: str = "",
    timeout: int = 15,
) -> DeviceSyncResult:
    """Owner Master PC: fetch auth_config from GitHub + harvest all new friend check-ins from cloud."""
    repo = normalize_github_repo(github_repo or DEFAULT_GITHUB_REPO)
    devices, seen_ids = _load_registry_raw(base_dir)
    seen_set = set(seen_ids)

    auth_cfg, _, _ = fetch_remote_auth_config(github_repo=repo, token=token, timeout=timeout)
    if auth_cfg is None:
        raise AuthError("Không đọc được cấu hình xác thực từ GitHub.")

    blocked_set = {d.upper() for d in auth_cfg.blocked_devices}
    new_events = 0
    new_devices = 0
    warn_msg = ""

    if auth_cfg.telemetry_topic:
        try:
            events = poll_ntfy_checkin_events(repo=repo, topic=auth_cfg.telemetry_topic, timeout=min(12, timeout))
            for ev_id, payload in events:
                if ev_id and ev_id in seen_set:
                    continue
                if ev_id:
                    seen_set.add(ev_id)
                    seen_ids.append(ev_id)
                if _merge_checkin_event(devices, payload, blocked_set):
                    new_devices += 1
                new_events += 1
        except Exception as exc:
            warn_msg = f"Tạm chưa quét được kênh đồng bộ máy mới ({exc}); đang hiển thị danh sách đã lưu."

    # Keep blocked flags synchronized for ALL stored devices (and ensure blocked IDs appear even if cleared earlier)
    for dev_id, rec in devices.items():
        rec.is_blocked = dev_id.upper() in blocked_set

    _save_registry_raw(base_dir, devices, seen_ids)
    ordered = sorted(
        devices.values(),
        key=lambda d: (d.last_seen_at or "", d.first_seen_at or "", d.computer_name.lower()),
        reverse=True,
    )
    return DeviceSyncResult(
        devices=ordered,
        auth_config=auth_cfg,
        new_events_count=new_events,
        new_devices_count=new_devices,
        synced_at=datetime.now().strftime("%H:%M:%S %d/%m/%Y"),
        warning=warn_msg,
    )


# ----------------------------------------------------------------------
# Friend Login & Live Session Verification Flows
# ----------------------------------------------------------------------
def authenticate_user(
    base_dir: Path,
    github_repo: str,
    username: str,
    password: str,
    remember: bool = True,
    app_version: str = "",
    token: str = "",
    remote_config: Optional[RemoteAuthConfig] = None,
    send_telemetry: bool = True,
) -> AuthVerifyResult:
    """Authenticate friend credentials online against GitHub auth-state/auth_config.json."""
    u_clean = str(username or "").strip()
    p_raw = str(password or "")
    if not u_clean or not p_raw:
        return AuthVerifyResult(
            ok=False,
            status="invalid_credentials",
            message="Vui lòng nhập đầy đủ Tên đăng nhập và Mật khẩu!",
        )

    etag = ""
    cfg = remote_config
    if cfg is None:
        try:
            cfg, etag, _ = fetch_remote_auth_config(github_repo=github_repo, token=token)
        except AuthError as exc:
            return AuthVerifyResult(ok=False, status="network_error", message=str(exc))

    if cfg is None or not cfg.password_hash:
        return AuthVerifyResult(
            ok=False,
            status="network_error",
            message="Hệ thống xác thực trên GitHub chưa sẵn sàng. Hãy liên hệ Chủ Tool.",
        )

    dev_id = get_device_id()
    if dev_id in {d.upper() for d in cfg.blocked_devices}:
        if send_telemetry:
            send_device_checkin_async(github_repo, cfg, u_clean, app_version=app_version, event="blocked_attempt")
        return AuthVerifyResult(
            ok=False,
            status="blocked",
            message=f"Thiết bị này (Mã máy: {dev_id}) đã bị Chủ Tool tạm khóa quyền truy cập.",
            remote_config=cfg,
            etag=etag,
        )

    user_ok = u_clean.lower() == (cfg.username or DEFAULT_USERNAME).strip().lower()
    pass_ok = verify_password(p_raw, cfg.password_hash)
    if not (user_ok and pass_ok):
        if send_telemetry:
            send_device_checkin_async(github_repo, cfg, u_clean, app_version=app_version, event="login_fail")
        notice = f"\nGhi chú từ Chủ Tool: {cfg.owner_notice}" if cfg.owner_notice else ""
        return AuthVerifyResult(
            ok=False,
            status="invalid_credentials",
            message=f"Sai tên đăng nhập hoặc mật khẩu! Nếu Chủ Tool vừa đổi mật khẩu, hãy xin mật khẩu mới.{notice}",
            remote_config=cfg,
            etag=etag,
        )

    sig = _compute_session_sig(dev_id, cfg.username, cfg.password_version, cfg.password_hash)
    session = LocalAuthSession(
        username=cfg.username,
        password_version=cfg.password_version,
        session_sig=sig,
        device_id=dev_id,
        remember=bool(remember),
        logged_in_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        is_owner=False,
    )
    if remember:
        save_local_session(base_dir, session)
    else:
        clear_local_session(base_dir)

    if send_telemetry:
        send_device_checkin_async(github_repo, cfg, cfg.username, app_version=app_version, event="login_ok")

    return AuthVerifyResult(
        ok=True,
        status="ok",
        message="Đăng nhập thành công!",
        session=session,
        remote_config=cfg,
        etag=etag,
    )


def validate_session_online(
    base_dir: Path,
    github_repo: str,
    session: Optional[LocalAuthSession] = None,
    app_version: str = "",
    token: str = "",
    etag: str = "",
    remote_config: Optional[RemoteAuthConfig] = None,
    send_resume_ping: bool = False,
) -> SessionCheckResult:
    """Validate saved or active friend session against live GitHub password_version & blocked_devices."""
    active = session or load_local_session(base_dir)
    if active is None:
        return SessionCheckResult(valid=False, status="no_session", message="Chưa đăng nhập.")

    dev_id = get_device_id()
    if active.device_id.upper() != dev_id:
        clear_local_session(base_dir)
        return SessionCheckResult(
            valid=False,
            status="no_session",
            message="Phiên đăng nhập không khớp với máy tính hiện tại. Vui lòng đăng nhập lại.",
        )

    cfg = remote_config
    new_etag = etag
    not_modified = False
    if cfg is None:
        try:
            cfg, new_etag, not_modified = fetch_remote_auth_config(
                github_repo=github_repo,
                token=token,
                etag=etag,
            )
        except AuthError as exc:
            return SessionCheckResult(
                valid=False,
                status="network_error",
                message=str(exc),
                session=active,
                etag=etag,
            )

    if not_modified:
        return SessionCheckResult(valid=True, status="valid", session=active, etag=new_etag)

    if cfg is None or not cfg.password_hash:
        return SessionCheckResult(valid=False, status="network_error", message="Không đọc được cấu hình xác thực.", session=active)

    if dev_id in {d.upper() for d in cfg.blocked_devices}:
        clear_local_session(base_dir)
        send_device_checkin_async(github_repo, cfg, active.username, app_version=app_version, event="blocked_attempt")
        return SessionCheckResult(
            valid=False,
            status="blocked",
            message=f"Thiết bị này (Mã máy: {dev_id}) đã bị Chủ Tool khóa quyền sử dụng.",
            remote_config=cfg,
            etag=new_etag,
        )

    expected_sig = _compute_session_sig(dev_id, cfg.username, cfg.password_version, cfg.password_hash)
    if (
        active.password_version != cfg.password_version
        or active.username.strip().lower() != cfg.username.strip().lower()
        or not hmac.compare_digest(active.session_sig, expected_sig)
    ):
        clear_local_session(base_dir)
        notice = f"\nThông báo từ Chủ Tool: {cfg.owner_notice}" if cfg.owner_notice else ""
        return SessionCheckResult(
            valid=False,
            status="password_changed",
            message=f"Chủ Tool vừa thay đổi mật khẩu (Phiên bản MK v{cfg.password_version})! Vui lòng đăng nhập lại bằng mật khẩu mới.{notice}",
            remote_config=cfg,
            etag=new_etag,
        )

    if send_resume_ping:
        send_device_checkin_async(github_repo, cfg, active.username, app_version=app_version, event="session_resume")

    return SessionCheckResult(
        valid=True,
        status="valid",
        session=active,
        remote_config=cfg,
        etag=new_etag,
    )


# ----------------------------------------------------------------------
# Owner Admin Management Actions
# ----------------------------------------------------------------------
def admin_change_credentials(
    github_repo: str,
    token: str,
    new_username: str,
    new_password: str,
    owner_notice: str = "",
    timeout: int = 20,
) -> RemoteAuthConfig:
    """Owner changes username/password -> increments password_version & pushes immediately to GitHub auth-state!"""
    u_clean = str(new_username or "").strip()
    p_raw = str(new_password or "")
    if len(u_clean) < 3:
        raise AuthError("Tên đăng nhập phải có ít nhất 3 ký tự.")
    if len(p_raw) < 6:
        raise AuthError("Mật khẩu mới phải có ít nhất 6 ký tự để đảm bảo an toàn.")

    existing: Optional[RemoteAuthConfig] = None
    try:
        existing, _, _ = fetch_remote_auth_config(github_repo=github_repo, token=token, timeout=timeout)
    except AuthError as exc:
        if "Chưa khởi tạo" not in str(exc) and "404" not in str(exc):
            raise

    dev = get_device_metadata()
    topic = (existing.telemetry_topic if existing and existing.telemetry_topic else f"tzcn_sync_{secrets.token_hex(16)}")
    next_ver = (existing.password_version + 1) if existing else 1
    cfg = RemoteAuthConfig(
        schema_version=1,
        username=u_clean,
        password_hash=hash_password(p_raw),
        password_version=next_ver,
        updated_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        updated_by=dev["computer_name"],
        blocked_devices=list(existing.blocked_devices) if existing else [],
        telemetry_topic=topic,
        custom_telemetry_url=existing.custom_telemetry_url if existing else "",
        owner_notice=str(owner_notice or "").strip(),
    )
    push_remote_auth_config(
        github_repo=github_repo,
        token=token,
        config=cfg,
        commit_message=f"Rotate credentials (password_version={next_ver})",
        timeout=timeout,
    )
    return cfg


def admin_set_device_blocked(
    base_dir: Path,
    github_repo: str,
    token: str,
    device_id: str,
    blocked: bool,
    timeout: int = 20,
) -> RemoteAuthConfig:
    """Remotely lock or unlock a specific friend's PC via GitHub auth-state/auth_config.json."""
    target_id = str(device_id or "").strip().upper()
    if not target_id:
        raise AuthError("Không xác định được Mã máy cần thao tác.")

    cfg, _, _ = fetch_remote_auth_config(github_repo=github_repo, token=token, timeout=timeout)
    if cfg is None:
        raise AuthError("Không đọc được cấu hình xác thực trên GitHub.")

    bset = {d.upper() for d in cfg.blocked_devices}
    if blocked:
        bset.add(target_id)
    else:
        bset.discard(target_id)

    cfg.blocked_devices = sorted(bset)
    cfg.updated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    push_remote_auth_config(
        github_repo=github_repo,
        token=token,
        config=cfg,
        commit_message=f"{'Block' if blocked else 'Unblock'} device {target_id}",
        timeout=timeout,
    )

    devices, seen_ids = _load_registry_raw(base_dir)
    if target_id in devices:
        devices[target_id].is_blocked = blocked
        _save_registry_raw(base_dir, devices, seen_ids)
    return cfg


def admin_update_device_note(base_dir: Path, device_id: str, note: str) -> bool:
    """Save an owner-friendly label/note (e.g. 'Máy anh Nam') for a tracked machine."""
    target_id = str(device_id or "").strip().upper()
    devices, seen_ids = _load_registry_raw(base_dir)
    if target_id not in devices:
        return False
    devices[target_id].note = str(note or "").strip()[:120]
    _save_registry_raw(base_dir, devices, seen_ids)
    return True


def admin_remove_device(base_dir: Path, device_id: str) -> bool:
    """Remove a stale device entry from Owner's local tracking list."""
    target_id = str(device_id or "").strip().upper()
    devices, seen_ids = _load_registry_raw(base_dir)
    if target_id not in devices:
        return False
    del devices[target_id]
    _save_registry_raw(base_dir, devices, seen_ids)
    return True
