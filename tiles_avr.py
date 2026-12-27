"""The tiles only an AVR (ISP link) has: Back up, Fuses, and its own Flash and Memory."""
import time


from . import ui
from .cards import place, save_card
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


class AvrFlashTile(Tile):
    key = "flash"
    title = "Flash"
    colour = (1.0, 0.5, 0.2)
    kinds = ("isp",)
    STAGES = ("Back up", "Erase", "Write", "Verify")

    def __init__(self):
        self.cur = 0
        self.gen = None
        self.stage, self.frac = 0, 0.0
        self.result = None   # (ok, text) until dismissed
        self.restores = False   # the chosen file is a backup with its EEPROM file beside it

    @property
    def hide_header(self):
        return self.gen is not None or self.result is not None   # the ring has the edge of the screen

    def summary(self, app):
        return ui.clip(app.selected.rsplit("/", 1)[-1], 24) if app.selected else "no file chosen"

    def enter(self, app):
        from .flash_avr import settings_file
        self.cur = 1 if app.selected else 0
        self.restores = settings_file(app.selected) is not None
        self.result = None

    def _writing(self):
        from .flash_avr import ERASE, WRITE
        return self.gen is not None and self.stage in (ERASE, WRITE)

    def back(self, app):
        if self._writing():   # a half-written chip is no use: see it through
            app.note("Writing: wait")
            return True
        if self.gen is not None:
            self.gen.close()
            self.gen = None
            app.note("Stopped" if self.stage else "Stopped, chip unchanged")
            return True
        if self.result:
            self.result = None
            return True
        return False

    def _start(self, app):
        avr = _avr(app)
        if avr is None:
            return
        if not app.selected:
            app.note("No file selected")
            return
        from .flash_avr import backup_folders
        if app.attempt(lambda: avr.check(app.selected)):
            if app.ask_card(lambda: self._start(app)):    # it saves a backup first
                return
            self.stage, self.frac, self.result = 0, 0.0, None
            self.gen = avr.run(app.selected, backup_folders(True), _stamp())

    def _step(self, app):
        from .flash_avr import AVR, DONE, ERASE
        from .leds import DONE as LED_DONE, FAILED
        link = app.link
        try:
            self.stage, self.frac = next(self.gen)
            if self.stage < DONE:
                return
            self.gen = None
            self.result = (True, "Verified, chip running")
            link.release()
            link.leds.show(LED_DONE)
        except Exception as e:
            print("avr: flash failed:", repr(e))
            self.gen = None
            self.result = (False, str(e)[:40] or type(e).__name__)
            if self.stage < ERASE:
                app.note("The chip is unchanged")
            try:
                AVR(link).here()   # still held: choose Start again, no need to reconnect
            except Exception:
                link.release()
            link.leds.show(FAILED)

    def update(self, app, b, delta):
        if self.gen is not None:
            self._step(app)
        elif self.result:
            if b.pressed("CONFIRM"):
                self.result = None
        elif b.pressed("DOWN") or b.pressed("UP"):
            self.cur = 1 - self.cur
        elif b.pressed("CONFIRM"):
            if self.cur == 0:
                app.open_picker(self.key)
            else:
                self._start(app)

    def draw(self, app, ctx):
        if self.gen is not None:
            ui.ring(ctx, (self.stage + self.frac) / len(self.STAGES), self.colour)
        elif self.result:
            ui.ring(ctx, 1.0, ui.OK if self.result[0] else ui.BAD)
        ui.icon(ctx, self.key, 0, -65, 14, self.colour)
        name = app.selected.rsplit("/", 1)[-1] if app.selected else "no file chosen"
        ui.text(ctx, name, 0, -30, ui.TEXT if app.selected else ui.MUTED, tail=7)
        if self.gen is not None:
            ui.text(ctx, "%s  %d%%" % (self.STAGES[self.stage], int(self.frac * 100)), 0, 0, self.colour,
                    ui.label_font_size)
            ui.bar(ctx, -70, 18, 140, 8, self.frac, self.colour)
            if self._writing():
                ui.text(ctx, "Don't unplug", 0, 44, ui.WARN)
            else:
                ui.text(ctx, ui.press(F="stop"), 0, 44, ui.MUTED)
        elif self.result:
            ok, text = self.result
            ui.text(ctx, "Done" if ok else "Failed", 0, 0, ui.OK if ok else ui.BAD, ui.label_font_size)
            ui.text(ctx, text, 0, 28, ui.MUTED if ok else ui.TEXT)
        else:
            for i, label in enumerate(("Choose file", "Start")):
                y = -2 + i * 24
                if i == self.cur:
                    ui.picked(ctx, -70, y - 11, 140, 22)
                ui.text(ctx, label, 0, y, ui.PICKED if i == self.cur else ui.MUTED)
            ui.text(ctx, "Backs up first. Then", 0, 50, ui.MUTED, ui.tiny_font_size)
            ui.text(ctx, "puts its settings back too" if self.restores else "erases the settings too", 0, 66,
                    ui.MUTED, ui.tiny_font_size)


