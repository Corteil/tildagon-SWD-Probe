"""SWD programmer for an RP2350 hexpansion, on the Tildagon badge.

Seven tiles in a carousel (fewer for an AVR, see tile.Tile.kinds): LEFT/RIGHT scroll (wrapping round), CONFIRM opens a
tile, CANCEL goes back a level and, on the carousel, sends the app to the
background. A USB keyboard works everywhere the badge buttons do (its arrows,
Enter and Escape alias to them), types into text fields, and a letter jumps
to the next file starting with it in the file explorer.

License: MIT
"""
import time

import app

from app_components.dialog import TextDialog
from app_components.tokens import clear_background
from events.input import ButtonDownEvent
from system.eventbus import eventbus

from . import cards, look, ui
from .keys import Keys, NoKeys
from .leds import SWD as LED_SWD
from .tile import Link
from .tiles import TILES

try:
    from events.keyboard import KEYBOARD_BUTTONS
except ImportError:
    KEYBOARD_BUTTONS = {}

SLIDE_MS = 180
TOAST_MS = 2500


class SWDApp(app.App):
    def __init__(self):
        super().__init__()
        self.buttons = Keys(self)
        ui.inputs = self.buttons.inputs
        self._seen = None      # when update() last ran
        self.keyboard = KEYBOARD_BUTTONS
        self.link = Link()
        self.index = 0
        self.active = None  # the open tile, or None on the carousel
        self.selected = None  # path of the file chosen for Flash
        self._slide = 0.0  # 1 -> 0 while a tile slides in
        self._slide_dir = 1
        self._toast = ""
        self._toast_ms = 0
        self._tdlg = None
        self._tdlg_done = None
        self._act = 0
        self._ask = None   # while asking which card to save to: what to do once that is known
        self._ask_cur = 0
        self._ask_again = False

    # --- shared services for the tiles ---

    @property
    def tiles(self):
        """The tiles for the link type in use. Connect, where that is chosen, is always the first."""
        return [t for t in TILES if self.link.kind in t.kinds]

    def tile(self, key):
        for t in self.tiles:   # two tiles can share a key, one for each link type
            if t.key == key:
                return t

    def attempt(self, fn, ok=None):
        """Run an SWD action; a failure goes to the pop-up line instead of crashing the app."""
        try:
            fn()
        except Exception as e:
            self.note(str(e)[:40] or type(e).__name__)
            return False
        if ok:
            self.note(ok)
        return True

    def note(self, msg):
        self._toast, self._toast_ms = msg, TOAST_MS

    def open_picker(self, return_key, folder=None):
        files = self.tile("files")
        files.start_in = folder
        files.pick_from = return_key
        self._open(files)

    def close_picker(self):
        files = self.tile("files")
        back, files.pick_from = files.pick_from, None
        if back:
            self._open(self.tile(back))

    def ask_card(self, then, again=False):
        """True if it has to ask which SD card to save to first; then() is called after that. With one
        card, or one chosen already, there is nothing to ask. again: ask anyway, to change it."""
        if cards.choice is None:
            return False
        found, card = cards.choice.look(True)
        if len(found) < 2 or card and not again:
            return False
        self._ask_again = again
        self._ask, self._ask_cur = then, found.index(card) if card else 0
        self.buttons.clear()
        return True

    def _asking(self, b):
        found, _card = cards.choice.look()
        if b.pressed("CANCEL"):
            self._ask = None
            if not self._ask_again:
                self.note("Not saved")
            return
        if len(found) > 1:
            if b.pressed("DOWN"):
                self._ask_cur += 1
            elif b.pressed("UP"):
                self._ask_cur -= 1
            self._ask_cur %= len(found)
            if not b.pressed("CONFIRM"):
                return
            cards.choice.use(found[self._ask_cur])
        then, self._ask = self._ask, None      # chosen, or all but one were taken out
        then()

    def dev_stop(self):
        """Dev Update is about to start a newer version: give the pins back."""
        for t in TILES:
            t.stop()
        self.link.close()

    def ask_text(self, prompt, initial, on_done):
        """Firmware text entry: badge buttons pick letters, a USB keyboard types
        straight in. on_done(text) is called on Enter / the dialog's own OK."""
        dlg = TextDialog(prompt, self, on_complete=self._text_done, on_cancel=self._text_close)
        dlg.text = initial
        self._tdlg, self._tdlg_done = dlg, on_done
        self.overlays.append(dlg)
        eventbus.on(ButtonDownEvent, self._text_extra_keys, self)

    def _text_close(self):
        if self._tdlg is not None:
            if self._tdlg in self.overlays:
                self.overlays.remove(self._tdlg)
            eventbus.remove(ButtonDownEvent, self._text_extra_keys, self)
            self._tdlg = None
        self.buttons.clear()

    def _text_done(self):
        text, done = (self._tdlg.text if self._tdlg else ""), self._tdlg_done
        self._text_close()
        if done:
            done(text)

    def _text_extra_keys(self, event):
        """Enter and Escape on a USB keyboard: the firmware dialog doesn't act on those."""
        dlg = self._tdlg
        if dlg is None or dlg._result is not None or "ENTER" not in self.keyboard:
            return
        if self.keyboard["ENTER"] in event.button and event.button.find_parent_in_group("Keyboard"):
            dlg._cleanup()
            dlg._result = dlg.text
            self._text_done()
        elif self.keyboard["ESCAPE"] in event.button and event.button.find_parent_in_group("Keyboard"):
            dlg._cleanup()
            dlg._result = False
            self._text_close()

    # --- navigation ---

    def _open(self, tile):
        self.buttons.clear()
        self.index = self.tiles.index(tile)
        self.active = tile
        tile.enter(self)

    def _go(self, d):
        self.index = (self.index + d) % len(self.tiles)
        self._slide, self._slide_dir = 1.0, d

    def update(self, delta):
        now = time.ticks_ms()
        if self._seen is None or time.ticks_diff(now, self._seen) > 1000:
            look.load()        # just come to the front: another app may have changed the colours
        self._seen = now
        if self._toast_ms > 0:
            self._toast_ms -= delta
        if self._slide > 0:
            self._slide = max(0.0, self._slide - delta / SLIDE_MS)
        link = self.link
        drv = link.driver
        if drv is None:
            self._act = 0   # the next driver counts from 0 again
        if link.leds is not None:  # activity LED, written outside the bit loop
            if drv is not None and drv.activity != self._act:
                self._act = drv.activity
                link.leds.pulse(LED_SWD)
            link.leds.service()
        if self._tdlg is not None:  # the dialog owns the buttons
            return
        b = self.buttons
        b.next(delta)
        if self._ask is not None:
            self._asking(b)
            if self.active is not None:     # what the serial port receives is still read
                self.active.update(self, NoKeys(), delta)
            return
        if self.active is None:
            if b.pressed("RIGHT"):
                self._go(1)
            elif b.pressed("LEFT"):
                self._go(-1)
            elif b.pressed("CONFIRM"):
                self._open(self.tiles[self.index])
            elif b.pressed("CANCEL"):
                b.clear()
                self.minimise()
            return
        if b.pressed("CANCEL"):
            b.clear()
            tile = self.active
            if not tile.back(self) and self.active is tile:
                self.active = None
            return
        self.active.update(self, b, delta)

    # --- drawing ---

    def draw(self, ctx):
        ctx.save()
        clear_background(ctx)
        if not getattr(self.active, "hide_header", False):
            ui.header(ctx, self.link)
        if self._ask is not None:
            self._draw_ask(ctx)
        elif self.active is None:
            self._draw_carousel(ctx)
        else:
            self.active.draw(self, ctx)
        if self._toast_ms > 0:
            ui.toast(ctx, self._toast)
        ctx.restore()
        self.draw_overlays(ctx)

    def _draw_ask(self, ctx):
        found, now = cards.choice.look()
        ui.text(ctx, "Save to which card?", 0, -68, ui.TEXT)
        ui.text(ctx, "In use: " + now.title if now else "None chosen yet", 0, -48, ui.OK if now else ui.MUTED)
        top = max(0, min(self._ask_cur - 1, len(found) - 4))
        for r, card in enumerate(found[top:top + 4]):
            y = -20 + r * 24
            if top + r == self._ask_cur:
                ui.picked(ctx, -94, y - 11, 188, 22)
            if card is now:      # the one in use, wherever the highlight is
                ctx.rgb(*ui.colour(ui.OK)).arc(-82, y, 5, 0, ui.TAU, 0).fill()
            ui.text(ctx, card.title, 0, y, ui.PICKED if top + r == self._ask_cur else ui.MUTED)
        ui.text(ctx, ui.press(C="choose", F="back"), 0, 74, ui.MUTED)

    def _draw_carousel(self, ctx):
        t = self.tiles[self.index]
        ctx.save()
        ctx.translate(self._slide * self._slide_dir * 150, 0)
        ui.icon(ctx, t.key, 0, -30, 40, t.colour)
        ui.text(ctx, t.title, 0, 40, ui.TEXT, ui.label_font_size * 1.15)
        ui.text(ctx, t.summary(self), 0, 66, ui.MUTED)
        ctx.restore()
        ui.chevron(ctx, -100, -10, -1)
        ui.chevron(ctx, 100, -10, 1)
        ui.dots(ctx, len(self.tiles), self.index, 90, t.colour)


__app_export__ = SWDApp
