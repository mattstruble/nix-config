"""Prototype v2: more transparent PIL card, current+hi+lo, condition glyph.

Glyph set branches on day_context's WeatherCondition (the pipeline's own enum,
via the WMO mapping) — sun/moon by day/night, cloud, rain, snow, fog, storm.
Demo numbers come from Open-Meteo for New York through the same provider
vocabulary the pipeline uses; household coordinates were not read.
"""

import json
import os
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from day_context import Location
from day_context.weather import weather_condition_from_wmo

HERE = Path(__file__).parent
PANEL = HERE / "panel-2026-12-12.png"
FONT = os.environ.get("FORECATS_PANEL_FONT")
TZ = ZoneInfo("America/New_York")
LAT, LON = 40.7128, -74.006

# The panel's own weather_words from the prompt record; the glyph follows the
# live condition instead, which is the whole point of an hourly card.
WORDS = "Mainly Clear"


def fetch_now():
    url = (
        f"https://api.open-meteo.com/v1/forecast?latitude={LAT}&longitude={LON}"
        "&current=temperature_2m,weather_code&daily=temperature_2m_max,temperature_2m_min"
        "&timezone=America%2FNew_York&forecast_days=1"
    )
    with urllib.request.urlopen(url, timeout=15) as resp:
        payload = json.load(resp)
    cur = payload["current"]
    daily = payload["daily"]
    return {
        "current_c": cur["temperature_2m"],
        "condition": weather_condition_from_wmo(cur["weather_code"]),
        "high": daily["temperature_2m_max"][0],
        "low": daily["temperature_2m_min"][0],
    }


def rounded_mask(size, radius):
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=radius, fill=255)
    return mask


# ---------------------------------------------------------------- glyphs
# Each glyph draws into a 256x256 RGBA tile; the card scales the tile down.
# Ink colours: warm white for celestial bodies, cool grey for cloud.

_GLYPH = 256
_WARM = (250, 244, 214, 255)
_COOL = (222, 226, 234, 255)
_RAIN = (168, 200, 232, 255)


def _tile():
    return Image.new("RGBA", (_GLYPH, _GLYPH), (0, 0, 0, 0))


def _sun(d, cx, cy, r, colour=_WARM):
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=colour)
    for i in range(8):
        import math

        a = i * math.pi / 4
        x0, y0 = cx + math.cos(a) * r * 1.35, cy + math.sin(a) * r * 1.35
        x1, y1 = cx + math.cos(a) * r * 1.8, cy + math.sin(a) * r * 1.8
        d.line((x0, y0, x1, y1), fill=colour, width=14)


