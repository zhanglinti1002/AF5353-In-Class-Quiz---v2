"""Google Drive storage bridge via Google Apps Script Web App.

Configured through Streamlit Secrets / environment variables:
  GAS_URL    = https://script.google.com/macros/s/.../exec
  GAS_TOKEN  = token string matching the Apps Script TOKEN constant

Functions:
  drive_enabled() -> bool
  upload_bytes(data, filename, mime) -> file_id
  download_file(file_id) -> (bytes, mime, filename)
  delete_file(file_id) -> bool (Apps Script supports action 'delete' if available)
"""

from __future__ import annotations

import base64
import os
from typing import Optional, Tuple


def _setting(key: str) -> Optional[str]:
    val = os.environ.get(key)
    if val:
        return val.strip()
    try:
        import streamlit as st
        v = st.secrets.get(key)
        if v:
            return str(v).strip()
    except Exception:
        pass
    return None


def drive_enabled() -> bool:
    return bool(_setting("GAS_URL") and _setting("GAS_TOKEN"))


def _post(payload: dict, timeout: int = 40) -> dict:
    import requests
    url = _setting("GAS_URL")
    token = _setting("GAS_TOKEN")
    if not url or not token:
        raise RuntimeError("Google Drive bridge is not configured (GAS_URL / GAS_TOKEN missing)")
    body = dict(payload)
    body["token"] = token
    resp = requests.post(url, json=body, timeout=timeout, allow_redirects=True)
    resp.raise_for_status()
    try:
        data = resp.json()
    except Exception:
        raise RuntimeError(f"Google Drive bridge returned non-JSON response: {resp.text[:200]}")
    if not data.get("ok"):
        raise RuntimeError(f"Google Drive bridge error: {data.get('error', 'unknown error')}")
    return data


def upload_bytes(data: bytes, filename: str, mime: str = "image/jpeg",
                 student_id: Optional[str] = None,
                 exercise_id: Optional[str] = None) -> str:
    """Upload bytes to Google Drive via Apps Script.

    Files are stored under:
      AF5353 In-Class Quiz Uploads / <student_id> / Exercise <exercise_id> / <filename>
    Returns Google Drive file_id.
    """
    payload = {
        "action": "upload",
        "filename": str(filename or "file"),
        "mime": str(mime or "application/octet-stream"),
        "data_b64": base64.b64encode(data).decode("ascii"),
    }
    if student_id:
        payload["student_id"] = str(student_id)
    if exercise_id:
        payload["exercise_id"] = str(exercise_id)
    data = _post(payload)
    fid = data.get("file_id")
    if not fid:
        raise RuntimeError("Google Drive bridge did not return file_id")
    return str(fid)


def download_file(file_id: str) -> Tuple[bytes, str, str]:
    """Download a Drive file by file_id -> (bytes, mime, filename)."""
    data = _post({"action": "get", "file_id": str(file_id)})
    raw = base64.b64decode(data.get("data_b64", ""))
    return raw, str(data.get("mime") or "image/jpeg"), str(data.get("filename") or "file")


def delete_file(file_id: str) -> bool:
    """Best-effort delete (Apps Script code needs action 'delete' to support this)."""
    try:
        _post({"action": "delete", "file_id": str(file_id)})
        return True
    except Exception:
        return False
