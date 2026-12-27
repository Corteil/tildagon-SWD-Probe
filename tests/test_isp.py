"""PC test of the ISP link: python3 tests/test_isp.py

The real bit loop in isp_avr.py runs against a simulated ATtiny85 hung on simulated ESP32 GPIO
registers, then the Connect and Settings tiles and the Pin check are driven on top of it.
"""
import os
import subprocess
import sys
import tempfile
import time
import types

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
HS = (35, 36, 37, 38)          # slot 2
checks = 0


def check(ok, what):
    global checks
    checks += 1
    if not ok:
        raise AssertionError(what)


class Tiny:
    """An ATtiny85's serial programming side, wired to four GPIO numbers."""
    FACTORY = {(0x50, 0x00): 0xE2, (0x58, 0x08): 0xDF, (0x50, 0x08): 0xFF, (0x58, 0x00): 0xFF}

    def __init__(self, sck, mosi, reset, miso, sig=b"\x1e\x93\x0b", powered=True, deaf=0):
        self.sck, self.mosi, self.reset, self.miso = sck, mosi, reset, miso
        self.sig, self.powered, self.deaf = sig, powered, deaf
        self.last = {}
        self.fuses, self.dead_fuse = dict(self.FACTORY), False
        self.flash, self.eeprom = bytearray(b"\xff" * 8192), bytearray(b"\xff" * 512)
        self.buf, self.busy, self.writes, self.stuck = bytearray(b"\xff" * 64), 0, 0, None
        self.flip = None   # count of commands until one reply gets a wrong bit
        self.restart()

    def restart(self):
        self.programming, self.bits, self.rx, self.out = False, 0, [], 0

    def lines(self, lv):
        was, self.last = self.last, dict(lv)
        if not self.powered:
            return
        if lv[self.reset]:
            self.restart()
            return
        if not was.get(self.sck) and lv[self.sck]:          # rising: sample MOSI
            if self.bits == 0:
                self.rx.append(0)
            self.rx[-1] = self.rx[-1] << 1 | lv[self.mosi]
            self.bits += 1
        elif was.get(self.sck) and not lv[self.sck]:        # falling: next MISO bit
            if self.bits == 8:
                self.bits = 0
                self.out = self.reply()
                if len(self.rx) == 4:
                    if self.programming:
                        self.change(*self.rx)
                    self.rx = []
            else:
                self.out = self.out << 1 & 0xFF

    def change(self, a, b, c, d):
        if a == 0xF0:
            self.busy = max(0, self.busy - 1)
            return
        check(not self.busy or a != 0x4C, "wrote a page while busy")
        if a == 0xAC and b & 0xE0 == 0x80:
            self.flash[:], self.eeprom[:] = b"\xff" * 8192, b"\xff" * 512
            self.busy, self.writes = 3, self.writes + 1
        elif a == 0xAC and b != 0x53:
            check(b in (0xA0, 0xA8, 0xA4), "not a fuse: %02X" % b)
            check(b != 0xA8 or d & 0xE0 == 0xC0, "ISP locked out")
            if not self.dead_fuse:
                self.fuses[{0xA0: (0x50, 0), 0xA8: (0x58, 8), 0xA4: (0x50, 8)}[b]] = d
            self.busy, self.writes = 3, self.writes + 1
        elif a == 0xC0:
            self.eeprom[b << 8 | c] = d
            self.busy, self.writes = 3, self.writes + 1
        elif a in (0x40, 0x48):
            self.buf[(c & 31) * 2 + (a >> 3 & 1)] = d
        elif a == 0x4C:
            at = (b << 8 | c) * 2 & ~63
            for i in range(64):   # programming only clears bits
                self.flash[at + i] &= self.buf[i]
            if self.stuck is not None and at <= self.stuck < at + 64:
                self.flash[self.stuck] ^= 1
            self.buf[:] = b"\xff" * 64
            self.busy, self.writes = 3, self.writes + 1

    def reply(self):
        rx = self.rx
        if not self.programming:
            if rx[:2] == [0xAC, 0x53]:
                if self.deaf:
                    self.deaf -= 1
                    return 0
                self.programming = True
                return 0x53
            return 0
        if len(rx) == 3:
            if self.flip is not None:
                self.flip -= 1
                if self.flip == 0:
                    return 0x5A
            if rx[0] == 0xF0:
                return 1 if self.busy else 0
            if rx[0] in (0x20, 0x28):
                return self.flash[(rx[1] << 8 | rx[2]) * 2 + (rx[0] >> 3 & 1)]
            if rx[0] == 0xA0:
                return self.eeprom[rx[1] << 8 | rx[2]]
            if rx[0] == 0x30:
                return self.sig[rx[2] & 3]
            return self.fuses.get((rx[0], rx[1]), 0)
        return rx[-1]

    def miso_level(self):
        return self.out >> 7 & 1


