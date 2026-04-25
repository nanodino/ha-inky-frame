import time
import ntptime
import urequests
import ujson
import machine

import ha_config as config

# ── Launcher interface ────────────────────────────────────────────────────────
# The launcher sets these before calling update() / draw()
graphics = None
WIDTH = 0
HEIGHT = 0
UPDATE_INTERVAL = config.SLEEP_MINUTES

# ── Module state ──────────────────────────────────────────────────────────────
_data = {}
_events = []
_ntp_ok = False

# Pens are created lazily on first draw since graphics is None at import time
_BLACK = _WHITE = _RED = _YELLOW = _GREY = None

def _init_pens():
    global _BLACK, _WHITE, _RED, _YELLOW, _GREY
    if _BLACK is not None:
        return
    _BLACK  = graphics.create_pen(0,   0,   0)
    _WHITE  = graphics.create_pen(255, 255, 255)
    _RED    = graphics.create_pen(255, 0,   0)
    _YELLOW = graphics.create_pen(255, 200, 0)
    _GREY   = graphics.create_pen(160, 160, 160)

# ── NTP ───────────────────────────────────────────────────────────────────────

def _sync_time():
    try:
        ntptime.settime()
        utc_secs = time.time() + config.UTC_OFFSET_HOURS * 3600
        lt = time.localtime(utc_secs)
        machine.RTC().datetime((lt[0], lt[1], lt[2], lt[6], lt[3], lt[4], lt[5], 0))
        return True
    except Exception as e:
        print(f"NTP failed: {e}")
        return False

# ── Home Assistant API ────────────────────────────────────────────────────────

_HEADERS = {
    "Authorization": f"Bearer {config.HA_TOKEN}",
    "Content-Type": "application/json",
}

def _get_state(entity_id, retries=3):
    for attempt in range(retries):
        try:
            r = urequests.get(
                f"{config.HA_URL}/api/states/{entity_id}",
                headers=_HEADERS,
                timeout=15,
            )
            if r.status_code == 200:
                data = ujson.loads(r.text)
                r.close()
                return data["state"], data.get("attributes", {})
            r.close()
        except Exception as e:
            print(f"HA error ({entity_id}) attempt {attempt + 1}: {e}")
            if attempt < retries - 1:
                time.sleep(2)
    return None, None

def _fetch_all():
    results = {}
    for key, entity_id in config.ENTITIES.items():
        state, attrs = _get_state(entity_id)
        results[key] = {"state": state, "attrs": attrs}
    return results

def _iso(t):
    return f"{t[0]:04d}-{t[1]:02d}-{t[2]:02d}T{t[3]:02d}:{t[4]:02d}:{t[5]:02d}Z"

def _fetch_calendar():
    if not config.CALENDAR_ENTITY:
        return []
    try:
        now_utc = time.time() - config.UTC_OFFSET_HOURS * 3600
        start = _iso(time.localtime(now_utc))
        end   = _iso(time.localtime(now_utc + config.CALENDAR_HOURS_AHEAD * 3600))
        r = urequests.get(
            f"{config.HA_URL}/api/calendars/{config.CALENDAR_ENTITY}?start={start}&end={end}",
            headers=_HEADERS,
            timeout=10,
        )
        if r.status_code != 200:
            r.close()
            return []
        raw = ujson.loads(r.text)
        r.close()

        events = []
        for ev in raw[:3]:
            summary = ev.get("summary", "Untitled")
            start_block = ev.get("start", {})
            if "dateTime" in start_block:
                dt = start_block["dateTime"]
                hour = (int(dt[11:13]) + config.UTC_OFFSET_HOURS) % 24
                time_str = f"{hour:02d}:{dt[14:16]}"
            else:
                time_str = "all day"
            events.append({"summary": summary, "time_str": time_str})
        return events
    except Exception as e:
        print(f"Calendar error: {e}")
        return []

# ── Rendering helpers ─────────────────────────────────────────────────────────

def _text(s, x, y, pen, scale=2):
    graphics.set_pen(pen)
    graphics.text(s, x, y, scale=scale)

def _hline(y):
    graphics.set_pen(_GREY)
    graphics.line(10, y, WIDTH - 10, y)

def _round(val, fallback="--"):
    try:
        return str(round(float(val)))
    except (TypeError, ValueError):
        return fallback

def _trunc(s, n):
    return s if len(s) <= n else s[:n - 1] + "…"

# ── Draw ──────────────────────────────────────────────────────────────────────

def _render():
    _init_pens()
    graphics.set_pen(_WHITE)
    graphics.clear()

    now    = time.localtime()
    days   = ["Mon","Tue","Wed","Thu","Fri","Sat","Sun"]
    months = ["Jan","Feb","Mar","Apr","May","Jun",
              "Jul","Aug","Sep","Oct","Nov","Dec"]

    # Row 1: date + presence
    date_str = f"{days[now[6]]} {now[2]} {months[now[1]-1]} {now[0]}"
    _text(date_str, 10, 10, _BLACK, scale=2)

    person   = _data.get("person_1", {})
    at_home  = person.get("state") == "home"
    _text("Home" if at_home else "Away", WIDTH - 90, 10,
          _BLACK if at_home else _RED, scale=2)

    _hline(44)

    # Row 2: sensors
    in_temp  = _round(_data.get("indoor_temp",     {}).get("state"))
    in_hum   = _round(_data.get("indoor_humidity", {}).get("state"))
    out_temp = _round(_data.get("outdoor_temp",    {}).get("state"))

    _text("Inside",        10,        54, _GREY,  scale=1)
    _text(f"{in_temp}°",   10,        66, _BLACK, scale=3)
    _text(f"{in_hum}%",    85,        74, _BLACK, scale=2)
    _text("Outside",       WIDTH//2,  54, _GREY,  scale=1)
    _text(f"{out_temp}°",  WIDTH//2,  66, _BLACK, scale=3)

    _hline(120)

    # Row 3: weather
    weather   = _data.get("weather", {})
    condition = (weather.get("state") or "unknown").replace("_", " ")
    condition = (condition[0].upper() + condition[1:]) if condition else condition
    attrs     = weather.get("attrs") or {}
    forecast  = attrs.get("forecast", [])

    _text(condition, 10, 130, _BLACK, scale=2)
    if forecast:
        hi = _round(forecast[0].get("temperature"))
        lo = _round(forecast[0].get("templow", forecast[0].get("temperature")))
        _text(f"{hi}° / {lo}°", WIDTH - 140, 130, _GREY, scale=2)

    _hline(178)

    # Row 4: calendar
    _text("UPCOMING", 10, 186, _GREY, scale=1)
    if _events:
        for i, ev in enumerate(_events):
            y = 200 + i * 48
            _text(ev["time_str"],              10,  y, _YELLOW, scale=2)
            _text(_trunc(ev["summary"], 34),  110,  y, _BLACK,  scale=2)
    else:
        _text("No events in the next 24h", 10, 204, _GREY, scale=1)

    _hline(HEIGHT - 30)

    # Footer
    ntp_str = "NTP ok" if _ntp_ok else "NTP --"
    _text(f"Updated {now[3]:02d}:{now[4]:02d}  ·  {ntp_str}",
          10, HEIGHT - 24, _GREY, scale=1)

# ── Launcher entry points ─────────────────────────────────────────────────────

def update():
    global _data, _events, _ntp_ok
    _ntp_ok = _sync_time()
    _data   = _fetch_all()
    _events = _fetch_calendar()

def draw():
    _render()
    graphics.update()
