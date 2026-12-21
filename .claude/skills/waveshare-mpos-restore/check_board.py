# Run on the board after a restore:  mpremote connect COM5 run check_board.py
# Read-only: prints what was restored and whether the boot services are working.
import os, sys, time

EXPECTED = ["edu.ericm.sdmount", "edu.ericm.ntpsync", "edu.ericm.weather",
            "edu.ericm.pcm5102", "edu.ericm.camera_demo_1", "edu.ericm.tilt_table",
            "edu.ericm.imu1", "edu.ericm.fibspiral", "edu.ericm.poweroff"]


def check(label, fn):
    try:
        print(label + ":", fn())
    except Exception as e:
        print(label + ": ERROR", repr(e))


print("micropython:", sys.version)
apps = os.listdir("/apps") if "apps" in os.listdir("/") else []
for a in EXPECTED:
    ok = a in apps and "MANIFEST.JSON" in os.listdir("/apps/" + a)
    print("  %-26s %s" % (a, "OK" if ok else "MISSING"))
others = sorted(a for a in apps if a not in EXPECTED)
print("other apps:", others)


def sd():
    from mpos.sdcard import SDCardManager, _MOUNT_POINT
    if not SDCardManager.is_mounted():
        return "/sdcard NOT mounted (no card, or reseat it)"
    s = os.statvfs(_MOUNT_POINT)
    return "%s mounted, %.1f GB free" % (_MOUNT_POINT, s[0] * s[3] / 1e9)


def wifi():
    from mpos import WifiService
    return WifiService.is_connected()


def tz():
    from mpos import SharedPreferences
    return SharedPreferences("com.micropythonos.settings").get_string("timezone", None)


def weather():
    s = sys.modules.get("_edu_ericm_weather_shared")
    if s is None:
        return "service state not found (boot service not running?)"
    # place and zip are left out on purpose: they stay on the board
    return "temp=%s desc=%r started=%s error=%r" % (s.temp, s.desc, s.started, s.error)


def audio():
    from mpos import AudioManager
    d = AudioManager.get_default_output()
    names = [getattr(o, "name", o) for o in getattr(AudioManager, "_outputs", [])]
    return "default=%s outputs=%s" % (getattr(d, "name", d), names or "?")


def poweroff():
    from mpos import DeviceInfo
    b = sys.modules.get("mpos.board." + DeviceInfo.get_hardware_id())
    return "hook installed" if hasattr(b, "power_off") else "NO power_off hook (boot service not running?)"


check("sd", sd)
check("wifi", wifi)
check("utc", time.gmtime)
check("timezone", tz)
check("weather", weather)
check("audio", audio)
check("poweroff", poweroff)
