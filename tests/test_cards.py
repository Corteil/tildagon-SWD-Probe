"""Which SD card things are saved to, and the buttons, with the real inputs.py: python3 tests/test_cards.py"""
import os
import shutil
import sys
import tempfile
import types

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp()
NOW, HANDLERS, SET, MOUNTS = [0], [], {}, []


def mod(name, **kw):
    m = sys.modules[name] = types.ModuleType(name)
    m.__dict__.update(kw)
    return m


class Button:
    def __init__(self, name, group="System", parent=None):
        self.name, self.group, self.parent = name, group, parent

    def __contains__(self, o):
        return o is self or self.parent is not None and o in self.parent

    def find_parent_in_group(self, g):
        return self if self.group == g else self.parent.find_parent_in_group(g) if self.parent else None


class App:
    def __init__(self):
        self.overlays = []

    def draw_overlays(self, ctx):
        pass

    def minimise(self):
        self.away = True


class Ctx:
    LEFT = CENTER = MIDDLE = 0

    def __init__(self):
        self.said = []

    def text_width(self, s):
        return len(s) * self.font_size * 0.46

    def text(self, s):
        self.said.append(s)
        return self

    def __getattr__(self, name):
        return lambda *a: self


class Uart:
    def __init__(self, *a, **k):
        self.data, self.open = b"", True

    def read(self):
        d, self.data = self.data, b""
        return d

    def deinit(self):
        self.open = False


import builtins  # noqa: E402
import time  # noqa: E402
builtins.ptr32 = int
time.ticks_ms = lambda: NOW[0]
time.ticks_diff, time.ticks_add = lambda a, b: a - b, lambda a, b: a + b
time.sleep_ms = lambda n: NOW.__setitem__(0, NOW[0] + n)
T = {n: Button(n) for n in ("CONFIRM", "CANCEL", "UP", "DOWN", "LEFT", "RIGHT")}
Down, Up = type("Down", (), {}), type("Up", (), {})
mod("micropython", viper=lambda f: f, native=lambda f: f)
mod("machine", Pin=object, UART=Uart)
mod("vfs", mount=lambda: [(None, "/")] + [(None, p) for p in MOUNTS])
mod("settings", get=lambda k, d=None: SET.get(k, d), set=SET.__setitem__, save=lambda: None)
mod("app", App=App)
mod("app_components")
mod("app_components.dialog", TextDialog=object)
mod("app_components.tokens", clear_background=lambda c: None, small_font_size=18.2, label_font_size=26)
mod("events")
mod("events.input", ButtonDownEvent=Down, ButtonUpEvent=Up, BUTTON_TYPES=T)
mod("system")
mod("system.eventbus", eventbus=types.SimpleNamespace(on=lambda k, f, a: HANDLERS.append((k, f))))
mod("system.hexpansion")
mod("system.hexpansion.config", HexpansionConfig=lambda port: types.SimpleNamespace(pin=[0, 1, 2, 3], ls_pin=[]))
mod("swdapp").__path__ = [os.path.dirname(HERE)]
from swdapp import cards, filepicker, flash_avr, sdcards, tiles   # noqa: E402
from swdapp.app import SWDApp   # noqa: E402

LABELS = {"/sdcard_5": "", "/sdcard_6_1": "PHOTOS", "/sdcard_6_2": "WORK"}
sdcards.label.device = lambda path, apps: path
sdcards.label.read = lambda dev: LABELS[dev]
real = lambda p: TMP + p if p.startswith(("/sdcard", "/serial")) else p   # noqa: E731
fake_os = types.SimpleNamespace(**{n: getattr(os, n) for n in dir(os) if not n.startswith("__")})
fake_os.mkdir, fake_os.listdir = lambda p: os.mkdir(real(p)), lambda p: os.listdir(real(p))
sys.modules["os"] = fake_os
tiles.open = lambda p, m="r": open(real(p), m)
for p in LABELS:
    os.mkdir(TMP + p)

app = SWDApp()
app.link.leds = types.SimpleNamespace(pulse=lambda n: None, service=lambda: None, off=lambda: None)
app.link.open = lambda: None
down = {}


def send(kind, name):
    for k, f in HANDLERS:
        if k is kind:
            f(types.SimpleNamespace(button=Button(name, "Badge", T[name])))


