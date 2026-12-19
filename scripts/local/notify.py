#!/usr/bin/env python3
"""
Upozornění domácího serveru — hlídá JSON z HD_DATA_DIR a posílá push zprávy.

Volá ho runner (run.py) po každém 10min slotu; nic nestahuje, jen čte hotové
JSON soubory, takže ho lze kdykoli spustit i ručně.

Pravidla (prahy v ~/.config/home_dashboard/env, hodnota `off` pravidlo vypne):
  • brána / garáž otevřená déle než NOTIFY_GATE_MIN minut (tuya.json),
    připomenutí po NOTIFY_GATE_REPEAT_MIN, po zavření zpráva „zavřeno" —
    VE VÝCHOZÍM STAVU VYPNUTO, zapíná se číslem, např. NOTIFY_GATE_MIN=15
    (a pak NOTIFY_WATCH_SOURCES=tuya netatmo, aby se Tuya stahovala častěji),
  • CO2 nad NOTIFY_CO2_PPM (netatmo.json),
  • hluk nad NOTIFY_NOISE_DB (netatmo.json: aktuální hodnota a 30min průměry
    z historie od minulého stažení),
  • předpověď mrazu: minimum dnes/zítra ≤ NOTIFY_FROST_C (weather.json),
  • baterie FVE ≤ NOTIFY_BATTERY_PCT (growatt.json),
  • akce ve škole zítra — jednou denně od NOTIFY_SCHOOL_HOUR (school_calendar.json).

Každé pravidlo hlásí jen změnu stavu (začátek), ne každý běh; CO2, baterie
a mráz mají hysterezi, aby kolem prahu nekmitaly. Ze zastaralých dat se
neupozorňuje. V nočním klidu NOTIFY_QUIET (výchozí 22–7) se neurgentní zprávy
odloží na ráno — brána a garáž chodí vždy.

Kanály (stačí jeden, lze oba): ntfy (NTFY_TOPIC, volitelně NTFY_SERVER,
NTFY_TOKEN) a Pushover (PUSHOVER_TOKEN + PUSHOVER_USER). Bez kanálu je modul
vypnutý a runner se chová jako dřív.

Aby bylo upozornění na CO2 včas, runner při zapnutých upozorněních
stahuje NOTIFY_WATCH_SOURCES (výchozí netatmo) navíc každých
NOTIFY_WATCH_EVERY_MIN minut (výchozí 30) — nad rámec rozvrhu pickWorkflows().

Stav (co už bylo ohlášeno) je v HD_STATE_DIR/notify.json.

Použití:
  notify.py test              pošle zkušební zprávu
  notify.py check [--dry-run] vyhodnotí pravidla (--dry-run nic neodešle ani neuloží)
  notify.py status            vypíše nastavení a aktivní upozornění
"""

import argparse
import fcntl
import json
import logging
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import hd_common  # noqa: E402

PRAGUE = ZoneInfo("Europe/Prague")
DATA_DIR = hd_common.local_data_dir()
STATE_DIR = hd_common.local_state_dir()
STATE_FILE = STATE_DIR / "notify.json"
HTTP_TIMEOUT_S = 15

log = logging.getLogger("runner.notify")

DEFAULTS = {
    "NTFY_SERVER": "https://ntfy.sh",
    "NOTIFY_GATE_MIN": "off",
    "NOTIFY_GATE_REPEAT_MIN": "120",
    "NOTIFY_CO2_PPM": "1500",
    "NOTIFY_NOISE_DB": "65",
    "NOTIFY_FROST_C": "0",
    "NOTIFY_BATTERY_PCT": "15",
    "NOTIFY_SCHOOL_HOUR": "18",
    "NOTIFY_QUIET": "22-7",
    "NOTIFY_WATCH_SOURCES": "netatmo",
    "NOTIFY_WATCH_EVERY_MIN": "30",
}
NOISE_HYST = 10     # dB pod prahem
NOISE_WINDOW_S = 3600  # historie hluku: body za poslední hodinu
CO2_HYST = 200       # ppm pod prahem, než se upozornění „odjistí"
BATTERY_HYST = 10    # % nad prahem
FROST_HYST = 1.0     # °C nad prahem
# Starší data se nevyhodnocují (minuty) — rozvrh mimo ráno je 2 h + rezerva
MAX_AGE_MIN = {"tuya": 180, "netatmo": 180, "growatt": 180, "weather": 360,
               "school_calendar": 48 * 60}


