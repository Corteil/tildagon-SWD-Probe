"""An AVR's memories over ISP: reading, backing up to files, and flashing.

Flashing always backs the chip up first: an erase takes the EEPROM (its settings) as well.
"""
import os
import time

from . import ihex
from .cards import save_card, sd_cards
from .isp_avr import ISPError
from .leds import WRITING

STEP = 256   # bytes read per generator step, so the screen keeps moving
FW_TEXT = b"SpaceUnicorn fw "
BIGGEST = 8 << 10   # flash of the largest chip here, for looking at a file with none connected
BACKUP, ERASE, WRITE, VERIFY, DONE = range(5)   # stages of AVR.run()
# The only fuses this app ever writes: (name, low, high, extended)
PRESETS = (("8 MHz", 0xE2, 0xDF, 0xFF),                    # the Space Unicorn as built
           ("8 MHz, brown-out", 0xE2, 0xDD, 0xFF),         # held in reset under 2.7 V: guards the EEPROM
           ("8 MHz, bootloader", 0xE2, 0xDF, 0xFE),        # may write its own flash
           ("Both", 0xE2, 0xDD, 0xFE))
BROWN_OUT = {7: "off", 6: "1.8 V", 5: "2.7 V", 4: "4.3 V"}


def backup_folders(save=False):
    """Where backups are: on the SD cards, the chosen one first, then the app's own folder. save: only
    where to put a new one, so never on a card that wasn't chosen."""
    tail = "/firmware/backups"
    folders = [(__file__.rsplit("/", 1)[0] if "/" in __file__ else "") + tail]
    found = [save_card()] if save else sd_cards()
    return [card + tail for card in found if card] + folders


def fuses_safe(low, high, ext):
    """False for anything that could shut ISP out, which only a high-voltage programmer can undo:
    RSTDISBL or DWEN set, SPIEN cleared, or a clock the board may not have."""
    return high & 0xE0 == 0xC0 and low & 0x0F == 0x02


def explain(low, high, ext):
    """What an ATtiny85's fuses mean, in three short lines."""
    if low & 0x0F == 0x02:
        clock = "8 MHz" if low & 0x80 else "1 MHz (8 / 8)"
    else:
        clock = "other source"
    return ["clock " + clock, "brown-out " + BROWN_OUT.get(high & 7, "?"),
            "self-program " + ("off" if ext & 1 else "on")]


def settings_file(path):
    """The EEPROM file that belongs to a backup's flash file, or None."""
    if path and path.endswith("_flash.hex"):
        p = path[:-len("_flash.hex")] + "_eeprom.hex"
        try:
            os.stat(p)
            return p
        except OSError:
            pass
    return None


def firmware_folder():
    """Where the file browser opens: the first firmware folder that exists, or None."""
    for f in backup_folders():
        f = f.rsplit("/", 1)[0]
        try:
            os.listdir(f)
            return f
        except OSError:
            pass
    return None


def load(path, size):
    """(image, start, end) of a .hex or .bin file, after checking it could be firmware for an AVR
    with `size` bytes of flash. Raises HexError with a message for the screen."""
    if path.lower().endswith(".hex"):
        image, lo, hi = ihex.read(path, size)
    else:
        hi = os.stat(path)[6]
        if hi > size:
            raise ihex.HexError("Too big for the chip")
        if hi == 0:
            raise ihex.HexError("File is empty")
        image, lo = bytearray(b"\xff" * size), 0
        with open(path, "rb") as f:
            image[:hi] = f.read()
    if image[1] >> 4 != 0xC:   # every program starts by jumping over its vector table (RJMP)
        raise ihex.HexError("Not AVR firmware")
    return image, lo, hi


def about(path):
    """Two lines for the confirm screen: how much flash it fills, and the firmware's name."""
    try:
        image, lo, hi = load(path, BIGGEST)
    except (OSError, ihex.HexError):
        return None   # the verdict says what is wrong
    return ["%d bytes%s" % (hi - lo, " + settings" if settings_file(path) else " to flash"),
            firmware_name(image) or "unknown firmware"]


