"""Build the teacher-only class report PDF (PPT-like 16:9 slide deck).

Contents:
  - Cover slide
  - Summary table of exercises
  - For each selected exercise:
      * Question + reference answer + teacher's own optional answer (if any)
      * Student responses table (Student ID, Name, Answer, Notes, Result, Points)
      * Teacher uploaded photos (if any)
      * Student uploaded photos (if any)
      * Student handwriting images (if any)
"""

from __future__ import annotations

import io
import math
from datetime import date

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.patches import FancyBboxPatch, Rectangle

import review_pdf as rp

plt.rcParams["text.parse_math"] = False

PAGE_W, PAGE_H = rp.PAGE_W, rp.PAGE_H
NAVY, NAVY2, GOLD = rp.NAVY, rp.NAVY2, rp.GOLD
TEXT, GRAY = rp.TEXT, rp.GRAY
LIGHT, LIGHT2 = rp.LIGHT, rp.LIGHT2
RED, GREEN = rp.RED, rp.GREEN


def _wrap(text, width=110):
    return rp._wrap(text, width)


def _header(fig, title, tag=None):
    fig.add_artist(Rectangle((0, 1 - 0.92 / PAGE_H), 1, 0.92 / PAGE_H,
                             transform=fig.transFigure, facecolor=NAVY,
                             edgecolor="none", zorder=2))
    fig.add_artist(Rectangle((0, 1 - 0.97 / PAGE_H), 1, 0.05 / PAGE_H,
                             transform=fig.transFigure, facecolor=GOLD,
                             edgecolor="none", zorder=3))
    t = _wrap(title, 82)
    size = 20 if len(t.split("\n")) == 1 and len(t) < 74 else 16.5
    fig.text(0.04, 1 - 0.48 / PAGE_H, t, color="white", fontsize=size,
             fontweight="bold", va="center", ha="left", zorder=4)
    if tag:
        fig.text(0.96, 1 - 0.48 / PAGE_H, str(tag), color="#d6e2f3",
                 fontsize=11, va="center", ha="right", zorder=4)


def _footer(fig, page_no, total_pages):
    fig.add_artist(Rectangle((0.04, 0.50 / PAGE_H), 0.92, 0.008 / PAGE_H,
                             transform=fig.transFigure, facecolor="#d5dce8"))
    fig.text(0.04, 0.28 / PAGE_H, "AF5353 In-Class Quiz — Teacher Report (staff only)",
             color=GRAY, fontsize=8.5, va="center")
    fig.text(0.96, 0.28 / PAGE_H, f"Slide {page_no} / {total_pages}",
             color=GRAY, fontsize=8.5, va="center", ha="right")


def _fit_text(fig, text, x, y_top, width_in, height_in, start_size=14, min_size=8,
              color=TEXT, weight="normal", linespacing=1.3):
    """Draw wrapped text in a box, shrinking font until it fits or clips."""
    text = str(text or "")
    if not text.strip():
        return
    chars = max(20, int(width_in * 10.0))
    fs = start_size
    while fs > min_size:
        lines = _wrap(text, chars).split("\n")
        if len(lines) * fs * linespacing / 72.0 <= height_in:
            break
        fs -= 0.5
    lines = _wrap(text, chars).split("\n")
    max_lines = max(1, int(height_in / (fs * linespacing / 72.0)))
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1][:max(10, chars - 6)] + "..."
    fig.text(x / PAGE_W, 1 - y_top / PAGE_H, "\n".join(lines), fontsize=fs,
             color=color, va="top", ha="left", weight=weight, linespacing=linespacing,
             zorder=6)


def _result_text(r):
    if r.get("is_correct") == 1:
        return "Correct", GREEN
    if r.get("is_correct") == 0:
        return "Incorrect", RED
    return "Open / pending", GRAY


