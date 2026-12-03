#!/usr/bin/env python3
"""
CounterAlerter: movie ticket-open monitor for PVR/INOX and District (India).

Polls two independent sources for showtimes that match a movie, format,
language and theatre filter on one or more target dates, and alerts the moment
NEW matching shows appear. Alerts are per show, so a second theatre opening
later raises its own alert.

  * PVR  (api3.pvrcinemas.com msessions)  -> public, no auth needed.
  * District (district.in movie sessions) -> needs an x-guest-token header,
    but that token is client-fabricated, so we mint a fresh one per request.
    No cookies / no Chrome refresh ever required.

Detection is format-specific. District lists every format of the movie, so a
naive "any data for the date" check would false-positive; we only count
sessions whose format contains every configured format keyword.

Stdlib only (urllib) so it runs under launchd with zero dependencies.

Usage:
  monitor.py WATCH                   one check (what the background agent runs)
  monitor.py WATCH --loop            check forever every poll_seconds
  monitor.py WATCH --status          print matches only; no state, no alerts
  monitor.py WATCH --mark-seen       record current matches as already alerted
  monitor.py WATCH --test-notify     send a test alert through every channel
  monitor.py --discover URL [URL]    look up a movie's District language codes,
                                     open dates, formats and cinemas (and PVR's
                                     cinemas) from its booking-page URLs

WATCH is a watch name from watches/ (e.g. avengers-doomsday) or a path to a
watch file. Personal settings (ntfy topic, which alerts fire) are read from
settings.json next to this script; state and logs go to data/.
"""

import argparse
import json
import os
import random
import re
import shutil
import ssl
import string
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
from datetime import date, datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
WATCHES_DIR = os.path.join(HERE, "watches")
DATA_DIR = os.path.join(HERE, "data")
SETTINGS_PATH = os.path.join(HERE, "settings.json")

# Set by set_paths() once the watch is known: data/<watch>.state.json and
# data/<watch>.log. Until then log() only prints.
CONFIG_PATH = None
STATE_PATH = None
LOG_PATH = None

LOG_ROTATE_BYTES = 5 * 1024 * 1024

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36")

# Consecutive runs in which every source failed before a "monitor is broken"
# alert goes out (6 runs = 30 minutes at the default interval).
FAILURE_ALERT_RUNS = 6

# Notification defaults; settings.json "notify" overrides these, and a watch
# file's own "notify" block (optional) overrides settings.json.
DEFAULT_NOTIFY = {
    "desktop": True,
    "say_aloud": True,
    "open_browser_on_open": True,
    "ntfy_server": "https://ntfy.sh",
    "ntfy_topic": "",
    "custom_webhook": "",
}

# Used by --discover when no watch file supplies coordinates. Both APIs return
# every cinema in the city regardless; the point only changes the sort order.
DEFAULT_LAT, DEFAULT_LNG = "13.0827", "80.2707"  # Chennai


# TLS context. The python.org framework build ships without a CA bundle, so we
# prefer certifi's bundle when present. These endpoints are public and carry no
# credentials, so if verification is impossible we fall back to an unverified
# context rather than let the daemon die.
def _make_ssl_context():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        pass
    try:
        return ssl.create_default_context()
    except Exception:
        return ssl._create_unverified_context()


_SSL_CTX = _make_ssl_context()
_UNVERIFIED_CTX = ssl._create_unverified_context()
_warned_tls = False


def _urlopen(req, timeout):
    """urlopen via the verified context; retry once unverified on a TLS/cert
    failure (public endpoints, no secrets sent)."""
    global _warned_tls
    try:
        return urllib.request.urlopen(req, timeout=timeout, context=_SSL_CTX)
    except urllib.error.URLError as e:
        if isinstance(getattr(e, "reason", None), ssl.SSLError) or \
                isinstance(e, ssl.SSLError):
            if not _warned_tls:
                log("TLS verify failed; falling back to unverified TLS "
                    "(public endpoints, no credentials).")
                _warned_tls = True
            return urllib.request.urlopen(req, timeout=timeout,
                                          context=_UNVERIFIED_CTX)
        raise


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def log(msg):
    line = f"[{now_str()}] {msg}"
    print(line, flush=True)
    if not LOG_PATH:
        return
    try:
        with open(LOG_PATH, "a") as f:
            f.write(line + "\n")
    except Exception:
        pass


