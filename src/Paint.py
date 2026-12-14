# Paint.py -- simple touch paint app for Zeno OS
# Uses the shared zeno.ui display and the current Graphics API.

import sys
import time
import zeno

if "/bin/Graphics" not in sys.path:
    sys.path.append("/bin/Graphics")

from Graphics import Graphics as gfx

# Graphics API aliases (LCD is the first argument to widget constructors)
color565 = gfx.color565
UIWindow = gfx.UIWindow
UIButton = gfx.UIButton
UICard   = gfx.UICard

APP_NAME = "Paint"

# zeno.ui is the shared LCD/display object initialized by Zeno OS.
ui = getattr(zeno, "ui", None)
if ui is None:
    import lcd as ui
    zeno.ui = ui

gfx.bind_lcd(ui)

# ------------------------------------------------------------------
# Palette and layout
# ------------------------------------------------------------------
_PAINT_BG      = color565(18, 22, 28)
_PAINT_TOOLBAR = color565(30, 34, 42)
_PAINT_CANVAS  = gfx.WHITE
_PAINT_BORDER  = color565(85, 92, 104)
_PAINT_ACCENT  = gfx.ACCENT_GREEN
_PAINT_TEXT    = gfx.WHITE

_PAINT_COLORS = [
    gfx.BLACK,
    gfx.WHITE,
    gfx.RED,
    gfx.GREEN,
    gfx.BLUE,
    gfx.YELLOW,
    gfx.ORANGE,
    gfx.BROWN,
    gfx.GRAY,
]

_PAINT_TASKBAR_H = 35
_PAINT_TOOLBAR_Y = _PAINT_TASKBAR_H + 4
_PAINT_TOOLBAR_H = 36
_PAINT_CANVAS_X  = 6
_PAINT_CANVAS_Y  = _PAINT_TOOLBAR_Y + _PAINT_TOOLBAR_H + 6
_PAINT_CANVAS_W  = max(1, gfx.WIDTH - 2 * _PAINT_CANVAS_X)
_PAINT_CANVAS_H  = max(1, gfx.HEIGHT - _PAINT_CANVAS_Y - 6)

_PAINT_COLOR_SIZE = 20
_PAINT_COLOR_GAP  = 4
_PAINT_PALETTE_X  = 8
_PAINT_PALETTE_Y  = _PAINT_TOOLBAR_Y + (_PAINT_TOOLBAR_H - _PAINT_COLOR_SIZE) // 2

_PAINT_CURRENT_COLOR = gfx.BLACK
_PAINT_ERASER_MODE   = False
_PAINT_LAST_POINT    = None

_PAINT_SCREEN        = None
_PAINT_TOOLBAR_CARD  = None
_PAINT_COLOR_BUTTONS = []
_PAINT_ERASER_BUTTON = None
_PAINT_CLEAR_BUTTON  = None


def _paint_clamp_canvas(x, y, pad=0):
    x0 = _PAINT_CANVAS_X + pad
    y0 = _PAINT_CANVAS_Y + pad
    x1 = _PAINT_CANVAS_X + _PAINT_CANVAS_W - 1 - pad
    y1 = _PAINT_CANVAS_Y + _PAINT_CANVAS_H - 1 - pad
    cx = x0 if x < x0 else (x1 if x > x1 else x)
    cy = y0 if y < y0 else (y1 if y > y1 else y)
    return cx, cy


def _paint_in_canvas(x, y):
    return (
        _PAINT_CANVAS_X <= x < _PAINT_CANVAS_X + _PAINT_CANVAS_W and
        _PAINT_CANVAS_Y <= y < _PAINT_CANVAS_Y + _PAINT_CANVAS_H
    )


def _paint_clear_canvas():
    gfx.fill_rect(
        _PAINT_CANVAS_X,
        _PAINT_CANVAS_Y,
        _PAINT_CANVAS_W,
        _PAINT_CANVAS_H,
        _PAINT_CANVAS,
    )
    gfx.draw_rect(
        _PAINT_CANVAS_X - 1,
        _PAINT_CANVAS_Y - 1,
        _PAINT_CANVAS_W + 2,
        _PAINT_CANVAS_H + 2,
        _PAINT_BORDER,
        fill=False,
    )


def _paint_redraw_toolbar():
    for button in _PAINT_COLOR_BUTTONS:
        if button.color == _PAINT_CURRENT_COLOR and not _PAINT_ERASER_MODE:
            button.border = gfx.WHITE
        else:
            button.border = _PAINT_BORDER
        button.draw()

    if _PAINT_ERASER_BUTTON is not None:
        _PAINT_ERASER_BUTTON.color = _PAINT_ACCENT if _PAINT_ERASER_MODE else gfx.LIGHT_GRAY
        _PAINT_ERASER_BUTTON.border = gfx.WHITE if _PAINT_ERASER_MODE else _PAINT_BORDER
        _PAINT_ERASER_BUTTON.draw()


def _paint_select_color(value):
    global _PAINT_CURRENT_COLOR, _PAINT_ERASER_MODE
    _PAINT_CURRENT_COLOR = value
    _PAINT_ERASER_MODE = False
    _paint_redraw_toolbar()


def _paint_select_eraser():
    global _PAINT_ERASER_MODE
    _PAINT_ERASER_MODE = not _PAINT_ERASER_MODE
    _paint_redraw_toolbar()