class Gpio:
    """The bank 1 registers (GPIO 32 and up), pulled-up inputs, and the chip."""

    def __init__(self):
        self.out, self.oe, self.chip = {g: 0 for g in HS}, {g: 0 for g in HS}, None

    def levels(self):
        return {g: self.out[g] if self.oe[g] else 1 for g in HS}

    def changed(self):
        if self.chip:
            self.chip.lines(self.levels())

    def __setitem__(self, reg, mask):
        assert reg in (5, 6), reg
        for g in HS:
            if mask >> (g - 32) & 1:
                self.out[g] = 1 if reg == 5 else 0
        self.changed()

    def __getitem__(self, reg):
        assert reg == 16, reg
        lv = self.levels()
        c = self.chip
        if c and c.powered and not lv[c.reset] and not self.oe[c.miso]:
            lv[c.miso] = c.miso_level()
        return sum(v << (g - 32) for g, v in lv.items())


gpio = Gpio()


class Pin:
    IN, OUT = 0, 1
    DRIVE_0, DRIVE_2 = 0, 2

    def __init__(self, n):
        self.n, self.drive = n, 2

    def init(self, mode, value=None, drive=None):
        if drive is not None:
            self.drive = drive
        if value is not None:
            gpio.out[self.n] = value
        gpio.oe[self.n] = mode
        gpio.changed()

    def value(self, v=None):
        if v is None:
            return gpio.levels()[self.n]
        gpio.out[self.n] = v
        gpio.changed()


class LsPin:
    """v: 0 = lit, 1 = off, whichever mode the pin is in."""
    OUT, PWM = 1, 8

    def __init__(self):
        self.v = 1
        self.mode = None

    def init(self, mode):
        self.mode = mode

    def duty(self, d):
        check(d in (0, 13), "green at 5%% or off, not %d" % d)
        self.v = 0 if d else 1

    def value(self, v):
        check(self.mode == self.OUT, "value() needs a plain output")
        self.v = v


LS = [LsPin() for _ in range(5)]
PINS = [Pin(n) for n in HS]


class Ctx:
    """Takes any drawing call and keeps the text."""
    LEFT = CENTER = MIDDLE = 0

    def __init__(self):
        self.said = []

    def text_width(self, s):
        return len(s) * self.font_size * 0.6   # on the wide side of the badge font

    def text(self, s):
        self.said.append(s)
        return self

    def __getattr__(self, name):
        return lambda *a: self


class Buttons:
    def __init__(self, _app=None):
        self.q = []

    def pressed(self, b):
        if self.q and self.q[0] == b:
            self.q.pop(0)
            return True
        return False

    held = pressed

    def next(self, delta):
        pass

    def typed(self):
        return None

    def clear(self):
        self.q = []


