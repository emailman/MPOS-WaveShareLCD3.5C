# Camera Demo 1 for the Waveshare ESP32-S3-Touch-LCD-3.5C.
#
# Tests the built-in OV5640: live preview, still capture and saving to SD.
#
# Live (starts when the app opens): the camera runs and each frame is copied into
# the app's own buffer and drawn, with the frame rate shown. Capture (or Stop
# live) freezes the frame on screen and turns the camera off. The camera is also
# turned off whenever the app goes to the background.
#
# Capture while not live: the camera is turned on, throws away a few warm-up
# frames (so auto exposure / white balance settle), keeps one, and turns off.
#
# Size: 240x240 is the largest uncompressed (RGB565) frame the camera driver can
# set up: its DMA buffers need internal RAM, and even 320x240 fails with
# ESP_FAIL. Bigger pictures use the OV5640's own JPEG output, which works up to
# its full 2560x1920 (5 MP). They are saved straight to the SD card as
# IMG_nnnn.jpg; the screen keeps showing the frozen preview frame, because
# decoding a 5 MP JPEG would need ~10 MB of RAM.
#
# The camera is reached through MPOS's CameraManager; the board file supplies the
# pins (XCLK 38, PCLK 41, VSYNC 17, HREF 18, D0-D7 45/47/48/46/42/40/39/21, SCCB on
# the shared I2C bus) and says the sensor is mounted rotated 90 degrees.
#
# "Test pattern" switches on the sensor's colour-bar generator. If the bars look
# right but a real picture does not, the problem is the sensor/lens, not the
# data path or the display.
#
# "Save to SD" writes the picture on screen to /sdcard/camera_demo_1/IMG_nnnn.bmp
# (24-bit BMP, turned the same way as on screen). The firmware has no JPEG
# encoder, and BMP opens in MPOS's Image View and on any PC. The card is mounted
# by the edu.ericm.sdmount boot service.

import os
import struct
import time
import logging
import micropython
import lvgl as lv
from mpos import Activity, CameraManager
from mpos.sdcard import _MOUNT_POINT as SD_MOUNT

logger = logging.getLogger("edu.ericm.camera_demo_1")

SAVE_DIR = SD_MOUNT + "/camera_demo_1"

# Square frame: it stays the same shape after the board's 90-degree rotation.
CAM_W = 240
CAM_H = 240
WARMUP_FRAMES = 8          # frames thrown away before the kept one
FRAME_TIMEOUT_MS = 3000    # give up if the sensor sends nothing for this long
EXTRA_ROTATION = 180       # degrees on top of the board file's correction

# Still sizes offered in the Size menu: (label, width, height, FrameSize name).
# FrameSize None = 240x240 RGB565 through CameraManager, saved as BMP.
STILL_SIZES = (
    ("240x240 BMP", 240, 240, None),
    ("640x480 JPEG", 640, 480, "VGA"),
    ("1280x720 JPEG", 1280, 720, "HD"),
    ("1600x1200 JPEG", 1600, 1200, "UXGA"),
    ("2560x1920 JPEG", 2560, 1920, "QSXGA"),
)
JPEG_QUALITY = 10          # esp32-camera scale: lower number = better quality
JPEG_WARMUP_FRAMES = 5

# Camera pins, copied from the MPOS board file (its init only offers RGB565 and
# grayscale, so JPEG mode opens the camera directly with the same settings).
CAM_PINS = dict(
    data_pins=[45, 47, 48, 46, 42, 40, 39, 21],  # Y2..Y9
    vsync_pin=17, href_pin=18, pclk_pin=41, xclk_pin=38, xclk_freq=20000000,
    sda_pin=-1, scl_pin=-1, sccb_i2c_port=0,     # SCCB on the board's shared I2C bus
    powerdown_pin=-1, reset_pin=-1,
)


