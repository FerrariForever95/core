# kernel.py -- Zeno OS kernel (Standalone Graphics-API Edition - Fast Native Studio Theme).
import os, sys, gc, uio, time
import zeno
import Services as S

# ---------------------------------------------------------------------------
# GRAPHICS IMPORT & LCD BINDING FROM ZENO.UI
# ---------------------------------------------------------------------------
if "/bin/Graphics" not in sys.path:
    sys.path.append("/bin/Graphics")
from Graphics import Graphics as gfx
G = gfx
UIIconButton = G.UIIconButton

# Retrieve lcd from zeno.ui (initialized during boot sequence)
lcd = getattr(zeno, "ui", None)
if lcd is None:
    import lcd as _lcd
    lcd = _lcd
    zeno.ui = lcd

# Ensure graphics stack knows about the shared lcd instance
G.bind_lcd(lcd)

# ---------------------------------------------------------------------------
# KERNEL AUTH (flags other modules read)
# ---------------------------------------------------------------------------
zeno.boot_cap = None
zeno.authorized = True

# ---------------------------------------------------------------------------
# LOGGER -- initialised at kernel load
# ---------------------------------------------------------------------------
log = S.Logger()
log.debug("kernel loading (standalone)", source="KERNEL")

# ---------------------------------------------------------------------------
# CONFIG
# ---------------------------------------------------------------------------
ROTATION      = getattr(zeno, "rotation", 1)      # 0/2 portrait, 1/3 landscape
APP_PATH      = "/SYSTEM32/APPS"
LOGO_PATH     = "/SYSTEM32/APPS/LOGO"
POWER_BMP     = "/SYSTEM32/RESOURCES/power.png"   # Supports .png (transparent) or .bmp/.jpg

TASKBAR_H     = 35
TASKBAR_RGB   = (44, 0, 30)      # Exact Ubuntu Dark Aubergine (RGB: 44, 0, 30)
POWER_SIZE    = 31               # icon tile in the taskbar
LOGO_SIZE     = 50               # app logo; tile adds 4px inset each side
TILE          = LOGO_SIZE + 8
PADDING       = 10
TOUCH_MARGIN  = PADDING // 2     # extra touch area, kept < half the gap so tiles never overlap


# ---------------------------------------------------------------------------
# FAST NATIVE C STUDIO WALLPAPER (ZERO PYTHON PIXEL LOOPS)
# ---------------------------------------------------------------------------
def draw_wallpaper():
    """Renders a smooth multi-stop Ubuntu Studio gradient in native C (<15 ms)."""
    sw, sh = G.WIDTH, G.HEIGHT
    top = TASKBAR_H
    body_h = sh - top
    if body_h <= 0:
        return

    # 3-band vertical native C gradient (Obsidian Aubergine -> Berry Plum -> Ubuntu Orange)
    h1 = body_h // 2
    h2 = body_h - h1

    c_top = G.color565(34, 4, 24)       # Deep Obsidian Aubergine
    c_mid = G.color565(126, 28, 54)     # Berry-Plum Midtone
    c_bot = G.color565(224, 78, 26)     # Warm Ubuntu Orange

    G.draw_gradient_rect(0, top, sw, h1, c_top, c_mid, vertical=True)
    G.draw_gradient_rect(0, top + h1, sw, h2, c_mid, c_bot, vertical=True)

    # Crisp studio accent lines & bottom anchor bar
    G.draw_hline(0, top, sw, G.color565(233, 84, 32))
    G.draw_line(0, top + int(body_h * 0.78), sw - 1, top + int(body_h * 0.28),
                G.color565(250, 145, 75), width=2)
    G.draw_line(0, top + int(body_h * 0.62), int(sw * 0.85), top + 2,
                G.color565(155, 44, 82), width=1)
    G.fill_rect(0, sh - 2, sw, 2, G.color565(24, 3, 18))


# ---------------------------------------------------------------------------
# GRAPHICS WIDGET & HELPERS
# ---------------------------------------------------------------------------
class AppIcon(UIIconButton):
    """Icon tile with a slightly larger touch area than its drawn size."""
    def contains(self, px, py, margin=2):
        return G.UIWidget.contains(self, px, py, TOUCH_MARGIN)


title_label = None
btn_power = None
dlg = None
active_modal = None
home_widgets = []
_icons = []
_app_names = None
running = True


def _unregister(w):
    try:
        w.destroy()
    except Exception:
        pass


def _safe_draw(w):
    try:
        w.draw()
    except Exception as e:
        log.error("draw failed ({}): {}".format(type(w).__name__, e), source="KERNEL")


def _draw_taskbar():
    bar = G.color565(*TASKBAR_RGB)
    G.fill_rect(0, 0, G.WIDTH, TASKBAR_H, bar)
    _safe_draw(title_label)
    _safe_draw(btn_power)


def scan_apps():
    try:
        apps = os.listdir(APP_PATH)
        logo_files = set(os.listdir(LOGO_PATH))
    except Exception:
        return []

    valid_apps = []
    for f in apps:
        if f.endswith(".py"):
            base = f[:-3]
            if (base + ".bmp") in logo_files or (base + ".png") in logo_files or (base + ".jpg") in logo_files:
                valid_apps.append(base)
    return sorted(valid_apps)