def stubs():
    def mod(name, **kw):
        m = types.ModuleType(name)
        m.__dict__.update(kw)
        sys.modules[name] = m
        return m

    import builtins
    builtins.ptr32 = lambda x: gpio if x == 0x60004000 else x
    mod("micropython", viper=lambda f: f, native=lambda f: f)
    mod("machine", Pin=Pin)
    time.sleep_ms = time.sleep_us = lambda n: setattr(stubs, "t", stubs.t + n)
    stubs.t = 0
    time.ticks_ms = lambda: stubs.t
    time.ticks_add = lambda a, b: a + b
    time.ticks_diff = lambda a, b: a - b

    class App:
        def __init__(self):
            self.overlays = []

        def draw_overlays(self, ctx):
            pass
    mod("app", App=App)
    mod("app_components")
    mod("app_components.dialog", TextDialog=object)
    mod("app_components.tokens", clear_background=lambda c: None, small_font_size=13.5, label_font_size=19.0)
    mod("events")
    mod("events.input", ButtonDownEvent=object, ButtonUpEvent=object,
        BUTTON_TYPES={k: k for k in ("UP", "DOWN", "LEFT", "RIGHT", "CONFIRM", "CANCEL")})
    mod("system")
    mod("system.eventbus", eventbus=types.SimpleNamespace(on=lambda *a: None))
    mod("system.hexpansion")
    mod("system.hexpansion.config", _pin_mapping={2: {"hs": HS}},
        HexpansionConfig=lambda port: types.SimpleNamespace(pin=PINS, ls_pin=LS))
    pkg = mod("swdapp")
    pkg.__path__ = [REPO]


stubs()
from swdapp import flash_avr, ihex, isp_avr, pincheck   # noqa: E402
from swdapp.app import SWDApp                   # noqa: E402
from swdapp.targets import TARGETS              # noqa: E402


def released():
    return not any(gpio.oe.values()) and all(p.drive == 2 for p in PINS)


def raises(fn, text):
    try:
        fn()
    except Exception as e:
        check(text in str(e), "%r not in %r" % (text, str(e)))
        return
    check(False, "no error, wanted " + text)


# --- driver ---
gpio.chip = Tiny(*HS)
isp = isp_avr.ISP.from_port(2)
isp.enter()
check(isp.active and gpio.chip.programming, "programming mode")
check(isp.signature() == b"\x1e\x93\x0b", "signature")
check(isp.fuses() == (0xE2, 0xDF, 0xFF, 0xFF), "fuses in order low, high, extended, lock")
check(isp.cmd(0xFF, 0xFF, 0xFF, 0xFF) >= 0, "top bit set")
isp.leave()
check(released() and not gpio.chip.programming, "pins let go, chip running")
gpio.chip = Tiny(*HS, deaf=3)
isp.enter()
check(isp.active, "in step after retries")
isp.leave()
gpio.chip = Tiny(*HS, powered=False)
raises(isp.enter, "No reply")
check(released() and not isp.active, "pins let go after no reply")


# --- Pin check: each crossing is found and named, and is cured by that Lead setting ---
for k, (order, name) in enumerate(isp_avr.LEADS):
    gpio.chip = Tiny(*[HS[i] for i in order])
    first = list(pincheck.run(2, "isp"))[-1]
    check(first[0][1] is (k == 0) and name in first[0][0], first)
    check(first[1] == ("1E 93 0B  ATtiny85", True), first)
    check(released(), "pin check lets go")
gpio.chip = Tiny(*HS, powered=False)
check(list(pincheck.run(2, "isp"))[-1][0][1] is False, "pin check, no chip")


# --- the app ---
app = SWDApp()
app.buttons = Buttons()


def press(*keys):
    for k in keys:
        app.buttons.q.append(k)
        app.update(50)
        check(not app.buttons.q, "key not taken: " + k)


def shown():
    c = Ctx()
    app.draw(c)
    return " | ".join(c.said)


