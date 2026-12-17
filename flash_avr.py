"""Reading an AVR's memories over ISP, and backing them up to files.

Reading only so far; erase and program come next (plans/AVR_ISP.md, step 3).
"""
import os

from . import ihex
from .isp_avr import ISPError

STEP = 256   # bytes read per generator step, so the screen keeps moving
FW_TEXT = b"SpaceUnicorn fw "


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
        self.isp, self.target, self.fuses = link.isp, link.target, link.fuses

    def read_flash(self, addr, n):
        cmd = self.isp.cmd   # bytes are in words: low byte 0x20, high byte 0x28, at the word address
        return bytes([cmd(0x28 if a & 1 else 0x20, a >> 9, a >> 1 & 0xFF) & 0xFF
                      for a in range(addr, addr + n)])

    def read_eeprom(self, addr, n):
        cmd = self.isp.cmd
        return bytes([cmd(0xA0, a >> 8, a & 0xFF) & 0xFF for a in range(addr, addr + n)])

    def check(self):
        """A chip that came loose or lost step reads as plausible rubbish: ask who it is again."""
        if self.isp.signature() != self.target.signature:
            raise ISPError("Lost the chip: check the lead")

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
                    self.check()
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
