"""An AVR's memories over ISP: reading, backing up to files, and flashing.

Flashing always backs the chip up first: an erase takes the EEPROM (its settings) as well.
"""
import os
import time

from . import ihex
from .isp_avr import ISPError
from .leds import WRITING

STEP = 256   # bytes read per generator step, so the screen keeps moving
FW_TEXT = b"SpaceUnicorn fw "
BIGGEST = 8 << 10   # flash of the largest chip here, for looking at a file with none connected
BACKUP, ERASE, WRITE, VERIFY, DONE = range(5)   # stages of AVR.run()


def backup_folders():
    """Where backups go, best first: the SD card when one is mounted, then the app's own folder."""
    tail = "/firmware/backups"
    folders = [(__file__.rsplit("/", 1)[0] if "/" in __file__ else "") + tail]
    try:
        os.listdir("/sdcard")
        folders.insert(0, "/sdcard" + tail)
    except OSError:
        pass
    return folders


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
    return ["%d bytes to flash" % (hi - lo), firmware_name(image) or "unknown firmware"]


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
        load(path, self.target.flash_size)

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

    def run(self, path, folders, stamp):
        """Generator yielding (stage, fraction): back up, erase, write, verify, DONE. Blue is lit
        while the chip is being changed; stopping between ERASE and VERIFY leaves it half written."""
        t = self.target
        image = load(path, t.flash_size)[0]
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
                    yield WRITE, (a + page) / t.flash_size
            self.here()
        finally:
            self.leds.hold(WRITING, False)
        for a in range(0, t.flash_size, STEP):
            got = self.read_flash(a, STEP)
            if got != bytes(image[a:a + STEP]):
                self.here()
                k = [g == w for g, w in zip(got, image[a:a + STEP])].index(False)
                raise ISPError("Verify failed at %04X" % (a + k))
            yield VERIFY, (a + STEP) / t.flash_size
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
