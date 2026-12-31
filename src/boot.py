import gc, machine, time, os, sys
from machine import Pin
machine.freq(240_000_000)
# Module search path. Without these, Graphics, Services, zeno and zfs cannot be imported.
for _p in ("/bin", "/bin/Graphics", "/bin/ZenCMD", "/SYSTEM32/OS"):
    if _p not in sys.path:
        sys.path.append(_p)
try:
    import neopixel          # optional
except ImportError:
    neopixel = None
import Graphics


# ================================================================ CONFIG
BOOT_CONSOLE = True        # show boot logs on LCD during boot only
DEBUG_REPL = True          # mirror logs & tracebacks to the serial REPL
BOOT_LINE_DELAY_MS = 1    # subtle pacing so lines are readable (0 = instant)
DISPLAY_REINIT = False     # keep False so lcd.init() is never called twice per pass
LANDSCAPE_ROTATION = 1     # 1 = landscape (480x320), 3 = inverted landscape (480x320)
BIOS_POST_HOLD_MS = 3500    # pause on AwardBIOS screen before warm restart


def _rgb(r, g, b):
    return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)


# Pass 1 (Cold Boot): Classic AwardBIOS VGA Blue Palette
AWARD_BLUE = _rgb(0, 56, 200)       # bright AwardBIOS VGA blue
AWARD_WHITE = 0xFFFF                # crisp white text & box lines
AWARD_CYAN = _rgb(135, 240, 255)    # right-pane Item Help / sub-labels
AWARD_YEL = _rgb(255, 235, 85)      # AwardBIOS footer / key highlights
AWARD_SEL_BG = _rgb(185, 20, 20)    # signature red selection highlight bar

# Pass 2 (Soft Reboot): Pure Black Background + Green Text + Tiered Tags
BOOT_BG = 0x0000                    # pure black background for soft/normal boot
C_TEXT = _rgb(78, 255, 90)          # crisp phosphor green for all log text
C_DIM = _rgb(130, 140, 150)         # bracket color
C_CORE = _rgb(255, 65, 65)          # [RED]    -> core services
C_SAFE = _rgb(255, 220, 40)         # [YELLOW] -> safe / auth / security services
C_SEC = _rgb(80, 195, 255)          # [BLUE]   -> secondary / auxiliary services

SAFE_MODE_PIN = 0                   # GPIO0. Not an LCD pin.
SAFE_MODE_CHECK_ON_RESET = False    # Set True only if you explicitly want GPIO0 checked after reset()
SAFE_MODE_HOLD_SAMPLES = 25         # Require sustained LOW samples (debounce against strap noise)
LCD_PINS = {8, 15, 11, 10, 9, 4, 18, 17, 14, 2, 1, 12, 41}   # owned by the LCD driver
if SAFE_MODE_PIN in LCD_PINS:
    raise RuntimeError("boot.py: SAFE_MODE_PIN collides with an LCD pin")

DEFAULTS = {
    "BOOT_MODE": "NORMAL",
    "LOGGER_STATUS": "ENABLED",
    "LOG_REPL": "ENABLED",
    "SHOW_UI": True,
    "BOOT_CMD": "",
    "LOG_SHOW_STATUS": 0,
    "WIFI_AUTOCONNECT": True,
    "OPT_LEVEL": 0,
    "MODE": "PERFORMANCE",
    "KERNEL_PATH": None,
}

# Keys never printed on screen during BIOS/boot (hides core kernel paths/secrets)
_HIDDEN_CFG_KEYS = {"KERNEL_PATH", "PASSWORD", "SECRET", "TOKEN"}

# ================================================================ STATE
lcd = None                 # lcd module, imported in boot()
gfx = Graphics             # Graphics class from Graphics.py
S = None                   # Services module
zeno = None
log = None
cfg = {}
pm_power = None
um = None

live_boot_logs = []        # (tag, tag_color, msg, msg_color)
_pending = []              # (level, src, msg) made before the logger existed
_results = {}
_scr = {"y": 6, "bg": BOOT_BG}
_policy = {"screen": BOOT_CONSOLE}
_ready = False             # True once lcd.init() has run
_early = {}
_t_boot = time.ticks_ms()


# ================================================================ CONSOLE WRITER
_font = None


def _font_bits():
    global _font
    if _font is None:
        import framebuf
        tmp = bytearray(8)
        fb = framebuf.FrameBuffer(tmp, 8, 8, framebuf.MONO_HLSB)
        out = bytearray(95 * 8)
        for i in range(95):
            fb.fill(0)
            fb.text(chr(32 + i), 0, 0, 1)
            out[i * 8:i * 8 + 8] = tmp
        _font = bytes(out)
    return _font