def list_watches():
    try:
        return sorted(os.path.splitext(f)[0] for f in os.listdir(WATCHES_DIR)
                      if f.endswith(".json"))
    except FileNotFoundError:
        return []


def watch_name(path_or_name):
    return os.path.splitext(os.path.basename(path_or_name))[0]


def resolve_watch(name):
    """A watch by path, or by name from watches/ ('avengers-doomsday')."""
    for c in (name, os.path.join(WATCHES_DIR, name),
              os.path.join(WATCHES_DIR, name + ".json")):
        if os.path.isfile(c):
            return os.path.abspath(c)
    sys.exit(f"Watch not found: {name}\n"
             f"Watches in {WATCHES_DIR}: {', '.join(list_watches()) or '(none)'}")


def set_paths(config_path):
    global CONFIG_PATH, STATE_PATH, LOG_PATH
    CONFIG_PATH = config_path
    stem = watch_name(config_path)
    os.makedirs(DATA_DIR, exist_ok=True)
    STATE_PATH = os.path.join(DATA_DIR, f"{stem}.state.json")
    LOG_PATH = os.path.join(DATA_DIR, f"{stem}.log")
    try:
        if os.path.getsize(LOG_PATH) > LOG_ROTATE_BYTES:
            os.replace(LOG_PATH, LOG_PATH + ".1")
    except OSError:
        pass


def load_settings():
    """settings.json as a dict, or None when it doesn't exist yet."""
    try:
        with open(SETTINGS_PATH) as f:
            return json.load(f)
    except FileNotFoundError:
        return None
    except json.JSONDecodeError as e:
        sys.exit(f"{SETTINGS_PATH} is not valid JSON: {e}")


def load_config():
    """The watch file merged with settings.json's notification settings."""
    with open(CONFIG_PATH) as f:
        cfg = json.load(f)
    settings = load_settings()
    notify = dict(DEFAULT_NOTIFY)
    notify.update((settings or {}).get("notify") or {})
    notify.update(cfg.get("notify") or {})
    cfg["notify"] = notify
    cfg["_has_settings"] = settings is not None
    cfg["_your_name"] = str((settings or {}).get("your_name") or "").strip()
    return cfg


def load_state():
    try:
        with open(STATE_PATH) as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(state):
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=2)
    os.replace(tmp, STATE_PATH)


def http_json(req, timeout=25):
    with _urlopen(req, timeout=timeout) as r:
        raw = r.read()
    return json.loads(raw.decode("utf-8", "replace"))


def http_json_or_text(req, timeout=15):
    with _urlopen(req, timeout=timeout) as r:
        return r.read()


def fabricate_guest_token():
    """District's x-guest-token is just <epoch_ms>_<bignum>_<base36>; any well
    formed value is accepted, so we generate a fresh one every call."""
    ms = int(time.time() * 1000)
    big = random.randint(10 ** 17, 10 ** 18 - 1)
    tail = "".join(random.choice(string.ascii_lowercase + string.digits)
                    for _ in range(11))
    return f"{ms}_{big}_{tail}"


def target_dates(cfg):
    """Configured dates that are still today or later (past dates are skipped)."""
    dates = cfg.get("target_dates") or [cfg["target_date"]]
    today = date.today().isoformat()
    return [d for d in dates if d >= today]


def pretty_date(iso):
    return datetime.strptime(iso, "%Y-%m-%d").strftime("%a %d %b")


def norm_time(t):
    """'06:20 PM' -> '6:20 PM' so PVR and District times dedupe."""
    try:
        return datetime.strptime(t.strip(), "%I:%M %p").strftime("%I:%M %p").lstrip("0")
    except ValueError:
        return t.strip()


def time_sort_key(t):
    try:
        return datetime.strptime(t, "%I:%M %p")
    except ValueError:
        return datetime.min


