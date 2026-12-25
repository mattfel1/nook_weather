#!/usr/bin/env python3
"""
NookFrame weather server (Python edition)
-----------------------------------------

Serves a 600x800 weather PNG over plain HTTP for the Nook Simple Touch.

Run locally:
    python3 weather-server.py

Deploy to the Pi (after pushing to GitHub):
    pi@raspberrypi:~/nookframe $ curl -o weather-server.py https://raw.githubusercontent.com/mattfel1/nook_weather/main/server/weather-server.py
    pi@raspberrypi:~/nookframe $ sudo systemctl restart nookframe

Point WeatherActivity.IMAGE_URL at:
    http://<this-pi-ip>:8080/weather.png

Toggle layouts in the browser:
    http://<pi>:8080/weather.png?o=portrait
    http://<pi>:8080/weather.png?o=landscape
    http://<pi>:8080/weather.png?o=landscape-preview   (un-rotated, for PC viewing)
"""

import io
import json
import math
import urllib.request
import urllib.parse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from PIL import Image, ImageDraw, ImageFont

# -------- CONFIG ----------------------------------------------------------
PORT = 8080
LAT = 45.406254
LON = -75.729517
LABEL = "Ottawa"

DEFAULT_ORIENTATION = "portrait"        # 'portrait' | 'landscape'
LANDSCAPE_ROTATION = "cw"               # 'cw' | 'ccw'

HOURLY_HOURS = 8                        # how many hours to chart

PANEL_W, PANEL_H = 600, 800             # physical Nook panel

WMO = {
    0: "Clear", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Fog", 48: "Rime fog",
    51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle",
    56: "Frz drizzle", 57: "Frz drizzle",
    61: "Light rain", 63: "Rain", 65: "Heavy rain",
    66: "Freezing rain", 67: "Freezing rain",
    71: "Light snow", 73: "Snow", 75: "Heavy snow", 77: "Snow grains",
    80: "Showers", 81: "Showers", 82: "Heavy showers",
    85: "Snow showers", 86: "Snow showers",
    95: "Thunderstorm", 96: "T-storm + hail", 99: "T-storm + hail",
}

# --------------------------------------------------------------------------

def load_font(size, bold=False):
    paths = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold
            else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf" if bold
            else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    ]
    for p in paths:
        try:
            return ImageFont.truetype(p, size)
        except (OSError, IOError):
            continue
    return ImageFont.load_default()


def text_w(draw, text, font):
    if hasattr(draw, "textbbox"):
        l, t, r, b = draw.textbbox((0, 0), text, font=font)
        return r - l
    return draw.textsize(text, font=font)[0]


def draw_text_centered(draw, x, y, text, font):
    draw.text((x - text_w(draw, text, font) / 2, y), text, fill=0, font=font)


def draw_icon(draw, code, cx, cy, r):
    width = 3
    if code in (0, 1):
        draw.ellipse((cx - r * 0.5, cy - r * 0.5, cx + r * 0.5, cy + r * 0.5),
                     outline=0, width=width)
        for i in range(8):
            a = (i / 8) * math.pi * 2
            x1, y1 = cx + math.cos(a) * r * 0.65, cy + math.sin(a) * r * 0.65
            x2, y2 = cx + math.cos(a) * r * 0.9,  cy + math.sin(a) * r * 0.9
            draw.line((x1, y1, x2, y2), fill=0, width=width)
    elif (71 <= code <= 77) or code in (85, 86):
        _snowflake(draw, cx, cy, r * 0.85, width)
    elif (51 <= code <= 67) or (80 <= code <= 82) or code >= 95:
        _cloud(draw, cx, cy - r * 0.2, r * 0.7, width)
        for i in (-1, 0, 1):
            x1 = cx + i * r * 0.35
            draw.line((x1, cy + r * 0.35, x1 - r * 0.12, cy + r * 0.7),
                      fill=0, width=width)
    else:
        _cloud(draw, cx, cy, r * 0.8, width)