def open_camera(w, h, colormode=True, colorbar=False):
    """Switch the camera on. Returns (hw, cam, info); close with close_camera().

    Raises RuntimeError with a readable message.
    """
    cams = CameraManager.get_cameras()
    if not cams:
        raise RuntimeError("No camera registered by the board file")
    hw = cams[0]
    cam = hw.init(w, h, colormode)
    if cam is None:
        raise RuntimeError("Camera init failed (is the flex cable seated?)")
    info = {"name": hw.name, "rotation": hw.get_rotation_degrees(),
            "swap": hw.get_rgb565_byte_swap(), "w": w, "h": h}
    try:
        info["sensor"] = cam.get_sensor_name()
    except Exception:
        info["sensor"] = "?"
    try:
        cam.set_vflip(hw.get_default_vflip())
        cam.set_colorbar(colorbar)
    except Exception as e:
        logger.warning("camera setting failed: %s", e)
    return hw, cam, info


def close_camera(hw, cam):
    try:
        hw.deinit(cam)
    except Exception as e:
        logger.warning("camera deinit failed: %s", e)


def take_still(w, h, colormode=True, colorbar=False):
    """Switch the camera on, capture one frame, switch it off.

    Returns (bytes, info_dict). Raises RuntimeError with a readable message.
    """
    hw, cam, info = open_camera(w, h, colormode, colorbar)
    try:
        t0 = time.ticks_ms()
        frame = None
        got = 0
        while got <= WARMUP_FRAMES:
            buf = hw.capture(cam, colormode)
            if buf is None or len(buf) == 0:
                if time.ticks_diff(time.ticks_ms(), t0) > FRAME_TIMEOUT_MS:
                    raise RuntimeError("No frame from the sensor after %d ms"
                                       % FRAME_TIMEOUT_MS)
                time.sleep_ms(10)
                continue
            got += 1
            if got > WARMUP_FRAMES:
                frame = bytes(buf)   # copy out of the camera's frame buffer
            try:
                cam.free_buffer()
            except Exception:
                pass
            t0 = time.ticks_ms()
        if len(frame) < w * h * (2 if colormode else 1):
            raise RuntimeError("Short frame at %dx%d: %d bytes" % (w, h, len(frame)))
        info["bytes"] = len(frame)
        return frame, info
    finally:
        close_camera(hw, cam)


def take_jpeg(framesize_name, colorbar=False):
    """Capture one JPEG at the given FrameSize. Returns (jpeg_bytes, info).

    Raises RuntimeError with a readable message.
    """
    from camera import Camera, GrabMode, PixelFormat, FrameSize
    hw = CameraManager.get_cameras()[0]
    info = {"rotation": hw.get_rotation_degrees(), "swap": False}
    try:
        cam = Camera(pixel_format=PixelFormat.JPEG,
                     frame_size=getattr(FrameSize, framesize_name),
                     grab_mode=GrabMode.LATEST, fb_count=1, **CAM_PINS)
    except Exception as e:
        raise RuntimeError("JPEG camera init failed (%s). If this keeps "
                           "happening, restart the board: internal RAM may be "
                           "used up." % e)
    try:
        try:
            cam.set_vflip(hw.get_default_vflip())
            cam.set_colorbar(colorbar)
            cam.set_quality(JPEG_QUALITY)
        except Exception as e:
            logger.warning("camera setting failed: %s", e)
        info["w"] = cam.get_pixel_width()
        info["h"] = cam.get_pixel_height()
        t0 = time.ticks_ms()
        got = 0
        jpeg = None
        while got <= JPEG_WARMUP_FRAMES:
            buf = cam.capture()
            if buf is None or len(buf) == 0:
                if time.ticks_diff(time.ticks_ms(), t0) > FRAME_TIMEOUT_MS:
                    raise RuntimeError("No frame from the sensor after %d ms"
                                       % FRAME_TIMEOUT_MS)
                time.sleep_ms(10)
                continue
            got += 1
            if got > JPEG_WARMUP_FRAMES:
                jpeg = bytes(buf)
            try:
                cam.free_buffer()
            except Exception:
                pass
            t0 = time.ticks_ms()
        if jpeg[:2] != b"\xff\xd8":
            raise RuntimeError("Camera returned data that is not a JPEG")
        return jpeg, info
    finally:
        try:
            cam.deinit()
        except Exception as e:
            logger.warning("camera deinit failed: %s", e)


