#!/usr/bin/env python3
"""
Přehled všeho, co na domácím Macu běží přes launchd — na jedné obrazovce.

Ukáže:
  1. všechny uživatelské agenty `local.*` z ~/Library/LaunchAgents (tedy i
     jiné projekty než home_dashboard): stav, rozvrh, poslední ukončení,
     poslední aktivitu v logu a odhad příštího běhu,
  2. zdroje dashboardu: poslední běh, výsledek, stáří dat a příští běh podle
     rozvrhu runneru,
  3. poslední řádky logů.

Použití:
  status.py                 jednorázový výpis
  status.py --watch [S]     obnovovat každých S sekund (výchozí 30), konec Ctrl+C
  status.py --log N         počet řádků z každého logu (výchozí 3, 0 = žádné)
  status.py --prefix local. které agenty zahrnout (podle začátku Label)

Jen čte — nic nespouští ani nemění. Stačí systémový python3.
"""

import argparse
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

LOCAL_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(LOCAL_DIR))
import run as runner  # noqa: E402  (rozvrh a cesty; import nic nespouští)

AGENTS_DIR = Path(os.environ.get("HD_AGENTS_DIR") or Path.home() / "Library" / "LaunchAgents")
TTY = sys.stdout.isatty()


def color(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if TTY else text


def ok(t):   return color(t, "32")
def bad(t):  return color(t, "31")
def warn(t): return color(t, "33")
def dim(t):  return color(t, "2")
def bold(t): return color(t, "1")


def fmt_ago(seconds: float) -> str:
    seconds = int(max(0, seconds))
    if seconds < 90:
        return f"před {seconds} s"
    if seconds < 90 * 60:
        return f"před {seconds // 60} min"
    if seconds < 48 * 3600:
        return f"před {seconds / 3600:.1f} h"
    return f"před {seconds // 86400} dny"


def fmt_in(seconds: float) -> str:
    seconds = int(seconds)
    if seconds <= 0:
        return "každou chvíli"
    if seconds < 90:
        return f"za {seconds} s"
    if seconds < 90 * 60:
        return f"za {seconds // 60} min"
    return f"za {seconds / 3600:.1f} h"


def fmt_time(ts: float) -> str:
    """Místní čas; datum jen když to není dnes."""
    dt = datetime.fromtimestamp(ts)
    return dt.strftime("%H:%M") if dt.date() == datetime.now().date() else dt.strftime("%d.%m. %H:%M")


def pad(text: str, width: int) -> str:
    """Zarovnání bez ohledu na barevné escape sekvence."""
    visible = len(re.sub(r"\033\[[0-9;]*m", "", text))
    return text + " " * max(0, width - visible)


# ── launchd ──────────────────────────────────────────────────────────────────

def launchctl_info(label: str):
    """Stav agenta z `launchctl print`; None = není načtený / launchctl chybí."""
    if not shutil.which("launchctl"):
        return None
    try:
        out = subprocess.run(
            ["launchctl", "print", f"gui/{os.getuid()}/{label}"],
            capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    return parse_launchctl(out.stdout)


def parse_launchctl(text: str) -> dict:
    info = {}
    for key, pattern in (
        ("state", r"^\s*state = (.+)$"),
        ("pid", r"^\s*pid = (\d+)$"),
        ("runs", r"^\s*runs = (\d+)$"),
        ("last_exit", r"^\s*last exit code = (.+)$"),
    ):
        m = re.search(pattern, text, re.M)
        if m:
            info[key] = m.group(1).strip()
    return info


def describe_schedule(plist: dict) -> str:
    if plist.get("KeepAlive"):
        return "běží trvale"
    if plist.get("StartInterval"):
        s = int(plist["StartInterval"])
        return f"každých {s // 60} min" if s >= 60 else f"každých {s} s"
    cal = plist.get("StartCalendarInterval")
    if cal:
        items = cal if isinstance(cal, list) else [cal]
        times = [f"{i.get('Hour', '*')}:{int(i.get('Minute', 0)):02d}" for i in items[:4]]
        return "v " + ", ".join(times) + ("…" if len(items) > 4 else "")
    return "jen při přihlášení" if plist.get("RunAtLoad") else "na vyžádání"


def log_paths(plist: dict) -> list:
    """Log aplikace (argument --log-file) a log launchd (pády, tracebacky)."""
    paths = []
    args = [str(a) for a in plist.get("ProgramArguments", [])]
    for i, a in enumerate(args[:-1]):
        if a == "--log-file":
            paths.append(Path(args[i + 1]))
    env_log = (plist.get("EnvironmentVariables") or {}).get("HD_RUNNER_LOG")
    for key in ("StandardOutPath", "StandardErrorPath"):
        if plist.get(key):
            paths.append(Path(plist[key]))
    if env_log:
        paths.append(Path(env_log))
    return list(dict.fromkeys(paths))


def mtime(path: Path):
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def tail(path: Path, n: int) -> list:
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 16384))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    return [ln for ln in lines if ln.strip()][-n:]


def load_agents(prefix: str) -> list:
    agents = []
    for p in sorted(AGENTS_DIR.glob("*.plist")) if AGENTS_DIR.exists() else []:
        try:
            with open(p, "rb") as f:
                plist = plistlib.load(f)
        except Exception:
            continue
        label = str(plist.get("Label", p.stem))
        if label.startswith(prefix):
            agents.append((label, plist))
    return agents