def run(ms):
    """Frames of 50 ms, with the badge repeating what is held every 200 ms."""
    for _ in range(ms // 50):
        NOW[0] += 50
        for n in down:
            if NOW[0] - down[n] > 200:
                down[n] = NOW[0]
                send(Down, n)
        app.update(50)


def press(name, ms=100):
    down[name] = NOW[0]
    send(Down, name)
    run(ms)
    del down[name]
    send(Up, name)
    run(100)


def shown():
    c = Ctx()
    app.draw(c)
    return " | ".join(c.said)


def files():
    return sorted(os.path.relpath(os.path.join(d, f), TMP) for d, _, fs in os.walk(TMP) for f in fs)


run(1000)
press("CONFIRM", 1500)                              # held: opens the tile, and does nothing in it
assert app.active.key == "connect" and not app._toast, app._toast
press("CANCEL")
for _ in range(5):
    press("RIGHT")
assert app.tiles[app.index].key == "serial"
press("RIGHT", 1200)                                # 1 + (500, 700, 900, 1100 ms)
assert app.index == (5 + 5) % 7, app.index
app.index = 5
press("CONFIRM"), press("CONFIRM")
term = app.active
assert term.term
term.uart.data = b"one\n"
run(100)

# no card, then one: nothing to ask
press("RIGHT")
assert files() == ["serial/serial_snap_001.txt"], files()
MOUNTS[:] = ["/sdcard_5"]
press("RIGHT")
assert "sdcard_5/serial/serial_snap_001.txt" in files() and "Card 5/serial" in app._toast, app._toast

# more than one: asks, and what arrives meanwhile is kept
MOUNTS[:] = list(LABELS)
press("RIGHT")
assert "Save to which card?" in shown() and "None chosen yet" in shown() and "PHOTOS (6_1)" in shown() and len(files()) == 2
term.uart.data = b"two\n"
run(100)
assert bytes(term.raw) == b"one\ntwo\n"
press("CANCEL")
assert term.term and app._toast == "Not saved" and len(files()) == 2 and not SET
press("RIGHT"), press("DOWN"), press("CONFIRM")
assert "sdcard_6_1/serial/serial_snap_001.txt" in files(), files()
assert "PHOTOS (6_1)/serial" in app._toast and app._ask is None
press("RIGHT")
assert "sdcard_6_1/serial/serial_snap_002.txt" in files() and app._ask is None      # not asked twice

# the chosen one was taken out: asks again, before recording too
MOUNTS.remove("/sdcard_6_1")
was = files()
press("RIGHT", 900)
assert "Save to which card?" in shown() and term.logfile is None and files() == was
press("DOWN"), press("CONFIRM")
assert term.logfile is not None and "sdcard_6_2/serial/serial_001.txt" in files() and len(files()) == len(was) + 1
term.uart.data = b"three\n"
run(100)
press("RIGHT", 3000)                                # one long press stops it, once, and saves no snapshot
assert term.logfile is None and len(files()) == len(was) + 1
with open(TMP + "/sdcard_6_2/serial/serial_001.txt") as f:
    assert f.read() == "three\n"

# backups: a new one only on the chosen card, or the badge; old ones are found on every card
tail = "/firmware/backups"
assert flash_avr.backup_folders(True) == ["/sdcard_6_2" + tail, os.path.dirname(HERE) + tail]
assert flash_avr.backup_folders()[:2] == ["/sdcard_6_2" + tail, "/sdcard_5" + tail]

# the settings: a line for the card, with more than one in
press("CANCEL"), press("CANCEL")
app.index = 6
press("CONFIRM")
assert "SWD max" in shown() and "Colours: Normal" in shown() and "Card:" not in shown()   # five lines at a time
press("UP")
assert "Card: WORK (6_2)" in shown() and "Colours: Normal" in shown(), shown()
press("CONFIRM")
assert "Save to which card?" in shown() and "In use: WORK (6_2)" in shown()
press("UP")
assert "In use: WORK (6_2)" in shown()                 # moving doesn't choose
press("CANCEL")
assert app._ask is None and app._toast != "Not saved" and "Card: WORK (6_2)" in shown()
press("CONFIRM"), press("UP"), press("CONFIRM")
assert "Card: Card 5" in shown(), shown()
MOUNTS[:] = ["/sdcard_5"]
run(100)
assert "Card:" not in shown() and app.active.cur == 5          # its line has gone, and the bar isn't lost
press("UP"), press("UP"), press("RIGHT")
for app.active.cur in range(5):                              # its longest name fits, wherever the list is
    assert app.active.cur == 4 or "Colours: High contrast" in shown(), app.active.cur
app.active.cur = 3
assert "Colours: High contrast" in shown() and SET["app_colours"] == "contrast"
for t in app.tiles + [app.tile("files")]:                       # every page draws in every set
    for _ in range(3):
        press("RIGHT")
        was, app.active = app.active, t
        shown()
        app.active = was
SET["app_colours"] = "colourblind"                              # changed by another app meanwhile
NOW[0] += 5000
run(700)
assert "Colours: Colour blind" in shown()
app.active.cur = 0
press("DOWN")
assert app.active.cur == 1

# the file browser uses the names, and Dev Update gets the pins back
filepicker.os = types.SimpleNamespace(statvfs=lambda p: (0, 4096, 99999))
MOUNTS[:] = ["/sdcard_6_1"]
assert [e[0] for e in filepicker.FilePicker().entries] == ["flash", "PHOTOS (6_1)"]
app.index, app.active = 5, None
press("CONFIRM"), press("CONFIRM")
uart = term.uart
app.dev_stop()
assert not uart.open and term.uart is None
shutil.rmtree(TMP)
print("ok cards")
