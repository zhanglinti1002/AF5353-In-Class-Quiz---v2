"""Build a student's personal review PDF in a PPT-like slide deck style (16:9).

Structure:
  - Cover / overview slide (student info + total points + list of submitted questions)
  - For every submitted response:
      * one Question slide (question, options/items, my answer, notes, result/points)
      * one slide per uploaded photo
      * one slide for handwriting (if present)
"""

from __future__ import annotations

import base64
import io
import textwrap
from datetime import date

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.patches import Rectangle, FancyBboxPatch
from PIL import Image

plt.rcParams["text.parse_math"] = False   # do not treat $...$ or _ as math text

PAGE_W, PAGE_H = 13.333, 7.5       # 16:9 slide (inches)
NAVY = "#1f3864"
NAVY2 = "#2c4a7d"
GOLD = "#B08D57"
TEXT = "#222222"
GRAY = "#5b6b82"
LIGHT = "#f2f5fa"
LIGHT2 = "#e6edf7"
RED = "#a93226"
GREEN = "#1e8449"


def _wrap(text, width=120):
    text = str(text or "")
    out = []
    for para in text.split("\n"):
        if not para.strip():
            out.append("")
        else:
            out.extend(textwrap.wrap(para, width=width) or [""])
    return "\n".join(out)


def _header(fig, title, tag=None):
    fig.add_artist(Rectangle((0, 1 - 0.92 / PAGE_H), 1, 0.92 / PAGE_H,
                             transform=fig.transFigure, facecolor=NAVY,
                             edgecolor="none", zorder=2))
    fig.add_artist(Rectangle((0, 1 - 0.97 / PAGE_H), 1, 0.05 / PAGE_H,
                             transform=fig.transFigure, facecolor=GOLD,
                             edgecolor="none", zorder=3))
    t = _wrap(title, 78)
    size = 21 if len(t.split("\n")) == 1 and len(t) < 70 else 17
    fig.text(0.04, 1 - 0.48 / PAGE_H, t, color="white", fontsize=size,
             fontweight="bold", va="center", ha="left", zorder=4)
    if tag:
        fig.text(0.96, 1 - 0.48 / PAGE_H, str(tag), color="#d6e2f3",
                 fontsize=11.5, va="center", ha="right", zorder=4)


def _footer(fig, page_no, total_pages):
    fig.add_artist(Rectangle((0.04, 0.50 / PAGE_H), 0.92, 0.008 / PAGE_H,
                             transform=fig.transFigure, facecolor="#d5dce8"))
    fig.text(0.04, 0.28 / PAGE_H, "AF5353 In-Class Quiz — My Answers & Review",
             color=GRAY, fontsize=8.5, va="center")
    fig.text(0.96, 0.28 / PAGE_H, f"Slide {page_no} / {total_pages}",
             color=GRAY, fontsize=8.5, va="center", ha="right")


def _fmt_result(r):
    if r.get("is_correct") == 1:
        return "Correct", GREEN
    if r.get("is_correct") == 0:
        return "Incorrect", RED
    return "Open / pending", GRAY


def _question_text_lines(ex):
    lines = [_wrap(ex.get("question", ""), 100)]
    items = ex.get("items") or []
    if items and ex.get("qtype") in ("tf_multi", "matching", "multi_text"):
        for it in items:
            lines.append("• " + _wrap(it, 98).replace("\n", "\n   "))
    opts = ex.get("options") or []
    if opts and ex.get("qtype") in ("mcq", "multi", "matching", "dropdown"):
        for o in opts:
            lines.append(f"• {o.get('key')}. " + _wrap(o.get("text", ""), 96))
    return "\n".join(lines)


def _decode_image(p):
    try:
        raw = base64.b64decode(p.get("data_b64", ""))
        return Image.open(io.BytesIO(raw)).convert("RGB")
    except Exception:
        return None


def _draw_image_slide(fig, img, box=(0.06, 1.18, 0.88, 5.45)):
    """Place an image centered in the slide area.

    box = (x_fraction, y_top_inches, width_fraction, height_inches).
    """
    if img is None:
        fig.text(0.5, 0.55, "(image could not be displayed)", ha="center",
                 color=GRAY, fontsize=14)
        return
    x_frac, y_top_in, w_frac, h_in = box
    x_in = x_frac * PAGE_W
    w_in = w_frac * PAGE_W
    iw, ih = img.size
    ratio = min(w_in / max(1, iw), h_in / max(1, ih))
    dw = iw * ratio
    dh = ih * ratio
    left_in = x_in + (w_in - dw) / 2.0
    top = y_top_in + (h_in - dh) / 2.0
    bottom = 1.0 - (top + dh) / PAGE_H
    fig.add_artist(Rectangle((left_in / PAGE_W, bottom), dw / PAGE_W, dh / PAGE_H,
                             transform=fig.transFigure, fill=False,
                             edgecolor="#c9d6e8", linewidth=1.0, zorder=3))
    ax = fig.add_axes([left_in / PAGE_W, bottom, dw / PAGE_W, dh / PAGE_H], zorder=5)
    ax.imshow(img)
    ax.axis("off")


