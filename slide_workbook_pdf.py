"""Generate the Slide Workbook PDF (student or teacher) from filled workbook entries."""

from __future__ import annotations

import base64
import io
import textwrap
from datetime import date

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.patches import Rectangle
from PIL import Image

plt.rcParams["text.parse_math"] = False

PAGE_W, PAGE_H = 13.333, 7.5
NAVY = "#1f3864"
GOLD = "#B08D57"
TEXT = "#12233f"


def _decode_b64_image(b64):
    try:
        return Image.open(io.BytesIO(base64.b64decode(b64))).convert("RGB")
    except Exception:
        return None


def _fit_value_text(value, w_norm, h_norm, min_font=7.0, max_font=20.0):
    """Return (fontsize, wrapped_text, lines) fitting in a normalized box."""
    text = str(value or "").strip()
    if not text:
        return 12.0, "", []
    w_in = w_norm * PAGE_W
    h_in = h_norm * PAGE_H
    fs = max_font
    while fs >= min_font:
        # approximate characters per line
        char_w = fs * 0.68 / 72.0
        chars = max(4, int(max(0.5, (w_in - 0.08)) / max(0.01, char_w)))
        lines = []
        for para in text.split("\n"):
            lines.extend(textwrap.wrap(para, chars) or [""])
        line_h = fs * 1.18 / 72.0
        if len(lines) * line_h <= max(0.08, h_in - 0.06):
            return fs, "\n".join(lines), lines
        fs -= 0.5
    char_w = min_font * 0.68 / 72.0
    chars = max(4, int(max(0.5, (w_in - 0.08)) / max(0.01, char_w)))
    lines = []
    for para in text.split("\n"):
        lines.extend(textwrap.wrap(para, chars) or [""])
    return min_font, "\n".join(lines[:max(1, int(h_in * 72 / (min_font * 1.18)))]), lines


def build_workbook_pdf(cfg, entries_by_page, user, generated=None) -> bytes:
    generated = generated or date.today().strftime("%d %B %Y")
    entries_by_page = entries_by_page or {}
    pages = cfg.get("pages") or []
    title = cfg.get("title", "Slide Workbook")
    is_staff = str(user.get("role", "")) in ("instructor", "ta")
    sal = str(user.get("salutation") or "").strip()
    full_name = f"{sal} {user.get('name', '')}".strip() or str(user.get("user_id", ""))

    buf = io.BytesIO()
    with PdfPages(buf) as pdf:
        # ---------------- Cover slide ----------------
        fig = plt.figure(figsize=(PAGE_W, PAGE_H))
        fig.add_artist(Rectangle((0, 0), 1, 1, transform=fig.transFigure,
                                 facecolor=NAVY, edgecolor="none", zorder=0))
        fig.add_artist(Rectangle((0.06, 0.155), 0.88, 0.006, transform=fig.transFigure,
                                 facecolor=GOLD, edgecolor="none", zorder=2))
        fig.text(0.06, 0.84, "AF5353 Security Analysis and Portfolio Management",
                 fontsize=25, fontweight="bold", color="white", va="center")
        fig.text(0.06, 0.75, title, fontsize=22, color="#d6e2f3", va="center")
        fig.text(0.06, 0.64, "Teacher's Slide Workbook" if is_staff else "My Slide Workbook",
                 fontsize=17, color=GOLD, va="center", fontweight="bold")
        fig.text(0.06, 0.54, full_name, fontsize=22, fontweight="bold", color="white", va="center")
        fig.text(0.06, 0.46,
                 f"ID: {user.get('user_id', '')}   |   Role: {user.get('role', '')}   |   "
                 f"Pages: {len(pages)}   |   Generated: {generated}",
                 fontsize=12.5, color="#d6e2f3", va="center")
        fig.text(0.06, 0.22, "Slide backgrounds: AF5353 Lecture 1 · Filled answers and images are private to this user",
                 fontsize=10.5, color=GOLD, va="center")
        pdf.savefig(fig)
        plt.close(fig)

        # ---------------- Workbook pages ----------------
        for page in pages:
            bg_path = page.get("background")
            fig = plt.figure(figsize=(PAGE_W, PAGE_H))
            ax_bg = fig.add_axes([0, 0, 1, 1])
            ax_bg.set_xlim(0, 1)
            ax_bg.set_ylim(0, 1)
            ax_bg.axis("off")
            try:
                from pathlib import Path as _P
                bg_file = _P(bg_path)
                if not bg_file.is_absolute():
                    bg_file = _P(__file__).resolve().parent / bg_file
                bg_img = Image.open(bg_file).convert("RGB")
                ax_bg.imshow(bg_img, extent=[0, 1, 0, 1], aspect="auto", zorder=0)
            except Exception:
                fig.text(0.5, 0.5, "(slide background not found)", ha="center", va="center",
                         color="#888888", fontsize=16)
                ax_bg.axis("off")

            entry = entries_by_page.get(page.get("page_id")) or {}
            try:
                import json as _json
                values = _json.loads(entry.get("values_json") or "{}")
            except Exception:
                values = {}

            for field in page.get("fields") or []:
                x = float(field.get("x", 0))
                y = float(field.get("y", 0))
                w = float(field.get("w", 0))
                h = float(field.get("h", 0))
                if field.get("type") == "image":
                    b64 = entry.get("image_b64")
                    img = _decode_b64_image(b64) if b64 else None
                    if img is not None:
                        # white background inside the image slot, then centered image
                        fig.add_artist(Rectangle((x, 1 - y - h), w, h, transform=fig.transFigure,
                                                 facecolor="white", edgecolor="#1f3864",
                                                 linewidth=1.0, zorder=4))
                        iw, ih = img.size
                        w_in = w * PAGE_W
                        h_in = h * PAGE_H
                        ratio = min((w_in - 0.08) / max(1, iw), (h_in - 0.08) / max(1, ih))
                        dw = max(0.01, iw * ratio) / PAGE_W
                        dh = max(0.01, ih * ratio) / PAGE_H
                        left = x + (w - dw) / 2.0
                        bottom = (1 - y - h) + (h - dh) / 2.0
                        ax_img = fig.add_axes([left, bottom, dw, dh], zorder=6)
                        ax_img.imshow(img)
                        ax_img.axis("off")
                    continue

                val = values.get(field.get("id"), "")
                if str(val or "").strip() == "":
                    continue
                fs, wrapped, _ = _fit_value_text(val, w, h)
                if not wrapped:
                    continue
                # Clear inside of the blank box (keep border), then draw text
                pad_x = 0.004
                pad_y = 0.006
                fig.add_artist(Rectangle((x + pad_x, 1 - y - h + pad_y), max(0.005, w - 2 * pad_x),
                                         max(0.005, h - 2 * pad_y), transform=fig.transFigure,
                                         facecolor="white", edgecolor="none", zorder=5))
                n_lines = wrapped.count("\n") + 1
                text_h = n_lines * fs * 1.18 / 72.0 / PAGE_H
                # vertically center for single line; top align for multi-line
                if n_lines == 1:
                    text_y = 1 - y - h / 2.0
                    va = "center"
                else:
                    text_y = 1 - y - 0.018
                    va = "top"
                fig.text(x + 0.008, text_y, wrapped, fontsize=fs, color=TEXT,
                         va=va, ha="left", linespacing=1.18, zorder=7)
            pdf.savefig(fig)
            plt.close(fig)
    return buf.getvalue()