def add_exif_orientation(jpeg, rot):
    """Return the JPEG with an EXIF Orientation tag for a clockwise rotation.

    The pixels stay as the sensor sent them; PC viewers and browsers turn the
    picture upright from the tag.
    """
    orientation = {0: 1, 90: 6, 180: 3, 270: 8}[rot]
    tiff = (b"MM\x00\x2a" + struct.pack(">I", 8)       # big-endian TIFF header
            + struct.pack(">H", 1)                       # one IFD entry
            + struct.pack(">HHIHH", 0x0112, 3, 1, orientation, 0)
            + struct.pack(">I", 0))                      # no next IFD
    payload = b"Exif\x00\x00" + tiff
    app1 = b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload
    pos = 2                                              # after SOI
    if jpeg[2:4] == b"\xff\xe0":                         # keep JFIF APP0 first
        pos = 4 + struct.unpack(">H", jpeg[4:6])[0]
    return jpeg[:pos] + app1 + jpeg[pos:]


def display_rotation(info):
    """Clockwise rotation (0/90/180/270) that makes the raw frame upright.

    Countering the board file's 90 degrees alone left the picture upside down on
    this unit (checked 2026-12-20), so EXTRA_ROTATION is added.
    """
    return (EXTRA_ROTATION - info["rotation"]) % 360


@micropython.viper
def _fill_bmp(src: ptr8, dst: ptr8, w: int, h: int, color: int, rot: int):
    # src: w x h frame, RGB565 little-endian (color=1) or 8-bit gray (color=0).
    # dst: 24-bit BGR pixel rows, bottom-up as BMP stores them, rotated rot
    # degrees clockwise. Output is ow x oh; ow * 3 must be a multiple of 4.
    if rot == 90 or rot == 270:
        ow = h
        oh = w
    else:
        ow = w
        oh = h
    dy = 0
    while dy < oh:
        o = (oh - 1 - dy) * ow * 3
        dx = 0
        while dx < ow:
            if rot == 90:
                sx = dy
                sy = h - 1 - dx
            elif rot == 180:
                sx = w - 1 - dx
                sy = h - 1 - dy
            elif rot == 270:
                sx = w - 1 - dy
                sy = dx
            else:
                sx = dx
                sy = dy
            i = sy * w + sx
            if color:
                v = src[2 * i] | (src[2 * i + 1] << 8)
                r = (v >> 11) & 31
                g = (v >> 5) & 63
                b = v & 31
                r = (r << 3) | (r >> 2)
                g = (g << 2) | (g >> 4)
                b = (b << 3) | (b >> 2)
            else:
                r = src[i]
                g = r
                b = r
            dst[o] = b
            dst[o + 1] = g
            dst[o + 2] = r
            o += 3
            dx += 1
        dy += 1


def frame_to_bmp(frame, w, h, colormode, rot):
    """Return a complete 24-bit BMP file (bytearray) for a camera frame."""
    ow, oh = (h, w) if rot in (90, 270) else (w, h)
    if (ow * 3) % 4:
        raise ValueError("BMP row padding not supported for width %d" % ow)
    pix_size = ow * oh * 3
    header = struct.pack("<2sIHHI", b"BM", 54 + pix_size, 0, 0, 54)
    dib = struct.pack("<IiiHHIIiiII", 40, ow, oh, 1, 24, 0, pix_size,
                      2835, 2835, 0, 0)
    out = bytearray(54 + pix_size)
    out[0:14] = header
    out[14:54] = dib
    pixels = memoryview(out)[54:]
    _fill_bmp(frame, pixels, w, h, 1 if colormode else 0, rot)
    return out


def sd_mounted():
    try:
        os.statvfs(SD_MOUNT)
        return SD_MOUNT.lstrip("/") in os.listdir("/")
    except OSError:
        return False


