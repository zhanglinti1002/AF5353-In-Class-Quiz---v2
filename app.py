"""AF5353 In-Class Quiz — Streamlit app (students, TAs, instructor, testing student).

Features
- One URL / QR for everyone (e.g. .../?lecture=1 or .../?lecture=1&ex=1.1).
- Students: see the question, ✋ Raise hand (records queue rank), submit answer
  (+1 point; +1 bonus if correct = total 2), report issues to TA, view total points
  and a coin-bottle (each $1 coin = 1 point).
- TAs / Instructor: live raise-hand queue (who is first, call / award +2 / skip),
  responses & manual marking, issues resolution + point adjustments, manual awards,
  points leaderboard, Excel/CSV export, test data cleanup, exercise management.
- Testing student account: TEST001 / "Testing Student" (role test_student; data
  flagged is_test=1 and excluded from official summaries/exports unless requested).

Run locally:  streamlit run app.py
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import random
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path

import numpy as np
import pandas as pd
import streamlit as st
import streamlit.components.v1 as components
from PIL import Image, ImageOps

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import config
import db
import google_drive
from scripts.coin_bottle import coin_bottle_svg
from review_pdf import build_review_pdf
from teacher_report_pdf import build_teacher_report_pdf
from slide_workbook_pdf import build_workbook_pdf

st.set_page_config(page_title=config.APP_TITLE, page_icon="📈", layout="wide")


@st.cache_resource
def _bootstrap():
    conn = db.get_connection()
    try:
        db.create_schema(conn)
        exercises, _ = db.load_exercises_json()
        db.upsert_exercises(conn, exercises, overwrite=False)
        db.seed_default_users(conn)
    finally:
        conn.close()
    return True


_bootstrap()

COOKIE_NAME = "af5353_quiz_student"
_PDF_BUILD_LOCK = threading.Lock()
COOKIE_MAX_AGE_DAYS = 60


@st.cache_data(show_spinner=False)
def _brand_image_b64(filename: str) -> str:
    path = config.ASSETS_DIR / filename
    if not path.exists():
        return ""
    return base64.b64encode(path.read_bytes()).decode("ascii")


def _render_brand_header(banner_height: int = 140):
    """Top PolyU logo bar + Asset-Allocation banner (shown at the top of every page)."""
    logo = _brand_image_b64("Picture_polyulogo.png")
    banner = _brand_image_b64("Asset-Allocation.jpg")
    mobile_banner_h = min(int(banner_height), 150)
    logo_html = (f'<img class="af5353-logo" src="data:image/png;base64,{logo}" '
                 f'alt="PolyU logo"/>') if logo else ""
    banner_html = ""
    if banner:
        banner_html = f"""
        <div class="af5353-banner">
          <img src="data:image/jpeg;base64,{banner}" alt="Asset Allocation banner"/>
          <div class="af5353-grad"></div>
          <div class="af5353-tag">📈 Trading Strategies &amp; Portfolio Management · Asset Allocation</div>
        </div>
        """
    html = f"""
    <style>
      .af5353-head {{
        display: flex; align-items: center; gap: 14px; background: #ffffff;
        border: 1px solid #d5e0ee; border-radius: 14px; padding: 10px 16px;
        margin: 0 0 10px 0; box-shadow: 0 1px 4px rgba(20,45,80,0.08);
      }}
      .af5353-logo {{ height: 48px; width: auto; max-width: 100%; object-fit: contain; }}
      .af5353-title {{ font-size: 21px; font-weight: 800; color: #1F3864; line-height: 1.25; }}
      .af5353-sub {{ font-size: 12.5px; color: #3B5B8C; font-weight: 600; }}
      .af5353-banner {{
        position: relative; height: {int(banner_height)}px; border-radius: 14px;
        overflow: hidden; margin: 0 0 14px 0; border: 1px solid #c9d8ea;
        background: #eaf1f9;
      }}
      .af5353-banner img {{
        width: 100%; height: 100%; object-fit: cover; object-position: center 55%;
        display: block;
      }}
      .af5353-grad {{
        position: absolute; inset: 0;
        background: linear-gradient(90deg, rgba(12,28,55,0.62) 0%, rgba(12,28,55,0.20) 55%, rgba(12,28,55,0.0) 100%);
      }}
      .af5353-tag {{
        position: absolute; left: 22px; bottom: 14px; color: #ffffff;
        font-weight: 700; font-size: 18px; text-shadow: 0 1px 5px rgba(0,0,0,0.55);
      }}
      @media (max-width: 640px) {{
        .af5353-head {{
          flex-direction: column; align-items: center; text-align: center;
          gap: 6px; padding: 8px 10px;
        }}
        .af5353-logo {{ height: 34px; }}
        .af5353-title {{ font-size: 16px; }}
        .af5353-sub {{ font-size: 10px; }}
        .af5353-banner {{ height: {mobile_banner_h}px; border-radius: 10px; }}
        .af5353-tag {{ font-size: 12px; left: 12px; bottom: 8px; }}
      }}
    </style>
    <div class="af5353-head">
      {logo_html}
      <div>
        <div class="af5353-title">AF5353 In-Class Quiz</div>
        <div class="af5353-sub">Trading Strategies and Portfolio Management &nbsp;·&nbsp; Asset Allocation</div>
      </div>
    </div>
    {banner_html}
    """
    if hasattr(st, "html"):
        st.html(html)
    else:
        st.markdown(html, unsafe_allow_html=True)


try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except Exception:
    pass

MAX_PHOTOS_PER_ANSWER = 3
MAX_PHOTO_SIDE = 1600


def _prepare_photo(uploaded_file):
    """Resize/convert an uploaded image to JPEG and return a payload dict for DB storage."""
    raw = uploaded_file.getvalue()
    if len(raw) > 20 * 1024 * 1024:
        raise ValueError("Image too large (max 20 MB)")
    img = Image.open(io.BytesIO(raw))
    img = ImageOps.exif_transpose(img)
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    img.thumbnail((MAX_PHOTO_SIDE, MAX_PHOTO_SIDE))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=82, optimize=True)
    data = buf.getvalue()
    base = Path(getattr(uploaded_file, "name", "photo")).stem or "photo"
    return {"filename": f"{base}.jpg", "mime": "image/jpeg",
            "size_bytes": len(data),
            "data_b64": base64.b64encode(data).decode("ascii")}


_DRIVE_CACHE = {}


def _drive_download_bytes(file_id):
    fid = str(file_id or "")
    if not fid:
        return None
    if fid in _DRIVE_CACHE:
        return _DRIVE_CACHE[fid]
    try:
        raw, mime, fname = google_drive.download_file(fid)
        _DRIVE_CACHE[fid] = raw
        return raw
    except Exception:
        return None


def _prefetch_drive(fids):
    """Download several Drive files concurrently into the in-memory cache."""
    todo = [str(f) for f in dict.fromkeys(fids) if f and str(f) not in _DRIVE_CACHE]
    if not todo:
        return
    workers = min(6, len(todo))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(_drive_download_bytes, todo))


def _drive_upload_payloads(photo_payload, student_id=None, exercise_id=None):
    """Upload prepared photo payloads to Google Drive concurrently; return DB photo dicts."""
    if not photo_payload:
        return []

    def _one(p):
        raw_img = base64.b64decode(p["data_b64"])
        fid = google_drive.upload_bytes(raw_img, p.get("filename", "photo.jpg"),
                                        p.get("mime", "image/jpeg"),
                                        student_id=student_id, exercise_id=exercise_id)
        return {"filename": p.get("filename", "photo.jpg"),
                "mime": p.get("mime", "image/jpeg"),
                "size_bytes": p.get("size_bytes", 0),
                "drive_file_id": fid, "data_b64": ""}

    with ThreadPoolExecutor(max_workers=min(4, len(photo_payload))) as ex:
        return list(ex.map(_one, photo_payload))


def _photo_data_b64(p):
    """Return base64 bytes for a photo row (supports legacy base64 or Google Drive file_id)."""
    b64 = p.get("data_b64") or ""
    if b64:
        return b64
    fid = p.get("drive_file_id")
    if fid:
        raw = _drive_download_bytes(fid)
        if raw is not None:
            return base64.b64encode(raw).decode("ascii")
    return ""


def _photo_with_data(p):
    q = dict(p)
    q["data_b64"] = _photo_data_b64(p)
    return q


def _parse_hw_pages(resp, allow_drive=False):
    """Return list of handwriting page data URLs (supports legacy single value and JSON list)."""
    if not resp:
        return []
    raw = str(resp.get("handwriting") or "").strip()
    pages = []
    if raw.startswith("["):
        try:
            arr = json.loads(raw)
            if isinstance(arr, list):
                pages = [str(x) for x in arr if isinstance(x, str) and x]
        except Exception:
            pages = []
    elif raw:
        pages = [raw]
    if not pages and allow_drive:
        fid = resp.get("handwriting_file_id")
        if fid:
            rawb = _drive_download_bytes(fid)
            if rawb is not None:
                pages = ["data:image/png;base64," + base64.b64encode(rawb).decode("ascii")]
    return pages


def _handwriting_photo_dicts(resp, prefix="handwriting"):
    """Return photo-dict list for all handwriting pages (for display/PDF)."""
    pages = _parse_hw_pages(resp, allow_drive=True)
    out = []
    for idx, url in enumerate(pages, start=1):
        fname = f"{prefix}_{idx}.png" if len(pages) > 1 else "handwriting.png"
        p = _data_url_to_photo(url, fname)
        if p:
            out.append(p)
    return out


def _handwriting_data_url(resp):
    """Return first handwriting page data URL (legacy helper)."""
    pages = _parse_hw_pages(resp, allow_drive=True)
    return pages[0] if pages else ""


def _show_photos(photos, width=260):
    for p in photos:
        try:
            b64 = _photo_data_b64(p)
            if not b64:
                raise ValueError("empty photo")
            raw = base64.b64decode(b64)
            st.image(io.BytesIO(raw), caption=p.get("filename") or "photo", width=width)
        except Exception:
            st.caption("(could not display photo)")


# Embedded drawing-pad HTML written to a temp directory at runtime so the
# component always loads even if GitHub folder uploads missed nested assets.
_DRAWING_PAD_HTML = '<!DOCTYPE html>\n<html>\n<head>\n<meta charset="utf-8" />\n<style>\n  html, body {\n    margin: 0; padding: 0; background: transparent; font-family: Arial, Helvetica, sans-serif;\n    -webkit-user-select: none; user-select: none;\n    -webkit-touch-callout: none;\n    -webkit-tap-highlight-color: transparent;\n    overscroll-behavior: none;\n  }\n  #wrap { width: 100%; }\n  #padbox {\n    position: relative; border: 1.5px solid #b9c8db; border-radius: 8px;\n    overflow: auto; background: #ffffff; height: 360px;\n  }\n  #stage { position: relative; width: 100%; height: 360px; min-width: 100%; background: #ffffff; }\n  #bgLayer {\n    position: absolute; inset: 0; z-index: 0; background-color: #ffffff;\n    background-size: 100% 100%; background-position: center; background-repeat: no-repeat;\n  }\n  canvas {\n    position: absolute; left: 0; top: 0; width: 100%; height: 100%;\n    display: block; touch-action: none; cursor: crosshair;\n    -webkit-user-select: none; user-select: none;\n    -webkit-touch-callout: none;\n    -webkit-tap-highlight-color: transparent;\n    z-index: 1;\n  }\n  #gridOverlay {\n    position: absolute; inset: 0; z-index: 5; pointer-events: none;\n    background-image:\n      linear-gradient(to right, rgba(31,56,100,0.16) 1px, transparent 1px),\n      linear-gradient(to bottom, rgba(31,56,100,0.16) 1px, transparent 1px);\n    background-size: 24px 24px;\n  }\n  #hint { display: none !important; }\n  #bar { margin-top: 8px; display: flex; flex-direction: column; gap: 7px; }\n  .row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }\n  .toolbtn { background: #f0f4fa; border: 1px solid #b9c8db; color: #1f3864; border-radius: 6px;\n             padding: 6px 11px; font-size: 13px; cursor: pointer; }\n  .toolbtn:hover { background: #e2ebf6; }\n  .toolbtn:disabled { opacity: 0.45; cursor: default; }\n  .toolbtn.active { background: #1f3864; color: #ffffff; border-color: #1f3864; }\n  #save { background: #1e8449; color: #ffffff; border-color: #1e8449; font-weight: 700; }\n  #save:hover { background: #196f3d; }\n  .sizebox { display: flex; align-items: center; gap: 6px; color: #1f3864; font-size: 12.5px; }\n  .sizebox input[type=range] { width: 85px; }\n  #pageSel { font-size: 13px; padding: 4px 6px; border: 1px solid #b9c8db; border-radius: 6px; color: #1f3864; }\n  .lbl { font-size: 12.5px; color: #1f3864; }\n  #note { color: #7b8a9c; font-size: 12px; }\n</style>\n</head>\n<body>\n<div id="wrap">\n  <div id="padbox">\n    <div id="stage">\n      <div id="bgLayer"></div>\n      <canvas id="pad" width="2000" height="1125"></canvas>\n      <div id="gridOverlay"></div>\n      <div id="hint">Draw here with mouse / finger / stylus</div>\n    </div>\n  </div>\n  <div id="bar">\n    <div class="row" id="tools">\n      <button id="pen" class="toolbtn active" type="button">✏️ Pen</button>\n      <button id="eraser" class="toolbtn" type="button">🧽 Eraser</button>\n      <button id="pan" class="toolbtn" type="button">🖐 Pan</button>\n      <span class="sizebox">\n        <label for="size">Size</label>\n        <input id="size" type="range" min="0.8" max="4" step="0.2" value="1.6" />\n      </span>\n      <button id="clear" class="toolbtn" type="button">Clear</button>\n      <button id="save" class="toolbtn" type="button">💾 Save drawing</button>\n      <label class="lbl"><input id="gridChk" type="checkbox" checked /> Grid</label>\n    </div>\n    <div class="row" id="pagebar">\n      <button id="prevPage" class="toolbtn" type="button">◀ Prev</button>\n      <select id="pageSel"></select>\n      <button id="nextPage" class="toolbtn" type="button">Next ▶</button>\n      <button id="addPage" class="toolbtn" type="button">＋ New page</button>\n      <button id="delPage" class="toolbtn" type="button">🗑 Delete page</button>\n      <button id="upPage" class="toolbtn" type="button">↑ Move up</button>\n      <button id="downPage" class="toolbtn" type="button">↓ Move down</button>\n      <span class="lbl">Zoom</span>\n      <button id="zoomOut" class="toolbtn" type="button">−</button>\n      <span id="zoomLbl" class="lbl">100%</span>\n      <button id="zoomIn" class="toolbtn" type="button">+</button>\n      <button id="zoomReset" class="toolbtn" type="button">Reset</button>\n    </div>\n    <span id="note">Draw freely — you can add multiple pages, reorder/delete pages, then click 💾 Save drawing.</span>\n  </div>\n</div>\n<script>\n(function () {\n  var canvas = document.getElementById("pad");\n  var ctx = canvas.getContext("2d");\n  var stage = document.getElementById("stage");\n  var padbox = document.getElementById("padbox");\n  var bgLayer = document.getElementById("bgLayer");\n  var gridOverlay = document.getElementById("gridOverlay");\n  var workbookMode = false;\n  var hint = document.getElementById("hint");\n  var note = document.getElementById("note");\n  var sizeInput = document.getElementById("size");\n  var penBtn = document.getElementById("pen");\n  var eraserBtn = document.getElementById("eraser");\n  var panBtn = document.getElementById("pan");\n  var pageSel = document.getElementById("pageSel");\n  var gridChk = document.getElementById("gridChk");\n  var zoomLbl = document.getElementById("zoomLbl");\n\n  var drawing = false;\n  var panning = false;\n  var panStartX = 0, panStartY = 0, panScrollL = 0, panScrollT = 0;\n  var lastX = 0, lastY = 0;\n  var strokePrev = null;\n  var strokeMid = null;\n  var SMOOTH_ALPHA = 0.45;\n  var hasInk = false;\n  var tool = "pen";\n  var zoom = 1.0;\n  var baseStageHeight = 360;\n  var MAX_PAGES = 10;\n  var pages = [""];\n  var cur = 0;\n  var lastSent = null;\n  var lastExternal = null;\n  var initialized = false;\n\n  function hardenParent() {\n    try {\n      var P = window.parent;\n      var doc = P && P.document;\n      if (!doc) return;\n      if (!doc.getElementById("af5353-pad-noselect")) {\n        var st = doc.createElement("style");\n        st.id = "af5353-pad-noselect";\n        st.textContent = "body, body * { -webkit-user-select: none !important; user-select: none !important; -webkit-touch-callout: none !important; -webkit-tap-highlight-color: transparent !important; }";\n        (doc.head || doc.documentElement).appendChild(st);\n      }\n      if (!P.__af5353PadHarden) {\n        P.__af5353PadHarden = true;\n        doc.addEventListener("selectstart", function (e) { e.preventDefault(); }, true);\n        doc.addEventListener("contextmenu", function (e) { e.preventDefault(); }, true);\n      }\n    } catch (e) {}\n  }\n  function clearParentSelection() {\n    try {\n      var P = window.parent;\n      if (P && P.getSelection) { P.getSelection().removeAllRanges(); }\n    } catch (e) {}\n  }\n  hardenParent();\n\n  function setNote(msg, isError) {\n    note.textContent = msg;\n    note.style.color = isError ? "#c0392b" : "#7b8a9c";\n  }\n  function setSavedNote(msg) {\n    note.textContent = msg;\n    note.style.color = "#1e8449";\n  }\n\n  function setFrame() {\n    try {\n      var h = Math.ceil(document.getElementById("wrap").scrollHeight) + 8;\n      window.parent.postMessage({ isStreamlitMessage: true, type: "streamlit:setFrameHeight", height: h }, "*");\n    } catch (e) {}\n  }\n\n  function sendValue(imgs) {\n    lastSent = JSON.stringify(imgs);\n    try {\n      window.parent.postMessage({\n        isStreamlitMessage: true,\n        type: "streamlit:setComponentValue",\n        value: { images: imgs },\n        dataType: "json"\n      }, "*");\n    } catch (e) {}\n  }\n\n  function cssStrokeWidth() {\n    var v = parseFloat(sizeInput.value);\n    if (isNaN(v)) v = 1.6;\n    return (tool === "eraser") ? Math.max(8, v * 6) : v;\n  }\n  function applyStrokeStyle() {\n    var r = canvas.getBoundingClientRect();\n    var scaleX = canvas.width / Math.max(1, r.width);\n    var scaleY = canvas.height / Math.max(1, r.height);\n    var scale = (scaleX + scaleY) / 2.0;\n    ctx.lineCap = "round";\n    ctx.lineJoin = "round";\n    ctx.lineWidth = cssStrokeWidth() * scale;\n    ctx.globalCompositeOperation = (tool === "eraser") ? "destination-out" : "source-over";\n    ctx.strokeStyle = "#12233f";\n  }\n  function clearCanvas() {\n    ctx.clearRect(0, 0, canvas.width, canvas.height);\n    hasInk = false;\n    applyStrokeStyle();\n  }\n  function loadImageToCanvas(dataUrl, done) {\n    if (!dataUrl) {\n      clearCanvas();\n      hint.style.display = "block";\n      hint.textContent = "Draw here with mouse / finger / stylus";\n      if (done) done();\n      return;\n    }\n    var img = new Image();\n    img.onload = function () {\n      ctx.clearRect(0, 0, canvas.width, canvas.height);\n      ctx.drawImage(img, 0, 0, canvas.width, canvas.height);\n      hasInk = true;\n      hint.style.display = "none";\n      applyStrokeStyle();\n      if (done) done();\n    };\n    img.onerror = function () { clearCanvas(); if (done) done(); };\n    img.src = dataUrl;\n  }\n\n  function refreshPageUI() {\n    pageSel.innerHTML = "";\n    for (var i = 0; i < pages.length; i++) {\n      var opt = document.createElement("option");\n      opt.value = String(i);\n      opt.text = "Page " + (i + 1) + " / " + pages.length;\n      pageSel.appendChild(opt);\n    }\n    pageSel.value = String(cur);\n    document.getElementById("prevPage").disabled = (cur <= 0);\n    document.getElementById("nextPage").disabled = (cur >= pages.length - 1);\n    document.getElementById("upPage").disabled = (cur <= 0);\n    document.getElementById("downPage").disabled = (cur >= pages.length - 1);\n    document.getElementById("delPage").textContent = (pages.length <= 1) ? "🗑 Clear page" : "🗑 Delete page";\n  }\n\n  function exportCurrentPage() {\n    if (!hasInk) return "";\n    if (workbookMode) return canvas.toDataURL("image/png");\n    var tmp = document.createElement("canvas");\n    tmp.width = canvas.width; tmp.height = canvas.height;\n    var tctx = tmp.getContext("2d");\n    tctx.fillStyle = "#ffffff";\n    tctx.fillRect(0, 0, tmp.width, tmp.height);\n    tctx.drawImage(canvas, 0, 0);\n    return tmp.toDataURL("image/png");\n  }\n  function syncCurrentPage() {\n    pages[cur] = exportCurrentPage();\n  }\n\n  function loadPage(index) {\n    cur = Math.max(0, Math.min(pages.length - 1, index));\n    refreshPageUI();\n    loadImageToCanvas(pages[cur] || "");\n    if (pages[cur]) {\n      setSavedNote("Showing page " + (cur + 1) + " of " + pages.length + ". Draw to edit it.");\n    } else {\n      setNote("Blank page " + (cur + 1) + " of " + pages.length + ". Draw here.", false);\n    }\n  }\n\n  function layoutStage() {\n    stage.style.width = (zoom * 100) + "%";\n    stage.style.height = Math.round(baseStageHeight * zoom) + "px";\n    applyStrokeStyle();\n  }\n  function updateBaseHeight() {\n    try {\n      var w = padbox.clientWidth || 700;\n      baseStageHeight = Math.max(120, Math.round(w * 9 / 16));\n      padbox.style.height = baseStageHeight + "px";\n      layoutStage();\n      setTimeout(setFrame, 0);\n    } catch (e) {}\n  }\n  function setZoom(z) {\n    zoom = Math.max(0.5, Math.min(2.5, z));\n    layoutStage();\n    zoomLbl.textContent = Math.round(zoom * 100) + "%";\n    setTimeout(setFrame, 0);\n  }\n\n  function setTool(t) {\n    tool = t;\n    penBtn.classList.toggle("active", t === "pen");\n    eraserBtn.classList.toggle("active", t === "eraser");\n    panBtn.classList.toggle("active", t === "pan");\n    canvas.style.cursor = (t === "pan") ? "grab" : "crosshair";\n    applyStrokeStyle();\n    if (hint.style.display !== "none") {\n      hint.textContent = (t === "pan")\n        ? "Pan: drag to move around the zoomed slide"\n        : (t === "eraser"\n          ? "Eraser: drag over ink to erase"\n          : "Draw here with mouse / finger / stylus");\n    }\n  }\n  penBtn.addEventListener("click", function () { setTool("pen"); });\n  eraserBtn.addEventListener("click", function () { setTool("eraser"); });\n  panBtn.addEventListener("click", function () { setTool("pan"); });\n  sizeInput.addEventListener("input", applyStrokeStyle);\n\n  function pos(ev) {\n    var r = canvas.getBoundingClientRect();\n    var sx = canvas.width / Math.max(1, r.width);\n    var sy = canvas.height / Math.max(1, r.height);\n    return { x: (ev.clientX - r.left) * sx, y: (ev.clientY - r.top) * sy };\n  }\n\n  canvas.addEventListener("pointerdown", function (ev) {\n    clearParentSelection();\n    if (tool === "pan") {\n      panning = true;\n      panStartX = ev.clientX; panStartY = ev.clientY;\n      panScrollL = padbox.scrollLeft; panScrollT = padbox.scrollTop;\n      canvas.style.cursor = "grabbing";\n      try { canvas.setPointerCapture(ev.pointerId); } catch (e) {}\n      ev.preventDefault();\n      return;\n    }\n    drawing = true;\n    try { canvas.setPointerCapture(ev.pointerId); } catch (e) {}\n    applyStrokeStyle();\n    var p = pos(ev);\n    lastX = p.x; lastY = p.y;\n    strokePrev = { x: p.x, y: p.y };\n    strokeMid = { x: p.x, y: p.y };\n    ctx.beginPath();\n    ctx.moveTo(p.x, p.y);\n    ctx.lineTo(p.x + 0.1, p.y + 0.1);\n    ctx.stroke();\n    if (tool !== "eraser") hasInk = true;\n    hint.style.display = "none";\n    setNote("Drawing… click 💾 Save drawing when finished.");\n    ev.preventDefault();\n  });\n\n  canvas.addEventListener("pointermove", function (ev) {\n    if (panning) {\n      padbox.scrollLeft = panScrollL - (ev.clientX - panStartX);\n      padbox.scrollTop = panScrollT - (ev.clientY - panStartY);\n      ev.preventDefault();\n      return;\n    }\n    if (!drawing) return;\n    var points = (ev.getCoalescedEvents && ev.getCoalescedEvents().length) ? ev.getCoalescedEvents() : [ev];\n    for (var i = 0; i < points.length; i++) {\n      var raw = pos(points[i]);\n      if (!strokePrev) { strokePrev = raw; strokeMid = raw; continue; }\n      var cur = {\n        x: strokePrev.x + (raw.x - strokePrev.x) * SMOOTH_ALPHA,\n        y: strokePrev.y + (raw.y - strokePrev.y) * SMOOTH_ALPHA\n      };\n      var mid = { x: (strokePrev.x + cur.x) / 2.0, y: (strokePrev.y + cur.y) / 2.0 };\n      ctx.beginPath();\n      ctx.moveTo(strokeMid.x, strokeMid.y);\n      ctx.quadraticCurveTo(strokePrev.x, strokePrev.y, mid.x, mid.y);\n      ctx.stroke();\n      strokePrev = cur;\n      strokeMid = mid;\n      lastX = cur.x; lastY = cur.y;\n    }\n    ev.preventDefault();\n  });\n\n  function finishStroke() {\n    if (panning) {\n      panning = false;\n      canvas.style.cursor = "grab";\n      return;\n    }\n    if (!drawing) return;\n    drawing = false;\n    setTimeout(clearParentSelection, 50);\n    setNote("Unsaved changes — click 💾 Save drawing to attach this drawing.");\n  }\n  canvas.addEventListener("pointerup", finishStroke);\n  canvas.addEventListener("pointercancel", finishStroke);\n  window.addEventListener("pointerup", finishStroke);\n\n  document.getElementById("clear").addEventListener("click", function () {\n    clearCanvas();\n    hint.style.display = "block";\n    hint.textContent = (tool === "eraser")\n      ? "Eraser: drag over ink to erase"\n      : "Draw here with mouse / finger / stylus";\n    setNote("Cleared this page — click 💾 Save drawing to apply.", true);\n  });\n\n  document.getElementById("save").addEventListener("click", function () {\n    syncCurrentPage();\n    sendValue(pages.slice());\n    setSavedNote("✓ Saved " + pages.length + " page(s). You can continue editing and save again.");\n  });\n\n  document.getElementById("prevPage").addEventListener("click", function () {\n    if (cur > 0) { syncCurrentPage(); loadPage(cur - 1); }\n  });\n  document.getElementById("nextPage").addEventListener("click", function () {\n    if (cur < pages.length - 1) { syncCurrentPage(); loadPage(cur + 1); }\n  });\n  pageSel.addEventListener("change", function () {\n    var n = parseInt(pageSel.value, 10);\n    if (!isNaN(n) && n !== cur) { syncCurrentPage(); loadPage(n); }\n  });\n  document.getElementById("addPage").addEventListener("click", function () {\n    if (pages.length >= MAX_PAGES) { setNote("Maximum " + MAX_PAGES + " pages per question.", true); return; }\n    syncCurrentPage();\n    pages.push("");\n    loadPage(pages.length - 1);\n    refreshPageUI();\n    setNote("New blank page added — draw, then click 💾 Save drawing.", false);\n  });\n  document.getElementById("delPage").addEventListener("click", function () {\n    syncCurrentPage();\n    if (pages.length <= 1) {\n      pages = [""];\n      loadPage(0);\n      setNote("Cleared the only page — click 💾 Save drawing to apply.", true);\n      return;\n    }\n    pages.splice(cur, 1);\n    cur = Math.min(cur, pages.length - 1);\n    loadPage(cur);\n    setNote("Page deleted — click 💾 Save drawing to apply.", true);\n  });\n  document.getElementById("upPage").addEventListener("click", function () {\n    if (cur <= 0) return;\n    syncCurrentPage();\n    var tmp = pages[cur - 1]; pages[cur - 1] = pages[cur]; pages[cur] = tmp;\n    cur = cur - 1;\n    loadPage(cur);\n    setNote("Page moved up — click 💾 Save drawing to apply.", false);\n  });\n  document.getElementById("downPage").addEventListener("click", function () {\n    if (cur >= pages.length - 1) return;\n    syncCurrentPage();\n    var tmp = pages[cur + 1]; pages[cur + 1] = pages[cur]; pages[cur] = tmp;\n    cur = cur + 1;\n    loadPage(cur);\n    setNote("Page moved down — click 💾 Save drawing to apply.", false);\n  });\n\n  gridChk.addEventListener("change", function () {\n    gridOverlay.style.display = gridChk.checked ? "block" : "none";\n  });\n  document.getElementById("zoomOut").addEventListener("click", function () { setZoom(zoom - 0.25); });\n  document.getElementById("zoomIn").addEventListener("click", function () { setZoom(zoom + 0.25); });\n  document.getElementById("zoomReset").addEventListener("click", function () { setZoom(1.0); });\n\n  function normalizeImages(v) {\n    if (Array.isArray(v)) return v.filter(function (x) { return typeof x === "string" && x; });\n    if (v && typeof v === "object" && Array.isArray(v.images)) {\n      return v.images.filter(function (x) { return typeof x === "string" && x; });\n    }\n    if (typeof v === "string" && v) return [v];\n    return [];\n  }\n\n  window.addEventListener("message", function (event) {\n    var data = event.data;\n    if (!data || data.type !== "streamlit:render") return;\n    var args = data.args || {};\n    setFrame();\n    var incoming = normalizeImages(args.value);\n    var incomingKey = JSON.stringify(incoming);\n    if (!initialized) {\n      workbookMode = !!args.workbook_mode;\n      var bg = args.background || "";\n      if (bg) { bgLayer.style.backgroundImage = \'url("\' + bg + \'")\'; }\n      if (workbookMode) {\n        ["prevPage", "nextPage", "pageSel", "addPage", "delPage", "upPage", "downPage"].forEach(function (id) {\n          var el = document.getElementById(id);\n          if (el) el.style.display = "none";\n        });\n        gridChk.checked = false;\n        gridOverlay.style.display = "none";\n        MAX_PAGES = 1;\n        hint.textContent = "Write directly on the slide with mouse / finger / stylus";\n      }\n      initialized = true;\n      lastExternal = incomingKey;\n      pages = incoming.length ? incoming.slice() : [""];\n      cur = 0;\n      updateBaseHeight();\n      refreshPageUI();\n      loadPage(0);\n    } else if (incomingKey !== lastExternal) {\n      lastExternal = incomingKey;\n      pages = incoming.length ? incoming.slice() : [""];\n      cur = 0;\n      refreshPageUI();\n      loadPage(0);\n    }\n  });\n\n  refreshPageUI();\n  clearCanvas();\n  updateBaseHeight();\n  window.addEventListener("resize", updateBaseHeight);\n  setTimeout(setFrame, 60);\n  document.addEventListener("contextmenu", function (e) { e.preventDefault(); });\n  document.addEventListener("selectstart", function (e) { e.preventDefault(); });\n  document.addEventListener("dragstart", function (e) { e.preventDefault(); });\n  window.parent.postMessage({ isStreamlitMessage: true, type: "streamlit:componentReady", apiVersion: 1 }, "*");\n  setFrame();\n})();\n</script>\n</body>\n</html>\n'
_DRAWING_DIR = Path(tempfile.gettempdir()) / "af5353_drawing_pad"
try:
    _DRAWING_DIR.mkdir(parents=True, exist_ok=True)
    (_DRAWING_DIR / "index.html").write_text(_DRAWING_PAD_HTML, encoding="utf-8")
    _drawing_pad_component = components.declare_component(
        "drawing_pad_v10", path=str(_DRAWING_DIR))
except Exception:
    _drawing_pad_component = None


_RICH_MATH_HTML = '<!DOCTYPE html>\n<html>\n<head>\n<meta charset="utf-8" />\n<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.16.9/dist/katex.min.css" />\n<script src="https://cdn.jsdelivr.net/npm/katex@0.16.9/dist/katex.min.js"></script>\n<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/mathlive@0.112.1/mathlive-static.css" />\n<script src="https://cdn.jsdelivr.net/npm/mathlive@0.112.1/mathlive.min.js"></script>\n<style>\n  html, body { margin: 0; padding: 0; font-family: Arial, Helvetica, sans-serif; background: transparent; color: #1b2a41; }\n  #wrap { border: 1px solid #c9d8ea; border-radius: 8px; padding: 10px; background: #f8fbff; }\n  #editor {\n    min-height: 170px; max-height: 360px; overflow-y: auto; background: #ffffff;\n    border: 1px solid #b9c8db; border-radius: 6px; padding: 10px 12px;\n    font-size: 16px; line-height: 1.7; white-space: normal; outline: none;\n    -webkit-user-select: text; user-select: text;\n  }\n  #editor:empty:before { content: attr(data-placeholder); color: #9aa9bb; }\n  .math-inline { display: inline-block; margin: 0 3px; vertical-align: middle; cursor: default; }\n  .math-inline .katex { font-size: 1.08em; }\n  .sectionLabel { font-size: 12.5px; font-weight: 700; color: #1f3864; margin: 10px 0 4px 0; }\n  math-field {\n    display: block; width: 100%; box-sizing: border-box; min-height: 64px;\n    font-size: 24px; padding: 6px 8px; background: #ffffff;\n    border: 1px solid #b9c8db; border-radius: 6px;\n  }\n  .toolrow { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 6px; }\n  .tbtn { background: #ffffff; border: 1px solid #b9c8db; color: #1f3864; border-radius: 6px;\n          padding: 4px 8px; font-size: 12.5px; cursor: pointer; }\n  .tbtn:hover { background: #e2ebf6; }\n  .primary { background: #1e8449; color: #fff; border-color: #1e8449; font-weight: 700; padding: 6px 12px; }\n  .secondary { background: #f0f4fa; }\n  .kpad { display: grid; grid-template-columns: repeat(8, minmax(42px, 1fr)); gap: 5px; margin-top: 7px; }\n  .kpad.letters { grid-template-columns: repeat(auto-fill, minmax(34px, 1fr)); }\n  .kbtn { background: #ffffff; border: 1px solid #b9c8db; color: #1f3864; border-radius: 6px;\n          padding: 7px 4px; font-size: 14px; cursor: pointer; font-weight: 600; text-align: center; }\n  .kbtn:hover { background: #e2ebf6; }\n  .kbtn.op { background: #eef3fa; }\n  .kbtn.var { background: #f4f8f4; font-style: italic; }\n  .kbtn.fn { background: #fff8e8; font-size: 12px; }\n  #actions { display: flex; gap: 6px; margin-top: 8px; align-items: center; flex-wrap: wrap; }\n  #note { color: #5b6b82; font-size: 12px; }\n</style>\n</head>\n<body>\n<div id="wrap">\n  <div class="sectionLabel">Typed answer / notes — Word-like text + inline equations</div>\n  <div id="editor" contenteditable="true" spellcheck="false"\n       data-placeholder="Type your answer here. Use the equation editor below to insert formulas."></div>\n\n  <div class="sectionLabel">Equation editor (click a template or use the math keypad — no LaTeX needed)</div>\n  <math-field id="eq" smart-mode="on" default-mode="math" math-virtual-keyboard-policy="manual"></math-field>\n  <div class="toolrow">\n    <button class="tbtn" data-tex="\\frac{\\placeholder{}}{\\placeholder{}}" type="button">Fraction</button>\n    <button class="tbtn" data-tex="\\sqrt{\\placeholder{}}" type="button">√ Root</button>\n    <button class="tbtn" data-tex="\\sqrt[\\placeholder{}]{\\placeholder{}}" type="button">nth Root</button>\n    <button class="tbtn" data-tex="\\placeholder{}^{\\placeholder{}}" type="button">x² Superscript</button>\n    <button class="tbtn" data-tex="\\placeholder{}_{\\placeholder{}}" type="button">xₙ Subscript</button>\n    <button class="tbtn" data-tex="\\placeholder{}_{\\placeholder{}}^{\\placeholder{}}" type="button">xₙ² Sub + Sup</button>\n    <button class="tbtn" data-tex="\\bar{\\placeholder{}}" type="button">x̄ Average bar</button>\n    <button class="tbtn" data-tex="\\overline{\\placeholder{}}" type="button">x̅ Overline</button>\n    <button class="tbtn" data-tex="\\hat{\\placeholder{}}" type="button">x̂ Hat</button>\n    <button class="tbtn" data-tex="\\tilde{\\placeholder{}}" type="button">x̃ Tilde</button>\n    <button class="tbtn" data-tex="\\underline{\\placeholder{}}" type="button">x̲ Underline</button>\n    <button class="tbtn" data-tex="\\left(\\placeholder{}\\right)" type="button">( )</button>\n    <button class="tbtn" data-tex="\\left|\\placeholder{}\\right|" type="button">|x|</button>\n    <button class="tbtn" data-tex="\\sum_{\\placeholder{}}^{\\placeholder{}}" type="button">Σ Sum</button>\n    <button class="tbtn" data-tex="\\prod_{\\placeholder{}}^{\\placeholder{}}" type="button">∏ Product</button>\n    <button class="tbtn" data-tex="\\int_{\\placeholder{}}^{\\placeholder{}}" type="button">∫ Integral</button>\n    <button class="tbtn" data-tex="\\lim_{x\\to\\placeholder{}}" type="button">Limit</button>\n    <button class="tbtn" data-tex="\\frac{d}{dx}" type="button">d/dx</button>\n    <button class="tbtn" data-tex="\\frac{\\partial}{\\partial x}" type="button">∂/∂x</button>\n    <button class="tbtn" data-tex="\\begin{pmatrix}\\placeholder{}&\\placeholder{}\\\\\\placeholder{}&\\placeholder{}\\end{pmatrix}" type="button">Matrix</button>\n    <button class="tbtn" data-tex="\\vec{\\placeholder{}}" type="button">Vector</button>\n    <button class="tbtn" data-tex="\\times" type="button">×</button>\n    <button class="tbtn" data-tex="\\div" type="button">÷</button>\n    <button class="tbtn" data-tex="\\pm" type="button">±</button>\n    <button class="tbtn" data-tex="\\le" type="button">≤</button>\n    <button class="tbtn" data-tex="\\ge" type="button">≥</button>\n    <button class="tbtn" data-tex="\\ne" type="button">≠</button>\n    <button class="tbtn" data-tex="\\approx" type="button">≈</button>\n    <button class="tbtn" data-tex="\\pi" type="button">π</button>\n    <button class="tbtn" data-tex="\\alpha" type="button">α</button>\n    <button class="tbtn" data-tex="\\beta" type="button">β</button>\n    <button class="tbtn" data-tex="\\gamma" type="button">γ</button>\n    <button class="tbtn" data-tex="\\theta" type="button">θ</button>\n    <button class="tbtn" data-tex="\\lambda" type="button">λ</button>\n    <button class="tbtn" data-tex="\\mu" type="button">μ</button>\n    <button class="tbtn" data-tex="\\sigma" type="button">σ</button>\n    <button class="tbtn" data-tex="\\Delta" type="button">Δ</button>\n    <button class="tbtn" data-tex="\\infty" type="button">∞</button>\n    <button class="tbtn" data-tex="\\in" type="button">∈</button>\n    <button class="tbtn" data-tex="\\to" type="button">→</button>\n    <button class="tbtn secondary" id="nextPh" type="button">Next blank ▢</button>\n    <button class="tbtn secondary" id="prevPh" type="button">Prev blank ▢</button>\n  </div>\n  <div class="sectionLabel">On-screen number / symbol keypad (works on iPad / phone without software keyboard)</div>\n  <div class="kpad" id="numPad">\n    <button class="kbtn var" data-k="x" type="button">x</button>\n    <button class="kbtn var" data-k="y" type="button">y</button>\n    <button class="kbtn var" data-k="a" type="button">a</button>\n    <button class="kbtn var" data-k="b" type="button">b</button>\n    <button class="kbtn var" data-k="c" type="button">c</button>\n    <button class="kbtn var" data-k="n" type="button">n</button>\n    <button class="kbtn var" data-k="t" type="button">t</button>\n    <button class="kbtn var" data-k="R" type="button">R</button>\n    <button class="kbtn var" data-k="S" type="button">S</button>\n    <button class="kbtn var" data-k="E" type="button">E</button>\n    <button class="kbtn var" data-k="P" type="button">P</button>\n    <button class="kbtn op" data-k="=" type="button">=</button>\n    <button class="kbtn op" data-k="+" type="button">+</button>\n    <button class="kbtn op" data-k="\\ " type="button">␣ Space</button>\n    <button class="kbtn op" data-k="-" type="button">−</button>\n    <button class="kbtn op" data-k="\\times" type="button">×</button>\n    <button class="kbtn op" data-k="\\div" type="button">÷</button>\n    <button class="kbtn" data-k="7" type="button">7</button>\n    <button class="kbtn" data-k="8" type="button">8</button>\n    <button class="kbtn" data-k="9" type="button">9</button>\n    <button class="kbtn" data-k="(" type="button">(</button>\n    <button class="kbtn" data-k=")" type="button">)</button>\n    <button class="kbtn" data-k="." type="button">.</button>\n    <button class="kbtn fn" data-k-action="next" type="button">Next blank ▢</button>\n    <button class="kbtn fn" data-k-action="back" type="button">⌫ Back</button>\n    <button class="kbtn" data-k="4" type="button">4</button>\n    <button class="kbtn" data-k="5" type="button">5</button>\n    <button class="kbtn" data-k="6" type="button">6</button>\n    <button class="kbtn" data-k="," type="button">,</button>\n    <button class="kbtn" data-k="%" type="button">%</button>\n    <button class="kbtn" data-k="^2" type="button">x²</button>\n    <button class="kbtn" data-k="_" type="button">_</button>\n    <button class="kbtn fn" data-k-action="prev" type="button">Prev blank ▢</button>\n    <button class="kbtn" data-k="1" type="button">1</button>\n    <button class="kbtn" data-k="2" type="button">2</button>\n    <button class="kbtn" data-k="3" type="button">3</button>\n    <button class="kbtn" data-k="0" type="button">0</button>\n    <button class="kbtn" data-k="." type="button">.</button>\n    <button class="kbtn fn" data-k-action="clearEq" type="button">Clear</button>\n    <button class="kbtn fn" data-k-action="insert" type="button">✅ Insert</button>\n    <button class="kbtn fn" data-k-action="back" type="button">⌫</button>\n  </div>\n  <div class="sectionLabel">Formula letters a–z / A–Z</div>\n  <div class="kpad letters" id="letterPad"></div>\n  <div id="actions">\n    <button class="tbtn" id="backspaceEq" type="button">⌫ Backspace formula</button>\n    <button class="tbtn primary" id="insertEq" type="button">✅ Insert equation into text</button>\n    <button class="tbtn" id="clearEq" type="button">Clear equation field</button>\n    <button class="tbtn" id="undoText" type="button">↶ Undo</button>\n    <button class="tbtn" id="redoText" type="button">↷ Redo</button>\n    <button class="tbtn" id="deleteText" type="button">⌫ Delete</button>\n    <button class="tbtn primary" id="applyText" type="button">💾 Apply text to slide</button>\n    <button class="tbtn secondary" id="focusText" type="button">✏️ Edit text</button>\n    <button class="tbtn secondary" id="clearText" type="button">Clear text</button>\n    <button class="tbtn secondary" id="spaceText" type="button">␣ Space (text)</button>\n    <button class="tbtn secondary" id="enterText" type="button">↵ Enter (text)</button>\n    <span id="note">Type text above; insert equations inline; then click Apply text.</span>\n  </div>\n</div>\n<script>\n(function () {\n  var editor = document.getElementById("editor");\n  var mf = document.getElementById("eq");\n  try { mf.mathVirtualKeyboardPolicy = "manual"; } catch (e) {}\n  var note = document.getElementById("note");\n  var savedRange = null;\n  var initialized = false;\n  var lastSent = null;\n  var lastExternal = null;\n  var historyStack = [];\n  var historyIdx = -1;\n  var histTimer = null;\n\n  function setFrame() {\n    try {\n      var h = Math.ceil(document.getElementById("wrap").getBoundingClientRect().height) + 18;\n      window.parent.postMessage({ isStreamlitMessage: true, type: "streamlit:setFrameHeight", height: h }, "*");\n    } catch (e) {}\n  }\n  function setNote(msg, ok) {\n    note.textContent = msg;\n    note.style.color = ok ? "#1e8449" : "#5b6b82";\n  }\n  function saveSelection() {\n    try {\n      var sel = window.getSelection();\n      if (sel && sel.rangeCount > 0) {\n        var r = sel.getRangeAt(0);\n        if (editor.contains(r.commonAncestorContainer) || r.commonAncestorContainer === editor) {\n          savedRange = r.cloneRange();\n        }\n      }\n    } catch (e) {}\n  }\n  function restoreSelection() {\n    try {\n      var saved = savedRange ? savedRange.cloneRange() : null;\n      editor.focus();\n      var sel = window.getSelection();\n      var r = saved;\n      if (!r || !(editor.contains(r.commonAncestorContainer) || r.commonAncestorContainer === editor)) {\n        r = document.createRange();\n        r.selectNodeContents(editor);\n        r.collapse(false);\n      }\n      sel.removeAllRanges();\n      sel.addRange(r);\n      return r;\n    } catch (e) { return null; }\n  }\n  function makeMathSpan(latex) {\n    var span = document.createElement("span");\n    span.className = "math-inline";\n    span.contentEditable = "false";\n    span.setAttribute("data-latex", latex);\n    span.title = "Double-click to load this equation into the editor";\n    try {\n      if (window.katex) { window.katex.render(latex, span, { throwOnError: false }); }\n      else { span.textContent = latex; }\n    } catch (e) { span.textContent = latex; }\n    span.addEventListener("dblclick", function (ev) {\n      ev.preventDefault();\n      try { mf.value = latex; mf.focus(); setNote("Equation loaded into editor — click Insert equation to place it again."); } catch (e) {}\n    });\n    span.addEventListener("click", function (ev) {\n      if (ev.detail > 1) return;\n      try {\n        editor.focus();\n        var after = document.createRange();\n        after.setStartAfter(span);\n        after.collapse(true);\n        var sel = window.getSelection();\n        sel.removeAllRanges();\n        sel.addRange(after);\n        savedRange = after.cloneRange();\n        setNote("Cursor placed after equation — Backspace deletes it, or type to continue.");\n      } catch (e) {}\n    });\n    return span;\n  }\n  function renderFromText(text) {\n    editor.innerHTML = "";\n    var s = String(text || "");\n    var parts = s.split(/(\\$[^$\\n]+\\$)/g);\n    parts.forEach(function (part) {\n      if (!part) return;\n      if (part.length > 2 && part.charAt(0) === "$" && part.charAt(part.length - 1) === "$") {\n        editor.appendChild(makeMathSpan(part.slice(1, -1)));\n        editor.appendChild(document.createTextNode("\\u200b"));\n      } else {\n        var lines = part.split("\\n");\n        lines.forEach(function (line, idx) {\n          if (idx > 0) editor.appendChild(document.createElement("br"));\n          if (line) editor.appendChild(document.createTextNode(line));\n        });\n      }\n    });\n    snapshotNow();\n  }\n  function serializeNode(node, isRoot) {\n    if (node.nodeType === 3) return node.textContent;\n    if (node.nodeType !== 1) return "";\n    if (node.classList && node.classList.contains("math-inline")) {\n      return "$" + (node.getAttribute("data-latex") || "") + "$";\n    }\n    if (node.tagName === "BR") return "\\n";\n    var out = "";\n    for (var i = 0; i < node.childNodes.length; i++) out += serializeNode(node.childNodes[i], false);\n    if (!isRoot && (node.tagName === "DIV" || node.tagName === "P")) {\n      if (out && !out.endsWith("\\n")) out += "\\n";\n    }\n    return out;\n  }\n  function serializeEditor() {\n    var t = serializeNode(editor, true);\n    return t.replace(/\\u200b/g, "").replace(/\\u00a0/g, " ").replace(/\\n+$/g, "");\n  }\n\n  function updateHistButtons() {\n    var u = document.getElementById("undoText");\n    var r = document.getElementById("redoText");\n    if (u) u.disabled = (historyIdx <= 0);\n    if (r) r.disabled = (historyIdx >= historyStack.length - 1);\n  }\n  function snapshotNow() {\n    var cur = editor.innerHTML;\n    if (historyIdx >= 0 && historyStack[historyIdx] === cur) return;\n    historyStack = historyStack.slice(0, historyIdx + 1);\n    historyStack.push(cur);\n    if (historyStack.length > 80) historyStack.shift();\n    historyIdx = historyStack.length - 1;\n    updateHistButtons();\n  }\n  function scheduleSnapshot() {\n    if (histTimer) clearTimeout(histTimer);\n    histTimer = setTimeout(function () { histTimer = null; snapshotNow(); }, 350);\n  }\n  function resetHistory() {\n    historyStack = [editor.innerHTML];\n    historyIdx = 0;\n    updateHistButtons();\n  }\n  function undoText() {\n    if (historyIdx > 0) {\n      historyIdx -= 1;\n      editor.innerHTML = historyStack[historyIdx];\n      updateHistButtons();\n      setNote("Undo applied.");\n      saveSelection();\n      setFrame();\n    }\n  }\n  function redoText() {\n    if (historyIdx < historyStack.length - 1) {\n      historyIdx += 1;\n      editor.innerHTML = historyStack[historyIdx];\n      updateHistButtons();\n      setNote("Redo applied.");\n      saveSelection();\n      setFrame();\n    }\n  }\n  function deleteEditorSelection() {\n    try {\n      editor.focus();\n      var sel = window.getSelection();\n      var hasSel = false;\n      if (sel && sel.rangeCount > 0) {\n        var r = sel.getRangeAt(0);\n        if (!r.collapsed && (editor.contains(r.commonAncestorContainer) || r.commonAncestorContainer === editor)) {\n          r.deleteContents();\n          hasSel = true;\n        }\n      }\n      if (!hasSel) {\n        var pm = mathBeforeCaret();\n        if (pm) { removeMathSpan(pm); return; }\n        var nm = mathAfterCaret();\n        if (nm) { removeMathSpan(nm); return; }\n        if (savedRange) {\n          var s2 = window.getSelection();\n          s2.removeAllRanges();\n          s2.addRange(savedRange.cloneRange());\n        }\n        try { document.execCommand("delete"); } catch (e) {\n          // fallback: delete last child node (e.g. a formula span)\n          if (editor.lastChild) editor.removeChild(editor.lastChild);\n        }\n      }\n      saveSelection();\n      snapshotNow();\n      setFrame();\n      setNote("Deleted.");\n    } catch (e) {}\n  }\n\n  function removeMathSpan(span) {\n    try {\n      var prev = span.previousSibling;\n      var next = span.nextSibling;\n      var parent = span.parentNode;\n      var afterNode = next;\n      span.remove();\n      if (prev && prev.nodeType === 3 && prev.textContent === "\\u200b") prev.remove();\n      if (next && next.nodeType === 3 && next.textContent === "\\u200b") next.remove();\n      // place caret where formula was\n      var sel = window.getSelection();\n      if (parent) {\n        var r2 = document.createRange();\n        if (afterNode && afterNode.parentNode === parent) {\n          r2.setStartBefore(afterNode);\n        } else {\n          r2.selectNodeContents(parent); r2.collapse(false);\n        }\n        r2.collapse(true);\n        sel.removeAllRanges(); sel.addRange(r2);\n        savedRange = r2.cloneRange();\n      }\n      saveSelection();\n      snapshotNow();\n      setFrame();\n      setNote("Equation deleted.");\n    } catch (e) {}\n  }\n  function mathBeforeCaret() {\n    var r = savedRange ? savedRange.cloneRange() : null;\n    try {\n      var sel = window.getSelection();\n      if (sel && sel.rangeCount > 0) r = sel.getRangeAt(0);\n    } catch (e) {}\n    if (!r || !r.collapsed) return null;\n    var c = r.startContainer, o = r.startOffset;\n    if (c.nodeType === 3) {\n      if (o > 0) return null;\n      var p = c.previousSibling;\n      return (p && p.nodeType === 1 && p.classList && p.classList.contains("math-inline")) ? p : null;\n    }\n    if (c.nodeType === 1 && o > 0) {\n      var p2 = c.childNodes[o - 1];\n      if (p2 && p2.nodeType === 3 && p2.textContent === "\\u200b" && o > 1) p2 = c.childNodes[o - 2];\n      return (p2 && p2.nodeType === 1 && p2.classList && p2.classList.contains("math-inline")) ? p2 : null;\n    }\n    return null;\n  }\n  function mathAfterCaret() {\n    var r = savedRange ? savedRange.cloneRange() : null;\n    try {\n      var sel = window.getSelection();\n      if (sel && sel.rangeCount > 0) r = sel.getRangeAt(0);\n    } catch (e) {}\n    if (!r || !r.collapsed) return null;\n    var c = r.startContainer, o = r.startOffset;\n    if (c.nodeType === 3) {\n      if (o < c.textContent.length) return null;\n      var n = c.nextSibling;\n      return (n && n.nodeType === 1 && n.classList && n.classList.contains("math-inline")) ? n : null;\n    }\n    if (c.nodeType === 1 && o < c.childNodes.length) {\n      var n2 = c.childNodes[o];\n      if (n2 && n2.nodeType === 3 && n2.textContent === "\\u200b" && o + 1 < c.childNodes.length) n2 = c.childNodes[o + 1];\n      return (n2 && n2.nodeType === 1 && n2.classList && n2.classList.contains("math-inline")) ? n2 : null;\n    }\n    return null;\n  }\n  editor.addEventListener("beforeinput", function (ev) {\n    try {\n      if (ev.inputType === "deleteContentBackward") {\n        var prevM = mathBeforeCaret();\n        if (prevM) { ev.preventDefault(); removeMathSpan(prevM); }\n      } else if (ev.inputType === "deleteContentForward") {\n        var nextM = mathAfterCaret();\n        if (nextM) { ev.preventDefault(); removeMathSpan(nextM); }\n      }\n    } catch (e) {}\n  });\n  editor.addEventListener("keydown", function (ev) {\n    try {\n      if (ev.key === "Backspace") {\n        var prevM = mathBeforeCaret();\n        if (prevM) { ev.preventDefault(); removeMathSpan(prevM); }\n      } else if (ev.key === "Delete") {\n        var nextM = mathAfterCaret();\n        if (nextM) { ev.preventDefault(); removeMathSpan(nextM); }\n      }\n    } catch (e) {}\n  });\n  editor.addEventListener("pointerdown", function () {\n    try { editor.focus(); } catch (e) {}\n  });\n  editor.addEventListener("click", function () {\n    try { editor.focus(); } catch (e) {}\n  });\n  editor.addEventListener("keyup", saveSelection);\n  editor.addEventListener("mouseup", saveSelection);\n  editor.addEventListener("input", function () { saveSelection(); scheduleSnapshot(); });\n  editor.addEventListener("blur", saveSelection);\n  document.addEventListener("selectionchange", saveSelection);\n\n  document.querySelectorAll(".tbtn[data-tex]").forEach(function (btn) {\n    btn.addEventListener("click", function () {\n      try {\n        mf.focus();\n        mf.insert(btn.getAttribute("data-tex"));\n        setFrame();\n      } catch (e) {}\n    });\n  });\n  function bindKeyBtn(btn) {\n    btn.addEventListener("click", function () {\n      var act = btn.getAttribute("data-k-action");\n      try {\n        if (act === "next") {\n          mf.focus(); mf.executeCommand("moveToNextPlaceholder");\n        } else if (act === "prev") {\n          mf.focus(); mf.executeCommand("moveToPreviousPlaceholder");\n        } else if (act === "back") {\n          mf.focus(); mf.executeCommand("deleteBackward");\n        } else if (act === "clearEq") {\n          mf.value = ""; mf.focus();\n        } else if (act === "insert") {\n          document.getElementById("insertEq").click();\n        } else {\n          var k = btn.getAttribute("data-k") || "";\n          mf.focus();\n          mf.insert(k);\n        }\n        setFrame();\n      } catch (e) {}\n    });\n  }\n  document.querySelectorAll("#numPad .kbtn").forEach(bindKeyBtn);\n  (function buildLetters() {\n    var lp = document.getElementById("letterPad");\n    if (!lp) return;\n    var lower = "abcdefghijklmnopqrstuvwxyz";\n    var upper = "ABCDEFGHIJKLMNOPQRSTUVWXYZ";\n    lower.split("").forEach(function (ch) {\n      var b = document.createElement("button");\n      b.type = "button"; b.className = "kbtn var"; b.setAttribute("data-k", ch); b.textContent = ch;\n      lp.appendChild(b); bindKeyBtn(b);\n    });\n    upper.split("").forEach(function (ch) {\n      var b = document.createElement("button");\n      b.type = "button"; b.className = "kbtn var"; b.setAttribute("data-k", ch); b.textContent = ch;\n      lp.appendChild(b); bindKeyBtn(b);\n    });\n  })();\n  function insertTextAtCursor(txt, newline) {\n    try {\n      editor.focus();\n      var r = restoreSelection();\n      if (r) r.deleteContents();\n      var node;\n      if (newline) {\n        node = document.createTextNode("\\u200b");\n        if (r) {\n          r.insertNode(node);\n          r.insertNode(document.createElement("br"));\n        } else {\n          editor.appendChild(document.createElement("br"));\n          editor.appendChild(node);\n        }\n      } else {\n        node = document.createTextNode(txt);\n        if (r) r.insertNode(node); else editor.appendChild(node);\n      }\n      var after = document.createRange();\n      after.setStartAfter(node);\n      after.collapse(true);\n      var sel = window.getSelection();\n      sel.removeAllRanges();\n      sel.addRange(after);\n      savedRange = after.cloneRange();\n      editor.focus();\n      snapshotNow();\n      setFrame();\n      setNote(newline ? "Line break inserted." : "Space inserted.");\n    } catch (e) {}\n  }\n  document.getElementById("focusText").addEventListener("click", function () {\n    try {\n      editor.focus();\n      var sel = window.getSelection();\n      if (!sel || sel.rangeCount === 0 || !editor.contains(sel.getRangeAt(0).commonAncestorContainer)) {\n        var r = document.createRange();\n        r.selectNodeContents(editor); r.collapse(false);\n        sel.removeAllRanges(); sel.addRange(r);\n        savedRange = r.cloneRange();\n      }\n      setNote("Text editor focused — typing keyboard should appear on iPad.");\n    } catch (e) {}\n  });\n  document.getElementById("spaceText").addEventListener("click", function () { insertTextAtCursor("\\u00a0", false); });\n  document.getElementById("enterText").addEventListener("click", function () { insertTextAtCursor("", true); });\n  document.getElementById("backspaceEq").addEventListener("click", function () {\n    try { mf.focus(); mf.executeCommand("deleteBackward"); } catch (e) {}\n  });\n  document.getElementById("undoText").addEventListener("click", undoText);\n  document.getElementById("redoText").addEventListener("click", redoText);\n  document.getElementById("deleteText").addEventListener("click", deleteEditorSelection);\n  document.getElementById("nextPh").addEventListener("click", function () {\n    try { mf.focus(); mf.executeCommand("moveToNextPlaceholder"); } catch (e) {}\n  });\n  document.getElementById("prevPh").addEventListener("click", function () {\n    try { mf.focus(); mf.executeCommand("moveToPreviousPlaceholder"); } catch (e) {}\n  });\n  // On iPad, MathLive\'s virtual keyboard overlay can block taps on the text editor.\n  // Use our built-in on-screen keypad instead; tapping the formula field only focuses it.\n  try { if (window.mathVirtualKeyboard && window.mathVirtualKeyboard.hide) window.mathVirtualKeyboard.hide(); } catch (e) {}\n  setTimeout(function () { try { if (window.mathVirtualKeyboard && window.mathVirtualKeyboard.hide) window.mathVirtualKeyboard.hide(); } catch (e) {} }, 300);\n  document.getElementById("clearEq").addEventListener("click", function () {\n    try { mf.value = ""; mf.focus(); } catch (e) {}\n  });\n  document.getElementById("insertEq").addEventListener("click", function () {\n    var latex = "";\n    try { latex = String(mf.value || "").replace(/\\\\placeholder\\{\\}/g, "").trim(); } catch (e) {}\n    if (!latex) { setNote("Please enter or click a formula template first."); return; }\n    try {\n      var span = makeMathSpan(latex);\n      var r = restoreSelection();\n      if (r) {\n        r.deleteContents();\n        var z1 = document.createTextNode("\\u200b");\n        var z2 = document.createTextNode("\\u200b");\n        var frag = document.createDocumentFragment();\n        frag.appendChild(z1); frag.appendChild(span); frag.appendChild(z2);\n        r.insertNode(frag);\n        var after = document.createRange();\n        after.setStartAfter(span);\n        after.collapse(true);\n        var sel = window.getSelection();\n        sel.removeAllRanges();\n        sel.addRange(after);\n        savedRange = after.cloneRange();\n      } else {\n        editor.appendChild(document.createTextNode("\\u200b"));\n        editor.appendChild(span);\n        editor.appendChild(document.createTextNode("\\u200b"));\n      }\n      try { mf.value = ""; } catch (e) {}\n      editor.focus();\n      saveSelection();\n      snapshotNow();\n      setNote("Equation inserted into the text above. You can type before/after it, or click Apply text when done.");\n      setFrame();\n    } catch (e) { setNote("Could not insert equation: " + e); }\n  });\n  document.getElementById("clearText").addEventListener("click", function () {\n    editor.innerHTML = "";\n    editor.focus();\n    snapshotNow();\n    setNote("Text cleared. Click Apply text to send the empty text to the slide.");\n  });\n  document.getElementById("applyText").addEventListener("click", function () {\n    var text = serializeEditor();\n    lastSent = text;\n    lastExternal = text;\n    try {\n      window.parent.postMessage({\n        isStreamlitMessage: true, type: "streamlit:setComponentValue",\n        value: { text: text, seq: Date.now() }, dataType: "json"\n      }, "*");\n    } catch (e) {}\n    setNote("✓ Text applied to slide. Now click Save this slide on the page.", true);\n  });\n\n  window.addEventListener("message", function (event) {\n    var data = event.data;\n    if (!data || data.type !== "streamlit:render") return;\n    var args = data.args || {};\n    setFrame();\n    var incoming = String(args.value || "");\n    if (!initialized) {\n      initialized = true;\n      lastExternal = incoming;\n      renderFromText(incoming);\n      resetHistory();\n    } else if (incoming !== lastExternal && incoming !== lastSent) {\n      lastExternal = incoming;\n      renderFromText(incoming);\n      resetHistory();\n    }\n  });\n  setTimeout(setFrame, 100);\n  setTimeout(setFrame, 700);\n  window.parent.postMessage({ isStreamlitMessage: true, type: "streamlit:componentReady", apiVersion: 1 }, "*");\n})();\n</script>\n</body>\n</html>\n'
_RICH_MATH_DIR = Path(tempfile.gettempdir()) / "af5353_rich_math_editor"
try:
    _RICH_MATH_DIR.mkdir(parents=True, exist_ok=True)
    (_RICH_MATH_DIR / "index.html").write_text(_RICH_MATH_HTML, encoding="utf-8")
    _rich_math_component = components.declare_component("rich_math_editor_v11", path=str(_RICH_MATH_DIR))
except Exception:
    _rich_math_component = None


def _rich_math_editor_widget(key, initial_text=""):
    """Word-like text editor with inline MathLive/KaTeX equations; returns (text, seq) on Apply."""
    if _rich_math_component is None:
        return None, None
    try:
        val = _rich_math_component(key=key, value=initial_text or "", default=None)
    except Exception:
        return None, None
    if isinstance(val, dict) and "text" in val:
        return str(val.get("text") or ""), val.get("seq")
    return None, None


def _drawing_pad_widget(key, initial_image=None, height=500, background="", workbook_mode=False):
    """Custom multi-page handwriting canvas; returns list of page data URLs or None."""
    if _drawing_pad_component is None:
        return None
    imgs = initial_image
    if isinstance(imgs, str):
        imgs = [imgs] if imgs else []
    if not isinstance(imgs, list):
        imgs = []
    try:
        val = _drawing_pad_component(key=key, value=imgs, height=height,
                                     background=background or "",
                                     workbook_mode=bool(workbook_mode), default=None)
    except Exception:
        return None
    if isinstance(val, dict):
        images = val.get("images")
        if isinstance(images, list):
            return [str(x) for x in images if isinstance(x, str) and x]
        img = val.get("image")
        return [img] if isinstance(img, str) and img else []
    if isinstance(val, list):
        return [str(x) for x in val if isinstance(x, str) and x]
    if isinstance(val, str):
        return [val] if val else []
    return None


def _data_url_to_photo(data_url, filename="handwriting.png"):
    try:
        s = str(data_url or "")
        if not s.startswith("data:image"):
            return None
        head, b64 = s.split(",", 1)
        mime = head.split(";")[0].replace("data:", "") or "image/png"
        return {"filename": filename, "mime": mime, "size_bytes": 0, "data_b64": b64}
    except Exception:
        return None


def _show_handwriting(data_url, width=280):
    p = _data_url_to_photo(data_url)
    if not p:
        return
    try:
        raw = base64.b64decode(p["data_b64"])
        st.image(io.BytesIO(raw), caption="Handwriting", width=width)
    except Exception:
        st.caption("(could not display handwriting)")


# ---------------------------------------------------------------------------
# Cookie "remember me" for students (survives scanning a new QR / new tab)
# ---------------------------------------------------------------------------
def _cookie_secret():
    try:
        return st.secrets.get("COOKIE_SECRET", "af5353-quiz-cookie-secret-v1")
    except Exception:
        return "af5353-quiz-cookie-secret-v1"


def _make_login_cookie(user):
    payload = base64.urlsafe_b64encode(json.dumps(
        {"u": user["user_id"], "n": user["name"]}).encode("utf-8")).decode("ascii").rstrip("=")
    sig = hmac.new(_cookie_secret().encode("utf-8"), payload.encode("ascii"),
                   hashlib.sha256).hexdigest()[:32]
    return payload + "." + sig


def _verify_login_cookie(token):
    try:
        payload, sig = str(token).rsplit(".", 1)
        expect = hmac.new(_cookie_secret().encode("utf-8"), payload.encode("ascii"),
                          hashlib.sha256).hexdigest()[:32]
        if not hmac.compare_digest(sig, expect):
            return None
        pad = "=" * (-len(payload) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload + pad).decode("utf-8"))
        if data.get("u") and data.get("n"):
            return data
    except Exception:
        pass
    return None


def _get_cookie_manager():
    try:
        from extra_streamlit_components import CookieManager
        return CookieManager(key="af5353_cookie_mgr")
    except Exception:
        return None


def _read_cookie_login(cm):
    if cm is None:
        return None
    try:
        cookies = cm.get_all() or {}
    except Exception:
        return None
    token = cookies.get(COOKIE_NAME)
    if not token:
        return None
    return _verify_login_cookie(token)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def _conn():
    return db.get_connection()


def _qp_value(key, default=None):
    val = st.query_params.get(key)
    if isinstance(val, list):
        val = val[0] if val else None
    return val if val not in (None, "") else default


def _go_to_exercise(lecture, ex_id):
    st.query_params["lecture"] = str(lecture)
    if ex_id:
        st.query_params["ex"] = str(ex_id)
    else:
        try:
            del st.query_params["ex"]
        except Exception:
            pass
    st.rerun()


def _flash(msg, kind="success"):
    st.session_state["flash"] = (kind, msg)


def _show_flash():
    f = st.session_state.pop("flash", None)
    if not f:
        return
    kind, msg = f
    if kind == "success":
        st.success(msg)
    elif kind == "info":
        st.info(msg)
    elif kind == "warning":
        st.warning(msg)
    else:
        st.error(msg)


def _option_map(options):
    opts = options or []
    labels = [f"{o.get('key')}. {o.get('text')}" for o in opts]
    mapping = {lab: str(o.get("key")) for lab, o in zip(labels, opts)}
    return opts, labels, mapping


def _student_option_map(options, user_id, ex_id):
    """Shuffled option list for a student: deterministic per (student, exercise), display letters A/B/C/..."""
    opts = list(options or [])
    seed = int(hashlib.md5(f"{user_id}|{ex_id}".encode("utf-8")).hexdigest()[:8], 16)
    random.Random(seed).shuffle(opts)
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    labels = [f"{letters[i] if i < len(letters) else i + 1}. {o.get('text')}"
              for i, o in enumerate(opts)]
    mapping = {lab: str(o.get("key")) for lab, o in zip(labels, opts)}
    return opts, labels, mapping


def _option_label(options, key):
    for o in options or []:
        if str(o.get("key")) == str(key):
            return f"{o.get('key')}. {o.get('text')}"
    return str(key)


def _render_question_block(ex, expanded=True, title="📄 Question (shown to students)"):
    with st.expander(title, expanded=expanded):
        st.markdown(f"**{ex.get('question', '')}**")
        items = ex.get("items") or []
        if items and ex.get("qtype") in ("tf_multi", "matching", "multi_text"):
            for it in items:
                st.markdown(f"- {it}")
        opts = ex.get("options") or []
        if opts and ex.get("qtype") in ("mcq", "multi", "matching", "dropdown"):
            for o in opts:
                st.markdown(f"- **{o.get('key')}.** {o.get('text')}")
        if ex.get("reference_answer"):
            st.markdown("**✅ Reference answer:**")
            st.success(ex.get("reference_answer"))


def _status_label(status):
    return {
        "waiting": "Waiting for teacher (waiting)",
        "called": "Called by teacher (called)",
        "awarded": "Awarded for open answer (awarded)",
        "skipped": "Skipped (skipped)",
    }.get(status, status)


def _session_user(u):
    return {"user_id": u["user_id"], "name": u["name"], "role": u["role"],
            "is_test": int(u.get("is_test", 0) or 0),
            "salutation": u.get("salutation"), "program": u.get("program"),
            "email": u.get("email")}


def _display_name(u):
    sal = str(u.get("salutation") or "").strip()
    return f"{sal} {u.get('name', '')}".strip()


# ---------------------------------------------------------------------------
# Student: answer widgets + submit
# ---------------------------------------------------------------------------
def _index_of_key(labels, mapping, key):
    for lab, k in mapping.items():
        if str(k) == str(key):
            return labels.index(lab)
    return None


def _render_answer_widgets(exercise, user_id, existing_answer=None):
    """Render question inputs (prefilled from existing_answer if given) -> (answer, is_valid)."""
    ex_id = exercise["ex_id"]
    qtype = exercise.get("qtype", "text")
    options = exercise.get("options") or []
    items = exercise.get("items") or []
    ans = existing_answer

    if qtype == "mcq":
        _, labels, mapping = _student_option_map(options, user_id, ex_id)
        idx = _index_of_key(labels, mapping, ans) if isinstance(ans, str) else None
        choice = st.radio("Choose one:", labels, index=idx,
                          key=f"ans_mcq_{ex_id}_{user_id}")
        return (mapping.get(choice) if choice else None), choice is not None

    if qtype == "multi":
        existing_keys = {str(k) for k in ans} if isinstance(ans, list) else set()
        chosen = []
        shuffled_opts, labels, _ = _student_option_map(options, user_id, ex_id)
        for o, lab in zip(shuffled_opts, labels):
            key = str(o.get("key"))
            checked = st.checkbox(f"**{lab}**",
                                  value=(key in existing_keys),
                                  key=f"ans_multi_{ex_id}_{user_id}_{key}")
            if checked:
                chosen.append(key)
        return chosen, len(chosen) > 0

    if qtype == "dropdown":
        _, labels, mapping = _student_option_map(options, user_id, ex_id)
        idx = _index_of_key(labels, mapping, ans) if isinstance(ans, str) else None
        choice = st.radio("Choose one:", labels, index=idx, horizontal=True,
                          key=f"ans_dd_{ex_id}_{user_id}")
        return (mapping.get(choice) if choice else None), choice is not None

    if qtype == "tf_multi":
        existing = ans if isinstance(ans, list) else []
        answers = []
        valid = True
        for i, item in enumerate(items):
            cur = existing[i] if i < len(existing) else None
            idx = 0 if cur is True else (1 if cur is False else None)
            v = st.radio(item, ["True", "False"], index=idx, horizontal=True,
                         key=f"ans_tf_{ex_id}_{user_id}_{i}")
            if v is None:
                valid = False
                answers.append(None)
            else:
                answers.append(v == "True")
        return answers, valid

    if qtype == "matching":
        shuffled_opts, labels, mapping = _student_option_map(options, user_id, ex_id)
        options = shuffled_opts
        existing = ans if isinstance(ans, list) else []
        answers = []
        valid = True
        horizontal = (len(options) <= 4 and
                      all(len(str(o.get("text", ""))) <= 18 for o in options))
        for i, item in enumerate(items):
            cur_key = existing[i] if i < len(existing) else None
            idx = _index_of_key(labels, mapping, cur_key) if cur_key is not None else None
            choice = st.radio(item, labels, index=idx, horizontal=horizontal,
                              key=f"ans_match_{ex_id}_{user_id}_{i}")
            if not choice:
                valid = False
                answers.append(None)
            else:
                answers.append(mapping[choice])
        return answers, valid

    if qtype == "text":
        val = ans if isinstance(ans, str) else ""
        text = st.text_area("Your answer:", value=val, key=f"ans_text_{ex_id}_{user_id}")
        txt = (text or "").strip()
        return txt, len(txt) > 0

    if qtype == "multi_text":
        existing = ans if isinstance(ans, list) else []
        answers = []
        valid = True
        for i, item in enumerate(items):
            val = existing[i] if i < len(existing) and isinstance(existing[i], str) else ""
            text = st.text_area(item, value=val, key=f"ans_mtext_{ex_id}_{user_id}_{i}")
            txt = (text or "").strip()
            if not txt:
                valid = False
            answers.append(txt)
        return answers, valid

    val = ans if isinstance(ans, str) else ""
    text = st.text_area("Your answer:", value=val, key=f"ans_generic_{ex_id}_{user_id}")
    txt = (text or "").strip()
    return txt, len(txt) > 0


def _render_student_points(user):
    conn = _conn()
    try:
        total = db.get_total_points(conn, user["user_id"])
        events = db.get_point_events(conn, user["user_id"])
        summary = db.points_summary(conn, include_test=True)
        row = next((r for r in summary if r["user_id"] == user["user_id"]), None)
    finally:
        conn.close()

    st.markdown("### 🪙 My summary — total points & coin board")
    c1, c2 = st.columns([1.0, 1.25])
    with c1:
        st.metric("Total points", total)
        if row:
            bd = pd.DataFrame([
                {"Source": "QR submission", "Points": row["submit_points"]},
                {"Source": "Correct bonus", "Points": row["correct_bonus_points"]},
                {"Source": "Open answer", "Points": row["open_answer_points"]},
                {"Source": "Raise hand", "Points": row.get("raise_hand_points", 0)},
                {"Source": "Adjustment / deduction", "Points": row["other_points"]},
            ])
            st.dataframe(bd, hide_index=True, width="stretch")
            st.caption(f"Answered: {row['n_responses']} | Correct: {row['n_correct']}")
        if events:
            ev_df = pd.DataFrame(events)[["created_at", "ex_id", "points", "reason", "note", "awarded_by"]]
            with st.expander("Point history"):
                st.dataframe(ev_df, hide_index=True, width="stretch")
    with c2:
        st.caption("160 coins: grey = not yet earned, gold = earned — each coin = 1 point")
        svg = coin_bottle_svg(total, title="My Coin Board")
        img_b64 = base64.b64encode(svg.encode("utf-8")).decode("ascii")
        components.html(
            f'<div style="text-align:center;padding:0;margin:0;">'
            f'<img src="data:image/svg+xml;base64,{img_b64}" '
            f'width="700" height="516" alt="My Coin Board" '
            f'style="max-width:100%;height:auto;"/></div>',
            height=545, scrolling=False)
        st.caption(f"You have earned **{total}** point{'s' if total != 1 else ''}.")


def _render_exercise(user, ex_id):
    conn = _conn()
    try:
        ex = db.get_exercise(conn, ex_id)
        if not ex:
            st.error(f"Exercise {ex_id} not found.")
            return
        uid = user["user_id"]
        is_test_role = (str(user.get("role", "")) == "test_student") or (int(user.get("is_test") or 0) == 1)
        active = bool(int(ex.get("active", 0)))

        c_back, c_ref, _sp = st.columns([1.35, 1.0, 4.0])
        if c_back.button("← Back to question list", key=f"back_{ex_id}"):
            _go_to_exercise(ex.get("lecture", config.DEFAULT_LECTURE), None)
        if c_ref.button("🔄 Refresh", key=f"refresh_{ex_id}"):
            st.rerun()

        st.markdown(f"### Lecture {ex['lecture']} · Exercise {ex['ex_id']} — {ex['title']}")
        st.markdown("##### 📄 Question")
        st.info(ex["question"])
        _show_flash()

        # Only poll for "called" alert if this student has a waiting raised hand
        hr = db.get_hand_raise(conn, ex_id, uid)
        if hr and hr.get("status") in ("waiting", "called"):
            _student_call_alert(ex_id, uid)

        # ---------------- Raise hand (Neon only — fast) ----------------
        if hr or active:
            st.markdown("#### ✋ Raise hand")
            if hr:
                msg = (f"You raised your hand: **#{hr['raise_order']}** ({hr['raised_at']}) — "
                       f"{_status_label(hr['status'])}")
                if hr["status"] == "waiting":
                    st.success(msg + ". Please wait for the teacher/TA to call on you.")
                elif hr["status"] == "awarded":
                    st.success(msg + " — awarded for open answer.")
                else:
                    st.info(msg)
            elif int(ex.get("raise_hand_open", 1)):
                if st.button("✋ Raise hand", key=f"raise_{ex_id}_{uid}", type="primary"):
                    try:
                        db.raise_hand(conn, ex_id, user)
                        st.rerun()
                    except Exception as exc:
                        st.error(str(exc))
            else:
                st.info("Raise-hand is closed by the teacher for this question.")

        # ---------------- Answer form (Neon only — fast) ----------------
        st.markdown("#### ✍️ Your answer")
        resp = db.get_response(conn, ex_id, uid)
        existing_answer = None
        if resp and resp.get("answer_json"):
            try:
                existing_answer = json.loads(resp["answer_json"])
            except Exception:
                existing_answer = None

        answer, valid = _render_answer_widgets(ex, uid, existing_answer=existing_answer)
        notes_val = st.text_area(
            "Optional notes",
            value=(resp.get("notes") or "") if resp else "",
            key=f"notes_{ex_id}_{uid}",
            help="Take notes from the class discussion / your own explanation. Notes are saved "
                 "with your answer and shown in your review and PDF.")

        if resp is None and not active:
            st.info("This question is not open for submission yet. You can read the question and "
                    "prepare your answer; the Submit button will appear once the teacher opens it.")
        else:
            if resp is None:
                submit_label = "Submit answer"
            else:
                submit_label = ("Submit / Update answer (TEST)" if is_test_role
                                else "Update answer")
            if st.button(submit_label, key=f"submit_{ex_id}_{uid}", type="primary"):
                if not valid:
                    st.warning("Please provide your answer before submitting.")
                else:
                    try:
                        res = db.submit_response(conn, ex_id, user, answer, notes=notes_val)
                        if res.get("updated"):
                            _flash("✅ Answer updated.", "success")
                        else:
                            _flash("✅ Answer submitted.", "success")
                        st.rerun()
                    except Exception as exc:
                        st.error(str(exc))

        # ---------------- Report issue ----------------
        with st.expander("⚠️ Report an issue to TA"):
            category = st.selectbox(
                "Issue type:",
                ["Question/option error", "Submission problem",
                 "Missing/wrong points", "Other"],
                key=f"iss_cat_{ex_id}_{uid}")
            message = st.text_area("Details:", key=f"iss_msg_{ex_id}_{uid}")
            if st.button("Send to TA", key=f"iss_btn_{ex_id}_{uid}"):
                if not message.strip():
                    st.warning("Please write details.")
                else:
                    db.create_issue(conn, user, category, message.strip(), ex_id=ex_id)
                    st.success("Sent to TA. The TA will review it soon.")
            mine = [i for i in db.list_issues(conn, include_test=True)
                    if i["user_id"] == uid]
            if mine:
                st.caption("My issues:")
                st.dataframe(pd.DataFrame(mine)[["created_at", "ex_id", "category", "status", "resolution"]],
                             hide_index=True, width="stretch")
    finally:
        conn.close()


def _render_student_review(user):
    conn = _conn()
    try:
        uid = user["user_id"]
        rows = db.get_student_responses(conn, uid)
        st.markdown("### 📚 My answers & review")
        if not rows:
            st.info("You have not submitted any answers yet. Submitted answers (with photos) "
                    "will appear here and can be reviewed at any time.")
            return
        st.caption("Review questions, answers, points, notes, photos and handwriting. "
                   "Images are loaded from Google Drive only when you request them (fast loading).")

        items = []
        for r in rows:
            ex = db.get_exercise(conn, r["ex_id"])
            photos_meta = db.get_response_photos(conn, r["ex_id"], uid)
            has_hw = bool(r.get("handwriting") or r.get("handwriting_file_id"))
            items.append((r, ex, photos_meta, has_hw))

        # ---- Load photos / handwriting only for ONE explicitly selected question ----
        st.markdown("#### 🖼 View photos / handwriting")
        view_labels = {f"Lecture {r.get('lecture', '')} · Exercise {r['ex_id']} — {r.get('title', '')}": r
                       for r in rows}
        placeholder = "— choose a question (images load from Google Drive on demand) —"
        sel_label = st.selectbox("Choose a question to load its photos / handwriting",
                                 [placeholder] + list(view_labels.keys()), index=0,
                                 key=f"review_view_{uid}")
        if sel_label == placeholder:
            st.caption("Select a question above to load its photos / handwriting.")
        else:
            vr = view_labels[sel_label]
            vphotos = db.get_response_photos(conn, vr["ex_id"], uid)
            has_vhw = bool(vr.get("handwriting") or vr.get("handwriting_file_id"))
            if vphotos or has_vhw:
                fids = [p.get("drive_file_id") for p in vphotos
                        if not p.get("data_b64") and p.get("drive_file_id")]
                if vr.get("handwriting_file_id") and not vr.get("handwriting"):
                    fids.append(vr["handwriting_file_id"])
                with st.spinner("Loading images from Google Drive..."):
                    _prefetch_drive(fids)
                    if vphotos:
                        _show_photos(vphotos, width=260)
                    if has_vhw:
                        hw_photos = _handwriting_photo_dicts(vr)
                        if hw_photos:
                            _show_photos(hw_photos, width=260)
            else:
                st.caption("No photos / handwriting attached to this question.")

        # ---- Generate PPT-style PDF on demand (not automatically) ----
        st.markdown("#### 📄 Review PDF (PPT style)")
        lectures = sorted({str(r.get("lecture", "")) for r in rows
                           if r.get("lecture") is not None})
        pdf_opts = ["All lectures"] + [f"Lecture {lec}" for lec in lectures]
        pdf_choice = st.selectbox("PDF scope", pdf_opts, key=f"pdf_scope_{uid}")
        res_sig = [(r["ex_id"], r.get("answer_text"), r.get("notes"),
                    r.get("handwriting_file_id"), bool(r.get("handwriting")),
                    r.get("total_points")) for r in rows]
        pics_all = [(p["ex_id"], p.get("photo_id"), p.get("drive_file_id"),
                     bool(p.get("data_b64")))
                    for p in db.photos_all(conn, include_test=True) if p["user_id"] == uid]
        sig = f"{pdf_choice}|{res_sig}|{pics_all}"
        cache_key = f"review_pdf_cache_{uid}"
        if st.button("📄 Generate PDF", key=f"gen_pdf_{uid}"):
            lec = None if pdf_choice == "All lectures" else pdf_choice.replace("Lecture ", "").strip()
            sel_rows = [r for r in rows if lec is None or str(r.get("lecture")) == str(lec)]
            if not sel_rows:
                st.warning("No submissions for this scope.")
            else:
                try:
                    with st.spinner("Generating PPT-style PDF (loading images from Google Drive)..."):
                        fids = []
                        photos_by_ex = {}
                        for r in sel_rows:
                            pm = db.get_response_photos(conn, r["ex_id"], uid)
                            photos_by_ex[r["ex_id"]] = pm
                            for p in pm:
                                if not p.get("data_b64") and p.get("drive_file_id"):
                                    fids.append(p["drive_file_id"])
                            if r.get("handwriting_file_id") and not r.get("handwriting"):
                                fids.append(r["handwriting_file_id"])
                        _prefetch_drive(fids)
                        ex_lookup = {}
                        photos_lookup = {}
                        for r in sel_rows:
                            ex_lookup[r["ex_id"]] = db.get_exercise(conn, r["ex_id"])
                            ph = [_photo_with_data(p) for p in photos_by_ex[r["ex_id"]]]
                            ph.extend(_handwriting_photo_dicts(r))
                            photos_lookup[(r["ex_id"], uid)] = ph
                        tp = db.get_total_points(conn, uid, lecture=lec)
                        pdf_bytes = build_review_pdf(user, sel_rows, ex_lookup, photos_lookup,
                                                     tp, lecture=lec)
                        st.session_state[cache_key] = {"sig": sig, "choice": pdf_choice,
                                                       "bytes": pdf_bytes}
                except Exception as exc:
                    st.error(f"Could not generate PDF: {exc}")
        cached = st.session_state.get(cache_key)
        if cached and cached.get("sig") == sig and cached.get("choice") == pdf_choice:
            tag = "all" if pdf_choice == "All lectures" else (
                "L" + pdf_choice.replace("Lecture ", "").strip())
            st.download_button("⬇️ Download my review PDF (PPT-style)",
                               data=cached["bytes"],
                               file_name=f"AF5353_quiz_review_{uid}_{tag}.pdf",
                               mime="application/pdf", key=f"dl_pdf_{uid}")
        elif cached:
            st.caption("Your answers changed since the last PDF — click **Generate PDF** to refresh it.")

        # ---- Response details (text only; images loaded above on demand) ----
        st.markdown("#### 📝 My answers")
        for r, ex, photos_meta, has_hw in items:
            result_txt = ("✅ Correct" if r.get("is_correct") == 1
                          else "❌ Incorrect" if r.get("is_correct") == 0
                          else "⏳ Pending / open question")
            label = (f"Lecture {r.get('lecture', '')} · Exercise {r['ex_id']} — {r.get('title', '')} "
                     f"| {r.get('total_points', 0)} pts | {str(r.get('submitted_at', ''))[:16]}")
            with st.expander(label):
                if ex:
                    st.markdown(f"**Question:** {ex.get('question', '')}")
                    if ex.get("items") and ex.get("qtype") in ("tf_multi", "matching", "multi_text"):
                        for it in ex["items"]:
                            st.markdown(f"- {it}")
                    if ex.get("options") and ex.get("qtype") in ("mcq", "multi", "matching", "dropdown"):
                        st.markdown("Options:")
                        for o in ex["options"]:
                            st.markdown(f"  - {o.get('key')}. {o.get('text')}")
                st.markdown(f"**Your answer:** {r.get('answer_text') or '(no text answer)'}")
                if (r.get("notes") or "").strip():
                    st.markdown(f"**My notes:** {r['notes']}")
                st.markdown(f"**Result:** {result_txt} | **Points:** {r.get('total_points', 0)} "
                            f"(participation {r.get('base_points', 0)} + bonus {r.get('bonus_points', 0)})")
                if photos_meta or has_hw:
                    names = ", ".join(str(p.get("filename") or "photo") for p in photos_meta)
                    txt = f"Attached: {len(photos_meta)} photo(s)"
                    if names:
                        txt += f" ({names})"
                    if has_hw:
                        txt += "; handwriting"
                    st.caption(txt + " — use **🖼 View photos / handwriting** above to load images.")
    finally:
        conn.close()


def _render_student_issues(user):
    conn = _conn()
    try:
        uid = user["user_id"]
        exercises = db.list_exercises(conn)
        st.markdown("### 💬 Contact TA")
        st.caption("Ask the TA about a question, a submission problem, missing points, or anything "
                   "else. The TA replies here; when the issue is resolved, its status becomes **Settled**.")
        with st.form(key=f"new_issue_form_{uid}"):
            cat = st.selectbox("Issue type",
                               ["Question/answer issue", "Submission problem",
                                "Missing/wrong points", "Other"],
                               key=f"stu_iss_cat_{uid}")
            ex_options = ["General / not about a specific question"] + [
                f"{e['ex_id']} — {e['title']}" for e in exercises]
            ex_choice = st.selectbox("Related question (optional)", ex_options,
                                     key=f"stu_iss_ex_{uid}")
            msg = st.text_area("Message to TA", key=f"stu_iss_msg_{uid}")
            sent = st.form_submit_button("📨 Send to TA", type="primary")
        if sent:
            if not msg.strip():
                st.warning("Please write your message.")
            else:
                ex_id = None
                if ex_choice != ex_options[0]:
                    ex_id = ex_choice.split(" — ")[0].strip()
                db.create_issue(conn, user, cat, msg.strip(), ex_id=ex_id)
                _flash("Message sent to TA. You will see the reply here.", "success")
                st.rerun()

        issues = [i for i in db.list_issues(conn, include_test=True) if i["user_id"] == uid]
        if not issues:
            st.info("You have no messages yet.")
            return
        st.markdown(f"**My messages with TA ({len(issues)})**")
        for iss in issues:
            status_lbl = _issue_status_label(iss.get("status"))
            ex_lbl = f"Exercise {iss['ex_id']}" if iss.get("ex_id") else "General"
            label = (f"{status_lbl}  |  #{iss['issue_id']}  |  {iss['category']}  |  {ex_lbl}  |  "
                     f"{str(iss.get('updated_at') or iss.get('created_at'))[:16].replace('T', ' ')}")
            with st.expander(label, expanded=(str(iss.get("status")).lower() in ("pending", "open", "approved"))):
                msgs = db.get_issue_messages(conn, iss["issue_id"])
                if msgs:
                    for m in msgs:
                        who = ("🧑‍🎓 You" if m["sender_role"] == "student"
                               else ("👨‍🏫 Teacher" if m["sender_role"] == "teacher" else "👨‍🏫 TA"))
                        st.markdown(f"**{who}** · {str(m['created_at'])[:16].replace('T', ' ')}")
                        st.markdown(f"> {m['message']}")
                else:
                    st.markdown(f"**🧑‍🎓 You**: {iss.get('message', '')}")
                    if iss.get("ta_reply"):
                        st.markdown(f"**👨‍🏫 TA**: {iss['ta_reply']}")
                if iss.get("status") in ("resolved", "settled"):
                    st.caption(f"Settled at {iss.get('resolved_at') or iss.get('updated_at') or ''}. "
                               "If you still need help, send a new message above.")
                elif str(iss.get("status")).lower() in ("pending", "open"):
                    st.caption("⏳ Waiting for the teacher to approve this issue. After approval, "
                               "the TA can reply/settle and adjust points.")
                else:
                    follow = st.text_area("Add a reply / more details",
                                          key=f"stu_follow_{iss['issue_id']}")
                    if st.button("Send follow-up", key=f"stu_follow_btn_{iss['issue_id']}"):
                        if follow.strip():
                            db.add_issue_message(conn, iss["issue_id"], "student", uid,
                                                 user["name"], follow.strip())
                            _flash("Follow-up sent to TA.")
                            st.rerun()
                        else:
                            st.warning("Please write a message.")
    finally:
        conn.close()


def _top5_cards_html(rows):
    """Pretty Top-5 ranking cards showing ONLY Student ID + total points / coins (no names)."""
    medals = ["🥇", "🥈", "🥉", "4th", "5th"]
    row_bg = ["linear-gradient(90deg,#FFF8E1,#FFFFFF)", "linear-gradient(90deg,#F1F5F9,#FFFFFF)",
              "linear-gradient(90deg,#FBE9E7,#FFFFFF)", "#FFFFFF", "#FFFFFF"]
    row_border = ["#F2C94C", "#B0BEC5", "#D7A08A", "#C9D8EA", "#C9D8EA"]
    items = []
    for i, r in enumerate(rows[:5]):
        sid = str(r["user_id"])
        pts = int(r.get("total_points", 0))
        coins = min(pts, 160)
        items.append(f"""
        <div style="display:flex;align-items:center;gap:14px;padding:10px 14px;margin:6px 0;
                    background:{row_bg[i]};border:1px solid {row_border[i]};border-radius:12px;
                    box-shadow:0 1px 3px rgba(20,45,80,0.06);">
          <div style="width:46px;text-align:center;font-size:22px;font-weight:800;color:#1F3864;">{medals[i]}</div>
          <div style="flex:1;font-family:Consolas,Menlo,monospace;font-size:18px;font-weight:800;
                      color:#1B2A41;letter-spacing:0.4px;">{sid}</div>
          <div style="font-size:15px;font-weight:700;color:#1F3864;white-space:nowrap;">{pts} pts · {coins} 🪙</div>
        </div>
        """)
    return "".join(items)


def _render_program_leaderboard(conn, include_test=False):
    rows = [r for r in db.points_summary(conn, include_test=include_test)
            if str(r.get("role", "")) == "student"]
    if not rows:
        st.info("No student records yet.")
        return
    for r in rows:
        r["program_clean"] = (str(r.get("program") or "").strip().upper() or "Not specified")
    # ---- Overall Top 5 ----
    st.markdown("#### 🏆 Overall Top 5 students")
    top5 = sorted(rows, key=lambda r: (-int(r.get("total_points", 0)), r["user_id"]))[:5]
    if hasattr(st, "html"):
        st.html(f'<div style="margin-bottom:10px;">{_top5_cards_html(top5)}</div>')
    else:
        st.markdown(_top5_cards_html(top5), unsafe_allow_html=True)

    # ---- Program performance summary ----
    st.markdown("#### 📊 Program performance summary")
    prog_rows = []
    programs = sorted({r["program_clean"] for r in rows})
    for prog in programs:
        sub = [r for r in rows if r["program_clean"] == prog]
        pts = [int(r.get("total_points", 0)) for r in sub]
        coins = [min(p, 160) for p in pts]
        prog_rows.append({
            "Program": prog,
            "Students": len(sub),
            "Total points": sum(pts),
            "Average points": round(float(np.mean(pts)), 2) if pts else 0,
            "Median points": round(float(np.median(pts)), 2) if pts else 0,
            "Max points": max(pts) if pts else 0,
            "Total coins": sum(coins),
            "Answers submitted": sum(int(r.get("n_responses", 0)) for r in sub),
        })
    prog_df = pd.DataFrame(prog_rows).sort_values("Average points", ascending=False)
    st.dataframe(prog_df, hide_index=True, width="stretch")
    if len(prog_df):
        chart_df = prog_df.set_index("Program")[["Average points"]]
        st.bar_chart(chart_df)

    # ---- Top 5 students by program ----
    st.markdown("#### 🥇 Top 5 students by program")
    for prog in programs:
        sub = sorted([r for r in rows if r["program_clean"] == prog],
                     key=lambda r: (-int(r.get("total_points", 0)), r["user_id"]))[:5]
        st.markdown(f"**{prog}**")
        if not sub:
            st.caption("No students.")
            continue
        if hasattr(st, "html"):
            st.html(f'<div style="margin-bottom:8px;">{_top5_cards_html(sub)}</div>')
        else:
            st.markdown(_top5_cards_html(sub), unsafe_allow_html=True)


def _add_back_to_top():
    """Inject a floating 'Back to top' button into the Streamlit page (all pages)."""
    components.html(
        """
        <script>
        (function () {
          try {
            var p = window.parent;
            var doc = p.document;
            if (!doc || doc.getElementById('af5353-backtop')) return;
            var btn = doc.createElement('button');
            btn.id = 'af5353-backtop';
            btn.type = 'button';
            btn.innerHTML = '⬆ Back to top';
            btn.style.cssText = 'position:fixed;right:18px;bottom:72px;z-index:99999;'
              + 'padding:9px 15px;border-radius:22px;border:1px solid #b9c8db;'
              + 'background:#1f3864;color:#ffffff;font-size:13px;font-weight:600;'
              + 'cursor:pointer;box-shadow:0 2px 8px rgba(0,0,0,0.25);opacity:0.92;';
            btn.onmouseenter = function () { btn.style.opacity = '1'; };
            btn.onmouseleave = function () { btn.style.opacity = '0.92'; };
            btn.onclick = function () {
              try { p.scrollTo({top: 0, behavior: 'smooth'}); } catch (e) { p.scrollTo(0, 0); }
              var sels = ['[data-testid="stAppViewContainer"]', '[data-testid="stMain"]',
                          'section.main', 'main'];
              for (var i = 0; i < sels.length; i++) {
                var el = doc.querySelector(sels[i]);
                if (el && el.scrollTo) {
                  try { el.scrollTo({top: 0, behavior: 'smooth'}); } catch (e) { el.scrollTop = 0; }
                }
              }
              try {
                doc.scrollingElement.scrollTop = 0;
                doc.documentElement.scrollTop = 0;
                doc.body.scrollTop = 0;
              } catch (e) {}
            };
            doc.body.appendChild(btn);
          } catch (e) {}
        })();
        </script>
        """,
        height=0, width=0, scrolling=False)


def _render_program_leaderboard_tab(user):
    conn = _conn()
    try:
        st.markdown("### 🏆 Program Leaderboard")
        st.caption("Summary of performance by program, with the top 5 students (Student ID + total points / coins). "
                   "Coins = points earned (1 point = 1 coin, up to 160 coins).")
        _render_program_leaderboard(conn, include_test=False)
    finally:
        conn.close()


def _render_student_profile(user):
    conn = _conn()
    try:
        u = db.get_user(conn, user["user_id"]) or user
    finally:
        conn.close()
    st.markdown("### 👤 My information")
    st.caption("Your profile is used for class records (attendance, participation, grade book).")
    c1, c2 = st.columns(2)
    c1.text_input("Student ID", value=u.get("user_id", ""), disabled=True,
                  key=f"prof_id_{user['user_id']}")
    c2.text_input("Name", value=u.get("name", ""), disabled=True,
                  key=f"prof_name_{user['user_id']}")
    sal_options = ["Mr.", "Ms."]
    cur_sal = u.get("salutation") if u.get("salutation") in sal_options else None
    sal = c1.selectbox("Salutation (Mr. / Ms.)", sal_options,
                       index=(sal_options.index(cur_sal) if cur_sal else None),
                       key=f"prof_sal_{user['user_id']}")
    prog_options = ["MOF", "MAFA"]
    cur_prog = u.get("program")
    if cur_prog and cur_prog not in prog_options:
        prog_options.append(cur_prog)
    prog = c2.selectbox("Program", prog_options,
                        index=(prog_options.index(cur_prog) if cur_prog in prog_options else None),
                        key=f"prof_prog_{user['user_id']}")
    email = st.text_input("Email", value=u.get("email") or "",
                          key=f"prof_email_{user['user_id']}")
    if st.button("💾 Save my information", type="primary", key=f"prof_save_{user['user_id']}"):
        if not sal or not prog:
            st.warning("Please select Salutation and Program.")
        else:
            conn = _conn()
            try:
                updated = db.update_student_profile(conn, user["user_id"], salutation=sal,
                                                    program=prog, email=email)
            finally:
                conn.close()
            st.session_state.user.update({"salutation": updated.get("salutation"),
                                          "program": updated.get("program"),
                                          "email": updated.get("email")})
            _flash("Your information has been updated.")
            st.rerun()


def _render_student_home(user, lecture):
    conn = _conn()
    try:
        exs = db.list_exercises(conn)
        st.markdown("### 📚 Questions")
        st.caption("Choose a lecture block below, then click any question to open it. You can read "
                   "any question at any time; submitting an answer is enabled only after the teacher "
                   "opens that question for the class.")
        if not exs:
            st.info("No questions yet.")
            return
        groups = {}
        for ex in exs:
            lec_key = str(ex.get("lecture") if ex.get("lecture") is not None else "")
            groups.setdefault(lec_key, []).append(ex)

        def _lec_sort(k):
            return (0, int(k), k) if str(k).strip().isdigit() else (1, 0, str(k))

        lectures = sorted(groups.keys(), key=_lec_sort)
        for idx, lec in enumerate(lectures):
            gex = groups[lec]
            label = (f"📚 Lecture {lec}  —  {len(gex)} question"
                     f"{'s' if len(gex) != 1 else ''}")
            with st.expander(label, expanded=(idx == 0)):
                if not gex:
                    st.caption("No questions.")
                    continue
                for ex in gex:
                    resp = db.get_response(conn, ex["ex_id"], user["user_id"])
                    active = bool(int(ex.get("active", 0)))
                    status = ("✅ Submitted" if resp else
                              ("🟢 Open for submission" if active else "⚪ View only — not open yet"))
                    c1, c2, c3 = st.columns([5.2, 2.0, 1.0])
                    c1.markdown(f"**Exercise {ex['ex_id']} — {ex['title']}**")
                    c1.caption((ex.get("question") or "")[:160])
                    c2.write(status)
                    if c3.button("Open", key=f"open_ex_{ex['ex_id']}"):
                        _go_to_exercise(ex.get("lecture", config.DEFAULT_LECTURE), ex["ex_id"])
    finally:
        conn.close()


def _install_sound_unlock():
    """Unlock browser audio on the student's first tap/click so the Call chime can play later."""
    components.html(
        """
        <script>
        (function () {
          try {
            var P = window.parent;
            if (!P || P.__af5353AudioUnlockInstalled) return;
            P.__af5353AudioUnlockInstalled = true;
            function unlock() {
              try {
                var AC = P.AudioContext || P.webkitAudioContext;
                if (!AC) return;
                if (!P.__af5353AudioCtx) { P.__af5353AudioCtx = new AC(); }
                if (P.__af5353AudioCtx.state === "suspended") { P.__af5353AudioCtx.resume(); }
              } catch (e) {}
            }
            ["pointerdown", "click", "touchstart", "keydown"].forEach(function (ev) {
              P.document.addEventListener(ev, unlock, {capture: true, passive: true});
            });
            unlock();
          } catch (e) {}
        })();
        </script>
        """,
        height=0, width=0, scrolling=False)


def _play_call_sound():
    """Play a short 3-note chime (and vibrate on phones) when a student is called."""
    components.html(
        """
        <script>
        (function () {
          try {
            var P = window.parent;
            var AC = P.AudioContext || P.webkitAudioContext;
            if (AC) {
              var ctx = P.__af5353AudioCtx || (P.__af5353AudioCtx = new AC());
              if (ctx.state === "suspended") { try { ctx.resume(); } catch (e) {} }
              var notes = [880, 1046.5, 1318.5];
              var start = ctx.currentTime + 0.03;
              notes.forEach(function (freq, i) {
                var t = start + i * 0.22;
                var osc = ctx.createOscillator();
                var gain = ctx.createGain();
                osc.type = "sine";
                osc.frequency.value = freq;
                gain.gain.setValueAtTime(0.0001, t);
                gain.gain.exponentialRampToValueAtTime(0.35, t + 0.025);
                gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.20);
                osc.connect(gain);
                gain.connect(ctx.destination);
                osc.start(t);
                osc.stop(t + 0.22);
              });
            }
            try {
              if (P.navigator && P.navigator.vibrate) { P.navigator.vibrate([350, 150, 350]); }
            } catch (e) {}
          } catch (e) {}
        })();
        </script>
        """,
        height=0, width=0, scrolling=False)


@st.fragment(run_every="1s")
def _student_call_alert(ex_id, user_id):
    """Flash an alert and play a chime on the student's screen when the teacher presses Call."""
    conn = _conn()
    try:
        hr = db.get_hand_raise(conn, ex_id, user_id)
    finally:
        conn.close()
    sound_key = f"call_sound_played_{ex_id}_{user_id}"
    if hr and hr.get("status") == "called":
        st.markdown(
            """
            <style>
            @keyframes af5353callflash {
              0%, 100% { background: #ffeb3b; color: #7a1f1f; border-color: #e0a800; }
              50% { background: #d93025; color: #ffffff; border-color: #d93025; }
            }
            </style>
            <div style="animation: af5353callflash 0.7s infinite; padding: 14px 18px;
                        border: 2px solid #d93025; border-radius: 10px; text-align: center;
                        font-size: 20px; font-weight: bold; margin: 8px 0;">
              🔔 You have been called by the teacher! Please answer now.
            </div>
            """,
            unsafe_allow_html=True)
        if not st.session_state.get(sound_key):
            _play_call_sound()
            st.session_state[sound_key] = True
    else:
        st.session_state[sound_key] = False


# ---------------------------------------------------------------------------
# Staff: live raise-hand queue (auto-refresh fragment)
# ---------------------------------------------------------------------------
@st.fragment(run_every="1s")
def _queue_fragment(ex_id, staff_id, staff_role):
    conn = _conn()
    try:
        queue = db.get_queue(conn, ex_id, include_test=True)
    finally:
        conn.close()

    waiting = [q for q in queue if q["status"] == "waiting"]
    if waiting:
        first = waiting[0]
        tag = " 🧪(TEST)" if first["is_test"] else ""
        st.success(f"👉 Current first hand: **{first['student_name']}** "
                   f"({first['user_id']}){tag} — raise #{first['raise_order']} — {first['raised_at']}")
    else:
        st.info("No waiting hands.")

    st.caption(f"Raises: {len(queue)}")
    if not queue:
        st.write("—")
        return

    for q in queue[:40]:
        c1, c2, c3, c4, c5, c6, c7 = st.columns([0.5, 2.3, 0.9, 1.5, 1.2, 1.0, 1.1])
        c1.write(f"**#{q['raise_order']}**")
        tag = " 🧪TEST" if q["is_test"] else ""
        c2.write(f"{q['student_name']}{tag}\n\n`{q['user_id']}`")
        c3.write(_status_label(q["status"]).split(" ")[0])
        c4.write(q["raised_at"][11:23] if q["raised_at"] else "")
        st_key = f"q_{q['raise_id']}"
        if q["status"] == "waiting":
            if c5.button("Call", key=f"call_{st_key}", type="primary"):
                conn = _conn()
                try:
                    db.update_raise_status(conn, q["raise_id"], "called")
                finally:
                    conn.close()
                st.rerun(scope="fragment")
        elif q["status"] == "called":
            c5.write("Called ✓")
        elif q["status"] == "awarded":
            c5.write("Awarded ✓")
        elif q["status"] == "skipped":
            c5.write("Skipped")
        else:
            c5.write("—")
        if q["status"] != "awarded":
            if c6.button("Award +2", key=f"award_{st_key}", type="primary"):
                conn = _conn()
                try:
                    db.update_raise_status(
                        conn, q["raise_id"], "awarded", awarded_by=staff_id,
                        points=config.OPEN_ANSWER_POINTS,
                        note=f"Open answer in class ({ex_id})")
                finally:
                    conn.close()
                st.rerun(scope="fragment")
        else:
            c6.write(f"+{q['awarded_points']} ✓")
        if q["status"] in ("waiting", "called"):
            if c7.button("Skip", key=f"skip_{st_key}"):
                conn = _conn()
                try:
                    db.update_raise_status(conn, q["raise_id"], "skipped")
                finally:
                    conn.close()
                st.rerun(scope="fragment")
        elif q["status"] == "awarded":
            c7.write(f"by TA")
        else:
            c7.write("")


# ---------------------------------------------------------------------------
# Staff pages
# ---------------------------------------------------------------------------
def _lecture_exercise_selector(conn, key_prefix="sel"):
    exercises = db.list_exercises(conn)
    if not exercises:
        st.warning("No exercises loaded. Run init_db.py first.")
        return None, None
    lectures = sorted({str(e["lecture"]) for e in exercises})
    lecture = st.selectbox("Lecture", lectures, key=f"{key_prefix}_lecture")
    exs = [e for e in exercises if str(e["lecture"]) == str(lecture)]
    labels = [f"{e['ex_id']} — {e['title']}" for e in exs]
    idx = st.selectbox("Exercise", range(len(exs)), format_func=lambda i: labels[i],
                       key=f"{key_prefix}_exercise") if exs else None
    if idx is None:
        return lecture, None
    return lecture, exs[idx]["ex_id"]


def _page_live_queue(staff):
    st.header("✋ Live Raise-hand Queue")
    conn = _conn()
    try:
        lecture, ex_id = _lecture_exercise_selector(conn, key_prefix="queue")
        if not ex_id:
            return
        ex = db.get_exercise(conn, ex_id)
        c1, c2, c3 = st.columns([4.2, 1.3, 1.2])
        c1.markdown(f"**Lecture {ex['lecture']} · Exercise {ex['ex_id']} — {ex['title']}**")
        is_open = bool(int(ex.get("active", 0)))
        if is_open:
            c2.success("🔓 OPEN — visible to students")
            if c3.button("🔒 Close question", key=f"close_q_{ex_id}"):
                db.set_exercise_open(conn, ex_id, False)
                st.rerun()
        else:
            c2.warning("🔒 CLOSED — hidden from students")
            if c3.button("🔓 Open question", key=f"open_q_{ex_id}", type="primary"):
                db.set_exercise_open(conn, ex_id, True)
                st.rerun()
        open_now = bool(int(ex.get("raise_hand_open", 1)))
        c_rh, c_all, c_clear = st.columns([2, 2, 2.4])
        new_open = c_rh.checkbox("Raise hand OPEN", value=open_now,
                                 key=f"rh_open_{ex_id}", disabled=not is_open)
        if is_open and new_open != open_now:
            db.set_exercise_flag(conn, ex_id, "raise_hand_open", new_open)
            st.rerun()
        if c_all.button("🔒 Close ALL exercises (this lecture)", key=f"close_all_{lecture}"):
            db.close_all_exercises(conn, lecture)
            _flash(f"Closed all exercises for Lecture {lecture}.", "info")
            st.rerun()
        if c_clear.button("🔄 Clear ALL raise hands (reset queue)",
                          key=f"clear_raises_{ex_id}"):
            db.clear_hand_raises(conn, ex_id)
            _flash(f"All raise-hand records cleared for Exercise {ex_id}. "
                    "Students can raise their hands again.", "info")
            st.rerun()
        _render_question_block(ex, expanded=True)
        _render_teacher_solution_ui(conn, ex_id, staff, key_prefix="queue")
    finally:
        conn.close()

    st.caption("Step 1: click Open question so students can see the question, raise hand and submit answers; click Close question when done."
               "Close ALL closes every exercise in this lecture.\n"
               "Auto-refresh ~1s. After scanning, students tap Raise hand; "
               "the teacher calls students in queue order and presses Award +2 after a good open answer.")
    with st.expander("🧪 Testing student data"):
        st.write("Remove ALL data of the testing student (TEST001) — responses, hand raises, points and issues — in one click.")
        if st.button("🧹 Clear all TEST student data", key=f"clear_test_queue_{lecture}"):
            conn2 = _conn()
            try:
                db.clear_test_data(conn2)
            finally:
                conn2.close()
            _flash("All TEST student data cleared.", "info")
            st.rerun()
    _queue_fragment(ex_id, staff["user_id"], staff["role"])


def _render_teacher_solution_ui(conn, ex_id, staff, key_prefix="resp"):
    """Teacher/TA-only optional answer, photos and multi-page handwriting for one exercise."""
    st.markdown("---")
    st.markdown("#### 🧑‍🏫 Teacher's answer, photos & handwriting (teacher/TA only)")
    if True:
        tsol = db.get_teacher_solution(conn, ex_id)
        t_ans = st.text_area("Teacher's optional answer / notes (staff only)",
                             value=tsol.get("answer_text") or "",
                             key=f"teacher_ans_{key_prefix}_{ex_id}")
        t_all = tsol.get("photos") or []
        def _is_hw(p):
            return "handwriting" in str(p.get("filename") or "").lower()
        t_photos_existing = [p for p in t_all if not _is_hw(p)]
        t_hw_rows = [p for p in t_all if _is_hw(p)]

        if t_photos_existing:
            names = ", ".join(str(p.get("filename") or "photo") for p in t_photos_existing)
            st.caption(f"Current teacher photo(s): {names}")
            t_fids = [p.get("drive_file_id") for p in t_photos_existing
                      if not p.get("data_b64") and p.get("drive_file_id")]
            if t_fids:
                with st.spinner("Loading teacher photos..."):
                    _prefetch_drive(t_fids)
            _show_photos([_photo_with_data(p) for p in t_photos_existing], width=260)
        t_uploads = st.file_uploader(
            "Upload teacher photo(s) — optional (replaces existing photos if you upload new ones)",
            type=["png", "jpg", "jpeg", "webp", "heic", "heif", "bmp"],
            accept_multiple_files=True, key=f"teacher_photos_{key_prefix}_{ex_id}")
        t_clear = st.checkbox("Remove existing teacher photos", value=False,
                              key=f"teacher_clear_{key_prefix}_{ex_id}") if t_photos_existing else False

        # ---- Teacher multi-page handwriting pad ----
        existing_hw_pages = []
        for row in t_hw_rows:
            b64 = row.get("data_b64") or ""
            if not b64 and row.get("drive_file_id"):
                b64 = _photo_data_b64(row)
            if b64:
                mime = row.get("mime") or "image/png"
                existing_hw_pages.append(f"data:{mime};base64,{b64}")
        st.markdown("**✍️ Teacher handwriting (optional)**")
        if len(existing_hw_pages) > 0:
            st.caption(f"{len(existing_hw_pages)} saved teacher handwriting page(s) loaded below. "
                       "Use Prev/Next, New page, Delete page, Move up/down, Grid and Zoom, then click "
                       "💾 Save drawing, and finally click 💾 Save teacher answer / photos.")
        hw_ret = _drawing_pad_widget(f"teacher_hw_{key_prefix}_{ex_id}",
                                     initial_image=existing_hw_pages)
        current_hw_pages = hw_ret if hw_ret is not None else list(existing_hw_pages)
        t_clear_hw = st.checkbox("Clear saved teacher handwriting (all pages)", value=False,
                                 key=f"teacher_clear_hw_{key_prefix}_{ex_id}") if t_hw_rows else False

        if st.button("💾 Save teacher answer / photos", key=f"teacher_save_{key_prefix}_{ex_id}"):
            try:
                payload = []
                for f in (t_uploads or [])[:6]:
                    try:
                        payload.append(_prepare_photo(f))
                    except Exception as fe:
                        st.warning(f"Could not read photo {getattr(f, 'name', '')}: {fe}")
                if payload:
                    if google_drive.drive_enabled():
                        with st.spinner("Uploading teacher photos to Google Drive..."):
                            uploaded_rows = _drive_upload_payloads(
                                payload, student_id="TEACHER", exercise_id=ex_id)
                    else:
                        uploaded_rows = payload
                elif t_clear:
                    uploaded_rows = []
                else:
                    uploaded_rows = [dict(p) for p in t_photos_existing]

                effective_pages = [] if t_clear_hw else [p for p in current_hw_pages if isinstance(p, str) and p]
                existing_json = json.dumps(existing_hw_pages, ensure_ascii=False) if existing_hw_pages else ""
                effective_json = json.dumps(effective_pages, ensure_ascii=False) if effective_pages else ""
                hw_changed = effective_json != existing_json
                final_photos = list(uploaded_rows)
                if effective_pages:
                    if t_hw_rows and not hw_changed:
                        final_photos.extend([dict(r) for r in t_hw_rows])
                    else:
                        for idx, url in enumerate(effective_pages, start=1):
                            fname = f"handwriting_{idx}.png" if len(effective_pages) > 1 else "handwriting.png"
                            hwp = _data_url_to_photo(url, fname)
                            if hwp:
                                final_photos.append(hwp)
                db.save_teacher_solution(conn, ex_id, t_ans.strip(),
                                         photos=final_photos,
                                         updated_by=staff["user_id"])
                _flash("✅ Teacher answer/photos/handwriting saved (staff only).", "success")
                st.rerun()
            except Exception as exc:
                st.error(str(exc))


def _page_responses(staff):
    st.header("📝 Responses")
    conn = _conn()
    try:
        lecture, ex_id = _lecture_exercise_selector(conn, key_prefix="resp")
        if not ex_id:
            return
        ex = db.get_exercise(conn, ex_id)
        include_test = st.checkbox("Include testing student data", value=False,
                                   key=f"incl_test_resp_{ex_id}")
        rows = db.list_responses(conn, ex_id, include_test=include_test)
        st.markdown(f"**Lecture {ex['lecture']} · Exercise {ex['ex_id']} — {ex['title']}**")
        st.caption(f"Responses: {len(rows)} | Question type: {ex['qtype']} | "
                   f"Participation: {ex['points_participation']} | Correct bonus: {ex['points_correct_bonus']}")
        _render_question_block(ex, expanded=True)
        with st.expander("✅ Reference answer, answer key & grading note", expanded=True):
            if ex.get("reference_answer"):
                st.markdown("**Reference answer:**")
                st.success(ex.get("reference_answer"))
            if ex.get("correct") is not None and ex.get("qtype") not in ("text", "multi_text"):
                st.write("Correct key:", ex.get("correct"))
            st.markdown(f"**Grading note:** {ex.get('grading_note') or '—'}")

        _render_teacher_solution_ui(conn, ex_id, staff, key_prefix="resp")

        if rows:
            df = pd.DataFrame(rows)
            cols = ["submitted_at", "user_id", "student_name", "answer_text", "notes",
                    "is_correct", "base_points", "bonus_points", "total_points", "is_test"]
            if "photo_count" in df.columns:
                cols.insert(-1, "photo_count")
            show = df[cols]
            st.dataframe(show, hide_index=True, width="stretch")

            if ex["qtype"] in ("mcq", "multi"):
                try:
                    parsed = [json.loads(r["answer_json"]) for r in rows]
                    if ex["qtype"] == "mcq":
                        counts = pd.Series(parsed).value_counts().sort_index()
                    else:
                        flat = []
                        for p in parsed:
                            flat.extend(p if isinstance(p, list) else [str(p)])
                        counts = pd.Series(flat).value_counts().sort_index()
                    opts = ex.get("options") or []
                    out = pd.DataFrame({"option": [str(k) for k in counts.index],
                                        "label": [_option_label(opts, k) for k in counts.index],
                                        "count": counts.values})
                    out["pct"] = (out["count"] / max(1, len(rows)) * 100).round(1)
                    st.markdown("**Answer distribution**")
                    st.dataframe(out, hide_index=True, width="stretch")
                except Exception:
                    pass

            # manual marking for text questions (or any not-yet-correct responses)
            pending = [r for r in rows if r.get("is_correct") != 1]
            if pending:
                st.markdown("**Mark correct (+bonus) for text or open responses**")
                labels = {f"#{r['response_id']} | {r['user_id']} {r['student_name']} | {r['answer_text'][:60]}": r
                          for r in pending}
                choice = st.selectbox("Choose response", list(labels.keys()),
                                      key=f"mark_sel_{ex_id}")
                target = labels[choice]
                if target.get("photo_count") or target.get("handwriting") or target.get("handwriting_file_id"):
                    st.caption("This response has photos / handwriting — view them in the "
                               "**🖼 Student-uploaded photos / handwriting** selector below.")
                note = st.text_input("Note (optional)", key=f"mark_note_{ex_id}")
                if st.button("✅ Mark correct (+1 bonus)", key=f"mark_btn_{ex_id}"):
                    db.award_response_bonus(conn, target["response_id"], staff["user_id"],
                                            points=ex.get("points_correct_bonus", config.CORRECT_BONUS),
                                            note=note or f"Marked correct by {staff['user_id']}")
                    _flash(f"Added correct bonus to {target['student_name']} ({target['user_id']}).")
                    st.rerun()
            photo_rows = [r for r in rows
                          if int(r.get("photo_count") or 0) > 0
                          or (r.get("handwriting") or r.get("handwriting_file_id"))]
            if photo_rows:
                st.markdown("**🖼 Student-uploaded photos / handwriting**")
                plabels = {f"{r['user_id']} {r['student_name']} — {r['ex_id']} "
                           f"({int(r.get('photo_count') or 0)} photo(s)"
                           f"{', handwriting' if (r.get('handwriting') or r.get('handwriting_file_id')) else ''})": r
                           for r in photo_rows}
                p_placeholder = "— choose a student response to load photos/handwriting —"
                pchoice = st.selectbox("Choose student response to view photos",
                                       [p_placeholder] + list(plabels.keys()), index=0,
                                       key=f"photo_sel_{ex_id}")
                if pchoice != p_placeholder:
                    pr = plabels[pchoice]
                    pr_photos = db.get_response_photos(conn, pr["ex_id"], pr["user_id"])
                    fids_pr = [p.get("drive_file_id") for p in pr_photos
                               if not p.get("data_b64") and p.get("drive_file_id")]
                    if pr.get("handwriting_file_id") and not pr.get("handwriting"):
                        fids_pr.append(pr["handwriting_file_id"])
                    with st.spinner("Loading images from Google Drive..."):
                        _prefetch_drive(fids_pr)
                        _show_photos(pr_photos, width=280)
                        if pr.get("handwriting") or pr.get("handwriting_file_id"):
                            st.caption("Handwriting:")
                            hw_photos = _handwriting_photo_dicts(pr)
                            if hw_photos:
                                _show_photos(hw_photos, width=300)
        else:
            st.info("No responses yet.")
    finally:
        conn.close()


def _issue_status_label(status):
    s = str(status or "").lower()
    if s in ("resolved", "settled"):
        return "✅ Settled"
    if s == "approved":
        return "🟠 Approved — TA to process"
    if s in ("pending", "open"):
        return "⏳ Waiting teacher approval"
    return f"🟠 {status}"


def _issue_thread_block(conn, issue):
    msgs = db.get_issue_messages(conn, issue["issue_id"])
    if msgs:
        with st.expander("Conversation thread", expanded=True):
            for m in msgs:
                who = ("🧑‍🎓 Student" if m["sender_role"] == "student"
                       else ("👨‍🏫 Teacher" if m["sender_role"] == "teacher" else "👨‍🏫 TA"))
                st.markdown(f"**{who}** · {str(m['created_at'])[:16]}\n\n{m['message']}")


def _page_issues(staff):
    st.header("⚠️ Student Issues")
    conn = _conn()
    try:
        from datetime import date as _date
        include_test = st.checkbox("Include testing student issues", value=False,
                                   key="incl_test_issues")
        pending_issues = db.list_issues(conn, status=["pending", "open"],
                                        include_test=include_test)
        approved_issues = db.list_issues(conn, status="approved",
                                         include_test=include_test)
        all_issues = db.list_issues(conn, include_test=include_test)
        st.markdown(
            f"**⏳ Pending teacher approval: {len(pending_issues)}**  |  "
            f"**🟠 Approved (for TA to process): {len(approved_issues)}**  "
            f"<span style='color:#5b6b82;font-size:0.9em;'>Today: {_date.today():%d %b %Y} "
            f"— teacher approves first; TA can then reply/settle and adjust points.</span>",
            unsafe_allow_html=True)
        if all_issues:
            df_all = pd.DataFrame(all_issues)
            keep = ["issue_id", "updated_at", "created_at", "student_name", "user_id",
                    "lecture", "ex_id", "category", "message", "status", "approved_by",
                    "ta_reply"]
            for c in keep:
                if c not in df_all.columns:
                    df_all[c] = ""
            st.dataframe(df_all[keep], hide_index=True, width="stretch")

        # ================= PENDING TEACHER APPROVAL =================
        st.markdown(f"### ⏳ Pending teacher approval ({len(pending_issues)})")
        if pending_issues:
            if staff["role"] != "instructor":
                st.info("These issues are waiting for the teacher's approval. TA can only reply / "
                        "settle / adjust points after the teacher approves an issue.")
                for p_iss in pending_issues:
                    st.markdown(f"- **#{p_iss['issue_id']}** {p_iss['student_name']} "
                                f"({p_iss['user_id']}) — {p_iss['category']} — "
                                f"{('Ex ' + str(p_iss['ex_id'])) if p_iss.get('ex_id') else 'General'}")
            else:
                plabels = {f"#{i['issue_id']} | {i['student_name']} ({i['user_id']}) | "
                           f"{('Ex ' + str(i['ex_id'])) if i.get('ex_id') else 'General'} | "
                           f"{i['category']}": i for i in pending_issues}
                pchoice = st.selectbox("Select pending issue to approve", list(plabels.keys()),
                                       key="pending_issue_sel")
                p_issue = plabels[pchoice]
                st.info(f"**{p_issue['student_name']}** ({p_issue['user_id']}) — "
                        f"{('Lecture ' + str(p_issue['lecture']) + ' / Ex ' + str(p_issue['ex_id'])) if p_issue.get('ex_id') else 'General'}"
                        f"\n\n**{p_issue['category']}**\n\n{p_issue['message']}")
                st.caption(f"Opened at {p_issue['created_at']}")
                _issue_thread_block(conn, p_issue)
                if st.button("✅ Approve issue (forward to TA)",
                             key=f"approve_issue_{p_issue['issue_id']}", type="primary"):
                    db.approve_issue(conn, p_issue["issue_id"], staff["user_id"],
                                     staff.get("name"))
                    _flash(f"Issue #{p_issue['issue_id']} approved — TA can now process it.")
                    st.rerun()
        else:
            st.caption("No issues waiting for teacher approval.")

        st.markdown("---")
        # ================= APPROVED — READY FOR TA =================
        st.markdown(f"### 🟠 Approved — ready for TA to process ({len(approved_issues)})")
        if approved_issues:
            alabels = {f"#{i['issue_id']} | {i['student_name']} ({i['user_id']}) | "
                       f"{('Ex ' + str(i['ex_id'])) if i.get('ex_id') else 'General'} | "
                       f"{i['category']}": i for i in approved_issues}
            achoice = st.selectbox("Select approved issue to handle", list(alabels.keys()),
                                   key="approved_issue_sel")
            issue = alabels[achoice]
            st.info(f"**{issue['student_name']}** ({issue['user_id']}) — "
                    f"{('Lecture ' + str(issue['lecture']) + ' / Ex ' + str(issue['ex_id'])) if issue.get('ex_id') else 'General'}"
                    f"\n\n**{issue['category']}**\n\n{issue['message']}")
            st.caption(f"Opened at {issue['created_at']}"
                       + (f"  |  Approved by {issue.get('approved_by')} at "
                          f"{str(issue.get('approved_at'))[:16]}" if issue.get("approved_at") else "")
                       + (f"  |  Last updated {issue.get('updated_at')}" if issue.get("updated_at") else ""))
            _issue_thread_block(conn, issue)
            reply = st.text_area(
                "Brief reply to student / Resolution note",
                value=(issue.get("ta_reply") or ""),
                key=f"issue_reply_{issue['issue_id']}")
            c1, c2 = st.columns(2)
            adj = c1.number_input("Point adjustment (+/-)", value=0, step=1,
                                  key=f"issue_adj_{issue['issue_id']}",
                                  help="e.g. +1 for a missing point; negative to deduct; 0 = no adjustment")
            adj_note = c2.text_input("Adjustment note (optional)", value="",
                                     key=f"issue_adjnote_{issue['issue_id']}")
            b1, b2 = st.columns(2)
            if b1.button("💬 Save reply (keep open)", key=f"issue_save_{issue['issue_id']}"):
                if not reply.strip():
                    st.warning("Please write a reply.")
                else:
                    db.update_issue_reply(conn, issue["issue_id"], reply.strip(),
                                          staff["user_id"], staff.get("name"))
                    _flash(f"Reply saved for issue #{issue['issue_id']} (still open).")
                    st.rerun()
            if b2.button("✅ Settle issue & update points",
                         key=f"issue_settle_{issue['issue_id']}", type="primary"):
                if not reply.strip():
                    st.warning("Please write a reply / resolution note.")
                else:
                    try:
                        db.resolve_issue(conn, issue["issue_id"], reply.strip(),
                                         staff["user_id"], adjust_points=int(adj),
                                         adjust_note=adj_note.strip() or reply.strip())
                        _flash(f"Issue #{issue['issue_id']} settled."
                               + (f" Points adjusted: {int(adj):+d}." if int(adj) else ""))
                        st.rerun()
                    except Exception as exc:
                        st.error(str(exc))
        else:
            st.success("No approved issues waiting — 🎉")
        st.markdown("---")
        st.caption("Settled issues are kept in the table above for your records.")
    finally:
        conn.close()


def _page_manual_award(staff):
    st.header("🎁 Manual Award / Deduct Points")
    conn = _conn()
    try:
        students = db.list_students(conn, include_test=True)
        options = {f"{s['user_id']} — {s['name']}" + (" 🧪TEST" if s["is_test"] else ""): s
                   for s in students}
        if not options:
            st.warning("No students in the database. Import students first.")
            return
        st.caption("Enter a positive number to add points, or a negative number to deduct points "
                   "(e.g. -1 deducts 1 point). Every adjustment is recorded with your ID.")
        with st.form("manual_award_form"):
            sel = st.selectbox("Student", list(options.keys()))
            c1, c2, c3 = st.columns(3)
            lecture = c1.text_input("Lecture", value=config.DEFAULT_LECTURE)
            ex_id = c2.text_input("Exercise ID (optional)", value="")
            points = c3.number_input("Points (+ add / - deduct)", value=config.OPEN_ANSWER_POINTS,
                                     step=1,
                                     help="Positive to add points; negative to deduct points (e.g. -1).")
            reason = st.selectbox("Reason",
                                  ["open_answer", "class_participation", "issue_adjustment",
                                   "correction", "adjustment", "other"])
            note = st.text_area("Note (required)")
            submitted = st.form_submit_button("✅ Apply", type="primary")
        if submitted:
            pts = int(points)
            if pts == 0:
                st.warning("Points cannot be 0. Enter a positive number to add or a negative number to deduct.")
            elif not note.strip():
                st.warning("Please add a note explaining the adjustment.")
            else:
                stu = options[sel]
                try:
                    # Deductions always go to the Adjustment / deduction row, never reduce
                    # the Open answer or other component columns.
                    use_reason = "adjustment" if pts < 0 else reason
                    db.grant_points(conn, stu["user_id"], pts, use_reason,
                                    ex_id=ex_id.strip() or None,
                                    lecture=lecture.strip() or None,
                                    note=note.strip(), awarded_by=staff["user_id"])
                    _flash(f"Applied **{pts:+d}** point{'s' if abs(pts) != 1 else ''} to "
                           f"{stu['name']} ({stu['user_id']}) ({use_reason}).")
                    st.rerun()
                except Exception as exc:
                    st.error(str(exc))
        st.markdown("**Recent manual point events**")
        events = db.get_point_events(conn, include_test=True)
        ev = [e for e in events if e.get("awarded_by")]
        if ev:
            dfev = pd.DataFrame(ev)[["created_at", "student_name", "user_id", "points",
                                     "reason", "ex_id", "note", "awarded_by"]].head(30)
            dfev["points"] = dfev["points"].apply(lambda x: f"{int(x):+d}")
            st.dataframe(dfev, hide_index=True, width="stretch")
        else:
            st.caption("No manual adjustments yet.")
    finally:
        conn.close()


def _load_slide_workbooks():
    """Load all slide workbook configs (data/slide_workbook*.json)."""
    books = []
    for path in sorted(config.DATA_DIR.glob("slide_workbook*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(data, dict) and "pages" in data:
            books.append(data)
        elif isinstance(data, dict) and isinstance(data.get("workbooks"), list):
            books.extend([b for b in data["workbooks"] if isinstance(b, dict) and "pages" in b])
        elif isinstance(data, list):
            books.extend([b for b in data if isinstance(b, dict) and "pages" in b])
    return books


def _load_slide_workbook():
    books = _load_slide_workbooks()
    return books[0] if books else None


def _slide_workbook_bg_path(rel):
    p = Path(rel)
    return p if p.is_absolute() else (config.BASE_DIR / p)


def _render_slide_workbook(user):
    books = _load_slide_workbooks()
    st.markdown("### 📊 Slide Workbook")
    if not books:
        st.info("Slide Workbook is not configured yet (missing data/slide_workbook.json).")
        return
    if len(books) > 1:
        book_labels = {}
        for b in books:
            lec = str(b.get("lecture", "")).strip()
            label = (f"Lecture {lec} — {b.get('title', b.get('workbook_id', 'Workbook'))}"
                     if lec else str(b.get("title", b.get("workbook_id", "Workbook"))))
            book_labels[label] = b
        chosen = st.selectbox("Choose Lecture / Workbook", list(book_labels.keys()),
                              key=f"wb_book_sel_{user.get('user_id')}")
        cfg = book_labels[chosen]
    else:
        cfg = books[0]
        lec0 = str(cfg.get("lecture", "")).strip()
        st.caption(f"Lecture {lec0} — {cfg.get('title', cfg.get('workbook_id', 'Workbook'))}" if lec0
                   else cfg.get("title", cfg.get("workbook_id", "Workbook")))
    is_staff = str(user.get("role", "")) in ("instructor", "ta")
    st.caption("View each slide, fill any blank fields, write directly on answer pages with "
               "Apple Pencil / stylus / finger / mouse, optionally upload 1 image (shown as its own "
               "slide in the PDF), click 💾 Save drawing inside the pad, then 💾 Save this slide. "
               + ("Teacher/TA version — your entries are private to you." if is_staff
                  else "Your filled answers are saved to your own student account."))
    pages = cfg.get("pages") or []
    if not pages:
        st.info("No workbook pages configured.")
        return
    labels = {f"{i + 1:02d}. {p.get('title', p.get('page_id'))}": p for i, p in enumerate(pages)}
    page_keys = list(labels.keys())
    sel_label = st.selectbox("Choose slide page", page_keys, key=f"wb_sel_{user.get('user_id')}")
    page = labels[sel_label]
    bg_path = _slide_workbook_bg_path(page.get("background") or "")
    bg_data_url = ""
    if bg_path.exists():
        try:
            mime = "image/png" if bg_path.suffix.lower() == ".png" else "image/jpeg"
            bg_data_url = "data:" + mime + ";base64," + base64.b64encode(bg_path.read_bytes()).decode("ascii")
        except Exception:
            bg_data_url = ""
        st.image(str(bg_path), width="stretch")
    else:
        st.warning(f"Slide background not found: {bg_path}")

    conn = _conn()
    try:
        entry = db.get_workbook_entry(conn, cfg["workbook_id"], page["page_id"],
                                      user["user_id"]) or {}
        try:
            values = json.loads(entry.get("values_json") or "{}")
        except Exception:
            values = {}
        fields = page.get("fields") or []
        is_answer_page = str(page.get("kind", "")) == "answer" or bool(fields)
        ink_pages = [entry.get("handwriting_b64")] if entry.get("handwriting_b64") else []
        current_ink = ink_pages[0] if ink_pages else ""

        if is_answer_page:
            st.markdown("**✍️ Handwriting on this slide**")
            st.caption("Write directly on the answer area of the slide above. Use Pen / Eraser / Clear, "
                       "then click 💾 Save drawing inside the pad.")
            hw_ret = _drawing_pad_widget(
                f"wb_hw_{user.get('user_id')}_{page['page_id']}",
                initial_image=ink_pages,
                background=bg_data_url,
                workbook_mode=True)
            current_ink_pages = hw_ret if hw_ret is not None else ink_pages
            current_ink = current_ink_pages[0] if current_ink_pages else ""

            st.markdown("---")
            st.markdown("**⌨️ Typed answer / notes (optional — Word-like text + inline equations)**")
            typed_key = f"wb_typed_{user.get('user_id')}_{page['page_id']}"
            if typed_key not in st.session_state:
                st.session_state[typed_key] = entry.get("typed_notes") or ""
            st.caption("Type text in the box. Use the equation editor below (click templates or the math keypad) "
                       "to insert formulas inline like a Word document; then click 💾 Apply text to slide.")
            _rich_key = f"wb_rich_{user.get('user_id')}_{page['page_id']}"
            rich_text, rich_seq = _rich_math_editor_widget(_rich_key, st.session_state.get(typed_key) or "")
            _rich_seq_key = _rich_key + "_last_seq"
            if (rich_text is not None and rich_seq is not None
                    and st.session_state.get(_rich_seq_key) != rich_seq):
                st.session_state[_rich_seq_key] = rich_seq
                st.session_state[typed_key] = rich_text

            st.markdown("---")
            st.markdown("**🗒️ Scratch paper for this question (optional)**")
            st.caption("Blank scratch pages are NOT included in the PDF. Use ＋ New page / 🗑 Delete page / "
                       "↑ Move up / ↓ Move down, click 💾 Save drawing inside the scratch pad, "
                       "then click 💾 Save this slide.")
            try:
                scratch_pages = json.loads(entry.get("scratch_json") or "[]")
            except Exception:
                scratch_pages = []
            if not isinstance(scratch_pages, list):
                scratch_pages = []
            scratch_pages = [p for p in scratch_pages if isinstance(p, str) and p]
            scratch_ret = _drawing_pad_widget(
                f"wb_scr_{user.get('user_id')}_{page['page_id']}",
                initial_image=scratch_pages,
                workbook_mode=False)
            current_scratch = scratch_ret if scratch_ret is not None else scratch_pages

        img_preview = entry.get("image_b64")
        if is_answer_page and img_preview:
            try:
                st.markdown("**Saved working image (will be its own slide in your PDF):**")
                st.image(io.BytesIO(base64.b64decode(img_preview)), width=280)
            except Exception:
                pass

        with st.form(key=f"wb_form_{user.get('user_id')}_{page['page_id']}"):
            new_vals = {}
            for f in fields:
                if f.get("type") == "image":
                    continue
                new_vals[f.get("id")] = st.text_input(
                    f.get("label", f.get("id")),
                    value=str(values.get(f.get("id"), "")),
                    key=f"wb_f_{user.get('user_id')}_{page['page_id']}_{f.get('id')}")
            img_up = None
            img_rm = False
            if is_answer_page:
                img_up = st.file_uploader(
                    "📷 Optional one working image (upload / replace — becomes a separate slide in PDF)",
                    type=["png", "jpg", "jpeg", "webp", "bmp"],
                    key=f"wb_img_{user.get('user_id')}_{page['page_id']}")
                if entry.get("image_b64"):
                    img_rm = st.checkbox("Remove saved working image", value=False,
                                         key=f"wb_rmimg_{user.get('user_id')}_{page['page_id']}")
            submitted = st.form_submit_button("💾 Save this slide (fields + handwriting + image)",
                                              type="primary")
        if submitted:
            replace_img = False
            img_b64 = entry.get("image_b64")
            img_mime = entry.get("image_mime")
            if img_up is not None:
                raw = img_up.getvalue() if hasattr(img_up, "getvalue") else bytes(img_up)
                if len(raw) > 10 * 1024 * 1024:
                    st.error("Image is too large (max 10 MB).")
                else:
                    try:
                        prepared = _prepare_photo(img_up)
                        img_b64 = prepared.get("data_b64", "")
                        img_mime = prepared.get("mime", "image/jpeg")
                        replace_img = True
                    except Exception as ie:
                        st.error(f"Could not process image: {ie}")
            elif img_rm:
                img_b64 = None
                img_mime = None
                replace_img = True
            scratch_val = None
            typed_val = None
            if is_answer_page:
                clean_scratch = [p for p in current_scratch if isinstance(p, str) and p]
                scratch_val = json.dumps(clean_scratch, ensure_ascii=False) if clean_scratch else ""
                typed_val = str(st.session_state.get(typed_key) or "")
            db.save_workbook_entry(
                conn, cfg["workbook_id"], page["page_id"], user["user_id"], user.get("role"),
                new_vals, image_b64=img_b64, image_mime=img_mime, replace_image=replace_img,
                handwriting_b64=(current_ink or "") if is_answer_page else None,
                scratch_json=scratch_val, typed_notes=typed_val)
            st.session_state.pop(f"wb_pdf_bytes_{user.get('user_id')}", None)
            _flash(f"✅ Saved slide: {page.get('title')}")
            st.rerun()

        if not is_answer_page:
            st.info("This is a lecture/question slide — use the answer pages to fill answers, "
                    "handwrite and upload images.")
        st.markdown("---")
        c1, c2 = st.columns([1.6, 1.4])
        if c1.button("📄 Generate my Slide Workbook PDF", type="primary",
                     key=f"wb_gen_pdf_{user.get('user_id')}"):
            try:
                with st.spinner("Building Slide Workbook PDF..."):
                    db_entries = {e["page_id"]: e for e in
                                  db.get_workbook_entries(conn, cfg["workbook_id"], user["user_id"])}
                    with _PDF_BUILD_LOCK:
                        pdf_bytes = build_workbook_pdf(cfg, db_entries, user)
                    st.session_state[f"wb_pdf_bytes_{user.get('user_id')}"] = pdf_bytes
                _flash("✅ Slide Workbook PDF generated.")
            except Exception as exc:
                st.error(f"Could not generate PDF: {exc}")
        cached_pdf = st.session_state.get(f"wb_pdf_bytes_{user.get('user_id')}")
        if cached_pdf:
            c2.download_button(
                "⬇️ Download my Slide Workbook PDF", data=cached_pdf,
                file_name=f"AF5353_Lecture1_Slide_Workbook_{user.get('user_id')}.pdf",
                mime="application/pdf", key=f"wb_dl_pdf_{user.get('user_id')}")
        st.caption("PDF order: question slides → answer pages (typed values + handwriting) → "
                   "separate uploaded image slides → in-class example pages.")
    finally:
        conn.close()


def _page_workbook(staff):
    _render_slide_workbook(staff)


def _page_teacher_report(staff):
    st.header("📄 Teacher PDF Report")
    conn = _conn()
    try:
        exercises_all = db.list_exercises(conn)
        if not exercises_all:
            st.info("No exercises yet.")
            return
        lectures = ["All lectures"] + sorted({str(e["lecture"]) for e in exercises_all})
        c1, c2 = st.columns(2)
        lecture_sel = c1.selectbox("Lecture scope", lectures, key="tr_lecture")
        lec = None if lecture_sel == "All lectures" else lecture_sel
        exs_lec = [e for e in exercises_all if lec is None or str(e["lecture"]) == str(lec)]
        ex_choices = {"All exercises": None}
        for e in exs_lec:
            ex_choices[f"{e['ex_id']} — {e['title']}"] = str(e["ex_id"])
        ex_sel = c2.selectbox("Exercise scope", list(ex_choices.keys()), key="tr_ex_scope")
        include_images = st.checkbox("Include teacher photos, student photos and handwriting slides",
                                     value=True, key="tr_include_images")
        st.caption("Report includes: each question, reference answer, teacher's own answer/photos "
                   "(if saved), all student responses/notes/results/points, student photos and "
                   "handwriting images.")
        selected_exs = [e for e in exs_lec
                        if ex_choices[ex_sel] is None or str(e["ex_id"]) == ex_choices[ex_sel]]
        if st.button("📄 Generate Teacher PDF Report", type="primary", key="tr_generate"):
            if not selected_exs:
                st.warning("No exercises selected.")
            else:
                try:
                    with st.spinner("Preparing teacher report (loading photos/handwriting)..."):
                        responses_by_ex = {}
                        raw_photos = {}
                        raw_resp = {}
                        teacher_lookup = {}
                        fids = []
                        for ex in selected_exs:
                            ex_id = str(ex["ex_id"])
                            rows = db.list_responses(conn, ex_id, include_test=False)
                            responses_by_ex[ex_id] = rows
                            tsol = db.get_teacher_solution(conn, ex_id)
                            teacher_lookup[ex_id] = {"answer_text": tsol.get("answer_text") or "",
                                                     "photos": []}
                            if include_images:
                                for p in tsol.get("photos") or []:
                                    if not p.get("data_b64") and p.get("drive_file_id"):
                                        fids.append(p["drive_file_id"])
                            for r in rows:
                                uid = str(r.get("user_id"))
                                raw_resp[(ex_id, uid)] = r
                                raw_photos[(ex_id, uid)] = db.get_response_photos(conn, ex_id, uid)
                                if include_images:
                                    for p in raw_photos[(ex_id, uid)]:
                                        if not p.get("data_b64") and p.get("drive_file_id"):
                                            fids.append(p["drive_file_id"])
                                    if r.get("handwriting_file_id") and not r.get("handwriting"):
                                        fids.append(r["handwriting_file_id"])
                        if fids:
                            _prefetch_drive(fids)
                        photos_lookup = {}
                        for ex in selected_exs:
                            ex_id = str(ex["ex_id"])
                            if include_images and (teacher_lookup[ex_id]["answer_text"] or
                                                   db.get_teacher_solution(conn, ex_id).get("photos")):
                                tsol2 = db.get_teacher_solution(conn, ex_id)
                                teacher_lookup[ex_id]["photos"] = [
                                    _photo_with_data(p) for p in (tsol2.get("photos") or [])]
                            for r in responses_by_ex[ex_id]:
                                uid = str(r.get("user_id"))
                                plist = []
                                if include_images:
                                    plist = [_photo_with_data(p) for p in raw_photos.get((ex_id, uid), [])]
                                    plist.extend(_handwriting_photo_dicts(r))
                                photos_lookup[(ex_id, uid)] = plist
                        total_students = len(db.list_students(conn, include_test=False))
                        with _PDF_BUILD_LOCK:
                            pdf_bytes = build_teacher_report_pdf(
                                selected_exs, responses_by_ex, photos_lookup, teacher_lookup,
                                total_students=total_students, lecture=lec,
                                include_images=include_images,
                                generated_by=_display_name(staff))
                        st.session_state["teacher_report_pdf"] = {
                            "bytes": pdf_bytes,
                            "label": f"{lecture_sel} / {ex_sel}",
                            "images": include_images,
                        }
                        _flash("✅ Teacher PDF report generated.", "success")
                except Exception as exc:
                    st.error(f"Could not generate teacher PDF: {exc}")
        cached = st.session_state.get("teacher_report_pdf")
        if cached:
            if (cached.get("label") == f"{lecture_sel} / {ex_sel}"
                    and cached.get("images") == include_images):
                tag = "All" if lec is None else f"Lecture{lec}"
                if ex_choices[ex_sel] is not None:
                    tag += f"_Ex{ex_choices[ex_sel]}"
                st.download_button("⬇️ Download Teacher PDF Report",
                                   data=cached["bytes"],
                                   file_name=f"AF5353_Teacher_Report_{tag}.pdf",
                                   mime="application/pdf", key="tr_download")
            else:
                st.caption("Scope/options changed — click **Generate Teacher PDF Report** to refresh.")
    finally:
        conn.close()


def _page_points(staff):
    st.header("🏆 Points & Leaderboard")
    conn = _conn()
    try:
        exercises = db.list_exercises(conn)
        lectures = ["All"] + sorted({str(e["lecture"]) for e in exercises})
        c1, c2 = st.columns([1, 1])
        lecture = c1.selectbox("Lecture filter", lectures, key="points_lecture")
        include_test = c2.checkbox("Include testing student", value=False,
                                   key="points_incl_test")
        rows = db.points_summary(conn, lecture=None if lecture == "All" else lecture,
                                 include_test=include_test)
        if not rows:
            st.info("No student records yet.")
            return
        df = pd.DataFrame(rows)
        n_ex = len([e for e in exercises if lecture == "All" or str(e["lecture"]) == str(lecture)])
        df["participation %"] = (df["n_responses"] / max(1, n_ex) * 100).round(1)
        df = df.rename(columns={
            "user_id": "Student ID", "name": "Name", "total_points": "Total",
            "submit_points": "Submit (+1)", "correct_bonus_points": "Correct bonus",
            "open_answer_points": "Open answer (+2)", "raise_hand_points": "Raise hand (+1)",
            "other_points": "Adjustment / deduction",
            "n_responses": "Answered", "n_correct": "Correct", "is_test": "Test"})
        cols = ["Student ID", "Name", "Total", "Submit (+1)", "Correct bonus",
                "Open answer (+2)", "Raise hand (+1)", "Adjustment / deduction",
                "Answered", "Correct", "participation %", "Test"]
        st.dataframe(df[cols], hide_index=True, width="stretch")
        if len(df):
            chart = df[~df["Test"].astype(bool)].set_index("Name")[["Total"]]
            if len(chart):
                st.bar_chart(chart)
        st.caption(f"Total exercises in filter: {n_ex} | "
                   "Total = Submit (+1) + Correct bonus (+1) + Open answer (+2) + "
                   "Raise hand (+1) + Adjustment / deduction (including negative deductions).")
        st.divider()
        st.subheader("Program performance summary & Top 5 by program")
        _render_program_leaderboard(conn, include_test=include_test)
    finally:
        conn.close()


def _page_export(staff):
    st.header("📤 Export")
    conn = _conn()
    try:
        include_test = st.checkbox("Include testing student data", value=False,
                                   key="export_incl_test")
        res = db.responses_all(conn, include_test=include_test)
        ev = db.get_point_events(conn, include_test=include_test)
        hr = db.hand_raises_all(conn, include_test=include_test)
        iss = db.list_issues(conn, include_test=include_test)
        ps = db.points_summary(conn, include_test=include_test)
        ph = db.photos_all(conn, include_test=include_test)
        exercises = db.list_exercises(conn)
        lectures = sorted({str(e["lecture"]) for e in exercises})
        att_tables = {lec: pd.DataFrame(db.lecture_attendance(conn, lec, include_test=include_test))
                      for lec in lectures}
        res_df = pd.DataFrame(res)
        if "handwriting" in res_df.columns or "handwriting_file_id" in res_df.columns:
            hw_flag = pd.Series(False, index=res_df.index)
            if "handwriting" in res_df.columns:
                hw_flag = hw_flag | res_df["handwriting"].notna()
            if "handwriting_file_id" in res_df.columns:
                hw_flag = hw_flag | res_df["handwriting_file_id"].notna()
            res_df["has_handwriting"] = hw_flag
            res_df = res_df.drop(columns=[c for c in ("handwriting", "handwriting_file_id")
                                          if c in res_df.columns])
        sheets = {
            "Responses": res_df,
            "PointEvents": pd.DataFrame(ev),
            "HandRaises": pd.DataFrame(hr),
            "Issues": pd.DataFrame(iss),
            "PointsSummary": pd.DataFrame(ps),
            "Photos": pd.DataFrame(ph),
        }
        for lec, att_df in att_tables.items():
            sheets[f"Attendance_L{lec}"] = att_df
        bio = BytesIO()
        with pd.ExcelWriter(bio, engine="openpyxl") as writer:
            for name, df in sheets.items():
                (df if len(df) else pd.DataFrame({"note": ["empty"]})).to_excel(
                    writer, sheet_name=name[:31], index=False)
        st.download_button(
            "⬇️ Download Excel (all sheets)",
            data=bio.getvalue(),
            file_name="AF5353_inclass_quiz_export.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            type="primary",
        )
        for name, df in sheets.items():
            if len(df):
                st.download_button(f"⬇️ {name}.csv", data=df.to_csv(index=False).encode("utf-8-sig"),
                                   file_name=f"AF5353_{name}.csv", mime="text/csv",
                                   key=f"csv_{name}")
        st.markdown("**Preview: PointsSummary**")
        st.dataframe(pd.DataFrame(ps), hide_index=True, width="stretch")

        st.divider()
        st.subheader("Attendance by lecture — submitted or not (CSV)")
        st.caption("Rows = students; columns = exercises in the selected lecture — 'Yes' if the "
                   "student submitted an answer, 'No' otherwise; plus submitted count and total "
                   "points in that lecture.")
        if lectures:
            sel_lec = st.selectbox("Lecture for attendance CSV", lectures, key="att_lecture")
            att_df = att_tables.get(sel_lec, pd.DataFrame())
            st.dataframe(att_df, hide_index=True, width="stretch")
            st.download_button(
                f"⬇️ Download attendance CSV — Lecture {sel_lec}",
                data=att_df.to_csv(index=False).encode("utf-8-sig"),
                file_name=f"AF5353_attendance_Lecture{sel_lec}.csv",
                mime="text/csv",
                key=f"att_csv_{sel_lec}")
        else:
            st.info("No lectures/exercises found.")
    finally:
        conn.close()


def _page_students(staff):
    st.header("👥 Students")
    conn = _conn()
    try:
        students = db.list_students(conn, include_test=True)
        if not students:
            st.info("No students in the database yet.")
            return
        df = pd.DataFrame(students)
        disp = df.rename(columns={
            "user_id": "Student ID", "salutation": "Salutation", "name": "Name",
            "program": "Program", "email": "Email", "role": "Role",
            "is_test": "Test", "active": "Active"})
        cols = ["Student ID", "Salutation", "Name", "Program", "Email", "Role", "Test", "Active"]
        cols = [c for c in cols if c in disp.columns]
        st.caption("Student information (name, salutation Mr./Ms., program MOF / MAFA, email). "
                   "Students can also update their Salutation / Program / Email in the "
                   "**👤 My information** tab.")
        st.dataframe(disp[cols], hide_index=True, width="stretch")
        st.download_button("⬇️ Download student information CSV",
                           data=disp[cols].to_csv(index=False).encode("utf-8-sig"),
                           file_name="AF5353_students.csv", mime="text/csv",
                           key="dl_students_csv")
        if staff["role"] == "instructor":
            st.markdown("**Edit a student's information (instructor only)**")
            options = {f"{s['user_id']} — {s['name']}": s for s in students}
            sel = st.selectbox("Select student", list(options.keys()), key="edit_stu_sel")
            stu = options[sel]
            c1, c2, c3 = st.columns(3)
            sal_opts = ["Mr.", "Ms."]
            cur_sal = stu.get("salutation") if stu.get("salutation") in sal_opts else None
            new_sal = c1.selectbox("Salutation", sal_opts,
                                   index=(sal_opts.index(cur_sal) if cur_sal else None),
                                   key="edit_stu_sal")
            prog_opts = ["MOF", "MAFA"]
            cur_prog = stu.get("program")
            if cur_prog and cur_prog not in prog_opts:
                prog_opts.append(cur_prog)
            new_prog = c2.selectbox("Program", prog_opts,
                                    index=(prog_opts.index(cur_prog) if cur_prog in prog_opts else None),
                                    key="edit_stu_prog")
            new_email = c3.text_input("Email", value=stu.get("email") or "", key="edit_stu_email")
            if st.button("💾 Save student information", key="edit_stu_save"):
                if not new_sal or not new_prog:
                    st.warning("Please select Salutation and Program.")
                else:
                    db.update_student_profile(conn, stu["user_id"], salutation=new_sal,
                                              program=new_prog, email=new_email)
                    _flash(f"Updated {stu['user_id']} — {stu['name']}.")
                    st.rerun()
    finally:
        conn.close()


def _page_manage(staff):
    st.header("⚙️ Manage")
    conn = _conn()
    try:
        st.subheader("Exercises")
        exercises = db.list_exercises(conn)
        rows = [{"ex_id": e["ex_id"], "lecture": e["lecture"], "order_no": e["order_no"],
                 "title": e["title"], "qtype": e["qtype"],
                 "active": bool(int(e["active"])),
                 "raise_hand_open": bool(int(e["raise_hand_open"]))}
                for e in exercises]
        if rows:
            edited = st.data_editor(
                pd.DataFrame(rows), hide_index=True, width="stretch",
                disabled=["ex_id", "lecture", "order_no", "title", "qtype"],
                column_config={
                    "active": st.column_config.CheckboxColumn("Active (OPEN for students)"),
                    "raise_hand_open": st.column_config.CheckboxColumn("Raise hand open"),
                },
                key="ex_editor")
            if st.button("💾 Save exercise settings"):
                for _, r in edited.iterrows():
                    orig = next(e for e in exercises if e["ex_id"] == r["ex_id"])
                    if bool(r["active"]) != bool(int(orig["active"])):
                        db.set_exercise_flag(conn, r["ex_id"], "active", bool(r["active"]))
                    if bool(r["raise_hand_open"]) != bool(int(orig["raise_hand_open"])):
                        db.set_exercise_flag(conn, r["ex_id"], "raise_hand_open",
                                             bool(r["raise_hand_open"]))
                _flash("Exercise settings saved.")
                st.rerun()
        if st.button("🔄 Load new exercises from data/exercises.json"):
            exs, _ = db.load_exercises_json()
            a, u = db.upsert_exercises(conn, exs, overwrite=False)
            _flash(f"Exercises synced: {a} added (existing kept).")
            st.rerun()

        st.divider()
        st.subheader("Students")
        st.caption("CSV columns: student_id, name, salutation (Mr./Ms.), program (MOF/MAFA), "
                   "email (optional)")
        up = st.file_uploader("Upload students CSV", type=["csv"])
        if up is not None:
            try:
                imp = pd.read_csv(up, dtype=str).fillna("")
                rows_imp = []
                for _, r in imp.iterrows():
                    sid = str(r.get("student_id") or r.get("id") or "").strip()
                    nm = str(r.get("name") or "").strip()
                    em = str(r.get("email") or "").strip() or None
                    sal = str(r.get("salutation") or r.get("title") or "").strip() or None
                    prog = str(r.get("program") or "").strip().upper() or None
                    if sid and nm:
                        rows_imp.append({"student_id": sid, "name": nm, "email": em,
                                         "salutation": sal, "program": prog})
                if st.button(f"Import {len(rows_imp)} students"):
                    a, u = db.upsert_students(conn, rows_imp)
                    _flash(f"Students imported: {a} added, {u} updated.")
                    st.rerun()
            except Exception as exc:
                st.error(f"CSV error: {exc}")
        students = db.list_students(conn, include_test=True)
        if students:
            stdf = pd.DataFrame(students)[["user_id", "salutation", "name", "program",
                                           "email", "role", "is_test"]]
            stdf = stdf.rename(columns={"user_id": "Student ID", "salutation": "Salutation",
                                        "name": "Name", "program": "Program", "email": "Email",
                                        "role": "Role", "is_test": "Test"})
            st.dataframe(stdf, hide_index=True, width="stretch")

        st.divider()
        st.subheader("Testing student")
        st.write("Account: **TEST001** — name **Testing Student** (role `test_student`). "
                 "All data is flagged is_test=1 and excluded from official summaries/exports.")
        if st.button("🧹 Clear all TEST student data (responses, raises, points, issues)"):
            db.clear_test_data(conn)
            _flash("All test data cleared.", "info")
            st.rerun()
    finally:
        conn.close()


def _staff_view(user):
    st.sidebar.markdown(f"**👤 {user['name']}**  \n`{user['user_id']}` — {user['role']}")
    if st.sidebar.button("Logout"):
        st.session_state.user = None
        st.session_state["pending_cookie_delete"] = True
        st.rerun()
    if st.sidebar.button("🔄 Refresh"):
        st.rerun()
    try:
        _c_is = _conn()
        try:
            _n_pending = len(db.list_issues(_c_is, status=["pending", "open"], include_test=False))
            _n_approved = len(db.list_issues(_c_is, status="approved", include_test=False))
        finally:
            _c_is.close()
        if user["role"] == "instructor":
            if _n_pending:
                st.sidebar.warning(f"⏳ Issues waiting your approval: {_n_pending}")
            if _n_approved:
                st.sidebar.caption(f"🟠 Approved (TA to process): {_n_approved}")
            if not _n_pending and not _n_approved:
                st.sidebar.caption("✅ No pending student issues")
        else:
            if _n_approved:
                st.sidebar.warning(f"🟠 Approved issues to process: {_n_approved}")
            if _n_pending:
                st.sidebar.caption(f"⏳ Waiting teacher approval: {_n_pending}")
            if not _n_pending and not _n_approved:
                st.sidebar.caption("✅ No issues to process")
    except Exception:
        pass
    pages = ["✋ Live Queue", "📝 Responses", "⚠️ Issues", "🎁 Manual Award / Deduct",
             "🏆 Points & Leaderboard", "👥 Students", "📤 Export", "📄 Teacher Report",
             "📊 Slide Workbook"]
    if user["role"] == "instructor":
        pages.append("⚙️ Manage")
    page = st.sidebar.radio("Navigation", pages)
    if page == "✋ Live Queue":
        _page_live_queue(user)
    elif page == "📝 Responses":
        _page_responses(user)
    elif page == "⚠️ Issues":
        _page_issues(user)
    elif page == "🎁 Manual Award / Deduct":
        _page_manual_award(user)
    elif page == "🏆 Points & Leaderboard":
        _page_points(user)
    elif page == "👥 Students":
        _page_students(user)
    elif page == "📤 Export":
        _page_export(user)
    elif page == "📄 Teacher Report":
        _page_teacher_report(user)
    elif page == "📊 Slide Workbook":
        _page_workbook(user)
    elif page == "⚙️ Manage":
        _page_manage(user)


# ---------------------------------------------------------------------------
# Login page / router
# ---------------------------------------------------------------------------
def _login_page(lecture, ex_param):
    _render_brand_header(banner_height=230)
    st.caption("In-class quiz · raise-hand queue · points & coin board")
    if ex_param:
        st.info(f"QR target: Lecture {lecture} · Exercise {ex_param} — please sign in.")
    else:
        st.info(f"Lecture {lecture} — Please sign in.")

    tab_student, tab_staff = st.tabs(["👩‍🎓 Student", "👨‍🏫 Instructor / TA"])
    with tab_student:
        with st.form("student_login_form"):
            sid = st.text_input("Student ID", key="login_sid")
            name = st.text_input("Name (as in class roster)", key="login_name")
            ok = st.form_submit_button("Sign in", type="primary")
        if ok:
            conn = _conn()
            try:
                u = db.student_login(conn, sid.strip(), name.strip())
            finally:
                conn.close()
            if u:
                st.session_state.user = _session_user(u)
                st.session_state["pending_cookie"] = _make_login_cookie(
                    {"user_id": u["user_id"], "name": u["name"]})
                st.rerun()
            else:
                st.error("Student ID or name does not match (or not on the class roster). Please check or contact the teacher/TA.")
        with st.expander("🧪 Testing student account"):
            st.write("Student ID: **TEST001** — Name: **Testing Student**")
            st.caption("All activity will be flagged as TEST data and excluded from official points and exports.")
    with tab_staff:
        with st.form("staff_login_form"):
            uid = st.text_input("Staff ID", key="login_staff_id")
            pw = st.text_input("Password", type="password", key="login_staff_pw")
            ok2 = st.form_submit_button("Sign in")
        if ok2:
            conn = _conn()
            try:
                u = db.staff_login(conn, uid.strip(), pw)
            finally:
                conn.close()
            if u:
                st.session_state.user = _session_user(u)
                st.session_state["pending_cookie"] = _make_login_cookie(
                    {"user_id": u["user_id"], "name": u["name"]})
                st.rerun()
            else:
                st.error("Staff ID / password incorrect.")
        with st.expander("Default accounts"):
            st.write(f"Instructor: **{config.DEFAULT_INSTRUCTOR_ID}** / `{config.DEFAULT_STAFF_PASSWORD}`  \n"
                     f"TAs: **{', '.join(config.DEFAULT_TA_IDS)}** / `{config.DEFAULT_STAFF_PASSWORD}`  \n"
                     "Please change the default passwords before production use (users.password_hash in the database).")


def main():
    lecture = str(_qp_value("lecture", config.DEFAULT_LECTURE))
    ex_param = _qp_value("ex", None)

    if "cm" not in st.session_state:
        st.session_state["cm"] = _get_cookie_manager()
    cm = st.session_state.get("cm")

    if st.session_state.pop("pending_cookie_delete", False) and cm is not None:
        try:
            cm.delete(COOKIE_NAME)
        except Exception:
            pass
    pending_cookie = st.session_state.pop("pending_cookie", None)
    if pending_cookie and cm is not None:
        try:
            cm.set(COOKIE_NAME, pending_cookie, path="/",
                   expires_at=datetime.now() + timedelta(days=COOKIE_MAX_AGE_DAYS),
                   same_site="lax")
        except Exception:
            pass

    if "user" not in st.session_state:
        st.session_state.user = None

    # Auto-login from saved cookie (any active role; role verified from DB)
    if st.session_state.user is None:
        ck = _read_cookie_login(cm)
        if ck:
            conn = _conn()
            try:
                u = db.get_user(conn, ck["u"])
            finally:
                conn.close()
            if (u and u["role"] in ("student", "test_student", "instructor", "ta")
                    and int(u["active"])
                    and str(u["name"]).strip().lower() == str(ck["n"]).strip().lower()):
                st.session_state.user = _session_user(u)

    user = st.session_state.user
    if not user:
        _login_page(lecture, ex_param)
        _show_flash()
        return

    # logged in
    _add_back_to_top()
    _render_brand_header(banner_height=130)
    if user["role"] in ("instructor", "ta"):
        _staff_view(user)
        return

    # student / test_student
    st.sidebar.markdown(f"**👤 {_display_name(user)}**  \n`{user['user_id']}` — "
                        f"{'🧪 test_student' if user['role'] == 'test_student' else 'student'}"
                        + (f"  \nProgram: {user.get('program')}" if user.get("program") else "")
                        + (f"  \nEmail: {user.get('email')}" if user.get("email") else ""))
    if st.sidebar.button("Logout"):
        st.session_state.user = None
        st.session_state["pending_cookie_delete"] = True
        st.rerun()
    _install_sound_unlock()
    if user["role"] == "test_student":
        st.sidebar.warning("🧪 Testing student — data flagged as TEST")
    st.sidebar.markdown("---")
    if st.sidebar.button("🔄 Refresh"):
        st.rerun()
    st.sidebar.caption("Your login is remembered on this device.")

    view_options = ["📷 Answer question", "📚 My answers & review",
                    "🪙 My summary & coin board", "👤 My information", "💬 Contact TA",
                    "📊 Slide Workbook", "🏆 Leaderboard"]
    if hasattr(st, "segmented_control"):
        view = st.segmented_control("Student view", view_options, default=view_options[0],
                                    key="student_view")
    else:
        view = st.radio("Student view", view_options, horizontal=True,
                        key="student_view", label_visibility="collapsed")
    if view is None:
        view = view_options[0]

    if view == view_options[0]:
        if ex_param:
            _render_exercise(user, str(ex_param))
        else:
            _render_student_home(user, lecture)
    elif view == view_options[1]:
        _render_student_review(user)
    elif view == view_options[2]:
        _render_student_points(user)
    elif view == view_options[3]:
        _render_student_profile(user)
    elif view == view_options[4]:
        _render_student_issues(user)
    elif view == view_options[5]:
        _render_slide_workbook(user)
    else:
        _render_program_leaderboard_tab(user)


if __name__ == "__main__":
    main()
