# CounterAlerter 🎟️

Get a phone alert the moment tickets open for a movie, on the date, theatre,
language and format you care about. It watches **PVR / INOX** and
**District** at the same time.

Run it on several friends' computers and point them all at one shared phone
topic. Then it doesn't matter whose laptop is asleep: any computer that's awake
catches the opening and everyone's phone buzzes.

- No accounts, cookies or API keys. It reads the same public showtime data the
  booking websites use.
- Plain Python 3 with no packages to install.
- Built for macOS (it runs in the background and survives restarts). Linux and
  Windows can run it in a terminal.

---

## Current watches

| Watch | Movie | Date | Theatre | Language / format | Checks |
|-------|-------|------|---------|-------------------|--------|
| `avengers-doomsday` | Avengers: Doomsday | Mon 21 Dec 2026 | INOX Marina Mall (OMR, Egattur) | any / any | every 2 min |

Watch files live in [`watches/`](watches/). Past watches you can copy from are
in [`examples/`](examples/).

---

## How it works

```
                 every 2-5 min
  your Mac  ──►  PVR + District  ──►  new matching show?  ──►  🔔 Mac banner
                 showtime APIs                               📱 push to your group's ntfy topic
                                                             🌐 (optional) booking page opens
```

1. A **watch** is a small JSON file in `watches/`: which movie, which dates,
   which theatres, and optionally which language and format (IMAX, 3D, ...).
2. Every few minutes `monitor.py` asks PVR and District for that movie's shows
   and keeps only the ones that match your filters.
3. When a matching show appears that it hasn't alerted about before, it fires
   the alerts. Each show alerts once. A second theatre or date opening later
   gets its own alert.
