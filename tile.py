"""Base classes shared by the tiles, and the link state they all show."""
from . import ui
from .leds import HELD
from .targets import TARGETS


def flasher_for(link):
    """A Flasher for the connected chip, or None when there is no flash algorithm for it."""
    if link.isp and link.target:
        from .flash_avr import AVR
        return AVR(link)
    if not (link.swd and link.target):
        return None
    if link.target.name == "RP2350":
        from .flash_rp2350 import Flasher
    elif link.target.name == "RP2040":
        from .flash_rp2040 import Flasher
    else:
        return None
    flasher = Flasher(link.swd, link.target.flash_size)
    flasher.on_chip = lambda text: setattr(link, "flash_text", text)   # the Connect tile shows it
    return flasher


class Link:
    """The connection to the target, and what the header shows about it."""

    def __init__(self):
        self.state = "no link"  # no link | connected | halted | running | held (ISP)
        self.idcode = None
        self.target = None  # the targets.Target in use
        self.choice = -1    # index into TARGETS, or -1 to detect
        self.port = 2       # hexpansion slot with the proto board (slot B)
        self.delay_us = 0   # SWD half-clock delay: 0 = fastest (~450 kHz), stable on short bench wires
        self.swd = None
        self.isp = None     # the ISP driver while an AVR is held in programming mode, else None
        self.isp_delay_us = 4   # ISP half-clock: 4 suits even a factory-fresh chip
        self.isp_lead = 0   # index into isp_avr.LEADS
        self.fuses = None   # (low, high, extended, lock) of the connected AVR
        self.leds = None
        self.flash_text = None  # "Winbond 16 MB" once ID Flash has read the chip
        self.xip_ok = False     # flash window known to be readable since the last connect

    @property
    def kind(self):
        """Link type of the chosen target: "swd" (and for auto-detect) or "isp"."""
        return "swd" if self.choice < 0 else TARGETS[self.choice].kind

    @property
    def driver(self):
        return self.isp or self.swd

    def label(self):
        """Short enough for the top edge of the round display."""
        if self.target is not None:
            return "%s %s" % (self.target.name, self.state)
        return self.state

    def colour(self):
        return {"connected": ui.OK, "running": ui.OK, "halted": ui.WARN, "held": ui.WARN}.get(self.state, ui.MUTED)

    def open(self):
        """Claim the pins and LEDs. Done on first use so the pins stay untouched until then."""
        if self.swd is None:
            from system.hexpansion.config import HexpansionConfig
            from .leds import Leds
            from .swd_rp2350 import SWD
            self.swd = SWD.from_port(self.port, self.delay_us)
            self.leds = Leds(HexpansionConfig(self.port).ls_pin)

    def release(self):
        """Let a held AVR run its firmware, but keep the LEDs for the pattern they are showing."""
        self.isp.leave()
        self.isp = self.target = self.fuses = None
        self.leds.hold(HELD, False)
        self.state = "no link"

    def close(self):
        if self.swd is not None:
            self.swd.disable()
        if self.isp is not None:
            self.isp.leave()
        if self.leds is not None:
            self.leds.off()
        self.swd = self.isp = self.leds = None
        self.target = self.idcode = self.flash_text = self.fuses = None
        self.xip_ok = False
        self.state = "no link"

    def _connect_isp(self):
        """Hold the chosen AVR in programming mode, check that is what it is, and read its fuses.
        It stays held, with its own firmware stopped, until close()."""
        from system.hexpansion.config import HexpansionConfig
        from .isp_avr import ISP
        from .leds import Leds
        self.close()
        t = TARGETS[self.choice]
        self.isp = ISP.from_port(self.port, self.isp_delay_us, self.isp_lead)
        try:
            self.leds = Leds(HexpansionConfig(self.port).ls_pin)
            self.isp.enter()
            self.leds.hold(HELD, True)
            sig = self.isp.signature()
            if sig != t.signature:
                raise ValueError("Not an %s: %02X %02X %02X" % ((t.name,) + tuple(sig)))
            self.fuses = self.isp.fuses()
        except BaseException:
            self.close()
            raise
        self.target, self.state = t, "held"

    def connect(self):
        if self.kind == "isp":
            return self._connect_isp()
        self.open()
        self.xip_ok = False
        self.swd.delay_us = self.delay_us
        candidates = [t for t in TARGETS if t.kind == "swd"] if self.choice < 0 else [TARGETS[self.choice]]
        error = None
        for t in candidates:
            try:
                dpidr = self.swd.connect(t.targetsel)
            except Exception as e:  # SWDError, or the pins misbehaving
                error = e
                continue
            if self.choice < 0 and t.dpidr is not None and dpidr != t.dpidr:
                error = ValueError("Unknown chip, debug ID %08X" % dpidr)
                continue
            self.swd.mem_setup(t.ap_base, t.adiv)
            self.target, self.idcode = t, dpidr
            self.refresh()
            return
        self.state, self.idcode, self.target = "no link", None, None
        raise error

    def ensure_xip(self):
        """Make the flash window at 0x10000000 readable; returns True if that took action. A chip
        waiting in the bootrom (no firmware, BOOTSEL, after a rescue) has XIP off and reads there
        return zeros or junk, with no error. Only then is XIP switched on, with the same
        reset-and-bootrom-call sequence a flash uses. That leaves the core halted: resuming would
        hit the breakpoint the bootrom call returned to, and a reset would turn XIP off again.
        A chip running its own code is left alone."""
        if self.xip_ok or self.swd is None or self.target is None:
            return False
        acted = False
        if self.swd.in_bootrom():
            flasher = flasher_for(self)
            if flasher is not None:
                flasher.prepare()
                flasher.finish()
                self.refresh()
                acted = True
        self.xip_ok = True
        return acted

    def refresh(self):
        self.state = "halted" if self.swd.is_halted() else "running"