class BackupTile(Tile):
    key = "backup"
    title = "Back up"
    colour = (0.3, 0.9, 0.7)
    hint = "save or restore it all"
    kinds = ("isp",)

    def __init__(self):
        self.cur = 0
        self.gen = None
        self.step = ("", 0.0)   # (what, fraction) while running
        self.result = None      # (path, firmware name) once done

    @property
    def hide_header(self):
        return self.gen is not None   # the progress ring takes the edge of the screen

    def enter(self, app):
        self.cur = 0
        self.result = None

    def _restore(self, app):
        """Pick a backup's flash file; the Flash tile does the rest."""
        import os
        from .flash_avr import backup_folders
        for folder in backup_folders():
            try:
                if any([n.endswith("_flash.hex") for n in os.listdir(folder)]):
                    app.open_picker("flash", folder)
                    return
            except OSError:
                pass
        app.note("No backups found")

    def _start(self, app):
        avr = _avr(app)
        if avr is None or app.ask_card(lambda: self._start(app)):
            return
        from .flash_avr import backup_folders
        self.result, self.step = None, ("Read", 0.0)
        self.gen = avr.backup(backup_folders(True), _stamp())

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
            if self.result is None and (b.pressed("DOWN") or b.pressed("UP")):
                self.cur = 1 - self.cur
            elif b.pressed("CONFIRM"):
                if self.cur == 1:
                    self._restore(app)
                    return
                self._start(app)
            return
        try:
            step = next(self.gen)
            if isinstance(step[1], str):
                self.result = step
                self._stop()
                if not step[0].startswith("/sdcard") and save_card():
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
            ui.text(ctx, ui.press(F="stop"), 0, 60, ui.MUTED)
            return
        ui.icon(ctx, self.key, 0, -66, 14, self.colour)
        if self.result:
            path, name = self.result
            folder, stem = path.rsplit("/", 1)
            ui.text(ctx, "Backed up", 0, -36, ui.OK, ui.label_font_size)
            ui.text(ctx, name or "unknown firmware", 0, -10)
            ui.text(ctx, stem, 0, 14, ui.TEXT, ui.tiny_font_size, tail=6)
            ui.text(ctx, "in " + place(folder), 0, 34, ui.MUTED, ui.tiny_font_size)
            ui.text(ctx, ui.press(C="again"), 0, 66, ui.MUTED)
            return
        for i, label in enumerate(("Back up now", "Restore")):
            y = -14 + i * 24
            if i == self.cur:
                ui.picked(ctx, -70, y - 11, 140, 22)
            ui.text(ctx, label, 0, y, ui.PICKED if i == self.cur else ui.MUTED)
        ui.text(ctx, ("Flash, EEPROM and fuses", "Flash and EEPROM")[self.cur], 0, 44, ui.MUTED, ui.tiny_font_size)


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
            avr.here()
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
        if b.pressed("CONFIRM"):
            t = app.link.target
            if t:
                e = self.pos - t.flash_size
                app.ask_text("Address (hex)", "%x" % (self.pos if e < 0 else self.EEPROM + e), self._set_addr)
            return
        screen = self.ROWS * self.WIDTH
        for name, step in (("DOWN", self.WIDTH), ("UP", -self.WIDTH), ("RIGHT", screen), ("LEFT", -screen)):
            if b.pressed(name):
                self.pos += step
                self._load(app)
                return

    def draw(self, app, ctx):
        ui.icon(ctx, self.key, 0, -66, 10, self.colour)
        if self.rows is None:
            ui.text(ctx, "connect first", 0, 0, ui.MUTED)
            return
        for r, (label, data) in enumerate(self.rows):
            ui.text(ctx, label + "  " + " ".join(["%02X" % x for x in data]), 0, -42 + r * 18,
                    ui.TEXT if r == 0 else ui.MUTED, ui.tiny_font_size * 0.85)
        ui.text(ctx, ui.press(C="address"), 0, 74, ui.MUTED)


