#!/usr/bin/env python3
"""Generate the ORBITAL Contribution Telemetry SVG from real GitHub contribution data.

Uses only the Python 3 standard library and never needs a personal access token:
1. Primary: GitHub's public profile contributions calendar
   (`https://github.com/users/<username>/contributions`). This is the same data shown on the
   profile page, so it also includes private-contribution *counts* if the profile setting
   "Include private contributions on my profile" is enabled (no repo names/details are exposed).
2. Fallback: GraphQL `contributionCalendar` using the workflow's built-in GITHUB_TOKEN.
   That token can only see PUBLIC contributions, hence it is only a fallback.

Output is deterministic for identical calendar data (no timestamps), so scheduled workflows
never create empty commits when nothing changed. If every data source fails, the existing
SVG is left untouched (last known good graph stays live) and no data is ever fabricated.
"""

from __future__ import annotations

import datetime as dt
import html
from html.parser import HTMLParser
import json
import os
import re
import sys
import urllib.request
from typing import Dict, List, Optional, Tuple

USERNAME = os.environ.get("GITHUB_USERNAME", "SRB114719")
OUTPUT_PATH = os.path.join("assets", "telemetry", "contribution-telemetry.svg")

# 5-step ORBITAL intensity palette:
# Dark Midnight Navy -> Muted Orbital Blue -> Deep Violet -> Luminous Lavender -> Bright Icy Cyan
LEVEL_STYLES: Dict[int, Tuple[str, str]] = {
    0: ("#10192A", "#1E2E47"),
    1: ("#1C3F6E", "#2F619E"),
    2: ("#4C4094", "#6E60BF"),
    3: ("#9B87FF", "#C3B6FF"),
    4: ("#75E6DA", "#C9FAF4"),
}

GRAPHQL_LEVEL_MAP: Dict[str, int] = {
    "NONE": 0,
    "FIRST_QUARTILE": 1,
    "SECOND_QUARTILE": 2,
    "THIRD_QUARTILE": 3,
    "FOURTH_QUARTILE": 4,
}

MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


class _CalendarHTMLParser(HTMLParser):
    """Order-independent HTML parser for GitHub's public contributions calendar."""

    def __init__(self) -> None:
        super().__init__()
        self.cells_by_id: Dict[str, Dict[str, object]] = {}
        self.cells_without_id: List[Dict[str, object]] = []
        self.tooltips_by_for: Dict[str, str] = {}
        self._active_tooltip_for: Optional[str] = None
        self._tooltip_chunks: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        attr_map = {k: (v or "") for k, v in attrs}
        if tag == "td" and "data-date" in attr_map and "data-level" in attr_map:
            date_str = attr_map["data-date"].strip()
            if not re.match(r"^\d{4}-\d{2}-\d{2}$", date_str):
                return
            try:
                level = max(0, min(4, int(attr_map["data-level"].strip())))
            except ValueError:
                level = 0
            cell = {"date": date_str, "level": level, "count": 0}
            cid = attr_map.get("id", "").strip()
            if cid:
                self.cells_by_id[cid] = cell
            else:
                self.cells_without_id.append(cell)
        elif tag == "tool-tip" and "for" in attr_map:
            self._active_tooltip_for = attr_map["for"].strip()
            self._tooltip_chunks = []

    def handle_data(self, data: str) -> None:
        if self._active_tooltip_for is not None:
            self._tooltip_chunks.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "tool-tip" and self._active_tooltip_for is not None:
            text = "".join(self._tooltip_chunks).strip()
            self.tooltips_by_for[self._active_tooltip_for] = text
            self._active_tooltip_for = None
            self._tooltip_chunks = []