def next_save_path(ext="bmp"):
    """Make SAVE_DIR if needed and return the next free IMG_nnnn.<ext> path.

    BMP and JPEG files share one number sequence.
    """
    try:
        os.mkdir(SAVE_DIR)
    except OSError:
        pass  # already there
    top = 0
    for name in os.listdir(SAVE_DIR):
        if name.startswith("IMG_") and "." in name:
            try:
                top = max(top, int(name[4:name.index(".")]))
            except ValueError:
                pass
    return "%s/IMG_%04d.%s" % (SAVE_DIR, top + 1, ext)


def save_bytes(data, ext):
    """Write ready-made file data (e.g. a JPEG) to the SD card. Returns path."""
    if not sd_mounted():
        raise RuntimeError("No SD card mounted at %s" % SD_MOUNT)
    s = os.statvfs(SD_MOUNT)
    if s[0] * s[3] < len(data) + 4096:
        raise RuntimeError("SD card is full")
    path = next_save_path(ext)
    with open(path, "wb") as f:
        f.write(data)
    return path


def save_frame(frame, w, h, colormode, rot):
    """Write the frame to the SD card as a BMP. Returns (path, size)."""
    if not sd_mounted():
        raise RuntimeError("No SD card mounted at %s" % SD_MOUNT)
    bmp = frame_to_bmp(frame, w, h, colormode, rot)
    s = os.statvfs(SD_MOUNT)
    if s[0] * s[3] < len(bmp) + 4096:
        raise RuntimeError("SD card is full")
    path = next_save_path()
    with open(path, "wb") as f:
        f.write(bmp)
    return path, len(bmp)


