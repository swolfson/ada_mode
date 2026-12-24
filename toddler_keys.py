#!/usr/bin/env python3
"""Toddler keyboard sandbox.

* Press a letter/number -> it appears huge in a random color.
* A running tab of everything typed shows small along the bottom.
* Spell an animal ("dog", "cat", "chicken", ...) -> ASCII art pops up.
* Anything else (enter, arrows, F-keys, mouse clicks) -> a random colored shape.
* Holding a key down counts as one press, and the picture changes at most once
  every MIN_CHANGE_MS; presses that come faster than that are ignored.

Parent exit: hold Ctrl+Shift+Alt and press Q.
Run with --kiosk when there is no window manager (bare X session).
The display is switched to 1080p while the app runs, because drawing is much
slower at higher resolutions. Run with --native to leave the resolution alone.
"""
import colorsys
import math
import os
import random
import re
import signal
import subprocess
import sys
import time
import tkinter as tk
import tkinter.font as tkfont

BG = "#101018"
FONT_FAMILY = "DejaVu Sans"
MONO_FAMILY = "DejaVu Sans Mono"
LETTER_SCALE = 0.60      # big letter size as a fraction of the screen's short side
POP_FRAMES = 4           # length of the "pop" animation
FRAME_MS = 16
TARGET_RES = (1920, 1080)  # larger displays are switched to this while running
MIN_CHANGE_MS = 50       # the picture never changes more often than this
DEBOUNCE_MS = 30         # a re-press this soon after release is auto-repeat or bounce
ANIMAL_SECONDS = 4.5     # how long an animal stays up before the last letter returns
TAB_MAX = 300            # how many characters of history to remember
BUFFER_MAX = 20          # how many recent letters to scan for animal words

MODIFIER_KEYS = {
    "Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R",
    "Super_L", "Super_R", "Meta_L", "Meta_R", "Caps_Lock", "Num_Lock",
    "ISO_Level3_Shift", "Mode_switch",
}

# Tk modifier-state bits
SHIFT, CONTROL, ALT = 0x1, 0x4, 0x8

# --------------------------------------------------------------------------
# Animals. To add one, add an entry here (and optionally aliases below).
# Art is monospace; keep lines under ~30 columns.
# --------------------------------------------------------------------------
ANIMALS = {
    "dog": r"""
   / \__
  (    @\___
  /         O
 /   (_____/
/_____/   U
""",
    "cat": r"""
  /\_/\
 ( o.o )
  > ^ <
 /|   |\
(_|   |_)
""",
    "chicken": r"""
    \\
    (o>
 \\_//)
  \_/_)
   _|_
""",
    "duck": r"""
    __
___( o)>
\ <_. )
 `---'
""",
    "mouse": r"""
    ,-.___,-.
    \_/_ _\_/
      )O_O(
     { (_) }
      `-^-'
""",
    "horse": r"""
        ,/|
       / o|
  _.--'   \__
,'   _.--.__ `.
(  ,'   )  `--'
 `-'   /
      /|
     / |
""",
    "bunny": r"""
  (\ /)
  ( . .)
 c(")(")
""",
    "cow": r"""
        ^__^
        (oo)\_______
        (__)\       )\/\
            ||----w |
            ||     ||
""",
    "pig": r"""
   _//| .-~~~-.
 _/oo  }       }-@
('')_  }       |
 `--'| { }--{  }
      //_/  //_/
""",
    "fish": r"""
      ,--.
 ><(((  o >
      `--'
""",
    "frog": r"""
  @..@
 (----)
( >__< )
^^ ~~ ^^
""",
    "owl": r"""
  ,___,
  {o,o}
  /)__)
  -"-"-
""",
    "bear": r"""
  (()___(()
  /  o o  \
 (    ^    )
  \  ===  /
   `-----'
""",
    "sheep": r"""
    .-"-.
 .-(     )-.
(   )   (   )
 `-(  o  )-'
   || ||
""",
    "lion": r"""
   .-'''-.
 .'  _ _  '.
/  ( o o )  \
|   \ ^ /   |
 \   `-'   /
  `.     .'
    `---'
""",
    "snake": r"""
    __
   /o \__
   \__    \__
      \__    \__
         \_____/
""",
    "bird": r"""
    ,-.
   (o >
   //\
   \\_/
    ``
""",
}

