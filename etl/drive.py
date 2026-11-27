"""Google Drive folder listing and file download for LUNEVA workbooks."""
from __future__ import annotations

import hashlib
import html as html_lib
import json
import re
import unicodedata
import urllib.parse
import urllib.request
from dataclasses import dataclass
from http.cookiejar import CookieJar
from pathlib import Path

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"


@dataclass(frozen=True)
class DriveFile:
    file_id: str
    name: str
    mime_type: str
    md5_checksum: str | None = None
    modified_time: str | None = None
    size_bytes: int | None = None


def normalize_filename(name: str) -> str:
    return unicodedata.normalize("NFC", name.strip())


def _decode_drive_ivd(escaped: str) -> str:
    """Decode Google Drive _DRIVE_ivd JS string literal into clean UTF-8 text."""
    # Replace JS \xHH and \uHHHH escapes properly without mangling multi-byte UTF-8.
    def _repl_hex(m: re.Match[str]) -> str:
        return chr(int(m.group(1), 16))

    text = re.sub(r"\\x([0-9a-fA-F]{2})", _repl_hex, escaped)
    text = re.sub(r"\\u([0-9a-fA-F]{4})", _repl_hex, text)
    text = text.replace(r"\/", "/").replace(r"\"", '"').replace(r"\\", "\\")
    # If UTF-8 bytes were encoded as latin-1 characters in _DRIVE_ivd, re-decode safely.
    try:
        raw_bytes = text.encode("latin-1")
        decoded = raw_bytes.decode("utf-8")
        return unicodedata.normalize("NFC", decoded)
    except (UnicodeEncodeError, UnicodeDecodeError):
        return unicodedata.normalize("NFC", text)


def list_folder_files(folder_id: str, api_key: str = "") -> list[DriveFile]:
    """List files inside a Google Drive folder (API v3 if key given, else shared-folder parser)."""
    if api_key:
        query = urllib.parse.quote(f"'{folder_id}' in parents and trashed = false")
        fields = urllib.parse.quote("files(id,name,mimeType,md5Checksum,modifiedTime,size)")
        url = f"https://www.googleapis.com/drive/v3/files?q={query}&fields={fields}&pageSize=1000&key={urllib.parse.quote(api_key)}"
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=20) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        return [
            DriveFile(
                file_id=item["id"],
                name=normalize_filename(item["name"]),
                mime_type=item.get("mimeType", ""),
                md5_checksum=item.get("md5Checksum"),
                modified_time=item.get("modifiedTime"),
                size_bytes=int(item["size"]) if item.get("size") else None,
            )
            for item in payload.get("files", [])
        ]

    url = f"https://drive.google.com/drive/folders/{folder_id}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=20) as resp:
        page = resp.read().decode("utf-8", errors="ignore")

    match = re.search(r"window\['_DRIVE_ivd'\]\s*=\s*'([^']+)'", page)
    if not match:
        raise RuntimeError(f"Could not read shared Google Drive folder {folder_id}")

    raw = _decode_drive_ivd(match.group(1))
    pattern = re.compile(
        r'\["([A-Za-z0-9_-]{20,45})",\["' + re.escape(folder_id) + r'"\],"([^"]+)","([^"]+)"'
    )
    results: list[DriveFile] = []
    seen: set[str] = set()
    for m in pattern.finditer(raw):
        fid, name, mime = m.group(1), normalize_filename(m.group(2)), m.group(3)
        if fid in seen:
            continue
        seen.add(fid)
        results.append(DriveFile(file_id=fid, name=name, mime_type=mime))
    return results


def download_file_bytes(file_id: str) -> bytes:
    """Download file bytes from Google Drive, handling confirmation interstitials if present."""
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
    opener.addheaders = [("User-Agent", USER_AGENT)]
    url = f"https://drive.google.com/uc?export=download&id={file_id}"
    with opener.open(url, timeout=60) as resp:
        content_type = (resp.headers.get("Content-Type") or "").lower()
        data = resp.read()

    if "text/html" in content_type and not data.startswith(b"PK"):
        html_text = data.decode("utf-8", errors="ignore")
        form_action = re.search(r'action="([^"]+)"', html_text)
        inputs = dict(re.findall(r'<input[^>]+name="([^"]+)"[^>]+value="([^"]*)"', html_text))
        if form_action and inputs:
            base = html_lib.unescape(form_action.group(1))
            query = urllib.parse.urlencode(inputs)
            sep = "&" if "?" in base else "?"
            with opener.open(f"{base}{sep}{query}", timeout=60) as resp2:
                data = resp2.read()
        else:
            confirm_url = f"https://drive.usercontent.google.com/download?id={file_id}&export=download&confirm=t"
            with opener.open(confirm_url, timeout=60) as resp2:
                data = resp2.read()

    if not data.startswith(b"PK"):
        raise RuntimeError(f"Downloaded payload for Drive file {file_id} is not a valid .xlsx archive")
    return data


def download_to_path(drive_file: DriveFile, dest_dir: Path) -> tuple[Path, str, int]:
    """Download DriveFile into dest_dir and return (path, sha256_hex, size_bytes)."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", drive_file.name)
    data = download_file_bytes(drive_file.file_id)
    file_hash = hashlib.sha256(data).hexdigest()
    target = dest_dir / safe_name
    target.write_bytes(data)
    return target, file_hash, len(data)
