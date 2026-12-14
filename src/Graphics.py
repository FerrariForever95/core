"""
Graphics.py -- UI toolkit for Zeno OS (ILI9488 panel, 4-wire resistive touch).

Setup:
    import lcd
    import Graphics as gfx
    gfx.init_display(1, lcd_obj=lcd)
    gfx.set_mode("light")            # "dark" (default) or "light"

    btn = gfx.UIButton(lcd, 10, 10, 120, 36, "OK", action=on_ok)
    gfx.DialogBox(lcd, title="Hi", message="Sure?").show()

Rules:
- Every widget takes the lcd object as its first argument.
- Colours are resolved from the active theme when a widget draws. After
    set_mode() the next redraw uses the new theme. A colour passed in
    explicitly (for example color=ACCENT_RED) does not change with the theme.
- Coordinates are pixels in the current orientation. A negative value counts
    from the far edge (-10 is 10 px from the right or bottom). A float from 0.0
    to 1.0 is a fraction of the screen.
- Graphics never drives a GPIO pin. The backlight, LCD bus and touch pins
    belong to the lcd and touch drivers.
- Every buffer blit and vector transform checks bounds before drawing to prevent
    out-of-index access.
"""

import array
import json
import math
import time

import touch

try:
    import vector as _vec
except ImportError:
    _vec = None


# ===================================================================
# Colours (RGB565)
# ===================================================================

def color565(r, g, b):
    return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)


BLACK = 0x0000
WHITE = 0xFFFF
GRAY = color565(128, 128, 128)
LIGHT_GRAY = color565(200, 200, 200)
DARK_GRAY = color565(60, 60, 60)
RED = color565(255, 59, 48)
GREEN = color565(52, 199, 89)
BLUE = color565(0, 122, 255)
YELLOW = color565(255, 204, 0)
ORANGE = color565(255, 149, 0)
CYAN = color565(0, 255, 255)
MAGENTA = color565(255, 0, 255)
PURPLE = color565(175, 82, 222)
PINK = color565(255, 192, 203)
BROWN = color565(165, 42, 42)

ACCENT_BLUE = color565(10, 132, 255)
ACCENT_GREEN = color565(48, 209, 88)
ACCENT_RED = color565(255, 69, 58)
ACCENT_ORANGE = color565(255, 159, 10)
ACCENT_YELLOW = color565(255, 214, 10)
ACCENT_PURPLE = color565(191, 90, 242)


# ===================================================================
# Themes (system-wide dark / light)
# ===================================================================

THEMES = {
    "dark": {
        "bg": BLACK,
        "surface": color565(28, 28, 30),
        "surface_alt": color565(44, 44, 46),
        "border": color565(70, 70, 72),
        "text": WHITE,
        "text_muted": color565(150, 150, 155),
        "disabled": DARK_GRAY,
        "taskbar": color565(50, 50, 50),
        "title": WHITE,
        "accent": ACCENT_BLUE,
        "success": ACCENT_GREEN,
        "danger": ACCENT_RED,
        "warning": ACCENT_ORANGE,
        "on_accent": WHITE,
        "grid": DARK_GRAY,
        "kb_bg": 0x10A2,
        "kb_key": 0x3186,
        "kb_action": 0x4208,
        "kb_press": 0x7BEF,
        "kb_text": 0xFFFF,
        "kb_border": 0x0000,
    },
    "light": {
        "bg": color565(242, 242, 247),
        "surface": WHITE,
        "surface_alt": color565(229, 229, 234),
        "border": color565(198, 198, 200),
        "text": color565(20, 20, 20),
        "text_muted": color565(110, 110, 115),
        "disabled": LIGHT_GRAY,
        "taskbar": color565(215, 215, 220),
        "title": color565(20, 20, 20),
        "accent": ACCENT_BLUE,
        "success": ACCENT_GREEN,
        "danger": ACCENT_RED,
        "warning": ACCENT_ORANGE,
        "on_accent": WHITE,
        "grid": LIGHT_GRAY,
        "kb_bg": color565(208, 212, 220),
        "kb_key": WHITE,
        "kb_action": color565(172, 178, 190),
        "kb_press": ACCENT_BLUE,
        "kb_text": color565(20, 20, 20),
        "kb_border": color565(150, 150, 158),
    },
}

T = dict(THEMES["dark"])          # active theme; mutated in place by set_mode()
_mode = "dark"
_mode_listeners = []
THEME_FILE = "/gfx_theme.json"


def get_mode():
    return _mode


def theme(name):
    """Current themed colour by name, e.g. gfx.theme("text")."""
    return T[name]


def set_mode(mode, redraw=True, persist=True):
    """Switch the whole UI between "dark" and "light".

    Redraws the active screen (or all top-level widgets). Pass persist=False to
    keep the choice for this boot only. Mode listeners run after the redraw.
    """
    global _mode
    if mode not in THEMES:
        raise ValueError("mode must be 'dark' or 'light'")
    _mode = mode
    T.clear()
    T.update(THEMES[mode])
    if persist:
        _save_mode(mode)
    if redraw and _lcd is not None:
        redraw_all()
    for fn in _mode_listeners:
        _call(fn, mode, what="mode listener")
    return mode


def toggle_mode(redraw=True, persist=True):
    return set_mode("light" if _mode == "dark" else "dark", redraw, persist)


def on_mode_change(fn):
    """Register fn(mode), called after every set_mode()."""
    _mode_listeners.append(fn)


def _load_mode():
    try:
        with open(THEME_FILE) as f:
            mode = json.load(f).get("mode")
        if mode in THEMES:
            set_mode(mode, redraw=False, persist=False)
    except (OSError, ValueError):
        pass


def _save_mode(mode):
    try:
        with open(THEME_FILE, "w") as f:
            json.dump({"mode": mode}, f)
    except OSError as e:
        log_warn("could not save theme: {}".format(e))


# ===================================================================
# Logging and small helpers
# ===================================================================

def log_error(msg):
    print("[UI ERROR]", msg)


def log_warn(msg):
    print("[UI WARN]", msg)


def _call(fn, *args, what="callback"):
    """Run a user callback. Errors are logged. AppExit always propagates."""
    if fn is None:
        return
    try:
        fn(*args)
    except Exception as e:
        if type(e).__name__ == "AppExit":
            raise
        log_error("{} failed: {}".format(what, e))