# ── Konfigurace ──────────────────────────────────────────────────────────────

def load_config() -> dict:
    """Výchozí hodnoty < soubor env < proměnné prostředí. Prázdná hodnota = výchozí."""
    cfg = dict(DEFAULTS)
    if hd_common.check_env_file() is None:
        text = hd_common.ENV_FILE.read_text(encoding="utf-8")
        cfg.update({k: v for k, v in hd_common.parse_env_file(text).items() if v != ""})
    for key in list(DEFAULTS) + ["NTFY_TOPIC", "NTFY_TOKEN", "PUSHOVER_TOKEN", "PUSHOVER_USER"]:
        if os.environ.get(key, "").strip():
            cfg[key] = os.environ[key].strip()
    return cfg


def enabled(cfg: dict) -> bool:
    return bool(cfg.get("NTFY_TOPIC") or (cfg.get("PUSHOVER_TOKEN") and cfg.get("PUSHOVER_USER")))


def num(cfg: dict, key: str):
    """Číselný práh, nebo None když je pravidlo vypnuté (`off`) či hodnota nesmyslná."""
    raw = str(cfg.get(key, "")).strip().lower().replace(",", ".")
    if raw in ("", "off", "ne", "no", "false"):
        return None
    try:
        return float(raw)
    except ValueError:
        log.warning("%s=%r není číslo — pravidlo vypnuto", key, cfg.get(key))
        return None


def in_quiet(cfg: dict, now: datetime) -> bool:
    raw = str(cfg.get("NOTIFY_QUIET", "")).strip().lower()
    if raw in ("", "off"):
        return False
    try:
        start, end = (int(x) for x in raw.split("-"))
    except ValueError:
        return False
    h = now.astimezone(PRAGUE).hour
    return (start <= h < end) if start <= end else (h >= start or h < end)


def watch_sources(when: datetime, cfg: dict = None) -> list:
    """Zdroje, které má runner v tomto slotu stáhnout navíc kvůli upozorněním."""
    cfg = cfg or load_config()
    every = num(cfg, "NOTIFY_WATCH_EVERY_MIN")
    if not enabled(cfg) or not every or every < 10:
        return []
    local = when.astimezone(PRAGUE)
    if (local.hour * 60 + local.minute) // 10 * 10 % int(every):
        return []
    return str(cfg.get("NOTIFY_WATCH_SOURCES", "")).replace(",", " ").split()


# ── Odesílání ────────────────────────────────────────────────────────────────

def _post(url: str, data: bytes, headers: dict) -> None:
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as resp:
        resp.read()


def send(cfg: dict, title: str, message: str, urgent: bool = False, tag: str = "") -> bool:
    """Pošle zprávu všemi nastavenými kanály; True když aspoň jeden uspěl."""
    ok = False
    if cfg.get("NTFY_TOPIC"):
        body = {"topic": cfg["NTFY_TOPIC"], "title": title, "message": message,
                "priority": 4 if urgent else 3}
        if tag:
            body["tags"] = [tag]
        headers = {"Content-Type": "application/json"}
        if cfg.get("NTFY_TOKEN"):
            headers["Authorization"] = f"Bearer {cfg['NTFY_TOKEN']}"
        try:
            _post(cfg["NTFY_SERVER"].rstrip("/") + "/", json.dumps(body).encode("utf-8"), headers)
            ok = True
        except (urllib.error.URLError, OSError, ValueError) as e:
            log.warning("ntfy: odeslání selhalo: %s", e)
    if cfg.get("PUSHOVER_TOKEN") and cfg.get("PUSHOVER_USER"):
        form = urllib.parse.urlencode({
            "token": cfg["PUSHOVER_TOKEN"], "user": cfg["PUSHOVER_USER"],
            "title": title, "message": message, "priority": 1 if urgent else 0,
        }).encode("utf-8")
        try:
            _post("https://api.pushover.net/1/messages.json", form,
                  {"Content-Type": "application/x-www-form-urlencoded"})
            ok = True
        except (urllib.error.URLError, OSError, ValueError) as e:
            log.warning("Pushover: odeslání selhalo: %s", e)
    return ok