def _split_photos(photos):
    """Split photos into uploaded photos and an ordered list of handwriting pages."""
    uploaded, handwriting = [], []
    for p in photos or []:
        fn = str(p.get("filename") or "photo").lower()
        if "handwriting" in fn:
            handwriting.append(p)
        else:
            uploaded.append(p)
    return uploaded, handwriting


def build_review_pdf(user, rows, ex_lookup, photos_lookup, total_points,
                     generated=None, lecture=None) -> bytes:
    """Return PPT-style (16:9) review PDF bytes."""
    generated = generated or date.today().strftime("%d %B %Y")
    base_title = "AF5353 In-Class Quiz — My Answers & Review"
    # Pre-split photos / handwriting per response to compute total slide count
    splits = []
    total_pages = 1
    for r in rows:
        uid = r.get("user_id") or user.get("user_id")
        photos = (photos_lookup or {}).get((r.get("ex_id"), uid), [])
        uploaded, handwritings = _split_photos(photos)
        splits.append((r, uploaded, handwritings))
        total_pages += 1 + len(uploaded) + len(handwritings)

    buf = io.BytesIO()
    page_no = 1
    with PdfPages(buf) as pdf:
        # ================= COVER / OVERVIEW SLIDE =================
        fig = plt.figure(figsize=(PAGE_W, PAGE_H))
        fig.add_artist(Rectangle((0, 0), 1, 1, transform=fig.transFigure,
                                 facecolor=NAVY, edgecolor="none", zorder=0))
        fig.add_artist(Rectangle((0.06, 0.155), 0.88, 0.006 / PAGE_H * PAGE_H,
                                 transform=fig.transFigure, facecolor=GOLD,
                                 edgecolor="none", zorder=2))
        fig.text(0.06, 0.83, "AF5353 In-Class Quiz", fontsize=30,
                 fontweight="bold", color="white", va="center")
        fig.text(0.06, 0.74, "My Answers & Review", fontsize=22,
                 color="#d6e2f3", va="center")
        if lecture is not None:
            fig.text(0.06, 0.675, f"Lecture {lecture}", fontsize=15,
                     color=GOLD, va="center", fontweight="bold")
        sal = str(user.get("salutation") or "").strip()
        full_name = f"{sal} {user.get('name', '')}".strip()
        fig.text(0.06, 0.56, full_name, fontsize=24, fontweight="bold",
                 color="white", va="center")
        prog = user.get("program") or ""
        fig.text(0.06, 0.485, f"Student ID: {user.get('user_id', '')}"
                 + (f"   |   Program: {prog}" if prog else ""),
                 fontsize=13, color="#d6e2f3", va="center")
        fig.text(0.06, 0.425,
                 f"Total points: {total_points}   |   Submitted answers: {len(rows)}   |   Generated: {generated}",
                 fontsize=12, color="#d6e2f3", va="center")

        # right panel: overview of submitted answers
        if rows:
            fig.text(0.55, 0.83, "Submitted questions", fontsize=13,
                     fontweight="bold", color=GOLD, va="center")
            y = 0.765
            for r in rows[:13]:
                title = str(r.get("title", ""))[:40]
                pts = r.get("total_points", 0)
                fig.text(0.55, y, f"Ex {r.get('ex_id', '')}", fontsize=10.5,
                         color="#d6e2f3", va="center", fontweight="bold")
                fig.text(0.615, y, title, fontsize=10.5, color="white", va="center")
                fig.text(0.96, y, f"{pts} pts", fontsize=10.5, color="#d6e2f3",
                         va="center", ha="right")
                y -= 0.042
            if len(rows) > 13:
                fig.text(0.55, y, f"... and {len(rows) - 13} more", fontsize=10,
                         color="#d6e2f3", va="center")
        else:
            fig.text(0.55, 0.68, "No submitted answers yet.", fontsize=13,
                     color="#d6e2f3", va="center")
        pdf.savefig(fig)
        plt.close(fig)

        # ================= PER RESPONSE SLIDES =================
        for r, uploaded, handwritings in splits:
            page_no += 1
            ex = ex_lookup.get(r.get("ex_id")) or {}
            title = f"Exercise {r.get('ex_id', '')} — {r.get('title', '')}"
            tag = f"Lecture {r.get('lecture', '')}  |  {str(r.get('submitted_at', ''))[:16].replace('T', ' ')}"
            fig = plt.figure(figsize=(PAGE_W, PAGE_H))
            _header(fig, title, tag)

            # -------- Question text area (upper part) --------
            fig.text(0.055, 1 - 1.23 / PAGE_H, "QUESTION", fontsize=10.5,
                     fontweight="bold", color=GOLD)
            qtext = _question_text_lines(ex) or "(question text not available)"
            q_lines = _wrap(qtext, 125).split("\n")
            area_h = 3.05
            fs = 15.0
            while len(q_lines) * fs * 1.35 / 72.0 > area_h and fs > 8.5:
                fs -= 0.5
            max_lines = int(area_h / (fs * 1.35 / 72.0))
            shown = q_lines[:max_lines]
            if len(q_lines) > max_lines:
                shown[-1] = shown[-1][:100] + "..."
            fig.text(0.055, 1 - 1.48 / PAGE_H, "\n".join(shown), fontsize=fs,
                     color=TEXT, va="top", linespacing=1.35)

            # -------- Answer box (lower part) --------
            ans_top = 4.62
            ans_bottom = 6.98
            box = FancyBboxPatch((0.05, 1 - ans_bottom / PAGE_H),
                                 0.90, (ans_bottom - ans_top) / PAGE_H,
                                 boxstyle="round,pad=0,rounding_size=0.012",
                                 transform=fig.transFigure, facecolor=LIGHT,
                                 edgecolor="#c9d6e8", linewidth=0.8, zorder=1)
            fig.add_artist(box)
            fig.text(0.07, 1 - (ans_top + 0.20) / PAGE_H, "MY ANSWER", fontsize=10.5,
                     fontweight="bold", color=NAVY, zorder=4)
            result_txt, result_col = _fmt_result(r)
            fig.text(0.93, 1 - (ans_top + 0.20) / PAGE_H,
                     f"{result_txt}   |   {r.get('total_points', 0)} pts",
                     fontsize=11, fontweight="bold", color=result_col,
                     ha="right", va="center", zorder=4)
            ans_text = r.get("answer_text") or "(no text answer)"
            ans_lines = _wrap(ans_text, 118).split("\n")
            notes_text = (r.get("notes") or "").strip()
            note_lines = _wrap(notes_text, 118).split("\n") if notes_text else []
            # fit answer + notes into the box
            a_fs = 13.5
            n_fs = 11.0
            available_h = (ans_bottom - ans_top) - 0.62
            while (len(ans_lines[:10]) * a_fs * 1.35 / 72.0 +
                   (len(note_lines[:6]) * n_fs * 1.35 / 72.0 + (0.38 if note_lines else 0))) > available_h and a_fs > 8.0:
                a_fs -= 0.5
                n_fs = max(7.5, a_fs - 2.0)
            max_ans = max(1, int(available_h / (a_fs * 1.35 / 72.0)) - (len(note_lines[:6]) + (1 if note_lines else 0)) - 0)
            max_ans = min(len(ans_lines), max(2, min(8, max_ans)))
            ans_show = ans_lines[:max_ans]
            if len(ans_lines) > max_ans:
                ans_show[-1] = ans_show[-1][:95] + "..."
            y_cursor = ans_top + 0.48
            fig.text(0.07, 1 - y_cursor / PAGE_H, "\n".join(ans_show), fontsize=a_fs,
                     color=TEXT, va="top", linespacing=1.35, zorder=4)
            y_cursor += len(ans_show) * a_fs * 1.35 / 72.0 + 0.12
            if note_lines:
                if y_cursor < ans_bottom - 0.35:
                    fig.text(0.07, 1 - y_cursor / PAGE_H, "MY NOTES", fontsize=9.5,
                             fontweight="bold", color=NAVY, va="top", zorder=4)
                    y_cursor += 0.22
                    rem_h = ans_bottom - 0.12 - y_cursor
                    max_notes = max(1, min(len(note_lines), int(rem_h / (n_fs * 1.35 / 72.0))))
                    nshow = note_lines[:max_notes]
                    fig.text(0.07, 1 - y_cursor / PAGE_H, "\n".join(nshow),
                             fontsize=n_fs, color="#333333", va="top",
                             linespacing=1.3, style="italic", zorder=4)
            _footer(fig, page_no, total_pages)
            pdf.savefig(fig)
            plt.close(fig)

            # -------- One slide per uploaded photo --------
            n_ph = len(uploaded)
            for i, p in enumerate(uploaded, start=1):
                page_no += 1
                fig = plt.figure(figsize=(PAGE_W, PAGE_H))
                tag = f"{p.get('filename') or 'photo'}  |  {i} of {n_ph}"
                _header(fig, f"Exercise {r.get('ex_id', '')} — Photo {i}", tag)
                _draw_image_slide(fig, _decode_image(p))
                _footer(fig, page_no, total_pages)
                pdf.savefig(fig)
                plt.close(fig)

            # -------- Handwriting slides (one per page) --------
            for hi, hw in enumerate(handwritings, start=1):
                page_no += 1
                fig = plt.figure(figsize=(PAGE_W, PAGE_H))
                suffix = f"Handwriting {hi}" if len(handwritings) > 1 else "Handwriting"
                _header(fig, f"Exercise {r.get('ex_id', '')} — {suffix}",
                        hw.get("filename") or "handwriting.png")
                _draw_image_slide(fig, _decode_image(hw),
                                  box=(0.08, 1.55, 0.84, 4.45))
                _footer(fig, page_no, total_pages)
                pdf.savefig(fig)
                plt.close(fig)
    return buf.getvalue()