def theatre_label(cfg, cinema_name):
    """Map a source's cinema name onto a configured theatre label (None if the
    cinema isn't one we watch). Without a theatres filter, keep the raw name."""
    theatres = cfg.get("theatres") or {}
    if not theatres:
        return cinema_name
    low = cinema_name.lower()
    for label, keywords in theatres.items():
        if any(k.lower() in low for k in keywords):
            return label
    return None


def format_ok(cfg, fmt):
    # An explicit empty list means "any format".
    keywords = cfg.get("format_keywords", [cfg["experience"]])
    low = fmt.lower()
    return all(k.lower() in low for k in keywords)


def language_ok(cfg, lang):
    want = (cfg.get("language") or "").lower()
    return not want or (lang or "").lower() == want


# --------------------------------------------------------------------------- #
# Raw API calls (shared by the checks and --discover)
# --------------------------------------------------------------------------- #
def fetch_pvr(city, mid, day, lat, lng, experience="ALL", time_range="08:00-24:00"):
    """PVR's msessions answer for one movie and date (raises on HTTP errors)."""
    body = {
        "city": city, "mid": mid, "experience": experience,
        "specialTag": "ALL", "lat": lat, "lng": lng, "lang": "ALL",
        "format": "ALL", "dated": day, "time": time_range,
        "cinetype": "ALL", "hc": "ALL", "adFree": False, "bbt": False,
    }
    req = urllib.request.Request(
        "https://api3.pvrcinemas.com/api/v1/booking/content/msessions",
        data=json.dumps(body).encode(), method="POST",
        headers={
            "accept": "application/json, text/plain, */*",
            "appversion": "1.0", "authorization": "Bearer", "chain": "PVR",
            "city": city, "content-type": "application/json",
            "country": "INDIA", "origin": "https://www.pvrcinemas.com",
            "platform": "WEBSITE", "user-agent": UA,
        })
    return http_json(req)


def fetch_district(city_key, content_id, code, day, lat, lng):
    """District's movie-sessions answer for one language code and date."""
    qs = urllib.parse.urlencode({
        "version": 3, "site_id": 1, "channel": "mweb", "child_site_id": 1,
        "platform": "district", "movieCode": code,
        "city_key": city_key, "content_id": content_id, "date": day,
        "latitude": lat, "longitude": lng, "cinemaOrderLogic": 3,
    }).replace("~", "%7E")  # match the browser's encoding of codes like eu8~turj0f
    # District moved the web app to v1/movie/sessions; v5/movie still answers
    # with the same payload, so keep it as a fallback.
    last_err = None
    for path in ("v1/movie/sessions", "v5/movie"):
        req = urllib.request.Request(
            f"https://www.district.in/gw/consumer/movies/{path}?{qs}", headers={
                "accept": "application/json", "api_source": "district",
                "x-app-type": "ed_web", "x-guest-token": fabricate_guest_token(),
                "x-request-id": str(uuid.uuid4()), "user-agent": UA,
            })
        try:
            return http_json(req)
        except Exception as e:  # noqa: BLE001
            last_err = e
    raise last_err


def district_cinemas(data):
    pd = data.get("pageData") or {}
    return (pd.get("nearbyCinemas") or []) + (pd.get("farCinemas") or [])


def district_format(session):
    return str(session.get("scrnFmt") or "") or \
        " ".join(str(t) for t in (session.get("tags") or [])).replace("_", " ")


def pvr_shows(data):
    """[(cinema name, show)] from a PVR msessions answer."""
    out = data.get("output") or {}
    for mcs in (out.get("movieCinemaSessions") or []):
        name = (mcs.get("cinema") or {}).get("name") or "?"
        for es in (mcs.get("experienceSessions") or []):
            for show in (es.get("shows") or []):
                yield name, show


def pvr_format(show):
    return str(show.get("movieFormat") or show.get("filmFormat")
               or show.get("screenType") or "")