def _makedirs(path):
    """Make a folder and those above it. Raises OSError if it is not there afterwards: a worn-out SD
    card can accept writes and drop them without any error."""
    for i in range(1, len(path) + 1):
        if i == len(path) or path[i] == "/":
            try:
                os.mkdir(path[:i])
            except OSError:
                pass   # usually: already there
    os.listdir(path)


def firmware_name(image):
    """"SpaceUnicorn fw 3.0" when the image carries that marker, else ""."""
    i = bytes(image).find(FW_TEXT)
    if i < 0:
        return ""
    text = bytes(image[i:i + 24]).split(b"\x00")[0]
    return "".join([chr(c) for c in text if 32 <= c < 127])


class AVR:
    """The memories of the chip an ISP link holds in programming mode."""

    def __init__(self, link):
        self.isp, self.target, self.fuses, self.leds = link.isp, link.target, link.fuses, link.leds
        self.CHIP = link.target.name

    def read_flash(self, addr, n):
        cmd = self.isp.cmd   # bytes are in words: low byte 0x20, high byte 0x28, at the word address
        return bytes([cmd(0x28 if a & 1 else 0x20, a >> 9, a >> 1 & 0xFF) & 0xFF
                      for a in range(addr, addr + n)])

    def read_eeprom(self, addr, n):
        cmd = self.isp.cmd
        return bytes([cmd(0xA0, a >> 8, a & 0xFF) & 0xFF for a in range(addr, addr + n)])

    def check(self, path):
        """Could this file be flashed to this chip? Raises with the reason if not."""
        self._images(path)

    def _images(self, path):
        """(flash image, EEPROM image or None). A backup brings its EEPROM along."""
        flash = load(path, self.target.flash_size)[0]
        e = settings_file(path)
        return flash, ihex.read(e, self.target.eeprom_size)[0] if e else None

    def here(self):
        """A chip that came loose or lost step reads as plausible rubbish: ask who it is again."""
        if self.isp.signature() != self.target.signature:
            raise ISPError("Lost the chip: check the lead")

    # --- flashing ---
    def _ready(self, ms):
        """Wait out an erase or write: its datasheet time first, then until the chip says ready."""
        time.sleep_ms(ms)
        for _ in range(50):
            if not self.isp.cmd(0xF0, 0, 0) & 1:
                return
            time.sleep_ms(1)
        raise ISPError("The chip stayed busy")

    def erase(self):
        self.isp.cmd(0xAC, 0x80, 0)
        self._ready(10)

    def write_page(self, addr, data):
        cmd = self.isp.cmd
        for i in range(0, len(data), 2):   # into the page buffer, low byte first
            cmd(0x40, 0, i >> 1, data[i])
            cmd(0x48, 0, i >> 1, data[i + 1])
        cmd(0x4C, addr >> 9, addr >> 1 & 0xFF)
        self._ready(5)

    def write_eeprom(self, addr, b):
        self.isp.cmd(0xC0, addr >> 8, addr & 0xFF, b)
        self._ready(5)

    def write_fuses(self, low, high, ext):
        """Write the fuses that differ, and read them back. They take effect when the chip is let go."""
        if not fuses_safe(low, high, ext):
            raise ISPError("Refused: could lock the chip")
        self.here()
        want, now = (low, high, ext), self.isp.fuses()
        self.leds.hold(WRITING, True)
        try:
            for op, new, old in zip((0xA0, 0xA8, 0xA4), want, now):
                if new != old:
                    self.isp.cmd(0xAC, op, 0, new)
                    self._ready(10)
        finally:
            self.leds.hold(WRITING, False)
        self.here()
        got = self.isp.fuses()
        if got[:3] != want:
            raise ISPError("Fuses read back %02X %02X %02X" % got[:3])
        return got

    def run(self, path, folders, stamp):
        """Generator yielding (stage, fraction): back up, erase, write, verify, DONE. A backup's flash
        file puts its EEPROM back too. Blue is lit
        while the chip is being changed; stopping between ERASE and VERIFY leaves it half written."""
        t = self.target
        image, settings = self._images(path)   # both read before anything is erased
        total = t.flash_size + (t.eeprom_size if settings else 0)
        yield BACKUP, 0.0
        for what, frac in self.backup(folders, stamp):
            if isinstance(frac, str):
                print("avr: backed up to", what)
            else:
                yield BACKUP, frac
        yield ERASE, 0.0
        self.here()
        self.leds.hold(WRITING, True)
        try:
            self.erase()
            yield ERASE, 1.0
            page = t.page_size
            for a in range(0, t.flash_size, page):
                data = image[a:a + page]
                if any([b != 0xFF for b in data]):   # blank pages are already FF
                    self.write_page(a, data)
                    yield WRITE, (a + page) / total
            for a in range(t.eeprom_size if settings else 0):
                if settings[a] != 0xFF:
                    self.write_eeprom(a, settings[a])
                if a % 16 == 15:
                    yield WRITE, (t.flash_size + a + 1) / total
            self.here()
        finally:
            self.leds.hold(WRITING, False)
        done = 0
        for read, data, what in ((self.read_flash, image, ""), (self.read_eeprom, settings or b"", "EEPROM ")):
            for a in range(0, len(data), STEP):
                got = read(a, STEP)
                if got != bytes(data[a:a + STEP]):
                    self.here()
                    k = [g == w for g, w in zip(got, data[a:a + STEP])].index(False)
                    raise ISPError("Verify failed at %s%04X" % (what, a + k))
                done += STEP
                yield VERIFY, done / total
        self.here()   # a lost chip could read as a blank end
        yield DONE, 1.0

    def backup(self, folders, stamp):
        """Generator yielding (what, fraction done). Reads flash and EEPROM twice and compares, then
        saves to the first of the folders that keeps what is written to it. The last step yields
        (path without its ending, firmware name)."""
        t = self.target
        total = 2 * (t.flash_size + t.eeprom_size)
        done = 0
        images = []
        for read, size in ((self.read_flash, t.flash_size), (self.read_eeprom, t.eeprom_size)):
            image = bytearray(size)
            for again in (False, True):
                for a in range(0, size, STEP):
                    got = read(a, min(STEP, size - a))
                    self.here()
                    if not again:
                        image[a:a + len(got)] = got
                    elif bytes(image[a:a + len(got)]) != got:
                        raise ISPError("Two reads differ at %04X" % a)
                    done += len(got)
                    yield ("Check" if again else "Read", done / total * 0.9)
            images.append(image)
        error = None
        for folder in folders:
            yield ("Save", 0.9)
            try:
                path = self._save(folder, stamp, images)
            except (OSError, ihex.HexError) as e:
                print("avr: backup to", folder, "failed:", repr(e))
                error = e
                continue
            yield (path, firmware_name(images[0]))
            return
        raise error

    def _save(self, folder, stamp, images):
        """Write the hex files and a note of the fuses, and read them all back. Returns their path
        without the ending. If anything fails, none of them is left behind."""
        t = self.target
        _makedirs(folder)
        taken = set(os.listdir(folder))
        base = stem = "%s_%s" % (t.name, stamp)
        k = 1
        while any([stem + end in taken for end in ("_flash.hex", "_eeprom.hex", "_fuses.txt")]):
            k += 1
            stem = "%s_%d" % (base, k)
        path = folder + "/" + stem
        note = "chip %s\nsignature %s\n" % (t.name, " ".join(["%02X" % b for b in t.signature]))
        note += "low %02X\nhigh %02X\nextended %02X\nlock %02X\n" % tuple(self.fuses)
        note += "firmware %s\n" % (firmware_name(images[0]) or "unknown")
        written = []
        try:
            for image, end in zip(images, ("_flash.hex", "_eeprom.hex")):
                written.append(path + end)
                ihex.write(path + end, image)
                if ihex.read(path + end, len(image))[0] != image:
                    raise ihex.HexError("Backup file did not read back")
            written.append(path + "_fuses.txt")
            with open(written[-1], "w") as f:
                f.write(note)
            with open(written[-1]) as f:
                if f.read() != note:
                    raise ihex.HexError("Backup file did not read back")
        except BaseException:
            for p in written:
                try:
                    os.remove(p)
                except OSError:
                    pass
            raise
        return path