def _paint_get_touch_fixed():
    """Use Graphics' calibrated touch coordinates; offset remains adjustable."""
    point = gfx.get_touch()
    if point is None:
        return None

    touch_x_offset = 0
    x, y = point
    x = max(0, min(gfx.WIDTH - 1, x + touch_x_offset))
    y = max(0, min(gfx.HEIGHT - 1, y))
    return x, y


def _paint_dispatch_touch(point):
    """Dispatch one sampled touch point to widgets without reading touch twice."""
    handled = False
    widgets = list(_PAINT_SCREEN.widgets)
    if _PAINT_SCREEN.exit_btn is not None:
        widgets.append(_PAINT_SCREEN.exit_btn)

    for widget in reversed(widgets):
        if widget.visible and widget.handle_touch(point):
            handled = True
            if point is not None:
                break
    return handled


def _paint_cleanup():
    if _PAINT_SCREEN is not None:
        for w in _PAINT_SCREEN.widgets:
            try:
                w.destroy()
            except Exception:
                pass
        if _PAINT_SCREEN.exit_btn is not None:
            try:
                _PAINT_SCREEN.exit_btn.destroy()
            except Exception:
                pass
        _PAINT_SCREEN.close(animate=False)


def _paint_exit():
    _paint_cleanup()
    raise APP_EXIT


def _paint_run():
    global _PAINT_SCREEN, _PAINT_TOOLBAR_CARD
    global _PAINT_ERASER_BUTTON, _PAINT_CLEAR_BUTTON
    global _PAINT_COLOR_BUTTONS, _PAINT_LAST_POINT

    _PAINT_CURRENT_COLOR = gfx.BLACK
    _PAINT_ERASER_MODE = False
    _PAINT_LAST_POINT = None

    _PAINT_SCREEN = UIWindow(
        ui,
        title=APP_NAME,
        background=_PAINT_BG,
        on_exit=_paint_exit,
        taskbar_color=color565(43, 48, 58),
        title_color=_PAINT_TEXT,
        taskbar_height=_PAINT_TASKBAR_H,
        exit_button=True,
    )

    # Toolbar background card
    _PAINT_TOOLBAR_CARD = UICard(
        ui,
        0,
        _PAINT_TOOLBAR_Y,
        gfx.WIDTH,
        _PAINT_TOOLBAR_H,
        bg=_PAINT_TOOLBAR,
        border=_PAINT_TOOLBAR,
        radius=0,
    )
    _PAINT_SCREEN.add(_PAINT_TOOLBAR_CARD)

    # Color palette
    _PAINT_COLOR_BUTTONS = []
    x = _PAINT_PALETTE_X
    for value in _PAINT_COLORS:
        button = UIButton(
            ui,
            x,
            _PAINT_PALETTE_Y,
            _PAINT_COLOR_SIZE,
            _PAINT_COLOR_SIZE,
            "",
            action=lambda col=value: _paint_select_color(col),
            color=value,
            border=_PAINT_BORDER,
            radius=2,
        )
        _PAINT_COLOR_BUTTONS.append(button)
        _PAINT_SCREEN.add(button)
        x += _PAINT_COLOR_SIZE + _PAINT_COLOR_GAP

    # Eraser and clear controls
    controls_x = x + 5
    _PAINT_ERASER_BUTTON = UIButton(
        ui,
        controls_x,
        _PAINT_TOOLBAR_Y + 6,
        30,
        24,
        "E",
        action=_paint_select_eraser,
        color=gfx.LIGHT_GRAY,
        text_color=gfx.BLACK,
        border=_PAINT_BORDER,
        radius=3,
    )
    _PAINT_SCREEN.add(_PAINT_ERASER_BUTTON)

    _PAINT_CLEAR_BUTTON = UIButton(
        ui,
        controls_x + 36,
        _PAINT_TOOLBAR_Y + 6,
        42,
        24,
        "Clear",
        action=_paint_clear_canvas,
        color=color565(205, 75, 75),
        text_color=gfx.WHITE,
        border=_PAINT_BORDER,
        radius=3,
    )
    _PAINT_SCREEN.add(_PAINT_CLEAR_BUTTON)

    _PAINT_SCREEN.start(animate=False)
    _paint_redraw_toolbar()
    _paint_clear_canvas()

    while True:
        point = _paint_get_touch_fixed()
        handled = _paint_dispatch_touch(point)

        if point is None or handled:
            _PAINT_LAST_POINT = None
        else:
            x, y = point
            if _paint_in_canvas(x, y):
                draw_color = _PAINT_CANVAS if _PAINT_ERASER_MODE else _PAINT_CURRENT_COLOR
                line_width = 8 if _PAINT_ERASER_MODE else 2
                pad = line_width // 2
                cx, cy = _paint_clamp_canvas(x, y, pad=pad)
                if _PAINT_LAST_POINT is None:
                    gfx.fill_circle(cx, cy, max(1, pad), draw_color)
                else:
                    x0, y0 = _PAINT_LAST_POINT
                    gfx.draw_line(x0, y0, cx, cy, draw_color, line_width)
                _PAINT_LAST_POINT = (cx, cy)
            else:
                _PAINT_LAST_POINT = None

        time.sleep_ms(5)


_paint_run()