def _moon(d, cx, cy, r, colour=_WARM):
    disc = _tile()
    dd = ImageDraw.Draw(disc)
    dd.ellipse((cx - r, cy - r, cx + r, cy + r), fill=colour)
    bite = _tile()
    ImageDraw.Draw(bite).ellipse((cx - r // 3, cy - int(r * 1.4), cx + int(r * 1.9), cy + int(r * 1.0)), fill=(0, 0, 0, 255))
    alpha = Image.composite(Image.new("L", disc.size, 0), disc.getchannel("A"), bite.getchannel("A"))
    disc.putalpha(alpha)
    d._image.alpha_composite(disc)


def _cloud(d, cx, cy, s, colour=_COOL):
    d.ellipse((cx - s, cy - s * 0.55, cx + s * 0.1, cy + s * 0.55), fill=colour)
    d.ellipse((cx - s * 0.45, cy - s, cx + s * 0.55, cy), fill=colour)
    d.ellipse((cx, cy - s * 0.45, cx + s, cy + s * 0.55), fill=colour)
    d.rectangle((cx - s * 0.6, cy, cx + s * 0.7, cy + s * 0.55), fill=colour)


def _drops(d, cy, colour=_RAIN):
    for i, x in enumerate((96, 128, 160)):
        d.line((x + 6, cy, x - 4, cy + 40), fill=colour, width=12)


def _flakes(d, cy):
    for x in (96, 128, 160):
        d.line((x - 10, cy + 10, x + 10, cy + 30), fill=_COOL, width=8)
        d.line((x - 10, cy + 30, x + 10, cy + 10), fill=_COOL, width=8)
        d.line((x, cy, x, cy + 40), fill=_COOL, width=8)


def _bolt(d, cy):
    d.polygon(((140, cy), (110, cy + 44), (132, cy + 44), (112, cy + 84), (162, cy + 34), (138, cy + 34), (160, cy)), fill=(244, 224, 130, 255))


def _fog(d, cy):
    for i, y in enumerate((cy, cy + 26, cy + 52)):
        d.rounded_rectangle((70 + i * 12, y, 186 - i * 12, y + 14), radius=7, fill=_COOL)


def glyph_tile(condition, daylight):
    """One glyph per WeatherCondition; sun and moon swap with day/night."""
    t = _tile()
    d = ImageDraw.Draw(t)
    match condition.value:
        case "clear":
            _sun(d, 128, 128, 62) if daylight else _moon(d, 128, 128, 70)
        case "mainly-clear":
            if daylight:
                _sun(d, 150, 100, 44)
            else:
                _moon(d, 150, 100, 50)
            _cloud(d, 110, 160, 58)
        case "partly-cloudy":
            if daylight:
                _sun(d, 156, 96, 42)
            else:
                _moon(d, 156, 96, 48)
            _cloud(d, 108, 158, 62)
        case "overcast":
            _cloud(d, 100, 130, 56)
            _cloud(d, 156, 118, 44)
        case "fog":
            _cloud(d, 128, 96, 52)
            _fog(d, 150)
        case "drizzle" | "rain":
            _cloud(d, 128, 100, 60)
            _drops(d, 168)
        case "snow" | "freezing-precipitation":
            _cloud(d, 128, 100, 60)
            _flakes(d, 168)
        case "thunderstorm":
            _cloud(d, 128, 92, 62)
            _bolt(d, 148)
        case _:
            _cloud(d, 128, 128, 60)
    return t


# ---------------------------------------------------------------- card

_TINT_ALPHA = 92  # v1 was 150; the owner asked for more of the picture through


def build_card(panel, now):
    canvas = panel.convert("RGBA")
    w, h = canvas.size
    cw, ch = int(w * 0.38), int(h * 0.36)
    m = int(h * 0.045)
    x0, y0 = m, h - m - ch
    radius = int(ch * 0.14)

    glass = canvas.crop((x0, y0, x0 + cw, y0 + ch)).filter(
        ImageFilter.GaussianBlur(radius=max(6, cw // 40))
    )
    glass = Image.alpha_composite(glass, Image.new("RGBA", (cw, ch), (14, 16, 24, _TINT_ALPHA)))
    canvas.paste(glass, (x0, y0), rounded_mask((cw, ch), radius))

    now_dt = datetime.now(TZ)
    daylight = 7 <= now_dt.hour < 17
    glyph = glyph_tile(now["condition"], daylight)
    gs = int(ch * 0.52)
    glyph = glyph.resize((gs, gs), Image.LANCZOS)
    canvas.paste(glyph, (x0 + int(cw * 0.045), y0 + (ch - gs) // 2), glyph)

    draw = ImageDraw.Draw(canvas)
    f_cur = ImageFont.truetype(FONT, int(ch * 0.30))
    f_mid = ImageFont.truetype(FONT, int(ch * 0.125))
    f_small = ImageFont.truetype(FONT, int(ch * 0.10))
    white = (252, 250, 245, 255)
    dim = (214, 212, 204, 240)

    tx = x0 + int(cw * 0.42)
    ty = y0 + int(ch * 0.12)
    text_right = x0 + cw - int(cw * 0.05)
    avail = text_right - tx

    def fit(text, font, max_w=None):
        """Shrink the font until the line fits the card; never overflow it."""
        limit = avail if max_w is None else max_w
        while draw.textlength(text, font=font) > limit and font.size > 8:
            font = ImageFont.truetype(FONT, font.size - 1)
        return font

    cur = f"{round(now['current_c'])}°"
    draw.text((tx, ty), cur, font=f_cur, fill=white)
    tw = draw.textlength(cur, font=f_cur)
    hi_lo_x = tx + tw + int(cw * 0.05)
    for i, (label, value) in enumerate(
        (("Hi", round(now["high"])), ("Lo", round(now["low"])))
    ):
        line = f"{label} {value}°"
        draw.text(
            (hi_lo_x, ty + int(ch * (0.02 + 0.145 * i))),
            line,
            font=fit(line, f_mid, text_right - hi_lo_x),
            fill=dim,
        )
    draw.text((tx, ty + int(ch * 0.52)), WORDS, font=fit(WORDS, f_mid), fill=white)
    stamp = now_dt.strftime("%a %-d %b  %-I:%M %p")
    draw.text((tx, ty + int(ch * 0.76)), stamp, font=fit(stamp, f_small), fill=dim)

    draw.rounded_rectangle(
        (x0, y0, x0 + cw - 1, y0 + ch - 1), radius=radius, outline=(255, 255, 255, 56), width=2
    )
    return canvas


def main():
    now = fetch_now()
    print(json.dumps({k: str(v) for k, v in now.items()}))
    panel = Image.open(PANEL).convert("RGBA")
    build_card(panel, now).convert("RGB").save(HERE / "composite-pil-v2.png")
    # Glyph strip so the condition set is judgeable without a weather change.
    strip = Image.new("RGBA", (256 * 6, 256), (24, 26, 34, 255))
    for i, cond in enumerate(("clear", "partly-cloudy", "overcast", "rain", "snow", "thunderstorm")):
        strip.alpha_composite(glyph_tile(_FakeCond(cond), True), (i * 256, 0))
    strip.convert("RGB").save(HERE / "glyph-strip.png")


class _FakeCond:
    """glyph_tile branches on .value; give it a bare condition string."""

    def __init__(self, value):
        self.value = value


if __name__ == "__main__":
    main()
