# Weather for the Waveshare ESP32-S3-Touch-LCD-3.5C: outside temperature for a US
# zip code, shown in the MPOS top bar in place of the chip temperature.
#
# WeatherBootService (boot_completed):
#   - Takes over the top bar's temperature spot. MPOS creates that label and its
#     2 s update timer as locals in mpos/ui/topmenu.py create_notification_bar(),
#     so they can't be changed from outside. Instead the original label (text
#     ending in "°C") is hidden and our own label is put in the same place.
#     MPOS keeps updating the hidden one, which is harmless.
#   - The same way, replaces MPOS's 24-hour clock with a 12-hour one
#     ("1:34:56" in fixed-width digit cells, plus AM/PM in its own field), then the
#     time zone (in the bell's place) and the weather.
#   - Starts a background thread that, once Wi-Fi is up, looks up the zip code's
#     location (api.zippopotam.us, cached) and the current temperature
#     (api.open-meteo.com, no API key), every REFRESH_S seconds, retrying with
#     backoff on errors. Only the zip code / lat-lon are sent.
# WeatherSettings (launcher): enter the zip code, see place, reading, last
# update and any error.
#
# Widgets are only touched from LVGL timers, never from the fetch thread.

import sys
import time
import json
import logging
import lvgl as lv
from mpos import Activity, SharedPreferences, TaskManager, WifiService
from mpos.app.service import Service
import mpos.time as mtime

logger = logging.getLogger("edu.ericm.weather")

APP = "edu.ericm.weather"
REFRESH_S = 15 * 60
RETRY_FIRST_S = 30
HTTP_TIMEOUT_S = 15
UNIT = "°F"
GEO_URL = "https://api.zippopotam.us/us/%s"
WX_URL = ("https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s"
          "&current=temperature_2m,weather_code,is_day&temperature_unit=fahrenheit")

# WMO weather codes (as used by Open-Meteo) -> short text for the top bar.
# Code 0 and 1 say "Sunny" by day and "Clear" at night.
WMO_TEXT = {
    2: "Partly cloudy", 3: "Cloudy",
    45: "Fog", 48: "Icy fog",
    51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle",
    56: "Icy drizzle", 57: "Icy drizzle",
    61: "Light rain", 63: "Rain", 65: "Heavy rain",
    66: "Icy rain", 67: "Icy rain",
    71: "Light snow", 73: "Snow", 75: "Heavy snow", 77: "Snow grains",
    80: "Showers", 81: "Showers", 82: "Heavy showers",
    85: "Snow showers", 86: "Snow showers",
    95: "Thunderstorm", 96: "T-storm, hail", 99: "T-storm, hail",
}


def describe(code, is_day=True):
    if code == 0:
        return "Sunny" if is_day else "Clear"
    if code == 1:
        return "Mostly sunny" if is_day else "Mostly clear"
    return WMO_TEXT.get(code, "")


def icon_for(code, is_day=True):
    """Name of the 16x16 icon in icons/ for a WMO code ("" if unknown)."""
    if code == 0:
        return "sun" if is_day else "moon"
    if code in (1, 2):
        return "partly_day" if is_day else "partly_night"
    if code == 3:
        return "cloud"
    if code in (45, 48):
        return "fog"
    if code in (56, 57, 66, 67):
        return "sleet"
    if 51 <= code <= 65 or 80 <= code <= 82:
        return "rain"
    if 71 <= code <= 77 or code in (85, 86):
        return "snow"
    if code >= 95:
        return "storm"
    return ""


ICON_SIZE = 16
try:
    ICON_DIR = __file__.rsplit("/", 1)[0] + "/icons"
except Exception:
    ICON_DIR = "/apps/" + APP + "/icons"
_icon_cache = {}


