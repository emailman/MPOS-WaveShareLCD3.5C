---
name: waveshare-mpos-restore
description: Restore the Waveshare ESP32-S3-Touch-LCD-3.5C after its flash has been totally erased (or is about to be) - flash stock MicroPythonOS 0.24.0 from firmware/, reinstall every edu.ericm.* app in this project plus Fib Spiral, set the time zone, and check the SD mount, clock and top-bar weather. Use when the user asks to reflash, restore, rebuild or recover MPOS or the apps on this board, or says the board was erased or wiped.
---

# Restore MPOS and the project's apps on the Waveshare 3.5C

A full flash erase wipes MPOS and everything in `/apps`, `/prefs` and `/data`: the apps, Wi-Fi,
time zone and the Weather zip code. The **SD card is not touched**. Takes about 10 minutes, most
of it the 16 MB flash write.

Run from the project root in the Bash tool. Set these first in every Bash call:

```
FN="/c/Users/ericm/PycharmProjects/Freenove FNK0104N Programs"
MP="$FN/.venv/Scripts/mpremote.exe"; ET="$FN/.venv/Scripts/esptool.exe"
```

Don't use the bare `python` on PATH (it hangs), and don't use MPOS's `install.sh`.

## 1. Look at the board first

```
"$MP" devs
```

- Normal MPOS is **COM5**, `303a:4001`. Download mode is `303a:1001`, on a different COM number.
- If the board still runs MPOS and is only *about* to be erased, list what's on it
  (`timeout 30 "$MP" connect COM5 fs ls :/apps`, and `:/data`). Anything that isn't a copy of a
  project folder (App Store apps, files made on the board) will be lost. Tell the user and ask
  before going on. `/prefs` holds the Wi-Fi password and the user's zip code: don't copy it to the
  PC unless the user asks.
- If it's already erased, it shows only as a `303a:1001` port, or not at all. Go on to step 2.

## 2. Download mode (the user has to do this)

esptool can't auto-reset this board under TinyUSB. Ask the user to **hold BOOT, press and release
RST, then let go of BOOT**. Then wait for the port:

```
for i in $(seq 1 90); do "$MP" devs | grep -q '303a:1001' && break; sleep 2; done; "$MP" devs
```

Use the COM port on the `303a:1001` line as `$DL` below.

## 3. Flash MPOS

The image is `firmware/MicroPythonOS_esp32s3_0.24.0.bin`: the official 0.24.0 release (2026-12-09,
the build that was on the board), ESP32-S3, 16 MB, DIO. It's a full 16 MB image from 0x0, so it
overwrites the filesystem as well.

If the file is missing, download it again and check the hash:

```
curl -sSL -o firmware/MicroPythonOS_esp32s3_0.24.0.bin https://github.com/MicroPythonOS/MicroPythonOS/releases/download/0.24.0/MicroPythonOS_esp32s3_0.24.0.bin
sha256sum firmware/MicroPythonOS_esp32s3_0.24.0.bin
# must be 91a7cd1bdff373aabb0214ab25d6501242f88741b5d2730f70cf95a6318989c1
```

Flash it (run in the background or with a long timeout, since it takes several minutes):

```
"$ET" --chip esp32s3 --port $DL --baud 460800 --before no-reset --after watchdog-reset write-flash --erase-all 0x0 firmware/MicroPythonOS_esp32s3_0.24.0.bin
```

- `--before no-reset` because download mode was entered by hand. `--after watchdog-reset`
  because `hard-reset` doesn't leave the bootloader after a manual entry.
- It must end with "Hash of data verified". If it fails partway, have the user enter download
  mode again and rerun. A lower `--baud 115200` helps if the USB link is flaky.
- If it stays on `303a:1001` afterwards, ask the user to press RST.
- Only if the user asks for a newer MPOS: download that release's `MicroPythonOS_esp32s3_<ver>.bin`
  into `firmware/`. Then check the log for "top bar not changed" after step 6, because the
  Weather app depends on MPOS internals.

Wait for COM5 (`303a:4001`), then give MPOS ~20 s to boot:

```
for i in $(seq 1 60); do "$MP" devs | grep -q '303a:4001' && break; sleep 2; done; sleep 20
timeout 30 "$MP" connect COM5 exec "import os, sys; print(sys.version); print(os.listdir('/')); print(os.listdir('/apps'))"
```

## 4. Install the apps