class CameraDemo1(Activity):

    LIVE_PERIOD_MS = 40      # timer period; the sensor sets the real frame rate

    def onCreate(self):
        self.frame = None        # current still (bytes), what Save writes
        self.frame_color = True
        self.frame_rot = 0
        self.image_dsc = None
        self.busy = False
        self.saved_path = None   # path of the current still once saved
        # Live preview state
        self.live = None         # (hw, cam, info) while the preview runs
        self.live_buf = None     # our own copy of the latest frame
        self.live_color = True
        self.live_timer = None
        self.fps_frames = 0
        self.fps_t0 = 0

        disp = lv.display_get_default()
        scr_w = disp.get_horizontal_resolution()
        scr_h = disp.get_vertical_resolution()

        self.screen = lv.obj()
        self.screen.set_style_pad_all(8, 0)
        self.screen.remove_flag(lv.obj.FLAG.SCROLLABLE)

        # Picture box: a square as tall as the screen allows, on the left.
        box = min(scr_w, scr_h) - 16
        self.box = box
        self.frame_box = lv.obj(self.screen)
        self.frame_box.set_size(box, box)
        self.frame_box.align(lv.ALIGN.LEFT_MID, 0, 0)
        self.frame_box.set_style_pad_all(0, 0)
        self.frame_box.set_style_bg_color(lv.color_hex(0x202020), 0)
        self.frame_box.remove_flag(lv.obj.FLAG.SCROLLABLE)

        self.placeholder = lv.label(self.frame_box)
        self.placeholder.set_text("Starting camera...")
        self.placeholder.set_style_text_color(lv.color_hex(0xAAAAAA), 0)
        self.placeholder.set_style_text_align(lv.TEXT_ALIGN.CENTER, 0)
        self.placeholder.center()

        self.image = lv.image(self.frame_box)
        self.image.set_size(CAM_W, CAM_H)
        self.image.center()
        self.image.add_flag(lv.obj.FLAG.HIDDEN)

        # Side panel: size menu, buttons, options, status.
        side_w = scr_w - box - 16 - 10
        side = lv.obj(self.screen)
        side.remove_style_all()
        side.set_size(side_w, box)
        side.align(lv.ALIGN.RIGHT_MID, 0, 0)
        side.set_flex_flow(lv.FLEX_FLOW.COLUMN)
        side.set_style_pad_gap(6, 0)

        self.size_dd = lv.dropdown(side)
        self.size_dd.set_width(lv.pct(100))
        self.size_dd.set_options("\n".join(s[0] for s in STILL_SIZES))

        self.live_btn, self.live_label = self._button(side, "", self.on_live)
        self.capture_btn, _ = self._button(
            side, lv.SYMBOL.IMAGE + " Capture", self.on_capture)
        self.save_btn, _ = self._button(
            side, lv.SYMBOL.SD_CARD + " Save to SD", self.on_save)
        self.save_btn.add_state(lv.STATE.DISABLED)   # nothing to save yet

        self.color_cb = lv.checkbox(side)
        self.color_cb.set_text("Colour")
        self.color_cb.add_state(lv.STATE.CHECKED)
        self.color_cb.add_event_cb(self.on_option, lv.EVENT.VALUE_CHANGED, None)

        self.bars_cb = lv.checkbox(side)
        self.bars_cb.set_text("Test pattern")
        self.bars_cb.add_event_cb(self.on_option, lv.EVENT.VALUE_CHANGED, None)

        self.status = lv.label(side)
        self.status.set_width(lv.pct(100))
        self.status.set_long_mode(lv.label.LONG_MODE.WRAP)
        self.status.set_style_text_color(lv.color_hex(0x888888), 0)
        self.status.set_text("")

        self._update_live_button()
        self.setContentView(self.screen)

    def _button(self, parent, text, cb):
        btn = lv.button(parent)
        btn.set_size(lv.pct(100), 40)
        btn.add_event_cb(cb, lv.EVENT.CLICKED, None)
        label = lv.label(btn)
        label.set_text(text)
        label.center()
        return btn, label

    # ----- lifecycle: the camera only runs while the app is in front -----

    def onResume(self, screen):
        super().onResume(screen)
        if self.frame is None:      # first open: go straight to the preview
            self.start_live()

    def onPause(self, screen):
        super().onPause(screen)
        self.stop_live(keep_frame=True)

    def onDestroy(self, screen=None):
        self.stop_live(keep_frame=False)
        # Drop the picture before the screen goes away.
        if self.image_dsc:
            self.image.set_src(None)
            self.image_dsc = None
        self.frame = None
        self.live_buf = None

    # ----- live preview -----

    def start_live(self):
        if self.live is not None or self.busy:
            return
        colormode = self.color_cb.has_state(lv.STATE.CHECKED)
        colorbar = self.bars_cb.has_state(lv.STATE.CHECKED)
        try:
            self.live = open_camera(CAM_W, CAM_H, colormode, colorbar)
        except Exception as ex:
            logger.error("live start failed: %s", ex)
            self.live = None
            self.status.set_text("Camera failed: %s" % ex)
            self._update_live_button()
            return
        self.live_color = colormode
        n = CAM_W * CAM_H * (2 if colormode else 1)
        if self.live_buf is None or len(self.live_buf) != n:
            self.live_buf = bytearray(n)
        self.set_image(self.live_buf, colormode, self.live[2])
        self.fps_frames = 0
        self.fps_t0 = time.ticks_ms()
        self.status.set_text("Live\nCapture freezes the picture")
        self.save_btn.add_state(lv.STATE.DISABLED)
        self.live_timer = lv.timer_create(self._live_tick, self.LIVE_PERIOD_MS, None)
        self._update_live_button()

    def stop_live(self, keep_frame=True):
        """Stop the preview. With keep_frame, the last frame becomes the still."""
        if self.live is None:
            return
        if self.live_timer:
            self.live_timer.delete()
            self.live_timer = None
        hw, cam, info = self.live
        self.live = None
        close_camera(hw, cam)
        if keep_frame and self.fps_frames > 0:
            self.show_still(bytes(self.live_buf), self.live_color, info)
        self._update_live_button()

    def _live_tick(self, timer):
        if self.live is None:
            return
        hw, cam, info = self.live
        try:
            buf = hw.capture(cam, self.live_color)
        except Exception as ex:
            logger.error("live capture failed: %s", ex)
            return
        if buf is None:
            return
        n = len(self.live_buf)
        if len(buf) >= n:
            # Copy out of the camera's buffer so the screen never points at
            # memory the driver is about to reuse.
            memoryview(self.live_buf)[:] = memoryview(buf)[:n]
            self.image.set_src(self.image_dsc)   # makes LVGL redraw the data
            self.fps_frames += 1
        try:
            cam.free_buffer()
        except Exception:
            pass
        if self.fps_frames == 1:
            self.image.remove_flag(lv.obj.FLAG.HIDDEN)
            self.placeholder.add_flag(lv.obj.FLAG.HIDDEN)
        dt = time.ticks_diff(time.ticks_ms(), self.fps_t0)
        if dt >= 1000:
            self.status.set_text("Live  %.1f fps\nCapture freezes the picture"
                                 % (self.fps_frames * 1000 / dt))
            self.fps_frames = 1    # keep > 0: a frame has been shown
            self.fps_t0 = time.ticks_ms()

    def _update_live_button(self):
        if self.live is not None:
            self.live_label.set_text(lv.SYMBOL.PAUSE + " Stop live")
        else:
            self.live_label.set_text(lv.SYMBOL.PLAY + " Live")
        self.live_label.center()

    def on_live(self, e):
        if self.busy:
            return
        if self.live is not None:
            self.stop_live(keep_frame=True)
            self.status.set_text("Stopped. Last frame kept.")
        else:
            self.start_live()

    def on_option(self, e):
        # Colour mode needs the camera set up again; restart the preview.
        if self.live is not None:
            self.stop_live(keep_frame=False)
            self.start_live()

    # ----- stills -----

    def on_capture(self, e):
        if self.busy:
            return
        size = STILL_SIZES[self.size_dd.get_selected()]
        if size[3] is not None:
            self.start_jpeg_capture(size)
            return
        if self.live is not None:
            # Freeze the frame on screen: no warm-up needed, the camera is running.
            self.stop_live(keep_frame=True)
            self.status.set_text("Captured from live\n%dx%d %s"
                                 % (CAM_W, CAM_H,
                                    "RGB565" if self.frame_color else "gray"))
            return
        self.busy = True
        self.status.set_text("Capturing...")
        self.capture_btn.add_state(lv.STATE.DISABLED)
        self.save_btn.add_state(lv.STATE.DISABLED)
        # Run on the next timer tick so "Capturing..." gets drawn first.
        t = lv.timer_create(self._do_capture, 30, None)
        t.set_repeat_count(1)

    def _do_capture(self, timer):
        colormode = self.color_cb.has_state(lv.STATE.CHECKED)
        colorbar = self.bars_cb.has_state(lv.STATE.CHECKED)
        start = time.ticks_ms()
        try:
            frame, info = take_still(CAM_W, CAM_H, colormode, colorbar)
            self.show_still(frame, colormode, info)
            self.status.set_text(
                "OK in %d ms\nSensor: %s\n%dx%d %s"
                % (time.ticks_diff(time.ticks_ms(), start), info["sensor"],
                   CAM_W, CAM_H, "RGB565" if colormode else "gray"))
        except Exception as ex:
            logger.error("capture failed: %s", ex)
            self.status.set_text("Failed: %s" % ex)
        self.capture_btn.remove_state(lv.STATE.DISABLED)
        if self.frame is not None and self.saved_path is None:
            self.save_btn.remove_state(lv.STATE.DISABLED)
        self.busy = False

    def start_jpeg_capture(self, size):
        label, w, h, fs_name = size
        if not sd_mounted():
            self.status.set_text("No SD card: %s pictures are saved straight to "
                                 "the card" % label)
            return
        if self.live is not None:
            # Free the camera and keep the scene on screen as a preview.
            self.stop_live(keep_frame=True)
        self.busy = True
        self.status.set_text("Capturing %dx%d JPEG..." % (w, h))
        self.capture_btn.add_state(lv.STATE.DISABLED)
        self.save_btn.add_state(lv.STATE.DISABLED)
        self.live_btn.add_state(lv.STATE.DISABLED)
        t = lv.timer_create(lambda tm: self._do_jpeg(size), 30, None)
        t.set_repeat_count(1)

    def _do_jpeg(self, size):
        label, w, h, fs_name = size
        start = time.ticks_ms()
        try:
            jpeg, info = take_jpeg(fs_name, self.bars_cb.has_state(lv.STATE.CHECKED))
            jpeg = add_exif_orientation(jpeg, display_rotation(info))
            path = save_bytes(jpeg, "jpg")
            self.saved_path = path      # the frozen preview isn't saved again
            self.status.set_text("Saved %dx%d in %d ms\n%s\n%d KB"
                                 % (info["w"], info["h"],
                                    time.ticks_diff(time.ticks_ms(), start),
                                    path, len(jpeg) // 1024))
        except Exception as ex:
            logger.error("JPEG capture failed: %s", ex)
            self.status.set_text("Failed: %s" % ex)
            if self.frame is not None and self.saved_path is None:
                self.save_btn.remove_state(lv.STATE.DISABLED)
        self.capture_btn.remove_state(lv.STATE.DISABLED)
        self.live_btn.remove_state(lv.STATE.DISABLED)
        self.busy = False

    def show_still(self, frame, colormode, info):
        """Show a captured frame and make it the one Save writes."""
        self.set_image(frame, colormode, info)
        self.frame = frame
        self.frame_color = colormode
        self.frame_rot = display_rotation(info)
        self.saved_path = None
        self.save_btn.remove_state(lv.STATE.DISABLED)

    def set_image(self, data, colormode, info):
        bpp = 2 if colormode else 1
        if len(data) < CAM_W * CAM_H * bpp:
            raise RuntimeError("Short frame: %d bytes" % len(data))
        if colormode:
            cf = lv.COLOR_FORMAT.RGB565_SWAPPED if info["swap"] else lv.COLOR_FORMAT.RGB565
        else:
            cf = lv.COLOR_FORMAT.L8
        # LVGL draws straight from data; the caller keeps a reference to it
        # (self.frame or self.live_buf).
        self.image_dsc = lv.image_dsc_t({
            "header": {
                "magic": lv.IMAGE_HEADER_MAGIC,
                "w": CAM_W,
                "h": CAM_H,
                "stride": CAM_W * bpp,
                "cf": cf,
            },
            "data_size": CAM_W * CAM_H * bpp,
            "data": data,
        })
        self.image.set_src(self.image_dsc)
        self.image.set_pivot(CAM_W // 2, CAM_H // 2)
        # Undo the sensor's mounting rotation (LVGL uses tenths of a degree).
        self.image.set_rotation(10 * display_rotation(info))
        self.image.set_scale(self.box * 256 // CAM_W)
        self.image.center()
        self.image.remove_flag(lv.obj.FLAG.HIDDEN)
        self.placeholder.add_flag(lv.obj.FLAG.HIDDEN)

    def on_save(self, e):
        if self.busy or self.frame is None or self.live is not None:
            return
        self.busy = True
        self.status.set_text("Saving...")
        self.capture_btn.add_state(lv.STATE.DISABLED)
        self.save_btn.add_state(lv.STATE.DISABLED)
        t = lv.timer_create(self._do_save, 30, None)
        t.set_repeat_count(1)

    def _do_save(self, timer):
        start = time.ticks_ms()
        try:
            path, size = save_frame(self.frame, CAM_W, CAM_H,
                                    self.frame_color, self.frame_rot)
            self.saved_path = path
            self.status.set_text("Saved in %d ms\n%s\n%d KB"
                                 % (time.ticks_diff(time.ticks_ms(), start),
                                    path, size // 1024))
        except Exception as ex:
            logger.error("save failed: %s", ex)
            self.status.set_text("Save failed: %s" % ex)
        self.capture_btn.remove_state(lv.STATE.DISABLED)
        if self.saved_path is None:
            self.save_btn.remove_state(lv.STATE.DISABLED)   # allow a retry
        self.busy = False
