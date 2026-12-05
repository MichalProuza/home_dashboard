#!/usr/bin/env python3
"""
Stahuje aktuální hodnoty z veřejné meteostanice Vranov (síť meteo-pocasi.cz,
stanice č. 1916) a ukládá je do data/meteostanice.json.

Portál nemá veřejné API, čte se HTML stránka stanice: blok „Aktuální hodnoty
počasí" (klíč veličiny je v atributu type u .sgraph) a tabulka „Min/max pro
den". Žádné GitHub Secrets nejsou potřeba.

Při chybě stažení nebo parsování zůstávají v souboru poslední známé hodnoty
(workflow si předchozí JSON obnoví z větve data) a nastaví se jen `error`.
"""

import html
import json
import re
import sys
import time
from datetime import datetime, timezone

# Výstupní adresář + atomický zápis; v HD_MODE=local (domácí server) navíc
# načte konfiguraci z ~/.config/home_dashboard/env — proto před čtením os.environ
from hd_common import DATA_DIR, write_json

try:
    import requests
except ImportError:
    print("ERROR: requests není nainstalován. Spusť: pip install requests")
    sys.exit(1)

STATION_NAME = "Vranov"
STATION_URL = "https://www.meteo-pocasi.cz/maps/cz/jihomoravsky/1916-meteostanice-vranov/"

OUTPUT_PATH = DATA_DIR / "meteostanice.json"

RETRIES = 3
BACKOFF_S = 10
TIMEOUT = (10, 20)
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; home-dashboard)"}

# Veličiny, které frontend umí zobrazit (klíče = atribut type na stránce)
NUMERIC_KEYS = (
    "temperature", "temperature_apparent", "dew_point", "humidity",
    "precipitation", "exposure", "pressure", "wind_speed", "wind_gust",
)

BOX_RE = re.compile(
    r'<div class="svalue">([^<]*)</div>'
    r'(?:\s*<div class="smark">.*?</div>)?'
    r'\s*<div class="sgraph" type="([a-z_]+)"',
    re.S,
)
MINMAX_RE = re.compile(
    r'<td class="iconmm ([a-z_]+)">[^<]*</td>\s*<td>([^<]*)</td>\s*<td>([^<]*)</td>'
)


def safe_float(val, default=None):
    try:
        return float(str(val).replace(",", ".").replace("\xa0", "").strip())
    except (TypeError, ValueError):
        return default


def get_with_retry():
    last_exc = None
    for attempt in range(1, RETRIES + 1):
        try:
            res = requests.get(STATION_URL, timeout=TIMEOUT, headers=HEADERS)
            res.raise_for_status()
            res.encoding = "utf-8"
            return res.text
        except requests.RequestException as e:
            last_exc = e
            if attempt < RETRIES:
                wait = BACKOFF_S * attempt
                print(f"Pokus {attempt}/{RETRIES} selhal ({e}), čekám {wait} s…")
                time.sleep(wait)
    raise last_exc


def parse(page: str) -> dict:
    current = {}
    for raw, key in BOX_RE.findall(page):
        raw = html.unescape(raw).strip()
        if key == "wind_direction":
            if raw:
                current[key] = raw            # světová strana česky: S, SV, V, JV, J, JZ, Z, SZ
        elif key in NUMERIC_KEYS:
            val = safe_float(raw)
            if val is not None:
                current[key] = val
    if "temperature" not in current:
        raise ValueError("na stránce stanice chybí teplota (změna HTML?)")

    today = {}
    for key, lo, hi in MINMAX_RE.findall(page):
        if key in NUMERIC_KEYS:
            today[key] = {"min": safe_float(html.unescape(lo)), "max": safe_float(html.unescape(hi))}

    alt = re.search(r'Umístění</div>\s*<div class="cmbtext">\s*(\d+)', page)
    status = re.search(r'class="meteo_status ([a-z_-]+)"', page)
    return {
        "online": (status.group(1) == "online") if status else None,
        "altitude_m": int(alt.group(1)) if alt else None,
        "current": current,
        "today": today,
    }


def load_previous() -> dict:
    try:
        prev = json.loads(OUTPUT_PATH.read_text(encoding="utf-8"))
        return prev if isinstance(prev, dict) else {}
    except (OSError, ValueError):
        return {}


def fetch():
    now_utc = datetime.now(timezone.utc).isoformat()
    try:
        data = parse(get_with_retry())
        output = {
            "updated": now_utc,
            "error": None,
            "station": STATION_NAME,
            "url": STATION_URL,
            **data,
        }
        print(f"✓ {STATION_NAME}: {data['current']}")
    except Exception as e:
        # Poslední známé hodnoty nechat (včetně původního `updated`, ať frontend
        # ukáže jejich skutečné stáří), jen doplnit chybu.
        print(f"ERROR: Stažení meteostanice selhalo: {e}")
        prev = load_previous()
        output = {
            "updated": prev.get("updated") or now_utc,
            "error": f"Stažení meteostanice selhalo: {e}",
            "station": prev.get("station", STATION_NAME),
            "url": STATION_URL,
            "online": prev.get("online"),
            "altitude_m": prev.get("altitude_m"),
            "current": prev.get("current") or {},
            "today": prev.get("today") or {},
        }

    write_json(OUTPUT_PATH, output)
    print(f"✓ Uloženo do {OUTPUT_PATH}  ({now_utc})")


if __name__ == "__main__":
    fetch()