check([t.key for t in app.tiles] == ["connect", "flash", "files", "memory", "core", "serial", "settings"], "SWD tiles")
press("CONFIRM", "DOWN", "LEFT")
check(app.link.kind == "isp" and "ATtiny85" in shown(), shown())
check([t.key for t in app.tiles] == ["connect", "flash", "files", "backup", "memory", "fuses", "settings"], "ISP tiles")
gpio.chip = Tiny(*HS)
press("UP", "CONFIRM")
check("signature 1E 93 0B" in shown() and "L E2  H DF  E FF" in shown() and "ATtiny85 held" in shown(), shown())
check(gpio.chip.programming, "held after Connect")
app.update(50)
check(LS[0].v == 0 and LS[1].v == 1 and LS[2].v == 0, "green steady, blue off, white on traffic")
stubs.t += 5000
app.update(50)
check(LS[0].v == 0 and LS[2].v == 1, "green stays, white goes out")
press("CONFIRM")
check(app.link.state == "no link" and released() and LS[0].v == 1, "disconnect lets go, green off")
app.update(50)
press("CONFIRM")
app.update(50)
check(LS[2].v == 0, "white again on an identical reconnect")
press("CONFIRM")

press("CONFIRM", "DOWN", "LEFT")           # away from the ATtiny while it is held
check(app.link.kind == "swd" and released() and LS[0].v == 1, "changing target lets the chip go")
press("RIGHT", "UP")
gpio.chip = Tiny(*HS, sig=b"\x1e\x92\x06")
press("CONFIRM")
check("Not an ATtiny85" in app._toast and released() and app.link.target is None, app._toast)
gpio.chip = None
press("CONFIRM")
check("No reply" in app._toast and released() and LS[0].v == 1, app._toast)

press("CANCEL", "LEFT", "CONFIRM")
check("ISP safe" in shown() and "Lead normal" in shown() and "Rescue" not in shown(), shown())
press("RIGHT")
check(app.link.isp_delay_us == 1 and app.link.delay_us == 0, "ISP speed is its own")
press("DOWN", "DOWN", "RIGHT")
check(app.link.isp_lead == 1, "lead")
gpio.chip = Tiny(HS[1], HS[0], HS[2], HS[3])
app.link.connect()
check(app.link.state == "held", "connects through a crossed lead")
press("DOWN", "CONFIRM")                   # Pin check lets the link go first
for _ in range(6):
    app.update(50)
check("F/G crossed" in shown() and released() and app.link.isp is None, shown())
press("CANCEL", "DOWN", "CONFIRM")
check("OK to cycle power" in shown(), shown())
app.link.choice = -1
app.active.enter(app)
check("SWD max" in shown() and "Rescue DP" in shown(), shown())
press("DOWN", "DOWN", "CONFIRM")
check("OK to confirm rescue" in shown(), shown())
check([t.name for t in TARGETS if t.kind == "isp"] == ["ATtiny85"], "targets")

# --- hex files, against objcopy ---
tmp = tempfile.TemporaryDirectory()


def objcopy(src, dst, i, o):
    subprocess.run(["objcopy", "-I", i, "-O", o, src, dst], check=True)
    return open(dst, "rb").read()


FW = os.path.join(os.path.dirname(REPO), "tildagon-space-unicorn-hexpansion")
hexes = [os.path.join(d, n) for d in (FW, FW + "/firmware-old") if os.path.isdir(d)
         for n in sorted(os.listdir(d)) if n.endswith(".hex")]
for h in hexes:
    want = objcopy(h, tmp.name + "/a.bin", "ihex", "binary")
    image, lo, hi = ihex.read(h, 8192)
    check(bytes(image[lo:hi]) == want, h)
    ihex.write(tmp.name + "/b.hex", image)
    check(ihex.read(tmp.name + "/b.hex", 8192)[0] == image, "round trip")
    back = objcopy(tmp.name + "/b.hex", tmp.name + "/b.bin", "ihex", "binary")
    check(back == bytes(image).rstrip(b"\xff"), "objcopy reads ours")
print("%d firmware hex files compared with objcopy" % len(hexes))