# --------------------------------------------------------------------------- #
# Source checks. Each returns:
#   {"source", "date", "ok": bool, "shows": [show,...], "error": str|None}
# where show = {"date", "theatre", "time", "source"}. ok=True means we got a
# valid answer; any show in the list is a matching, bookable session.
# --------------------------------------------------------------------------- #
def check_pvr(cfg, day):
    res = {"source": "PVR", "date": day, "ok": False, "shows": [], "error": None}
    p = cfg["pvr"]
    try:
        d = fetch_pvr(cfg["city"], p["mid"], day, p.get("lat", DEFAULT_LAT),
                      p.get("lng", DEFAULT_LNG), cfg["experience"],
                      p.get("time", "08:00-24:00"))
        for cinema, show in pvr_shows(d):
            label = theatre_label(cfg, cinema)
            if not label:
                continue
            show_day = str(show.get("showDate") or show.get("showDateStr") or "")
            if (format_ok(cfg, pvr_format(show)) and language_ok(cfg, show.get("language"))
                    and show_day.startswith(day)):
                res["shows"].append({"date": day, "theatre": label,
                                     "time": norm_time(show.get("showTime", "?")),
                                     "lang": show.get("language") or "",
                                     "source": "PVR"})
        res["ok"] = True
    except Exception as e:  # noqa: BLE001
        res["error"] = f"{type(e).__name__}: {e}"
    return res


def district_codes(cfg):
    """[(language, movieCode)]. District's movieCode is language specific, so a
    watch covering several languages lists one code per language."""
    d_ = cfg["district"]
    if d_.get("movieCodes"):
        return list(d_["movieCodes"].items())
    return [(None, d_["movieCode"])]


def check_district(cfg, day, code, code_lang=None):
    source = f"District/{code_lang}" if code_lang else "District"
    res = {"source": source, "date": day, "ok": False, "shows": [], "error": None}
    d_ = cfg["district"]
    try:
        data = fetch_district(d_["city_key"], d_["content_id"], code, day,
                              d_.get("lat", DEFAULT_LAT), d_.get("lng", DEFAULT_LNG))
    except Exception as e:  # noqa: BLE001
        res["error"] = f"{type(e).__name__}: {e}"
        return res

    meta = data.get("meta") or {}
    lang = meta.get("movieLanguage")
    expected = code_lang or cfg.get("language")
    if lang and expected and lang.lower() != expected.lower():
        res["error"] = f"movieCode returns {lang}, not {expected}"
        return res
    shown = meta.get("selectedShowDate")
    if shown and shown != day:
        res["ok"] = True  # District fell back to another date: nothing for `day`
        return res

    for c in district_cinemas(data):
        label = theatre_label(cfg, (c.get("cinemaInfo") or {}).get("name") or "?")
        if not label:
            continue
        for s in (c.get("sessions") or []) + (c.get("extraSessions") or []):
            if not format_ok(cfg, district_format(s)):
                continue
            # District showTime is UTC; convert to IST for display.
            st = str(s.get("showTime") or "")
            try:
                ist = (datetime.strptime(st, "%Y-%m-%dT%H:%M")
                       + timedelta(hours=5, minutes=30)).strftime("%I:%M %p").lstrip("0")
            except ValueError:
                ist = st
            res["shows"].append({"date": day, "theatre": label, "time": ist,
                                 "lang": lang or code_lang or "", "source": "District"})
    res["ok"] = True
    return res


# --------------------------------------------------------------------------- #
# Notifications
# --------------------------------------------------------------------------- #
def _desktop_notify(title, message, sound="Glass"):
    try:
        if sys.platform == "darwin":
            def esc(s):
                return s.replace("\\", "\\\\").replace('"', '\\"')
            script = (f'display notification "{esc(message)}" with title "{esc(title)}"'
                      f' sound name "{esc(sound)}"')
            subprocess.run(["osascript", "-e", script], check=False, timeout=10)
        elif shutil.which("notify-send"):  # Linux desktops
            subprocess.run(["notify-send", "-u", "critical", title, message],
                           check=False, timeout=10)
    except Exception as e:  # noqa: BLE001
        log(f"desktop notify failed: {e}")


def _say(text):
    if sys.platform != "darwin":
        return
    try:
        subprocess.run(["say", text], check=False, timeout=15)
    except Exception:
        pass


def _open_urls(urls):
    for u in urls:
        try:
            if sys.platform == "darwin":
                subprocess.run(["open", u], check=False, timeout=10)
            else:
                webbrowser.open(u)
        except Exception:
            pass