def icon_dsc(name):
    """lv.image_dsc_t for icons/<name>.bin (raw 16x16 ARGB8888), cached."""
    if not name:
        return None
    dsc = _icon_cache.get(name)
    if dsc is None:
        try:
            with open("%s/%s.bin" % (ICON_DIR, name), "rb") as f:
                data = f.read()
        except OSError:
            with open("/apps/%s/icons/%s.bin" % (APP, name), "rb") as f:
                data = f.read()
        dsc = lv.image_dsc_t({
            "header": {"magic": lv.IMAGE_HEADER_MAGIC, "w": ICON_SIZE, "h": ICON_SIZE,
                       "stride": ICON_SIZE * 4, "cf": lv.COLOR_FORMAT.ARGB8888},
            "data_size": len(data),
            "data": data,
        })
        _icon_cache[name] = (dsc, data)   # keep the bytes alive with the dsc
        return dsc
    return dsc[0]


class _Shared:
    """State shared by the service thread, the bar label and the settings screen.

    Kept in sys.modules so it's the same object however MPOS loads this file.
    """
    def __init__(self):
        self.temp = None        # last good reading (float, °F)
        self.desc = ""          # its short description, e.g. "Partly cloudy"
        self.icon = ""          # icon name in icons/, e.g. "partly_day"
        self.updated = None     # mpos.time.localtime() tuple of that reading
        self.place = ""
        self.error = ""
        self.wake = False       # set to fetch now (e.g. after a new zip code)
        self.started = False


def shared():
    key = "_edu_ericm_weather_shared"
    s = sys.modules.get(key)
    if s is None:
        s = _Shared()
        sys.modules[key] = s
    return s


def temp_text():
    t = shared().temp
    return "--" + UNIT if t is None else "%d%s" % (round(t), UNIT)


def bar_text():
    t = shared().temp
    if t is None:
        return "--" + UNIT
    d = shared().desc
    return "%d%s  %s" % (round(t), UNIT, d) if d else "%d%s" % (round(t), UNIT)


# ---------------- fetching (background thread) ----------------

def _get_json(url):
    import requests
    r = requests.get(url, timeout=HTTP_TIMEOUT_S)
    try:
        if r.status_code != 200:
            raise RuntimeError("HTTP %d" % r.status_code)
        return json.loads(r.text)
    finally:
        r.close()


def _location(zipcode, prefs):
    """(lat, lon, place) for a US zip code; looked up once, then cached."""
    if prefs.get_string("geo_zip", "") == zipcode:
        return prefs.get_string("lat"), prefs.get_string("lon"), prefs.get_string("place", "")
    try:
        d = _get_json(GEO_URL % zipcode)
    except RuntimeError as e:
        if "404" in str(e):
            raise RuntimeError("Unknown zip code %s" % zipcode)
        raise
    p = d["places"][0]
    lat, lon = p["latitude"], p["longitude"]
    place = "%s, %s" % (p["place name"], p["state abbreviation"])
    prefs.edit().put_string("geo_zip", zipcode).put_string("lat", lat) \
        .put_string("lon", lon).put_string("place", place).commit()
    return lat, lon, place


def _current(lat, lon):
    """(temperature °F, description, icon name) now at lat/lon."""
    c = _get_json(WX_URL % (lat, lon))["current"]
    try:
        code, day = int(c["weather_code"]), bool(c.get("is_day", 1))
        desc, icon = describe(code, day), icon_for(code, day)
    except Exception:
        desc, icon = "", ""
    return float(c["temperature_2m"]), desc, icon


def _wait(seconds):
    """Sleep, but return early when someone sets shared().wake."""
    sh = shared()
    end = time.ticks_add(time.ticks_ms(), int(seconds * 1000))
    while time.ticks_diff(end, time.ticks_ms()) > 0:
        if sh.wake:
            sh.wake = False
            return
        time.sleep(1)