def hexfile(text):
    with open(tmp.name + "/x.hex", "w") as f:
        f.write(text)
    return tmp.name + "/x.hex"


END = ":00000001FF\n"
raises(lambda: ihex.read(hexfile(":0100000055AA\n"), 64), "cut short")
raises(lambda: ihex.read(hexfile(":0100000055AB\n" + END), 64), "Damaged")
raises(lambda: ihex.read(hexfile("hello\n" + END), 64), "Not a hex")
raises(lambda: ihex.read(hexfile(":01004000556A\n" + END), 64), "Too big")
raises(lambda: ihex.read(hexfile(END), 64), "empty")
check(ihex.read(hexfile(":020000040000FA\n:0100000055AA\n" + END), 64)[0][0] == 0x55, "linear address record")

# --- back up and memory tiles ---
import random                                   # noqa: E402
folder = tmp.name + "/card/firmware/backups"
flash_avr.backup_folders = lambda save=False: [folder]
t85 = [t for t in TARGETS if t.name == "ATtiny85"][0]
rnd = random.Random(1)
gpio.chip = chip = Tiny(*HS)
chip.flash[:] = bytes(rnd.randrange(256) for _ in range(8192))
chip.eeprom[:] = bytes(rnd.randrange(256) for _ in range(512))
chip.flash[100:120] = b"SpaceUnicorn fw 3.0\0"
chip.flash[1] = 0xC0       # starts with a jump, as firmware does
app.active = None
app.index = 0
app.link.isp_lead, app.link.choice = 0, TARGETS.index(t85)
app.link.connect()
avr = flash_avr.AVR(app.link)
check(avr.read_flash(0x1F80, 128) == bytes(chip.flash[0x1F80:]), "flash top page")
check(avr.read_eeprom(0x1F0, 16) == bytes(chip.eeprom[0x1F0:]), "EEPROM second half")

t85.flash_size = 1024      # the simulated wires are slow: a short flash for the rest
real_localtime = time.localtime
time.localtime = lambda: (2026, 12, 17, 21, 5, 30, 3, 351, 0)


def run_backup():
    press("CONFIRM")
    for _ in range(60):
        if app.active.gen is None:
            return
        shown()
        app.update(50)
    check(False, "backup never ended")


press("RIGHT", "RIGHT", "RIGHT", "CONFIRM")
run_backup()
check("Backed up" in shown() and "SpaceUnicorn fw 3.0" in shown(), shown())
stem = folder + "/ATtiny85_20261217-210530"
check(ihex.read(stem + "_flash.hex", 1024)[0] == chip.flash[:1024], "flash file")
check(ihex.read(stem + "_eeprom.hex", 512)[0] == chip.eeprom, "EEPROM file")
check("extended FF" in open(stem + "_fuses.txt").read(), "fuses file")
run_backup()
check(len(os.listdir(folder)) == 6 and os.path.exists(stem + "_2_flash.hex"), "a second backup replaces nothing")
press("CONFIRM")
for _ in range(5):
    app.update(50)
press("CANCEL")
check(len(os.listdir(folder)) == 6 and app.active.gen is None, "a cancelled backup leaves nothing")

# cards that fail: one that drops a new folder silently, one that drops the end of every file
other = tmp.name + "/badge/backups"
real_mkdir, real_write = os.mkdir, ihex.write
os.mkdir = lambda p: None if "/dead" in p else real_mkdir(p)
flash_avr.backup_folders = lambda save=False: [tmp.name + "/dead/backups", other]
run_backup()
check("Backed up" in shown() and len(os.listdir(other)) == 3, "saved in the second folder")
os.mkdir = real_mkdir


def short_write(path, image):
    real_write(path, image)
    if "/card/" in path:
        os.truncate(path, 500)