def _ntfy(cfg, title, message, click_url=""):
    n = cfg["notify"]
    topic = (n.get("ntfy_topic") or "").strip()
    if not topic:
        return
    server = (n.get("ntfy_server") or "https://ntfy.sh").rstrip("/")
    url = f"{server}/{topic}"
    # Say whose computer sent it, so a group sharing one topic can tell.
    if cfg.get("_your_name"):
        message += f"\n(sent from {cfg['_your_name']}'s computer)"
    # HTTP header values must be latin-1/ASCII, so emoji/em-dash in the Title
    # would raise UnicodeEncodeError and drop the push. Keep the Title ASCII and
    # let Tags render the emoji; the body is UTF-8 data and can hold anything.
    safe_title = title.encode("ascii", "ignore").decode("ascii").strip() \
        or "Movie tickets open"
    req = urllib.request.Request(url, data=message.encode("utf-8"), method="POST",
                                 headers={
                                     "Title": safe_title,
                                     "Priority": "urgent",
                                     "Tags": "movie_camera,tada",
                                     "Click": click_url,
                                 })
    try:
        http_json_or_text(req)
        log(f"ntfy push sent to {url}")
    except Exception as e:  # noqa: BLE001
        log(f"ntfy push failed: {e}")


def _custom_webhook(cfg, payload):
    hook = (cfg["notify"].get("custom_webhook") or "").strip()
    if not hook:
        return
    req = urllib.request.Request(hook, data=json.dumps(payload).encode(),
                                 method="POST",
                                 headers={"content-type": "application/json"})
    try:
        http_json_or_text(req)
        log("custom webhook sent")
    except Exception as e:  # noqa: BLE001
        log(f"custom webhook failed: {e}")


def booking_urls(cfg, day):
    return [u.replace("{date}", day) for u in (cfg.get("booking_urls") or [])]


def fire_notifications(cfg, title, message, open_browser, day, speak=None):
    n = cfg["notify"]
    urls = booking_urls(cfg, day)
    if n.get("desktop", True):
        _desktop_notify(title, message)
    if n.get("say_aloud", True) and speak:
        _say(speak)
    if open_browser and n.get("open_browser_on_open", True):
        _open_urls(urls)
    _ntfy(cfg, title, message, click_url=urls[0] if urls else "")
    _custom_webhook(cfg, {"event": "tickets_open", "title": title,
                          "message": message, "ts": now_str()})


def describe(shows, show_lang=False):
    """'INOX Phoenix - Sat 14 Nov: 10:05 AM, 6:20 PM | Sun 15 Nov: ...' per line.
    With show_lang, each time carries its language: '10:05 AM (Tamil)'."""
    by_theatre = {}
    for s in shows:
        entry = f"{s['time']} ({s['lang']})" if show_lang and s.get("lang") else s["time"]
        by_theatre.setdefault(s["theatre"], {}).setdefault(s["date"], []).append(entry)
    lines = []
    for theatre, days in by_theatre.items():
        parts = [f"{pretty_date(d)}: "
                 + ", ".join(sorted(ts, key=lambda e: time_sort_key(e.split(" (")[0])))
                 for d, ts in sorted(days.items())]
        lines.append(f"{theatre} - " + " | ".join(parts))
    return "\n".join(lines)


def describe_watch(cfg):
    """A short summary of what a watch looks for and where alerts go."""
    dates = ", ".join(pretty_date(d) for d in (cfg.get("target_dates") or [cfg["target_date"]]))
    theatres = ", ".join(cfg.get("theatres") or {}) or "any theatre"
    keywords = cfg.get("format_keywords", [cfg["experience"]])
    fmt = " + ".join(keywords) if keywords else "any format"
    lang = cfg.get("language") or "any language"
    n = cfg["notify"]
    topic = (n.get("ntfy_topic") or "").strip()
    if topic:
        push = f"{(n.get('ntfy_server') or 'https://ntfy.sh').rstrip('/')}/{topic}"
    elif not cfg["_has_settings"]:
        push = "OFF (no settings.json yet: copy settings.example.json to settings.json)"
    else:
        push = "OFF (ntfy_topic is empty in settings.json)"
    return (f"Watch: {cfg['movie_name']} | {dates} | {theatres} | {lang} | {fmt}\n"
            f"Phone push: {push}")


