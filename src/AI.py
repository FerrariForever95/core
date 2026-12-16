# ===========================================================================
# Zeno UI App: DigitAI Touchscreen Digit Recognizer (0-9)
# Uses zeno.ui, Graphics as gfx, and ESP32-S3 vector.matmul acceleration
# ===========================================================================

import array
import math
import struct
import sys
import time
import zeno

if "/bin/Graphics" not in sys.path:
    sys.path.append("/bin/Graphics")

from Graphics import Graphics as gfx
import vector

# Map required Graphics API attributes
color565 = gfx.color565
UIWindow = gfx.UIWindow
UIButton = gfx.UIButton
UIText   = gfx.UIText

# Use zeno.ui exclusively as the lcd object
lcd = getattr(zeno, "ui", None)
if lcd is None:
    import lcd as lcd
    zeno.ui = lcd

gfx.bind_lcd(lcd)

APP_NAME    = "DigitAI"
APP_AUTHOR  = "Phoenix"
APP_VERSION = "1.0-GUI"
MODEL_PATH  = "/mnist_mlp.bin"

# 16x16 1-bpp logo (2 bytes per row x 16 rows = 32 bytes):
# Crisp neural node + stylized "0/1" matrix mark
DIGIT_LOGO_W = 16
DIGIT_LOGO_H = 16
DIGIT_LOGO_BITS = bytes([
    0b00000111, 0b11100000,
    0b00011100, 0b00111000,
    0b00110000, 0b00001100,
    0b01100011, 0b11000110,
    0b01100110, 0b01100110,
    0b11001100, 0b00110011,
    0b11001100, 0b01110011,
    0b11001100, 0b00110011,
    0b11001100, 0b00110011,
    0b11001100, 0b00110011,
    0b01100110, 0b01100110,
    0b01100011, 0b11000110,
    0b00110000, 0b00001100,
    0b00011100, 0b00111000,
    0b00000111, 0b11100000,
    0b00000000, 0b00000000,
])

# Layout for 480x320 landscape (below 30px taskbar)
PAD_X = 12
PAD_Y = 38
PAD_W = 196
PAD_H = 196

GRID_N = 28
CELL_W = PAD_W / GRID_N
CELL_H = PAD_H / GRID_N

screen = None
_running = True


def _read_f32_array(f, count):
    raw = bytearray(count * 4)
    n_read = f.readinto(raw)
    if n_read is None:
        n_read = len(raw)
    actual = n_read // 4
    arr = array.array("f", (0.0 for _ in range(actual)))
    for i in range(actual):
        arr[i] = struct.unpack_from("<f", raw, i * 4)[0]
    return arr


def load_model(path=MODEL_PATH):
    with open(path, "rb") as f:
        hdr = f.read(16)
        if len(hdr) < 16:
            raise ValueError("Truncated model header")
        magic, in_dim, hid_dim, out_dim = struct.unpack("<4sIII", hdr)
        if magic != b"ZNN1":
            raise ValueError("Invalid model header")

        w1 = _read_f32_array(f, in_dim * hid_dim)
        b1 = _read_f32_array(f, hid_dim)
        w2 = _read_f32_array(f, hid_dim * out_dim)
        b2 = _read_f32_array(f, out_dim)

    return in_dim, hid_dim, out_dim, w1, b1, w2, b2


def run_inference(x_vec, model, h_buf, logits_buf):
    in_dim, hid_dim, out_dim, w1, b1, w2, b2 = model
    t0 = time.ticks_us()

    # Layer 1: (1 x in_dim) * (in_dim x hid_dim) -> (1 x hid_dim) + b1 + ReLU
    vector.matmul(x_vec, w1, h_buf, m=1, n=in_dim, k=hid_dim, shift=0)
    for i in range(hid_dim):
        v = h_buf[i] + b1[i]
        h_buf[i] = v if v > 0.0 else 0.0

    # Layer 2: (1 x hid_dim) * (hid_dim x out_dim) -> (1 x out_dim) + b2
    vector.matmul(h_buf, w2, logits_buf, m=1, n=hid_dim, k=out_dim, shift=0)
    for j in range(out_dim):
        logits_buf[j] += b2[j]

    elapsed_us = time.ticks_diff(time.ticks_us(), t0)

    m_val = max(logits_buf)
    exps = [math.exp(v - m_val) for v in logits_buf]
    total = sum(exps) or 1.0
    probs = [e / total for e in exps]

    best = 0
    for i in range(1, out_dim):
        if probs[i] > probs[best]:
            best = i

    return best, probs, elapsed_us


