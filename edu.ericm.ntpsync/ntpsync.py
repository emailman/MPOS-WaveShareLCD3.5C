# Boot service: keep the clock right on the Waveshare ESP32-S3-Touch-LCD-3.5C.
#
# Stock MPOS tries NTP exactly once, the moment Wi-Fi connects, with a 1 s
# timeout. On this board that attempt times out ("Failed to sync time: ETIMEDOUT")
# and is never retried, so the clock stays at 2000-01-01.
#
# This service:
#   1. At boot, copies the time from the board's PCF85063 RTC chip (I2C 0x51,
#      battery-backed) into the ESP32 clock, if the chip holds a valid time.
#      So the clock is right even before (or without) Wi-Fi.
#   2. In a background thread, waits for Wi-Fi, then syncs from NTP with retries
#      and a longer timeout, and writes the result to the PCF85063.
#   3. Re-syncs every RESYNC_S seconds.
#   4. Sets TimeZone.rtc to the PCF85063, so MPOS's own sync_time() (run on
#      every Wi-Fi connect) also updates the chip.
#
# Both clocks hold UTC; MPOS applies the time zone from Settings when showing it.

import time
import machine
import logging
from mpos.app.service import Service
from mpos import TaskManager, WifiService, TimeZone

logger = logging.getLogger("edu.ericm.ntpsync")

NTP_HOST = "pool.ntp.org"
NTP_TIMEOUT_S = 3
RETRY_FIRST_S = 5          # first retry delay; doubles up to RETRY_MAX_S
RETRY_MAX_S = 300
RESYNC_S = 6 * 3600
WIFI_POLL_S = 2
MIN_VALID_YEAR = 2026      # anything earlier means "not set"

PCF85063_ADDR = 0x51
_REG_SECONDS = 0x04        # seconds..years are registers 0x04-0x0A, in BCD


def _bcd2bin(v):
    return (v >> 4) * 10 + (v & 0x0F)


def _bin2bcd(v):
    return ((v // 10) << 4) | (v % 10)


class PCF85063:
    """Minimal PCF85063 driver over MPOS's shared (locked) I2C bus.

    datetime() uses the same tuple as MPOS's pcf8563 driver, which is what
    mpos.time.sync_time() passes to TimeZone.rtc:
        (year, month, day, hour, minute, second, weekday)   weekday 0 = Monday
    """

    def __init__(self, bus, addr=PCF85063_ADDR):
        self.bus = bus
        self.addr = addr

    def datetime(self, dt=None):
        if dt is None:
            r = self.bus.readfrom_mem(self.addr, _REG_SECONDS, 7)
            return (2000 + _bcd2bin(r[6]), _bcd2bin(r[5] & 0x1F),
                    _bcd2bin(r[3] & 0x3F), _bcd2bin(r[2] & 0x3F),
                    _bcd2bin(r[1] & 0x7F), _bcd2bin(r[0] & 0x7F), r[4] & 0x07)
        year, month, day, hour, minute, second, weekday = dt[:7]
        # Writing the seconds register also clears the OS (oscillator stopped) flag.
        self.bus.writeto_mem(self.addr, _REG_SECONDS, bytes((
            _bin2bcd(second), _bin2bcd(minute), _bin2bcd(hour), _bin2bcd(day),
            weekday & 0x07, _bin2bcd(month), _bin2bcd(year - 2000))))

    def is_valid(self):
        """False if the oscillator has stopped since the time was last set
        (e.g. the backup supply ran out) or the time was never set."""
        r = self.bus.readfrom_mem(self.addr, _REG_SECONDS, 7)
        return not (r[0] & 0x80) and 2000 + _bcd2bin(r[6]) >= MIN_VALID_YEAR


def _set_system_clock(dt):
    """Set the ESP32 clock from a (year, month, day, hour, min, sec, wday) tuple."""
    y, mo, d, h, mi, s, wd = dt
    machine.RTC().datetime((y, mo, d, wd, h, mi, s, 0))


def _utc_now_tuple():
    t = time.gmtime()
    return (t[0], t[1], t[2], t[3], t[4], t[5], t[6])


def _fmt(dt):
    return "%04d-%02d-%02d %02d:%02d:%02d UTC" % dt[:6]


def sync_ntp(rtc_chip=None):
    """One NTP attempt. Sets the ESP32 clock and, if given, the RTC chip."""
    import ntptime
    ntptime.host = NTP_HOST
    ntptime.timeout = NTP_TIMEOUT_S
    ntptime.settime()                       # sets the ESP32 clock to UTC
    now = _utc_now_tuple()
    if rtc_chip is not None:
        try:
            rtc_chip.datetime(now)
        except Exception as e:
            logger.warning("NTP ok but writing the PCF85063 failed: %s", e)
    try:
        TimeZone.refresh_timezone_preference()
    except Exception:
        pass
    return now


def _sync_loop(rtc_chip):
    delay = RETRY_FIRST_S
    while True:
        while not WifiService.is_connected():
            time.sleep(WIFI_POLL_S)
        try:
            now = sync_ntp(rtc_chip)
            logger.info("NTP sync ok: %s", _fmt(now))
            delay = RETRY_FIRST_S
            time.sleep(RESYNC_S)
        except Exception as e:
            logger.warning("NTP sync failed (%s); retrying in %d s", e, delay)
            time.sleep(delay)
            delay = min(delay * 2, RETRY_MAX_S)


class NTPSyncBootService(Service):

    def onStart(self, intent=None):
        rtc_chip = None
        try:
            from mpos.board.waveshare_esp32_s3_touch_lcd_3_5 import i2c_bus
            rtc_chip = PCF85063(i2c_bus)
            if rtc_chip.is_valid():
                dt = rtc_chip.datetime()
                _set_system_clock(dt)
                logger.info("Clock set from PCF85063: %s", _fmt(dt))
            else:
                logger.info("PCF85063 has no valid time yet; waiting for NTP")
            TimeZone.rtc = rtc_chip         # MPOS's sync_time() writes it too
        except Exception as e:
            logger.error("PCF85063 not usable: %s", e)
            rtc_chip = None
        try:
            # TaskManager.start_new_thread rejects arguments as exposed in this
            # build, so use _thread with MPOS's recommended stack size.
            import _thread
            old = _thread.stack_size(TaskManager.good_stack_size())
            try:
                _thread.start_new_thread(_sync_loop, (rtc_chip,))
            finally:
                _thread.stack_size(old)
        except Exception as e:
            logger.error("Could not start the NTP sync thread: %s", e)
