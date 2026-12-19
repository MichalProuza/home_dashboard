#!/usr/bin/env python3
"""
Dlouhodobá historie domácího serveru — vybrané hodnoty z JSON do SQLite.

Runner (run.py) po každém úspěšném stažení zavolá record() a export():
  • record  přečte hotový JSON zdroje z HD_DATA_DIR a uloží vybrané číselné
            hodnoty jako vzorky (metrika, čas, hodnota) do SQLite,
  • export  spočítá denní souhrny a zapíše je do HD_DATA_DIR/history.json —
            frontend ho čte stejnou cestou jako ostatní data
            (/api/data/history.json, žádná změna v Cloudflare).

Databáze: $HD_HOME/history.sqlite (jinak HD_HISTORY_DB). Nic tajného v ní
není a smazat ji lze kdykoli — jen se tím ztratí historie.

Metriky mají tvar „zdroj:zařízení:veličina", např. netatmo:Indoor:CO2,
growatt:TPJ5CMF0AZ:today_kwh, meteostanice::temperature, tuya:Brána:open.
Čas vzorku je čas měření (Netatmo time_utc), jinak `updated` z JSON;
opakované čtení stejných dat se tak neuloží dvakrát.

Denní souhrny (history.json, den podle Europe/Prague):
  • čítače, které se o půlnoci nulují (výroba FVE dnes, srážky dnes):
    maximum dne bez vzorků z prvních 30 min (data těsně po půlnoci ještě
    bývají za včerejšek),
  • ostatní: min / max / průměr.

Zpětné naplnění z historie větve „data" (červen–prosinec 2026):
  git fetch origin data && python3 scripts/local/history.py import-git

Použití:
  history.py record [zdroj…]      uloží aktuální JSON (výchozí všechny)
  history.py export               přepočítá history.json
  history.py import-git [--ref R] naimportuje všechny verze z větve data
  history.py metrics              přehled metrik (počet, rozsah)
  history.py show METRIKA [--days N]  denní souhrny jedné metriky
"""

import argparse
import json
import logging
import os
import sqlite3
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import hd_common  # noqa: E402

PRAGUE = ZoneInfo("Europe/Prague")
REPO_DIR = Path(__file__).resolve().parent.parent.parent
DATA_DIR = hd_common.local_data_dir()
DB_PATH = Path(os.environ.get("HD_HISTORY_DB", "").strip() or hd_common.HD_HOME / "history.sqlite").expanduser()
EXPORT_NAME = "history.json"
EXPORT_DAYS = 800          # víc než 2 roky → srovnání s loňskem
COUNTER_SKIP_MIN = 30      # čítače: ignorovat vzorky z prvních 30 min dne

RECORDED = ["netatmo", "growatt", "meteostanice", "tuya"]

NETATMO_KEYS = {"Temperature", "Humidity", "CO2", "Noise", "Pressure", "Rain",
                "sum_rain_1", "sum_rain_24", "WindStrength", "GustStrength"}
GROWATT_KEYS = {"solar_w", "battery_pct", "battery_w", "grid_w", "load_w",
                "today_kwh", "total_kwh", "today_export_kwh", "today_import_kwh"}
METEO_KEYS = {"temperature", "temperature_apparent", "dew_point", "humidity",
              "precipitation", "exposure", "pressure", "wind_speed", "wind_gust"}
# Veličiny, které se o půlnoci nulují — za den se bere maximum
COUNTERS = {"today_kwh", "today_export_kwh", "today_import_kwh", "sum_rain_24", "precipitation"}
# Do history.json nepatří (stav brány / kumulativní součet za celou dobu)
NOT_EXPORTED = {"open", "total_kwh", "Rain", "sum_rain_1"}

log = logging.getLogger("runner.history")


# ── Extrakce vzorků z JSON ───────────────────────────────────────────────────

