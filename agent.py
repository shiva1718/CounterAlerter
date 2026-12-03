#!/usr/bin/env python3
"""
Run CounterAlerter watches in the background on macOS (launchd LaunchAgents).

  python3 agent.py install WATCH [--every SECONDS]   start (or restart) a watch
  python3 agent.py uninstall WATCH                   stop it and remove the agent
  python3 agent.py list                              show what's installed

An installed watch runs monitor.py every poll_seconds (from the watch file),
starts again by itself after a restart or login, and keeps going until you
uninstall it. It can't run while the Mac is asleep, which is why it helps to
have friends run the same watch on their computers too.
"""

import argparse
import json
import os
import plistlib
import subprocess
import sys
import time
from datetime import date

import monitor

LABEL_PREFIX = "com.counteralerter."
AGENTS_DIR = os.path.expanduser("~/Library/LaunchAgents")
MIN_INTERVAL = 60  # be polite to PVR and District


def label_for(stem):
    return LABEL_PREFIX + stem


def plist_path(label):
    return os.path.join(AGENTS_DIR, label + ".plist")


def gui_domain():
    return f"gui/{os.getuid()}"


def launchctl(*args):
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def is_loaded(label):
    return launchctl("print", f"{gui_domain()}/{label}").returncode == 0


def protected_folder(path):
    """macOS blocks background jobs from reading these folders."""
    home = os.path.expanduser("~")
    for name in ("Desktop", "Documents", "Downloads"):
        root = os.path.join(home, name)
        if path == root or path.startswith(root + os.sep):
            return f"~/{name}"
    if "/Library/Mobile Documents/" in path or "/Library/CloudStorage/" in path:
        return "iCloud Drive / cloud storage"
    return None


def last_line(path):
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 4096))
            lines = f.read().decode("utf-8", "replace").strip().splitlines()
        return lines[-1] if lines else ""
    except OSError:
        return ""


def settings_warning():
    settings = monitor.load_settings()
    if settings is None:
        return ("No settings.json yet, so only this Mac will be alerted. Run\n"
                "  cp settings.example.json settings.json\n"
                "and put your group's ntfy topic in it (see README).")
    if not ((settings.get("notify") or {}).get("ntfy_topic") or "").strip():
        return "ntfy_topic is empty in settings.json, so your phone won't get pushes."
    return None


def install(args):
    watch = monitor.resolve_watch(args.watch)
    stem = monitor.watch_name(watch)
    try:
        with open(watch) as f:
            cfg = json.load(f)
    except json.JSONDecodeError as e:
        sys.exit(f"{watch} is not valid JSON: {e}")
    blocked = protected_folder(monitor.HERE)
    if blocked:
        sys.exit(f"This folder is inside {blocked}, which macOS doesn't let background "
                 "jobs read.\nMove it somewhere else (for example ~/CounterAlerter) and "
                 "run install again.")

    dates = cfg.get("target_dates") or [cfg.get("target_date")]
    if all(d and d < date.today().isoformat() for d in dates):
        print(f"Note: every date in {stem} is in the past, so it has nothing to watch.")

    interval = max(MIN_INTERVAL, int(args.every or cfg.get("poll_seconds", 300)))
    os.makedirs(monitor.DATA_DIR, exist_ok=True)
    os.makedirs(AGENTS_DIR, exist_ok=True)
    label = label_for(stem)
    path = plist_path(label)
    with open(path, "wb") as f:
        plistlib.dump({
            "Label": label,
            "ProgramArguments": [sys.executable, os.path.join(monitor.HERE, "monitor.py"),
                                 "--config", watch],
            "WorkingDirectory": monitor.HERE,
            "RunAtLoad": True,
            "StartInterval": interval,
            # monitor.py writes its own log to data/<watch>.log; keep only crashes here.
            "StandardOutPath": "/dev/null",
            "StandardErrorPath": os.path.join(monitor.DATA_DIR, f"{stem}.err.log"),
            "ProcessType": "Standard",
        }, f)

    launchctl("bootout", f"{gui_domain()}/{label}")
    for _ in range(5):  # bootout finishes asynchronously; retry briefly
        r = launchctl("bootstrap", gui_domain(), path)
        if r.returncode == 0:
            break
        time.sleep(1)
    else:
        sys.exit(f"launchctl bootstrap failed: {(r.stderr or r.stdout).strip()}")

    print(f"Started {stem}: checks every {interval}s, also after restarts and logins.")
    print(f"  Log:  {os.path.join(monitor.DATA_DIR, stem + '.log')}")
    print(f"  Stop: python3 agent.py uninstall {stem}")
    warning = settings_warning()
    if warning:
        print("\n" + warning)


