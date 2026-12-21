"""Tilt Table for MicroPythonOS on the Waveshare ESP32-S3-Touch-LCD-3.5C
Tilt the board to roll a ball around in a square.

Ported from the FNK0104N version, which needed an external GY-521
(MPU-6050). This board has an onboard QMI8658 IMU (I2C 0x6B), which the
MPOS board file already sets up, so the app reads it through MPOS's
SensorManager instead of its own driver. SensorManager gives
acceleration in m/s^2; it is converted to g here so the physics
constants are the same as the original.

The ball rolls on a 256 px square table centered on the 480x320
screen (it fits exactly under MPOS's 32 px top bar),
bouncing off the table's edges.

When the app opens (and whenever it comes back to the foreground,
or Level/Center is tapped) the current position is zeroed as level
and the ball goes back to the center. Hold the board the way you
want "flat" to be for the first half-second.

Everything runs off one lv.timer (TICK_MS) on the LVGL thread.
Only the ball moves, so plain LVGL objects are fast enough.
"""

import math
import time

import lvgl as lv
from mpos import Activity
from mpos.sensor_manager import SensorManager

STANDARD_G = 9.80665                # m/s^2 per g

SCREEN_W, SCREEN_H = 480, 320
SIZE = 256                          # table side, border included
EDGE = 4                            # border width
TABLE_X = (SCREEN_W - SIZE) // 2    # 112
TABLE_Y = (SCREEN_H - SIZE) // 2    # 32, just under MPOS's top bar
INNER = SIZE - 2 * EDGE             # the floor the ball rolls on
BALL_R = 12

TICK_MS = 30
CALIB_TICKS = 10                    # show "Hold level..." timer
CALIB_SAMPLES = 50
# Screen axis <- (sensor accel index, sign). Checked on this board's
# QMI8658 in MPOS's landscape orientation (USB port on the right):
# X kept from the FNK0104N version, Y sign flipped.
AXIS_X = (0, -1)
AXIS_Y = (1, -1)
DEAD_ZONE = 0.02                    # g
ACCEL_PX = 1500.0                   # px/s^2 per g of tilt
FRICTION = 0.985                    # velocity multiplier per tick
MAX_SPEED = 600.0                   # px/s
BOUNCE = 0.4

BG = 0x101418                       # dark gray
FLOOR = 0x14532D                    # dark green
EDGE_COLOR = 0x8FB3D9               # light blue
BALL_COLOR = 0xF97362               # salmon
TEXT = 0xE8EDF2                     # off-white