class FusesTile(Tile):
    """Shows the fuses, and writes one of the presets: pick it, see what changes, OK twice."""
    key = "fuses"
    title = "Fuses"
    colour = (1.0, 0.8, 0.3)
    hint = "clock, brown-out"
    kinds = ("isp",)

    def __init__(self):
        self.cur = 0       # 0 = the chip as it is, then the presets
        self.armed = 0     # OKs so far on the chosen preset

    def enter(self, app):
        self.cur = self.armed = 0

    def back(self, app):
        if self.armed:
            self.armed = 0
            return True
        return False

    def update(self, app, b, delta):
        from .flash_avr import PRESETS
        for name, d in (("DOWN", 1), ("RIGHT", 1), ("UP", -1), ("LEFT", -1)):
            if b.pressed(name):
                self.cur, self.armed = (self.cur + d) % (len(PRESETS) + 1), 0
                return
        if b.pressed("CONFIRM") and self.cur:
            avr = _avr(app)
            if avr is None:
                return
            preset = PRESETS[self.cur - 1]
            if app.link.fuses[:3] == preset[1:]:
                app.note("Already set so")
            elif self.armed < 2:
                self.armed += 1
            else:
                self.armed = 0
                self._write(app, avr, preset)

    def _write(self, app, avr, preset):
        from .leds import DONE, FAILED

        def go():
            app.link.fuses = avr.write_fuses(*preset[1:])
        if app.attempt(go, "Fuses written and checked"):
            self.cur = 0
            app.link.leds.show(DONE)
            return
        try:
            avr.here()
            app.link.fuses = avr.isp.fuses()   # whatever they are now
        except Exception:
            app.link.release()
        app.link.leds.show(FAILED)

    def draw(self, app, ctx):
        from .flash_avr import PRESETS, explain
        ui.icon(ctx, self.key, 0, -70, 14, self.colour)
        now = app.link.fuses[:3] if app.link.fuses else None
        if self.cur == 0:
            ui.text(ctx, "Chip now", 0, -44, ui.TEXT, ui.label_font_size)
            fuses = now
        else:
            fuses = PRESETS[self.cur - 1][1:]
            ui.text(ctx, PRESETS[self.cur - 1][0], 0, -44, self.colour, ui.label_font_size * 0.8)
        if fuses is None:
            ui.text(ctx, "connect first", 0, -4, ui.MUTED)
        else:
            lines = explain(*fuses)
            old = explain(*now) if now else lines
            for k, line in enumerate(lines):   # amber: this is what would change
                ui.text(ctx, line, 0, -20 + k * 18, ui.WARN if line != old[k] else ui.TEXT)
            ui.text(ctx, "L %02X  H %02X  E %02X" % tuple(fuses), 0, 36, ui.MUTED)
        if self.armed:
            ui.text(ctx, (ui.press(C="change the fuses"), "Sure? " + ui.press(C="write"))[self.armed - 1], 0, 58, ui.WARN)
            ui.text(ctx, ui.press(F="leave them"), 0, 76, ui.MUTED, ui.tiny_font_size)
        else:
            ui.text(ctx, ui.press(C="choose") if self.cur else "Up/down: presets", 0, 58, ui.MUTED)