def _fetch_loop():
    sh = shared()
    delay = RETRY_FIRST_S
    while True:
        zipcode = SharedPreferences(APP).get_string("zip", "")
        if not zipcode:
            sh.error = "No zip code set"
            _wait(60)
            continue
        if not WifiService.is_connected():
            _wait(2)
            continue
        try:
            prefs = SharedPreferences(APP)
            lat, lon, place = _location(zipcode, prefs)
            sh.place = place
            sh.temp, sh.desc, sh.icon = _current(lat, lon)
            sh.updated = mtime.localtime()
            sh.error = ""
            logger.info("%s: %.1f%s %s", place, sh.temp, UNIT, sh.desc)
            delay = RETRY_FIRST_S
            _wait(REFRESH_S)
        except Exception as e:
            sh.error = str(e) or e.__class__.__name__
            logger.warning("weather update failed (%s); retrying in %d s", sh.error, delay)
            _wait(delay)
            delay = min(delay * 2, REFRESH_S)


# ---------------- top bar (LVGL timers) ----------------

def _is_label(o):
    try:
        o.get_text()
        return True
    except Exception:
        return False


def tz_abbrev():
    """Current time zone abbreviation, e.g. "MST" or "MDT", from MPOS's setting.

    MPOS stores zones as POSIX TZ strings ("MST7MDT,M3.2.0,M11.1.0"): the first
    name is standard time, the one after the offset is daylight time. Numeric
    zones are written "<+04>-4"; those show as "+04".
    """
    from mpos import TimeZone
    if not TimeZone.timezone_preference:
        TimeZone.refresh_timezone_preference()
    ptz = TimeZone.timezone_to_posix_time_zone(TimeZone.timezone_preference)

    def name_at(i):
        if i < len(ptz) and ptz[i] == "<":
            j = ptz.find(">", i)
            return ptz[i + 1:j], j + 1
        j = i
        while j < len(ptz) and ptz[j].isalpha():
            j += 1
        return ptz[i:j], j

    std, i = name_at(0)
    while i < len(ptz) and (ptz[i] in "+-:" or ptz[i].isdigit()):
        i += 1                              # skip the UTC offset
    dst = name_at(i)[0] if i < len(ptz) and ptz[i] != "," else ""
    try:
        isdst = mtime.localtime()[8]
    except Exception:
        isdst = 0
    return (dst if isdst and dst else std) or "UTC"


def _copy_style(lab, style_from):
    try:
        lab.set_style_text_font(style_from.get_style_text_font(lv.PART.MAIN), 0)
        lab.set_style_text_color(style_from.get_style_text_color(lv.PART.MAIN), 0)
    except Exception:
        pass


def _is_clock_text(s):
    return len(s) == 8 and s[2] == ":" and s[5] == ":"


# Gaps in the top bar, in pixels: time -> AM/PM -> time zone -> weather.
GAP_AMPM = 4
GAP_TZ = 8
GAP_WX = 12


def clock_text():
    """12-hour time as 8 characters, e.g. " 1:34:56" (a space for a one-digit
    hour; AM/PM is a separate field)."""
    t = mtime.localtime()
    return "%2d:%02d:%02d" % (t[3] % 12 or 12, t[4], t[5])


def ampm_text():
    return "PM" if mtime.localtime()[3] >= 12 else "AM"


def _text_width(lab, s):
    lab.set_text(s)
    lab.update_layout()
    return lab.get_width()