# ── Pomocníky pro pravidla ───────────────────────────────────────────────────

def parse_iso(s):
    try:
        dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def load(name: str, now: datetime):
    """JSON zdroje, nebo None když chybí, je rozbitý nebo starší než MAX_AGE_MIN."""
    try:
        doc = json.loads((DATA_DIR / f"{name}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    updated = parse_iso(doc.get("updated")) if isinstance(doc, dict) else None
    if updated is None or now - updated > timedelta(minutes=MAX_AGE_MIN[name]):
        return None
    doc["_updated"] = updated
    return doc


def cz(value, digits=0) -> str:
    """Číslo po česku: desetinná čárka, skutečné mínus."""
    return f"{value:.{digits}f}".replace(".", ",").replace("-", "−")


def fmt_min(minutes: float) -> str:
    m = int(round(minutes))
    return f"{m} min" if m < 90 else f"{m // 60} h {m % 60:02d} min"


class Cond:
    """Stav jednoho hlídaného jevu. active=None znamená „nevím" (stará data) — nic se nemění."""

    def __init__(self, key, active, title="", message="", urgent=False, tag="",
                 resolved=None, repeat_min=0):
        self.key, self.active, self.title, self.message = key, active, title, message
        self.urgent, self.tag, self.resolved, self.repeat_min = urgent, tag, resolved, repeat_min


# ── Pravidla ─────────────────────────────────────────────────────────────────

def rule_gate(cfg, state, now):
    limit = num(cfg, "NOTIFY_GATE_MIN")
    doc = load("tuya", now)
    if limit is None or doc is None:
        return []
    since_map = state.setdefault("open_since", {})
    out = []
    for dev in doc.get("devices") or []:
        name = str(dev.get("device_name") or "").strip() or "Senzor"
        key = f"gate:{name}"
        if not dev.get("online"):
            continue  # offline senzor drží poslední hodnotu — nevěřit jí
        if not dev.get("gate_open"):
            since = parse_iso(since_map.pop(name, None))
            dur = f" (otevřeno bylo {fmt_min((doc['_updated'] - since).total_seconds() / 60)})" if since else ""
            out.append(Cond(key, False, resolved=(f"{name}: zavřeno", f"{name} je zase zavřená{dur}.")))
            continue
        since = parse_iso(since_map.setdefault(name, doc["_updated"].isoformat()))
        # Délka se měří mezi dvěma načteními dat, ne podle hodin serveru —
        # upozornění tak vždy potvrdí čerstvé čtení senzoru.
        minutes = (doc["_updated"] - since).total_seconds() / 60
        local = since.astimezone(PRAGUE)
        out.append(Cond(
            key, minutes >= limit, f"{name} je otevřená",
            f"{name} je otevřená nejméně {fmt_min(minutes)} (od {local:%H:%M}).",
            urgent=True, tag="warning", repeat_min=num(cfg, "NOTIFY_GATE_REPEAT_MIN") or 0,
        ))
    return out


def rule_co2(cfg, state, now):
    limit = num(cfg, "NOTIFY_CO2_PPM")
    doc = load("netatmo", now)
    if limit is None or doc is None:
        return []
    out = []
    for mod in doc.get("modules") or []:
        co2 = (mod.get("data") or {}).get("CO2")
        if not isinstance(co2, (int, float)):
            continue
        name = str(mod.get("name") or "Netatmo").strip()
        key = f"co2:{name}"
        was = key in state["alerts"]
        active = co2 > (limit - CO2_HYST if was else limit)
        out.append(Cond(key, active, f"Vysoké CO2 – {name}",
                        f"{name}: CO2 {cz(co2)} ppm (limit {cz(limit)}). Vyvětrej.", tag="wind_face"))
    return out


def rule_noise(cfg, state, now):
    limit = num(cfg, "NOTIFY_NOISE_DB")
    doc = load("netatmo", now)
    if limit is None or doc is None:
        return []
    # Netatmo měří hluk jen v hlavní (vnitřní) stanici; aktuální hodnota je
    # okamžik stažení, historie po 30 min zachytí i hluk mezi staženími.
    cutoff = doc["_updated"].timestamp() - NOISE_WINDOW_S
    recent = [p.get("v") for p in doc.get("noise") or []
              if isinstance(p, dict) and isinstance(p.get("t"), (int, float)) and p["t"] >= cutoff]
    out = []
    for mod in doc.get("modules") or []:
        cur = (mod.get("data") or {}).get("Noise")
        if not isinstance(cur, (int, float)):
            continue
        peak = max([cur] + [v for v in recent if isinstance(v, (int, float))])
        name = str(mod.get("name") or "Netatmo").strip()
        key = f"noise:{name}"
        was = key in state["alerts"]
        active = peak > (limit - NOISE_HYST if was else limit)
        detail = f"teď {cz(cur)} dB" + (f", za poslední hodinu až {cz(peak)} dB" if peak > cur else "")
        out.append(Cond(key, active, f"Vysoký hluk – {name}",
                        f"{name}: {detail} (limit {cz(limit)} dB).", tag="loud_sound"))
        recent = []  # historie patří jen hlavní stanici (první modul s hlukem)
    return out


def rule_frost(cfg, state, now):
    limit = num(cfg, "NOTIFY_FROST_C")
    doc = load("weather", now)
    if limit is None or doc is None:
        return []
    daily = doc.get("daily") or {}
    today = now.astimezone(PRAGUE).date()
    days = {today.isoformat(): "dnes", (today + timedelta(days=1)).isoformat(): "zítra"}
    mins = [(t, label) for d, t in zip(daily.get("time") or [], daily.get("temperature_2m_min") or [])
            if (label := days.get(d)) and isinstance(t, (int, float))]
    if not mins:
        return [Cond("frost", None)]
    t_min, label = min(mins)
    was = "frost" in state["alerts"]
    active = t_min <= (limit + FROST_HYST if was else limit)
    return [Cond("frost", active, "Bude mrznout",
                 f"Předpověď: minimum {label} {cz(t_min, 1)} °C.", tag="snowflake")]


def rule_battery(cfg, state, now):
    limit = num(cfg, "NOTIFY_BATTERY_PCT")
    doc = load("growatt", now)
    if limit is None or doc is None:
        return []
    out = []
    for plant in doc.get("plants") or []:
        for dev in plant.get("devices") or []:
            pct = dev.get("battery_pct")
            if not isinstance(pct, (int, float)) or dev.get("type") not in (None, "mix", "storage", "sph", "spa"):
                continue
            key = f"battery:{dev.get('sn') or dev.get('name') or 'fve'}"
            was = key in state["alerts"]
            active = pct <= (limit + BATTERY_HYST - 1 if was else limit)
            out.append(Cond(key, active, "Baterie FVE je skoro vybitá",
                            f"Baterie FVE má {cz(pct)} % (limit {cz(limit)} %).", tag="battery"))
    return out


def rule_school(cfg, state, now):
    hour = num(cfg, "NOTIFY_SCHOOL_HOUR")
    doc = load("school_calendar", now)
    if hour is None or doc is None:
        return []
    local = now.astimezone(PRAGUE)
    tomorrow = (local.date() + timedelta(days=1)).isoformat()
    events = [e for e in doc.get("events") or [] if e.get("date") == tomorrow]
    if local.hour < hour or not events:
        # Klíč s datem: po půlnoci se starý záznam sám uklidí (v `evaluate`)
        return []
    lines = []
    for e in events:
        line = (f"{e['time']} " if e.get("time") else "") + str(e.get("title") or "").strip()
        if e.get("location"):
            line += f" ({str(e['location']).strip()})"
        lines.append(line)
    return [Cond(f"school:{tomorrow}", True, "Zítra ve škole", "\n".join(lines), tag="school")]


RULES = [rule_gate, rule_co2, rule_noise, rule_frost, rule_battery, rule_school]


# ── Vyhodnocení ──────────────────────────────────────────────────────────────

def load_state() -> dict:
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    state.setdefault("alerts", {})
    state.setdefault("open_since", {})
    return state


def evaluate(cfg: dict, now: datetime, dry_run: bool = False) -> list:
    """Projde pravidla, pošle nové zprávy a vrátí seznam (titulek, text) odeslaných."""
    state = load_state()
    alerts = state["alerts"]
    quiet = in_quiet(cfg, now)
    sent = []

    def deliver(title, message, urgent, tag):
        if dry_run:
            print(f"[dry-run] {title}: {message}")
        elif not send(cfg, title, message, urgent, tag):
            return False
        sent.append((title, message))
        return True

    conds = []
    for rule in RULES:
        try:
            conds += rule(cfg, state, now)
        except Exception:  # jedno rozbité pravidlo nesmí umlčet ostatní
            log.exception("pravidlo %s selhalo", rule.__name__)

    seen = set()
    for c in conds:
        seen.add(c.key)
        entry = alerts.get(c.key)
        if c.active is None:
            continue
        if not c.active:
            if entry is not None:
                if entry.get("sent") and c.resolved:
                    deliver(c.resolved[0], c.resolved[1], False, "white_check_mark")
                del alerts[c.key]
            continue
        if entry is None:
            entry = alerts[c.key] = {"since": now.isoformat(), "sent": None, "title": c.title}
        last = parse_iso(entry.get("sent"))
        due = last is None or (c.repeat_min and now - last >= timedelta(minutes=c.repeat_min))
        if due and (c.urgent or not quiet):
            if deliver(c.title, c.message, c.urgent, c.tag):
                entry["sent"] = now.isoformat()

    # Jednorázové záznamy s datem v klíči (škola), které už žádné pravidlo nehlásí
    for key in [k for k in alerts if k.startswith("school:") and k not in seen]:
        del alerts[key]

    if not dry_run:
        hd_common.write_json(STATE_FILE, state)
    return sent


def check(dry_run: bool = False) -> int:
    """Vstup pro runner: nikdy nevyhazuje, vrací počet odeslaných zpráv."""
    try:
        cfg = load_config()
        if not enabled(cfg) and not dry_run:
            return 0
        (STATE_DIR / "locks").mkdir(parents=True, exist_ok=True)
        with open(STATE_DIR / "locks" / "notify.lock", "a+") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return 0  # jiné vyhodnocení právě běží (daemon × tlačítko „obnovit")
            sent = evaluate(cfg, datetime.now(timezone.utc), dry_run)
        for title, message in sent:
            log.info("upozornění: %s — %s", title, message.replace("\n", " | "))
        return len(sent)
    except Exception:
        log.exception("vyhodnocení upozornění selhalo")
        return 0


# ── CLI ──────────────────────────────────────────────────────────────────────

def cmd_status(cfg):
    channels = [n for n, on in (("ntfy", cfg.get("NTFY_TOPIC")),
                                ("Pushover", cfg.get("PUSHOVER_TOKEN") and cfg.get("PUSHOVER_USER"))) if on]
    print("Kanály: " + (", ".join(channels) or "žádný — upozornění jsou vypnutá"))
    for key in DEFAULTS:
        if key != "NTFY_SERVER":
            print(f"  {key}={cfg[key]}")
    state = load_state()
    print("Aktivní upozornění:" if state["alerts"] else "Aktivní upozornění: žádné")
    for key, entry in state["alerts"].items():
        sent = entry.get("sent")
        print(f"  {key}  od {entry.get('since', '?')[:16]}  "
              + (f"odesláno {sent[:16]}" if sent else "čeká (noční klid / chyba odeslání)"))
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("test")
    p_check = sub.add_parser("check")
    p_check.add_argument("--dry-run", action="store_true")
    sub.add_parser("status")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    cfg = load_config()
    if args.cmd == "status":
        return cmd_status(cfg)
    if args.cmd == "check":
        n = check(args.dry_run)
        print(f"odesláno zpráv: {n}" if not args.dry_run else f"zpráv k odeslání: {n}")
        return 0
    if not enabled(cfg):
        print(f"Není nastavený žádný kanál (NTFY_TOPIC nebo PUSHOVER_TOKEN + PUSHOVER_USER "
              f"v {hd_common.ENV_FILE}).")
        return 1
    ok = send(cfg, "Domácí dashboard", "Zkušební zpráva — upozornění fungují.", tag="house")
    print("odesláno" if ok else "odeslání selhalo (viz varování výše)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
