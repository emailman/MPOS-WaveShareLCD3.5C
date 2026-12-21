# SD Card Mount for the Waveshare ESP32-S3-Touch-LCD-3.5C.
#
# The stock MPOS board file for this board never calls SDCardManager.init(), so
# /sdcard is not mounted. The slot is wired for 1-bit SDMMC (from Waveshare's demo
# code, confirmed on the board): CLK = GPIO 11, CMD = GPIO 10, D0 = GPIO 9.
#
# SDMountBootService mounts the card at boot; SDMountStatus is the launcher screen.

import os
import logging
import lvgl as lv
from mpos import Activity
from mpos.app.service import Service
from mpos.sdcard import SDCardManager, _MOUNT_POINT as MOUNT_POINT

logger = logging.getLogger("edu.ericm.sdmount")

SD_CLK = 11
SD_CMD = 10
SD_D0 = 9


def mount_sd():
    """Set up SDCardManager for this board and mount at /sdcard. Never formats."""
    if SDCardManager.is_mounted():
        return True
    # Release any earlier SDCard object so the slot can be set up again
    # (e.g. after a card was swapped or a mount attempt with no card).
    raw = SDCardManager.get_raw()
    old = getattr(raw, "_sdcard", None) if raw else None
    if old is not None:
        try:
            old.deinit()
        except Exception:
            pass
    SDCardManager.init(cmd_pin=SD_CMD, clk_pin=SD_CLK, d0_pin=SD_D0, slot=1, width=1)
    raw = SDCardManager.get_raw()
    if raw is None or getattr(raw, "_sdcard", None) is None:
        return False  # init failed, usually no card in the slot
    return SDCardManager.mount()


def unmount_sd():
    try:
        os.umount(MOUNT_POINT)
    except OSError as e:
        logger.warning("unmount %s failed: %s", MOUNT_POINT, e)
    raw = SDCardManager.get_raw()
    old = getattr(raw, "_sdcard", None) if raw else None
    if old is not None:
        try:
            old.deinit()
        except Exception:
            pass


def sd_status():
    """Return (mounted, total_bytes, free_bytes, entries) for /sdcard."""
    if MOUNT_POINT.lstrip("/") not in os.listdir("/"):
        return False, 0, 0, 0
    try:
        s = os.statvfs(MOUNT_POINT)
        entries = len(os.listdir(MOUNT_POINT))
    except OSError:
        return False, 0, 0, 0
    return True, s[0] * s[2], s[0] * s[3], entries


def fmt_size(n):
    if n >= 1024 ** 3:
        return "%.2f GB" % (n / 1024 ** 3)
    return "%.1f MB" % (n / 1024 ** 2)


class SDMountBootService(Service):

    def onStart(self, intent=None):
        try:
            if mount_sd():
                logger.info("SD card mounted at %s", MOUNT_POINT)
            else:
                logger.warning("SD card not mounted (no card, or unreadable format)")
        except Exception as e:
            logger.error("SD mount boot service failed: %s", e)


