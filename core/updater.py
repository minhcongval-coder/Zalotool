"""Zero-Git GitHub Auto-Updater, Safe Code Patcher, and Clean Publisher for TOOL ZALO CÁ NHÂN."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

GITHUB_API_BASE = "https://api.github.com"
GITHUB_RAW_BASE = "https://raw.githubusercontent.com"
USER_AGENT = "ToolZaloCaNhan-Updater/1.0"

# STRICT WHITELIST: ONLY code, manifest, and launcher files are ever updated or published.
# User's personal folders (data/, reports/, .venv/) are NEVER touched or uploaded!
ALLOWED_ROOT_FILES = (
    "main.py",
    "requirements.txt",
    "version.json",
    ".gitignore",
    "HUONG_DAN_SU_DUNG.txt",
    "1_Cai_Dat_Moi_Truong.bat",
    "2_Mo_Tool_Zalo.bat",
    "1_Cai_Dat_Moi_Truong_MacBook.command",
    "2_Mo_Tool_Zalo_MacBook.command",
)
ALLOWED_CODE_DIRS = ("core", "ui")
REQUIRED_ARCHIVE_FILES = ("main.py", "core/zalo_driver.py", "ui/main_window.py")
PROTECTED_PREFIXES = ("data/", "reports/", ".venv/", "venv/")

# Guardrail regexes preventing accidental credential or personal data upload to GitHub
FORBIDDEN_PUBLISH_PATTERNS: Tuple[Tuple[str, str], ...] = (
    (r"\bghp_[A-Za-z0-9]{20,}\b", "GitHub Classic Token (ghp_...)"),
    (r"\bgithub_pat_[A-Za-z0-9_]{20,}\b", "GitHub Fine-grained Token (github_pat_...)"),
    (r"\bgho_[A-Za-z0-9]{20,}\b", "GitHub OAuth Token (gho_...)"),
    (r"c:\\users\\hp\\", "Đường dẫn cá nhân C:\\Users\\HP\\"),
)

ProgressCallback = Callable[[int, str], None]


class UpdaterError(Exception):
    """User-facing Vietnamese error raised during update check, download, apply, or publish."""


@dataclass
class VersionManifest:
    version: str = "1.0.0"
    released_at: str = ""
    github_repo: str = ""
    branch: str = "main"
    changelog: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict) -> "VersionManifest":
        data = raw if isinstance(raw, dict) else {}
        return cls(
            version=str(data.get("version") or "1.0.0").strip().lstrip("vV") or "1.0.0",
            released_at=str(data.get("released_at") or "").strip(),
            github_repo=str(data.get("github_repo") or "").strip(),
            branch=str(data.get("branch") or "main").strip() or "main",
            changelog=str(data.get("changelog") or "").strip(),
        )


@dataclass
class UpdateCheckResult:
    current_version: str
    latest_version: str
    has_update: bool
    released_at: str = ""
    changelog: str = ""
    download_url: str = ""
    repo: str = ""
    branch: str = "main"
    source: str = "branch"  # "branch" | "release"
    message: str = ""


@dataclass
class UpdateApplyResult:
    success: bool
    old_version: str
    new_version: str
    updated_files: List[str] = field(default_factory=list)
    backup_dir: str = ""
    requirements_changed: bool = False
    pip_installed: bool = False
    pip_output: str = ""
    message: str = ""


@dataclass
class PublishResult:
    success: bool
    repo: str
    branch: str
    version: str
    commit_sha: str = ""
    uploaded_count: int = 0
    total_files: int = 0
    release_url: str = ""
    repo_url: str = ""
    message: str = ""


# ----------------------------------------------------------------------
# Version & Repo Normalization Helpers
# ----------------------------------------------------------------------
def parse_version(ver: str) -> Tuple[int, ...]:
    """Parse version strings like '1.0.2', 'v1.2.10', '2.0' into integer tuples."""
    clean = str(ver or "").strip().lstrip("vV")
    nums = [int(x) for x in re.findall(r"\d+", clean)]
    return tuple(nums) if nums else (0,)


def compare_versions(local_ver: str, remote_ver: str) -> int:
    """Compare two version strings. Returns -1 if remote > local, 0 if equal, 1 if local > remote."""
    a = parse_version(local_ver)
    b = parse_version(remote_ver)
    n = max(len(a), len(b))
    a_pad = a + (0,) * (n - len(a))
    b_pad = b + (0,) * (n - len(b))
    if a_pad < b_pad:
        return -1
    if a_pad > b_pad:
        return 1
    return 0


def is_valid_version(ver: str) -> bool:
    clean = str(ver or "").strip().lstrip("vV")
    return bool(re.fullmatch(r"\d+(?:\.\d+){1,3}", clean))


def suggest_next_version(current_ver: str) -> str:
    """Bump patch component: '1.0.0' -> '1.0.1', '1.2' -> '1.2.1'."""
    parts = list(parse_version(current_ver))
    while len(parts) < 3:
        parts.append(0)
    parts[-1] += 1
    return ".".join(str(x) for x in parts)


def normalize_github_repo(raw: str) -> str:
    """Normalize 'owner/repo' or full GitHub URL into canonical 'owner/repo'."""
    txt = str(raw or "").strip()
    if not txt:
        raise UpdaterError("Chưa nhập địa chỉ kho GitHub (dạng: ten-tai-khoan/ten-kho, ví dụ: minhcong/zalotool).")

    txt = re.sub(r"^https?://", "", txt, flags=re.IGNORECASE)
    txt = re.sub(r"^(?:www\.)?github\.com/", "", txt, flags=re.IGNORECASE)
    txt = txt.split("?")[0].split("#")[0].strip("/")
    if txt.endswith(".git"):
        txt = txt[:-4]

    parts = [p for p in txt.split("/") if p]
    if len(parts) < 2:
        raise UpdaterError(
            f"Địa chỉ kho GitHub không đúng định dạng: '{raw}'.\n"
            "Hãy nhập đúng dạng 'ten-tai-khoan/ten-kho' (ví dụ: minhcong/zalotool)."
        )
    owner, repo = parts[0], parts[1]
    if not re.fullmatch(r"[A-Za-z0-9._-]+", owner) or not re.fullmatch(r"[A-Za-z0-9._-]+", repo):
        raise UpdaterError(f"Tên kho GitHub chứa ký tự không hợp lệ: '{owner}/{repo}'.")
    return f"{owner}/{repo}"


def read_local_manifest(base_dir: Path) -> VersionManifest:
    """Read local version.json from base_dir (returns default v1.0.0 manifest if absent)."""
    p = Path(base_dir) / "version.json"
    if not p.is_file():
        return VersionManifest()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return VersionManifest.from_dict(raw)
    except Exception:
        return VersionManifest()


def write_local_manifest(base_dir: Path, manifest: VersionManifest) -> Path:
    """Atomically write version.json (never stores any secrets/tokens)."""
    p = Path(base_dir) / "version.json"
    payload = {
        "version": str(manifest.version or "1.0.0").strip().lstrip("vV") or "1.0.0",
        "released_at": str(manifest.released_at or datetime.now().strftime("%Y-%m-%d")).strip(),
        "github_repo": str(manifest.github_repo or "").strip(),
        "branch": str(manifest.branch or "main").strip() or "main",
        "changelog": str(manifest.changelog or "").strip(),
    }
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)
    return p


def resolve_effective_repo_and_branch(
    base_dir: Path,
    settings_repo: str = "",
    settings_branch: str = "",
) -> Tuple[str, str]:
    """Resolve effective GitHub repo & branch (user setting first, else local version.json)."""
    manifest = read_local_manifest(base_dir)
    repo = (settings_repo or "").strip() or (manifest.github_repo or "").strip()
    branch = (settings_branch or "").strip() or (manifest.branch or "").strip() or "main"
    return repo, branch


# ----------------------------------------------------------------------
# Whitelist & Privacy Safety Helpers
# ----------------------------------------------------------------------
def is_allowed_update_path(rel_posix: str) -> bool:
    """Return True ONLY for clean whitelisted source/launcher paths; NEVER data/, reports/, or .venv/."""
    rel = rel_posix.replace("\\", "/").lstrip("/")
    if not rel or ".." in rel.split("/") or rel.startswith("/"):
        return False
    low = rel.lower()
    if any(low.startswith(pref) for pref in PROTECTED_PREFIXES):
        return False
    if "__pycache__" in low.split("/"):
        return False
    if rel in ALLOWED_ROOT_FILES:
        return True
    parts = rel.split("/")
    if len(parts) == 2 and parts[0] in ALLOWED_CODE_DIRS and parts[1].endswith(".py"):
        return True
    return False


def collect_clean_publish_files(base_dir: Path) -> Dict[str, bytes]:
    """Collect ONLY clean whitelisted source/launcher files from base_dir as {rel_posix: raw_bytes}."""
    root = Path(base_dir)
    files: Dict[str, bytes] = {}
    for fname in ALLOWED_ROOT_FILES:
        p = root / fname
        if p.is_file():
            raw = p.read_bytes()
            # Ensure macOS .command shell scripts always use clean Unix LF (\n) line endings!
            if fname.endswith(".command"):
                raw = raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
            files[fname] = raw
    for dname in ALLOWED_CODE_DIRS:
        d = root / dname
        if d.is_dir():
            for py_file in sorted(d.glob("*.py")):
                rel = f"{dname}/{py_file.name}"
                if is_allowed_update_path(rel):
                    files[rel] = py_file.read_bytes()
    return files


def audit_files_for_leaks(files: Dict[str, bytes]) -> List[str]:
    """Verify NO personal data, secrets, or protected directories exist in files about to be published."""
    issues: List[str] = []
    for rel, raw in sorted(files.items()):
        if not is_allowed_update_path(rel):
            issues.append(f"File không nằm trong danh sách mã nguồn sạch: {rel}")
            continue
        text = raw.decode("utf-8", errors="ignore")
        for pat, desc in FORBIDDEN_PUBLISH_PATTERNS:
            if re.search(pat, text, flags=re.IGNORECASE):
                issues.append(f"Phát hiện {desc} trong '{rel}'")
    for req in REQUIRED_ARCHIVE_FILES:
        if req not in files:
            issues.append(f"Thiếu file bắt buộc của Tool: {req}")
    return issues


def _git_blob_sha1(data: bytes) -> str:
    """Compute exact Git blob SHA-1 hash locally so unchanged files skip redundant upload."""
    header = f"blob {len(data)}\0".encode("ascii")
    return hashlib.sha1(header + data).hexdigest()


# ----------------------------------------------------------------------
# Safe HTTP Client (Zero extra dependencies, handles GitHub Auth & Redirects)
# ----------------------------------------------------------------------
class _SafeAuthRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Strip Authorization header when GitHub redirects zipball downloads to another host (e.g. codeload/S3)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None:
            old_host = urllib.parse.urlparse(req.full_url).netloc.lower()
            new_host = urllib.parse.urlparse(newurl).netloc.lower()
            if old_host != new_host:
                new_req.remove_header("Authorization")
                new_req.unredirected_hdrs.pop("Authorization", None)
        return new_req


def _build_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_SafeAuthRedirectHandler())


def _github_headers(token: str = "", accept: str = "application/vnd.github+json") -> Dict[str, str]:
    hdrs = {
        "User-Agent": USER_AGENT,
        "Accept": accept,
        "X-GitHub-Api-Version": "2022-11-28",
    }
    tok = (token or "").strip()
    if tok:
        hdrs["Authorization"] = f"Bearer {tok}"
    return hdrs


def _format_http_error(exc: urllib.error.HTTPError, context: str = "") -> str:
    code = getattr(exc, "code", 0)
    body = ""
    try:
        raw = exc.read().decode("utf-8", errors="replace")
        parsed = json.loads(raw)
        body = str(parsed.get("message") or "").strip()
    except Exception:
        body = ""
    suffix = f" ({body})" if body else ""
    if code == 401:
        return f"GitHub Token không hợp lệ hoặc đã hết hạn (401){suffix}. Hãy tạo lại Token đúng quyền."
    if code == 403:
        if "rate limit" in body.lower():
            return (
                "GitHub tạm giới hạn số lượt kiểm tra không cần Token (60 lượt/giờ). "
                "Hãy thử lại sau ít phút hoặc nhập GitHub Token."
            )
        return (
            f"Không đủ quyền truy cập GitHub (403){suffix}. "
            "Nếu là kho riêng tư hoặc đăng bản mới, hãy cấp quyền 'Contents: Read and write' cho Token."
        )
    if code == 404:
        return (
            f"Không tìm thấy dữ liệu trên GitHub (404){suffix}. "
            + (f"{context} " if context else "")
            + "Hãy kiểm tra lại tên kho 'owner/repo', nhánh (main) hoặc quyền xem kho riêng tư."
        )
    if code == 422:
        return f"GitHub từ chối dữ liệu gửi lên (422){suffix}."
    return f"Lỗi kết nối GitHub HTTP {code}{suffix}."


def _http_request_bytes(
    url: str,
    method: str = "GET",
    headers: Optional[Dict[str, str]] = None,
    json_body: Optional[dict] = None,
    timeout: int = 20,
) -> Tuple[int, bytes]:
    data = json.dumps(json_body).encode("utf-8") if json_body is not None else None
    req_hdrs = dict(headers or {})
    if data is not None:
        req_hdrs.setdefault("Content-Type", "application/json; charset=utf-8")
    req = urllib.request.Request(url, data=data, headers=req_hdrs, method=method)
    opener = _build_opener()
    try:
        with opener.open(req, timeout=timeout) as resp:
            return int(resp.status), resp.read()
    except urllib.error.HTTPError:
        raise
    except urllib.error.URLError as exc:
        raise UpdaterError(f"Không kết nối được tới GitHub. Hãy kiểm tra kết nối mạng ({exc.reason}).") from exc
    except TimeoutError as exc:
        raise UpdaterError("Quá thời gian kết nối tới GitHub. Vui lòng thử lại.") from exc


def _http_json(
    url: str,
    method: str = "GET",
    token: str = "",
    json_body: Optional[dict] = None,
    timeout: int = 20,
    context: str = "",
) -> dict:
    try:
        _, raw = _http_request_bytes(
            url,
            method=method,
            headers=_github_headers(token=token),
            json_body=json_body,
            timeout=timeout,
        )
        return json.loads(raw.decode("utf-8")) if raw else {}
    except urllib.error.HTTPError as exc:
        raise UpdaterError(_format_http_error(exc, context=context)) from exc


# ----------------------------------------------------------------------
# Check for Updates (Friend PCs & Owner PC)
# ----------------------------------------------------------------------
def check_github_update(
    base_dir: Path,
    github_repo: str = "",
    branch: str = "",
    token: str = "",
    timeout: int = 18,
) -> UpdateCheckResult:
    """Check GitHub (version.json on branch + latest Release) against the installed local version."""
    local = read_local_manifest(base_dir)
    eff_repo, eff_branch = resolve_effective_repo_and_branch(base_dir, github_repo, branch)
    repo = normalize_github_repo(eff_repo)
    branch_name = eff_branch or "main"

    remote_manifest: Optional[VersionManifest] = None
    last_err: Optional[Exception] = None

    # 1) Fetch version.json directly via GitHub Contents API (instant, uncached, works for Public & Private!)
    api_url = (
        f"{GITHUB_API_BASE}/repos/{repo}/contents/version.json"
        f"?ref={urllib.parse.quote(branch_name, safe='')}"
    )
    try:
        _, raw_bytes = _http_request_bytes(
            api_url,
            headers=_github_headers(token=token, accept="application/vnd.github.raw+json"),
            timeout=timeout,
        )
        remote_manifest = VersionManifest.from_dict(json.loads(raw_bytes.decode("utf-8")))
    except urllib.error.HTTPError as exc:
        # Fallback to raw.githubusercontent.com for public repos if API hit unauthenticated rate limit
        if exc.code in (403, 429) and not (token or "").strip():
            raw_url = f"{GITHUB_RAW_BASE}/{repo}/{urllib.parse.quote(branch_name, safe='')}/version.json"
            try:
                _, raw_bytes = _http_request_bytes(
                    raw_url,
                    headers={"User-Agent": USER_AGENT},
                    timeout=timeout,
                )
                remote_manifest = VersionManifest.from_dict(json.loads(raw_bytes.decode("utf-8")))
            except Exception as raw_exc:
                last_err = UpdaterError(_format_http_error(exc, context=f"Kho '{repo}' nhánh '{branch_name}'."))
        elif exc.code != 404:
            raise UpdaterError(_format_http_error(exc, context=f"Kho '{repo}' nhánh '{branch_name}'.")) from exc
        else:
            last_err = UpdaterError(_format_http_error(exc, context=f"Chưa thấy file version.json trên '{repo}' ({branch_name})."))
    except UpdaterError:
        raise
    except Exception as exc:
        last_err = UpdaterError(f"Không đọc được file version.json trên GitHub: {exc}")

    # 2) Also inspect Latest GitHub Release (if published) so Release tags work seamlessly too
    release_info: Optional[dict] = None
    try:
        _, rel_bytes = _http_request_bytes(
            f"{GITHUB_API_BASE}/repos/{repo}/releases/latest",
            headers=_github_headers(token=token),
            timeout=timeout,
        )
        parsed = json.loads(rel_bytes.decode("utf-8"))
        if isinstance(parsed, dict) and parsed.get("tag_name"):
            release_info = parsed
    except Exception:
        release_info = None

    if remote_manifest is None and release_info is None:
        if isinstance(last_err, UpdaterError):
            raise last_err
        raise UpdaterError(
            f"Không tìm thấy phiên bản nào trên kho GitHub '{repo}'. "
            "Hãy đảm bảo chủ Tool đã bấm 'Đẩy bản cập nhật lên GitHub'."
        )

    # Pick the newest version between branch version.json and latest GitHub Release
    best_ver = remote_manifest.version if remote_manifest else ""
    best_date = remote_manifest.released_at if remote_manifest else ""
    best_log = remote_manifest.changelog if remote_manifest else ""
    best_url = f"{GITHUB_API_BASE}/repos/{repo}/zipball/{urllib.parse.quote(branch_name, safe='')}"
    best_source = "branch"

    if release_info is not None:
        rel_ver = str(release_info.get("tag_name") or "").strip().lstrip("vV")
        rel_zip = str(release_info.get("zipball_url") or "").strip()
        if rel_ver and (not best_ver or compare_versions(best_ver, rel_ver) < 0):
            best_ver = rel_ver
            best_date = str(release_info.get("published_at") or "")[:10]
            best_log = str(release_info.get("body") or "").strip() or best_log
            if rel_zip:
                best_url = rel_zip
            best_source = "release"
        elif rel_ver and best_ver and compare_versions(best_ver, rel_ver) == 0 and not best_log:
            best_log = str(release_info.get("body") or "").strip()

    has_update = compare_versions(local.version, best_ver) < 0
    if has_update:
        msg = f"Đã có phiên bản mới v{best_ver} (máy bạn đang dùng v{local.version})."
    else:
        msg = f"Bạn đang sử dụng phiên bản mới nhất (v{local.version})."

    return UpdateCheckResult(
        current_version=local.version,
        latest_version=best_ver or local.version,
        has_update=has_update,
        released_at=best_date,
        changelog=best_log or "(Không có ghi chú cập nhật)",
        download_url=best_url,
        repo=repo,
        branch=branch_name,
        source=best_source,
        message=msg,
    )


# ----------------------------------------------------------------------
# Safe Download & Apply Update (STRICT WHITELIST — ZERO DATA LOSS!)
# ----------------------------------------------------------------------
def _find_archive_root_prefix(names: List[str]) -> str:
    """Locate the directory prefix inside a GitHub zipball containing main.py."""
    for name in names:
        norm = name.replace("\\", "/").lstrip("/")
        if norm == "main.py":
            return ""
        if norm.endswith("/main.py"):
            parts = norm.split("/")
            if len(parts) == 2:
                return parts[0] + "/"
    return ""


def _read_requirements_text(path: Path) -> str:
    if not path.is_file():
        return ""
    lines = [
        ln.strip()
        for ln in path.read_text(encoding="utf-8", errors="ignore").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    return "\n".join(lines)


def apply_update_from_zip(
    base_dir: Path,
    zip_path: Path,
    expected_repo: str = "",
    expected_branch: str = "",
    install_requirements: bool = True,
    progress_cb: Optional[ProgressCallback] = None,
) -> UpdateApplyResult:
    """Apply ONLY whitelisted code files from zip_path into base_dir with automatic backup.

    GUARANTEE: NEVER touches data/, reports/, or .venv/!
    """
    root = Path(base_dir)
    zp = Path(zip_path)
    if not zp.is_file():
        raise UpdaterError(f"Không tìm thấy gói cập nhật tải về: {zp}")

    old_manifest = read_local_manifest(root)
    old_req_norm = _read_requirements_text(root / "requirements.txt")

    if progress_cb:
        progress_cb(55, "Đang kiểm tra tính toàn vẹn gói cập nhật...")

    try:
        zf = zipfile.ZipFile(zp, "r")
    except zipfile.BadZipFile as exc:
        raise UpdaterError("Gói cập nhật tải về bị lỗi/không đúng định dạng ZIP. Vui lòng thử lại.") from exc

    extracted_files: Dict[str, bytes] = {}
    with zf:
        all_names = [info.filename for info in zf.infolist() if not info.is_dir()]
        prefix = _find_archive_root_prefix(all_names)
        for info in zf.infolist():
            if info.is_dir():
                continue
            raw_name = info.filename.replace("\\", "/").lstrip("/")
            if prefix:
                if not raw_name.startswith(prefix):
                    continue
                rel = raw_name[len(prefix):]
            else:
                rel = raw_name
            if not is_allowed_update_path(rel):
                continue
            extracted_files[rel] = zf.read(info)

    missing_req = [req for req in REQUIRED_ARCHIVE_FILES if req not in extracted_files]
    if missing_req:
        raise UpdaterError(
            "Gói cập nhật trên GitHub không đầy đủ mã nguồn Tool "
            f"(thiếu: {', '.join(missing_req)}). Đã hủy để bảo vệ phiên bản hiện tại!"
        )

    # Automatic backup of every existing file before overwriting
    if progress_cb:
        progress_cb(70, "Đang sao lưu bản cũ trước khi cập nhật...")

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_dir = root / "reports" / f"backup_v{old_manifest.version}_{ts}"
    backup_dir.mkdir(parents=True, exist_ok=True)
    for rel in sorted(extracted_files.keys()):
        dst = root / Path(rel)
        if dst.is_file():
            bk_dst = backup_dir / Path(rel)
            bk_dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dst, bk_dst)

    # Preserve repo link in version.json if remote version.json omitted github_repo
    if "version.json" in extracted_files and expected_repo:
        try:
            rem_m = VersionManifest.from_dict(json.loads(extracted_files["version.json"].decode("utf-8")))
            if not rem_m.github_repo:
                rem_m.github_repo = expected_repo
            if expected_branch and not rem_m.branch:
                rem_m.branch = expected_branch
            extracted_files["version.json"] = (
                json.dumps(rem_m.to_dict(), ensure_ascii=False, indent=2) + "\n"
            ).encode("utf-8")
        except Exception:
            pass

    if progress_cb:
        progress_cb(82, f"Đang cập nhật {len(extracted_files)} file mã nguồn (giữ nguyên 100% Data của bạn)...")

    updated_files: List[str] = []
    for rel, content in sorted(extracted_files.items()):
        dst = root / Path(rel)
        dst.parent.mkdir(parents=True, exist_ok=True)
        if rel.endswith(".command"):
            content = content.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        tmp = dst.with_name(dst.name + ".upd_tmp")
        tmp.write_bytes(content)
        os.replace(tmp, dst)
        if rel.endswith(".command") and os.name != "nt":
            try:
                os.chmod(dst, 0o755)
            except OSError:
                pass
        updated_files.append(rel)

    new_manifest = read_local_manifest(root)
    new_req_norm = _read_requirements_text(root / "requirements.txt")
    req_changed = new_req_norm != old_req_norm and bool(new_req_norm)
    pip_installed = False
    pip_output = ""

    if req_changed and install_requirements:
        if progress_cb:
            progress_cb(90, "Phát hiện thư viện mới trong requirements.txt — đang tự động cập nhật...")
        try:
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pip",
                    "install",
                    "--upgrade",
                    "-r",
                    str(root / "requirements.txt"),
                    "--disable-pip-version-check",
                ],
                capture_output=True,
                text=True,
                timeout=180,
            )
            pip_installed = proc.returncode == 0
            pip_output = (proc.stdout or "")[-400:] + ("\n" + proc.stderr[-400:] if proc.stderr else "")
        except Exception as exc:
            pip_output = str(exc)

    if progress_cb:
        progress_cb(100, f"Cập nhật hoàn tất lên phiên bản v{new_manifest.version}!")

    return UpdateApplyResult(
        success=True,
        old_version=old_manifest.version,
        new_version=new_manifest.version,
        updated_files=updated_files,
        backup_dir=str(backup_dir),
        requirements_changed=req_changed,
        pip_installed=pip_installed,
        pip_output=pip_output.strip(),
        message=(
            f"Đã cập nhật thành công từ v{old_manifest.version} lên v{new_manifest.version} "
            f"({len(updated_files)} file mã nguồn). Toàn bộ Data & Cài đặt của bạn vẫn nguyên vẹn!"
        ),
    )


def download_and_apply_update(
    base_dir: Path,
    check_result: UpdateCheckResult,
    token: str = "",
    install_requirements: bool = True,
    progress_cb: Optional[ProgressCallback] = None,
    timeout: int = 60,
) -> UpdateApplyResult:
    """Download the GitHub zip archive and safely apply it to base_dir."""
    if not check_result.download_url:
        raise UpdaterError("Không có đường dẫn tải bản cập nhật từ GitHub.")

    urls_to_try = [check_result.download_url]
    # Public repo fallback URL if GitHub API zipball hits unauthenticated rate limit
    if check_result.repo and check_result.branch and not (token or "").strip():
        direct_zip = (
            f"https://github.com/{check_result.repo}/archive/refs/heads/"
            f"{urllib.parse.quote(check_result.branch, safe='')}.zip"
        )
        if direct_zip not in urls_to_try:
            urls_to_try.append(direct_zip)

    with tempfile.TemporaryDirectory() as tmp:
        zip_dst = Path(tmp) / "update_package.zip"
        downloaded = False
        last_err: Optional[Exception] = None

        for idx, url in enumerate(urls_to_try):
            if progress_cb:
                progress_cb(10, f"Đang tải bản cập nhật v{check_result.latest_version} từ GitHub...")
            try:
                use_tok = token if "api.github.com" in url else ""
                hdrs = _github_headers(token=use_tok) if "api.github.com" in url else {"User-Agent": USER_AGENT}
                req = urllib.request.Request(url, headers=hdrs, method="GET")
                opener = _build_opener()
                with opener.open(req, timeout=timeout) as resp, zip_dst.open("wb") as fh:
                    total = int(resp.headers.get("Content-Length") or 0)
                    done = 0
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        fh.write(chunk)
                        done += len(chunk)
                        if progress_cb:
                            if total > 0:
                                pct = 10 + min(40, int(done * 40 / total))
                            else:
                                pct = min(48, 15 + done // 25000)
                            progress_cb(pct, f"Đang tải gói cập nhật... ({done // 1024} KB)")
                downloaded = True
                break
            except urllib.error.HTTPError as exc:
                last_err = UpdaterError(_format_http_error(exc, context="Không tải được gói cập nhật."))
                if idx + 1 < len(urls_to_try) and exc.code in (403, 429):
                    continue
                raise last_err from exc
            except urllib.error.URLError as exc:
                raise UpdaterError(f"Mất kết nối khi tải bản cập nhật ({exc.reason}).") from exc

        if not downloaded:
            raise last_err or UpdaterError("Không tải được gói cập nhật từ GitHub.")

        return apply_update_from_zip(
            base_dir=base_dir,
            zip_path=zip_dst,
            expected_repo=check_result.repo,
            expected_branch=check_result.branch,
            install_requirements=install_requirements,
            progress_cb=progress_cb,
        )


# ----------------------------------------------------------------------
# Zero-Git Publisher (Owner PC -> GitHub via pure REST API!)
# ----------------------------------------------------------------------
def publish_release_to_github(
    base_dir: Path,
    github_repo: str,
    token: str,
    new_version: str,
    changelog: str,
    branch: str = "main",
    create_github_release: bool = True,
    progress_cb: Optional[ProgressCallback] = None,
    timeout: int = 25,
) -> PublishResult:
    """Publish clean Tool source code + version.json directly to GitHub WITHOUT installing Git!

    - Whitelists ONLY clean source/launcher files (NEVER data/, reports/, .venv/, or secrets).
    - Auto-handles brand-new empty repositories AND existing repositories.
    - Creates 1 clean atomic commit + optional GitHub Release tag v{new_version}.
    """
    root = Path(base_dir)
    repo = normalize_github_repo(github_repo)
    tok = (token or "").strip()
    if not tok:
        raise UpdaterError("Vui lòng nhập GitHub Personal Access Token (quyền Contents: Read and write) để đẩy bản mới lên GitHub.")

    ver_clean = str(new_version or "").strip().lstrip("vV")
    if not is_valid_version(ver_clean):
        raise UpdaterError(
            f"Số phiên bản '{new_version}' chưa đúng định dạng. Hãy nhập dạng số chấm như 1.0.0 hoặc 1.0.1."
        )
    branch_name = (branch or "main").strip() or "main"
    note_clean = (changelog or "").strip() or f"Cập nhật TOOL ZALO CÁ NHÂN phiên bản v{ver_clean}"

    if progress_cb:
        progress_cb(8, "Đang kiểm tra bảo mật & gom mã nguồn sạch (0 dữ liệu cá nhân)...")

    # Prepare updated manifest bytes (never touches disk until leak audit passes)
    manifest = VersionManifest(
        version=ver_clean,
        released_at=datetime.now().strftime("%Y-%m-%d"),
        github_repo=repo,
        branch=branch_name,
        changelog=note_clean,
    )
    manifest_bytes = (json.dumps(manifest.to_dict(), ensure_ascii=False, indent=2) + "\n").encode("utf-8")

    files = collect_clean_publish_files(root)
    files["version.json"] = manifest_bytes

    leak_issues = audit_files_for_leaks(files)
    if leak_issues:
        raise UpdaterError("CHẶN ĐẨY LÊN GITHUB DO CẢNH BÁO AN TOÀN:\n- " + "\n- ".join(leak_issues))

    if progress_cb:
        progress_cb(18, f"Đang xác thực kho GitHub '{repo}'...")

    repo_meta = _http_json(
        f"{GITHUB_API_BASE}/repos/{repo}",
        token=tok,
        timeout=timeout,
        context=f"Kho '{repo}' chưa tồn tại trên GitHub.",
    )
    repo_html_url = str(repo_meta.get("html_url") or f"https://github.com/{repo}")

    # Check if target branch exists; if repo is brand-new & empty, bootstrap it via Contents API!
    if progress_cb:
        progress_cb(28, f"Đang kiểm tra nhánh '{branch_name}' trên GitHub...")

    head_sha = ""
    remote_tree_shas: Dict[str, str] = {}
    q_branch = urllib.parse.quote(branch_name, safe="")
    ref_get_url = f"{GITHUB_API_BASE}/repos/{repo}/git/ref/heads/{q_branch}"
    ref_patch_url = f"{GITHUB_API_BASE}/repos/{repo}/git/refs/heads/{q_branch}"
    try:
        ref_data = _http_json(ref_get_url, token=tok, timeout=timeout, context=f"Đọc nhánh '{branch_name}'.")
        head_sha = str((ref_data.get("object") or {}).get("sha") or "")
    except UpdaterError as exc:
        # Empty repo (409) or branch not created yet (404) -> bootstrap first commit cleanly
        if "404" in str(exc) or "409" in str(exc) or "empty" in str(exc).lower():
            if progress_cb:
                progress_cb(34, "Kho GitHub còn trống — đang tự động khởi tạo nhánh chính...")
            init_file = ".gitignore" if ".gitignore" in files else "version.json"
            init_b64 = base64.b64encode(files[init_file]).decode("ascii")
            try:
                init_resp = _http_json(
                    f"{GITHUB_API_BASE}/repos/{repo}/contents/{init_file}",
                    method="PUT",
                    token=tok,
                    json_body={
                        "message": f"Init TOOL ZALO CA NHAN v{ver_clean}",
                        "content": init_b64,
                        "branch": branch_name,
                    },
                    timeout=timeout,
                    context=f"Khởi tạo nhánh '{branch_name}' (cần quyền Contents: Read and write).",
                )
            except UpdaterError as init_exc:
                # Some empty repos reject explicit branch param on first commit; retry letting GitHub create default branch
                if "404" in str(init_exc):
                    init_resp = _http_json(
                        f"{GITHUB_API_BASE}/repos/{repo}/contents/{init_file}",
                        method="PUT",
                        token=tok,
                        json_body={
                            "message": f"Init TOOL ZALO CA NHAN v{ver_clean}",
                            "content": init_b64,
                        },
                        timeout=timeout,
                        context="Khởi tạo kho trống (hãy kiểm tra Token đã chọn đúng kho & cấp quyền Contents: Read and write).",
                    )
                else:
                    raise
            head_sha = str((init_resp.get("commit") or {}).get("sha") or "")
            if not head_sha:
                ref_data = _http_json(ref_get_url, token=tok, timeout=timeout)
                head_sha = str((ref_data.get("object") or {}).get("sha") or "")
        else:
            raise

    if not head_sha:
        raise UpdaterError(f"Không lấy được commit hiện tại của nhánh '{branch_name}' trên GitHub.")

    # Inspect current remote tree to avoid re-uploading unchanged files!
    try:
        commit_data = _http_json(
            f"{GITHUB_API_BASE}/repos/{repo}/git/commits/{head_sha}",
            token=tok,
            timeout=timeout,
        )
        base_tree_sha = str((commit_data.get("tree") or {}).get("sha") or "")
        if base_tree_sha:
            tree_data = _http_json(
                f"{GITHUB_API_BASE}/repos/{repo}/git/trees/{base_tree_sha}?recursive=1",
                token=tok,
                timeout=timeout,
            )
            for item in tree_data.get("tree") or []:
                if item.get("type") == "blob" and item.get("path") and item.get("sha"):
                    remote_tree_shas[str(item["path"])] = str(item["sha"])
    except Exception:
        remote_tree_shas = {}

    # Upload blobs ONLY for new or changed files
    tree_entries: List[dict] = []
    uploaded_count = 0
    sorted_paths = sorted(files.keys())
    total_files = len(sorted_paths)

    for idx, rel in enumerate(sorted_paths, 1):
        raw = files[rel]
        local_sha = _git_blob_sha1(raw)
        if remote_tree_shas.get(rel) == local_sha:
            blob_sha = local_sha
        else:
            if progress_cb:
                pct = 38 + int((idx / max(1, total_files)) * 38)
                progress_cb(pct, f"Đang đẩy file lên GitHub ({idx}/{total_files}): {rel}")
            blob_resp = _http_json(
                f"{GITHUB_API_BASE}/repos/{repo}/git/blobs",
                method="POST",
                token=tok,
                json_body={
                    "content": base64.b64encode(raw).decode("ascii"),
                    "encoding": "base64",
                },
                timeout=timeout,
            )
            blob_sha = str(blob_resp.get("sha") or "")
            if not blob_sha:
                raise UpdaterError(f"GitHub không trả về mã blob cho file '{rel}'.")
            uploaded_count += 1

        tree_entries.append({
            "path": rel,
            "mode": "100644",
            "type": "blob",
            "sha": blob_sha,
        })

    if progress_cb:
        progress_cb(80, "Đang tạo bản phát hành (commit) sạch trên GitHub...")

    # Create full clean tree (no base_tree so GitHub ALWAYS mirrors ONLY clean whitelisted files!)
    new_tree = _http_json(
        f"{GITHUB_API_BASE}/repos/{repo}/git/trees",
        method="POST",
        token=tok,
        json_body={"tree": tree_entries},
        timeout=timeout,
    )
    new_tree_sha = str(new_tree.get("sha") or "")
    if not new_tree_sha:
        raise UpdaterError("Không tạo được cây mã nguồn trên GitHub.")

    short_note = note_clean.splitlines()[0][:80]
    new_commit = _http_json(
        f"{GITHUB_API_BASE}/repos/{repo}/git/commits",
        method="POST",
        token=tok,
        json_body={
            "message": f"Release v{ver_clean}: {short_note}",
            "tree": new_tree_sha,
            "parents": [head_sha],
        },
        timeout=timeout,
    )
    new_commit_sha = str(new_commit.get("sha") or "")
    if not new_commit_sha:
        raise UpdaterError("Không tạo được commit phiên bản mới trên GitHub.")

    # GitHub REST API requires PLURAL '/git/refs/heads/{branch}' for PATCH (while GET uses singular '/git/ref/...')!
    _http_json(
        ref_patch_url,
        method="PATCH",
        token=tok,
        json_body={"sha": new_commit_sha, "force": False},
        timeout=timeout,
        context=f"Cập nhật nhánh '{branch_name}' lên commit mới.",
    )

    # Save version.json locally AFTER GitHub push succeeds!
    write_local_manifest(root, manifest)

    release_url = ""
    if create_github_release:
        if progress_cb:
            progress_cb(92, f"Đang gắn nhãn GitHub Release v{ver_clean}...")
        try:
            rel_resp = _http_json(
                f"{GITHUB_API_BASE}/repos/{repo}/releases",
                method="POST",
                token=tok,
                json_body={
                    "tag_name": f"v{ver_clean}",
                    "target_commitish": branch_name,
                    "name": f"TOOL ZALO CÁ NHÂN v{ver_clean}",
                    "body": note_clean,
                    "draft": False,
                    "prerelease": False,
                },
                timeout=timeout,
            )
            release_url = str(rel_resp.get("html_url") or "")
        except UpdaterError:
            # Tag may already exist if republishing same version — branch update already succeeded!
            release_url = f"{repo_html_url}/releases"

    if progress_cb:
        progress_cb(100, f"Đã đẩy phiên bản v{ver_clean} lên GitHub thành công!")

    return PublishResult(
        success=True,
        repo=repo,
        branch=branch_name,
        version=ver_clean,
        commit_sha=new_commit_sha,
        uploaded_count=uploaded_count,
        total_files=total_files,
        release_url=release_url or repo_html_url,
        repo_url=repo_html_url,
        message=(
            f"Đã đẩy thành công phiên bản v{ver_clean} lên GitHub ({repo} @ {branch_name})!\n"
            f"Tổng: {total_files} file sạch ({uploaded_count} file thay đổi mới).\n"
            "Các máy tính khác chỉ cần mở Tool -> bấm 'Cập nhật' là nhận được ngay!"
        ),
    )


# ----------------------------------------------------------------------
# Clean Shareable Package Exporter (Pre-linked to owner's GitHub repo!)
# ----------------------------------------------------------------------
def export_clean_share_archive(
    base_dir: Path,
    output_path: Path,
    github_repo: str = "",
    branch: str = "main",
    folder_name: str = "ZALOTOOL",
) -> Path:
    """Export a 100% clean shareable .rar (if WinRAR installed & requested) or .zip archive with zero personal data."""
    root = Path(base_dir)
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    manifest = read_local_manifest(root)
    if (github_repo or "").strip():
        manifest.github_repo = normalize_github_repo(github_repo)
    if (branch or "").strip():
        manifest.branch = branch.strip()

    files = collect_clean_publish_files(root)
    files["version.json"] = (json.dumps(manifest.to_dict(), ensure_ascii=False, indent=2) + "\n").encode("utf-8")

    leak_issues = audit_files_for_leaks(files)
    if leak_issues:
        raise UpdaterError("Không thể đóng gói bản sạch:\n- " + "\n- ".join(leak_issues))

    if out.suffix.lower() == ".rar":
        rar_exe = next(
            (
                p
                for p in (
                    Path(r"C:\Program Files\WinRAR\Rar.exe"),
                    Path(r"C:\Program Files (x86)\WinRAR\Rar.exe"),
                )
                if p.is_file()
            ),
            None,
        )
        if rar_exe is not None:
            with tempfile.TemporaryDirectory() as tmp:
                stage = Path(tmp) / folder_name
                stage.mkdir(parents=True, exist_ok=True)
                for rel, raw in sorted(files.items()):
                    dst = stage / Path(rel)
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.write_bytes(raw)
                (stage / "data").mkdir(parents=True, exist_ok=True)
                (stage / "reports").mkdir(parents=True, exist_ok=True)
                if out.exists():
                    out.unlink()
                proc = subprocess.run(
                    [str(rar_exe), "a", "-r", "-m5", "-ep1", str(out), str(stage)],
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                if proc.returncode != 0 or not out.is_file():
                    raise UpdaterError(f"WinRAR báo lỗi khi đóng gói: {proc.stderr or proc.stdout}")
                return out
        # Fallback cleanly to .zip if WinRAR is not installed on that PC
        out = out.with_suffix(".zip")

    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        now_tuple = datetime.now().timetuple()[:6]
        for rel, raw in sorted(files.items()):
            arcname = f"{folder_name}/{rel}"
            zinfo = zipfile.ZipInfo(arcname, date_time=now_tuple)
            zinfo.compress_type = zipfile.ZIP_DEFLATED
            zinfo.create_system = 3  # Unix POSIX permissions so macOS Finder preserves +x on .command scripts!
            if rel.endswith(".command"):
                raw = raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
                zinfo.external_attr = (0o100755 << 16)
            else:
                zinfo.external_attr = (0o100644 << 16)
            zf.writestr(zinfo, raw)
        # Preserve empty data/ and reports/ directories cleanly
        for empty_dir in (f"{folder_name}/data/", f"{folder_name}/reports/"):
            dinfo = zipfile.ZipInfo(empty_dir, date_time=now_tuple)
            dinfo.create_system = 3
            dinfo.external_attr = (0o040755 << 16) | 0x10
            zf.writestr(dinfo, b"")
    return out