def _snowflake(draw, cx, cy, r, width):
    """Six vertical/diagonal arms, each with two pairs of V branches.
    Small flakes get thinner lines and one branch pair so they don't blob."""
    small = r < 25
    if small:
        width = 2
    branches = ((0.55, 0.35),) if small else ((0.45, 0.32), (0.72, 0.22))
    for i in range(6):
        a = math.pi / 2 + i * math.pi / 3          # start pointing straight up
        ux, uy = math.cos(a), -math.sin(a)
        draw.line((cx, cy, cx + ux * r, cy + uy * r), fill=0, width=width)
        for pos, ln in branches:
            bx, by = cx + ux * r * pos, cy + uy * r * pos
            for side in (-1, 1):
                b = a + side * math.pi / 4
                draw.line((bx, by,
                           bx + math.cos(b) * r * ln, by - math.sin(b) * r * ln),
                          fill=0, width=width)


def _cloud(draw, cx, cy, r, width):
    draw.arc((cx - r * 0.95, cy - r * 0.45, cx - r * 0.05, cy + r * 0.45),
             90, 270, fill=0, width=width)
    draw.arc((cx - r * 0.55, cy - r * 0.8, cx + r * 0.35, cy + r * 0.1),
             180, 342, fill=0, width=width)
    draw.arc((cx + r * 0.05, cy - r * 0.5, cx + r * 0.85, cy + r * 0.3),
             216, 90, fill=0, width=width)