# --------------------------------------------------------------------------- #
# One monitoring cycle
# --------------------------------------------------------------------------- #
def run_once(cfg, state, touch_state=True, mark_seen=False):
    days = target_dates(cfg)
    if not days:
        log("All target dates are in the past - nothing left to watch. "
            "Stop it with: python3 agent.py uninstall " + watch_name(CONFIG_PATH))
        return {}, []

    checks = []
    for day in days:
        if cfg["pvr"].get("enabled", True):
            checks.append(check_pvr(cfg, day))
        if cfg["district"].get("enabled", True):
            for code_lang, code in district_codes(cfg):
                checks.append(check_district(cfg, day, code, code_lang))

    # The same show usually appears on both sources; key it by date/theatre/time,
    # plus language when the watch isn't limited to one (two languages can start
    # at the same time on different screens).
    matches = {}
    for c in checks:
        for s in c["shows"]:
            key = f"{s['date']}|{s['theatre']}|{s['time']}"
            if not cfg.get("language"):
                key += f"|{s.get('lang', '').lower()}"
            matches.setdefault(key, s)

    parts = []
    for c in checks:
        tag = f"{c['source']}@{c['date'][5:]}"
        parts.append(f"{tag}: ERR({c['error'][:50]})" if c["error"]
                     else f"{tag}: {len(c['shows'])}")
    per_theatre = {label: 0 for label in (cfg.get("theatres") or {})}
    for s in matches.values():
        per_theatre[s["theatre"]] = per_theatre.get(s["theatre"], 0) + 1
    summary = ", ".join(f"{k}={v}" for k, v in per_theatre.items())
    log(" | ".join(parts) + f"  ->  {len(matches)} matching shows ({summary})")

    if not touch_state:
        return matches, []

    state["last_run"] = now_str()
    seen = set(state.get("seen") or [])
    new_keys = [k for k in matches if k not in seen]

    if all(c["error"] for c in checks):
        state["consecutive_failures"] = state.get("consecutive_failures", 0) + 1
        if state["consecutive_failures"] == FAILURE_ALERT_RUNS and not mark_seen:
            minutes = FAILURE_ALERT_RUNS * int(cfg.get("poll_seconds", 300)) // 60
            fire_notifications(
                cfg, f"{cfg['movie_name']} monitor cannot reach PVR or District",
                f"Every check has failed for the last {minutes} minutes, so openings "
                "may be missed. See the monitor log.", open_browser=False, day=days[0])
    else:
        state["consecutive_failures"] = 0

    if new_keys and not mark_seen:
        new_shows = sorted((matches[k] for k in new_keys),
                           key=lambda s: (s["date"], s["theatre"], time_sort_key(s["time"])))
        theatres = list(dict.fromkeys(s["theatre"] for s in new_shows))
        title = (f"{cfg['movie_name']} {cfg.get('label', cfg['experience'])} OPEN: "
                 + ", ".join(theatres))
        message = describe(new_shows, show_lang=not cfg.get("language")) + "\nBook now."
        log("!!! NEW matching shows - firing notifications !!!\n  "
            + message.replace("\n", "\n  "))
        fire_notifications(cfg, title, message, open_browser=True,
                           day=new_shows[0]["date"], speak=cfg.get("speak_text"))
    elif new_keys:
        log(f"Marked {len(new_keys)} current shows as already alerted.")

    state["seen"] = sorted(seen | set(new_keys))
    save_state(state)
    return matches, new_keys


# --------------------------------------------------------------------------- #
# --discover: find the ids and names a new watch file needs
# --------------------------------------------------------------------------- #
def parse_booking_url(url):
    """{'district': {...}} or {'pvr': {...}} from a District / PVR movie URL."""
    p = urllib.parse.urlparse(url)
    host = p.netloc.lower()
    if "district.in" in host:
        m = re.search(r"MV(\d+)", p.path)
        if not m:
            sys.exit(f"Can't find the movie id (MV<number>) in: {url}")
        city = re.search(r"-tickets-in-([a-z0-9-]+)-MV\d+", p.path)
        return {"district": {
            "content_id": m.group(1),
            "movieCode": urllib.parse.parse_qs(p.query).get("frmtid", [None])[0],
            "city_key": city.group(1) if city else None}}
    if "pvrcinemas.com" in host:
        ids = re.findall(r"\d{4,}", p.path)
        if not ids:
            sys.exit(f"Can't find the PVR movie id (a number in the path) in: {url}")
        return {"pvr": {"mid": ids[-1]}}
    sys.exit(f"Not a District or PVR link: {url}")


