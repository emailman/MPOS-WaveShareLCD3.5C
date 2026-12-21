"""Tilt Maze for MicroPythonOS on the Waveshare ESP32-S3-Touch-LCD-3.5C: tilt the board to
roll a ball to the goal.

Ported from the FNK0104N version, which needed an external GY-521 (MPU-6050). This board has
an onboard QMI8658 IMU (I2C 0x6B) that the MPOS board file already sets up, so the app reads
it through MPOS's SensorManager. SensorManager gives acceleration in m/s^2; it is converted to
g here so the physics constants are the same as the original.

Each game is a new random perfect maze (iterative recursive backtracker; exactly one path
between any two cells), 14 x 8 cells of 32 px. The ball starts top left; the goal is the dark
hole bottom right. At the start of a game (and whenever the app comes back to the foreground)
the current position is zeroed as level, so hold the board the way you want "flat" to be for
the first half second. The clock starts when the ball first moves; the best time is saved in
the edu.ericm.imu1 preferences.

Everything runs off one lv.timer (TICK_MS) on the LVGL thread: read the accelerometer, map
its axes to the screen (AXIS_X/AXIS_Y), accelerate, and move in substeps of at most MAX_STEP
px, pushing the ball out of any wall it overlaps (circle against rectangle; each wall
segment's rectangle covers the corner posts too, so the ball slides around wall ends instead
of catching on them). Only the ball moves, so plain LVGL objects are fast enough here.
"""
import math
import os
import random
import time

import lvgl as lv
from mpos import Activity, SharedPreferences
from mpos.sensor_manager import SensorManager

random.seed(int.from_bytes(os.urandom(4), "little"))

PREFS = "edu.ericm.imu1"
STANDARD_G = 9.80665                # m/s^2 per g

COLS, ROWS = 14, 8
CELL = 32
WALL = 4
MAZE_X = (480 - COLS * CELL) // 2   # maze origin on screen (inside the border)
MAZE_Y = 60
BALL_R = 7
GOAL_R = 10
WIN_DIST = 8                        # ball center this close to the goal center wins

TICK_MS = 30
CALIB_TICKS = 10                    # show "Hold level..." this long before calibrating
CALIB_SAMPLES = 50
# Screen axis <- (sensor accel index, sign). The ball rolls toward the lowered side. Checked
# with Tilt Table on this board's QMI8658 in MPOS's landscape view (USB port on the right):
# X is the same as the FNK0104N/GY-521 version, Y's sign is flipped.
AXIS_X = (0, -1)
AXIS_Y = (1, -1)
DEAD_ZONE = 0.02                    # g
ACCEL_PX = 1500.0                   # px/s^2 per g of tilt
FRICTION = 0.985                    # velocity multiplier per tick
MAX_SPEED = 420.0                   # px/s
BOUNCE = 0.3
MAX_STEP = 3.0                      # px per substep (under half the wall + ball overlap)
START_MOVE = 2.0                    # px from the start before the clock runs

BG = 0x101418
FLOOR = 0x1C232B
WALL_COLOR = 0x8FB3D9
BALL_COLOR = 0xF97362
GOAL_COLOR = 0x05070A
GOAL_RING = 0x3FB37F
TEXT = 0xE8EDF2
DIM = 0x8C99A6


def make_maze(cols, rows):
    """Recursive backtracker. Returns (right_wall, down_wall) bytearrays indexed r*cols+c;
    1 = wall. The outer border is drawn separately and always closed."""
    n = cols * rows
    right = bytearray(b"\x01" * n)
    down = bytearray(b"\x01" * n)
    seen = bytearray(n)
    stack = [0]
    seen[0] = 1
    while stack:
        i = stack[-1]
        c, r = i % cols, i // cols
        options = []
        if c > 0 and not seen[i - 1]:
            options.append(i - 1)
        if c < cols - 1 and not seen[i + 1]:
            options.append(i + 1)
        if r > 0 and not seen[i - cols]:
            options.append(i - cols)
        if r < rows - 1 and not seen[i + cols]:
            options.append(i + cols)
        if not options:
            stack.pop()
            continue
        j = options[random.getrandbits(8) % len(options)]
        if j == i + 1:
            right[i] = 0
        elif j == i - 1:
            right[j] = 0
        elif j == i + cols:
            down[i] = 0
        else:
            down[j] = 0
        seen[j] = 1
        stack.append(j)
    return right, down