ihex.write = short_write
flash_avr.backup_folders = lambda save=False: [folder, other]
run_backup()
check(len(os.listdir(folder)) == 6 and len(os.listdir(other)) == 6, "a file cut short is removed, next folder used")
flash_avr.backup_folders = lambda save=False: [folder]
run_backup()
check("Can't save" in app._toast and app.link.state == "held" and len(os.listdir(folder)) == 6, app._toast)
ihex.write = real_write
chip.flip = 1500           # one wrong byte in the second read of the flash
run_backup()
check("Two reads differ" in app._toast and len(os.listdir(folder)) == 6, app._toast)
chip.flip = None
app.link.connect()
press("CONFIRM")
chip.powered = False       # the lead comes off
for _ in range(3):
    app.update(50)
check("Lost the chip" in app._toast and app.link.state == "no link" and released(), app._toast)
press("CONFIRM")
check("Not connected" in app._toast, app._toast)
time.localtime = real_localtime

chip.powered = True
app.link.connect()
press("CANCEL", "RIGHT", "CONFIRM")
row = " ".join("%02X" % x for x in chip.flash[:8])
check("F 0000  " + row in shown(), shown())
press("UP")
check("E 01F8  " + " ".join("%02X" % x for x in chip.eeprom[-8:]) in shown() and "F 0000  " + row in shown(), shown())
app.active._set_addr("810010")
check("E 0010  " in shown(), shown())
app.active._set_addr("3ff")
check("F 03F8  " in shown() and "E 0000  " in shown(), shown())
app.active._set_addr("5000")
check("No memory at 5000" in app._toast, app._toast)

# --- flashing ---
new = bytearray(b"\xff" * 1024)
new[:500] = bytes(rnd.randrange(256) for _ in range(500))
new[640:700] = bytes(rnd.randrange(256) for _ in range(60))   # a blank page between
new[1] = 0xC0
new[200:220] = b"SpaceUnicorn fw 9.9\0"
ihex.write(tmp.name + "/new.hex", new)
old, old_ee = bytes(chip.flash[:1024]), bytes(chip.eeprom)
flash_avr.firmware_folder = lambda: tmp.name
press("CANCEL", "LEFT", "LEFT", "LEFT", "CONFIRM")
check(app.active.key == "flash" and "no file chosen" in shown(), shown())
press("CONFIRM")
check(app.active.key == "files" and "b.hex" in shown() and tmp.name in shown(), shown())
while "new.hex" not in app.active.picker.current()[0]:
    press("DOWN")
press("CONFIRM")
check("560 bytes" not in shown() and "700 bytes to flash" in shown() and "fw 9.9" in shown()
      and "Suits ATtiny85" in shown(), shown())
press("CONFIRM")
check(app.active.key == "flash" and app.active.kinds == ("isp",) and app.selected.endswith("new.hex"), shown())


def flash(stop_at=None):
    """Press Start and run to the end; returns the LEDs seen lit, by stage."""
    app.active.cur = 1
    press("CONFIRM")
    seen = {}
    for _ in range(200):
        if app.active.gen is None:
            return seen
        if app.active.stage == stop_at:
            press("CANCEL")
            return seen
        shown()
        app.update(50)
        seen.setdefault(app.active.stage, set()).add(tuple(p.v for p in LS[:2]))
    check(False, "flash never ended")


was = chip.writes
flash(stop_at=0)
check("unchanged" in app._toast and app.active.gen is None and chip.writes == was, "stopped in the backup")
n = len(os.listdir(folder))
seen = flash()
check(app.active.result == (True, "Verified, chip running"), app.active.result)
check(bytes(chip.flash[:1024]) == bytes(new) and set(chip.flash[1024:]) == {0xFF}, "flashed")
check(chip.writes - was == 1 + 8 + 1, "one erase, only pages with something in them: %d" % (chip.writes - was))
check(released() and not chip.programming and app.link.state == "no link", "chip let go")
made = sorted(set(os.listdir(folder)))
check(len(made) == n + 3, "backed up first")
last = folder + "/" + [x for x in made if x.endswith("_flash.hex")][-1]
check(ihex.read(last, 1024)[0] == old and ihex.read(last.replace("_flash", "_eeprom"), 512)[0] == old_ee, "with what was there")
check(seen[0] == {(0, 1)} and (0, 0) in seen[2] and seen[3] == {(0, 1)}, "blue only while writing: %r" % seen)
blinks, v = 0, 1
for _ in range(60):
    stubs.t += 40
    app.update(40)
    blinks += v == 1 and LS[0].v == 0
    check(LS[1].v == 1 and LS[2].v == 1, "only green in the done pattern")
    v = LS[0].v