def agent_row(label: str, plist: dict, now: float) -> list:
    info = launchctl_info(label)
    logs = log_paths(plist)
    last_activity = max((m for m in (mtime(p) for p in logs) if m), default=None)
    keep_alive = bool(plist.get("KeepAlive"))
    interval = int(plist.get("StartInterval") or 0)

    if info is None:
        state = bad("nenačtený")
    elif info.get("pid") or info.get("state") == "running":
        state = ok("běží") + dim(f" (pid {info.get('pid', '?')})")
    elif keep_alive:
        state = bad("neběží")
    else:
        state = ok("čeká na další běh")

    exit_code = (info or {}).get("last_exit", "")
    if not exit_code or exit_code.startswith("(never"):
        last_exit = dim("—")
    elif exit_code == "0":
        last_exit = ok("0")
    else:
        last_exit = bad(exit_code)

    activity = fmt_ago(now - last_activity) if last_activity else dim("žádný log")
    if keep_alive:
        nxt = dim("—")
    elif interval and last_activity:
        nxt = "~" + fmt_in(last_activity + interval - now)
    else:
        nxt = dim("?")
    return [label, state, describe_schedule(plist), last_exit, activity, nxt]


# ── Zdroje dashboardu ────────────────────────────────────────────────────────

def next_runs(now_utc: datetime, horizon_h: int = 26) -> dict:
    """Nejbližší plánovaný běh každého zdroje podle rozvrhu runneru."""
    slot = int(now_utc.timestamp() // runner.SLOT_S) + 1
    found = {}
    for i in range(horizon_h * 3600 // runner.SLOT_S):
        t = datetime.fromtimestamp((slot + i) * runner.SLOT_S, timezone.utc)
        for name in runner.pick_sources(t):
            found.setdefault(name, t)
        if len(found) == len(runner.SOURCES):
            break
    return found


def source_rows(now: float) -> list:
    upcoming = next_runs(datetime.fromtimestamp(now, timezone.utc))
    rows = []
    for name, src in runner.SOURCES.items():
        try:
            st = json.loads((runner.STATUS_DIR / f"{name}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            st = None

        if st is None:
            last, result = dim("ještě neběžel"), dim("—")
        else:
            started = datetime.fromisoformat(st["started"]).timestamp()
            last = f"{fmt_time(started)} ({fmt_ago(now - started)})"
            rc = st.get("rc")
            if rc == 0 and not st.get("json_error"):
                result = ok("OK") + dim(f" {st.get('duration_s', '?')} s")
            elif rc == 0:
                result = warn("chyba v JSON")
            elif rc == runner.EXIT_TRANSIENT:
                result = warn("přechodný výpadek")
            else:
                result = bad(f"selhalo (kód {rc})")

        age = runner.output_age_h(src)
        if age is None:
            data = bad("chybí")
        else:
            text = f"{age * 60:.0f} min" if age < 1.5 else f"{age:.1f} h"
            data = bad(text) if age > src.max_age_h else text

        nxt = upcoming.get(name)
        when = f"{fmt_time(nxt.timestamp())} ({fmt_in(nxt.timestamp() - now)})" if nxt else dim("?")
        rows.append([name, last, result, data, when])
    return rows


# ── Výpis ────────────────────────────────────────────────────────────────────

def print_table(headers: list, rows: list):
    widths = [max(len(re.sub(r"\033\[[0-9;]*m", "", str(r[i]))) for r in [headers] + rows)
              for i in range(len(headers))]
    print("  " + "  ".join(pad(dim(h), w) for h, w in zip(headers, widths)).rstrip())
    for r in rows:
        print("  " + "  ".join(pad(str(c), w) for c, w in zip(r, widths)).rstrip())


def render(prefix: str, log_lines: int):
    now = time.time()
    print(bold("Domácí Mac — přehled běhů") + dim(f"   {datetime.now():%d.%m.%Y %H:%M:%S}"))

    agents = load_agents(prefix)
    print("\n" + bold("Agenti (launchd)"))
    if not agents:
        print(f"  žádný agent „{prefix}*“ v {AGENTS_DIR}")
    else:
        if not shutil.which("launchctl"):
            print(warn("  launchctl není dostupný — stav agentů nelze zjistit"))
        print_table(["agent", "stav", "rozvrh", "kód", "poslední aktivita", "další běh"],
                    [agent_row(label, plist, now) for label, plist in agents])

    print("\n" + bold("Zdroje dashboardu") + dim("   (runner, sloty po 10 min)"))
    if not runner.STATUS_DIR.exists() and not runner.DATA_DIR.exists():
        print(f"  runner tu zatím neběžel ({runner.STATE_DIR} neexistuje)")
    else:
        print_table(["zdroj", "poslední běh", "výsledek", "stáří dat", "další běh"],
                    source_rows(now))

    if log_lines > 0:
        for label, plist in agents:
            for path in log_paths(plist):
                lines = tail(path, log_lines)
                if not lines:
                    continue
                print("\n" + bold(label) + dim(f"   {path}"))
                for ln in lines:
                    low = ln.lower()
                    is_err = "error" in low or "traceback" in low or "selhal" in low
                    print("  " + (bad(ln) if is_err else ln))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--watch", nargs="?", type=int, const=30, metavar="S",
                    help="obnovovat každých S sekund (výchozí 30)")
    ap.add_argument("--log", type=int, default=3, metavar="N",
                    help="řádků z každého logu (výchozí 3, 0 = žádné)")
    ap.add_argument("--prefix", default="local.", help="začátek Label agentů (výchozí local.)")
    args = ap.parse_args()

    if args.watch is None:
        render(args.prefix, args.log)
        return 0
    interval = max(5, args.watch)
    try:
        while True:
            if TTY:
                print("\033[2J\033[H", end="")
            render(args.prefix, args.log)
            print(dim(f"\nobnova každých {interval} s, konec Ctrl+C"))
            time.sleep(interval)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