class TiltTable(Activity):

    def onCreate(self):
        self.accel = None
        self.bias = (0.0, 0.0, 0.0)
        self.timer = None
        self.state = "no_sensor"

        screen = lv.obj()
        screen.set_style_bg_color(lv.color_hex(BG), 0)
        screen.set_style_pad_all(0, 0)
        screen.remove_flag(lv.obj.FLAG.SCROLLABLE)

        # status text in the left margin
        self.info = lv.label(screen)
        self.info.set_width(TABLE_X - 16)
        self.info.set_long_mode(lv.label.LONG_MODE.WRAP)
        self.info.set_pos(8, TABLE_Y + 8)
        self.info.set_style_text_font(lv.font_montserrat_16, 0)
        self.info.set_style_text_color(lv.color_hex(TEXT), 0)
        self.info.set_text("")

        # re-level (and re-center) button in the right margin
        level = lv.button(screen)
        level.set_size(SCREEN_W - TABLE_X - SIZE - 8, 36)
        level.set_pos(TABLE_X + SIZE + 4, TABLE_Y + 8)
        level.set_style_pad_hor(2, 0)
        level.add_event_cb(lambda e: self._start_calibration(),
                           lv.EVENT.CLICKED, None)
        ll = lv.label(level)
        ll.set_text("Level/Center")
        ll.set_style_text_font(lv.font_montserrat_14, 0)
        ll.center()

        # the table: border drawn as the box's own border,
        # floor inside it
        table = lv.obj(screen)
        table.remove_style_all()
        table.set_pos(TABLE_X, TABLE_Y)
        table.set_size(SIZE, SIZE)
        table.set_style_bg_color(lv.color_hex(FLOOR), 0)
        table.set_style_bg_opa(lv.OPA.COVER, 0)
        table.set_style_border_color(lv.color_hex(EDGE_COLOR), 0)
        table.set_style_border_width(EDGE, 0)
        table.set_style_border_opa(lv.OPA.COVER, 0)
        table.remove_flag(lv.obj.FLAG.SCROLLABLE)
        table.remove_flag(lv.obj.FLAG.CLICKABLE)

        # ball position is in floor coordinates (0..INNER),
        # placed relative to the table
        self.x = self.y = INNER / 2
        self.vx = self.vy = 0.0
        self.ball = lv.obj(table)
        self.ball.remove_style_all()
        self.ball.set_size(2 * BALL_R, 2 * BALL_R)
        self.ball.set_style_radius(lv.RADIUS_CIRCLE, 0)
        self.ball.set_style_bg_color(lv.color_hex(BALL_COLOR), 0)
        self.ball.set_style_bg_opa(lv.OPA.COVER, 0)
        self.ball.remove_flag(lv.obj.FLAG.CLICKABLE)
        self.shown = None
        self._move_ball()

        self.setContentView(screen)

    def _set_info(self, text):
        if self.info.get_text() != text:
            self.info.set_text(text)

    # --- sensor --------------------------------------------

    def _read_g(self):
        """Raw acceleration in g, or None if the read failed."""
        r = SensorManager.read_sensor(self.accel)
        if not r:
            return None
        return (r[0] / STANDARD_G, r[1] / STANDARD_G, r[2] / STANDARD_G)

    def _calibrate(self):
        """Average CALIB_SAMPLES readings and store the offset that makes the
        current position read X = Y = 0, Z = +/-1 g."""
        s = [0.0, 0.0, 0.0]
        n = 0
        for _ in range(CALIB_SAMPLES):
            r = self._read_g()
            if r:
                s[0] += r[0]
                s[1] += r[1]
                s[2] += r[2]
                n += 1
            time.sleep_ms(10)
        if n == 0:
            raise OSError("no IMU readings")
        ax, ay, az = s[0] / n, s[1] / n, s[2] / n
        self.bias = (ax, ay, az - (1.0 if az >= 0 else -1.0))

    # --- lifecycle ---------------------------------------

    def onResume(self, screen):
        super().onResume(screen)
        if self.accel is None:
            try:
                if SensorManager.is_available():
                    self.accel = SensorManager.get_default_sensor(
                        SensorManager.TYPE_ACCELEROMETER)
            except Exception as e:
                print("Tilt Table: SensorManager error:", e)
            if self.accel is None:
                self.state = "no_sensor"
                self._set_info("No accelerometer found")
                return
            self._read_g()  # the first read after setup returns zeros
        self._start_calibration()
        if self.timer is None:
            self.last_ms = time.ticks_ms()
            self.timer = lv.timer_create(self._tick, TICK_MS, None)

    def onPause(self, screen):
        super().onPause(screen)
        if self.timer is not None:
            self.timer.delete()
            self.timer = None

    def _start_calibration(self):
        if self.accel is None:
            return
        self.state = "calib"
        self.calib_left = CALIB_TICKS
        self.vx = self.vy = 0.0
        self._set_info("Hold level...")

    # --- loop --------------------------------------------

    def _tick(self, _timer):
        now = time.ticks_ms()
        dt = min(time.ticks_diff(now, self.last_ms), 100) / 1000
        self.last_ms = now
        try:
            if self.state == "calib":
                self.calib_left -= 1
                if self.calib_left <= 0:
                    self._calibrate()
                    # don't count the calibration pause
                    self.last_ms = time.ticks_ms()
                    self.state = "play"
                    self._center_ball()
                    self._set_info("Tilt to roll")
                return
            if self.state != "play":
                return
            r = self._read_g()
        except OSError as e:
            print("Tilt Table: IMU error:", e)
            return
        if r is None:
            return
        b = self.bias
        self._step((r[0] - b[0], r[1] - b[1], r[2] - b[2]), dt)

    def _center_ball(self):
        self.x = self.y = INNER / 2
        self.vx = self.vy = 0.0
        self._move_ball()

    def _step(self, a, dt):
        ax = a[AXIS_X[0]] * AXIS_X[1]
        ay = a[AXIS_Y[0]] * AXIS_Y[1]
        if abs(ax) < DEAD_ZONE:
            ax = 0.0
        if abs(ay) < DEAD_ZONE:
            ay = 0.0
        self.vx = (self.vx + ax * ACCEL_PX * dt) * FRICTION
        self.vy = (self.vy + ay * ACCEL_PX * dt) * FRICTION
        speed = math.sqrt(self.vx * self.vx + self.vy * self.vy)
        if speed > MAX_SPEED:
            self.vx *= MAX_SPEED / speed
            self.vy *= MAX_SPEED / speed
        # An open square needs no substeps:
        # clamping to the edges can't tunnel.
        self.x += self.vx * dt
        self.y += self.vy * dt
        lo, hi = BALL_R, INNER - BALL_R
        if self.x < lo:
            self.x = lo
            self.vx = abs(self.vx) * BOUNCE
        elif self.x > hi:
            self.x = hi
            self.vx = -abs(self.vx) * BOUNCE
        if self.y < lo:
            self.y = lo
            self.vy = abs(self.vy) * BOUNCE
        elif self.y > hi:
            self.y = hi
            self.vy = -abs(self.vy) * BOUNCE
        self._move_ball()

    def _move_ball(self):
        pos = (int(self.x + 0.5), int(self.y + 0.5))
        if pos != self.shown:
            self.shown = pos
            # children of a bordered object are placed inside the border
            self.ball.set_pos(pos[0] - BALL_R, pos[1] - BALL_R)