ALIASES = {
    "puppy": "dog",
    "kitty": "cat", "kitten": "cat",
    "hen": "chicken", "rooster": "chicken",
    "pony": "horse",
    "rabbit": "bunny",
}

# word typed -> art key
WORDS = {name: name for name in ANIMALS}
WORDS.update(ALIASES)


def find_animal(buf):
    """Longest known animal word that the typed letters currently end with."""
    best = None
    for word in WORDS:
        if buf.endswith(word) and (best is None or len(word) > len(best)):
            best = word
    return best


def random_color():
    h = random.random()
    s = random.uniform(0.65, 1.0)
    v = random.uniform(0.9, 1.0)
    r, g, b = colorsys.hsv_to_rgb(h, s, v)
    return f"#{int(r * 255):02x}{int(g * 255):02x}{int(b * 255):02x}"


def ease_out_back(t):
    """Overshoots slightly, then settles: gives the pop a bouncy feel."""
    c1, c3 = 1.70158, 2.70158
    return 1 + c3 * (t - 1) ** 3 + c1 * (t - 1) ** 2


def shape_points(kind, cx, cy, r):
    if kind == "triangle":
        return [(cx + r * math.cos(a), cy + r * math.sin(a))
                for a in (-math.pi / 2, math.pi / 6, 5 * math.pi / 6)]
    if kind == "star":
        pts = []
        for i in range(10):
            rad = r if i % 2 == 0 else r * 0.42
            a = -math.pi / 2 + i * math.pi / 5
            pts.append((cx + rad * math.cos(a), cy + rad * math.sin(a)))
        return pts
    # diamond
    return [(cx, cy - r), (cx + r * 0.7, cy), (cx, cy + r), (cx - r * 0.7, cy)]


# --------------------------------------------------------------------------
# Display resolution. Each function switches a single larger display down to
# TARGET_RES and returns a function that undoes it, or None if left alone.
# --------------------------------------------------------------------------
def is_larger(w, h):
    return w * h > TARGET_RES[0] * TARGET_RES[1]


def lower_resolution_gnome():
    from gi.repository import Gio, GLib
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)

    def call(method, args=None):
        name = "org.gnome.Mutter.DisplayConfig"
        return bus.call_sync(name, "/org/gnome/Mutter/DisplayConfig", name, method,
                             args, None, Gio.DBusCallFlags.NONE, 5000, None).unpack()

    _, monitors, logical, _ = call("GetCurrentState")
    if len(monitors) != 1 or len(logical) != 1:
        return None
    connector, modes = monitors[0][0][0], monitors[0][1]
    old_scale, transform = logical[0][2], logical[0][3]
    current = next(m for m in modes if m[6].get("is-current"))
    choices = [m for m in modes if (m[1], m[2]) == TARGET_RES]
    if not is_larger(current[1], current[2]) or not choices:
        return None

    def apply(mode_id, scale):
        serial = call("GetCurrentState")[0]
        # Method 1 = temporary: never written to the saved display settings.
        call("ApplyMonitorsConfig", GLib.Variant(
            "(uua(iiduba(ssa{sv}))a{sv})",
            (serial, 1, [(0, 0, scale, transform, True, [(connector, mode_id, {})])], {})))

    apply(max(choices, key=lambda m: m[3])[0], 1.0)
    return lambda: apply(current[0], old_scale)


