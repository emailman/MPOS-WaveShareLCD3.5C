# Boot service: make the top drawer's power icon a real power-off on the
# Waveshare ESP32-S3-Touch-LCD-3.5C.
#
# Stock MPOS (mpos/ui/topmenu.py, poweroff_cb) stops the current app, calls the
# board module's power_off() if it has one, then machine.deepsleep() with no
# wake source. This board's file has no power_off(), so only the ESP32 sleeps:
# the AXP2101 PMU keeps every rail on (LCD, camera, codec, IMU, SD), and only
# RESET or a power cycle brings it back.
#
# This service adds power_off() to the already-imported board module. It
# flushes and unmounts the SD card, then tells the AXP2101 to shut down every
# rail - the same as holding the case PWR button for 6 s. A short press of PWR
# turns the board back on. If the PMU doesn't cut power, power_off() returns
# and MPOS deep-sleeps as before.
#
# poweroff_cb looks the board module up with importlib, which this MPOS build
# lacks, so the service also registers a minimal importlib (v1.0.1).

import sys
import time
import logging
from mpos.app.service import Service
from mpos import DeviceInfo

logger = logging.getLogger("edu.ericm.poweroff")

SD_MOUNT = "/sdcard"

_board = None


def _power_off():
    logger.info("Powering off via AXP2101")
    try:
        import os
        if hasattr(os, "sync"):
            os.sync()
        try:
            os.umount(SD_MOUNT)
        except Exception:
            pass                    # not mounted
    except Exception as e:
        logger.warning("SD flush/unmount failed: %s", e)
    try:
        time.sleep_ms(100)
        _board.pmu.shutdown()
        time.sleep_ms(500)
        logger.warning("AXP2101 shutdown had no effect; falling back to deep sleep")
    except Exception as e:
        logger.error("AXP2101 shutdown failed: %s", e)


class PowerOffBootService(Service):

    def onStart(self, intent=None):
        global _board
        name = "mpos.board." + DeviceInfo.get_hardware_id()
        board = sys.modules.get(name)
        if board is None:
            logger.warning("Board module %s not loaded; power-off hook not installed", name)
            return
        if getattr(board, "pmu", None) is None:
            logger.warning("%s has no pmu; power-off hook not installed", name)
            return
        if hasattr(board, "power_off"):
            logger.info("%s already has power_off(); leaving it alone", name)
            return
        _board = board
        board.power_off = _power_off
        _ensure_importlib()
        logger.info("Power-off hook installed")


def _ensure_importlib():
    """poweroff_cb finds the board module with importlib.import_module(), but
    this MPOS build has no importlib: the ImportError is swallowed (logged at
    debug level only) and the hook is skipped. Register a minimal stand-in
    with just import_module(), if the real one is missing."""
    try:
        import importlib
        if hasattr(importlib, "import_module"):
            return
    except ImportError:
        pass

    class _ImportLib:
        @staticmethod
        def import_module(name, package=None):
            __import__(name)
            return sys.modules[name]

    sys.modules["importlib"] = _ImportLib()
    logger.info("Registered a minimal importlib (import_module only)")