def fetch_via_graphql(username: str, token: str) -> Tuple[int, List[Dict[str, object]]]:
    query = """
    query($login: String!) {
      user(login: $login) {
        contributionsCollection {
          contributionCalendar {
            totalContributions
            weeks {
              contributionDays {
                date
                contributionCount
                contributionLevel
              }
            }
          }
        }
      }
    }
    """
    payload = json.dumps({"query": query, "variables": {"login": username}}).encode("utf-8")
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": f"ORBITAL-Contribution-Telemetry/{username}",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        body = json.loads(resp.read().decode("utf-8"))

    cal = body["data"]["user"]["contributionsCollection"]["contributionCalendar"]
    total = int(cal["totalContributions"])
    days: List[Dict[str, object]] = []
    for week in cal["weeks"]:
        for d in week["contributionDays"]:
            days.append(
                {
                    "date": d["date"],
                    "count": int(d["contributionCount"]),
                    "level": GRAPHQL_LEVEL_MAP.get(d["contributionLevel"], 0),
                }
            )
    days.sort(key=lambda item: str(item["date"]))
    if not days:
        raise RuntimeError("GraphQL contributionCalendar returned zero days")
    return total, days


def fetch_via_public_calendar(username: str) -> Tuple[int, List[Dict[str, object]]]:
    url = f"https://github.com/users/{username}/contributions"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"ORBITAL-Contribution-Telemetry/{username}",
            "Accept": "text/html",
            "X-Requested-With": "XMLHttpRequest",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw_html = resp.read().decode("utf-8")

    parser = _CalendarHTMLParser()
    parser.feed(raw_html)

    for cid, cell in parser.cells_by_id.items():
        tip = parser.tooltips_by_for.get(cid, "")
        m = re.search(r"([\d,]+)\s+contributions?\b", tip, re.I)
        if m:
            cell["count"] = int(m.group(1).replace(",", ""))
        else:
            cell["count"] = 0

    all_cells = list(parser.cells_by_id.values()) + parser.cells_without_id
    dedup: Dict[str, Dict[str, object]] = {str(c["date"]): c for c in all_cells}
    days = [dedup[k] for k in sorted(dedup.keys())]
    if len(days) < 350:
        raise RuntimeError(f"Expected ~365 contribution days, parsed {len(days)}")

    header_match = re.search(r"([\d,]+)\s+contributions?\s+in\s+the\s+last\s+year", raw_html, re.I)
    summed = sum(int(d["count"]) for d in days)
    total = int(header_match.group(1).replace(",", "")) if header_match else summed

    # Guard against silent parse breakage if GitHub changes its markup (never publish zeros
    # when GitHub itself reports activity).
    if total > 0 and summed == 0:
        raise RuntimeError("Calendar markup changed: header reports activity but no day counts parsed")
    if summed != total:
        print(f"Warning: header total {total} != summed day counts {summed}", file=sys.stderr)

    return total, days


def fetch_contributions(username: str) -> Tuple[int, List[Dict[str, object]]]:
    try:
        return fetch_via_public_calendar(username)
    except Exception as exc:
        print(f"Public calendar fetch failed ({exc}).", file=sys.stderr)
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token:
        raise RuntimeError("No contribution data source available (public calendar failed, no GITHUB_TOKEN)")
    print("Falling back to GraphQL (public contributions only)...", file=sys.stderr)
    return fetch_via_graphql(username, token)


def organize_weeks(days: List[Dict[str, object]]) -> List[List[Optional[Dict[str, object]]]]:
    """Arrange chronological days into Sunday-anchored columns (7 rows: Sun=0..Sat=6)."""
    weeks: List[List[Optional[Dict[str, object]]]] = []
    current_week: List[Optional[Dict[str, object]]] = [None] * 7

    for idx, item in enumerate(days):
        d_obj = dt.date.fromisoformat(str(item["date"]))
        # Python weekday(): Mon=0..Sun=6 -> convert to Sun=0..Sat=6
        dow = (d_obj.weekday() + 1) % 7
        if idx > 0 and dow == 0:
            weeks.append(current_week)
            current_week = [None] * 7
        current_week[dow] = item

    if any(cell is not None for cell in current_week):
        weeks.append(current_week)

    # Keep most recent 53 week columns so grid fits 900px console width consistently
    if len(weeks) > 53:
        weeks = weeks[-53:]
    return weeks