Every `edu.ericm.*` folder in this project (8 as of 2026-12-22), plus Fib Spiral from the
Freenove project. One mpremote call per app:

```
timeout 30 "$MP" connect COM5 fs mkdir :/apps 2>/dev/null
for a in edu.ericm.*/ "$FN/mpos_apps/edu.ericm.fibspiral/"; do
  a="${a%/}"; echo "== $a"; timeout 180 "$MP" connect COM5 fs cp -r "$a" :/apps/ || echo "FAILED: $a"
done
```

| App | Folder | Kind |
|---|---|---|
| SD Card | `edu.ericm.sdmount` | boot service: mounts `/sdcard`, plus a status screen |
| Time Sync | `edu.ericm.ntpsync` | hidden boot service: PCF85063 RTC plus NTP retries |
| Weather | `edu.ericm.weather` | boot service: top-bar weather and time zone, plus a zip screen |
| PCM5102 Audio | `edu.ericm.pcm5102` | hidden boot service: external DAC as the default output |
| Power Off | `edu.ericm.poweroff` | hidden boot service: the drawer's power icon cuts every rail through the AXP2101 |
| Camera Demo 1 | `edu.ericm.camera_demo_1` | app |
| Tilt Table | `edu.ericm.tilt_table` | app |
| Tilt Maze | `edu.ericm.imu1` | app |
| Fib Spiral | `Freenove FNK0104N Programs/mpos_apps/edu.ericm.fibspiral` | app |

If a new `edu.ericm.*` folder has been added since, the loop picks it up. Update the table and
the count here.

## 5. Time zone

The erase resets it to UTC. Last known setting: UTC-7 shown as **MST**. That is America/Denver
(the other board uses it), but America/Phoenix also shows MST in winter, so confirm with the user.
Then write it with a script in the scratchpad, run with `timeout 30 "$MP" connect COM5 run <script>`:

```python
from mpos import SharedPreferences
e = SharedPreferences("com.micropythonos.settings").edit()
e.put_string("timezone", "America/Denver")
e.commit()
print(SharedPreferences("com.micropythonos.settings").get_string("timezone", None))
```

If that key doesn't stick on this MPOS version, have the user set it in Settings on the screen.

Then reset so the launcher and boot services pick everything up:

```
timeout 30 "$MP" connect COM5 reset
```

## 6. Hand off to the user

Only the user can do these, on the screen:

1. **Wi-Fi:** Settings > Wi-Fi, join their network.
2. **Weather zip code:** open the Weather app and type it on the keypad. Don't ask for it in chat,
   and never write it into the project, notes or memory: it stays on the board only.
3. Check the launcher shows SD Card, Weather, Camera Demo 1, Tilt Table, Tilt Maze and Fib Spiral.
   Time Sync and PCM5102 Audio are hidden on purpose.
4. Tilt Table and Tilt Maze need a level calibration again.
5. The stock 0.24.0 image already includes uPyStore, QuasiBird, Nostr, Display Wallet and the
   com.micropythonos.* games. Anything else from the App Store must be reinstalled.

## 7. Check

After Wi-Fi is up (wait ~60 s), run the check script:

```
timeout 60 "$MP" connect COM5 run .claude/skills/waveshare-mpos-restore/check_board.py
```

Look for:
- every project app listed with `OK`
- `/sdcard mounted` (if a card is in the slot: if not, reseat it until it clicks)
- `wifi: True`, and a year of 2026 or later in `utc`
- `weather: temp=...` with no error (`temp=None` until the first fetch, ~15-60 s after Wi-Fi)
- `timezone:` as set in step 5, and `PCM5102` among the audio outputs

The top bar should read like `MST 27°F [icon] Cloudy`. If it shows the chip temperature and a bell,
check the log for "top bar not changed". MPOS's own NTP try logs `ETIMEDOUT`: that's expected,
because Time Sync retries. Keep mpremote calls short, since the UI stalls while one is attached.

## Gotchas

- First boot after a flash that changes the NVS size: Wi-Fi may stay off until one more RST.
- Opening the download-mode port with pyserial can drop the board back into download mode. Leave it
  with `"$ET" --port $DL --before no-reset --after watchdog-reset read-mac`.
- After reinstalling a single app, reset the board, or MPOS keeps running the old code.
- No RTC battery is fitted, so the clock shows 2000 until Wi-Fi connects and NTP runs.
- Never loop TX to RX on the header: it feeds the UART REPL its own output.
- Full board details are in `waveshare_board_notes.md`.