check(blinks >= 2 and LS[0].v == 1, "green blinks, then dark")
press("CONFIRM")
app.active.cur = 1
press("CONFIRM")
check("Not connected" in app._toast, app._toast)

app.link.connect()
chip.stuck = 130                       # a bad cell: verify must catch it and say where
flash()
check(app.active.result == (False, "Verify failed at 0082") and app.link.state == "held", app.active.result)
lit = set()
for _ in range(30):
    stubs.t += 45
    app.update(45)
    lit.add(tuple(p.v for p in LS[:3]))
check((0, 0, 0) in lit and (1, 1, 1) in lit, "all blink")
stubs.t += 3000
app.update(50)
check(LS[0].v == 0 and LS[1].v == 1, "green again: still held")
chip.stuck = None
press("CONFIRM")
check(flash() and app.active.result[0], "retry without reconnecting")

app.link.connect()
press("CONFIRM")
app.active.cur = 1
press("CONFIRM")
while app.active.stage < 2:
    app.update(50)
press("CANCEL")
check("wait" in app._toast and app.active.gen is not None, "no stopping half way")
chip.powered = False                   # the lead comes off while writing
for _ in range(60):
    if app.active.gen is None:
        break
    app.update(50)
check(app.active.result[0] is False and app.link.state == "no link" and released(), app.active.result)
check(LS[1].v in (0, 1) and app.link.leds.held == [0, 0, 0], "blue and green let go")
chip.powered = True
app.link.connect()

was = chip.writes
bad_folder = tmp.name + "/dead2/backups"
os.mkdir = lambda p: None
flash_avr.backup_folders = lambda save=False: [bad_folder]
press("CONFIRM")
flash()
check(app.active.result[0] is False and chip.writes == was, "no backup, no erase")
os.mkdir = real_mkdir
press("CONFIRM")
for name, data, why in (("ee.bin", b"\xc5\x07" + bytes(60), "Not AVR"), ("big.bin", b"\x00\xc0" * 600, "Too big"),
                        ("none.bin", b"", "empty")):
    with open(tmp.name + "/" + name, "wb") as fh:
        fh.write(data)
    app.selected = tmp.name + "/" + name
    app.active.cur = 1
    press("CONFIRM")
    check(why in app._toast and app.active.gen is None and chip.writes == was, app._toast)

# --- restore ---
app.selected = None
press("CANCEL", "RIGHT", "RIGHT", "CONFIRM", "DOWN")
check(app.active.key == "backup" and "Restore" in shown(), shown())
flash_avr.backup_folders = lambda save=False: [tmp.name + "/nowhere"]
press("CONFIRM")
check("No backups" in app._toast, app._toast)
flash_avr.backup_folders = lambda save=False: [tmp.name + "/nowhere", folder]
press("CONFIRM")
check(app.active.key == "files" and app.active.picker.path == folder, shown())
rows = app.active.picker.entries
check([r[1] for r in rows] == sorted([r[1] for r in rows], key=lambda p: p[:-10], reverse=True), rows)   # newest first
check([r for r in rows if r[1] == last][0][0].startswith("fw 3.0  "), rows)   # named by firmware
check(not [r for r in rows if "_eeprom" in r[1] or "_fuses" in r[1]], rows)
from swdapp import filepicker   # noqa: E402
check(filepicker.backup_label("ATtiny85_20261217-215747_flash.hex", {"firmware": "SpaceUnicorn fw 2.2"})
      == "fw 2.2  17 Dec 21:57:47", "label")