def lower_resolution_xrandr():
    def xrandr(*args):
        return subprocess.run(["xrandr", *args], check=True, capture_output=True,
                              text=True, timeout=10).stdout

    out = xrandr()
    outputs = re.findall(r"^(\S+) connected", out, re.M)
    current = re.search(r"^\s+((\d+)x(\d+)\S*)\s.*?([\d.]+)\*", out, re.M)
    target = "%dx%d" % TARGET_RES
    if (len(outputs) != 1 or not current
            or not is_larger(int(current[2]), int(current[3]))
            or not re.search(rf"^\s+{target}\s", out, re.M)):
        return None
    xrandr("--output", outputs[0], "--mode", target)
    return lambda: xrandr("--output", outputs[0], "--mode", current[1], "--rate", current[4])


def lower_resolution(kiosk):
    """Best effort: on any problem the app just runs at the current resolution."""
    attempts = [] if kiosk else [lower_resolution_gnome]
    if kiosk or os.environ.get("XDG_SESSION_TYPE") == "x11":
        attempts.append(lower_resolution_xrandr)
    for attempt in attempts:
        try:
            restore = attempt()
        except Exception as err:
            print(f"Couldn't change the resolution: {err}", file=sys.stderr)
            continue
        if restore:
            time.sleep(1)    # let the X server catch up before Tk reads the size
            return restore
    return None