def _replace_clock(bar):
    """Hide MPOS's 24-hour clock (a local label in create_notification_bar(),
    with a fixed "HH:MM:SS" format) and show a 12-hour one in its place.

    The font's digits differ in width, so a single label's text changes length
    as it ticks. Instead each character gets its own fixed-width cell (digits
    centred in a cell as wide as the widest digit), like a digital clock: nothing
    moves, and AM/PM, a separate label, sits at a fixed x right after the seconds.
    A one-digit hour leaves the first cell blank, at the far left.
    Returns the x just past AM/PM, or None if MPOS's clock wasn't found.
    """
    orig = None
    for i in range(bar.get_child_count()):
        c = bar.get_child(i)
        if _is_label(c) and _is_clock_text(c.get_text()):
            orig = c
            break
    if orig is None:
        logger.error("top bar clock not found; left as 24-hour")
        return None
    x, y = orig.get_x(), orig.get_y()

    def new_label():
        lab = lv.label(bar)
        _copy_style(lab, orig)
        return lab

    probe = new_label()
    w_digit = max(_text_width(probe, d) for d in "0123456789")
    w_colon = _text_width(probe, ":")
    probe.delete()

    cells = []
    cx = x
    for ch in "00:00:00":
        lab = new_label()
        w = w_colon if ch == ":" else w_digit
        lab.set_width(w)
        lab.set_style_text_align(lv.TEXT_ALIGN.CENTER, 0)
        lab.set_pos(cx, y)
        lab.set_text(ch)
        cells.append(lab)
        cx += w
    ampm = new_label()
    w_ampm = max(_text_width(ampm, "AM"), _text_width(ampm, "PM"))
    ampm_x = cx + GAP_AMPM
    ampm.set_pos(ampm_x, y)
    shown = [""] * 8

    def update(t=None):
        try:
            text = clock_text()
            for i in range(8):
                if text[i] != shown[i]:          # only redraw cells that changed
                    cells[i].set_text(text[i])
                    shown[i] = text[i]
            ampm.set_text(ampm_text())
        except Exception as e:
            logger.warning("clock label: %s", e)

    update()
    orig.add_flag(lv.obj.FLAG.HIDDEN)
    lv.timer_create(update, 1000, None)
    logger.info("top bar clock now 12-hour")
    return ampm_x + w_ampm


def _replace_bell(bar, style_from, x=None):
    """Make the notification bell invisible and show the time zone at x (or
    where the bell was, if x is None).

    MPOS shows/hides the bell by toggling its HIDDEN flag whenever notifications
    change, so opacity 0 is used instead: MPOS never touches that.
    Returns the x just past the time zone field, or None if there's no bell.
    """
    import mpos.ui.topmenu as topmenu
    bell = getattr(topmenu, "notification_icon_label", None)
    if bell is None:
        return None
    bell.set_style_opa(0, 0)
    tz = lv.label(bar)
    _copy_style(tz, style_from)
    if x is None:
        x = bell.get_x()
    tz.set_pos(x, bell.get_y())

    def update(t=None):
        try:
            tz.set_text(tz_abbrev())
        except Exception as e:
            logger.warning("time zone label: %s", e)

    update()
    # Room for the current name or "MDT", whichever is wider, so a DST change
    # doesn't push into the weather.
    current = tz.get_text()
    w = max(_text_width(tz, "MDT"), _text_width(tz, current))
    tz.set_text(current)
    lv.timer_create(update, 30000, None)   # picks up DST changes and new settings
    return x + w


TAKEOVER_TRIES = 60        # once a second: give up after a minute
_takeover_tries = [0]