def _ts(value):
    if isinstance(value, (int, float)) and value > 1e9:
        return int(value)
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return int((dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp())


def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _clean(name) -> str:
    return str(name or "").strip().replace(":", "-")


def extract(source: str, doc: dict) -> list:
    """[(metrika, unix čas, hodnota)] z jednoho JSON zdroje."""
    if not isinstance(doc, dict):
        return []
    updated = _ts(doc.get("updated"))
    out = []

    if source == "netatmo":
        for mod in doc.get("modules") or []:
            data = mod.get("data") or {}
            name = _clean(mod.get("name"))
            ts = _ts(data.get("time_utc")) or updated
            for key in NETATMO_KEYS & data.keys():
                if ts and (v := _num(data[key])) is not None:
                    out.append((f"netatmo:{name}:{key}", ts, v))
        # 24h historie hluku (30min průměry) patří hlavní stanici — té s Noise.
        # Netatmo začíná mřížku pokaždé jinde, proto zaokrouhlit na 30 min,
        # jinak by se tytéž body z každého stažení uložily znovu.
        noisy = next((_clean(m.get("name")) for m in doc.get("modules") or []
                      if "Noise" in (m.get("data") or {})), None)
        if noisy:
            for p in doc.get("noise") or []:
                if (ts := _ts(p.get("t"))) and (v := _num(p.get("v"))) is not None:
                    out.append((f"netatmo:{noisy}:Noise", (ts + 900) // 1800 * 1800, v))

    elif source == "growatt" and updated:
        # `soc` (24h historie baterie) se skládá z našich vlastních stažení —
        # ta už jsou uložená jako battery_pct, proto se neimportuje
        for plant in doc.get("plants") or []:
            for dev in plant.get("devices") or []:
                if dev.get("type") == "other":
                    continue
                sn = _clean(dev.get("sn") or dev.get("name"))
                for key in GROWATT_KEYS & dev.keys():
                    v = _num(dev[key])
                    if v is None:
                        continue
                    if key == "grid_w" and dev.get("grid_direction") == "import":
                        v = -v  # kladné = přetok do sítě, záporné = odběr
                    out.append((f"growatt:{sn}:{key}", updated, v))

    elif source == "meteostanice" and updated:
        cur = doc.get("current") or {}
        for key in METEO_KEYS & cur.keys():
            if (v := _num(cur[key])) is not None:
                out.append((f"meteostanice::{key}", updated, v))

    elif source == "tuya" and updated:
        for dev in doc.get("devices") or []:
            if dev.get("online") and isinstance(dev.get("gate_open"), bool):
                out.append((f"tuya:{_clean(dev.get('device_name'))}:open", updated, float(dev["gate_open"])))

    return out


# ── Databáze ─────────────────────────────────────────────────────────────────

def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB_PATH, timeout=30)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("""CREATE TABLE IF NOT EXISTS samples (
        metric TEXT NOT NULL,
        ts     INTEGER NOT NULL,      -- unix čas měření
        day    TEXT NOT NULL,         -- YYYY-MM-DD v Europe/Prague
        tod    INTEGER NOT NULL,      -- minuty od místní půlnoci
        value  REAL NOT NULL,
        PRIMARY KEY (metric, ts)
    ) WITHOUT ROWID""")
    db.execute("CREATE INDEX IF NOT EXISTS samples_day ON samples (day)")
    return db


def insert(db, samples) -> int:
    rows = []
    for metric, ts, value in samples:
        local = datetime.fromtimestamp(ts, PRAGUE)
        rows.append((metric, ts, local.date().isoformat(), local.hour * 60 + local.minute, value))
    before = db.total_changes
    db.executemany("INSERT OR IGNORE INTO samples VALUES (?, ?, ?, ?, ?)", rows)
    return db.total_changes - before


def record(sources=None) -> int:
    """Uloží aktuální JSON zadaných zdrojů; vrací počet nových vzorků."""
    sources = [s for s in (sources or RECORDED) if s in RECORDED]
    if not sources:
        return 0
    with connect() as db:
        n = 0
        for src in sources:
            try:
                doc = json.loads((DATA_DIR / f"{src}.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            n += insert(db, extract(src, doc))
    return n


# ── Export denních souhrnů ───────────────────────────────────────────────────

def _r(v):
    return None if v is None else round(v, 2)


def build_export(db, today: date = None) -> dict:
    today = today or datetime.now(PRAGUE).date()
    first = (today - timedelta(days=EXPORT_DAYS - 1)).isoformat()
    row = db.execute("SELECT MIN(day) FROM samples WHERE day >= ?", (first,)).fetchone()
    start = date.fromisoformat(row[0]) if row and row[0] else today
    days = [(start + timedelta(days=i)).isoformat() for i in range((today - start).days + 1)]
    index = {d: i for i, d in enumerate(days)}

    series = {}
    query = """SELECT metric, day, MIN(value), MAX(value), AVG(value),
                      MAX(CASE WHEN tod >= ? THEN value END)
               FROM samples WHERE day >= ? GROUP BY metric, day"""
    for metric, day, vmin, vmax, vavg, vcount in db.execute(query, (COUNTER_SKIP_MIN, days[0])):
        key = metric.rsplit(":", 1)[-1]
        if key in NOT_EXPORTED or day not in index:
            continue
        i = index[day]
        if key in COUNTERS:
            s = series.setdefault(metric, {"kind": "counter", "v": [None] * len(days)})
            s["v"][i] = _r(vcount)
        else:
            s = series.setdefault(metric, {"kind": "gauge", "min": [None] * len(days),
                                           "max": [None] * len(days), "avg": [None] * len(days)})
            s["min"][i], s["max"][i], s["avg"][i] = _r(vmin), _r(vmax), _r(vavg)

    return {
        "updated": datetime.now(timezone.utc).isoformat(),
        "error": None,
        "days": days,
        "series": dict(sorted(series.items())),
    }


def export() -> Path:
    with connect() as db:
        doc = build_export(db)
    path = DATA_DIR / EXPORT_NAME
    hd_common.write_json(path, doc)
    return path


def update(sources) -> None:
    """Vstup pro runner: record + export, nikdy nevyhazuje."""
    try:
        n = record(sources)
        if n:
            export()
    except Exception:
        log.exception("historie: uložení selhalo")


# ── Import z větve data ──────────────────────────────────────────────────────

def import_git(ref: str, repo: Path) -> int:
    """Projde všechny verze JSON ve větvi `ref` (git cat-file --batch) a uloží je."""
    total = 0
    with connect() as db:
        for src in RECORDED:
            shas = subprocess.run(
                ["git", "-C", str(repo), "log", "--format=%H", ref, "--", f"{src}.json"],
                capture_output=True, text=True, check=True).stdout.split()
            if not shas:
                print(f"{src}: v {ref} nic")
                continue
            batch = "".join(f"{sha}:{src}.json\n" for sha in shas).encode()
            proc = subprocess.run(["git", "-C", str(repo), "cat-file", "--batch"],
                                  input=batch, capture_output=True, check=True)
            out, pos, added = proc.stdout, 0, 0
            while pos < len(out):
                nl = out.index(b"\n", pos)
                header = out[pos:nl].split()
                pos = nl + 1
                if len(header) < 3 or header[1] != b"blob":
                    continue  # „missing" apod.
                size = int(header[2])
                blob = out[pos:pos + size]
                pos += size + 1
                try:
                    added += insert(db, extract(src, json.loads(blob)))
                except ValueError:
                    continue
            db.commit()
            print(f"{src}: {len(shas)} verzí, {added} nových vzorků")
            total += added
    return total


# ── CLI ──────────────────────────────────────────────────────────────────────

def cmd_metrics():
    with connect() as db:
        rows = db.execute("""SELECT metric, COUNT(*), MIN(day), MAX(day)
                             FROM samples GROUP BY metric ORDER BY metric""").fetchall()
    if not rows:
        print(f"Databáze {DB_PATH} je prázdná.")
    for metric, n, d0, d1 in rows:
        print(f"{metric:45} {n:8}  {d0} – {d1}")
    return 0


def cmd_show(metric, days):
    with connect() as db:
        doc = build_export(db)
    s = doc["series"].get(metric)
    if not s:
        print(f"Metrika {metric} v souhrnech není (viz `history.py metrics`).")
        return 1
    for i in range(max(0, len(doc["days"]) - days), len(doc["days"])):
        if s["kind"] == "counter":
            vals = f"{s['v'][i]}"
        else:
            vals = f"min {s['min'][i]}  max {s['max'][i]}  prům {s['avg'][i]}"
        print(f"{doc['days'][i]}  {vals}")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_rec = sub.add_parser("record")
    p_rec.add_argument("sources", nargs="*")
    sub.add_parser("export")
    p_imp = sub.add_parser("import-git")
    p_imp.add_argument("--ref", default="origin/data")
    p_imp.add_argument("--repo", default=str(REPO_DIR))
    sub.add_parser("metrics")
    p_show = sub.add_parser("show")
    p_show.add_argument("metric")
    p_show.add_argument("--days", type=int, default=14)
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if args.cmd == "record":
        print(f"nových vzorků: {record(args.sources or None)}")
        return 0
    if args.cmd == "export":
        print(f"zapsáno: {export()}")
        return 0
    if args.cmd == "import-git":
        n = import_git(args.ref, Path(args.repo))
        print(f"celkem nových vzorků: {n}; zapsáno: {export()}")
        return 0
    if args.cmd == "metrics":
        return cmd_metrics()
    return cmd_show(args.metric, args.days)


if __name__ == "__main__":
    sys.exit(main())