4. Phone alerts go through [ntfy](https://ntfy.sh), a free push service. You
   subscribe to a *topic* (just a name) in the ntfy app, and anything posted to
   that topic pops up on your phone.

### Listening as a group

A Mac can't check anything while it's asleep. So everyone runs the same watch
and uses the **same ntfy topic**:

```
  Mac A (asleep) ✗
  Mac B (awake)  ──┐
  Mac C (awake)  ──┴──►  ntfy topic "counteralerter-xxxx"  ──►  every phone in the group 📱📱📱
```

As long as one computer in the group is awake, everyone gets the alert.
Each awake computer sends its own push when it spots a show, so with three Macs
awake you may get up to three pushes within a minute or two. That's the
redundancy working. Set `your_name` in your settings and each push says whose
computer sent it.

---

## Setup (about 5 minutes)

### 1. Get the code

You need Python 3.8 or newer. Check with `python3 --version`. On a fresh Mac
this may offer to install Apple's Command Line Tools; say yes.

```bash
git clone https://github.com/shiva1718/CounterAlerter.git ~/CounterAlerter
```

```bash
cd ~/CounterAlerter
```

> ⚠️ Don't put it in **Desktop**, **Documents**, **Downloads** or iCloud Drive.
> macOS blocks background jobs from reading those folders, so the watch would
> silently fail. Your home folder (`~/CounterAlerter`) is fine.

### 2. Subscribe on your phone

1. Install **ntfy** from the [App Store](https://apps.apple.com/app/ntfy/id1625396347)
   or [Google Play](https://play.google.com/store/apps/details?id=io.heckel.ntfy).
2. Tap **+** (Subscribe to topic) and enter your group's topic name. Get it
   from whoever set up the group. It's shared privately, never in this repo.
3. Allow notifications when asked.

**Starting a new group?** Make up a hard-to-guess topic and send it to your
friends privately:

```bash
python3 -c "import secrets; print('counteralerter-' + secrets.token_hex(4))"
```

Anyone who knows a topic name can read and post to it, so keep it random and
out of git.

### 3. Create your settings file

```bash
cp settings.example.json settings.json
```

Open `settings.json` and fill in:

```json
{
  "your_name": "Priya",
  "notify": {
    "ntfy_topic": "counteralerter-1a2b3c4d",
    ...
  }
}
```

`settings.json` is in `.gitignore`, so your topic never gets committed. See
[Settings](#settings) for the other switches (voice, auto-opening the booking
page).

### 4. Test the alerts

```bash
python3 monitor.py avengers-doomsday --test-notify
```

You should see a Mac banner, and **everyone subscribed to the topic** gets a
"TEST from Priya" push. That's also a handy way to tell the group you're in.

### 5. Check the watch

```bash
python3 monitor.py avengers-doomsday --status
```

This prints what the watch looks for, where pushes go, and how many matching
shows each source has right now (0 until tickets open). It doesn't alert or
change anything.

### 6. Start it in the background

```bash
python3 agent.py install avengers-doomsday
```

That's it. It now checks every 2 minutes, carries on after restarts and
logins, and runs until you uninstall it. Confirm with:

```bash
python3 agent.py list
```

---

## Everyday commands

| What | Command |
|------|---------|
| What's running, and its last check | `python3 agent.py list` |
| Start / restart a watch | `python3 agent.py install WATCH` |
| Stop a watch | `python3 agent.py uninstall WATCH` |
| Current matches, no alerts | `python3 monitor.py WATCH --status` |
| Send a test alert | `python3 monitor.py WATCH --test-notify` |
| Treat what's open now as already alerted | `python3 monitor.py WATCH --mark-seen` |
| Watch in this terminal instead | `python3 monitor.py WATCH --loop` |
| Follow the log live | `tail -f data/WATCH.log` |
| Get new watches and fixes | `git pull` |

`WATCH` is a file name from `watches/` without `.json`, e.g. `avengers-doomsday`.

**After the date passes,** uninstall the watch. Otherwise it keeps waking up
every few minutes just to log that there's nothing left to watch.

**After `git pull`,** running watches use the new code on their next check. Run
`agent.py install WATCH` again only if a watch's `poll_seconds` changed or you
moved the folder.

---

## Keep your Mac listening

Background checks pause while the Mac sleeps and resume when it wakes. The
first check after waking catches anything that opened in the meantime, but
late is late. To stay awake while it matters:

- **Plugged-in MacBook:** System Settings → Battery → Options → turn on
  *Prevent automatic sleeping on power adapter when the display is off*.
  (Closing the lid still sleeps it.)
- **Temporarily:** leave this running in a terminal (Ctrl-C to stop):

  ```bash
  caffeinate -is
  ```

---

## Settings

`settings.json` applies to every watch on your computer.

| Key | What it does | Default |
|-----|--------------|---------|
| `your_name` | Added to pushes ("sent from Priya's computer") so the group knows whose Mac caught it | empty |
| `notify.ntfy_topic` | The topic your phone subscribes to; the same for the whole group. Empty means no phone push | empty |
| `notify.ntfy_server` | ntfy server, if you self-host | `https://ntfy.sh` |
| `notify.desktop` | Mac banner with a sound | `true` |
| `notify.say_aloud` | Mac speaks the watch's `speak_text` | `true` |
| `notify.open_browser_on_open` | Opens the watch's booking pages | `true` |
| `notify.custom_webhook` | Any URL that should receive a JSON POST `{"event","title","message","ts"}` (Telegram bot, Pushover, Slack...) | empty |

Tapping a push opens the watch's first booking link.

---

## Create a new watch

**1. Copy the movie's links.**
On [district.in](https://www.district.in), pick your city, open the movie and
copy the URL from the address bar. It looks like
`.../avengers-doomsday-movie-tickets-in-chennai-MV176735?frmtid=...`.
On [pvrcinemas.com](https://www.pvrcinemas.com), open the movie's showtimes
and copy that URL. Its last number is PVR's movie id, as in
`.../moviesessions/RAMAYANA/35308`.

**2. Let CounterAlerter look the movie up.**

```bash
python3 monitor.py --discover "DISTRICT_LINK" "PVR_LINK"
```

This prints District's code for each language, the dates already open, the
formats, and the exact cinema names on both sites. It ends with `district` and
`pvr` blocks ready to paste into a watch file. Either link alone works too.

**3. Write the watch file.** Copy `watches/avengers-doomsday.json` (or an
example) to `watches/<short-name>.json`, paste in the two blocks, and set the
fields below.

**4. Try it.** Run `python3 monitor.py <short-name> --status`. Tip: to check
your theatre, language and format filters, temporarily set `target_dates` to a
date that's already open and confirm the shows you expect are listed.

**5. Share it.** Commit and push the file, or send it to your friends. They run
`git pull`, then `python3 agent.py install <short-name>`.

### Watch file fields

| Field | Meaning |
|-------|---------|
| `movie_name` | Shown in alert titles |
| `label` | Word after the name in the title, e.g. `"IMAX"` or `"bookings"` |
| `target_dates` | `["2026-12-21", ...]`; past dates are skipped automatically |
| `city` | City as PVR spells it, e.g. `"Chennai"` |
| `poll_seconds` | How often to check. 120-300 is plenty; the background agent never goes below 60 |
| `theatres` | `{"Label shown in alerts": ["keyword", ...]}`. A cinema matches if its name contains any keyword (case-insensitive), so `"marina mall"` matches both PVR's *INOX The Marina Mall, OMR, Chennai* and District's *INOX The Marina Mall OMR, Egatoor, Chennai*. Leave it out for any theatre |
| `language` | e.g. `"Tamil"`. Leave it out for any language |
| `experience` | PVR's experience filter: `"ALL"`, or `"IMAX"` for IMAX-only watches |
| `format_keywords` | Every keyword must appear in the show's format, e.g. `["imax", "3d"]`. `[]` means any format. If left out, defaults to `[experience]` |
| `speak_text` | What the Mac says aloud when it opens (if `say_aloud` is on) |
| `booking_urls` | Pages to open on alert; the first is the push's tap target. `{date}` is replaced with the show date |
| `pvr` | `mid` (PVR movie id), `lat`/`lng` (any point in the city), `time` (`"00:00-24:00"` for all shows), `enabled` |
| `district` | `content_id` (the number after `MV`), `city_key`, `lat`/`lng`, `enabled`, and either `movieCode` (one language) or `movieCodes` (`{"English": "...", "Tamil": "..."}`); District uses a separate code per language |

To skip one source, set its `"enabled": false`.

---

## Linux and Windows

The background agent is macOS-only, but the monitor itself runs anywhere.
Keep a terminal open with:

```bash
python3 monitor.py avengers-doomsday --loop
```

Phone pushes work the same. Linux also gets a desktop banner if `notify-send`
is installed. On Windows the command may be `py` instead of `python3`.

---

## Troubleshooting

- **No Mac banner:** System Settings → Notifications. Banners come from
  `osascript`, which macOS usually lists as **Script Editor**. Allow
  notifications there.
- **No phone push:** the topic must match exactly in the app and in
  `settings.json`. Run `--test-notify`, then look for `ntfy push failed` in
  `data/WATCH.log`.
- **`agent.py list` says NOT LOADED, or "not this folder":** run
  `python3 agent.py install WATCH` again. This is also needed after moving or
  renaming the folder.
- **`ERR(...)` for District or PVR in the log:** that site is down or changed
  its API. The other site keeps working on its own. If *every* check fails for
  30 minutes you get a "monitor cannot reach PVR or District" push instead of
  silence.
- **Crashes:** `data/WATCH.err.log`.
- **"TLS verify failed" in the log:** harmless (it carries on), but you can fix
  it by running *Install Certificates.command* from your
  `/Applications/Python 3.x` folder.
- **Want to be alerted again for shows already announced:** delete
  `data/WATCH.state.json`.

---

## Files

| Path | What |
|------|------|
| `monitor.py` | The checker: fetches, filters, alerts. Also `--status`, `--discover`, `--test-notify` |
| `agent.py` | Installs and removes the macOS background agents (`~/Library/LaunchAgents/com.counteralerter.*.plist`) |
| `watches/` | Active watch files, shared through the repo |
| `examples/` | Past watches showing other filters (Tamil IMAX 3D at two theatres; any-theatre IMAX) |
| `settings.example.json` | Template for your personal `settings.json` (git-ignored) |
| `data/` | Created at runtime, git-ignored: each watch's log, state and error log |

### Under the hood

- **PVR:** `POST api3.pvrcinemas.com/api/v1/booking/content/msessions`. Public,
  sent with an empty bearer token.
- **District:** `GET district.in/gw/consumer/movies/v1/movie/sessions` (falls
  back to `v5/movie`). It wants an `x-guest-token`, which the site's own web app
  makes up in the browser, so CounterAlerter generates a fresh one per request.
- The same show usually appears on both sites. Shows are matched up by date,
  theatre and time (plus language when the watch covers several), so you get
  one alert per show, not two.
- District reports show times in UTC; they're converted to IST for alerts.

---

CounterAlerter is an unofficial personal tool, not affiliated with PVR INOX
or District. Please keep the check interval reasonable (a few minutes) so we
stay polite guests on their servers.