def _take_over_bar(timer):
    """Timer callback, every second until the bar is found or TAKEOVER_TRIES pass.

    Giving up leaves MPOS's own bar as it is: e.g. after an MPOS update renames
    the bar or changes the temperature text, the chip temperature and the bell
    simply show again instead of this retrying for ever.
    """
    _takeover_tries[0] += 1
    try:
        import mpos.ui.topmenu as topmenu
        bar = topmenu.notification_bar
        orig = None
        if bar is not None:
            for i in range(bar.get_child_count()):
                c = bar.get_child(i)
                if _is_label(c) and c.get_text().endswith("°C"):
                    orig = c
                    break
    except Exception as e:
        timer.delete()
        logger.error("top bar not changed: %s (MPOS's bar code may have changed)", e)
        return
    if orig is None:
        if _takeover_tries[0] >= TAKEOVER_TRIES:
            timer.delete()
            logger.error("top bar not changed: %s after %d s (MPOS's bar may have changed)",
                         "no °C temperature label" if bar is not None else "no top bar",
                         TAKEOVER_TRIES)
        return                              # not built yet; try again next tick
    timer.delete()
    x, y = orig.get_x(), orig.get_y()
    # Room up to the next icon on the right (Wi-Fi).
    right = None
    for i in range(bar.get_child_count()):
        c = bar.get_child(i)
        if c is not orig and c.get_x() > x:
            right = c.get_x() if right is None else min(right, c.get_x())
    # 12-hour clock, then the time zone, then the weather, left to right.
    end = None
    try:
        end = _replace_clock(bar)
    except Exception as e:
        logger.error("could not replace the clock: %s", e)
    try:
        tz_end = _replace_bell(bar, orig, end + GAP_TZ if end else None)
        if tz_end:
            end = tz_end
        logger.info("top bar bell replaced by time zone")
    except Exception as e:
        logger.error("could not replace the bell: %s", e)
    if end:
        x = end + GAP_WX
    width = (right - x - 8) if right is not None else 200

    # A transparent row after the time zone (or, if the clock and bell weren't
    # replaced, in the original temperature label's spot): temperature, icon, text.
    row = lv.obj(bar)
    row.remove_style_all()
    row.set_pos(x, y)
    row.set_size(width, orig.get_height())
    row.set_flex_flow(lv.FLEX_FLOW.ROW)
    row.set_flex_align(lv.FLEX_ALIGN.START, lv.FLEX_ALIGN.CENTER, lv.FLEX_ALIGN.CENTER)
    row.set_style_pad_column(4, 0)
    row.remove_flag(lv.obj.FLAG.SCROLLABLE)
    row.remove_flag(lv.obj.FLAG.CLICKABLE)

    def styled_label():
        lab = lv.label(row)
        try:
            lab.set_style_text_font(orig.get_style_text_font(lv.PART.MAIN), 0)
            lab.set_style_text_color(orig.get_style_text_color(lv.PART.MAIN), 0)
        except Exception:
            pass
        return lab

    temp = styled_label()
    icon = lv.image(row)
    icon.set_size(ICON_SIZE, ICON_SIZE)
    icon.add_flag(lv.obj.FLAG.HIDDEN)
    desc = styled_label()
    desc.set_flex_grow(1)
    desc.set_long_mode(lv.label.LONG_MODE.DOTS)   # long text ends in "..."
    shown = [None]                                # icon currently displayed

    def update(t=None):
        sh = shared()
        temp.set_text(temp_text())
        desc.set_text(sh.desc if sh.temp is not None else "")
        name = sh.icon if sh.temp is not None else ""
        if name != shown[0]:
            dsc = None
            try:
                dsc = icon_dsc(name)
            except Exception as e:
                logger.warning("icon %s not loaded: %s", name, e)
            if dsc is None:
                icon.add_flag(lv.obj.FLAG.HIDDEN)
            else:
                icon.set_src(dsc)
                icon.remove_flag(lv.obj.FLAG.HIDDEN)
            shown[0] = name

    update()
    orig.add_flag(lv.obj.FLAG.HIDDEN)
    lv.timer_create(update, 2000, None)
    logger.info("top bar temperature now shows outside temperature")


class WeatherBootService(Service):

    def onStart(self, intent=None):
        sh = shared()
        if sh.started:
            return
        sh.started = True
        try:
            lv.timer_create(_take_over_bar, 1000, None)
        except Exception as e:
            logger.error("could not hook the top bar: %s", e)
        try:
            import _thread
            old = _thread.stack_size(TaskManager.good_stack_size())
            try:
                _thread.start_new_thread(_fetch_loop, ())
            finally:
                _thread.stack_size(old)
        except Exception as e:
            logger.error("could not start the weather thread: %s", e)


# ---------------- settings screen ----------------

KEYPAD = ["1", "2", "3", "\n", "4", "5", "6", "\n", "7", "8", "9", "\n",
          lv.SYMBOL.BACKSPACE, "0", lv.SYMBOL.OK, ""]