def discover(items):
    """Print what District and PVR know about a movie: language codes, open
    dates, formats and cinema names, plus ready-to-paste watch blocks."""
    cfg = {}
    dist, pvr = {}, {}
    for item in items:
        if re.match(r"https?://", item):
            found = parse_booking_url(item)
            dist.update({k: v for k, v in found.get("district", {}).items() if v})
            pvr.update(found.get("pvr", {}))
        else:
            set_paths(resolve_watch(item))
            cfg = load_config()
            d_ = cfg.get("district") or {}
            codes = district_codes(cfg) if (d_.get("movieCodes") or d_.get("movieCode")) else []
            dist = {**{"content_id": d_.get("content_id"), "city_key": d_.get("city_key"),
                       "movieCode": codes[0][1] if codes else None,
                       "lat": d_.get("lat"), "lng": d_.get("lng")}, **dist}
            pvr = {**{"mid": (cfg.get("pvr") or {}).get("mid")}, **pvr}
    if not dist.get("content_id") and not pvr.get("mid"):
        sys.exit("Give a District and/or PVR movie link, or a watch name. Example:\n"
                 "  python3 monitor.py --discover \"https://www.district.in/movies/"
                 "...-MV176735?frmtid=...\" \"https://www.pvrcinemas.com/moviesessions/.../35312\"")

    want = (target_dates(cfg) if cfg else []) or [date.today().isoformat()]
    day = want[0]
    city = cfg.get("city") or (dist.get("city_key") or "chennai").replace("-", " ").title()
    lat, lng = dist.get("lat") or DEFAULT_LAT, dist.get("lng") or DEFAULT_LNG
    snippet = {}

    if dist.get("content_id"):
        city_key = dist.get("city_key") or city.lower()
        print(f"\nDistrict  (content_id {dist['content_id']}, city {city_key})")
        try:
            data = fetch_district(city_key, dist["content_id"], dist.get("movieCode") or "",
                                  day, lat, lng)
        except Exception as e:  # noqa: BLE001
            data = None
            print(f"  request failed: {type(e).__name__}: {e}")
            if not dist.get("movieCode"):
                print("  Tip: open the movie on district.in, pick a language, and copy that "
                      "URL (it ends in ?frmtid=...).")
        if data:
            meta = data.get("meta") or {}
            buckets = {b.get("bucketKey"): b for b in (meta.get("filterBuckets") or [])}
            langs = [(b.get("title"), b.get("key"))
                     for b in (buckets.get("language") or {}).get("buckets") or []]
            formats = [b.get("title") for b in
                       (buckets.get("dms_format") or {}).get("buckets") or []]
            dates = meta.get("showDates") or []
            shown = meta.get("selectedShowDate") or day
            print("  Language codes: " + (", ".join(f"{t} = {k}" for t, k in langs)
                                          or f"{meta.get('movieLanguage')} = {dist.get('movieCode')}"))
            print("  Dates already open: " + (", ".join(pretty_date(d) for d in dates)
                                              or "none yet"))
            if formats:
                print("  Formats: " + ", ".join(formats))
            cinemas = district_cinemas(data)
            if dates:
                note = "" if shown == day else f"  (nothing on {pretty_date(day)} yet)"
                print(f"  Cinemas with {meta.get('movieLanguage') or ''} shows on "
                      f"{pretty_date(shown)}{note}:")
                for c in cinemas:
                    fmts = sorted({district_format(s) for s in
                                   (c.get("sessions") or []) + (c.get("extraSessions") or [])} - {""})
                    print(f"    - {(c.get('cinemaInfo') or {}).get('name')}"
                          + (f"  [{', '.join(fmts)}]" if fmts else ""))
            block = {"enabled": True}
            if len(langs) > 1:
                block["movieCodes"] = dict(langs)
            else:
                block["movieCode"] = langs[0][1] if langs else dist.get("movieCode")
            block.update(content_id=dist["content_id"], city_key=city_key, lat=lat, lng=lng)
            snippet["district"] = block
            if dates and shown != day and not cfg:
                day = shown  # look PVR up on a date that actually has shows

    if pvr.get("mid"):
        print(f"\nPVR  (mid {pvr['mid']}) on {pretty_date(day)}")
        try:
            by_cinema = {}
            for cinema, show in pvr_shows(fetch_pvr(city, pvr["mid"], day, lat, lng,
                                                    "ALL", "00:00-24:00")):
                info = by_cinema.setdefault(cinema, set())
                info.add(" ".join(x for x in (pvr_format(show), show.get("language") or "") if x))
            if by_cinema:
                for cinema, info in by_cinema.items():
                    print(f"    - {cinema}  [{', '.join(sorted(info))}]")
            else:
                print("  no shows on this date yet (PVR only lists dates that are open)")
        except Exception as e:  # noqa: BLE001
            print(f"  request failed: {type(e).__name__}: {e}")
        snippet["pvr"] = {"enabled": True, "mid": pvr["mid"], "lat": lat, "lng": lng,
                          "time": "00:00-24:00"}

    print("\nPaste into your watch file (see README > Create a new watch):")
    print(json.dumps(snippet, indent=2))


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #
def main():
    ap = argparse.ArgumentParser(
        description="CounterAlerter: alert when movie tickets open on PVR/District",
        epilog=f"Watches: {', '.join(list_watches()) or '(none yet)'}")
    ap.add_argument("watch", nargs="?",
                    help="watch name from watches/ (or a path to a watch file)")
    ap.add_argument("--config", help="same as WATCH (kept for older setups)")
    ap.add_argument("--loop", action="store_true", help="poll forever")
    ap.add_argument("--status", action="store_true",
                    help="print matches only; no state, no notify")
    ap.add_argument("--mark-seen", action="store_true",
                    help="record current matches as already alerted, no notify")
    ap.add_argument("--test-notify", action="store_true",
                    help="fire a sample notification and exit")
    ap.add_argument("--discover", nargs="*", metavar="URL",
                    help="look up a movie's codes, dates and cinemas from District/PVR "
                         "links (or from WATCH)")
    args = ap.parse_args()

    if args.discover is not None:
        discover(args.discover + [x for x in (args.watch or args.config,) if x])
        return

    name = args.config or args.watch
    if not name:
        ap.error("which watch? e.g.  python3 monitor.py avengers-doomsday --status\n"
                 f"watches: {', '.join(list_watches()) or '(none yet)'}")
    set_paths(resolve_watch(name))
    cfg = load_config()

    if args.test_notify:
        print(describe_watch(cfg))
        log("Firing TEST notification ...")
        who = f" from {cfg['_your_name']}" if cfg["_your_name"] else ""
        fire_notifications(
            cfg, f"TEST{who} - {cfg['movie_name']} monitor",
            "This is a test. If you see this, notifications work.",
            open_browser=False, day=(target_dates(cfg) or ["{date}"])[0])
        log("Test notification sent.")
        return

    if args.status:
        print(describe_watch(cfg))
        matches, _ = run_once(cfg, load_state(), touch_state=False)
        if matches:
            print(describe(sorted(matches.values(),
                                  key=lambda s: (s["date"], time_sort_key(s["time"]))),
                           show_lang=not cfg.get("language")))
        return

    if args.mark_seen:
        run_once(cfg, load_state(), mark_seen=True)
        return

    if args.loop:
        interval = int(cfg.get("poll_seconds", 300))
        print(describe_watch(cfg))
        log(f"Loop watcher started for {cfg['movie_name']}, every {interval}s.")
        while True:
            try:
                run_once(cfg, load_state())
            except Exception as e:  # noqa: BLE001
                log(f"cycle error: {type(e).__name__}: {e}")
            time.sleep(interval)
    else:
        run_once(cfg, load_state())


if __name__ == "__main__":
    main()