class Tile:
    key = "tile"  # also the icon name
    title = "Tile"
    colour = ui.TEXT
    hint = ""
    kinds = ("swd",)  # the link types this tile is shown for

    def summary(self, app):
        """One line shown under the title on the carousel."""
        return self.hint

    def enter(self, app):
        pass

    def update(self, app, b, delta):
        pass

    def back(self, app):
        """CANCEL pressed. Return True if handled (went up a level), False to leave the tile."""
        return False

    def draw(self, app, ctx):
        pass

    def stop(self):
        """The app is being replaced: let go of any pins that aren't the link's."""


class ListTile(Tile):
    """A tile that is a short list of actions. LEFT/RIGHT adjust the highlighted row."""
    ROW_Y = -34
    ROW_H = 24
    SHOWN = 5    # rows on the screen; a longer list scrolls

    def __init__(self):
        self.cur = 0

    def rows(self, app):
        return []

    def act(self, app, i):
        pass

    def adjust(self, app, i, d):
        pass

    def enter(self, app):
        self.cur = 0

    def update(self, app, b, delta):
        n = len(self.rows(app))
        self.cur = min(self.cur, n - 1)     # a row can go: a card was taken out
        if b.pressed("DOWN"):
            self.cur = (self.cur + 1) % n
        elif b.pressed("UP"):
            self.cur = (self.cur - 1) % n
        elif b.pressed("CONFIRM"):
            self.act(app, self.cur)
        elif b.pressed("RIGHT"):
            self.adjust(app, self.cur, 1)
        elif b.pressed("LEFT"):
            self.adjust(app, self.cur, -1)

    def draw(self, app, ctx):
        ui.icon(ctx, self.key, 0, -64, 12, self.colour)
        rows = self.rows(app)
        top = max(0, min(self.cur - self.SHOWN // 2, len(rows) - self.SHOWN))
        for i in range(top, min(top + self.SHOWN, len(rows))):
            label, y = rows[i], self.ROW_Y + (i - top) * self.ROW_H
            if i == self.cur:
                ui.picked(ctx, -90, y - 11, 180, 22)
            ui.text(ctx, label, 0, y, ui.PICKED if i == self.cur else ui.MUTED)
        if top > 0:
            ui.more(ctx, 98, self.ROW_Y, True)
        if top + self.SHOWN < len(rows):
            ui.more(ctx, 98, self.ROW_Y + 4 * self.ROW_H - 6, False)