def _table_slide(pdf, page_state, headers, rows, col_widths, title, tag=None, subtitle=None):
    fig = plt.figure(figsize=(PAGE_W, PAGE_H))
    _header(fig, title, tag)
    left = 0.42
    top = 1.28
    row_h = 0.46
    header_h = 0.38
    if subtitle:
        fig.text(left / PAGE_W, 1 - 1.08 / PAGE_H, subtitle, fontsize=10.5,
                 color=GRAY, va="center")
    # header background
    total_w = sum(col_widths)
    fig.add_artist(Rectangle((left / PAGE_W, 1 - (top + header_h) / PAGE_H),
                             total_w / PAGE_W, header_h / PAGE_H,
                             transform=fig.transFigure, facecolor=NAVY2,
                             edgecolor="none", zorder=3))
    x = left
    for h, w in zip(headers, col_widths):
        fig.text((x + 0.06) / PAGE_W, 1 - (top + header_h / 2) / PAGE_H, h,
                 fontsize=9.5, color="white", fontweight="bold", va="center", zorder=5)
        x += w
    y = top + header_h
    for ri, row in enumerate(rows):
        if ri % 2 == 1:
            fig.add_artist(Rectangle((left / PAGE_W, 1 - (y + row_h) / PAGE_H),
                                     total_w / PAGE_W, row_h / PAGE_H,
                                     transform=fig.transFigure, facecolor="#f4f7fb",
                                     edgecolor="none", zorder=1))
        x = left
        for ci, (val, w) in enumerate(zip(row, col_widths)):
            txt = str(val or "")
            color = TEXT
            weight = "normal"
            if ci == len(row) - 1 and isinstance(val, tuple):
                txt, color = val
            # wrap cell text to at most 2 lines
            chars = max(8, int(w * 12.0))
            lines = _wrap(txt, chars).split("\n")
            if len(lines) > 2:
                lines = lines[:2]
                lines[1] = lines[1][:max(4, chars - 4)] + "..."
            fig.text((x + 0.06) / PAGE_W, 1 - (y + row_h / 2) / PAGE_H,
                     "\n".join(lines), fontsize=8.8, color=color,
                     fontweight=weight, va="center", zorder=5, linespacing=1.15)
            x += w
        y += row_h
    _footer(fig, page_state[0], page_state[1])
    pdf.savefig(fig)
    plt.close(fig)
    page_state[0] += 1