class App:
    def __init__(self, kiosk=False):
        self.kiosk = kiosk
        self.root = tk.Tk()
        self.root.title("Toddler Keys")
        self.root.configure(bg=BG, cursor="none")
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        if kiosk:
            # Bare X session with no window manager: fullscreen hints are ignored,
            # so cover the screen ourselves and park the pointer over the window
            # (with no WM, keyboard focus follows the pointer).
            self.root.overrideredirect(True)
            self.root.geometry(f"{sw}x{sh}+0+0")
            self.root.update_idletasks()
            self.root.event_generate("<Motion>", warp=True, x=sw // 2, y=sh // 2)
        else:
            self.root.attributes("-fullscreen", True)

        self.canvas = tk.Canvas(self.root, bg=BG, highlightthickness=0, cursor="none")
        self.canvas.pack(fill="both", expand=True)

        # The typed-letters row has its own canvas on top of the main one, so that
        # animating the big picture doesn't redraw every letter in the row.
        self.tab_canvas = tk.Canvas(self.root, bg=BG, highlightthickness=0, cursor="none")

        self.root.bind("<KeyPress>", self.on_key)
        self.root.bind("<KeyRelease>", self.on_key_release)
        self.root.bind("<FocusOut>", self.on_focus_out)
        self.canvas.bind("<Button>", self.on_click)
        self.tab_canvas.bind("<Button>", self.on_click)
        self.root.update_idletasks()
        self.root.focus_force()
        self.canvas.focus_set()

        self.tab = []            # [(char, color or None for spaces)]
        self.tab_dirty = False   # the row changed and needs redrawing
        self.tab_size = None     # screen size the row was last drawn for
        self.buffer = ""         # recent letters, for animal detection
        self.main = None         # what's drawn big in the middle
        self.last_letter = None  # to restore after an animal
        self.anim_id = None
        self.revert_id = None
        self._mono_cache = {}
        self.held = set()        # keycodes currently down
        self.released_at = {}    # keycode -> X timestamp (ms) of its last release
        self.last_change = None  # time.monotonic() of the last picture change

        self.render(1.0)
        self.root.after(500, self.ensure_covers_screen)

    def ensure_covers_screen(self):
        """Safety net. With no window manager the fullscreen hint is ignored and
        Tk shows a tiny default window; also covers the screen changing size
        after startup (e.g. the display switching to its 4K mode)."""
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        w, h = self.root.winfo_width(), self.root.winfo_height()
        if self.kiosk:
            too_small = (w, h) != (sw, sh)
        else:
            # Under a real window manager, fullscreen may only cover one monitor.
            too_small = w < sw * 0.4 or h < sh * 0.9
        if too_small:
            self.root.withdraw()
            self.root.overrideredirect(True)
            self.root.geometry(f"{sw}x{sh}+0+0")
            self.root.deiconify()
            self.root.update_idletasks()
            self.root.event_generate("<Motion>", warp=True, x=sw // 2, y=sh // 2)
            self.root.focus_force()
            self.render(1.0)
        self.root.after(2000, self.ensure_covers_screen)

    # ---- helpers -------------------------------------------------------
    def size(self):
        return self.canvas.winfo_width(), self.canvas.winfo_height()

    def cancel_timers(self):
        if self.anim_id is not None:
            self.root.after_cancel(self.anim_id)
            self.anim_id = None
        if self.revert_id is not None:
            self.root.after_cancel(self.revert_id)
            self.revert_id = None

    def animate(self, t=0):
        k = max(ease_out_back(min(t / POP_FRAMES, 1.0)), 0.01)
        self.render(k)
        if t < POP_FRAMES:
            self.anim_id = self.root.after(FRAME_MS, self.animate, t + 1)
        else:
            self.anim_id = None

    def mono_width(self, px):
        if px not in self._mono_cache:
            f = tkfont.Font(root=self.root, family=MONO_FAMILY, size=-px, weight="bold")
            self._mono_cache[px] = f.measure("M")
        return self._mono_cache[px]

    def is_new_press(self, e):
        """True for a real key press, False for auto-repeat or switch bounce.

        X reports a held key as rapid release/press pairs with (nearly) the same
        timestamp, or as presses with no release in between; handle both."""
        released = self.released_at.get(e.keycode)
        repeat = e.keycode in self.held or (
            released is not None and 0 <= e.time - released < DEBOUNCE_MS)
        self.held.add(e.keycode)
        return not repeat

    def try_change(self):
        """Claim the right to change the picture; False if it's too soon."""
        now = time.monotonic()
        if (self.last_change is not None
                and (now - self.last_change) * 1000 < MIN_CHANGE_MS):
            return False
        self.last_change = now
        return True

    # ---- drawing -------------------------------------------------------
    def render(self, k=1.0):
        c = self.canvas
        w, h = self.size()
        c.delete("all")
        # Full-screen background item: forces a complete repaint every frame,
        # which avoids stale pixels from glyphs that overhang Tk's redraw area.
        c.create_rectangle(0, 0, w, h, fill=BG, outline="")
        if self.tab_dirty or self.tab_size != (w, h):
            self.draw_tab(w, h)
        if not self.main:
            return
        kind = self.main[0]
        if kind == "letter":
            self.draw_letter(w, h, k)
        elif kind == "shape":
            self.draw_shape(w, h, k)
        elif kind == "animal":
            self.draw_animal(w, h, k)

    def draw_tab(self, w, h):
        self.tab_dirty = False
        self.tab_size = (w, h)
        if not self.tab:
            return
        c = self.tab_canvas
        px = max(int(min(w, h) * 0.055), 8)
        strip_h = int(px * 2)
        c.place(x=0, y=h - strip_h, width=w, height=strip_h)
        c.delete("all")
        cw = self.mono_width(px)
        max_chars = max(int(w * 0.94 // cw), 1)
        shown = self.tab[-max_chars:]
        x0 = (w - len(shown) * cw) / 2
        y = strip_h - px * 1.1
        for i, (ch, color) in enumerate(shown):
            if color is None:
                continue
            c.create_text(
                x0 + (i + 0.5) * cw, y, text=ch, fill=color,
                font=(MONO_FAMILY, -px, "bold"))

    def draw_letter(self, w, h, k):
        _, ch, color = self.main
        px = max(int(min(w, h) * LETTER_SCALE * k), 1)
        self.canvas.create_text(
            w // 2, int(h * 0.43), text=ch, fill=color,
            font=(FONT_FAMILY, -px, "bold"))

    def draw_shape(self, w, h, k):
        _, kind, color, cx, cy = self.main
        cx = w // 2 if cx is None else cx
        cy = int(h * 0.43) if cy is None else cy
        r = min(w, h) * 0.30 * k
        c = self.canvas
        if kind == "circle":
            c.create_oval(cx - r, cy - r, cx + r, cy + r, fill=color, outline="")
        elif kind == "square":
            c.create_rectangle(cx - r, cy - r, cx + r, cy + r, fill=color, outline="")
        else:
            pts = [v for p in shape_points(kind, cx, cy, r) for v in p]
            c.create_polygon(*pts, fill=color, outline="")

    def draw_animal(self, w, h, k):
        _, word, art, color = self.main
        lines = art.split("\n")
        n, cols = len(lines), max(len(line) for line in lines)
        px = min((h * 0.62) / (n * 1.2), (w * 0.90) / (cols * 0.61))
        px = max(int(px * k), 1)
        tpx = max(int(min(w, h) * 0.09 * k), 1)
        self.canvas.create_text(
            w // 2, int(h * 0.08), text=word.upper() + "!", fill=color,
            font=(FONT_FAMILY, -tpx, "bold"))
        self.canvas.create_text(
            w // 2, int(h * 0.47), text="\n".join(lines), fill=color,
            justify="left", font=(MONO_FAMILY, -px, "bold"))

    # ---- state changes -------------------------------------------------
    def show_letter(self, ch):
        color = random_color()
        self.tab.append((ch, color))
        self.tab_dirty = True
        self.main = ("letter", ch, color)
        self.last_letter = self.main
        return color

    def show_shape(self, cx=None, cy=None):
        kind = random.choice(["circle", "square", "triangle", "star", "diamond"])
        self.main = ("shape", kind, random_color(), cx, cy)

    def show_animal(self, word):
        art = ANIMALS[WORDS[word]].strip("\n")
        self.main = ("animal", word, art, random_color())
        self.revert_id = self.root.after(int(ANIMAL_SECONDS * 1000), self.end_animal)

    def end_animal(self):
        self.revert_id = None
        self.last_change = time.monotonic()
        self.main = self.last_letter
        self.render(1.0)

    # ---- events --------------------------------------------------------
    def on_key(self, e):
        # Parent escape hatch: Ctrl+Shift+Alt+Q
        if (e.keysym.lower() == "q"
                and e.state & CONTROL and e.state & SHIFT and e.state & ALT):
            self.root.destroy()
            return "break"

        if e.keysym in MODIFIER_KEYS:
            return "break"

        if not self.is_new_press(e) or not self.try_change():
            return "break"

        self.cancel_timers()
        ch = e.char

        if ch and ch.isprintable() and not ch.isspace():
            self.show_letter(ch.upper())
            if ch.isalpha():
                self.buffer = (self.buffer + ch.lower())[-BUFFER_MAX:]
                word = find_animal(self.buffer)
                if word:
                    self.buffer = ""
                    self.show_animal(word)
        else:
            if ch == " ":
                self.tab.append((" ", None))
                self.tab_dirty = True
            self.show_shape()

        del self.tab[:-TAB_MAX]
        self.animate()
        return "break"

    def on_key_release(self, e):
        self.held.discard(e.keycode)
        self.released_at[e.keycode] = e.time

    def on_focus_out(self, e):
        # Releases that happen while unfocused never reach us.
        self.held.clear()

    def on_click(self, e):
        if not self.try_change():
            return
        self.cancel_timers()
        # e.x/e.y are relative to whichever canvas was clicked
        self.show_shape(e.x + e.widget.winfo_x(), e.y + e.widget.winfo_y())
        self.animate()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    kiosk = "--kiosk" in sys.argv
    # Exit normally when killed, so the resolution still gets restored.
    for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(sig, lambda *_: sys.exit(1))
    restore = None if "--native" in sys.argv else lower_resolution(kiosk)
    try:
        App(kiosk).run()
    finally:
        if restore:
            restore()