class TiltMaze(Activity):

    def onCreate(self):
        self.accel = None
        self.bias = (0.0, 0.0, 0.0)
        self.timer = None
        self.state = "nosensor"
        self.best_ms = SharedPreferences(PREFS).get_int("best_ms", 0)

        screen = lv.obj()
        screen.set_style_bg_color(lv.color_hex(BG), 0)
        screen.set_style_pad_all(0, 0)
        screen.remove_flag(lv.obj.FLAG.SCROLLABLE)

        self.info = self._label(screen, MAZE_X, 36, lv.font_montserrat_16, TEXT)
        self.best = self._label(screen, 262, 38, lv.font_montserrat_14, DIM)
        self._show_best()

        new = lv.button(screen)
        new.set_size(100, 28)
        new.align(lv.ALIGN.TOP_RIGHT, -MAZE_X, 30)
        new.add_event_cb(lambda e: self._new_game(), lv.EVENT.CLICKED, None)
        nl = lv.label(new)
        nl.set_text("New maze")
        nl.center()

        # the board: the maze area plus half a wall all round, so walls on the border fit
        self.board = lv.obj(screen)
        self.board.remove_style_all()
        self.board.set_pos(MAZE_X - WALL // 2, MAZE_Y - WALL // 2)
        self.board.set_size(COLS * CELL + WALL, ROWS * CELL + WALL)
        self.board.set_style_bg_color(lv.color_hex(FLOOR), 0)
        self.board.set_style_bg_opa(lv.OPA.COVER, 0)
        self.board.remove_flag(lv.obj.FLAG.SCROLLABLE)
        self.board.remove_flag(lv.obj.FLAG.CLICKABLE)

        self.right = self.down = None
        self.ball = None
        self._build_maze()
        self.setContentView(screen)

    # --- widgets -------------------------------------------------------------

    def _label(self, parent, x, y, font, color):
        lab = lv.label(parent)
        lab.set_pos(x, y)
        lab.set_style_text_font(font, 0)
        lab.set_style_text_color(lv.color_hex(color), 0)
        lab.set_text("")
        return lab

    def _rect(self, x, y, w, h, color, radius=0):
        """A plain box at maze coordinates (origin = top-left of cell 0,0)."""
        o = lv.obj(self.board)
        o.remove_style_all()
        o.set_pos(int(x) + WALL // 2, int(y) + WALL // 2)
        o.set_size(int(w), int(h))
        o.set_style_bg_color(lv.color_hex(color), 0)
        o.set_style_bg_opa(lv.OPA.COVER, 0)
        o.set_style_radius(radius, 0)
        o.remove_flag(lv.obj.FLAG.CLICKABLE)
        return o

    def _show_best(self):
        self.best.set_text("Best %.1f s" % (self.best_ms / 1000) if self.best_ms else "")

    def _set_info(self, text):
        if self.info.get_text() != text:
            self.info.set_text(text)

    # --- maze -----------------------------------------------------------------

    def _build_maze(self):
        self.right, self.down = make_maze(COLS, ROWS)
        self.board.clean()
        h = WALL // 2
        w, hgt = COLS * CELL, ROWS * CELL
        # border
        self._rect(-h, -h, w + WALL, WALL, WALL_COLOR)
        self._rect(-h, hgt - h, w + WALL, WALL, WALL_COLOR)
        self._rect(-h, -h, WALL, hgt + WALL, WALL_COLOR)
        self._rect(w - h, -h, WALL, hgt + WALL, WALL_COLOR)
        # inner vertical walls, merged into runs down each column boundary
        for c in range(COLS - 1):
            r = 0
            while r < ROWS:
                if self.right[r * COLS + c]:
                    r0 = r
                    while r < ROWS and self.right[r * COLS + c]:
                        r += 1
                    self._rect((c + 1) * CELL - h, r0 * CELL - h, WALL,
                               (r - r0) * CELL + WALL, WALL_COLOR)
                else:
                    r += 1
        # inner horizontal walls, merged into runs along each row boundary
        for r in range(ROWS - 1):
            c = 0
            while c < COLS:
                if self.down[r * COLS + c]:
                    c0 = c
                    while c < COLS and self.down[r * COLS + c]:
                        c += 1
                    self._rect(c0 * CELL - h, (r + 1) * CELL - h,
                               (c - c0) * CELL + WALL, WALL, WALL_COLOR)
                else:
                    c += 1
        # goal and ball
        self.goal_x = (COLS - 0.5) * CELL
        self.goal_y = (ROWS - 0.5) * CELL
        ring = self._rect(self.goal_x - GOAL_R - 2, self.goal_y - GOAL_R - 2,
                          2 * GOAL_R + 4, 2 * GOAL_R + 4, GOAL_RING, lv.RADIUS_CIRCLE)
        ring.set_style_bg_opa(150, 0)
        self._rect(self.goal_x - GOAL_R, self.goal_y - GOAL_R, 2 * GOAL_R, 2 * GOAL_R,
                   GOAL_COLOR, lv.RADIUS_CIRCLE)
        self.x = self.y = CELL / 2
        self.vx = self.vy = 0.0
        self.ball = self._rect(self.x - BALL_R, self.y - BALL_R, 2 * BALL_R, 2 * BALL_R,
                               BALL_COLOR, lv.RADIUS_CIRCLE)
        self.shown = (int(self.x), int(self.y))
        self.elapsed_ms = 0
        self.started = False

    def _new_game(self):
        self._build_maze()
        if self.accel is not None:
            self._start_calibration(new_game=True)

    # --- sensor -----------------------------------------------------------------

    def _read_g(self):
        """Raw acceleration in g, or None if the read failed."""
        r = SensorManager.read_sensor(self.accel)
        if not r:
            return None
        return (r[0] / STANDARD_G, r[1] / STANDARD_G, r[2] / STANDARD_G)

    def _calibrate(self):
        """Average CALIB_SAMPLES readings and store the offset that makes the current
        position read X = Y = 0, Z = +/-1 g."""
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

    # --- lifecycle --------------------------------------------------------------

    def onResume(self, screen):
        super().onResume(screen)
        if self.accel is None:
            try:
                if SensorManager.is_available():
                    self.accel = SensorManager.get_default_sensor(
                        SensorManager.TYPE_ACCELEROMETER)
            except Exception as e:
                print("Tilt Maze: SensorManager error:", e)
            if self.accel is None:
                self.state = "nosensor"
                self.best.set_text("")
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

    def _start_calibration(self, new_game=False):
        # Coming back to a solved maze keeps its result on screen; a new game (or an
        # unfinished one) re-zeroes the level first.
        if self.state == "won" and not new_game:
            return
        self.state = "calib"
        self.calib_left = CALIB_TICKS
        self._set_info("Hold level...")

    # --- game loop ----------------------------------------------------------------

    def _tick(self, _timer):
        now = time.ticks_ms()
        dt = min(time.ticks_diff(now, self.last_ms), 100) / 1000
        self.last_ms = now
        try:
            if self.state == "calib":
                self.calib_left -= 1
                if self.calib_left <= 0:
                    self._calibrate()
                    self.last_ms = time.ticks_ms()  # don't count the calibration pause
                    self.state = "play"
                    self._show_time()
                return
            if self.state != "play":
                return
            r = self._read_g()
        except OSError as e:
            print("Tilt Maze: IMU error:", e)
            return
        if r is None:
            return
        b = self.bias
        self._step((r[0] - b[0], r[1] - b[1], r[2] - b[2]), dt)
        if self.started:
            self.elapsed_ms += int(dt * 1000)
        elif abs(self.x - CELL / 2) + abs(self.y - CELL / 2) > START_MOVE:
            self.started = True
        if (self.x - self.goal_x) ** 2 + (self.y - self.goal_y) ** 2 < WIN_DIST * WIN_DIST:
            self._win()
        else:
            self._show_time()

    def _show_time(self):
        self._set_info("Time %.1f s" % (self.elapsed_ms / 1000))

    def _win(self):
        self.state = "won"
        self.vx = self.vy = 0.0
        self.x, self.y = self.goal_x, self.goal_y
        self._move_ball()
        t = self.elapsed_ms
        if not self.best_ms or t < self.best_ms:
            self.best_ms = t
            editor = SharedPreferences(PREFS).edit()
            editor.put_int("best_ms", t)
            editor.commit()
            self._show_best()
            self._set_info("Solved in %.1f s - new best!" % (t / 1000))
        else:
            self._set_info("Solved in %.1f s" % (t / 1000))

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
        dx, dy = self.vx * dt, self.vy * dt
        steps = int(max(abs(dx), abs(dy)) / MAX_STEP) + 1
        dx /= steps
        dy /= steps
        for _ in range(steps):
            self.x += dx
            self.y += dy
            self._collide()
        self._move_ball()

    def _move_ball(self):
        pos = (int(self.x + 0.5), int(self.y + 0.5))
        if pos != self.shown:
            self.shown = pos
            self.ball.set_pos(pos[0] - BALL_R + WALL // 2, pos[1] - BALL_R + WALL // 2)

    def _collide(self):
        h = WALL / 2
        # outer border
        lo, hi_x, hi_y = h + BALL_R, COLS * CELL - h - BALL_R, ROWS * CELL - h - BALL_R
        if self.x < lo:
            self.x = lo
            self.vx = abs(self.vx) * BOUNCE
        elif self.x > hi_x:
            self.x = hi_x
            self.vx = -abs(self.vx) * BOUNCE
        if self.y < lo:
            self.y = lo
            self.vy = abs(self.vy) * BOUNCE
        elif self.y > hi_y:
            self.y = hi_y
            self.vy = -abs(self.vy) * BOUNCE
        # inner walls of the 3x3 cells around the ball
        c0, r0 = int(self.x // CELL), int(self.y // CELL)
        for r in range(max(r0 - 1, 0), min(r0 + 2, ROWS)):
            for c in range(max(c0 - 1, 0), min(c0 + 2, COLS)):
                i = r * COLS + c
                if c < COLS - 1 and self.right[i]:
                    self._push((c + 1) * CELL - h, r * CELL - h, WALL, CELL + WALL)
                if r < ROWS - 1 and self.down[i]:
                    self._push(c * CELL - h, (r + 1) * CELL - h, CELL + WALL, WALL)

    def _push(self, rx, ry, rw, rh):
        """Push the ball out of one wall rectangle, bouncing off its surface."""
        nx = min(max(self.x, rx), rx + rw)
        ny = min(max(self.y, ry), ry + rh)
        dx, dy = self.x - nx, self.y - ny
        d2 = dx * dx + dy * dy
        if d2 >= BALL_R * BALL_R:
            return
        if d2 > 1e-6:
            d = math.sqrt(d2)
            ux, uy = dx / d, dy / d
            depth = BALL_R - d
        else:  # center inside the wall (shouldn't happen with substeps): leave the short way
            left, right = self.x - rx, rx + rw - self.x
            top, bottom = self.y - ry, ry + rh - self.y
            m = min(left, right, top, bottom)
            ux, uy = ((-1, 0) if m == left else (1, 0) if m == right
                      else (0, -1) if m == top else (0, 1))
            depth = m + BALL_R
        self.x += ux * depth
        self.y += uy * depth
        vn = self.vx * ux + self.vy * uy
        if vn < 0:
            self.vx -= (1 + BOUNCE) * vn * ux
            self.vy -= (1 + BOUNCE) * vn * uy
