"""Coin board SVG: 160 coins — grey = not yet earned, gold = earned (1 coin = 1 point)."""

from __future__ import annotations

WIDTH, HEIGHT = 760, 560
COLS, ROWS = 16, 10
TOTAL_COINS = COLS * ROWS  # 160


def _coin(cx, cy, r, idx, earned):
    if earned:
        fill, stroke, ring, text_col, label = "#F7C948", "#B0812A", "#E2A72E", "#7A5200", "$1"
    else:
        fill, stroke, ring, text_col, label = "#E7EBF2", "#C4CEDB", "#D5DDE8", "#A3AFBF", "$"
    fs = max(8, min(11, int(r * 0.70)))
    return (
        f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="{fill}" '
        f'stroke="{stroke}" stroke-width="1.4"/>'
        f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{max(2, r-3):.1f}" fill="none" '
        f'stroke="{ring}" stroke-width="1.0"/>'
        f'<text x="{cx:.1f}" y="{cy + fs*0.35:.1f}" text-anchor="middle" '
        f'font-family="Arial, Helvetica, sans-serif" font-weight="bold" '
        f'font-size="{fs}" fill="{text_col}">{label}</text>'
    )


def coin_bottle_svg(points: int, width: int = WIDTH, height: int = HEIGHT,
                    title: str | None = None) -> str:
    """Return an SVG string of a 160-coin board; first `points` coins are gold."""
    points = max(0, int(points or 0))
    title = title or "My Coin Board"
    n_gold = min(points, TOTAL_COINS)
    extra = points - n_gold

    r = 15.0
    x0 = width / 2 - (COLS - 1) * 38.0 / 2
    y0 = 136.0
    coins = []
    for i in range(TOTAL_COINS):
        row = i // COLS
        col = i % COLS
        cx = x0 + col * 38.0
        cy = y0 + row * 37.0
        coins.append(_coin(cx, cy, r, i, i < n_gold))
    coins_svg = "\n  ".join(coins)

    # progress bar
    bar_x, bar_y, bar_w, bar_h = 80.0, 62.0, 600.0, 10.0
    frac = (n_gold / TOTAL_COINS) if TOTAL_COINS else 0.0
    gold_w = max(0.0, bar_w * frac)
    progress = (
        f'<rect x="{bar_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" rx="5" '
        f'fill="#E3E8F0"/>'
    )
    if gold_w > 0:
        progress += (
            f'<rect x="{bar_x}" y="{bar_y}" width="{gold_w:.1f}" height="{bar_h}" rx="5" '
            f'fill="#E8B93A"/>'
        )
    earned_txt = f"{n_gold} / {TOTAL_COINS} coins earned"
    if extra > 0:
        earned_txt += f"  (+{extra} extra points)"
    total_txt = f"Total: {points} point{'s' if points != 1 else ''}"

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">
  <rect x="0" y="0" width="{width}" height="{height}" fill="#FFFFFF"/>
  <rect x="24" y="18" width="{width-48}" height="{height-36}" rx="18" fill="#F8FAFD" stroke="#D9E2EE" stroke-width="1.5"/>
  <text x="{width/2:.0f}" y="42" text-anchor="middle" font-family="Georgia, 'Times New Roman', serif" font-size="21" font-weight="bold" fill="#1f3864">{title}</text>
  {progress}
  <text x="{bar_x}" y="92" text-anchor="start" font-family="Arial, Helvetica, sans-serif" font-size="12.5" fill="#5b6b82">{earned_txt}</text>
  <text x="{bar_x + bar_w}" y="92" text-anchor="end" font-family="Arial, Helvetica, sans-serif" font-size="12.5" fill="#5b6b82">Each coin = 1 point</text>
  {coins_svg}
  <text x="{width/2:.0f}" y="{height - 18}" text-anchor="middle" font-family="Arial, Helvetica, sans-serif" font-size="15" font-weight="bold" fill="#1f3864">{total_txt}</text>
</svg>'''


if __name__ == "__main__":
    import sys
    from pathlib import Path
    pts = int(sys.argv[1]) if len(sys.argv) > 1 else 27
    out = Path(__file__).resolve().parent.parent / "qr_codes" / f"coin_board_example_{pts}.svg"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(coin_bottle_svg(pts), encoding="utf-8")
    print("saved:", out)