def get_logo_path(name):
    """Prefers fast raw .bmp first, falls back to .png / .jpg."""
    for ext in (".bmp", ".png", ".jpg", ".jpeg"):
        p = LOGO_PATH + "/" + name + ext
        try:
            os.stat(p)
            return p
        except Exception:
            continue
    return LOGO_PATH + "/" + name + ".bmp"


def build_icons(names):
    global _icons, _app_names
    for b in _icons:
        _unregister(b)
    _icons = []
    sw, sh = G.WIDTH, G.HEIGHT
    x = PADDING
    y = TASKBAR_H + PADDING
    for name in names:
        if x + TILE > sw:
            x = PADDING
            y += TILE + PADDING
        if y + TILE > sh:
            break

        _icons.append(AppIcon(
            lcd,
            x, y, TILE, TILE,
            image_path=get_logo_path(name),
            action=lambda n=name: launch_app(n),
            color=G.color565(52, 16, 44), radius=10))
        x += TILE + PADDING
    _app_names = names


def redraw_home(rescan=False):
    global active_modal
    active_modal = None
    _draw_taskbar()
    draw_wallpaper()
    if rescan or _app_names is None:
        names = scan_apps()
        if names != _app_names:
            build_icons(names)
    for b in _icons:
        _safe_draw(b)

    home_widgets[:] = [btn_power] + _icons
    gc.collect()


# ---------------------------------------------------------------------------
# APP SYSTEM & ERROR DIALOG HANDLING
# ---------------------------------------------------------------------------
class AppExit(Exception):
    pass


def show_error_dialog(title, err_message):
    global active_modal
    if active_modal is not None:
        _unregister(active_modal)
    active_modal = G.UIModal(
        lcd,
        title=title,
        message=str(err_message)[:180],
        ok_text="Dismiss",
        cancel_text="Home",
        on_ok=redraw_home,
        on_cancel=redraw_home,
        on_close=redraw_home,
        w=320,
        h=150
    )
    active_modal.show()


def launch_app(name):
    path = APP_PATH + "/" + name + ".py"

    globals()["APP_EXIT"] = AppExit

    print("[KERNEL] Launching app:", name)
    log.debug("launching app '{}'".format(name), source="KERNEL")

    try:
        with open(path) as f:
            code = f.read()

        exec(code, globals())

    except AppExit:
        print("[KERNEL] App exited cleanly via APP_EXIT:", name)
        log.debug("app '{}' exited normally".format(name), source="KERNEL")

    except Exception as e:
        buf = uio.StringIO()
        sys.print_exception(e, buf)
        err_output = buf.getvalue()

        print("[APP ERROR CRASH]", name)
        print(err_output)

        log.error("app '{}' crashed: {}".format(name, e), source="KERNEL")
        show_error_dialog("Error: " + name, str(e))

    finally:
        redraw_home(rescan=False)


# ---------------------------------------------------------------------------
# POWER DIALOG
# ---------------------------------------------------------------------------
def _shutdown():
    global running
    log.debug("shutdown confirmed - exiting to REPL", source="KERNEL")
    try:
        G.window_close_animation(0.4)
        G.clear(G.BLACK)
    except Exception as e:
        log.error("shutdown display step failed: {}".format(e), source="KERNEL")
    running = False


def show_power():
    global active_modal
    active_modal = dlg
    dlg.show()


# ---------------------------------------------------------------------------
# UI START
# ---------------------------------------------------------------------------
def start_ui():
    global title_label, btn_power, dlg

    bar = G.color565(*TASKBAR_RGB)
    title_font = getattr(lcd, "FONT_SANS16", G.FONT_8X8)
    _, th = G.text_size("Zeno OS", title_font, 1)

    title_label = G.UILabel(
        lcd,
        10, (TASKBAR_H - th) // 2,
        text="Zeno OS",
        color=G.WHITE,
        bg=bar,
        font=title_font
    )

    power_x = G.WIDTH - POWER_SIZE - 4
    power_y = (TASKBAR_H - POWER_SIZE) // 2

    btn_power = UIIconButton(
        lcd,
        power_x, power_y, POWER_SIZE, POWER_SIZE,
        image_path=POWER_BMP, action=show_power, color=bar, radius=6)

    dlg = G.UIModal(
        lcd,
        title="Power",
        message="Shutdown?",
        ok_text="Yes",
        cancel_text="No",
        on_ok=_shutdown,
        on_cancel=redraw_home,
        on_close=redraw_home
    )
    dlg.visible = False

    redraw_home(rescan=True)


# ---------------------------------------------------------------------------
# BRING-UP & STANDALONE EVENT LOOP
# ---------------------------------------------------------------------------
start_ui()
log.debug("kernel ready (standalone ui loop running)", source="KERNEL")

while running:
    current_modal = active_modal if (active_modal and active_modal.visible) else None

    G.poll([current_modal] if current_modal else home_widgets)

    time.sleep_ms(15)

log.debug("kernel exited cleanly to REPL", source="KERNEL")