class WeatherSettings(Activity):

    def onCreate(self):
        self.timer = None
        self.screen = lv.obj()
        self.screen.set_style_pad_all(10, 0)
        self.screen.set_flex_flow(lv.FLEX_FLOW.ROW)
        self.screen.set_style_pad_gap(12, 0)
        self.screen.remove_flag(lv.obj.FLAG.SCROLLABLE)

        info = lv.obj(self.screen)
        info.remove_style_all()
        info.set_flex_flow(lv.FLEX_FLOW.COLUMN)
        info.set_style_pad_gap(6, 0)
        info.set_flex_grow(1)
        info.set_height(lv.pct(100))

        title = lv.label(info)
        title.set_text("Weather")
        title.set_style_text_font(lv.font_montserrat_24, 0)

        self.temp_label = lv.label(info)
        self.temp_label.set_style_text_font(lv.font_montserrat_24, 0)

        self.info_label = lv.label(info)
        self.info_label.set_width(lv.pct(100))
        self.info_label.set_long_mode(lv.label.LONG_MODE.WRAP)
        self.info_label.set_style_text_line_space(4, 0)

        self.msg_label = lv.label(info)
        self.msg_label.set_width(lv.pct(100))
        self.msg_label.set_long_mode(lv.label.LONG_MODE.WRAP)
        self.msg_label.set_style_text_color(lv.color_hex(0x888888), 0)
        self.msg_label.set_text("")

        right = lv.obj(self.screen)
        right.remove_style_all()
        right.set_flex_flow(lv.FLEX_FLOW.COLUMN)
        right.set_style_pad_gap(6, 0)
        right.set_size(200, lv.pct(100))

        zl = lv.label(right)
        zl.set_text("Zip code")

        self.zip_ta = lv.textarea(right)
        self.zip_ta.set_one_line(True)
        self.zip_ta.set_accepted_chars("0123456789")
        self.zip_ta.set_max_length(5)
        self.zip_ta.set_width(lv.pct(100))
        self.zip_ta.set_text(SharedPreferences(APP).get_string("zip", ""))

        self.keypad = lv.buttonmatrix(right)
        self.keypad.set_map(KEYPAD)
        self.keypad.set_width(lv.pct(100))
        self.keypad.set_flex_grow(1)
        self.keypad.add_event_cb(self.on_key, lv.EVENT.VALUE_CHANGED, None)

        self.refresh()
        self.setContentView(self.screen)

    def onResume(self, screen):
        super().onResume(screen)
        self.refresh()
        self.timer = lv.timer_create(lambda t: self.refresh(), 1000, None)

    def onPause(self, screen):
        super().onPause(screen)
        if self.timer:
            self.timer.delete()
            self.timer = None

    def on_key(self, e):
        key = self.keypad.get_button_text(self.keypad.get_selected_button())
        if key == lv.SYMBOL.BACKSPACE:
            self.zip_ta.delete_char()
        elif key == lv.SYMBOL.OK:
            self.save()
        elif key:
            self.zip_ta.add_text(key)

    def save(self):
        z = self.zip_ta.get_text()
        if len(z) != 5 or not z.isdigit():
            self.msg_label.set_text("Enter a 5-digit US zip code.")
            return
        prefs = SharedPreferences(APP)
        if z != prefs.get_string("zip", ""):
            prefs.edit().put_string("zip", z).commit()
            shared().place = ""
        sh = shared()
        sh.error = ""
        sh.wake = True
        self.msg_label.set_text("Saved. Updating...")
        self.refresh()

    def refresh(self):
        sh = shared()
        self.temp_label.set_text(bar_text())
        zipcode = SharedPreferences(APP).get_string("zip", "")
        lines = ["Place:  %s" % (sh.place or "-"),
                 "Now:  %s" % (sh.desc or "-"),
                 "Zip:  %s" % (zipcode or "not set")]
        if sh.updated:
            u = sh.updated
            lines.append("Updated:  %02d:%02d" % (u[3], u[4]))
        if sh.error:
            lines.append("Error:  %s" % sh.error)
        self.info_label.set_text("\n".join(lines))