def build_teacher_report_pdf(exercises, responses_by_ex, photos_lookup, teacher_lookup,
                             total_students=None, lecture=None, include_images=True,
                             generated=None, generated_by=None) -> bytes:
    """Return teacher report PDF bytes.

    exercises: list of exercise dicts in display order.
    responses_by_ex: {ex_id: [response rows]}
    photos_lookup: {(ex_id, user_id): [photo dicts with data_b64, including handwriting photo]}
    teacher_lookup: {ex_id: {"answer_text": str, "photos": [photo dicts with data_b64]}}
    """
    generated = generated or date.today().strftime("%d %B %Y")
    teacher_lookup = teacher_lookup or {}
    photos_lookup = photos_lookup or {}

    # Pre-split photos / handwriting and count slides
    page_total = 1  # cover
    if exercises:
        page_total += max(1, math.ceil(len(exercises) / 14))  # exercise summary table slides
    ex_splits = {}
    for ex in exercises:
        ex_id = str(ex["ex_id"])
        rows = sorted(responses_by_ex.get(ex_id, []), key=lambda r: str(r.get("user_id", "")))
        splits = []
        for r in rows:
            uid = str(r.get("user_id", ""))
            photos = photos_lookup.get((ex_id, uid), [])
            uploaded, handwritings = rp._split_photos(photos)
            splits.append((r, uploaded, handwritings))
        tphotos = (teacher_lookup.get(ex_id) or {}).get("photos") or []
        t_uploaded, t_handwritings = rp._split_photos(tphotos)
        n_table_slides = max(1, math.ceil(len(rows) / 11)) if rows else 0
        page_total += 1 + n_table_slides
        if include_images:
            page_total += len(t_uploaded) + len(t_handwritings)
            for r, uploaded, handwritings in splits:
                page_total += len(uploaded) + len(handwritings)
        ex_splits[ex_id] = (rows, splits, t_uploaded, t_handwritings, n_table_slides)

    buf = io.BytesIO()
    page_state = [1, page_total]
    with PdfPages(buf) as pdf:
        # ================= COVER =================
        fig = plt.figure(figsize=(PAGE_W, PAGE_H))
        fig.add_artist(Rectangle((0, 0), 1, 1, transform=fig.transFigure,
                                 facecolor=NAVY, edgecolor="none", zorder=0))
        fig.add_artist(Rectangle((0.06, 0.155), 0.88, 0.006, transform=fig.transFigure,
                                 facecolor=GOLD, edgecolor="none", zorder=2))
        fig.text(0.06, 0.84, "AF5353 In-Class Quiz", fontsize=32,
                 fontweight="bold", color="white", va="center")
        fig.text(0.06, 0.75, "Teacher Report — Student Answers & Handwriting", fontsize=22,
                 color="#d6e2f3", va="center")
        if lecture is not None:
            fig.text(0.06, 0.66, f"Lecture {lecture}", fontsize=17,
                     color=GOLD, va="center", fontweight="bold")
        n_resp = sum(len(responses_by_ex.get(str(e["ex_id"]), [])) for e in exercises)
        n_students = total_students
        if n_students is None:
            all_ids = set()
            for e in exercises:
                for r in responses_by_ex.get(str(e["ex_id"]), []):
                    all_ids.add(str(r.get("user_id")))
            n_students = len(all_ids)
        fig.text(0.06, 0.53,
                 f"Exercises: {len(exercises)}   |   Responses: {n_resp}   |   "
                 f"Students: {n_students}   |   Generated: {generated}",
                 fontsize=13, color="#d6e2f3", va="center")
        if generated_by:
            fig.text(0.06, 0.46, f"Generated by: {generated_by}", fontsize=12,
                     color="#d6e2f3", va="center")
        fig.text(0.06, 0.22, "STAFF ONLY — contains teacher reference answers, "
                             "student responses, photos and handwriting",
                 fontsize=11.5, color=GOLD, va="center")
        pdf.savefig(fig)
        plt.close(fig)
        page_state[0] += 1

        # ================= EXERCISE SUMMARY TABLE =================
        if exercises:
            summary_rows = []
            for ex in exercises:
                ex_id = str(ex["ex_id"])
                rows = responses_by_ex.get(ex_id, [])
                n = len(rows)
                nc = sum(1 for r in rows if r.get("is_correct") == 1)
                ni = sum(1 for r in rows if r.get("is_correct") == 0)
                np_ = n - nc - ni
                avg = round(sum(int(r.get("total_points") or 0) for r in rows) / n, 2) if n else 0
                summary_rows.append([
                    ex_id, str(ex.get("title", ""))[:42], str(n), str(nc), str(ni),
                    str(np_), str(avg)
                ])
            headers = ["Exercise", "Title", "Resp.", "Correct", "Incorrect", "Open", "Avg pts"]
            widths = [0.9, 5.0, 0.8, 0.95, 1.05, 0.8, 0.95]
            per_slide = 14
            for si in range(0, len(summary_rows), per_slide):
                part = summary_rows[si:si + per_slide]
                title = "Exercise summary"
                if len(summary_rows) > per_slide:
                    title += f" ({si // per_slide + 1}/{math.ceil(len(summary_rows) / per_slide)})"
                _table_slide(pdf, page_state, headers, part, widths, title,
                             tag=f"Lecture {lecture}" if lecture is not None else "All lectures",
                             subtitle=f"Students in class: {total_students if total_students is not None else '—'}")

        # ================= PER EXERCISE =================
        for ex in exercises:
            ex_id = str(ex["ex_id"])
            rows, splits, t_uploaded, t_handwritings, n_table_slides = ex_splits[ex_id]
            ex_title = str(ex.get("title", ""))

            # ---- Question + reference/teacher answer slide ----
            fig = plt.figure(figsize=(PAGE_W, PAGE_H))
            _header(fig, f"Exercise {ex_id} — {ex_title}", f"Lecture {ex.get('lecture', '')}")
            fig.text(0.05, 1 - 1.18 / PAGE_H, "QUESTION", fontsize=10.5,
                     fontweight="bold", color=GOLD)
            qtext = rp._question_text_lines(ex) or "(question text not available)"
            _fit_text(fig, qtext, 0.05 * PAGE_W, 1.42, 6.55, 5.65,
                      start_size=13.0, min_size=8, color=TEXT)

            # right panel
            panel_x = 7.55
            panel_w = 5.25
            fig.add_artist(FancyBboxPatch((panel_x / PAGE_W, 1 - 7.05 / PAGE_H),
                                          panel_w / PAGE_W, 5.65 / PAGE_H,
                                          boxstyle="round,pad=0,rounding_size=0.012",
                                          transform=fig.transFigure, facecolor=LIGHT,
                                          edgecolor="#c9d6e8", linewidth=0.8, zorder=1))
            cy = 1.50
            ref = ex.get("reference_answer") or ex.get("grading_note") or "—"
            fig.text((panel_x + 0.14) / PAGE_W, 1 - cy / PAGE_H, "REFERENCE ANSWER",
                     fontsize=9.5, fontweight="bold", color=NAVY, va="top")
            cy += 0.24
            ref_lines = _wrap(ref, 68).split("\n")
            max_ref_lines = 10
            if len(ref_lines) > max_ref_lines:
                ref_lines = ref_lines[:max_ref_lines]
                ref_lines[-1] = ref_lines[-1][:60] + "..."
            fig.text((panel_x + 0.14) / PAGE_W, 1 - cy / PAGE_H, "\n".join(ref_lines),
                     fontsize=9.2, color=TEXT, va="top", linespacing=1.3)
            cy += len(ref_lines) * 9.2 * 1.3 / 72.0 + 0.22

            tsol = teacher_lookup.get(ex_id) or {}
            tans = (tsol.get("answer_text") or "").strip()
            if tans:
                fig.text((panel_x + 0.14) / PAGE_W, 1 - cy / PAGE_H,
                         "TEACHER'S ANSWER / NOTES (STAFF ONLY)",
                         fontsize=9.5, fontweight="bold", color=NAVY, va="top")
                cy += 0.24
                t_lines = _wrap(tans, 68).split("\n")
                rem = max(2, int((6.85 - cy) / (9.2 * 1.3 / 72.0)) - 2)
                if len(t_lines) > rem:
                    t_lines = t_lines[:rem]
                    t_lines[-1] = t_lines[-1][:60] + "..."
                fig.text((panel_x + 0.14) / PAGE_W, 1 - cy / PAGE_H,
                         "\n".join(t_lines), fontsize=9.2, color=TEXT, va="top",
                         linespacing=1.3)
                cy += len(t_lines) * 9.2 * 1.3 / 72.0 + 0.18

            stats = f"Responses: {len(rows)} / {total_students if total_students is not None else '—'}"
            if rows:
                nc = sum(1 for r in rows if r.get("is_correct") == 1)
                ni = sum(1 for r in rows if r.get("is_correct") == 0)
                stats += f"   |   Correct: {nc}   Incorrect: {ni}   Open: {len(rows) - nc - ni}"
            fig.text((panel_x + 0.14) / PAGE_W, 1 - 6.78 / PAGE_H, stats,
                     fontsize=9.5, fontweight="bold", color=GREEN if rows else GRAY)
            _footer(fig, page_state[0], page_state[1])
            pdf.savefig(fig)
            plt.close(fig)
            page_state[0] += 1

            # ---- Student response table slides ----
            if rows:
                headers = ["Student ID", "Name", "Answer / Notes", "Result", "Pts", "Attach"]
                widths = [1.0, 1.35, 6.05, 0.95, 0.5, 1.3]
                per_slide = 11
                for si in range(0, len(rows), per_slide):
                    part = splits[si:si + per_slide]
                    trows = []
                    for r, uploaded, handwritings in part:
                        ans = str(r.get("answer_text") or "(no answer)")
                        note = str(r.get("notes") or "").strip()
                        if note:
                            ans += " | Notes: " + note
                        res_txt, _ = _result_text(r)
                        att = []
                        if uploaded:
                            att.append(f"{len(uploaded)} photo")
                        if handwritings:
                            att.append(f"handwriting ({len(handwritings)} page" + ("s" if len(handwritings) != 1 else "") + ")")
                        trows.append([
                            r.get("user_id", ""), r.get("student_name", ""), ans,
                            res_txt, str(r.get("total_points", 0)),
                            ", ".join(att) or "—"
                        ])
                    ptitle = f"Exercise {ex_id} — Student Responses"
                    if len(rows) > per_slide:
                        ptitle += f" ({si // per_slide + 1}/{math.ceil(len(rows) / per_slide)})"
                    _table_slide(pdf, page_state, headers, trows, widths, ptitle,
                                 tag=f"{len(rows)} responses",
                                 subtitle=f"{ex_title}")

            # ---- Teacher photos + handwriting ----
            if include_images:
                for i, p in enumerate(t_uploaded, start=1):
                    fig = plt.figure(figsize=(PAGE_W, PAGE_H))
                    _header(fig, f"Exercise {ex_id} — Teacher Photo {i}",
                            p.get("filename") or "teacher photo")
                    rp._draw_image_slide(fig, rp._decode_image(p), box=(0.08, 1.35, 0.84, 4.85))
                    _footer(fig, page_state[0], page_state[1])
                    pdf.savefig(fig)
                    plt.close(fig)
                    page_state[0] += 1
                for ti, thw in enumerate(t_handwritings, start=1):
                    fig = plt.figure(figsize=(PAGE_W, PAGE_H))
                    suffix = f"Teacher Handwriting {ti}" if len(t_handwritings) > 1 else "Teacher Handwriting"
                    _header(fig, f"Exercise {ex_id} — {suffix}",
                            thw.get("filename") or "teacher handwriting")
                    rp._draw_image_slide(fig, rp._decode_image(thw),
                                         box=(0.08, 1.45, 0.84, 4.65))
                    _footer(fig, page_state[0], page_state[1])
                    pdf.savefig(fig)
                    plt.close(fig)
                    page_state[0] += 1

            # ---- Student photos and handwriting ----
            if include_images:
                for r, uploaded, handwritings in splits:
                    uid = str(r.get("user_id", ""))
                    who = f"{uid} {r.get('student_name', '')}".strip()
                    for i, p in enumerate(uploaded, start=1):
                        fig = plt.figure(figsize=(PAGE_W, PAGE_H))
                        _header(fig, f"Exercise {ex_id} — {who} — Photo {i}",
                                p.get("filename") or "photo")
                        rp._draw_image_slide(fig, rp._decode_image(p),
                                             box=(0.08, 1.35, 0.84, 4.85))
                        _footer(fig, page_state[0], page_state[1])
                        pdf.savefig(fig)
                        plt.close(fig)
                        page_state[0] += 1
                    for hi, hw in enumerate(handwritings, start=1):
                        fig = plt.figure(figsize=(PAGE_W, PAGE_H))
                        suffix = f"Handwriting {hi}" if len(handwritings) > 1 else "Handwriting"
                        _header(fig, f"Exercise {ex_id} — {who} — {suffix}",
                                hw.get("filename") or "handwriting.png")
                        rp._draw_image_slide(fig, rp._decode_image(hw),
                                             box=(0.08, 1.45, 0.84, 4.65))
                        _footer(fig, page_state[0], page_state[1])
                        pdf.savefig(fig)
                        plt.close(fig)
                        page_state[0] += 1

    return buf.getvalue()