class DigitAIController:
    def __init__(self, model_path=MODEL_PATH):
        self.model = load_model(model_path)
        self.in_dim, self.hid_dim, self.out_dim, _, _, _, _ = self.model
        self.x_vec = array.array("f", (0.0 for _ in range(self.in_dim)))
        self.h_buf = array.array("f", (0.0 for _ in range(self.hid_dim)))
        self.logits_buf = array.array("f", (0.0 for _ in range(self.out_dim)))
        self.grid = [0.0] * (GRID_N * GRID_N)
        self.last_pt = None
        self.probs = [0.1] * 10
        self.pred = None
        self.infer_ms = 0.0
        self.status_msg = "Draw 0-9"

    def stamp_cell(self, gx, gy, val=1.0):
        if 0 <= gx < GRID_N and 0 <= gy < GRID_N:
            idx = gy * GRID_N + gx
            if val > self.grid[idx]:
                self.grid[idx] = min(1.0, val)
            neighbors = (
                (-1, 0, 0.55), (1, 0, 0.55),
                (0, -1, 0.55), (0, 1, 0.55),
                (-1, -1, 0.25), (1, -1, 0.25),
                (-1, 1, 0.25), (1, 1, 0.25),
            )
            for dx, dy, w_val in neighbors:
                nx = gx + dx
                ny = gy + dy
                if 0 <= nx < GRID_N and 0 <= ny < GRID_N:
                    nidx = ny * GRID_N + nx
                    cand = val * w_val
                    if cand > self.grid[nidx]:
                        self.grid[nidx] = min(1.0, cand)

    def paint_segment(self, x0, y0, x1, y1):
        steps = max(1, int(max(abs(x1 - x0), abs(y1 - y0)) / 3))
        for s in range(steps + 1):
            t = s / steps
            px = x0 + (x1 - x0) * t
            py = y0 + (y1 - y0) * t
            self.stamp_cell(int((px - PAD_X) / CELL_W), int((py - PAD_Y) / CELL_H), 1.0)

    def draw_pad(self):
        gfx.fill_rect(PAD_X, PAD_Y, PAD_W, PAD_H, gfx.BLACK)
        gfx.draw_rect(PAD_X - 1, PAD_Y - 1, PAD_W + 2, PAD_H + 2, gfx.theme("border"), fill=False)
        for gy in range(GRID_N):
            py = PAD_Y + int(gy * CELL_H)
            ph = max(1, int((gy + 1) * CELL_H) - int(gy * CELL_H))
            row_off = gy * GRID_N
            for gx in range(GRID_N):
                v = self.grid[row_off + gx]
                if v > 0.04:
                    px = PAD_X + int(gx * CELL_W)
                    pw = max(1, int((gx + 1) * CELL_W) - int(gx * CELL_W))
                    lum = int(v * 255)
                    gfx.fill_rect(px, py, pw, ph, color565(lum, lum, lum))

    def draw_logo_badge(self, x, y, w, h):
        surf = gfx.theme("surface")
        border = gfx.theme("border")
        gfx.fill_rect(x, y, w, h, surf)
        gfx.draw_rect(x, y, w, h, border, fill=False)
        # Accent diamond frame + 16x16 bitmap mark
        cx = x + 22
        cy = y + h // 2
        diamond = [(cx, cy - 14), (cx + 14, cy), (cx, cy + 14), (cx - 14, cy)]
        gfx.draw_polygon(diamond, gfx.ACCENT_BLUE, filled=False)
        gfx.draw_bitmap(
            cx - DIGIT_LOGO_W // 2,
            cy - DIGIT_LOGO_H // 2,
            DIGIT_LOGO_W,
            DIGIT_LOGO_H,
            DIGIT_LOGO_BITS,
            gfx.ACCENT_GREEN,
            surf,
            scale=1,
        )
        gfx.draw_text(x + 44, y + 8, "DigitAI Neural Engine", gfx.theme("text"), surf, gfx.FONT_8X8, 1)
        gfx.draw_text(x + 44, y + 20, self.status_msg, gfx.ACCENT_GREEN, surf, gfx.FONT_8X8, 1)

    def draw_scores(self):
        rx = PAD_X + PAD_W + 14
        ry = PAD_Y
        rw = max(120, gfx.WIDTH - rx - 12)
        rh = PAD_H

        surf = gfx.theme("surface")
        alt = gfx.theme("surface_alt")
        border = gfx.theme("border")
        txt = gfx.theme("text")
        muted = gfx.theme("text_muted")

        gfx.fill_rect(rx, ry, rw, rh, surf)
        gfx.draw_rect(rx, ry, rw, rh, border, fill=False)

        top_str = "Pred: {}".format(self.pred) if self.pred is not None else "Pred: ?"
        gfx.draw_text(rx + 8, ry + 6, top_str, gfx.ACCENT_GREEN, surf, gfx.FONT_8X8, 2)
        gfx.draw_text(rx + 8, ry + 26, "{:.1f} ms".format(self.infer_ms), muted, surf, gfx.FONT_8X8, 1)

        bar_x = rx + 24
        bar_w = max(34, rw - (bar_x - rx) - 42)
        top_y = ry + 42
        step_y = max(12, (rh - 48) // 10)

        for d in range(10):
            by = top_y + d * step_y
            p = self.probs[d] if d < len(self.probs) else 0.0
            is_top = (self.pred == d)
            gfx.draw_text(rx + 8, by, str(d), gfx.ACCENT_GREEN if is_top else txt, surf, gfx.FONT_8X8, 1)
            gfx.fill_rect(bar_x, by, bar_w, 8, alt)
            fw = int(bar_w * max(0.0, min(1.0, p)))
            if fw > 0:
                gfx.fill_rect(bar_x, by, fw, 8, gfx.ACCENT_BLUE if is_top else gfx.ACCENT_GREEN)
            gfx.draw_text(bar_x + bar_w + 4, by, "{}%".format(int(p * 100)), muted, surf, gfx.FONT_8X8, 1)

    def _fill_input(self):
        n_cells = GRID_N * GRID_N
        if self.in_dim == n_cells:
            for i in range(n_cells):
                self.x_vec[i] = self.grid[i]
        else:
            for i in range(self.in_dim):
                src_idx = min(n_cells - 1, int(i * n_cells / self.in_dim))
                self.x_vec[i] = self.grid[src_idx]

    def on_predict(self):
        self._fill_input()
        self.pred, self.probs, us = run_inference(
            self.x_vec, self.model, self.h_buf, self.logits_buf
        )
        self.infer_ms = us / 1000.0
        self.status_msg = "Match: {} ({}%)".format(self.pred, int(self.probs[self.pred] * 100))
        self.draw_logo_badge(PAD_X, gfx.HEIGHT - 78, PAD_W, 34)
        self.draw_scores()

    def on_clear(self):
        for i in range(len(self.grid)):
            self.grid[i] = 0.0
        self.last_pt = None
        self.pred = None
        self.probs = [0.1] * 10
        self.status_msg = "Draw 0-9"
        self.draw_pad()
        self.draw_logo_badge(PAD_X, gfx.HEIGHT - 78, PAD_W, 34)
        self.draw_scores()


def on_exit():
    global _running
    _running = False
    if screen is not None:
        for w in list(screen.widgets):
            try:
                w.destroy()
            except Exception:
                pass
        if screen.exit_btn is not None:
            try:
                screen.exit_btn.destroy()
            except Exception:
                pass
        screen.close(animate=False)
    if "APP_EXIT" in globals():
        raise APP_EXIT
    raise SystemExit(0)


def main():
    global screen, _running
    _running = True

    app = DigitAIController(MODEL_PATH)

    screen = UIWindow(
        lcd,
        title="DigitAI",
        on_exit=on_exit,
        taskbar_color=color565(45, 45, 48),
        title_color=color565(255, 255, 255),
        taskbar_height=30,
        exit_button=True,
    )

    btn_y = gfx.HEIGHT - 38
    btn_pred = UIButton(
        lcd, PAD_X, btn_y, 92, 32, "Predict",
        action=app.on_predict, color=gfx.ACCENT_BLUE
    )
    btn_clr = UIButton(
        lcd, PAD_X + 104, btn_y, 92, 32, "Clear",
        action=app.on_clear, color=gfx.ACCENT_RED
    )
    btn_exit = UIButton(
        lcd, gfx.WIDTH - 96, btn_y, 84, 32, "Exit",
        action=on_exit, color=gfx.theme("surface_alt"), text_color=gfx.theme("text")
    )

    screen.add(btn_pred)
    screen.add(btn_clr)
    screen.add(btn_exit)

    screen.start(animate=False)
    app.draw_pad()
    app.draw_logo_badge(PAD_X, gfx.HEIGHT - 78, PAD_W, 34)
    app.draw_scores()

    try:
        while _running:
            handled = screen.poll()
            pt = gfx.get_touch()
            if not handled and pt is not None:
                px, py = pt
                if PAD_X <= px < PAD_X + PAD_W and PAD_Y <= py < PAD_Y + PAD_H:
                    if app.last_pt is None:
                        app.stamp_cell(
                            int((px - PAD_X) / CELL_W),
                            int((py - PAD_Y) / CELL_H),
                            1.0,
                        )
                        app.last_pt = (px, py)
                    else:
                        app.paint_segment(app.last_pt[0], app.last_pt[1], px, py)
                        app.last_pt = (px, py)
                    app.draw_pad()
                else:
                    app.last_pt = None
            elif pt is None:
                app.last_pt = None
            time.sleep_ms(12)
    except Exception as e:
        if "APP_EXIT" in globals() and isinstance(e, APP_EXIT):
            return
        if isinstance(e, SystemExit):
            return
        print("[DigitAI] Error:", e)


main()