def _clamp(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


def blend(c0, c1, alpha):
    """alpha 0..255: 0 gives c0, 255 gives c1."""
    alpha = _clamp(int(alpha), 0, 255)
    ia = 255 - alpha
    r = (((c0 >> 11) & 31) * ia + ((c1 >> 11) & 31) * alpha) // 255
    g = (((c0 >> 5) & 63) * ia + ((c1 >> 5) & 63) * alpha) // 255
    b = ((c0 & 31) * ia + (c1 & 31) * alpha) // 255
    return (r << 11) | (g << 5) | b


def lighten(c, amount=60):
    return blend(c, WHITE, amount)


def darken(c, amount=60):
    return blend(c, BLACK, amount)


def _wrap(text, cols):
    """Word-wrap text to at most cols characters per line (8x8 font)."""
    cols = max(1, cols)
    lines = []
    for para in str(text).split("\n"):
        cur = ""
        for word in para.split(" "):
            while len(word) > cols:
                if cur:
                    lines.append(cur)
                    cur = ""
                lines.append(word[:cols])
                word = word[cols:]
            if not cur:
                cur = word
            elif len(cur) + 1 + len(word) <= cols:
                cur = cur + " " + word
            else:
                lines.append(cur)
                cur = word
        lines.append(cur)
    return lines


# ===================================================================
# Display state
# ===================================================================

WIDTH = 480
HEIGHT = 320
ROTATION = 1

_lcd = None                 # the lcd object every primitive draws through
active_screen = None
_widgets = []               # every live widget (for relayout and redraw)

TRANSPARENT = -1
FONT_8X8 = "8x8"            # built-in bitmap font. Other fonts: pass lcd.FONT_* objects
DEFAULT_FONT = FONT_8X8

TOUCH_MIN_INTERVAL_MS = 5
CAL_FILE = "/touch_cal.json"

_touch_ok = False
_touch_last = None
_touch_t = None
_cal_loaded = False


def vector_backend():
    """Return active vector math backend info string, or 'none'."""
    if _vec is not None and hasattr(_vec, "info"):
        return _vec.info()
    return "none"


def bind_lcd(obj):
    global _lcd
    if obj is None or not hasattr(obj, "fill_rect"):
        raise TypeError("pass the lcd object as the first argument, e.g. UIButton(lcd, ...)")
    _lcd = obj
    return obj


def get_lcd():
    """The lcd object Graphics is currently drawing through (None if unbound)."""
    return _lcd


def set_default_font(font):
    global DEFAULT_FONT
    DEFAULT_FONT = font


def init_display(rotation=1, lcd_obj=None, hw_init=True):
    """Bring up the panel and touch. Returns (WIDTH, HEIGHT).

    hw_init=True runs lcd.init() (a full panel reset).
    hw_init=False only sets the rotation, for when the panel is already
    initialised (for example by boot.py at power-on).
    Saved theme and touch calibration are loaded here.
    """
    global WIDTH, HEIGHT, ROTATION, _touch_ok
    if lcd_obj is None:
        import lcd as lcd_obj
    bind_lcd(lcd_obj)
    ROTATION = rotation & 3
    if hw_init:
        _lcd.init(rotation=ROTATION)
    else:
        _lcd.set_rotation(ROTATION)
    WIDTH, HEIGHT = _lcd.width(), _lcd.height()
    _load_mode()

    _touch_ok = False
    try:
        touch.init()
        _touch_ok = True
    except OSError as e:
        log_warn("touch init failed: {}".format(e))
    if _touch_ok:
        _load_touch_cal()
        if not _cal_loaded:
            log_warn("touch is not calibrated -- run calibrate_touch() once")
    return WIDTH, HEIGHT


def set_rotation(rotation, redraw=True):
    """Change orientation at runtime (0-3) and reflow every widget."""
    global WIDTH, HEIGHT, ROTATION, _touch_last, _touch_t
    old_w, old_h = WIDTH, HEIGHT
    ROTATION = rotation & 3
    _lcd.set_rotation(ROTATION)
    WIDTH, HEIGHT = _lcd.width(), _lcd.height()
    _touch_last = None
    _touch_t = None
    if _touch_ok:
        _load_touch_cal()
    if (old_w, old_h) != (WIDTH, HEIGHT):
        for w in _widgets:
            w._relayout(old_w, old_h, WIDTH, HEIGHT)
    if redraw:
        redraw_all()
    return WIDTH, HEIGHT


def redraw_all():
    if active_screen is not None:
        active_screen.draw()
        return
    clear()
    for w in _widgets:
        if w.visible and w.parent is None:
            w.draw()


# ===================================================================
# Touch and calibration
# ===================================================================

def get_touch():
    """Debounced, calibrated (x, y) clamped to the screen, or None when released."""
    global _touch_last, _touch_t
    if not _touch_ok:
        return None
    now = time.ticks_ms()
    if _touch_t is None or time.ticks_diff(now, _touch_t) >= TOUCH_MIN_INTERVAL_MS:
        _touch_t = now
        pt = touch.read()
        if pt is not None and not (pt[0] == 0 and pt[1] == 0):
            _touch_last = (_clamp(pt[0], 0, WIDTH - 1), _clamp(pt[1], 0, HEIGHT - 1))
        else:
            _touch_last = None
    return _touch_last


def touch_raw():
    try:
        return touch.raw()
    except OSError:
        return (0, 0, 0, False)


def _cal_read():
    try:
        with open(CAL_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _cal_write(d):
    with open(CAL_FILE, "w") as f:
        json.dump(d, f)


def _dims(rot):
    """Screen (w, h) for a rotation. Native panel is 320x480 portrait."""
    return (480, 320) if (rot & 1) else (320, 480)


def _map_cal_point(mx, my, from_rot, to_rot):
    """Map a calibration target from one rotation to another."""
    if from_rot == to_rot:
        return mx, my
    fw, fh = _dims(from_rot)
    pw = min(fw, fh)
    ph = max(fw, fh)
    # to native portrait
    if from_rot == 0:
        x0, y0 = mx, my
    elif from_rot == 1:
        x0, y0 = pw - 1 - my, mx
    elif from_rot == 2:
        x0, y0 = pw - 1 - mx, ph - 1 - my
    else:
        x0, y0 = my, ph - 1 - mx
    # native portrait to target
    if to_rot == 0:
        return x0, y0
    if to_rot == 1:
        return y0, pw - 1 - x0
    if to_rot == 2:
        return pw - 1 - x0, ph - 1 - y0
    return ph - 1 - y0, x0


def _load_touch_cal():
    """Solve calibration for the current rotation. Saved points for another
    rotation are mapped across."""
    global _cal_loaded
    _cal_loaded = False
    d = _cal_read()
    cal = dict(d.get("cal", {}))
    if "points" in d:                                   # legacy single-rotation file
        cal.setdefault(str(d.get("rotation", 0)), d["points"])
    if not cal:
        _cal_loaded = touch.calib_active()
        return
    key = str(ROTATION) if str(ROTATION) in cal else next(iter(cal))
    src = int(key)
    try:
        touch.calib_begin()
        for p in cal[key]:
            tx, ty = _map_cal_point(p[2], p[3], src, ROTATION)
            touch.calib_add_point(p[0], p[1], tx, ty)
        touch.calib_solve()
        _cal_loaded = True
    except (ValueError, OSError, TypeError) as e:
        log_warn("saved touch calibration rejected: {}".format(e))


def _sample_mark(n=8, timeout_ms=30000):
    t0 = time.ticks_ms()
    pts = []
    while True:
        if time.ticks_diff(time.ticks_ms(), t0) > timeout_ms:
            raise OSError("touch calibration timed out")
        rx, ry, _z, ok = touch_raw()
        if ok:
            if pts and (abs(rx - pts[-1][0]) > 150 or abs(ry - pts[-1][1]) > 150):
                pts = [(rx, ry)]
            else:
                pts.append((rx, ry))
            if len(pts) >= n:
                break
        else:
            pts = []
        time.sleep_ms(5)
    xs = sorted([p[0] for p in pts])
    ys = sorted([p[1] for p in pts])
    return xs[len(xs) // 2], ys[len(ys) // 2]


def _wait_release(timeout_ms=10000):
    t0 = time.ticks_ms()
    quiet = 0
    while quiet < 15:
        if time.ticks_diff(time.ticks_ms(), t0) > timeout_ms:
            raise OSError("touch did not release")
        quiet = 0 if touch_raw()[3] else quiet + 1
        time.sleep_ms(5)


def calibrate_touch(inset=24):
    """Five-point calibration, saved per rotation. Returns (rms, worst)."""
    global _cal_loaded
    if not _touch_ok:
        raise RuntimeError("touch is not running")
    inset = _clamp(inset, 8, min(WIDTH, HEIGHT) // 4)
    marks = ((inset, inset), (WIDTH - 1 - inset, inset), (WIDTH // 2, HEIGHT // 2),
             (inset, HEIGHT - 1 - inset), (WIDTH - 1 - inset, HEIGHT - 1 - inset))
    pairs = []
    for i, (mx, my) in enumerate(marks):
        clear()
        draw_line(mx - 12, my, mx + 12, my, theme("text"))
        draw_line(mx, my - 12, mx, my + 12, theme("text"))
        draw_text_centered(WIDTH // 2, HEIGHT // 2 + 24,
                           "Touch the cross ({}/{})".format(i + 1, len(marks)),
                           theme("text"), None)
        _wait_release()
        rx, ry = _sample_mark()
        pairs.append([int(rx), int(ry), mx, my])
        _wait_release()

    touch.calib_begin()
    for p in pairs:
        touch.calib_add_point(p[0], p[1], p[2], p[3])
    rms, worst = touch.calib_solve()
    try:
        touch.calib_save()
    except OSError as e:
        log_warn("NVS save failed: {}".format(e))
    d = _cal_read()
    cal = d.get("cal", {})
    cal[str(ROTATION)] = pairs
    _cal_write({"points": pairs, "rotation": ROTATION, "cal": cal})
    _cal_loaded = True
    clear()
    return rms, worst


# ===================================================================
# Drawing primitives (all clip & bounds-check before drawing)
# ===================================================================

def _clip(x, y, w, h):
    if WIDTH <= 0 or HEIGHT <= 0:
        return None
    x0 = x if x > 0 else 0
    y0 = y if y > 0 else 0
    x1 = min(x + w, WIDTH)
    y1 = min(y + h, HEIGHT)
    if x1 <= x0 or y1 <= y0:
        return None
    return x0, y0, x1 - x0, y1 - y0


def _clip_line(x0, y0, x1, y1):
    """Cohen-Sutherland line clipping against [0, WIDTH-1] x [0, HEIGHT-1]."""
    if WIDTH <= 0 or HEIGHT <= 0:
        return None
    xmax = WIDTH - 1
    ymax = HEIGHT - 1

    def code(x, y):
        c = 0
        if x < 0:
            c |= 1
        elif x > xmax:
            c |= 2
        if y < 0:
            c |= 4
        elif y > ymax:
            c |= 8
        return c

    c0 = code(x0, y0)
    c1 = code(x1, y1)
    for _ in range(8):
        if not (c0 | c1):
            return (
                _clamp(int(x0), 0, xmax),
                _clamp(int(y0), 0, ymax),
                _clamp(int(x1), 0, xmax),
                _clamp(int(y1), 0, ymax),
            )
        if c0 & c1:
            return None
        cout = c0 if c0 else c1
        if cout & 8:
            if y1 == y0:
                return None
            x = x0 + int((x1 - x0) * (ymax - y0) / (y1 - y0))
            y = ymax
        elif cout & 4:
            if y1 == y0:
                return None
            x = x0 + int((x1 - x0) * (0 - y0) / (y1 - y0))
            y = 0
        elif cout & 2:
            if x1 == x0:
                return None
            y = y0 + int((y1 - y0) * (xmax - x0) / (x1 - x0))
            x = xmax
        else:
            if x1 == x0:
                return None
            y = y0 + int((y1 - y0) * (0 - x0) / (x1 - x0))
            x = 0
        if cout == c0:
            x0, y0 = x, y
            c0 = code(x0, y0)
        else:
            x1, y1 = x, y
            c1 = code(x1, y1)
    return None


def fill_rect(x, y, w, h, color):
    if _lcd is None:
        return
    c = _clip(int(x), int(y), int(w), int(h))
    if c is not None:
        _lcd.fill_rect(c[0], c[1], c[2], c[3], color)


def clear(color=None):
    """Fill the screen. No argument uses the theme background."""
    fill_rect(0, 0, WIDTH, HEIGHT, T["bg"] if color is None else color)


def draw_hline(x, y, w, color):
    if _lcd is None:
        return
    x, y, w = int(x), int(y), int(w)
    if 0 <= y < HEIGHT:
        c = _clip(x, y, w, 1)
        if c is not None:
            _lcd.fill_rect(c[0], c[1], c[2], 1, color)


def draw_vline(x, y, h, color):
    if _lcd is None:
        return
    x, y, h = int(x), int(y), int(h)
    if 0 <= x < WIDTH:
        c = _clip(x, y, 1, h)
        if c is not None:
            _lcd.fill_rect(c[0], c[1], 1, c[3], color)


def draw_pixel(x, y, color):
    if _lcd is None:
        return
    x, y = int(x), int(y)
    if 0 <= x < WIDTH and 0 <= y < HEIGHT:
        _lcd.pixel(x, y, color)


def draw_line(x0, y0, x1, y1, color, width=1):
    if _lcd is None:
        return
    clipped = _clip_line(int(x0), int(y0), int(x1), int(y1))
    if clipped is not None:
        cx0, cy0, cx1, cy1 = clipped
        _lcd.line(cx0, cy0, cx1, cy1, color, max(1, int(width)))


def draw_rect(x, y, w, h, color, fill=False):
    if _lcd is None:
        return
    x, y, w, h = int(x), int(y), int(w), int(h)
    if w <= 0 or h <= 0:
        return
    if fill:
        fill_rect(x, y, w, h, color)
    elif x >= 0 and y >= 0 and x + w <= WIDTH and y + h <= HEIGHT:
        _lcd.rect(x, y, w, h, color)
    else:
        draw_hline(x, y, w, color)
        draw_hline(x, y + h - 1, w, color)
        draw_vline(x, y, h, color)
        draw_vline(x + w - 1, y, h, color)


def _on_screen_circle(cx, cy, r):
    return r >= 1 and not (cx + r < 0 or cy + r < 0 or cx - r >= WIDTH or cy - r >= HEIGHT)


def draw_circle(cx, cy, r, color):
    if _lcd is None:
        return
    cx, cy, r = int(cx), int(cy), int(r)
    if _on_screen_circle(cx, cy, r):
        _lcd.circle(cx, cy, r, color)


def fill_circle(cx, cy, r, color):
    if _lcd is None:
        return
    cx, cy, r = int(cx), int(cy), int(r)
    if _on_screen_circle(cx, cy, r):
        _lcd.circle(cx, cy, r, color, True)


def draw_rounded_rect(x, y, w, h, r, color, filled=True):
    if _lcd is None:
        return
    x, y, w, h = int(x), int(y), int(w), int(h)
    if w <= 0 or h <= 0 or _clip(x, y, w, h) is None:
        return
    r = _clamp(int(r), 0, min(w, h) // 2)
    _lcd.round_rect(x, y, w, h, r, color, filled)


def draw_triangle(x0, y0, x1, y1, x2, y2, color, filled=False):
    if _lcd is None or WIDTH <= 0 or HEIGHT <= 0:
        return
    x0 = _clamp(int(x0), 0, WIDTH - 1)
    y0 = _clamp(int(y0), 0, HEIGHT - 1)
    x1 = _clamp(int(x1), 0, WIDTH - 1)
    y1 = _clamp(int(y1), 0, HEIGHT - 1)
    x2 = _clamp(int(x2), 0, WIDTH - 1)
    y2 = _clamp(int(y2), 0, HEIGHT - 1)
    _lcd.triangle(x0, y0, x1, y1, x2, y2, color, filled)


def draw_polygon(points, color, filled=False):
    """points: [(x, y), ...] or a flat [x0, y0, x1, y1, ...] list (max 64 vertices)."""
    if _lcd is None or WIDTH <= 0 or HEIGHT <= 0:
        return
    flat = []
    if points and isinstance(points[0], (tuple, list)):
        for p in points:
            if len(p) < 2:
                continue
            flat.append(_clamp(int(p[0]), 0, WIDTH - 1))
            flat.append(_clamp(int(p[1]), 0, HEIGHT - 1))
    else:
        for idx, v in enumerate(points):
            limit = (WIDTH - 1) if (idx & 1) == 0 else (HEIGHT - 1)
            flat.append(_clamp(int(v), 0, limit))
    flat = flat[:128]
    if len(flat) >= 6 and not (len(flat) & 1):
        _lcd.polygon(flat, color, filled)


def draw_ring(cx, cy, r_in, r_out, color, start=0, end=360):
    if _lcd is None:
        return
    cx, cy, r_in, r_out = int(cx), int(cy), max(0, int(r_in)), int(r_out)
    if r_out > r_in and r_out >= 1 and _on_screen_circle(cx, cy, r_out):
        _lcd.ring(cx, cy, r_in, r_out, color, int(start), int(end))


def draw_gradient_rect(x, y, w, h, c0, c1, vertical=True):
    if _lcd is None:
        return
    c = _clip(int(x), int(y), int(w), int(h))
    if c is not None:
        _lcd.gradient(c[0], c[1], c[2], c[3], c0, c1, vertical)


def blit(x, y, w, h, buf):
    """Blit RGB565 bytes, verifying buffer size and clipping to screen bounds."""
    if _lcd is None or buf is None:
        return
    x, y, w, h = int(x), int(y), int(w), int(h)
    if w <= 0 or h <= 0 or WIDTH <= 0 or HEIGHT <= 0:
        return
    mv = memoryview(buf)
    needed = w * h * 2
    if len(mv) < needed:
        log_error("blit buffer underflow: got {} B, need {} B ({}x{})".format(len(mv), needed, w, h))
        return
    if x >= 0 and y >= 0 and x + w <= WIDTH and y + h <= HEIGHT:
        _lcd.blit(x, y, w, h, mv[:needed])
        return
    vx0 = max(0, -x)
    vx1 = min(w, WIDTH - x)
    vy0 = max(0, -y)
    vy1 = min(h, HEIGHT - y)
    if vx1 <= vx0 or vy1 <= vy0:
        return
    stride = w * 2
    cw = vx1 - vx0
    for r in range(vy0, vy1):
        o = r * stride + vx0 * 2
        _lcd.blit(x + vx0, y + r, cw, 1, mv[o:o + cw * 2])


def draw_bitmap(x, y, w, h, bits, fg, bg=None, scale=1):
    """1 bpp bitmap. Verifies bitplane length and clips to screen bounds."""
    if _lcd is None or bits is None:
        return
    x, y, w, h = int(x), int(y), int(w), int(h)
    scale = max(1, int(scale))
    if w <= 0 or h <= 0:
        return
    needed = ((w + 7) // 8) * h
    if len(bits) < needed:
        log_error("draw_bitmap buffer underflow: got {} B, need {} B".format(len(bits), needed))
        return
    if _clip(x, y, w * scale, h * scale) is not None:
        _lcd.blit_mono(x, y, w, h, bits, fg, bg, scale)


# ===================================================================
# Hardware-accelerated vector math helpers (ESP32-S3 PIE via vector.c)
# ===================================================================

def transform_points(points, angle_deg=0.0, scale_x=1.0, scale_y=1.0,
                     cx=0.0, cy=0.0, tx=0.0, ty=0.0):
    """Transform 2D [(x, y), ...] vertices using vector.matmul() when available,
    returning clamped integer [(x, y), ...] safe for draw_polygon / draw_line."""
    if not points or WIDTH <= 0 or HEIGHT <= 0:
        return []
    n_pts = len(points)
    rad = math.radians(angle_deg)
    cos_a = math.cos(rad)
    sin_a = math.sin(rad)
    m00 = cos_a * scale_x
    m01 = sin_a * scale_y
    m10 = -sin_a * scale_x
    m11 = cos_a * scale_y

    out_pts = []
    if _vec is not None and n_pts >= 2:
        src = array.array("f", [0.0] * (n_pts * 2))
        for i, p in enumerate(points):
            src[i * 2] = float(p[0]) - cx
            src[i * 2 + 1] = float(p[1]) - cy
        mat = array.array("f", [m00, m01, m10, m11])
        dst = array.array("f", [0.0] * (n_pts * 2))
        _vec.matmul(src, mat, dst, n_pts, 2, 2)
        ox = cx + tx
        oy = cy + ty
        for i in range(n_pts):
            px = _clamp(int(round(dst[i * 2] + ox)), 0, WIDTH - 1)
            py = _clamp(int(round(dst[i * 2 + 1] + oy)), 0, HEIGHT - 1)
            out_pts.append((px, py))
        return out_pts

    ox = cx + tx
    oy = cy + ty
    for p in points:
        dx = float(p[0]) - cx
        dy = float(p[1]) - cy
        px = _clamp(int(round(dx * m00 + dy * m10 + ox)), 0, WIDTH - 1)
        py = _clamp(int(round(dx * m01 + dy * m11 + oy)), 0, HEIGHT - 1)
        out_pts.append((px, py))
    return out_pts


def draw_vector_shape(points, color, filled=True, angle_deg=0.0, scale=1.0,
                      cx=None, cy=None, tx=0.0, ty=0.0):
    """Transform and draw a closed vector polygon with strict bounds clamping."""
    if not points:
        return
    if cx is None:
        cx = sum(p[0] for p in points) / len(points)
    if cy is None:
        cy = sum(p[1] for p in points) / len(points)
    pts = transform_points(points, angle_deg=angle_deg, scale_x=scale, scale_y=scale,
                           cx=cx, cy=cy, tx=tx, ty=ty)
    if len(pts) >= 3:
        draw_polygon(pts, color, filled=filled)
    elif len(pts) == 2:
        draw_line(pts[0][0], pts[0][1], pts[1][0], pts[1][1], color)


def blend_buffers(buf_a, buf_b, w, h, alpha):
    """Alpha-blend two RGB565 buffers (alpha 0..255) using vector.scale/add,
    returning a newly allocated RGB565 bytearray of w*h*2 bytes."""
    w, h = int(w), int(h)
    if w <= 0 or h <= 0:
        return bytearray(0)
    n = w * h
    need = n * 2
    mv_a = memoryview(buf_a)
    mv_b = memoryview(buf_b)
    if len(mv_a) < need or len(mv_b) < need:
        raise ValueError("blend_buffers: input buffer smaller than w*h*2")

    alpha = _clamp(int(alpha), 0, 255)
    ia = 256 - alpha
    out = bytearray(need)

    if _vec is not None:
        c_a = array.array("h", [0] * w)
        c_b = array.array("h", [0] * w)
        acc = array.array("h", [0] * w)
        for row in range(h):
            base = row * w * 2
            for i in range(w):
                idx = base + i * 2
                pa = mv_a[idx] | (mv_a[idx + 1] << 8)
                pb = mv_b[idx] | (mv_b[idx + 1] << 8)
                c_a[i] = (pa >> 11) & 0x1F
                c_b[i] = (pb >> 11) & 0x1F
            _vec.scale(c_a, ia, c_a, shift=8)
            _vec.scale(c_b, alpha, c_b, shift=8)
            _vec.add(c_a, c_b, acc)
            for i in range(w):
                out[base + i * 2 + 1] = (_clamp(acc[i], 0, 31) << 3)

            for i in range(w):
                idx = base + i * 2
                pa = mv_a[idx] | (mv_a[idx + 1] << 8)
                pb = mv_b[idx] | (mv_b[idx + 1] << 8)
                c_a[i] = (pa >> 5) & 0x3F
                c_b[i] = (pb >> 5) & 0x3F
            _vec.scale(c_a, ia, c_a, shift=8)
            _vec.scale(c_b, alpha, c_b, shift=8)
            _vec.add(c_a, c_b, acc)
            for i in range(w):
                g = _clamp(acc[i], 0, 63)
                idx = base + i * 2
                out[idx + 1] |= (g >> 3)
                out[idx] = (g & 0x07) << 5

            for i in range(w):
                idx = base + i * 2
                pa = mv_a[idx] | (mv_a[idx + 1] << 8)
                pb = mv_b[idx] | (mv_b[idx + 1] << 8)
                c_a[i] = pa & 0x1F
                c_b[i] = pb & 0x1F
            _vec.scale(c_a, ia, c_a, shift=8)
            _vec.scale(c_b, alpha, c_b, shift=8)
            _vec.add(c_a, c_b, acc)
            for i in range(w):
                out[base + i * 2] |= _clamp(acc[i], 0, 31)
        return out

    for i in range(0, need, 2):
        pa = mv_a[i] | (mv_a[i + 1] << 8)
        pb = mv_b[i] | (mv_b[i + 1] << 8)
        px = blend(pa, pb, alpha)
        out[i] = px & 0xFF
        out[i + 1] = (px >> 8) & 0xFF
    return out


# ===================================================================
# Text
# ===================================================================

_glyphs_cache = None


def _glyphs():
    """8x8 glyphs for ASCII 32..126, built once from framebuf."""
    global _glyphs_cache
    if _glyphs_cache is None:
        import framebuf
        tmp = bytearray(8)
        fb = framebuf.FrameBuffer(tmp, 8, 8, framebuf.MONO_HLSB)
        out = bytearray(95 * 8)
        for i in range(95):
            fb.fill(0)
            fb.text(chr(32 + i), 0, 0, 1)
            out[i * 8:i * 8 + 8] = tmp
        _glyphs_cache = bytes(out)
    return _glyphs_cache


def _resolve_bg(bg):
    if bg is None:
        return T["bg"]
    if bg == TRANSPARENT:
        return None
    return bg


def text_size(text, font=None, scale=1):
    text = str(text)
    font = DEFAULT_FONT if font is None else font
    scale = max(1, int(scale))
    if font == FONT_8X8:
        lines = text.split("\n")
        w = 0
        for ln in lines:
            if len(ln) > w:
                w = len(ln)
        return w * 8 * scale, len(lines) * 8 * scale
    return _lcd.text_size(text, font, scale)


def draw_text(x, y, text, fg, bg=None, font=None, scale=1):
    """bg=None uses the theme background. bg=TRANSPARENT draws no background."""
    if _lcd is None:
        return int(x)
    x, y = int(x), int(y)
    text = text if isinstance(text, str) else str(text)
    if not text or x >= WIDTH or y >= HEIGHT:
        return x
    bg = _resolve_bg(bg)
    font = DEFAULT_FONT if font is None else font
    scale = max(1, int(scale))
    if font != FONT_8X8:
        if x < 0 or y < 0:
            return x
        return _lcd.text(x, y, text, fg, bg, font, scale)
    g = _glyphs()
    step = 8 * scale
    cx, cy = x, y
    for ch in text:
        if ch == "\n":
            cx = x
            cy += step
            continue
        if cy >= HEIGHT:
            break
        if cx >= WIDTH:
            cx += step
            continue
        if cx >= 0 and cy >= 0 and cx + step <= WIDTH and cy + step <= HEIGHT:
            o = ord(ch)
            i = o - 32 if 32 <= o < 127 else 31
            _lcd.blit_mono(cx, cy, 8, 8, g[i * 8:i * 8 + 8], fg, bg, scale)
        cx += step
    return cx


def draw_text_in(x, y, w, h, text, fg, bg=None, font=None, scale=1):
    """Centre text inside a rectangle."""
    tw, th = text_size(text, font, scale)
    tx = int(x) + max(0, (int(w) - tw) // 2)
    ty = int(y) + max(0, (int(h) - th) // 2)
    return draw_text(tx, ty, text, fg, bg, font, scale)


def draw_text_centered(cx, y, text, fg, bg=None, scale=1, font=None):
    tw, _ = text_size(text, font, scale)
    return draw_text(max(0, int(cx) - tw // 2), int(y), text, fg, bg, font, scale)


def draw_text_right(rx, y, text, fg, bg=None, scale=1, font=None):
    tw, _ = text_size(text, font, scale)
    return draw_text(max(0, int(rx) - tw), int(y), text, fg, bg, font, scale)


# ===================================================================
# Images (BMP, PNG, JPEG)
# ===================================================================

def _decoder(path):
    ext = path.rsplit(".", 1)[-1].lower()
    if ext == "png":
        import png
        return png
    if ext in ("jpg", "jpeg"):
        import jpeg
        return jpeg
    import bmp
    return bmp


def _open_image(path, max_w=None, max_h=None):
    fit = (max_w, max_h) if (max_w is not None or max_h is not None) else None
    return _decoder(path).open(path, fit=fit)


def draw_image(path, x, y, w=None, h=None, max_w=None, max_h=None,
               transparent=False, key=0x0000):
    """Draw an image scaled to fit max_w/max_h (or w/h).

    transparent=True skips pixels equal to `key` (black by default), so
    PNG backgrounds show through. Returns the drawn (width, height).
    """
    if _lcd is None or WIDTH <= 0 or HEIGHT <= 0:
        return 0, 0
    x, y = int(x), int(y)
    fit_w = max_w if max_w is not None else w
    fit_h = max_h if max_h is not None else h
    try:
        img = _open_image(path, fit_w, fit_h)
    except Exception as e:
        log_error("failed to open image {}: {}".format(path, e))
        return 0, 0
    dw, dh = img.width, img.height
    if dw <= 0 or dh <= 0:
        return 0, 0
    if not transparent:
        blit(x, y, dw, dh, img.buf)
        return dw, dh

    buf = memoryview(img.buf)
    if len(buf) < dw * dh * 2:
        log_error("transparent image buffer underflow: {}".format(path))
        return 0, 0
    for row in range(dh):
        py = y + row
        if py < 0 or py >= HEIGHT:
            continue
        base = row * dw * 2
        run_start = None
        run = bytearray()
        for col in range(dw + 1):                  # one extra step flushes the last run
            opaque = False
            if col < dw:
                px = x + col
                idx = base + col * 2
                lo = buf[idx]
                hi = buf[idx + 1]
                opaque = ((hi << 8) | lo) != key and 0 <= px < WIDTH
            if opaque:
                if run_start is None:
                    run_start = x + col
                run.append(lo)
                run.append(hi)
            elif run_start is not None:
                cw = len(run) // 2
                if 0 <= run_start and run_start + cw <= WIDTH:
                    _lcd.blit(run_start, py, cw, 1, bytes(run))
                run_start = None
                run = bytearray()
    return dw, dh


def draw_bmp(path, x, y, w=None, h=None, max_w=None, max_h=None):
    """Opaque image draw. Kept for compatibility; draw_image() is the general form."""
    return draw_image(path, x, y, w, h, max_w, max_h, transparent=False)


# ===================================================================
# Screen animations
# ===================================================================

def window_open_animation(duration=0.4, fps=60, color=None):
    color = T["bg"] if color is None else color
    clear()
    frames = max(1, int(duration * fps))
    delay = duration / frames
    cx, cy = WIDTH // 2, HEIGHT // 2
    px0 = py0 = px1 = py1 = cx
    for i in range(frames + 1):
        t = i / frames
        t = 1 - (1 - t) ** 3
        w = max(1, int(WIDTH * t))
        h = max(1, int(HEIGHT * t))
        x0, y0 = cx - w // 2, cy - h // 2
        x1, y1 = x0 + w - 1, y0 + h - 1
        if y0 < py0:
            fill_rect(x0, y0, w, py0 - y0, color)
        if y1 > py1:
            fill_rect(x0, py1 + 1, w, y1 - py1, color)
        if x0 < px0:
            fill_rect(x0, py0, px0 - x0, py1 - py0 + 1, color)
        if x1 > px1:
            fill_rect(px1 + 1, py0, x1 - px1, py1 - py0 + 1, color)
        px0, py0, px1, py1 = x0, y0, x1, y1
        time.sleep(delay)


def window_close_animation(duration=0.4, fps=60):
    frames = max(1, int(duration * fps))
    delay = duration / frames
    cx, cy = WIDTH // 2, HEIGHT // 2
    px0, py0, px1, py1 = 0, 0, WIDTH - 1, HEIGHT - 1
    for i in range(frames + 1):
        t = i / frames
        t = t * t * (3 - 2 * t)
        t = 1 - t
        w = max(1, int(WIDTH * t))
        h = max(1, int(HEIGHT * t))
        x0, y0 = cx - w // 2, cy - h // 2
        x1, y1 = x0 + w - 1, y0 + h - 1
        if y0 > py0:
            fill_rect(px0, py0, px1 - px0 + 1, y0 - py0, T["bg"])
        if y1 < py1:
            fill_rect(px0, y1 + 1, px1 - px0 + 1, py1 - y1, T["bg"])
        if x0 > px0:
            fill_rect(px0, y0, x0 - px0, y1 - y0 + 1, T["bg"])
        if x1 < px1:
            fill_rect(x1 + 1, y0, px1 - x1, y1 - y0 + 1, T["bg"])
        px0, py0, px1, py1 = x0, y0, x1, y1
        time.sleep(delay)


# ===================================================================
# Widgets
# Every widget: Class(lcd, x, y, ...). Coordinates follow the rules in the
# module docstring.
# ===================================================================

def _coord(v, total):
    if isinstance(v, float) and 0.0 <= v <= 1.0:
        return int(v * total)
    v = int(v)
    return max(0, total + v) if v < 0 else v


class UIWidget:
    """Base class. Registers itself for relayout on rotation and for redraw."""

    def __init__(self, lcd, x, y, w, h):
        bind_lcd(lcd)
        self.lcd = lcd
        self.x = _coord(x, WIDTH)
        self.y = _coord(y, HEIGHT)
        self.w = max(1, _coord(w, WIDTH))
        self.h = max(1, _coord(h, HEIGHT))
        self._fit()
        self.visible = True
        self.enabled = True
        self.pressed = False
        self.parent = None
        _widgets.append(self)

    def _fit(self):
        self.w = _clamp(self.w, 1, max(1, WIDTH))
        self.h = _clamp(self.h, 1, max(1, HEIGHT))
        self.x = _clamp(self.x, 0, max(0, WIDTH - self.w))
        self.y = _clamp(self.y, 0, max(0, HEIGHT - self.h))

    def _relayout(self, old_w, old_h, new_w, new_h):
        self.x = self.x * new_w // old_w
        self.y = self.y * new_h // old_h
        self.w = max(8, self.w * new_w // old_w)
        self.h = max(8, self.h * new_h // old_h)
        self._fit()

    def destroy(self):
        """Remove from the registry. Call for short-lived widgets."""
        if self in _widgets:
            _widgets.remove(self)

    def contains(self, px, py, margin=2):
        return (self.x - margin <= px <= self.x + self.w + margin and
                self.y - margin <= py <= self.y + self.h + margin)

    def clear_area(self, color=None):
        fill_rect(self.x, self.y, self.w, self.h, T["bg"] if color is None else color)

    def show(self, redraw=True):
        self.visible = True
        if redraw:
            self.draw()

    def hide(self, redraw=True):
        self.visible = False
        if redraw:
            self.clear_area()

    def draw(self):
        pass

    def handle_touch(self, pt):
        return False


def _repaint(widget):
    if active_screen is not None:
        active_screen.draw()
    else:
        widget.draw()


class UILabel(UIWidget):
    def __init__(self, lcd, x, y, text="", color=None, bg=TRANSPARENT, font=None,
                 scale=1, align="left", fg=None):
        self.text = str(text)
        self.color = fg if fg is not None else color
        self.bg = bg
        self.font = font
        self.scale = max(1, int(scale))
        self.align = align
        tw, th = text_size(self.text, font, self.scale)
        super().__init__(lcd, x, y, max(1, tw), max(1, th))

    def set_text(self, text, redraw=True):
        text = str(text)
        if text == self.text:
            return
        self.text = text
        tw, th = text_size(text, self.font, self.scale)
        self.w = _clamp(max(1, tw), 1, WIDTH)
        self.h = _clamp(max(1, th), 1, HEIGHT)
        self._fit()
        if redraw:
            self.draw()

    def draw(self):
        if not self.visible:
            return
        fg = self.color if self.color is not None else T["text"]
        tw, th = text_size(self.text, self.font, self.scale)
        if self.align == "center":
            tx = self.x + (self.w - tw) // 2
        elif self.align == "right":
            tx = self.x + self.w - tw
        else:
            tx = self.x
        if self.bg != TRANSPARENT and self.bg is not None:
            fill_rect(self.x, self.y, self.w, self.h, self.bg)
        draw_text(tx, self.y + max(0, (self.h - th) // 2), self.text, fg, self.bg,
                  self.font, self.scale)


UIText = UILabel


class UIButton(UIWidget):
    """Press-and-release button. action() runs on release."""

    def __init__(self, lcd, x, y, w, h, text="", action=None, color=None,
                 text_color=None, radius=8, font=None, scale=1, border=None):
        super().__init__(lcd, x, y, w, h)
        self.text = str(text)
        self.action = action
        self.color = color
        self.text_color = text_color
        self.radius = radius
        self.font = font
        self.scale = max(1, int(scale))
        self.border = border

    def set_text(self, text, redraw=True):
        self.text = str(text)
        if redraw and self.visible:
            self.draw()

    def _colors(self):
        if not self.enabled:
            return T["disabled"], T["text_muted"]
        base = self.color if self.color is not None else T["accent"]
        fg = self.text_color if self.text_color is not None else T["on_accent"]
        if self.pressed:
            base = darken(base, 70)
        return base, fg

    def draw(self):
        if not self.visible:
            return
        bg, fg = self._colors()
        r = _clamp(self.radius, 0, min(self.w, self.h) // 2)
        draw_rounded_rect(self.x, self.y, self.w, self.h, r, bg, True)
        if self.border is not None:
            draw_rounded_rect(self.x, self.y, self.w, self.h, r, self.border, False)
        if self.text:
            draw_text_in(self.x, self.y, self.w, self.h, self.text, fg, bg, self.font, self.scale)

    def handle_touch(self, pt):
        if not self.visible or not self.enabled:
            return False
        if pt is not None:
            inside = self.contains(pt[0], pt[1])
            if inside and not self.pressed:
                self.pressed = True
                self.draw()
            elif not inside and self.pressed:
                self.pressed = False
                self.draw()
            return self.pressed
        if self.pressed:
            self.pressed = False
            self.draw()
            _call(self.action, what="button action")
            return True
        return False


class UIIconButton(UIButton):
    """Button with a PNG/JPEG/BMP image, a 1 bpp icon, or text."""

    def __init__(self, lcd, x, y, w, h, image_path=None, icon_bits=None, icon_w=0,
                 icon_h=0, text="", action=None, color=None, text_color=None,
                 radius=8, font=None, bmp_path=None):
        super().__init__(lcd, x, y, w, h, text=text, action=action, color=color,
                         text_color=text_color, radius=radius, font=font)
        self.image_path = image_path if image_path is not None else bmp_path
        self.icon_bits = icon_bits
        self.icon_w = icon_w
        self.icon_h = icon_h

    def draw(self):
        if not self.visible:
            return
        bg, fg = self._colors()
        r = _clamp(self.radius, 0, min(self.w, self.h) // 2)
        draw_rounded_rect(self.x, self.y, self.w, self.h, r, bg, True)
        if self.image_path:
            inset = 4
            ih = max(1, self.h - 2 * inset - (12 if self.text else 0))
            draw_image(self.image_path, self.x + inset, self.y + inset,
                       max_w=max(1, self.w - 2 * inset), max_h=ih,
                       transparent=self.image_path.lower().endswith(".png"))
            if self.text:
                draw_text_centered(self.x + self.w // 2, self.y + self.h - 14,
                                   self.text, fg, bg, 1, self.font)
        elif self.icon_bits and self.icon_w > 0 and self.icon_h > 0:
            ix = self.x + (self.w - self.icon_w) // 2
            iy = self.y + (self.h - self.icon_h) // 2 - (6 if self.text else 0)
            draw_bitmap(ix, iy, self.icon_w, self.icon_h, self.icon_bits, fg, bg, 1)
            if self.text:
                draw_text_centered(self.x + self.w // 2, self.y + self.h - 14,
                                   self.text, fg, bg, 1, self.font)
        elif self.text:
            draw_text_in(self.x, self.y, self.w, self.h, self.text, fg, bg, self.font, self.scale)


class UIImage(UIWidget):
    """Image widget. PNGs are drawn with transparency by default."""

    def __init__(self, lcd, path, x, y, w=None, h=None, max_w=None, max_h=None, transparent=None):
        self.path = str(path)
        self.fit_w = max_w if max_w is not None else w
        self.fit_h = max_h if max_h is not None else h
        ext = self.path.rsplit(".", 1)[-1].lower()
        self.transparent = (ext == "png") if transparent is None else bool(transparent)
        bw, bh = w or 1, h or 1
        try:
            img = _open_image(self.path, self.fit_w, self.fit_h)
            bw, bh = img.width, img.height
        except Exception as e:
            log_error("UIImage could not read {}: {}".format(self.path, e))
        super().__init__(lcd, x, y, bw, bh)

    def set_path(self, path, redraw=True):
        self.path = str(path)
        ext = self.path.rsplit(".", 1)[-1].lower()
        self.transparent = (ext == "png")
        try:
            img = _open_image(self.path, self.fit_w, self.fit_h)
            self.w, self.h = img.width, img.height
            self._fit()
        except Exception as e:
            log_error("UIImage set_path failed: {}".format(e))
        if redraw and self.visible:
            self.draw()

    def draw(self):
        if self.visible:
            draw_image(self.path, self.x, self.y, max_w=self.fit_w, max_h=self.fit_h,
                       transparent=self.transparent)


class UIToggle(UIWidget):
    """On/off switch. onchange(value) runs on release."""

    def __init__(self, lcd, x, y, w=54, h=28, value=False, onchange=None,
                 on_color=None, off_color=None, knob_color=WHITE):
        super().__init__(lcd, x, y, w, h)
        self.value = bool(value)
        self.onchange = onchange
        self.on_color = on_color
        self.off_color = off_color
        self.knob_color = knob_color

    def set_value(self, v, redraw=True):
        v = bool(v)
        if v != self.value:
            self.value = v
            if redraw and self.visible:
                self.draw()

    def draw(self):
        if not self.visible:
            return
        r = min(self.w, self.h) // 2
        if self.value:
            col = self.on_color if self.on_color is not None else T["success"]
        else:
            col = self.off_color if self.off_color is not None else T["surface_alt"]
        draw_rounded_rect(self.x, self.y, self.w, self.h, r, col, True)
        draw_rounded_rect(self.x, self.y, self.w, self.h, r, T["border"], False)
        kr = max(2, r - 3)
        kx = self.x + self.w - r if self.value else self.x + r
        fill_circle(kx, self.y + self.h // 2, kr, self.knob_color)

    def handle_touch(self, pt):
        if not self.visible or not self.enabled:
            return False
        if pt is not None:
            if self.contains(pt[0], pt[1], 4):
                self.pressed = True
                return True
            return False
        if self.pressed:
            self.pressed = False
            self.value = not self.value
            self.draw()
            _call(self.onchange, self.value, what="toggle")
            return True
        return False


UISwitch = UIToggle


class UICheckbox(UIWidget):
    def __init__(self, lcd, x, y, label="", value=False, onchange=None, size=22,
                 color=None, font=None, scale=1):
        self.label = str(label)
        self.box_size = size
        self.font = font
        self.scale = max(1, int(scale))
        tw, th = text_size(self.label, font, self.scale)
        super().__init__(lcd, x, y, size + (8 + tw if self.label else 0), max(size, th))
        self.value = bool(value)
        self.onchange = onchange
        self.color = color

    def set_value(self, val, redraw=True):
        self.value = bool(val)
        if redraw and self.visible:
            self.draw()

    def draw(self):
        if not self.visible:
            return
        self.clear_area()
        accent = self.color if self.color is not None else T["accent"]
        bs = min(self.box_size, self.h)
        by = self.y + (self.h - bs) // 2
        r = max(3, bs // 5)
        draw_rounded_rect(self.x, by, bs, bs, r, accent if self.value else T["surface"], True)
        draw_rounded_rect(self.x, by, bs, bs, r, accent if self.value else T["border"], False)
        if self.value:
            draw_line(self.x + bs // 4, by + bs // 2, self.x + bs * 2 // 5, by + bs * 3 // 4, WHITE, 2)
            draw_line(self.x + bs * 2 // 5, by + bs * 3 // 4, self.x + bs * 3 // 4, by + bs // 4, WHITE, 2)
        if self.label:
            _, th = text_size(self.label, self.font, self.scale)
            draw_text(self.x + bs + 8, self.y + max(0, (self.h - th) // 2),
                      self.label, T["text"], T["bg"], self.font, self.scale)

    def handle_touch(self, pt):
        if not self.visible or not self.enabled:
            return False
        if pt is not None:
            if self.contains(pt[0], pt[1], 4):
                self.pressed = True
                return True
            return False
        if self.pressed:
            self.pressed = False
            self.value = not self.value
            self.draw()
            _call(self.onchange, self.value, what="checkbox")
            return True
        return False


class UIRadioGroup(UIWidget):
    """Mutually exclusive options. onchange(index, text) runs on tap."""

    def __init__(self, lcd, x, y, options, selected=0, onchange=None, spacing=28,
                 color=None, font=None, scale=1):
        self.options = [str(o) for o in options]
        self.spacing = max(20, int(spacing))
        self.font = font
        self.scale = max(1, int(scale))
        max_tw = 0
        for o in self.options:
            tw, _ = text_size(o, font, self.scale)
            if tw > max_tw:
                max_tw = tw
        super().__init__(lcd, x, y, 26 + max_tw, max(22, len(self.options) * self.spacing))
        self.selected = _clamp(selected, 0, max(0, len(self.options) - 1))
        self.onchange = onchange
        self.color = color

    def draw(self):
        if not self.visible:
            return
        self.clear_area()
        accent = self.color if self.color is not None else T["accent"]
        r = 9
        for i, opt in enumerate(self.options):
            cy = self.y + i * self.spacing + self.spacing // 2
            cx = self.x + r + 2
            fill_circle(cx, cy, r, T["surface"])
            draw_circle(cx, cy, r, accent if i == self.selected else T["border"])
            if i == self.selected:
                fill_circle(cx, cy, r - 4, accent)
            _, th = text_size(opt, self.font, self.scale)
            draw_text(self.x + 2 * r + 8, cy - th // 2, opt, T["text"], T["bg"], self.font, self.scale)

    def handle_touch(self, pt):
        if not self.visible or not self.enabled or not self.options:
            return False
        if pt is None or not self.contains(pt[0], pt[1]):
            return False
        idx = _clamp((pt[1] - self.y) // self.spacing, 0, len(self.options) - 1)
        if idx != self.selected:
            self.selected = idx
            self.draw()
            _call(self.onchange, idx, self.options[idx], what="radio")
        return True


class UISlider(UIWidget):
    """Horizontal when wider than tall, vertical otherwise."""

    def __init__(self, lcd, x, y, w, h=28, min_val=0, max_val=100, value=50,
                 onchange=None, color=None, step=1):
        super().__init__(lcd, x, y, w, h)
        self.min_val = min_val
        self.max_val = max_val if max_val > min_val else min_val + 1
        self.step = step
        self.value = _clamp(value, min_val, self.max_val)
        self.onchange = onchange
        self.color = color

    def _ratio(self):
        return (self.value - self.min_val) / (self.max_val - self.min_val)

    def _geom(self):
        """Track x, y, width, height, knob radius."""
        if self.w >= self.h:
            kr = max(6, self.h // 2 - 2)
            th = max(4, self.h // 3)
            return self.x + kr, self.y + (self.h - th) // 2, max(1, self.w - 2 * kr), th, kr
        kr = max(6, self.w // 2 - 2)
        tw = max(4, self.w // 3)
        return self.x + (self.w - tw) // 2, self.y + kr, tw, max(1, self.h - 2 * kr), kr

    def set_value(self, val, redraw=True):
        nv = _clamp(val, self.min_val, self.max_val)
        if nv != self.value:
            self.value = nv
            if redraw and self.visible:
                self.draw()

    def draw(self):
        if not self.visible:
            return
        self.clear_area()
        tx, ty, tw, th, kr = self._geom()
        fill = self.color if self.color is not None else T["accent"]
        t = self._ratio()
        if self.w >= self.h:
            draw_rounded_rect(tx, ty, tw, th, th // 2, T["surface_alt"], True)
            fw = int(tw * t)
            if fw > 0:
                draw_rounded_rect(tx, ty, fw, th, th // 2, fill, True)
            kx, ky = tx + fw, self.y + self.h // 2
        else:
            draw_rounded_rect(tx, ty, tw, th, tw // 2, T["surface_alt"], True)
            fh = int(th * t)
            ky0 = ty + th - fh
            if fh > 0:
                draw_rounded_rect(tx, ky0, tw, fh, tw // 2, fill, True)
            kx, ky = self.x + self.w // 2, ky0
        fill_circle(kx, ky, kr, WHITE)
        draw_circle(kx, ky, kr, T["border"])

    def handle_touch(self, pt):
        if not self.visible or not self.enabled:
            return False
        if pt is None:
            self.pressed = False
            return False
        if not self.pressed:
            if not self.contains(pt[0], pt[1], 6):
                return False
            self.pressed = True
        tx, ty, tw, th, _kr = self._geom()
        if self.w >= self.h:
            ratio = (pt[0] - tx) / max(1, tw)
        else:
            ratio = 1.0 - (pt[1] - ty) / max(1, th)
        ratio = _clamp(ratio, 0.0, 1.0)
        raw = self.min_val + ratio * (self.max_val - self.min_val)
        if self.step:
            raw = self.min_val + round((raw - self.min_val) / self.step) * self.step
        nv = _clamp(raw, self.min_val, self.max_val)
        if nv != self.value:
            self.value = nv
            self.draw()
            _call(self.onchange, self.value, what="slider")
        return True


class UIProgressBar(UIWidget):
    def __init__(self, lcd, x, y, w, h=20, value=0, min_val=0, max_val=100,
                 color=None, radius=6, show_percent=False, font=None):
        super().__init__(lcd, x, y, w, h)
        self.min_val = min_val
        self.max_val = max_val if max_val > min_val else min_val + 1
        self.value = _clamp(value, self.min_val, self.max_val)
        self.color = color
        self.radius = radius
        self.show_percent = show_percent
        self.font = font

    def set_value(self, val, redraw=True):
        nv = _clamp(val, self.min_val, self.max_val)
        if nv != self.value:
            self.value = nv
            if redraw and self.visible:
                self.draw()

    def draw(self):
        if not self.visible:
            return
        fill = self.color if self.color is not None else T["success"]
        r = _clamp(self.radius, 0, min(self.w, self.h) // 2)
        draw_rounded_rect(self.x, self.y, self.w, self.h, r, T["surface_alt"], True)
        ratio = _clamp((self.value - self.min_val) / (self.max_val - self.min_val), 0.0, 1.0)
        fw = int(self.w * ratio)
        if fw > 0:
            draw_rounded_rect(self.x, self.y, fw, self.h, min(r, fw // 2), fill, True)
        draw_rounded_rect(self.x, self.y, self.w, self.h, r, T["border"], False)
        if self.show_percent:
            draw_text_in(self.x, self.y, self.w, self.h,
                         "{}%".format(int(round(ratio * 100))), T["text"], TRANSPARENT, self.font, 1)


class UIChart(UIWidget):
    """Line or bar chart over a rolling window of values."""

    def __init__(self, lcd, x, y, w, h, data=None, min_val=0, max_val=100,
                 mode="line", color=None):
        super().__init__(lcd, x, y, w, h)
        self.data = list(data) if data else []
        self.min_val = min_val
        self.max_val = max_val if max_val > min_val else min_val + 1
        self.mode = mode
        self.color = color

    def push(self, val, max_points=32, redraw=True):
        self.data.append(val)
        if len(self.data) > max_points:
            self.data.pop(0)
        if redraw and self.visible:
            self.draw()

    def _py(self, v):
        span = self.max_val - self.min_val
        ratio = _clamp((v - self.min_val) / span, 0.0, 1.0)
        return self.y + self.h - 3 - int((self.h - 6) * ratio)

    def draw(self):
        if not self.visible:
            return
        color = self.color if self.color is not None else T["accent"]
        fill_rect(self.x, self.y, self.w, self.h, T["surface"])
        draw_rect(self.x, self.y, self.w, self.h, T["border"])
        for g in range(1, 4):
            draw_hline(self.x + 1, self.y + (self.h * g) // 4, self.w - 2, T["grid"])
        n = len(self.data)
        if n == 0:
            return
        if self.mode == "bar":
            bw = max(2, (self.w - 8) // max(1, n))
            for i, v in enumerate(self.data):
                top = self._py(v)
                bh = self.y + self.h - 3 - top
                if bh > 0:
                    fill_rect(self.x + 4 + i * bw, top, max(1, bw - 2), bh, color)
        elif n == 1:
            fill_circle(self.x + self.w // 2, self._py(self.data[0]), 3, color)
        else:
            prev = None
            for i, v in enumerate(self.data):
                px = self.x + 4 + i * (self.w - 8) // (n - 1)
                py = self._py(v)
                if prev is not None:
                    draw_line(prev[0], prev[1], px, py, color, 2)
                prev = (px, py)


class UIList(UIWidget):
    """Scrollable list. Drag to scroll; a tap selects a row and calls onselect(index, item)."""

    DRAG_PX = 6

    def __init__(self, lcd, x, y, w, h, items=None, onselect=None, item_h=30, font=None):
        super().__init__(lcd, x, y, w, h)
        self.items = list(items) if items else []
        self.onselect = onselect
        self.item_h = max(12, int(item_h))
        self.font = font
        self.scroll = 0
        self.selected = -1
        self._y0 = None
        self._s0 = 0
        self._moved = False

    def set_items(self, items, redraw=True):
        self.items = list(items)
        self.selected = -1
        self.scroll = 0
        if redraw and self.visible:
            self.draw()

    def _max_scroll(self):
        return max(0, len(self.items) * self.item_h - self.h)

    def draw(self):
        if not self.visible:
            return
        fill_rect(self.x, self.y, self.w, self.h, T["surface"])
        self.scroll = _clamp(self.scroll, 0, self._max_scroll())
        first = self.scroll // self.item_h
        offset = self.scroll % self.item_h
        rows = (self.h + offset) // self.item_h + 1
        bottom = self.y + self.h
        for i in range(rows):
            idx = first + i
            if idx >= len(self.items):
                break
            iy = self.y + i * self.item_h - offset
            top = max(iy, self.y)
            bot = min(iy + self.item_h, bottom)
            if bot <= top:
                continue
            sel = idx == self.selected
            bg = T["accent"] if sel else T["surface"]
            fg = T["on_accent"] if sel else T["text"]
            fill_rect(self.x + 1, top, self.w - 2, bot - top, bg)
            txt = str(self.items[idx])
            _, th = text_size(txt, self.font, 1)
            ty = iy + (self.item_h - th) // 2
            if ty >= self.y and ty + th <= bottom:
                draw_text(self.x + 8, ty, txt, fg, bg, self.font, 1)
        draw_rect(self.x, self.y, self.w, self.h, T["border"])

    def handle_touch(self, pt):
        if not self.visible or not self.enabled or not self.items:
            return False
        if pt is not None:
            if self._y0 is None:
                if not self.contains(pt[0], pt[1], 0):
                    return False
                self._y0 = pt[1]
                self._s0 = self.scroll
                self._moved = False
                return True
            dy = self._y0 - pt[1]
            if abs(dy) > self.DRAG_PX:
                self._moved = True
            if self._moved:
                before = self.scroll
                self.scroll = _clamp(self._s0 + dy, 0, self._max_scroll())
                if self.scroll != before:
                    self.draw()
            return True
        if self._y0 is None:
            return False
        y0, moved = self._y0, self._moved
        self._y0 = None
        if not moved:
            idx = (self.scroll + (y0 - self.y)) // self.item_h
            if 0 <= idx < len(self.items):
                self.selected = idx
                self.draw()
                _call(self.onselect, idx, self.items[idx], what="list select")
        return True


class UIDropdown(UIWidget):
    """Collapsed header that opens a list of options. onchange(index, text) on pick."""

    def __init__(self, lcd, x, y, w, h=34, options=None, selected=0, onchange=None, font=None):
        super().__init__(lcd, x, y, w, h)
        self.options = [str(o) for o in (options or ["Option 1"])]
        self.selected = _clamp(selected, 0, len(self.options) - 1)
        self.onchange = onchange
        self.font = font
        self.expanded = False

    def _rows(self):
        room = (HEIGHT - (self.y + self.h)) // self.h
        return max(0, min(len(self.options), room))

    def draw(self):
        if not self.visible:
            return
        r = 6
        draw_rounded_rect(self.x, self.y, self.w, self.h, r, T["surface_alt"], True)
        draw_rounded_rect(self.x, self.y, self.w, self.h, r, T["border"], False)
        cur = self.options[self.selected]
        _, th = text_size(cur, self.font, 1)
        draw_text(self.x + 10, self.y + (self.h - th) // 2, cur, T["text"], T["surface_alt"], self.font, 1)
        ax = self.x + self.w - 18
        ay = self.y + self.h // 2
        draw_triangle(ax - 5, ay - 3, ax + 5, ay - 3, ax, ay + 4, T["text"], True)
        if self.expanded:
            for i in range(self._rows()):
                ry = self.y + self.h * (i + 1)
                sel = i == self.selected
                bg = T["accent"] if sel else T["surface"]
                fill_rect(self.x, ry, self.w, self.h, bg)
                draw_text(self.x + 10, ry + (self.h - th) // 2, self.options[i],
                          T["on_accent"] if sel else T["text"], bg, self.font, 1)
            draw_rect(self.x, self.y + self.h, self.w, self._rows() * self.h, T["accent"])

    def handle_touch(self, pt):
        if not self.visible or not self.enabled:
            return False
        if pt is None:
            self.pressed = False
            return False
        if self.pressed:
            return True
        self.pressed = True
        if _point_in(pt, self.x, self.y, self.w, self.h):
            self.expanded = not self.expanded
        elif self.expanded and _point_in(pt, self.x, self.y + self.h, self.w, self._rows() * self.h):
            idx = (pt[1] - (self.y + self.h)) // self.h
            self.selected = _clamp(idx, 0, len(self.options) - 1)
            self.expanded = False
            _call(self.onchange, self.selected, self.options[self.selected], what="dropdown")
        else:
            self.expanded = False
        _repaint(self)
        return True


def _point_in(pt, x, y, w, h):
    return x <= pt[0] < x + w and y <= pt[1] < y + h


class UITabs(UIWidget):
    def __init__(self, lcd, x, y, w, h=36, tabs=None, selected=0, onchange=None, font=None):
        super().__init__(lcd, x, y, w, h)
        self.tabs = [str(t) for t in (tabs or ["Tab 1", "Tab 2"])]
        self.selected = _clamp(selected, 0, max(0, len(self.tabs) - 1))
        self.onchange = onchange
        self.font = font

    def draw(self):
        if not self.visible or not self.tabs:
            return
        draw_rounded_rect(self.x, self.y, self.w, self.h, 6, T["surface"], True)
        n = len(self.tabs)
        tw = self.w // n
        for i, title in enumerate(self.tabs):
            tx = self.x + i * tw
            cw = (self.w - i * tw) if i == n - 1 else tw
            on = i == self.selected
            if on:
                draw_rounded_rect(tx + 2, self.y + 2, cw - 4, self.h - 4, 5, T["accent"], True)
            draw_text_in(tx, self.y, cw, self.h, title,
                         T["on_accent"] if on else T["text_muted"],
                         T["accent"] if on else T["surface"], self.font, 1)

    def handle_touch(self, pt):
        if not self.visible or not self.enabled or not self.tabs:
            return False
        if pt is None:
            self.pressed = False
            return False
        if self.pressed or not self.contains(pt[0], pt[1], 0):
            return self.pressed
        self.pressed = True
        idx = _clamp((pt[0] - self.x) * len(self.tabs) // max(1, self.w), 0, len(self.tabs) - 1)
        if idx != self.selected:
            self.selected = idx
            self.draw()
            _call(self.onchange, idx, self.tabs[idx], what="tabs")
        return True


UITabBar = UITabs


class UICard(UIWidget):
    """Panel that groups child widgets."""

    def __init__(self, lcd, x, y, w, h, title=None, radius=10, font=None, bg=None, border=None):
        super().__init__(lcd, x, y, w, h)
        self.title = title
        self.radius = radius
        self.font = font
        self.bg = bg
        self.border = border
        self.children = []

    def add(self, widget):
        widget.parent = self
        if widget not in self.children:
            self.children.append(widget)
        return widget

    def draw(self):
        if not self.visible:
            return
        bg = self.bg if self.bg is not None else T["surface"]
        border = self.border if self.border is not None else T["border"]
        r = _clamp(self.radius, 0, min(self.w, self.h) // 2)
        draw_rounded_rect(self.x, self.y, self.w, self.h, r, bg, True)
        draw_rounded_rect(self.x, self.y, self.w, self.h, r, border, False)
        if self.title:
            draw_text(self.x + 10, self.y + 8, self.title, T["title"], bg, self.font, 1)
            _, th = text_size(self.title, self.font, 1)
            draw_hline(self.x + 6, self.y + th + 12, max(1, self.w - 12), border)
        for c in self.children:
            c.draw()

    def handle_touch(self, pt):
        if not self.visible or not self.enabled:
            return False
        for c in reversed(self.children):
            if c.handle_touch(pt):
                return True
        return False

    def destroy(self):
        for c in self.children:
            c.destroy()
        UIWidget.destroy(self)


class UIModal(UICard):
    """Centred dialog with OK and Cancel, plus an X to close. Non-blocking."""

    def __init__(self, lcd, title="Confirm", message="", ok_text="OK", cancel_text="Cancel",
                 on_ok=None, on_cancel=None, on_close=None, w=240, h=140, font=None):
        w = min(w, WIDTH - 24)
        h = min(h, HEIGHT - 24)
        super().__init__(lcd, (WIDTH - w) // 2, (HEIGHT - h) // 2, w, h,
                         title=title, radius=10, font=font)
        self.message = str(message)
        self._on_ok = on_ok
        self._on_cancel = on_cancel
        self._on_close = on_close
        bw = (w - 30) // 2
        by = self.y + self.h - 42
        self.add(UIButton(lcd, self.x + 10, by, bw, 32, ok_text, action=self._ok))
        self.add(UIButton(lcd, self.x + 20 + bw, by, bw, 32, cancel_text,
                          action=self._cancel, color=GRAY))
        self.add(UIButton(lcd, self.x + w - 28, self.y + 4, 22, 22, "X",
                          action=self._close, color=ACCENT_RED, radius=4))

    def _finish(self, cb):
        self.hide()
        _call(cb, what="dialog")

    def _ok(self):
        self._finish(self._on_ok)

    def _cancel(self):
        self._finish(self._on_cancel)

    def _close(self):
        self._finish(self._on_close)

    def draw(self):
        if not self.visible:
            return
        super().draw()
        max_lines = max(1, (self.h - 76) // 10)
        for i, ln in enumerate(_wrap(self.message, (self.w - 20) // 8)[:max_lines]):
            draw_text(self.x + 10, self.y + 30 + i * 10, ln, T["text"], T["surface_alt"], FONT_8X8, 1)


class DialogBox:
    """Blocking dialog. show() returns "yes", "no", or None (X). Callbacks run after
    the dialog is cleared. Use UIModal for the non-blocking version."""

    def __init__(self, lcd, title="Dialog", message="", btn_yes="Yes", btn_no="No",
                 on_yes=None, on_no=None, on_exit=None, w=260, h=140):
        self.lcd = lcd
        self.title = title
        self.message = message
        self.btn_yes = btn_yes
        self.btn_no = btn_no
        self.on_yes = on_yes
        self.on_no = on_no
        self.on_exit = on_exit
        self.w = w
        self.h = h

    def show(self):
        result = ["exit"]

        def set_result(v):
            result[0] = v

        m = UIModal(self.lcd, self.title, self.message, self.btn_yes, self.btn_no,
                    on_ok=lambda: set_result("yes"), on_cancel=lambda: set_result("no"),
                    on_close=lambda: set_result("exit"), w=self.w, h=self.h)
        m.show()
        try:
            while m.visible:
                poll([m])
                time.sleep_ms(10)
        finally:
            m.destroy()
        if active_screen is not None:
            active_screen.draw()
        choice = result[0]
        if choice == "yes":
            _call(self.on_yes, what="dialog yes")
            return "yes"
        if choice == "no":
            _call(self.on_no, what="dialog no")
            return "no"
        _call(self.on_exit, what="dialog exit")
        return None


class UIToast:
    """Banner at the bottom of the screen. show() blocks for `duration` seconds
    unless blocking=False."""

    def __init__(self, lcd, text, duration=2, bg=None, fg=None, on_hide=None):
        bind_lcd(lcd)
        self.text = str(text)
        self.duration = duration
        self.bg = bg
        self.fg = fg
        self.on_hide = on_hide
        self._area = None

    def show(self, blocking=True):
        h = 26
        x, y, w = 10, HEIGHT - h - 4, WIDTH - 20
        self._area = (x, y, w, h)
        bg = self.bg if self.bg is not None else T["surface_alt"]
        fg = self.fg if self.fg is not None else T["text"]
        draw_rounded_rect(x, y, w, h, 6, bg, True)
        msg = self.text[:max(1, (w - 16) // 8)]
        draw_text(x + 8, y + (h - 8) // 2, msg, fg, bg, FONT_8X8, 1)
        if blocking:
            time.sleep(self.duration)
            self.hide()

    def hide(self):
        if self._area is None:
            return
        x, y, w, h = self._area
        self._area = None
        if self.on_hide is not None:
            _call(self.on_hide, what="toast hide")
        elif active_screen is not None:
            active_screen.draw()
        else:
            fill_rect(x, y, w, h, T["bg"])


class VirtualKeyboard:
    """On-screen keyboard that fills .buffer. Keys are drawn at the bottom of the screen.
    ok_action(buffer) runs on OK. The alias Keyboard is the same class."""

    DEBOUNCE_MS = 180

    def __init__(self, height=140, ok_action=None, lcd=None):
        if lcd is not None:
            bind_lcd(lcd)
        self._req_h = height
        self.ok_action = ok_action
        self.buffer = ""
        self.case_upper = False
        self.symbol_mode = False
        self.key_buttons = []
        self.last_touch_ms = 0
        self._update_dimensions()

    def _update_dimensions(self):
        self.width = WIDTH - 16
        self.x = 8
        self.height = min(self._req_h, HEIGHT - 60)
        self.y = HEIGHT - self.height - 8

    def _layout(self):
        if self.symbol_mode:
            return [
                list("1234567890"),
                list("-/\\:;()_|+"),
                [".", "@", "#", "$", "&", "%", "ABC"],
                ["SPACE", "DEL", "OK"],
            ]
        rows = [
            list("QWERTYUIOP"),
            list("ASDFGHJKL"),
            ["Aa"] + list("ZXCVBNM") + ["DEL"],
            ["123", "SPACE", "OK"],
        ]
        if not self.case_upper:
            rows = [[k.lower() if len(k) == 1 else k for k in row] for row in rows]
        return rows

    def _add_key(self, x, y, w, h, label):
        self.key_buttons.append({"x": x, "y": y, "w": w, "h": h, "label": label})

    def render(self):
        self._update_dimensions()
        fill_rect(self.x, self.y, self.width, self.height, T["kb_bg"])
        draw_rect(self.x, self.y, self.width, self.height, T["kb_border"])
        self.key_buttons = []
        rows = self._layout()
        n = len(rows)
        row_h = (self.height - 10) // n
        gap = 3
        for r, row in enumerate(rows):
            ry = self.y + 5 + r * row_h
            kh = row_h - gap
            if r == n - 1:
                if self.symbol_mode:
                    spw = self.width - 150 - gap * 2
                    specs = [("SPACE", self.x + 5, spw),
                             ("DEL", self.x + 5 + spw + gap, 70),
                             ("OK", self.x + self.width - 75, 70)]
                else:
                    specs = [("123", self.x + 5, 65),
                             ("SPACE", self.x + 75, self.width - 145 - gap * 2),
                             ("OK", self.x + self.width - 65, 60)]
                for label, kx, kw in specs:
                    self._add_key(kx, ry, kw, kh, label)
            else:
                k_w = (self.width - 10 - (len(row) - 1) * gap) // len(row)
                for i, label in enumerate(row):
                    kw = k_w + 10 if label in ("Aa", "DEL") else k_w
                    self._add_key(self.x + 5 + i * (k_w + gap), ry, kw, kh, label)
        for k in self.key_buttons:
            self._draw_key(k, False)

    def _draw_key(self, key, pressed):
        x, y, w, h, label = key["x"], key["y"], key["w"], key["h"], key["label"]
        special = label in ("SPACE", "DEL", "OK", "123", "ABC", "Aa")
        fill = T["kb_press"] if pressed else (T["kb_action"] if special else T["kb_key"])
        fg = T["on_accent"] if pressed else T["kb_text"]
        fill_rect(x, y, w, h, fill)
        draw_rect(x, y, w, h, T["kb_border"])
        tw, th = text_size(label, FONT_8X8, 1)
        draw_text(x + (w - tw) // 2, y + (h - th) // 2, label, fg, fill, FONT_8X8, 1)

    def open(self):
        self.render()

    def close(self):
        """Erase the keyboard area and forget its keys."""
        fill_rect(self.x, self.y, self.width, self.height, T["bg"])
        self.key_buttons = []

    def check_touch(self):
        """Call once per loop. Returns the buffer when OK is pressed, else None."""
        pt = get_touch()
        if not pt:
            return None
        now = time.ticks_ms()
        if self.last_touch_ms and time.ticks_diff(now, self.last_touch_ms) < self.DEBOUNCE_MS:
            return None
        tx, ty = pt
        for key in self.key_buttons:
            if key["x"] <= tx <= key["x"] + key["w"] and key["y"] <= ty <= key["y"] + key["h"]:
                self._draw_key(key, True)
                time.sleep_ms(50)
                self._draw_key(key, False)
                self.last_touch_ms = now
                label = key["label"]
                if label == "DEL":
                    self.buffer = self.buffer[:-1]
                elif label == "SPACE":
                    self.buffer += " "
                elif label == "OK":
                    _call(self.ok_action, self.buffer, what="keyboard OK")
                    return self.buffer
                elif label == "Aa":
                    self.case_upper = not self.case_upper
                    self.render()
                elif label == "123":
                    self.symbol_mode = True
                    self.render()
                elif label == "ABC":
                    self.symbol_mode = False
                    self.render()
                else:
                    self.buffer += label
                while get_touch() is not None:
                    time.sleep_ms(10)
                return None
        return None

    def get_buffer(self, clear=False):
        out = self.buffer
        if clear:
            self.buffer = ""
        return out

    def clear_buffer(self):
        self.buffer = ""


Keyboard = VirtualKeyboard
VitualKeyboard = VirtualKeyboard          # name used by boot.py


class UIInputTextBox(UIWidget):
    """Single-line field fed by a keyboard's .buffer. Tapping it opens the keyboard.
    Include it in the list passed to poll() so the caret blinks and changes redraw."""

    def __init__(self, lcd, x, y, w, h, keyboard, padding=4, blink_ms=500):
        super().__init__(lcd, x, y, w, h)
        self.kb = keyboard
        self.padding = padding
        self.cols = max(1, (self.w - padding * 2) // 8)
        self.focused = False
        self._down = False
        self._last_buf = None
        self._caret_on = True
        self._last_blink = time.ticks_ms()
        self._blink_ms = blink_ms

    def draw(self, force=False):
        if not self.visible:
            return
        buf = self.kb.buffer
        now = time.ticks_ms()
        blink = False
        if self.focused and time.ticks_diff(now, self._last_blink) > self._blink_ms:
            self._caret_on = not self._caret_on
            self._last_blink = now
            blink = True
        if not force and buf == self._last_buf and not blink:
            return
        self._last_buf = buf
        fill_rect(self.x, self.y, self.w, self.h, T["surface"])
        draw_rect(self.x, self.y, self.w, self.h, T["border"])
        shown = buf[-max(1, self.cols - 1):] if buf else ""
        text = shown + ("|" if (self.focused and self._caret_on) else "")
        if text:
            draw_text(self.x + self.padding, self.y + (self.h - 8) // 2,
                      text, T["text"], T["surface"], FONT_8X8, 1)

    def handle_touch(self, pt):
        if not self.visible or not self.enabled:
            return False
        if pt is None:
            if self._down:
                self._down = False
            return False
        if not self.contains(pt[0], pt[1], 0):
            return False
        if not self._down:
            self._down = True
            self.focused = True
            self.kb.open()
            self.draw(force=True)
        return True


class UIScreen:
    """A set of widgets drawn together on a background."""

    def __init__(self, lcd, bg=None, widgets=None):
        bind_lcd(lcd)
        self.lcd = lcd
        self.bg = bg
        self.widgets = list(widgets) if widgets else []

    def add(self, widget):
        if widget not in self.widgets:
            self.widgets.append(widget)
        return widget

    def show(self):
        global active_screen
        active_screen = self
        self.draw()

    def draw(self):
        clear(self.bg)
        for w in self.widgets:
            if w.visible:
                w.draw()

    def poll(self):
        return poll(self.widgets)


Screen = UIScreen


def set_screen(screen):
    screen.show()


class UIWindow(UIScreen):
    """Screen with a title bar, a close (X) button, and a background that is a
    solid colour (int), a picture (str path), or a gradient set by draw_gradient()."""

    def __init__(self, lcd, title=None, background=None, on_exit=None,
                 taskbar_color=None, title_color=None, taskbar_height=35,
                 exit_button=True, widgets=None):
        solid = background if isinstance(background, int) else None
        super().__init__(lcd, bg=solid, widgets=widgets)
        self.wallpaper = background if isinstance(background, str) else None
        self.title = title
        self.on_exit = on_exit
        self.taskbar_color = taskbar_color
        self.title_color = title_color
        self.taskbar_height = taskbar_height
        self._grad = None
        self.exit_btn = None
        if exit_button:
            sz = max(16, taskbar_height - 5)
            self.exit_btn = UIButton(lcd, WIDTH - sz - 2, (taskbar_height - sz) // 2, sz, sz,
                                     "X", action=self._exit, color=ACCENT_RED, radius=4)

    def _exit(self):
        _call(self.on_exit, what="window exit")

    def draw_gradient(self, c1, c2, vertical=True):
        self._grad = (c1, c2, vertical)

    def _paint_background(self):
        if self._grad is not None:
            c1, c2, vertical = self._grad
            draw_gradient_rect(0, 0, WIDTH, HEIGHT, c1, c2, vertical)
        elif self.wallpaper:
            draw_bmp(self.wallpaper, 0, 0, WIDTH, HEIGHT)
        else:
            clear(self.bg)

    def _paint_taskbar(self):
        h = self.taskbar_height
        tc = self.taskbar_color if self.taskbar_color is not None else T["taskbar"]
        fill_rect(0, 0, WIDTH, h, tc)
        if self.title:
            tcol = self.title_color if self.title_color is not None else T["title"]
            draw_text_centered(WIDTH // 2, (h - 8) // 2, self.title, tcol, tc)
        if self.exit_btn is not None:
            self.exit_btn.x = WIDTH - self.exit_btn.w - 2
            self.exit_btn.draw()

    def draw(self):
        self._paint_background()
        self._paint_taskbar()
        for w in self.widgets:
            if w.visible:
                w.draw()

    def start(self, animate=True):
        if animate:
            window_open_animation(0.4, 60)
        self.show()

    def close(self, animate=True):
        global active_screen
        if animate:
            window_close_animation(0.4, 60)
        if active_screen is self:
            active_screen = None

    def poll(self):
        ws = list(self.widgets)
        if self.exit_btn is not None:
            ws.append(self.exit_btn)
        return poll(ws)


# ===================================================================
# Input dispatch
# ===================================================================

def poll(widgets=None):
    """Sample touch once and dispatch to widgets, top-most first.
    With no argument, uses the active screen's widgets. Returns True if a widget took the touch."""
    if widgets is None:
        widgets = active_screen.widgets if active_screen is not None else _widgets
    pt = get_touch()
    handled = False
    for w in reversed(widgets):
        if w.visible and w.handle_touch(pt):
            handled = True
            if pt is not None:
                break
    return handled


# ===================================================================
# Toast and modal helpers exported for app code
# ===================================================================

def show_toast(text, duration=2, bg=None, fg=None):
    UIToast(_lcd, text, duration=duration, bg=bg, fg=fg).show()


def alert(title, message):
    """Blocking OK-only message box."""
    DialogBox(_lcd, title=title, message=message, btn_yes="OK", btn_no="Close").show()
