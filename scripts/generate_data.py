"""
Collects dashboard data and writes docs/data.json.

Runs on a schedule in GitHub Actions (no home server needed).
Standard library only; GitHub runners include the timezone database.
"""
import json
import os
import socket
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, date, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

OUT = Path(__file__).resolve().parent.parent / "docs" / "data.json"

LAT = float(os.environ.get("WEATHER_LAT", "3.1282952"))     # Kuala Langat area
LON = float(os.environ.get("WEATHER_LON", "101.68548"))
JAKIM_ZONE = os.environ.get("JAKIM_ZONE", "SGR03")
NEWS_RSS_URL = os.environ.get("NEWS_RSS_URL", "")           # optional, set when verified
TIMEOUT = 30

KL = timezone(timedelta(hours=8))
WORLD_ZONES = [
    ("Kuala Lumpur", "Asia/Kuala_Lumpur"),
    ("London", "Europe/London"),
    ("New York", "America/New_York"),
    ("Tokyo", "Asia/Tokyo"),
]

WEATHER_CODES = {
    0: "Cerah", 1: "Kebanyakannya cerah", 2: "Separa berawan", 3: "Berawan",
    45: "Berkabus", 48: "Berkabus", 51: "Gerimis ringan", 53: "Gerimis", 55: "Gerimis lebat",
    61: "Hujan ringan", 63: "Hujan", 65: "Hujan lebat", 80: "Hujan rintik", 81: "Hujan rintik",
    82: "Hujan lebat", 95: "Ribut petir", 96: "Ribut petir", 99: "Ribut petir",
}

MALAY_MONTHS = {
    "jan": 1, "feb": 2, "mac": 3, "apr": 4, "mei": 5, "jun": 6,
    "jul": 7, "ogos": 8, "ogo": 8, "sep": 9, "okt": 10, "nov": 11, "dis": 12,
}


def _ipv4_first(host, port, family=0, type=0, proto=0, flags=0):
    res = _orig_getaddrinfo(host, port, family, type, proto, flags)
    return [r for r in res if r[0] == socket.AF_INET] or res


_orig_getaddrinfo = socket.getaddrinfo


def fetch(url, retries=2):
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers={"User-Agent": "home-display/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                return r.read()
        except OSError:
            if attempt >= retries:
                raise
            time.sleep(3)


def parse_jakim_date(text):
    try:
        d, m, y = text.strip().split("-")
        month = MALAY_MONTHS.get(m.lower()) or int(m)
        return date(int(y), month, int(d))
    except (ValueError, AttributeError):
        return None


MALAY_DAYS = ["Ahd", "Isn", "Sel", "Rab", "Kha", "Jum", "Sab"]


def source_weather():
    url = ("https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s"
           "&current=temperature_2m,weather_code"
           "&hourly=temperature_2m,weather_code"
           "&daily=weather_code,temperature_2m_max,temperature_2m_min"
           "&timezone=Asia%%2FKuala_Lumpur&forecast_days=6" % (LAT, LON))
    raw = json.loads(fetch(url))
    cur = raw["current"]
    now_key = datetime.now(KL).strftime("%Y-%m-%dT%H:00")

    times = raw["hourly"]["time"]
    start = 0
    for i, t in enumerate(times):
        if t >= now_key:
            start = i
            break
    hourly = []
    for i in range(start, min(start + 6, len(times))):
        hourly.append({
            "time": times[i][11:16],
            "temp": round(raw["hourly"]["temperature_2m"][i]),
            "code": raw["hourly"]["weather_code"][i],
        })

    daily = []
    d = raw["daily"]
    today = datetime.now(KL).date()
    for i in range(1, min(6, len(d["time"]))):   # skip today: shown in hero
        day = date.fromisoformat(d["time"][i])
        daily.append({
            "day": MALAY_DAYS[(day.weekday() + 1) % 7],
            "max": round(d["temperature_2m_max"][i]),
            "min": round(d["temperature_2m_min"][i]),
            "code": d["weather_code"][i],
        })

    return {
        "temp": round(cur["temperature_2m"]),
        "code": cur["weather_code"],
        "text": WEATHER_CODES.get(cur["weather_code"], "Tidak diketahui"),
        "max": round(d["temperature_2m_max"][0]),
        "min": round(d["temperature_2m_min"][0]),
        "hourly": hourly,
        "daily": daily,
    }


def source_prayer():
    url = (f"https://www.e-solat.gov.my/index.php?r=esolatApi/takwimsolat"
           f"&period=week&zone={JAKIM_ZONE}")
    data = json.loads(fetch(url))
    today = datetime.now(KL).date()
    row = next((r for r in data.get("prayerTime", [])
                if parse_jakim_date(r.get("date", "")) == today), None)
    if row is None:
        raise RuntimeError("no prayer row for today")
    hhmm = lambda v: str(v)[:5]
    return [
        {"name": "Subuh", "time": hhmm(row["fajr"])},
        {"name": "Syuruk", "time": hhmm(row["syuruk"])},
        {"name": "Zohor", "time": hhmm(row["dhuhr"])},
        {"name": "Asar", "time": hhmm(row["asr"])},
        {"name": "Maghrib", "time": hhmm(row["maghrib"])},
        {"name": "Isyak", "time": hhmm(row["isha"])},
    ]


FUEL_URL = os.environ.get("FUEL_URL", "https://api.data.gov.my/data-catalogue?id=fuelprice")


def source_fuel():
    rows = json.loads(fetch(FUEL_URL))
    if not isinstance(rows, list) or not rows:
        raise RuntimeError("fuel response empty or not a list")
    last = rows[-1]

    def pick(*keys):
        for k in keys:
            if k in last and last[k] is not None:
                return float(last[k])
        return None

    result = {
        "date": str(last.get("date", ""))[:10],
        "ron95": pick("ron95", "RON95"),
        "ron97": pick("ron97", "RON97"),
        "diesel": pick("diesel", "diesel_peninsular", "diesel_semenanjung"),
    }
    if result["ron95"] is None and result["ron97"] is None:
        raise RuntimeError("fuel keys not found: " + ",".join(last.keys()))
    return result


def source_news():
    if not NEWS_RSS_URL:
        return None
    root = ET.fromstring(fetch(NEWS_RSS_URL))
    items = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        if title:
            items.append({"title": title})
        if len(items) == 3:
            break
    return items


def world_times():
    now = datetime.now(timezone.utc)
    return [{"city": c, "time": now.astimezone(ZoneInfo(z)).strftime("%H:%M")}
            for c, z in WORLD_ZONES]


def safe(fn, name, errors):
    try:
        return fn()
    except Exception as exc:
        errors[name] = str(exc)[:200]
        return None


def main():
    errors = {}
    previous = {}
    if OUT.exists():
        try:
            previous = json.loads(OUT.read_text(encoding="utf-8"))
        except ValueError:
            previous = {}

    data = {
        "weather": safe(source_weather, "weather", errors),
        "prayer": safe(source_prayer, "prayer", errors),
        "fuel": safe(source_fuel, "fuel", errors),
        "news": safe(source_news, "news", errors),
        "world": world_times(),
    }
    # Keep the last good value for any source that failed this run.
    for key in ("weather", "prayer", "fuel", "news"):
        if data[key] is None and previous.get(key) is not None:
            data[key] = previous[key]

    now = datetime.now(KL)
    data["updated_at"] = now.isoformat()
    data["errors"] = errors

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"errors": errors, "weather": data["weather"] is not None,
                      "prayer": data["prayer"] is not None}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    socket.getaddrinfo = _ipv4_first
    sys.exit(main())