class SDMountStatus(Activity):

    def onCreate(self):
        self.timer = None
        self.screen = lv.obj()
        self.screen.set_style_pad_all(12, 0)
        disp = lv.display_get_default()
        landscape = disp.get_horizontal_resolution() > disp.get_vertical_resolution()

        # Flex layout: info panel + button panel side by side in landscape
        # (this board runs 480x320), stacked in portrait. Nothing overlaps.
        self.screen.set_flex_flow(lv.FLEX_FLOW.ROW if landscape else lv.FLEX_FLOW.COLUMN)
        self.screen.set_style_pad_gap(12, 0)

        info = lv.obj(self.screen)
        info.remove_style_all()
        info.set_flex_flow(lv.FLEX_FLOW.COLUMN)
        info.set_style_pad_gap(8, 0)
        info.set_flex_grow(1)
        if landscape:
            info.set_height(lv.pct(100))
        else:
            info.set_width(lv.pct(100))

        title = lv.label(info)
        title.set_text("SD Card")
        title.set_style_text_font(lv.font_montserrat_24, 0)

        self.state_label = lv.label(info)
        self.state_label.set_style_text_font(lv.font_montserrat_20, 0)

        self.bar = lv.bar(info)
        self.bar.set_size(lv.pct(100), 16)
        self.bar.set_range(0, 1000)

        self.info_label = lv.label(info)
        self.info_label.set_style_text_line_space(4, 0)

        self.msg_label = lv.label(info)
        self.msg_label.set_width(lv.pct(100))
        self.msg_label.set_long_mode(lv.label.LONG_MODE.WRAP)
        self.msg_label.set_style_text_color(lv.color_hex(0x888888), 0)
        self.msg_label.set_text("")

        buttons = lv.obj(self.screen)
        buttons.remove_style_all()
        buttons.set_flex_flow(lv.FLEX_FLOW.COLUMN if landscape else lv.FLEX_FLOW.ROW)
        buttons.set_flex_align(lv.FLEX_ALIGN.END, lv.FLEX_ALIGN.CENTER, lv.FLEX_ALIGN.CENTER)
        buttons.set_style_pad_gap(12, 0)
        if landscape:
            buttons.set_size(150, lv.pct(100))
        else:
            buttons.set_size(lv.pct(100), lv.SIZE_CONTENT)

        self.action_btn = lv.button(buttons)
        self.action_btn.set_size(140, 56)
        self.action_btn.add_event_cb(self.on_action, lv.EVENT.CLICKED, None)
        self.action_label = lv.label(self.action_btn)
        self.action_label.center()

        refresh_btn = lv.button(buttons)
        refresh_btn.set_size(140, 56)
        refresh_btn.add_event_cb(lambda e: self.refresh(), lv.EVENT.CLICKED, None)
        refresh_label = lv.label(refresh_btn)
        refresh_label.set_text(lv.SYMBOL.REFRESH + " Refresh")
        refresh_label.center()

        self.mounted = False
        self.refresh()
        self.setContentView(self.screen)

    def onResume(self, screen):
        super().onResume(screen)
        self.refresh()
        self.timer = lv.timer_create(lambda t: self.refresh(), 3000, None)

    def onPause(self, screen):
        super().onPause(screen)
        if self.timer:
            self.timer.delete()
            self.timer = None

    def refresh(self):
        mounted, total, free, entries = sd_status()
        self.mounted = mounted
        if mounted:
            self.state_label.set_text(lv.SYMBOL.SD_CARD + " Mounted")
            self.state_label.set_style_text_color(lv.color_hex(0x2E9E44), 0)
            used = total - free
            self.bar.set_value(int(used * 1000 // total) if total else 0, False)
            self.info_label.set_text(
                "Path:   %s\nSize:   %s\nUsed:   %s\nFree:   %s\nItems in root:  %d"
                % (MOUNT_POINT, fmt_size(total), fmt_size(used),
                   fmt_size(free), entries))
            self.action_label.set_text(lv.SYMBOL.EJECT + " Unmount")
        else:
            self.state_label.set_text(lv.SYMBOL.WARNING + " Not mounted")
            self.state_label.set_style_text_color(lv.color_hex(0xD9822B), 0)
            self.bar.set_value(0, False)
            self.info_label.set_text(
                "Pins:  CLK %d   CMD %d   D0 %d\nMode:  1-bit SDIO" % (SD_CLK, SD_CMD, SD_D0))
            self.action_label.set_text(lv.SYMBOL.DOWNLOAD + " Mount")
        self.action_label.center()

    def on_action(self, e):
        try:
            if self.mounted:
                unmount_sd()
                self.msg_label.set_text("Unmounted. Safe to remove the card.")
            elif mount_sd():
                self.msg_label.set_text("Mounted.")
            else:
                self.msg_label.set_text("Mount failed. Is a FAT-formatted card inserted?")
        except Exception as ex:
            self.msg_label.set_text("Error: %s" % ex)
        self.refresh()
