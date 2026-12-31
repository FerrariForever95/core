# kernel.py -- Zeno OS kernel (Standalone Graphics-API Edition - Fast Native Studio Theme).
# Only apps verified by the package manager are listed and launched.
import os, sys, gc, uio, time
import zeno
import Services as S

# ---------------------------------------------------------------------------
# GRAPHICS IMPORT & LCD BINDING FROM ZENO.UI
# ---------------------------------------------------------------------------
if "/bin/Graphics" not in sys.path:
    sys.path.append("/bin/Graphics")
import Graphics as gfx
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
# LOGGER & PACKAGE MANAGER -- initialised at kernel load
# ---------------------------------------------------------------------------
log = S.Logger()
log.debug("kernel loading (standalone)", source="KERNEL")

try:
    pm = S.PackageManager()
except Exception as e:
    pm = None  # fail closed: no app runs unverified
    log.error("package manager unavailable: {}".format(e), source="KERNEL")

# ---------------------------------------------------------------------------
# CONFIG
# ---------------------------------------------------------------------------
ROTATION      = getattr(zeno, "rotation", 1)      # 0/2 portrait, 1/3 landscape
APP_PATH      = "/SYSTEM32/APPS"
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

    # Crisp studio taskbar accent line & bottom anchor bar
    G.draw_hline(0, top, sw, G.color565(233, 84, 32))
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
_apps = {}          # verified apps: name -> info from the package manager
_blocked = {}       # rejected apps: name -> reason
_reported = None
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
    """Names of apps the package manager accepts; fills _apps and _blocked."""
    _apps.clear()
    _blocked.clear()
    if pm is None:
        _blocked["Apps"] = "package manager unavailable, run 'recover'"
        return []
    try:
        results = pm.verify_apps()
    except Exception as e:
        _blocked["Apps"] = "verification failed: {}".format(e)
        return []
    for name, (ok, reason, info) in results.items():
        if ok:
            _apps[name] = info
        else:
            _blocked[name] = reason
            log.error("app '{}' blocked: {}".format(name, reason), source="KERNEL")
    return sorted(_apps)


def get_logo_path(name):
    """Logo recorded for a verified app."""
    info = _apps.get(name)
    if info and info.get("logo"):
        return info["logo"]
    return "{}/{}/logo.bmp".format(APP_PATH, name)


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
    if active_modal is not None and active_modal is not dlg:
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


def report_blocked():
    """Show rejected apps once, and again only when the list changes."""
    global _reported
    text = "; ".join("{}: {}".format(n, _blocked[n]) for n in sorted(_blocked))
    if text and text != _reported:
        show_error_dialog("Apps blocked: {}".format(len(_blocked)), text)
    _reported = text


def launch_app(name):
    # Verify again: files may have changed since the icon was drawn.
    ok, reason, info = False, "package manager unavailable", {}
    if pm is not None:
        ok, reason, info = pm.verify_app(name)
    if not ok:
        log.error("refused to launch '{}': {}".format(name, reason), source="KERNEL")
        redraw_home(rescan=True)
        show_error_dialog("Blocked: " + name, reason)
        return

    path = info["path"]
    print("[KERNEL] Launching app:", name)
    log.debug("launching app '{}'".format(name), source="KERNEL")

    # A copy, so an app cannot overwrite the kernel's own names.
    env = dict(globals())
    env.update({"__name__": "__main__", "__file__": path, "APP_EXIT": AppExit})
    error = None
    zeno.current_app = name  # lets Services.network_api() enforce this app's permissions

    try:
        with open(path) as f:
            code = f.read()

        exec(code, env)

    except (AppExit, SystemExit):
        print("[KERNEL] App exited cleanly:", name)
        log.debug("app '{}' exited normally".format(name), source="KERNEL")

    except Exception as e:
        buf = uio.StringIO()
        sys.print_exception(e, buf)

        print("[APP ERROR CRASH]", name)
        print(buf.getvalue())

        log.error("app '{}' crashed: {}".format(name, e), source="KERNEL")
        error = str(e)

    finally:
        zeno.current_app = None
        env.clear()
        shell = sys.modules.get("ZenShell")
        if shell is not None:
            shell.set_io(None, input)  # undo any app redirection
        redraw_home(rescan=True)

    # Shown after the redraw, otherwise the home screen paints over it.
    if error is not None:
        show_error_dialog("Error: " + name, error)
    else:
        report_blocked()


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
    report_blocked()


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