def build_svg(username: str, total: int, days: List[Dict[str, object]]) -> str:
    weeks = organize_weeks(days)
    num_cols = len(weeks)

    start_date = str(days[0]["date"])
    end_date = str(days[-1]["date"])
    active_days = sum(1 for d in days if int(d["count"]) > 0)
    peak_day = max((int(d["count"]) for d in days), default=0)

    # Grid geometry inside recessed matrix bay (x=24..876, y=48..182)
    cell_w = 11.4
    cell_h = 11.2
    pitch_x = 14.8
    pitch_y = 14.2
    grid_w = (num_cols - 1) * pitch_x + cell_w
    # Center the (weekday-labels + grid) block inside 900px panel
    x0 = round((900.0 - grid_w + 30.0) / 2.0, 1)  # ~74.4 for 53 columns
    y0 = 75.0

    # Compute month label positions (avoid crowding adjacent labels at edges)
    month_labels: List[Tuple[float, str]] = []
    last_month: Optional[int] = None
    last_x = -999.0
    for col_idx, week in enumerate(weeks):
        first_day_in_col: Optional[dt.date] = None
        for cell in week:
            if cell is not None:
                d_obj = dt.date.fromisoformat(str(cell["date"]))
                if d_obj.day <= 7 or col_idx == 0:
                    first_day_in_col = d_obj
                    break
        if first_day_in_col is not None:
            m_num = first_day_in_col.month
            if m_num != last_month:
                mx = round(x0 + col_idx * pitch_x, 1)
                if mx - last_x >= 28.0:
                    month_labels.append((mx, MONTH_NAMES[m_num - 1]))
                    last_x = mx
                last_month = m_num

    month_svg_lines = [
        f'    <text x="{mx:.1f}" y="66">{label}</text>' for mx, label in month_labels
    ]

    # Build day cells
    cell_svg_lines: List[str] = []
    for col_idx, week in enumerate(weeks):
        cx = round(x0 + col_idx * pitch_x, 1)
        for row_idx, cell in enumerate(week):
            if cell is None:
                continue
            cy = round(y0 + row_idx * pitch_y, 1)
            lvl = int(cell["level"])
            cnt = int(cell["count"])
            d_str = html.escape(str(cell["date"]))
            fill_hex, stroke_hex = LEVEL_STYLES.get(lvl, LEVEL_STYLES[0])
            noun = "contribution" if cnt == 1 else "contributions"
            tip = f"{d_str}: {cnt} {noun}" if cnt > 0 else f"{d_str}: No contributions"
            extra_filter = ' filter="url(#peakGlow)"' if lvl == 4 else ""
            cell_svg_lines.append(
                f'    <rect x="{cx:.1f}" y="{cy:.1f}" width="{cell_w}" height="{cell_h}" rx="2.2" '
                f'fill="{fill_hex}" stroke="{stroke_hex}" stroke-width="0.85" '
                f'data-date="{d_str}" data-level="{lvl}"{extra_filter}><title>{tip}</title></rect>'
            )

    # Legend swatches on bottom right
    legend_svg_lines: List[str] = []
    legend_x_start = 768.0
    for lvl in range(5):
        lx = legend_x_start + lvl * 14.0
        fill_hex, stroke_hex = LEVEL_STYLES[lvl]
        legend_svg_lines.append(
            f'    <rect x="{lx:.1f}" y="193.5" width="10" height="10" rx="2" '
            f'fill="{fill_hex}" stroke="{stroke_hex}" stroke-width="0.85" />'
        )

    weekday_x = round(x0 - 10.0, 1)
    safe_user = html.escape(username)
    NL = "\n"

    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 900 224" width="900" height="224" role="img" aria-labelledby="telTitle telDesc">
  <title id="telTitle">ORBITAL — Contribution Telemetry (@{safe_user})</title>
  <desc id="telDesc">GitHub contribution activity heatmap for @{safe_user}: {total} contributions from {start_date} to {end_date} across {active_days} active days.</desc>

  <defs>
    <linearGradient id="telHull" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#0B131F" />
      <stop offset="52%" stop-color="#0D1624" />
      <stop offset="100%" stop-color="#13182D" />
    </linearGradient>

    <radialGradient id="telCyanGlow" cx="15%" cy="25%" r="48%">
      <stop offset="0%" stop-color="#75E6DA" stop-opacity="0.08" />
      <stop offset="100%" stop-color="#0B131F" stop-opacity="0" />
    </radialGradient>

    <radialGradient id="telLavGlow" cx="86%" cy="75%" r="48%">
      <stop offset="0%" stop-color="#B9A5FF" stop-opacity="0.10" />
      <stop offset="100%" stop-color="#13182D" stop-opacity="0" />
    </radialGradient>

    <linearGradient id="telScanBeam" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="#9EDCFF" stop-opacity="0" />
      <stop offset="45%" stop-color="#75E6DA" stop-opacity="0.9" />
      <stop offset="80%" stop-color="#B9A5FF" stop-opacity="0.4" />
      <stop offset="100%" stop-color="#B9A5FF" stop-opacity="0" />
    </linearGradient>

    <pattern id="telGrid" width="45" height="45" patternUnits="userSpaceOnUse">
      <path d="M 45 0 L 0 0 0 45" fill="none" stroke="#24354C" stroke-width="0.75" stroke-opacity="0.42" />
    </pattern>

    <filter id="peakGlow" x="-25%" y="-25%" width="150%" height="150%">
      <feDropShadow dx="0" dy="0" stdDeviation="1.3" flood-color="#75E6DA" flood-opacity="0.45" />
    </filter>

    <clipPath id="telInnerClip">
      <polygon points="15,9 885,9 891,15 891,209 885,215 15,215 9,209 9,15" />
    </clipPath>

    <clipPath id="telDividerClip">
      <rect x="24" y="38" width="852" height="5" />
    </clipPath>
  </defs>

  <!-- Chamfered Outer Console Hull -->
  <polygon points="8,1 892,1 899,8 899,216 892,223 8,223 1,216 1,8" fill="url(#telHull)" stroke="#2A3C55" stroke-width="1.2" />
  <polygon points="8,1 892,1 899,8 899,216 892,223 8,223 1,216 1,8" fill="url(#telCyanGlow)" />
  <polygon points="8,1 892,1 899,8 899,216 892,223 8,223 1,216 1,8" fill="url(#telLavGlow)" />
  <rect x="9" y="9" width="882" height="206" fill="url(#telGrid)" clip-path="url(#telInnerClip)" />

  <!-- Inner Chamfered Technical Border & Center Axis Ticks -->
  <polygon points="15,9 885,9 891,15 891,209 885,215 15,215 9,209 9,15" fill="none" stroke="#3D5270" stroke-width="0.95" stroke-opacity="0.75" />
  <g stroke="#6D86A8" stroke-width="1.15" stroke-opacity="0.8">
    <line x1="450" y1="1" x2="450" y2="9" />
    <line x1="450" y1="215" x2="450" y2="223" />
    <line x1="1" y1="112" x2="9" y2="112" />
    <line x1="891" y1="112" x2="899" y2="112" />
  </g>

  <!-- Chamfered Angular Corner Reticle Markings -->
  <g fill="none" stroke="#9EDCFF" stroke-width="1.55" stroke-opacity="0.86">
    <path d="M 9 25 L 9 15 L 15 9 L 26 9" />
    <path d="M 874 9 L 885 9 L 891 15 L 891 25" />
  </g>
  <g fill="none" stroke="#B9A5FF" stroke-width="1.55" stroke-opacity="0.84">
    <path d="M 9 199 L 9 209 L 15 215 L 26 215" />
    <path d="M 874 215 L 885 215 L 891 209 L 891 199" />
  </g>

  <!-- Subtle Technical Crosshairs (+) -->
  <path d="M256.5 25h6M259.5 22v6 M637.5 25h6M640.5 22v6" fill="none" stroke="#536B8A" stroke-width="0.95" stroke-opacity="0.55" />

  <!-- Top Telemetry Readout Strip -->
  <g font-family="ui-monospace, SFMono-Regular, 'Cascadia Mono', 'Segoe UI Mono', Consolas, 'Liberation Mono', Menlo, monospace" font-size="11" letter-spacing="1.3">
    <text x="26" y="29" fill="#9EDCFF" fill-opacity="0.92">[SYS.03 // ACTIVITY.MATRIX]</text>
    <text x="450" y="28.5" text-anchor="middle" font-size="9.5" letter-spacing="1.2" fill="#6880A0">WINDOW // {start_date} &#x2192; {end_date}</text>
    <circle cx="676" cy="25" r="2.8" fill="#75E6DA" />
    <circle cx="676" cy="25" r="5.4" fill="none" stroke="#75E6DA" stroke-width="0.85" stroke-opacity="0.5">
      <animate attributeName="stroke-opacity" values="0.22;0.75;0.22" dur="4.4s" repeatCount="indefinite" />
    </circle>
    <text x="874" y="29" text-anchor="end" fill="#8EA4C0"><tspan fill="#75E6DA" font-weight="700">{total}</tspan> CONTRIBUTIONS</text>
  </g>

  <!-- Header Divider with Restrained Scanning Light -->
  <line x1="24" y1="40" x2="876" y2="40" stroke="#26374E" stroke-width="1" />
  <g clip-path="url(#telDividerClip)">
    <rect x="380" y="39.2" width="140" height="1.6" rx="0.8" fill="url(#telScanBeam)">
      <animate attributeName="x" values="-150;890" dur="11.5s" repeatCount="indefinite" />
    </rect>
  </g>

  <!-- Recessed Contribution Matrix Viewport -->
  <rect x="24" y="49" width="852" height="133" rx="4" fill="#0A111D" fill-opacity="0.86" stroke="#2B3E58" stroke-width="0.95" />

  <!-- Month Telemetry Axis -->
  <g font-family="ui-monospace, SFMono-Regular, 'Cascadia Mono', Consolas, monospace" font-size="9.5" letter-spacing="0.8" fill="#859BB8">
{NL.join(month_svg_lines)}
  </g>

  <!-- Weekday Telemetry Axis (Mon / Wed / Fri) -->
  <g font-family="ui-monospace, SFMono-Regular, 'Cascadia Mono', Consolas, monospace" font-size="9" letter-spacing="0.8" fill="#5D7494" text-anchor="end">
    <text x="{weekday_x:.1f}" y="{y0 + 1 * pitch_y + 8.5:.1f}">MON</text>
    <text x="{weekday_x:.1f}" y="{y0 + 3 * pitch_y + 8.5:.1f}">WED</text>
    <text x="{weekday_x:.1f}" y="{y0 + 5 * pitch_y + 8.5:.1f}">FRI</text>
  </g>

  <!-- Contribution Cells (53 Weeks x 7 Days) -->
  <g>
{NL.join(cell_svg_lines)}
  </g>

  <!-- Bottom Telemetry Summary & Intensity Scale Legend -->
  <g font-family="ui-monospace, SFMono-Regular, 'Cascadia Mono', Consolas, monospace" font-size="9.5" letter-spacing="1.15" fill="#637B9B">
    <text x="26" y="202">FEED // @{safe_user} &#xB7; AUTO-SYNC</text>
    <text x="450" y="202" text-anchor="middle">ACTIVE_DAYS: <tspan fill="#9EDCFF">{active_days}</tspan> <tspan fill="#485E7C">//</tspan> PEAK_DAY: <tspan fill="#75E6DA">{peak_day}</tspan></text>
    <text x="760" y="202" text-anchor="end">LESS</text>
{NL.join(legend_svg_lines)}
    <text x="874" y="202" text-anchor="end">MORE</text>
  </g>
</svg>
"""
    # Normalize line endings to LF for deterministic cross-platform git diffs
    return svg.replace("\r\n", "\n")


def main() -> int:
    try:
        total, days = fetch_contributions(USERNAME)
        svg_content = build_svg(USERNAME, total, days)
    except Exception as exc:  # noqa: BLE001 - deliberately broad: never clobber a good SVG
        if os.path.isfile(OUTPUT_PATH):
            print(f"WARNING: could not refresh contribution data ({exc}). "
                  f"Keeping existing {OUTPUT_PATH}.", file=sys.stderr)
            return 0
        print(f"ERROR: could not fetch contribution data and no existing SVG found: {exc}", file=sys.stderr)
        return 1
    os.makedirs(os.path.dirname(OUTPUT_PATH), exist_ok=True)
    with open(OUTPUT_PATH, "w", encoding="utf-8", newline="\n") as out:
        out.write(svg_content)
    print(f"Generated {OUTPUT_PATH} for @{USERNAME}: {total} contributions across {len(days)} days.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