check(filepicker.backup_label("ATtiny85_undated_2_flash.hex", {}) == "unknown  undated 2", "undated label")
check(filepicker.backup_label("ATtiny85_20261217-215747_2_flash.hex", {"firmware": "x"})
      == "x  17 Dec 21:57:47 #2", "second backup in a second")
while app.active.picker.current()[1] != last:
    press("DOWN")
check("fuses E2 DF FF" in shown() and "fw 3.0  " in shown(), shown())
press("CONFIRM")
check("+ settings" in shown() and "fw 3.0" in shown() and "Suits" in shown(), shown())
press("CONFIRM")
check(app.active.key == "flash" and "puts its settings back" in shown(), shown())
check(bytes(chip.flash[:1024]) != old and set(chip.eeprom) == {0xFF}, "different before")
flash()
check(app.active.result == (True, "Verified, chip running"), app.active.result)
check(bytes(chip.flash[:1024]) == old and bytes(chip.eeprom) == old_ee, "flash and settings back")
real = open(last.replace("_flash", "_eeprom")).read()
with open(last.replace("_flash", "_eeprom"), "w") as fh:
    fh.write(real[:300])
app.link.connect()
was = chip.writes
press("CONFIRM")
app.active.cur = 1
press("CONFIRM")
check(app.active.gen is None and chip.writes == was and "hex file" in app._toast.lower(), app._toast)

# --- fuses ---
for low, high, ext, ok in ((0xE2, 0xDF, 0xFF, 1), (0xE2, 0xDD, 0xFE, 1), (0xE2, 0x5F, 0xFF, 0), (0xE2, 0x9F, 0xFF, 0),
                           (0xE2, 0xFF, 0xFF, 0), (0xE0, 0xDF, 0xFF, 0), (0xFF, 0xDF, 0xFF, 0)):
    check(flash_avr.fuses_safe(low, high, ext) == bool(ok), "%02X %02X %02X" % (low, high, ext))
    if not ok:
        raises(lambda: flash_avr.AVR(app.link).write_fuses(low, high, ext), "Refused")
check(chip.writes == was and all(flash_avr.fuses_safe(*p[1:]) for p in flash_avr.PRESETS), "presets safe")
app.index, app.active = 5, None
press("CONFIRM")
check(app.active.key == "fuses" and "brown-out off" in shown() and "clock 8 MHz" in shown(), shown())
press("CONFIRM", "DOWN", "CONFIRM")
check("Already" in app._toast and chip.writes == was, app._toast)
press("DOWN", "CONFIRM")
check("brown-out 2.7 V" in shown() and "OK to change" in shown(), shown())
press("CONFIRM")
check("Sure?" in shown() and chip.writes == was, shown())
press("CANCEL", "CONFIRM", "CONFIRM")
check(chip.writes == was, "cancel starts the count again")
press("DOWN", "UP", "CONFIRM", "CONFIRM")
check(chip.writes == was, "so does moving")
press("CONFIRM")
check(chip.writes == was + 1 and chip.fuses[(0x58, 8)] == 0xDD and app.link.fuses == (0xE2, 0xDD, 0xFF, 0xFF), "only the high fuse")
check("brown-out 2.7 V" in shown() and "Chip now" in shown() and LS[1].v == 1, shown())
chip.dead_fuse = True
press("DOWN", "CONFIRM", "CONFIRM", "CONFIRM")
check("read back" in app._toast and app.link.state == "held" and app.link.fuses[1] == 0xDD, app._toast)

app.active = app.tiles[0]
app.index = 0
app.active.cur = 1
press("RIGHT")
check(app.link.kind == "swd" and app.selected is None, "a hex file is not offered to an SWD chip")
check(app.tile("flash").kinds == ("swd",), "SWD has its own Flash tile")
t85.flash_size = 8192
print("%d checks pass" % checks)