def fetch_weather():
    url = (
        "https://api.open-meteo.com/v1/forecast"
        f"?latitude={LAT}&longitude={LON}"
        "&current=temperature_2m,apparent_temperature,weather_code,"
        "relative_humidity_2m,uv_index"
        "&hourly=temperature_2m,precipitation_probability"
        "&daily=temperature_2m_max,temperature_2m_min,weather_code,"
        "precipitation_probability_max,sunrise,sunset,"
        "snowfall_sum,rain_sum,showers_sum"
        "&forecast_days=3&timezone=auto"
    )
    with urllib.request.urlopen(url, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def fetch_aqi():
    """Fetch US AQI from Open-Meteo's air-quality API. Returns int or None
    on failure — we don't want a flaky AQI endpoint to sink the whole page."""
    try:
        url = (
            "https://air-quality-api.open-meteo.com/v1/air-quality"
            f"?latitude={LAT}&longitude={LON}&current=us_aqi&timezone=auto"
        )
        with urllib.request.urlopen(url, timeout=10) as r:
            data = json.loads(r.read().decode("utf-8"))
        v = data.get("current", {}).get("us_aqi")
        return int(round(v)) if v is not None else None
    except Exception:
        return None


def aqi_font_spec(aqi):
    """Font size + bold for AQI display. Small when air is fine, unmissable
    when it's bad. US AQI scale:
      0-50   Good              -> small
      51-100 Moderate          -> small
      101-150 Sensitive groups -> medium
      151-200 Unhealthy        -> big bold
      201+   Very unhealthy+   -> huge bold
    """
    if aqi is None:      return (20, False)
    if aqi <= 50:        return (20, False)
    if aqi <= 100:       return (24, False)
    if aqi <= 150:       return (34, True)
    if aqi <= 200:       return (42, True)
    return (50, True)


def draw_uv_aqi(draw, cx, baseline_y, uv, aqi, scale=1.0):
    """Draw 'UV n' and optional 'AQI n' side-by-side, bottom-aligned so
    baselines match regardless of font-size difference.

    `scale` shrinks both the UV and AQI fonts proportionally — useful in
    landscape's tighter left column so a big AQI doesn't overflow."""
    uv_size = max(20, int(38 * scale))
    uv_font = load_font(uv_size, bold=True)
    uv_text = f"UV {uv:.0f}"
    uv_w = text_w(draw, uv_text, uv_font)
    uv_asc = uv_font.getmetrics()[0]

    if aqi is None:
        draw.text((cx - uv_w / 2, baseline_y - uv_asc),
                  uv_text, fill=0, font=uv_font)
        return

    aqi_size, aqi_bold = aqi_font_spec(aqi)
    aqi_size = max(16, int(aqi_size * scale))
    aqi_font = load_font(aqi_size, bold=aqi_bold)
    aqi_text = f"AQI {aqi}"
    aqi_w = text_w(draw, aqi_text, aqi_font)
    aqi_asc = aqi_font.getmetrics()[0]

    gap = int(24 * scale)
    total = uv_w + gap + aqi_w
    left = cx - total / 2

    draw.text((left, baseline_y - uv_asc),
              uv_text, fill=0, font=uv_font)
    draw.text((left + uv_w + gap, baseline_y - aqi_asc),
              aqi_text, fill=0, font=aqi_font)


def _amt(v):
    return f"{v:.0f}" if v >= 1 else f"{v:.1f}"


def precip_amount_parts(daily, i):
    """[('4cm', 'snow')], [('6mm', 'rain')], both, or [].
    Open-Meteo gives snowfall in cm and rain/showers in mm."""
    def get(k):
        try:
            return daily[k][i] or 0
        except (KeyError, IndexError):
            return 0
    snow = get("snowfall_sum")
    rain = get("rain_sum") + get("showers_sum")
    parts = []
    if snow >= 0.1:
        parts.append((f"{_amt(snow)}cm", "snow"))
    if rain >= 0.5:
        parts.append((f"{_amt(rain)}mm", "rain"))
    return parts


def precip_lines(daily, i):
    """Lines of runs for the forecast precip slot. A run is ('text', str)
    or ('snow'|'rain', None) for a tiny glyph. With an expected amount the
    chance rides on the first line: 4cm [flake] . 60%. Mixed days put rain
    on a second line. Dry days: '20% precip'."""
    prob = daily["precipitation_probability_max"][i] or 0
    parts = precip_amount_parts(daily, i)
    if not parts:
        return [[("text", f"{prob}% precip")]], False
    lines = [[("text", amt + " "), (kind, None)] for amt, kind in parts]
    lines[0].append(("text", f" \u00B7 {prob}%"))
    return lines, True


def _raindrop(draw, cx, cy, r):
    """Filled teardrop, point up."""
    draw.ellipse((cx - r, cy - r * 0.2, cx + r, cy + r * 1.8), fill=0)
    draw.polygon([(cx, cy - r * 1.6), (cx - r * 0.95, cy + r * 0.6),
                  (cx + r * 0.95, cy + r * 0.6)], fill=0)


def _tiny_flake(draw, cx, cy, r):
    """Six arms with a short fork at each tip; legible at ~16px."""
    for k in range(6):
        a = math.pi / 2 + k * math.pi / 3
        ux, uy = math.cos(a), -math.sin(a)
        tx, ty = cx + ux * r, cy + uy * r
        draw.line((cx, cy, tx, ty), fill=0, width=2)
        mx, my = cx + ux * r * 0.55, cy + uy * r * 0.55
        for side in (-1, 1):
            bb = a + side * math.pi / 4
            draw.line((mx, my, mx + math.cos(bb) * r * 0.4,
                       my - math.sin(bb) * r * 0.4), fill=0, width=1)


def _runs_width(draw, runs, font):
    gw = font.size * 1.1
    return sum(text_w(draw, v, font) if k == "text" else gw for k, v in runs)


def draw_runs(draw, x, y, runs, font):
    """Draw text + glyph runs left-aligned at (x, y)."""
    gw = font.size * 1.1
    asc = font.getmetrics()[0]
    mid = y + asc * 0.58
    for kind, val in runs:
        if kind == "text":
            draw.text((x, y), val, fill=0, font=font)
            x += text_w(draw, val, font)
        else:
            r = font.size * 0.5
            if kind == "snow":
                _tiny_flake(draw, x + gw / 2, mid, r)
            else:
                _raindrop(draw, x + gw / 2, mid - r * 0.35, r * 0.5)
            x += gw


def daily_icon_code(daily, i):
    """Open-Meteo's daily weather_code is the most severe hourly code, and
    any snow code outranks rain, so one snowy hour on a rainy day gives a
    snowflake. Flip snow -> rain when rain clearly dominates. 1cm of snow
    is roughly 1mm of water, so compare rain mm against snow cm."""
    code = daily["weather_code"][i]
    is_snow = (71 <= code <= 77) or code in (85, 86)
    if not is_snow:
        return code
    def get(k):
        try:
            return daily[k][i] or 0
        except (KeyError, IndexError):
            return 0
    snow = get("snowfall_sum")
    rain = get("rain_sum") + get("showers_sum")
    if rain > snow:
        return 63
    return code


def day_hourly_temps(hourly, date_str):
    """The 24 hourly temps for one date (YYYY-MM-DD), Nones dropped."""
    return [t for tm, t in zip(hourly["time"], hourly["temperature_2m"])
            if tm.startswith(date_str) and t is not None]


def draw_sparkline(draw, x, y, w, h, temps, mark_now=False, lo=None, hi=None):
    """Unlabeled midnight-to-midnight temp line. Dots on the high and low
    so you can see when they happen; a dashed tick marks 'now' on today."""
    if len(temps) < 2:
        return
    lo = min(temps) if lo is None else lo
    hi = max(temps) if hi is None else hi
    span = max(hi - lo, 1)
    step = w / (len(temps) - 1)
    pts = [(x + k * step, y + h - (t - lo) / span * h)
           for k, t in enumerate(temps)]
    draw.line(pts, fill=0, width=2, joint="curve")
    for t_target in (max(temps), min(temps)):
        px, py = pts[temps.index(t_target)]
        draw.ellipse((px - 3, py - 3, px + 3, py + 3), fill=0)
    if mark_now:
        now = datetime.now()
        nx = x + (now.hour + now.minute / 60) / 23 * w
        nx = min(max(nx, x), x + w)
        for yy in range(int(y), int(y + h), 4):
            draw.line((nx, yy, nx, yy + 1), fill=0, width=1)


def forecast_temp_range(hourly, daily):
    """Shared lo/hi across the 3 forecast days so sparklines compare."""
    allt = [t for i in range(3)
            for t in day_hourly_temps(hourly, daily["time"][i])]
    return (min(allt), max(allt)) if allt else (None, None)


def day_name(date_str, idx):
    if idx == 0:
        return "Today"
    if idx == 1:
        return "Tmrw"
    return datetime.strptime(date_str, "%Y-%m-%d").strftime("%a")


def time_now_str():
    now = datetime.now()
    return now.strftime("%I:%M%p").lstrip("0").lower()


def fmt_clock(iso):
    """'2026-12-12T07:31' -> '7:31a'"""
    try:
        t = datetime.strptime(iso[:16], "%Y-%m-%dT%H:%M")
    except (TypeError, ValueError):
        return "--"
    h12 = t.hour % 12 or 12
    return f"{h12}:{t.minute:02d}{'a' if t.hour < 12 else 'p'}"


def _sun_glyph(draw, cx, base_y, r, up):
    """Half sun on a horizon line with an up/down arrow above it."""
    draw.line((cx - r * 1.4, base_y, cx + r * 1.4, base_y), fill=0, width=2)
    draw.arc((cx - r, base_y - r, cx + r, base_y + r), 180, 360, fill=0, width=2)
    ay0, ay1 = base_y - r - 2, base_y - r * 2.1
    tip, tail = (ay1, ay0) if up else (ay0, ay1)
    draw.line((cx, ay0, cx, ay1), fill=0, width=2)
    d = 4 if up else -4
    draw.line((cx - 4, tip + d, cx, tip), fill=0, width=2)
    draw.line((cx + 4, tip + d, cx, tip), fill=0, width=2)


def draw_sun_times(draw, cx, y, daily, size=20):
    """Draw '[rise] 7:31a   [set] 4:22p' centered on cx, top at y."""
    try:
        rise = fmt_clock(daily["sunrise"][0])
        sset = fmt_clock(daily["sunset"][0])
    except (KeyError, IndexError):
        return
    f = load_font(size, bold=True)
    asc = f.getmetrics()[0]
    r = size * 0.38
    icon_w = r * 2.8
    pad, gap = 5, size
    w_rise, w_set = text_w(draw, rise, f), text_w(draw, sset, f)
    total = icon_w + pad + w_rise + gap + icon_w + pad + w_set
    x = cx - total / 2
    base = y + asc
    _sun_glyph(draw, x + icon_w / 2, base, r, up=True)
    x += icon_w + pad
    draw.text((x, y), rise, fill=0, font=f)
    x += w_rise + gap
    _sun_glyph(draw, x + icon_w / 2, base, r, up=False)
    x += icon_w + pad
    draw.text((x, y), sset, fill=0, font=f)


def current_hour_index(hourly_times):
    """Find the index in hourly arrays closest to current local time."""
    now = datetime.now()
    target = now.replace(minute=0, second=0, microsecond=0).strftime("%Y-%m-%dT%H")
    for i, t in enumerate(hourly_times):
        if t.startswith(target):
            return i
    return 0


def draw_hourly_chart(draw, x, y, w, h, hourly, start_idx, hours):
    """Temperature line with per-hour value labels + precip probability bars
    along the bottom. Time on the x-axis as 12h am/pm."""
    temps = hourly["temperature_2m"][start_idx : start_idx + hours]
    probs = hourly["precipitation_probability"][start_idx : start_idx + hours]
    times = hourly["time"][start_idx : start_idx + hours]

    temps = [t if t is not None else 0 for t in temps]
    probs = [p if p is not None else 0 for p in probs]

    if len(temps) < 2:
        draw_text_centered(draw, x + w / 2, y + h / 2,
                           "No hourly data", load_font(16))
        return

    pad_left, pad_right = 28, 28
    pad_top, pad_bottom = 18, 26
    bar_band_frac = 0.75                # 100% bar = 75% of plot height
    plot_x0 = x + pad_left
    plot_x1 = x + w - pad_right
    plot_y0 = y + pad_top
    plot_y1 = y + h - pad_bottom
    plot_w = plot_x1 - plot_x0

    tmin, tmax = min(temps), max(temps)
    if tmax - tmin < 4:
        mid = (tmax + tmin) / 2
        tmin, tmax = mid - 2, mid + 2

    # Bars are tall now and may overlap the temp line; the line and labels
    # get a white halo so they stay readable on top of a black bar.
    bar_band_h = bar_band_frac * (plot_y1 - plot_y0)
    line_band_y0 = plot_y0
    line_band_y1 = plot_y1 - 24

    def temp_to_y(t):
        frac = (t - tmin) / (tmax - tmin)
        return line_band_y1 - frac * (line_band_y1 - line_band_y0)

    n = len(temps)
    step = plot_w / (n - 1)

    # Precip bars
    bar_w = step * 0.75
    for i, p in enumerate(probs):
        cx = plot_x0 + i * step
        bh = (p / 100.0) * bar_band_h
        if bh < 1:
            continue
        bx0 = cx - bar_w / 2
        bx1 = cx + bar_w / 2
        by0 = plot_y1 - bh
        by1 = plot_y1
        draw.rectangle((bx0, by0, bx1, by1), fill=0)

    draw.line((plot_x0, plot_y1, plot_x1, plot_y1), fill=0, width=1)

    # Temp line + dots
    pts = [(plot_x0 + i * step, temp_to_y(t)) for i, t in enumerate(temps)]
    for i in range(len(pts) - 1):
        draw.line((pts[i], pts[i + 1]), fill=255, width=9)
    for px, py in pts:
        draw.ellipse((px - 6, py - 6, px + 6, py + 6), fill=255)
    for i in range(len(pts) - 1):
        draw.line((pts[i], pts[i + 1]), fill=0, width=3)
    for px, py in pts:
        draw.ellipse((px - 3, py - 3, px + 3, py + 3), fill=0)

    # Per-hour temperature + precip % labels
    f_val = load_font(12, bold=True)
    f_precip = load_font(11, bold=True)
    for i, (px, py) in enumerate(pts):
        t_label = f"{round(temps[i])}\u00B0"
        tw = text_w(draw, t_label, f_val)
        draw.text((px - tw / 2, py - 18), t_label, fill=0, font=f_val,
                  stroke_width=2, stroke_fill=255)
        p = probs[i]
        if p and p >= 1:
            p_label = f"{int(p)}%"
            pw = text_w(draw, p_label, f_precip)
            bh = (p / 100.0) * bar_band_h
            if bh >= 18:   # tall bar: white label inside, at the bottom
                if pw > bar_w - 2:        # narrow bars (landscape): drop '%'
                    p_label = str(int(p))
                    pw = text_w(draw, p_label, f_precip)
                draw.text((px - pw / 2, plot_y1 - 16),
                          p_label, fill=255, font=f_precip)
            else:
                draw.text((px - pw / 2, plot_y1 - bh - 13),
                          p_label, fill=0, font=f_precip,
                          stroke_width=2, stroke_fill=255)

    # Hour labels along the bottom (12h am/pm) with collision avoidance
    f_hr = load_font(13)

    def fmt_hour(hh24):
        h_ = hh24 % 12 or 12
        return f"{h_}{'a' if hh24 < 12 else 'p'}"

    def lbl(i):
        s = fmt_hour(int(times[i][11:13]))
        return s, text_w(draw, s, f_hr)

    n_labels = len(times)
    min_gap = 6
    last_text, last_w = lbl(n_labels - 1)
    last_left = (plot_x0 + (n_labels - 1) * step) - last_w / 2

    chosen = []
    last_right_drawn = -1e9
    for i in range(n_labels - 1):
        text, lw = lbl(i)
        cx = plot_x0 + i * step
        left = cx - lw / 2
        right = left + lw
        if i == 0:
            chosen.append((left, text))
            last_right_drawn = right
        elif left > last_right_drawn + min_gap and right + min_gap < last_left:
            chosen.append((left, text))
            last_right_drawn = right
    chosen.append((last_left, last_text))

    for left, text in chosen:
        draw.text((left, plot_y1 + 4), text, fill=0, font=f_hr)


# ---------- portrait: 600x800 ---------------------------------------------
def render_portrait(data, aqi=None):
    c, h, d = data["current"], data["hourly"], data["daily"]
    W, H = 600, 800
    img = Image.new("L", (W, H), 255)
    draw = ImageDraw.Draw(img)

    # City tiny top-left, time top-right
    draw.text((6, 4), LABEL, fill=0, font=load_font(20))
    ts = time_now_str()
    f_time = load_font(36, bold=True)
    tw = text_w(draw, ts, f_time)
    draw.text((W - tw - 8, 2), ts, fill=0, font=f_time)

    # Sunrise / sunset in the gap between city and clock
    city_r = 6 + text_w(draw, LABEL, load_font(20))
    draw_sun_times(draw, (city_r + (W - tw - 8)) / 2, 10, d, size=20)

    # --- Current conditions block ---
    draw_icon(draw, c["weather_code"], W / 2 - 200, 155, 55)
    draw_text_centered(draw, W / 2 + 30, 60,
                       f"{round(c['temperature_2m'])}\u00B0",
                       load_font(170, bold=True))
    draw_text_centered(draw, W / 2, 225,
                       WMO.get(c["weather_code"], f"Code {c['weather_code']}"),
                       load_font(32))
    draw_text_centered(
        draw, W / 2, 275,
        f"Feels {round(c['apparent_temperature'])}\u00B0   "
        f"Hum {c['relative_humidity_2m']}%",
        load_font(26),
    )
    uv = c.get("uv_index", 0) or 0
    # UV + AQI on shared baseline so a big AQI grows visibly.
    draw_uv_aqi(draw, W / 2, 353, uv, aqi)

    # --- Hourly chart ---
    start = current_hour_index(h["time"])
    draw_hourly_chart(draw, 20, 370, W - 40, 175, h, start, HOURLY_HOURS)

    # Divider between today (chart is same day) and 2-day forecast
    draw.rectangle((40, 560, W - 40, 562), fill=0)

    # --- 3-day forecast ---
    f_lo, f_hi = forecast_temp_range(h, d)
    col_w = W / 3
    f_max = load_font(38, bold=True)
    f_sep = load_font(28)
    f_min = load_font(24)
    for i in range(3):
        cx = col_w * i + col_w / 2
        draw_text_centered(draw, cx, 580, day_name(d["time"][i], i),
                           load_font(28, bold=True))
        draw_icon(draw, daily_icon_code(d, i), cx - 52, 660, 30)
        draw_sparkline(draw, cx - 12, 638, 88, 44,
                       day_hourly_temps(h, d["time"][i]), mark_now=(i == 0),
                       lo=f_lo, hi=f_hi)

        # Inline max/min: max bigger and sitting higher, min smaller and lower.
        max_txt = f"{round(d['temperature_2m_max'][i])}\u00B0"
        sep_txt = " / "
        min_txt = f"{round(d['temperature_2m_min'][i])}\u00B0"
        w_max = text_w(draw, max_txt, f_max)
        w_sep = text_w(draw, sep_txt, f_sep)
        w_min = text_w(draw, min_txt, f_min)
        total = w_max + w_sep + w_min
        cursor = cx - total / 2
        # Baselines: max sits higher, min sits lower. Pick a common baseline
        # and offset the y coordinates for each so their baselines land
        # visually offset from center.
        y_max = 710              # max drawn higher
        y_sep = 720
        y_min = 728              # min drawn slightly lower
        draw.text((cursor, y_max), max_txt, fill=0, font=f_max)
        cursor += w_max
        draw.text((cursor, y_sep), sep_txt, fill=0, font=f_sep)
        cursor += w_sep
        draw.text((cursor, y_min), min_txt, fill=0, font=f_min)

        lines, has_amt = precip_lines(d, i)
        f_p = load_font(16, bold=has_amt)
        y0 = 770 if len(lines) == 1 else 762
        for j, line in enumerate(lines):
            draw_runs(draw, cx - _runs_width(draw, line, f_p) / 2,
                      y0 + j * 18, line, f_p)

    return img


# ---------- landscape: 800x600 --------------------------------------------
def render_landscape(data, aqi=None):
    c, h, d = data["current"], data["hourly"], data["daily"]
    W, H = 800, 600
    img = Image.new("L", (W, H), 255)
    draw = ImageDraw.Draw(img)

    # City tiny top-left, time top-right
    draw.text((6, 4), LABEL, fill=0, font=load_font(20))
    ts = time_now_str()
    f_time = load_font(36, bold=True)
    tw = text_w(draw, ts, f_time)
    draw.text((W - tw - 8, 2), ts, fill=0, font=f_time)

    # --- LEFT: current conditions ---
    lx = 155
    draw_icon(draw, c["weather_code"], lx, 100, 45)
    draw_text_centered(draw, lx, 155,
                       f"{round(c['temperature_2m'])}\u00B0",
                       load_font(140, bold=True))
    draw_text_centered(draw, lx, 320,
                       WMO.get(c["weather_code"], f"Code {c['weather_code']}"),
                       load_font(26))
    draw_text_centered(
        draw, lx, 365,
        f"Feels {round(c['apparent_temperature'])}\u00B0   "
        f"Hum {c['relative_humidity_2m']}%",
        load_font(22),
    )
    uv = c.get("uv_index", 0) or 0
    # UV + AQI on shared baseline (scaled down for landscape's tighter column)
    draw_uv_aqi(draw, lx, 445, uv, aqi, scale=0.7)

    # Sunrise / sunset under UV/AQI
    draw_sun_times(draw, lx, 490, d, size=22)

    # Divider between left/middle
    draw.rectangle((310, 55, 312, H - 30), fill=0)

    # --- MIDDLE: hourly chart ---
    start = current_hour_index(h["time"])
    draw_hourly_chart(draw, 320, 55, 300, H - 90, h, start, HOURLY_HOURS)

    # Divider middle/right
    draw.rectangle((630, 55, 632, H - 30), fill=0)

    # --- RIGHT: 3-day forecast ---
    f_lo, f_hi = forecast_temp_range(h, d)
    rx = 640
    rw = W - rx - 5
    row_h = (H - 90) / 3
    for i in range(3):
        cy = 55 + row_h * i + row_h / 2
        draw.text((rx + 5, cy - 55), day_name(d["time"][i], i),
                  fill=0, font=load_font(24, bold=True))
        draw_icon(draw, daily_icon_code(d, i), rx + rw - 25, cy - 25, 20)
        draw_sparkline(draw, rx + 8, cy + 58, rw - 20, 22,
                       day_hourly_temps(h, d["time"][i]), mark_now=(i == 0),
                       lo=f_lo, hi=f_hi)
        draw.text((rx + 5, cy - 25),
                  f"{round(d['temperature_2m_max'][i])}\u00B0/"
                  f"{round(d['temperature_2m_min'][i])}\u00B0",
                  fill=0, font=load_font(26, bold=True))
        lines, has_amt = precip_lines(d, i)
        f_p = load_font(16, bold=has_amt)
        for j, line in enumerate(lines):
            draw_runs(draw, rx + 5, cy + 15 + j * 18, line, f_p)

    return img


def rotate_into_panel(landscape_img):
    if LANDSCAPE_ROTATION == "cw":
        return landscape_img.rotate(-90, expand=True)
    return landscape_img.rotate(90, expand=True)


def render(orientation):
    data = fetch_weather()
    aqi = fetch_aqi()
    if orientation == "landscape":
        return rotate_into_panel(render_landscape(data, aqi))
    if orientation == "landscape-preview":
        return render_landscape(data, aqi)
    return render_portrait(data, aqi)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path != "/weather.png":
            self.send_response(404)
            self.end_headers()
            return
        q = urllib.parse.parse_qs(parsed.query)
        orient = (q.get("o", [DEFAULT_ORIENTATION])[0]).lower()
        try:
            img = render(orient)
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            data = buf.getvalue()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except Exception as e:
            print("error:", e)
            self.send_response(500)
            self.end_headers()
            self.wfile.write(str(e).encode("utf-8"))

    def log_message(self, fmt, *args):
        print(f"[{self.log_date_time_string()}] {fmt % args}")


def main():
    server = HTTPServer(("0.0.0.0", PORT), Handler)
    print(f"NookFrame weather server: http://0.0.0.0:{PORT}/weather.png")
    print("  ?o=portrait | ?o=landscape | ?o=landscape-preview")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()


if __name__ == "__main__":
    main()