def uninstall(args):
    stem = monitor.watch_name(args.watch)
    label = label_for(stem)
    was_loaded = is_loaded(label)
    launchctl("bootout", f"{gui_domain()}/{label}")
    path = plist_path(label)
    existed = os.path.exists(path)
    if existed:
        os.remove(path)
    if was_loaded or existed:
        print(f"Stopped {stem} and removed its LaunchAgent.")
    else:
        print(f"{stem} wasn't installed. Installed: "
              f"{', '.join(installed()) or '(none)'}")


def installed():
    try:
        names = os.listdir(AGENTS_DIR)
    except FileNotFoundError:
        return []
    return sorted(n[len(LABEL_PREFIX):-len(".plist")] for n in names
                  if n.startswith(LABEL_PREFIX) and n.endswith(".plist"))


def list_agents(_args):
    stems = installed()
    if not stems:
        print("No watches installed. Start one with: python3 agent.py install WATCH")
    for stem in stems:
        label = label_for(stem)
        try:
            with open(plist_path(label), "rb") as f:
                p = plistlib.load(f)
        except Exception as e:  # noqa: BLE001
            print(f"{stem}: unreadable plist ({e})")
            continue
        state = "running" if is_loaded(label) else "NOT LOADED (run install again)"
        script = p.get("ProgramArguments", ["", ""])[1]
        if os.path.dirname(script) != monitor.HERE:
            state += f"  [runs {script}, not this folder: run install again here]"
        print(f"{stem}: {state}, every {p.get('StartInterval')}s")
        line = last_line(os.path.join(monitor.DATA_DIR, f"{stem}.log"))
        if line:
            print(f"    last: {line}")
        err = os.path.join(monitor.DATA_DIR, f"{stem}.err.log")
        if os.path.exists(err) and os.path.getsize(err):
            print(f"    errors logged in {err}")
    others = [w for w in monitor.list_watches() if w not in stems]
    if others:
        print(f"\nAvailable but not running: {', '.join(others)}")
    warning = settings_warning()
    if warning:
        print("\n" + warning)


def main():
    ap = argparse.ArgumentParser(description="Run CounterAlerter watches in the "
                                             "background (macOS)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("install", help="start (or restart) a watch in the background")
    p.add_argument("watch", help="watch name from watches/ or a path to a watch file")
    p.add_argument("--every", type=int, metavar="SECONDS",
                   help="override the watch's poll_seconds (minimum 60)")
    p.set_defaults(func=install)
    p = sub.add_parser("uninstall", help="stop a watch and remove its LaunchAgent")
    p.add_argument("watch")
    p.set_defaults(func=uninstall)
    p = sub.add_parser("list", help="show installed watches and their last check")
    p.set_defaults(func=list_agents)
    args = ap.parse_args()

    if sys.platform != "darwin":
        sys.exit("agent.py manages macOS LaunchAgents. On Linux or Windows, keep a "
                 "terminal open with:\n  python3 monitor.py WATCH --loop\n"
                 "(see README > Linux and Windows).")
    args.func(args)


if __name__ == "__main__":
    main()
