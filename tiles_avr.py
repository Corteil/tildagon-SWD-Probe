"""The tiles only an AVR (ISP link) has: Back up, and its own Memory."""
import time

from events.input import BUTTON_TYPES

from . import ui
from .tile import Tile


def _avr(app):
    """The connected chip's memories, or None after a pop-up."""
    if app.link.isp is None or app.link.target is None:
        app.note("Not connected")
        return None
    from .flash_avr import AVR
    return AVR(app.link)


def _stamp():
    t = time.localtime()
    # until the badge has the time over WiFi its clock counts from 2000
    return "%04d%02d%02d-%02d%02d%02d" % tuple(t[:6]) if t[0] >= 2024 else "undated"


class BackupTile(Tile):
    key = "backup"
    title = "Back up"
    colour = (0.3, 0.9, 0.7)
    hint = "save flash and EEPROM"
    kinds = ("isp",)

    def __init__(self):
        self.gen = None
        self.step = ("", 0.0)   # (what, fraction) while running
        self.result = None      # (path, firmware name) once done

    @property
    def hide_header(self):
        return self.gen is not None   # the progress ring takes the edge of the screen

    def enter(self, app):
        self.result = None

    def _stop(self):
        if self.gen is not None:
            self.gen.close()   # nothing is saved until every read is checked
            self.gen = None

    def back(self, app):
        if self.gen is None:
            return False
        self._stop()
        app.note("Backup cancelled")
        return True

    def update(self, app, b, delta):
        if self.gen is None:
            if b.pressed(BUTTON_TYPES["CONFIRM"]):
                avr = _avr(app)
                if avr:
                    from .flash_avr import backup_folders
                    self.result, self.step = None, ("Read", 0.0)
                    self.gen = avr.backup(backup_folders(), _stamp())
            return
        try:
            step = next(self.gen)
            if isinstance(step[1], str):
                self.result = step
                self._stop()
                import os
                if not step[0].startswith("/sdcard") and "sdcard" in os.listdir("/"):
                    app.note("SD card failed, saved on the badge")
            else:
                self.step = step
        except Exception as e:
            self.gen = None
            from .ihex import HexError
            if isinstance(e, (OSError, HexError)):
                app.note("Can't save the backup: %s" % e)
            else:   # the chip can no longer be trusted to be there
                app.note(str(e)[:40] or type(e).__name__)
                app.link.close()

    def draw(self, app, ctx):
        if self.gen is not None:
            what, frac = self.step
            ui.ring(ctx, frac, self.colour)
            ui.text(ctx, "%d%%" % int(frac * 100), 0, -10, ui.TEXT, ui.label_font_size * 1.5)
            ui.text(ctx, what, 0, 24, self.colour)
            ui.text(ctx, "Cancel to stop", 0, 60, ui.MUTED)
            return
        ui.icon(ctx, self.key, 0, -66, 14, self.colour)
        if self.result:
            path, name = self.result
            folder, stem = path.rsplit("/", 1)
            ui.text(ctx, "Backed up", 0, -36, ui.OK, ui.label_font_size)
            ui.text(ctx, name or "unknown firmware", 0, -10)
            ui.text(ctx, stem, 0, 14, ui.TEXT, ui.tiny_font_size, tail=6)
            ui.text(ctx, "in " + folder, 0, 34, ui.MUTED, ui.tiny_font_size)
            ui.text(ctx, "OK to do it again", 0, 66, ui.MUTED)
            return
        ui.text(ctx, "Flash, EEPROM", 0, -30)
        ui.text(ctx, "and fuses to files", 0, -10)
        ui.text(ctx, "OK to start", 0, 30, ui.TEXT if app.link.target else ui.MUTED)


class AvrMemoryTile(Tile):
    """Flash, then EEPROM after its end, 8 bytes a row. An address typed in is a flash address;
    EEPROM is 810000 up, as avr-gcc numbers it."""
    key = "memory"
    title = "Memory"
    colour = (0.7, 0.5, 1.0)
    hint = "flash and EEPROM"
    kinds = ("isp",)
    ROWS, WIDTH = 6, 8
    EEPROM = 0x810000

    def __init__(self):
        self.pos = 0       # into flash followed by EEPROM
        self.rows = None   # [(label, bytes)] on screen, or None with no link
        self._app = None

    def enter(self, app):
        self._app = app
        self._load(app)

    def _load(self, app):
        """Read what is on screen. Done on a change, never per frame."""
        self.rows = None
        avr = _avr(app)
        if avr is None:
            return
        fs = avr.target.flash_size
        self.pos %= fs + avr.target.eeprom_size

        def go():
            rows = []
            for r in range(self.ROWS):
                p = (self.pos + r * self.WIDTH) % (fs + avr.target.eeprom_size)
                if p < fs:
                    rows.append(("F %04X" % p, avr.read_flash(p, self.WIDTH)))
                else:
                    rows.append(("E %04X" % (p - fs), avr.read_eeprom(p - fs, self.WIDTH)))
            avr.check()
            self.rows = rows
        if not app.attempt(go):
            app.link.close()

    def _set_addr(self, s):
        app = self._app
        t = app.link.target
        if t is None:
            return
        try:
            a = int(s.strip().lower().replace("0x", ""), 16) & ~(self.WIDTH - 1)
        except ValueError:
            app.note("Enter a hex address")
            return
        if 0 <= a < t.flash_size:
            self.pos = a
        elif 0 <= a - self.EEPROM < t.eeprom_size:
            self.pos = t.flash_size + a - self.EEPROM
        else:
            app.note("No memory at %X" % a)
            return
        self._load(app)

    def update(self, app, b, delta):
        if b.pressed(BUTTON_TYPES["CONFIRM"]):
            t = app.link.target
            if t:
                e = self.pos - t.flash_size
                app.ask_text("Address (hex)", "%x" % (self.pos if e < 0 else self.EEPROM + e), self._set_addr)
            return
        screen = self.ROWS * self.WIDTH
        for name, step in (("DOWN", self.WIDTH), ("UP", -self.WIDTH), ("RIGHT", screen), ("LEFT", -screen)):
            if b.pressed(BUTTON_TYPES[name]):
                self.pos += step
                self._load(app)
                return

    def draw(self, app, ctx):
        ui.icon(ctx, self.key, 0, -70, 12, self.colour)
        if self.rows is None:
            ui.text(ctx, "connect first", 0, 0, ui.MUTED)
            return
        for r, (label, data) in enumerate(self.rows):
            ui.text(ctx, label + "  " + " ".join(["%02X" % x for x in data]), 0, -42 + r * 18,
                    ui.TEXT if r == 0 else ui.MUTED, ui.tiny_font_size * 0.85)
        ui.text(ctx, "OK to enter address", 0, 74, ui.MUTED)