def _text(x, y, s, fg, bg=None):
    if bg is None:
        bg = _scr["bg"]
    g = _font_bits()
    for ch in s:
        o = ord(ch)
        i = o - 32 if 32 <= o < 127 else 31
        lcd.blit_mono(x, y, 8, 8, g[i * 8:i * 8 + 8], fg, bg, 1)
        x += 8


def _text_centered(y, s, fg, bg):
    x = max(0, (lcd.width() - len(s) * 8) // 2)
    _text(x, y, s, fg, bg)


def _draw_console_line(tag, tag_color, msg, msg_color=C_TEXT):
    """Render '[TAG   ] green message' on the active console background."""
    bg = _scr["bg"]
    w, h = lcd.width(), lcd.height()
    line_h = 11
    if _scr["y"] + line_h > h - 6:
        lcd.fill(bg)
        _scr["y"] = 6

    x = 6
    if tag:
        _text(x, _scr["y"], "[", C_DIM, bg)
        x += 8
        _text(x, _scr["y"], tag, tag_color, bg)
        x += len(tag) * 8
        _text(x, _scr["y"], "] ", C_DIM, bg)
        x += 16

    cols = max(8, (w - x - 6) // 8)
    _text(x, _scr["y"], msg[:cols], msg_color, bg)
    _scr["y"] += line_h

    rest = msg[cols:]
    while rest:
        if _scr["y"] + line_h > h - 6:
            lcd.fill(bg)
            _scr["y"] = 6
        wrap_cols = max(8, (w - 22) // 8)
        _text(14, _scr["y"], rest[:wrap_cols], msg_color, bg)
        _scr["y"] += line_h
        rest = rest[wrap_cols:]


def _emit(tag, tag_color, msg, msg_color=C_TEXT):
    live_boot_logs.append((tag, tag_color, msg, msg_color))
    if DEBUG_REPL:
        print("[{}] {}".format(tag, msg) if tag else msg)
    if not (_ready and _policy["screen"]):
        return
    try:
        _draw_console_line(tag, tag_color, msg, msg_color)
    except Exception as e:
        print("[CONSOLE ERR]", repr(e))
        return
    if BOOT_LINE_DELAY_MS:
        time.sleep_ms(BOOT_LINE_DELAY_MS)


def _replay():
    """Redraw recent boot lines after display rotation is applied."""
    lcd.fill(_scr["bg"])
    _scr["y"] = 6
    max_lines = max(1, (lcd.height() - 12) // 11)
    for tag, tag_color, msg, msg_color in live_boot_logs[-max_lines:]:
        _draw_console_line(tag, tag_color, msg, msg_color)


def _show_exc(e):
    try:
        import io
        buf = io.StringIO()
        sys.print_exception(e, buf)
        lines = buf.getvalue().strip().split("\n")
    except Exception:
        lines = [repr(e)]
    for ln in lines[-6:]:
        _emit("TRACE ", C_CORE, ln, C_TEXT)


def _tag_color_for(subsys):
    """RED = core services, YELLOW = safe/auth services, BLUE = secondary services."""
    s = subsys.strip().upper()
    if s in ("KERNEL", "DISP", "SYS", "GFX", "CONFIG", "BOOT", "FAILED", "PANIC", "TRACE"):
        return C_CORE
    if s in ("ZENO", "ZFS", "AUTH", "LOGIN", "SAFE", "WARN"):
        return C_SAFE
    return C_SEC


def _klog(subsys, msg, tier_color=None):
    """Print '[SUBSYS] verbose message' with tiered tag color and green text."""
    tag = "{:<6s}".format(subsys.upper()[:6])
    t_col = tier_color if tier_color is not None else _tag_color_for(subsys)
    _emit(tag, t_col, msg, C_TEXT)
    level = "error" if subsys.upper() in ("FAILED", "PANIC") else (
        "warning" if subsys.upper() == "WARN" else "debug"
    )
    _to_logger(level, subsys.upper(), msg)


def _ok(msg, ms=None, tier_color=C_SEC):
    """Print '[  OK  ] message' with green text."""
    suffix = " ({} ms)".format(ms) if ms is not None else ""
    _emit("  OK  ", tier_color, msg + suffix, C_TEXT)
    _to_logger("debug", "BOOT", msg + suffix)


def _warn(msg):
    _emit(" WARN ", C_SAFE, msg, C_TEXT)
    _to_logger("warning", "BOOT", msg)


def _fail(msg):
    _emit("FAILED", C_CORE, msg, C_TEXT)
    _to_logger("error", "BOOT", msg)


def _halt(msg):
    _policy["screen"] = True
    _fail("BOOT HALTED: " + msg)


# ================================================================ LOGGER BUFFER
def _to_logger(level, src, msg):
    if log is None:
        if len(_pending) < 120:
            _pending.append((level, src, msg))
        return
    try:
        getattr(log, level)(msg, source=src)
    except Exception:
        pass


def _flush_pending():
    for level, src, msg in _pending:
        _to_logger(level, src, msg)
    del _pending[:]


# ================================================================ STAGES
def _stage(label, fn, key=None, tier_color=C_CORE):
    """Run one boot step, printing start, verbose internal logs, and [  OK  ] / [FAILED]."""
    _klog("BOOT", "starting stage '{}'...".format(label), tier_color=tier_color)
    t0 = time.ticks_ms()
    ok = False
    try:
        fn()
        ok = True
        _ok("Started " + label, time.ticks_diff(time.ticks_ms(), t0), tier_color=tier_color)
    except Exception as e:
        _fail("Failed {}: {}: {}".format(label, type(e).__name__, e))
        _show_exc(e)
    _results[key or label] = ok
    return ok


def _cfg(key):
    if key in cfg:
        return cfg[key]
    return DEFAULTS.get(key)


def _truthy(v):
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on", "enabled")
    return bool(v)


def _safe_mode():
    # Never auto-enter safe mode on machine.reset() / HARD_RESET unless explicitly enabled.
    rc = machine.reset_cause()
    if rc == getattr(machine, "HARD_RESET", -1) and not SAFE_MODE_CHECK_ON_RESET:
        return False
    if rc == getattr(machine, "SOFT_RESET", -1):
        return False
    try:
        pin = Pin(SAFE_MODE_PIN, Pin.IN, Pin.PULL_UP)
        low_count = 0
        for _ in range(SAFE_MODE_HOLD_SAMPLES):
            if pin.value() == 0:
                low_count += 1
            time.sleep_ms(2)
        return low_count == SAFE_MODE_HOLD_SAMPLES
    except Exception:
        return False


def _public_cfg_summary(c):
    """Format bootcfg keys while hiding core kernel paths and secrets."""
    items = []
    for k in sorted(c):
        if k.upper() in _HIDDEN_CFG_KEYS:
            continue
        items.append("{}={}".format(k, c[k]))
    return ", ".join(items)


def _early_cfg():
    global cfg
    try:
        import json
        with open("/LOGS/bootcfg.json") as f:
            cfg = json.loads(f.read())
        _early.update(cfg)
        _klog("CONFIG", "loaded /LOGS/bootcfg.json: {}".format(_public_cfg_summary(cfg)), C_CORE)
    except Exception as e:
        _warn("bootcfg missing ({}): using DEFAULTS".format(e))


def _reset_cause():
    try:
        rc = machine.reset_cause()
        for n in ("PWRON_RESET", "HARD_RESET", "WDT_RESET", "DEEPSLEEP_RESET", "SOFT_RESET"):
            if getattr(machine, n, None) == rc:
                return n
        return str(rc)
    except Exception:
        return "unknown"


# ---------------------------------------------------------------- STAGE FUNCTIONS (VERBOSE)
def st_graphics_import():
    global gfx
    _klog("GFX", "importing Graphics UI toolkit", C_CORE)
    import Graphics as _g
    gfx = _g
    _klog("GFX", "Graphics loaded: WIDTH={} HEIGHT={} mode='{}'".format(
        gfx.WIDTH, gfx.HEIGHT, gfx.get_mode()), C_CORE)


def st_zeno():
    global zeno
    _klog("ZENO", "importing zeno user profile", C_SAFE)
    import zeno as _z
    zeno = _z
    _klog("ZENO", "profile: user='{}' wifi_enabled={} rotation={}".format(
        getattr(zeno, "user", "?"),
        getattr(zeno, "wifi_enabled", True),
        getattr(zeno, "rotation", LANDSCAPE_ROTATION)), C_SAFE)


def st_display():
    rotation = getattr(zeno, "rotation", LANDSCAPE_ROTATION)
    _klog("DISP", "binding lcd object to Graphics (rot={})".format(rotation), C_CORE)
    gfx.bind_lcd(lcd)
    bound = gfx.get_lcd() is lcd
    _klog("DISP", "gfx.get_lcd() is lcd -> {}".format(bound), C_CORE)
    if not bound:
        raise RuntimeError("Graphics did not receive the lcd object")
    gfx.init_display(rotation, lcd_obj=lcd, hw_init=DISPLAY_REINIT)
    if zeno is not None:
        zeno.ui = lcd
        _klog("DISP", "zeno.ui bound to display driver", C_CORE)
    _replay()
    _klog("DISP", "framebuffer active: {}x{} mode='{}'".format(
        lcd.width(), lcd.height(), gfx.get_mode()), C_CORE)


def st_services():
    global S, cfg
    _klog("SYS", "importing core Services", C_CORE)
    import Services as _S
    S = _S
    cfg = dict(S.bootcfg.config)
    if _early and cfg != _early:
        _warn("bootcfg differs from early read (rebuilt by Services)")
    _klog("SYS", "Services loaded: {} config keys, heap free={} B, alloc={} B".format(
        len(cfg), gc.mem_free(), gc.mem_alloc()), C_CORE)


def _noop_write(self, text):
    return ("logging disabled", False)


def st_logger():
    global log
    status = str(_cfg("LOGGER_STATUS")).upper()
    _klog("LOG", "LOGGER_STATUS={} (buffered entries={})".format(status, len(_pending)), C_SEC)
    if status == "ENABLED":
        log = S.Logger(boot=True)
        _flush_pending()
        _klog("LOG", "flushed pending buffer to {}".format(log.log_file_user), C_SEC)
    else:
        S.Logger._write = _noop_write
        log = S.Logger(boot=False)
        del _pending[:]
        _warn("logger disabled by config: file writes suppressed")


def st_users():
    global um
    import zfs, json
    _klog("ZFS", "mounting ZFS filesystem", C_SAFE)
    try:
        zfs.mount()
        _klog("ZFS", "zfs.mount() succeeded", C_SAFE)
    except Exception as e:
        _klog("ZFS", "zfs.mount() note: {}".format(e), C_SAFE)

    um = S.usermanager()
    with S.SystemPrivilege(S._SYSTEM_TOKEN, "boot-users"):
        for p in ("OS", "OS/users"):
            if not zfs.exists(p):
                zfs.mkdir(p)
                _klog("ZFS", "created missing directory '{}'".format(p), C_SAFE)
        had_main = zfs.exists("OS/users/userinfo.json")
        info = um.__read__()
        _klog("AUTH", "userinfo.json {} (main user='{}')".format(
            "verified" if had_main else "recreated from profile", info["user"]), C_SAFE)
        d = "OS/users/" + info["user"]
        if not zfs.exists(d):
            zfs.mkdir(d)
            try:
                zfs.mkdir(d + "/home")
            except Exception:
                pass
            um.d.write(d + "/userinfo.json", json.dumps(
                {"user": info["user"], "password": info["password"], "root": False}))
            _klog("AUTH", "created home & userinfo for '{}'".format(info["user"]), C_SAFE)
        try:
            entries = zfs.listdir("OS/users")
            _klog("AUTH", "OS/users entries ({}): {}".format(len(entries), entries), C_SAFE)
        except Exception as e:
            _klog("AUTH", "OS/users listdir skipped: {}".format(e), C_SAFE)
    S.usermanager._session_root = False
    if zeno is not None:
        zeno.usr = um
    _klog("AUTH", "usermanager bound to zeno.usr (Super Mode=False)", C_SAFE)


def _expected_password():
    if um is not None:
        try:
            with S.SystemPrivilege(S._SYSTEM_TOKEN, "login"):
                pw = str(um.__password__())
            _klog("LOGIN", "credential source: usermanager", C_SAFE)
            return pw
        except Exception as e:
            _fail("usermanager password read error: {}".format(e))
    pw = getattr(zeno, "password", None)
    if pw is None:
        raise RuntimeError("no password source available")
    _warn("credential source: profile fallback")
    return str(pw)


def _mark_login():
    zeno.authorized = True
    zeno.boot_cap = None
    zeno.boot_time = time.time()
    if um is not None:
        zeno.usr = um
    S.usermanager._session_root = False
    _klog("LOGIN", "authorized=True boot_cap=None session_root=False", C_SAFE)


def st_tuning():
    global pm_power
    import micropython
    level = int(_cfg("OPT_LEVEL") or 0)
    micropython.opt_level(level)
    pm_power = S.PowerManagement(log)
    mode = str(_cfg("MODE")).upper()
    baseline = "high" if mode == "PERFORMANCE" else "normal"
    pm_power.baseline_set(baseline)
    _klog("POWER", "opt_level={} MODE={} baseline='{}' cpu={}MHz".format(
        level, mode, baseline, machine.freq() // 1_000_000), C_SEC)


def st_network():
    if not _truthy(_cfg("WIFI_AUTOCONNECT")):
        _klog("NET", "WIFI_AUTOCONNECT=False: skipping WLAN", C_SEC)
        return
    if not getattr(zeno, "wifi_enabled", True):
        _klog("NET", "zeno.wifi_enabled=False: skipping WLAN", C_SEC)
        return
    _klog("NET", "calling WifiManager(log).auto_connect()...", C_SEC)
    result = S.WifiManager(log).auto_connect()
    _klog("NET", "auto_connect() returned: {}".format(result), C_SEC)


def st_apps():
    """Boot-time app verification service: populates zeno.verified_apps and zeno.blocked_apps."""
    verified = {}
    blocked = {}
    pm_ok = False

    try:
        pm = S.PackageManager()
        pm_ok = True
        results = pm.verify_apps()
        for name, (ok, reason, info) in results.items():
            if ok:
                verified[name] = info
            else:
                blocked[name] = reason
                _warn("app '{}' blocked: {}".format(name, reason))
    except Exception as e:
        blocked["Apps"] = "package manager unavailable, run 'recover' ({})".format(e)
        _fail("PackageManager init failed: {}".format(e))

    if zeno is not None:
        zeno.verified_apps = verified
        zeno.blocked_apps = blocked
        zeno.pm_available = pm_ok
        zeno.apps_checked_at = time.time()

    _klog("APPS", "verified={} blocked={} pm_available={}".format(
        len(verified), len(blocked), pm_ok), C_SEC)


def st_login():
    """Clear boot console and hand the display exclusively to the login UI."""
    user = getattr(zeno, "user", "?")
    expected_password = _expected_password()
    _klog("LOGIN", "launching login UI for user '{}' (elapsed {} ms)".format(
        user, time.ticks_diff(time.ticks_ms(), _t_boot)), C_SAFE)
    time.sleep_ms(200)
    _policy["screen"] = False       # Boot logs stop here permanently
    gfx.clear()

    try:
        gfx.draw_bmp("/SYSTEM32/RESOURCES/user.bmp", (gfx.WIDTH - 64) // 2, 25, 64, 64)
    except Exception:
        gfx.draw_text_centered(gfx.WIDTH // 2, 40, "Zeno OS", gfx.theme("text"), None, scale=2)

    gfx.draw_text_centered(gfx.WIDTH // 2, 95, "Enter Password", gfx.theme("text_muted"), None, scale=1)

    authenticated = False
    attempts = 0

    def on_ok(pwd):
        nonlocal authenticated, attempts
        if pwd == expected_password:
            authenticated = True
        else:
            attempts += 1
            gfx.UIToast(lcd, "Incorrect Password", duration=2, bg=gfx.ACCENT_RED).show()
            kb.clear_buffer()
            input_box.draw(force=True)

    kb = gfx.VitualKeyboard(height=135, ok_action=on_ok)
    box_w = min(280, gfx.WIDTH - 40)
    input_box = gfx.UIInputTextBox(lcd, (gfx.WIDTH - box_w) // 2, 115, box_w, 36, kb)
    input_box.draw(force=True)
    kb.render()

    while not authenticated:
        gfx.poll([input_box])
        kb.check_touch()
        input_box.draw()
        time.sleep_ms(15)

    gfx.clear()                     # Keep screen clean for desktop handoff
    _mark_login()


def st_kernel():
    path_k = _cfg("KERNEL_PATH") or getattr(zeno, "loc", None)
    if not path_k:
        raise RuntimeError("no kernel path configured")
    st = os.stat(path_k)
    _klog("KERNEL", "loading system image ({} bytes)".format(st[6]), C_CORE)
    with open(path_k) as f:
        src = f.read()
    gc.collect()
    _klog("KERNEL", "executing system image (free heap={} B)".format(gc.mem_free()), C_CORE)
    _policy["screen"] = False       # Ensure desktop owns the display cleanly
    try:
        code = compile(src, path_k, "exec")
        exec(code, {"__name__": "__main__", "__file__": path_k})
    except Exception as e:
        _policy["screen"] = True    # Re-enable console only on crash
        _scr["bg"] = BOOT_BG
        lcd.fill(BOOT_BG)
        _scr["y"] = 6
        _fail("SYSTEM PANIC: {}: {}".format(type(e).__name__, e))
        _show_exc(e)
        raise


# ================================================================ PASS 1: CLASSIC AWARDBIOS SETUP UTILITY
def _probe_real_hardware():
    """Read real hardware counters & interfaces directly—no mocked data."""
    gc.collect()
    free_b = gc.mem_free()
    alloc_b = gc.mem_alloc()
    tot_b = free_b + alloc_b

    cpu_mhz = machine.freq() // 1_000_000
    try:
        import esp32
        if hasattr(esp32, "mcu_temperature"):
            temp_str = "{} C".format(esp32.mcu_temperature())
        elif hasattr(esp32, "raw_temperature"):
            raw_f = esp32.raw_temperature()
            temp_str = "{:.1f} C".format((raw_f - 32.0) * 5.0 / 9.0)
        else:
            temp_str = "N/A"
    except Exception:
        temp_str = "Err"

    try:
        vfs = os.statvfs("/")
        bsize = vfs[0]
        tot_kb = (vfs[2] * bsize) // 1024
        free_kb = (vfs[3] * bsize) // 1024
        used_kb = tot_kb - free_kb
        flash_str = "{}K / {}K".format(free_kb, tot_kb)
        flash_used_str = "{} KB Used".format(used_kb)
    except Exception:
        flash_str = "N/A"
        flash_used_str = "N/A"

    try:
        import network
        wlan = network.WLAN(network.STA_IF)
        mac = "".join("{:02X}".format(b) for b in wlan.config("mac"))
        wifi_str = "Enabled" if wlan.active() else "Ready"
        wifi_mac = mac
    except Exception:
        wifi_str = "Disabled"
        wifi_mac = "N/A"

    try:
        import bluetooth
        ble = bluetooth.BLE()
        was_active = ble.active()
        ble.active(True)
        _, bmac = ble.config("mac")
        bmac_str = "".join("{:02X}".format(b) for b in bmac)
        if not was_active:
            ble.active(False)
        bt_str = "Ready"
        bt_mac = bmac_str
    except Exception:
        bt_str = "Disabled"
        bt_mac = "N/A"

    return {
        "cpu": "ESP32-S3",
        "freq": "{} MHz".format(cpu_mhz),
        "temp": temp_str,
        "gc_free": "{} KB ({} B)".format(free_b // 1024, free_b),
        "gc_tot": "{} KB".format(tot_b // 1024),
        "flash": flash_str,
        "flash_used": flash_used_str,
        "panel": "{}x{} ILI9488".format(lcd.width(), lcd.height()),
        "wifi": wifi_str,
        "wifi_mac": wifi_mac,
        "bt": bt_str,
        "bt_mac": bt_mac,
    }


def _read_sanitized_bootcfg():
    """Read bootcfg.json for BIOS display without exposing kernel paths."""
    try:
        import json
        with open("/LOGS/bootcfg.json") as f:
            raw = json.loads(f.read())
    except Exception:
        raw = {}
    return {
        "BOOT_MODE": str(raw.get("BOOT_MODE", DEFAULTS["BOOT_MODE"])),
        "PERF_MODE": str(raw.get("MODE", DEFAULTS["MODE"])),
        "SHOW_UI": str(raw.get("SHOW_UI", DEFAULTS["SHOW_UI"])),
        "WIFI_AUTO": str(raw.get("WIFI_AUTOCONNECT", DEFAULTS["WIFI_AUTOCONNECT"])),
        "LOGGER": str(raw.get("LOGGER_STATUS", DEFAULTS["LOGGER_STATUS"])),
        "OPT_LEVEL": str(raw.get("OPT_LEVEL", DEFAULTS["OPT_LEVEL"])),
    }


def _award_box(x, y, w, h, double_top=False):
    """Draw classic AwardBIOS single/double-line white box with ASCII/pixel borders."""
    lcd.rect(x, y, w, h, AWARD_WHITE)
    if double_top:
        lcd.fill_rect(x + 2, y + 2, w - 4, 1, AWARD_WHITE)


def _award_item(y, label, val, selected=False):
    """Render an AwardBIOS left-pane entry: 'Label          [Value]'."""
    _text(14, y, "{:<18s}".format(label[:18]), AWARD_WHITE, AWARD_BLUE)
    bracket_val = "[{}]".format(val)
    if selected:
        _text(14 + 18 * 8, y, "[", AWARD_WHITE, AWARD_BLUE)
        _text(14 + 19 * 8, y, val, AWARD_WHITE, AWARD_SEL_BG)
        _text(14 + (19 + len(val)) * 8, y, "]", AWARD_WHITE, AWARD_BLUE)
    else:
        _text(14 + 18 * 8, y, bracket_val, AWARD_WHITE, AWARD_BLUE)


def _cold_boot_bios_post():
    """On PWRON_RESET: render classic AwardBIOS CMOS Setup Utility screen in VGA blue
    with white box framing, real hardware telemetry, and sanitized bootcfg,
    then bind Graphics and trigger KeyboardInterrupt + soft_reset into Pass 2."""
    rtc = machine.RTC()
    if machine.reset_cause() == machine.PWRON_RESET and rtc.memory() != b"cold_post_done":
        rtc.memory(b"cold_post_done")
        w, h = lcd.width(), lcd.height()

        lcd.fill(AWARD_BLUE)

        _text_centered(4, "CMOS Setup Utility - Zeno BIOS (C) 2026 Embedded", AWARD_WHITE, AWARD_BLUE)
        _text_centered(15, "Standard Hardware & POST Features", AWARD_WHITE, AWARD_BLUE)

        box_x, box_y = 6, 27
        box_w, box_h = w - 12, h - 52
        split_x = 304
        _award_box(box_x, box_y, box_w, box_h, double_top=True)
        lcd.fill_rect(split_x, box_y + 2, 1, box_h - 3, AWARD_WHITE)

        right_w = (box_x + box_w) - split_x - 2
        _text(split_x + max(4, (right_w - 9 * 8) // 2), box_y + 8, "Item Help", AWARD_WHITE, AWARD_BLUE)
        lcd.fill_rect(split_x + 1, box_y + 22, right_w, 1, AWARD_WHITE)

        info = _probe_real_hardware()
        bcfg = _read_sanitized_bootcfg()

        y = box_y + 8
        _award_item(y, "Processor Type", info["cpu"]); y += 15
        _award_item(y, "CPU Clock Speed", info["freq"]); y += 15
        _award_item(y, "Silicon Thermal", info["temp"]); y += 15
        _award_item(y, "GC Heap Free", info["gc_free"]); y += 15
        _award_item(y, "GC Heap Total", info["gc_tot"]); y += 15
        _award_item(y, "Flash VFS Left", info["flash"]); y += 15
        _award_item(y, "Flash Allocated", info["flash_used"]); y += 15
        _award_item(y, "Display Bus", info["panel"]); y += 15
        _award_item(y, "Wi-Fi Radio", info["wifi"]); y += 15
        _award_item(y, "Bluetooth LE", info["bt"]); y += 15
        _award_item(y, "POST Recovery", "Warm Boot", selected=True)

        ry = box_y + 28
        _text(split_x + 8, ry, "Boot Config   >", AWARD_CYAN, AWARD_BLUE); ry += 16
        for k in ("BOOT_MODE", "PERF_MODE", "SHOW_UI", "WIFI_AUTO", "LOGGER", "OPT_LEVEL"):
            _text(split_x + 8, ry, "{:<9s}:{}".format(k[:9], bcfg[k][:8]), AWARD_WHITE, AWARD_BLUE)
            ry += 14
        ry += 6
        _text(split_x + 8, ry, "MAC:" + info["wifi_mac"], AWARD_CYAN, AWARD_BLUE); ry += 13
        _text(split_x + 8, ry, "BLE:" + info["bt_mac"], AWARD_CYAN, AWARD_BLUE)

        pop_w, pop_h = 264, 52
        pop_x, pop_y = 112, box_y + box_h - pop_h - 4
        lcd.fill_rect(pop_x, pop_y, pop_w, pop_h, AWARD_BLUE)
        _award_box(pop_x, pop_y, pop_w, pop_h, double_top=True)
        _text(pop_x + 10, pop_y + 7, "Cold Power-On Stabilizer", AWARD_WHITE, AWARD_BLUE)
        lcd.fill_rect(pop_x + 1, pop_y + 19, pop_w - 2, 1, AWARD_WHITE)
        _text(pop_x + 10, pop_y + 25, "Panel Init ... [  OK  ]", AWARD_WHITE, AWARD_BLUE)
        _text(pop_x + 10, pop_y + 37, "Warm Reset ... [ACTIVE]", AWARD_YEL, AWARD_BLUE)

        fy = box_y + box_h + 4
        _text(10, fy, "PWRON:Cold Init   GPIO0:Safe Mode", AWARD_WHITE, AWARD_BLUE)
        _text(10, fy + 11, "ESC:Skip   AUTO:Warm Boot Zeno OS", AWARD_YEL, AWARD_BLUE)

        if DEBUG_REPL:
            print("[AWARD BIOS POST]", info, "| CFG:", bcfg)

        time.sleep_ms(BIOS_POST_HOLD_MS)

        try:
            gfx.bind_lcd(lcd)
            gfx.init_display(LANDSCAPE_ROTATION, lcd_obj=lcd, hw_init=False)
        except Exception as e:
            if DEBUG_REPL:
                print("[BIOS POST BIND ERR]", repr(e))

        try:
            raise KeyboardInterrupt("AwardBIOS POST complete -> warm boot")
        except KeyboardInterrupt:
            time.sleep_ms(80)
            machine.soft_reset()
    elif rtc.memory() == b"cold_post_done":
        rtc.memory(b"")


# ================================================================ SAFE-MODE INPUT
def _check_gpio0_safe_mode(duration_ms=1000, interval_ms=10):
    """Sample GPIO0 only when explicitly enabled on non-reset() boots."""
    if not SAFE_MODE_CHECK_ON_RESET:
        return False
    if machine.reset_cause() == getattr(machine, "HARD_RESET", -1):
        return False
    pin = Pin(SAFE_MODE_PIN, Pin.IN, Pin.PULL_UP)
    start = time.ticks_ms()
    low_streak = 0
    while time.ticks_diff(time.ticks_ms(), start) < duration_ms:
        if pin.value() == 0:
            low_streak += 1
            if low_streak >= 10:
                return True
        else:
            low_streak = 0
        time.sleep_ms(interval_ms)
    return False


# ================================================================ BOOT
def boot():
    global lcd, _ready
    import lcd as _lcd
    lcd = _lcd
    lcd.init()

    _cold_boot_bios_post()

    if _check_gpio0_safe_mode(1000, 10):
        print("[SAFE] GPIO0 triggered: launching Zeno calibration")
        try:
            import zeno_calibrate
            zeno_calibrate.run()
        except Exception as e:
            print("[SAFE] Calibration error:", repr(e))
        return

    # Pass 2 (SOFT_RESET): Pure black console + green text + [RED]/[YELLOW]/[BLUE] tags
    _ready = True
    _scr["bg"] = BOOT_BG
    lcd.fill(BOOT_BG)
    _scr["y"] = 6

    _klog("KERNEL", "Zeno OS booting on ESP32-S3 (reset_cause={})".format(_reset_cause()), C_CORE)
    _klog("DISP", "ILI9488 parallel bus ready ({}x{})".format(lcd.width(), lcd.height()), C_CORE)

    if not _stage("Graphics Subsystem", st_graphics_import, "graphics", C_CORE):
        _halt("Graphics import failed")
        return

    _early_cfg()
    mode = str(_cfg("BOOT_MODE")).upper()
    safe = _safe_mode() or mode in ("SAFE", "REPL")
    ui = _truthy(_cfg("SHOW_UI")) and not safe
    _klog("SAFE" if safe else "BOOT", "mode={} safe={} ui={} gpio0={}".format(
        mode, safe, ui, Pin(SAFE_MODE_PIN, Pin.IN, Pin.PULL_UP).value()),
        C_SAFE if safe else C_CORE)

    if not _stage("Zeno User Profile", st_zeno, "profile", C_SAFE):
        _halt("zeno profile failed")
        return

    if ui:
        if not _stage("Display Framebuffer", st_display, "display", C_CORE):
            _halt("display init failed")
            return

    if safe:
        _halt("SAFE MODE ({}): stopped before services".format(mode))
        return

    if not _stage("Core System Services", st_services, "services", C_CORE):
        _halt("services failed")
        return

    _stage("System Journal Logger", st_logger, "logger", C_SEC)

    if not _stage("ZFS & User Manager", st_users, "users", C_SAFE):
        _halt("users failed")
        return

    _stage("Power & CPU Governor", st_tuning, "tuning", C_SEC)
    _stage("Network Manager", st_network, "network", C_SEC)
    _stage("App Integrity Service", st_apps, "apps", C_SEC)

    _klog("BOOT", "pre-login summary: " + " ".join(
        "{}={}".format(k, "ok" if v else "FAIL") for k, v in _results.items()), C_CORE)

    if ui:
        if not _stage("Graphical Login", st_login, "login", C_SAFE):
            _halt("login failed")
            return
    else:
        _warn("SHOW_UI=False: headless boot, login skipped")

    _klog("BOOT", "startup sequence finished in {} ms (heap={} B)".format(
        time.ticks_diff(time.ticks_ms(), _t_boot), gc.mem_free()), C_CORE)

    if not _stage("Zeno OS Kernel", st_kernel, "kernel", C_CORE):
        _halt("kernel failed")
        return

    if log:
        log.boot_complete()
    gc.collect()


boot()
