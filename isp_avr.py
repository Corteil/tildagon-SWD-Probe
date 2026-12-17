"""AVR serial programming (ISP) for an ATtiny, bit-banged from the badge.

ISP is SPI mode 0 with RESET held low: every command is four bytes out on MOSI, most significant
bit first, with four bytes coming back on MISO. The proto hexpansion's header carries it as built:
SCK = HS_F, MOSI = HS_G, RESET = HS_H, MISO = HS_I (see plans/AVR_ISP.md for the lead).

Read-only so far: programming mode, signature, fuses, lock bits. The commands were checked against
avrdude's table for the ATtiny85.
"""
from machine import Pin
from array import array
import micropython
import time

# Which HS pin (index 0..3 = HS_F..HS_I) carries (SCK, MOSI, RESET, MISO): the lead as designed
# first, then with one or both of its pairs crossed. Settings -> Lead picks one; Pin check finds it.
LEADS = (((0, 1, 2, 3), "normal"),
         ((1, 0, 2, 3), "F/G crossed"),
         ((0, 1, 3, 2), "H/I crossed"),
         ((1, 0, 3, 2), "both crossed"))
# Half-clock in us. SCK must stay under a quarter of the chip's clock: "safe" (about 100 kHz) suits a
# factory-fresh chip at 1 MHz, "fast" needs an 8 MHz one.
SPEEDS = ((4, "safe"), (1, "fast"))
SYNC_TRIES = 32   # as avrdude


class ISPError(Exception):
    pass


# Same ESP32-S3 GPIO registers as swd_rp2350.py (word indexes from 0x60004000), one array per link:
#   c[0] SCK mask  c[1] MOSI mask  c[2] MISO mask  c[3] busy-wait count per half clock
#   c[4] output set  c[5] output clear  c[6] input
@micropython.viper
def _xfer(c: ptr32, w: int) -> int:
    """Clock the 32 bits of w out, most significant first, and return the 32 that came back."""
    p = ptr32(0x60004000)
    sck = c[0]
    mosi = c[1]
    miso = c[2]
    dly = c[3]
    ts = c[4]
    tc = c[5]
    inn = c[6]
    v = 0
    i = 31
    while i >= 0:
        if (w >> i) & 1:
            p[ts] = mosi
        else:
            p[tc] = mosi
        d = 0
        while d < dly:
            d += 1
        p[ts] = sck
        d = 0
        while d < dly:
            d += 1
        v <<= 1
        if p[inn] & miso:   # the chip changes MISO on the falling edge, so it is steady here
            v |= 1
        p[tc] = sck
        i -= 1
    return v


class ISP:
    @classmethod
    def from_port(cls, port, delay_us=4, lead=0, drive=None):
        """On the proto hexpansion in a slot (1-6), through one of the LEADS."""
        from system.hexpansion.config import HexpansionConfig, _pin_mapping
        cfg = HexpansionConfig(port)
        hs = _pin_mapping[port]["hs"]
        order = LEADS[lead][0]
        return cls([cfg.pin[k] for k in order], [hs[k] for k in order], delay_us, drive)

    def __init__(self, pins, gpio, delay_us=4, drive=None):
        """pins and gpio: the machine.Pins and their GPIO numbers, as (SCK, MOSI, RESET, MISO)."""
        sck, mosi, _reset, miso = gpio
        if len({n >= 32 for n in (sck, mosi, miso)}) != 1:
            raise ValueError("SCK, MOSI and MISO must be in the same GPIO bank")
        regs = (2, 3, 15) if sck < 32 else (5, 6, 16)
        self._cfg = array("I", [1 << (sck & 31), 1 << (mosi & 31), 1 << (miso & 31), 0] + list(regs))
        self.sck, self.mosi, self.reset, self.miso = pins
        self.drive = Pin.DRIVE_2 if drive is None else drive   # DRIVE_2 is the ESP32's default
        self.delay_us = delay_us
        self.active = False   # True while the chip is held in programming mode
        self.activity = 0     # bumped per command; the UI turns this into the white LED

    @property
    def delay_us(self):
        return self._delay_us

    @delay_us.setter
    def delay_us(self, us):
        self._delay_us = us
        self._cfg[3] = us * 70   # ~15 ns per busy-wait iteration at 240 MHz

    def cmd(self, a, b, c, d=0):
        """One 4-byte command; returns the four bytes clocked back, as a 32-bit number."""
        self.activity += 1
        return _xfer(self._cfg, a << 24 | b << 16 | c << 8 | d) & 0xFFFFFFFF

    def enter(self, tries=SYNC_TRIES):
        """Hold RESET low and switch programming mode on. The chip echoes the command's second byte
        in the third; when it does not, a pulse on RESET starts it afresh."""
        self.miso.init(Pin.IN)
        self.sck.init(Pin.OUT, value=0, drive=self.drive)   # low before RESET falls
        self.mosi.init(Pin.OUT, value=0, drive=self.drive)
        self.reset.init(Pin.OUT, value=0, drive=self.drive)
        try:
            for _ in range(tries):
                self.reset.value(1)   # the chip may have been powered with SCK high: start clean
                time.sleep_us(100)
                self.reset.value(0)
                time.sleep_ms(25)
                if (self.cmd(0xAC, 0x53, 0) >> 8) & 0xFF == 0x53:
                    self.active = True
                    return
        except BaseException:
            self.leave()
            raise
        self.leave()
        raise ISPError("No reply: check lead and power")

    def leave(self):
        """Let go of every pin. The chip's own pull-up raises RESET, and its firmware starts."""
        for p in (self.sck, self.mosi, self.reset):
            p.init(Pin.IN, drive=Pin.DRIVE_2)
        self.miso.init(Pin.IN)
        self.active = False

    def signature(self):
        return bytes([self.cmd(0x30, 0, a) & 0xFF for a in range(3)])

    def fuses(self):
        """(low, high, extended, lock)"""
        return tuple([self.cmd(a, b, 0) & 0xFF
                      for a, b in ((0x50, 0x00), (0x58, 0x08), (0x50, 0x08), (0x58, 0x00))])
