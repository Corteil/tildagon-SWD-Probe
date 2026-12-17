# SWD Programmer: an AVR ISP mode

Plan, 2026-12-16. **Step 1 done 2026-12-17:** Pin check and Connect on the dev Space Unicorn gave signature 1E 93 0B, fuses E2 / DF / FF, lock FF.
**Step 2 done 2026-12-17:** the backup's flash file equals firmware 3.0's `main.hex` over all 8192 bytes.
**Step 3 flashing done 2026-12-17:** firmware 2.2, then 3.0, flashed from the badge; a backup after each equals its hex file over
all 8192 bytes, and `test_registers.py` passes 164/164 with the board back in a slot. Still to see: the failed pattern on the
real LEDs.
**Step 4 fuses done 2026-12-17:** the brown-out preset (E2 / DD / FF) written from the badge, and the chip ran on afterwards. SWD checked again on a Tiny2040 (Pin check, Connect). Still to try: Back up → Restore on the chip.

Found in that backup: EEPROM byte 0, the firmware's "settings are valid" marker, was C5 instead of 5E, and
byte 0x0EF was FE. The Space Unicorn runs with brown-out detection off (high fuse DF), which is known to let
an AVR damage its EEPROM as power falls. Step 4 has presets with high fuse **DD** (2.7 V; Brian, 2026-12-17: yes).

**Goal:** flash, verify and back up an ATtiny85 from the badge, with no Atmel-ICE: first of all the
Space Unicorn hexpansion's firmware, which can't be updated any other way today.

## 1. Why the SWD code can't do it as it is

- SWD is ARM-only. The ATtiny85 is programmed over **AVR serial programming (ISP)**: RESET held
  low, then 4-byte commands clocked out on SCK/MOSI with replies on MISO, SPI mode 0.
- The Space Unicorn's edge connector carries only SDA, SCL, 3V3 and GND (checked in its PCB file:
  every HS and LS pin is unconnected). RESET (PB5) and MISO (PB1, the heartbeat LED line) only reach
  its 6-pin ISP header **J2**. So the badge has to reach J2 by wires from a proto hexpansion, as the
  app already does for SWD targets.

## 2. Wiring

**Uses the SWD proto hexpansion as built, unchanged.** Its 10-pin right-angle header (from Brian's
notebook drawing, 2026-12-17, left to right with the LEDs on the left; reading confirmed by Brian):

| Header pin | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 |
|------------|---|---|---|---|---|---|---|---|---|----|
| Signal | GND | HS_F | HS_G | GND | 3V3 | SCL | SDA | HS_H | HS_I | GND |

LEDs: LS_C, LS_A, LS_B down the left, power LED on the right.

An ISP lead is **six female-to-female jumpers** from this header to the Space Unicorn's ISP header
J2 (2×3, the standard AVR layout). Each signal keeps the direction it has for SWD:

| Proto header | SWD use today | Direction | ISP use | J2 pin | ATtiny85 |
|--------------|---------------|-----------|---------|--------|----------|
| 2 HS_F | SWCLK | badge → | **SCK** | 3 | PB2 |
| 3 HS_G | SWDIO | both (out for ISP) | **MOSI** | 4 | PB0 |
| 8 HS_H | UART: the badge transmits | badge → | **RESET** | 5 | PB5 |
| 9 HS_I | UART: the badge listens | → badge | **MISO** | 1 | PB1 |
| 5 3V3 | (unused for SWD) | badge → | **VCC** | 2 | VCC |
| 1, 4 or 10 GND | GND | | **GND** | 6 | GND |

**Leave header pins 6 (SCL) and 7 (SDA) unconnected.** They are the proto slot's own I²C bus, on
the badge's mux: on J2 they would put the badge's I²C on the ATtiny's SCK and MOSI.

J2 as seen from above (pin 1 marked on the board):

```
 MISO 1  2 VCC
  SCK 3  4 MOSI
  RST 5  6 GND
```

The proto board stays as it is: SWD targets plug onto the same header pins with their own jumpers.
Pin check (§4) tests HS_H/HS_I both ways round, as the Serial tile's swap does, so a crossed pair
is a setting, not a rewire.

**Power for the ATtiny, two options:**

- **A. Header pin 5 (3V3) → J2 pin 2, with the Space Unicorn out of the badge's slot**
  (recommended; no new wire on the proto board, it is already on the header). SCK and MOSI are the
  Space Unicorn's I²C lines: in a slot, the badge's I²C traffic to it (the Space Unicorn app polls
  every 50 ms) lands on them. That is what made the Atmel-ICE fail verification at random bytes on
  2026-12-16 until the badge was held in the REPL. Out of the slot nothing else drives those lines.
  The ATtiny alone draws a few mA; the strip's 5 V (J3/J4) isn't needed to flash. The SWD guide's
  "the badge does not power the target" stays true for SWD: the 3V3 jumper is only for ISP.
- **B. Leave the Space Unicorn in its slot, no extra wire.** The I²C lines only reach it through the
  badge's mux when its port is selected, and the Space Unicorn app stops talking to the strip while
  another app holds its LED lease. So the ISP mode could take the lease (`led_owner`) before
  flashing and hand it back after. Not proven quiet (file reads from its EEPROM app, other apps):
  try it after A works, with verify catching any upset.

The M24C16 EEPROM on the same SDA/SCL lines stays quiet: ISP changes MOSI only while SCK is low, so
it never makes an I²C START or STOP. (Same as with the Atmel-ICE, which never disturbed it.)

The proto's three LEDs say what ISP mode is doing; see §2a.

## 2a. The LEDs

The proto board's LEDs (`leds.py`): **LS_A green**, **LS_B blue**, **LS_C white**, wired from 3V3 to
the pin, so a pin driven low lights them. In SWD mode they mean serial TX, serial RX and SWD activity.
In ISP mode there is no serial link, so green and blue get ISP meanings, and you can tell what is
happening without looking at the badge's screen:

| LED | ISP mode | Why it matters |
|-----|----------|----------------|
| **Green** (LS_A), at 5% | **Steady** while the chip is held in programming mode (RESET low). Off when it is released and running its own firmware. | While green is on the Space Unicorn's own firmware is stopped. |
| **Blue** (LS_B) | **Steady** while flash, EEPROM or fuses are being erased or written. | **Don't unplug while blue is on.** Reading and verifying leave it off. |
| **White** (LS_C) | **Flickers** with ISP traffic, as it does for SWD. | Shows the link is alive during long reads. |
| All three | **Lit in turn** by Pin check, as today. | Checks the LEDs themselves. |

The end of every write or verify is shown on all three for about 2 s, then they go dark:

| Pattern | Means |
|---------|-------|
| **Green blinks 3 times** | Done, verified. |
| **All three blink fast together** | Failed: no reply, wrong signature, verify mismatch, or a refused fuse. The badge's screen says which. |

How, within the LEDs' limits: they sit behind the badge's I²C port expander, so a change takes
about a millisecond and must never happen inside the bit-banging. Today's `Leds` only has timed
pulses. ISP mode adds to `leds.py`:

- `hold(led, on)`: a steady state that stays until changed (green and blue), set **between**
  commands: green when `enter()` succeeds and off in `leave()`; blue around each erase, page write
  and fuse write (page writes already wait ≥ 4.5 ms, so the extra millisecond costs nothing).
- `pulse(LS_C)` once per page or per read block, not per byte, as SWD does per transfer, so the
  white flicker doesn't slow the link.
- `show(pattern)`: the done/failed patterns, run from `service()` in the frame loop, so they never
  delay the flash.
- `off()` on leaving ISP mode, and the SWD meanings back when the link type is SWD again.

If the expander write fails (it shares the badge's I²C), the LEDs just miss a change; they never
stop a flash.


## 3. The protocol (ATtiny85 datasheet, "Serial Programming")

Every command is 4 bytes; the reply is the 4th byte unless noted. **Check each line against the
datasheet's serial programming instruction table before coding**; these are from memory.

| Step | Bytes | Notes |
|------|-------|-------|
| Enter | RESET low, SCK low, wait 20 ms, `AC 53 00 00` | 3rd byte echoes `53` when in sync; if not, pulse RESET and retry (up to 32 times) |
| Signature | `30 00 0a 00`, a = 0, 1, 2 | ATtiny85: `1E 93 0B` (`avrdude` reads this) |
| Chip erase | `AC 80 00 00`, wait ≥ 9 ms | erases flash and EEPROM (EESAVE is off on the Space Unicorn) |
| Load page | low byte `40 00 aa dd`, high byte `48 00 aa dd` | aa = word within the 32-word page |
| Write page | `4C mm ll 00`, wait ≥ 4.5 ms or poll | word address of the page |
| Poll ready | `F0 00 00 xx` | bit 0 = busy |
| Read flash | low `20 mm ll xx`, high `28 mm ll xx` | |
| Read fuses | low `50 00 00 xx`, high `58 08 00 xx`, extended `50 08 00 xx`, lock `58 00 00 xx` | Space Unicorn: E2 / DF / FF, lock FF |
| Write fuses | low `AC A0 00 vv`, high `AC A8 00 vv`, extended `AC A4 00 vv` | guarded, see §5 |
| EEPROM | read `A0 00 aa xx`, write `C0 00 aa vv` | for backups and putting settings back |
| Leave | RESET high | the chip starts its firmware |

**Clock:** SCK must stay under a quarter of the chip's clock: under 2 MHz for a Space Unicorn
(8 MHz internal, fuse E2), under 250 kHz for a factory-fresh chip (1 MHz, CKDIV8). Bit-banging from
MicroPython lands near 100–200 kHz, safe for both. A speed setting as for SWD, default "safe".

**Time** (*estimate*): 4.2 KB of firmware = 66 pages × (64 load commands + write + wait) ≈ 17 k
commands ≈ 70 k bytes on the wire. At ~150 kbit/s that is about 4 s, plus 66 × 4.5 ms writes. Verify
about the same. Under 15 s in all.

## 4. Code

| File | What |
|------|------|
| `isp_avr.py` (new) | The ISP link: the four pins by GPIO register as `swd_rp2350.py` does (one array for the bit loop, viper/native), `enter()`, `cmd(a, b, c, d)`, `leave()`. Read-only commands first. |
| `flash_avr.py` (new) | `signature()`, `read_flash()`, `erase()`, `program(image)` (page by page, skips pages that are all `FF`), `verify(image)`, fuses and EEPROM. |
| `ihex.py` (new) | Intel HEX reader: data records, extended addresses, checksums; gives a byte image and the used range. avr-gcc's `main.hex` is what the Space Unicorn repo builds. |
| `targets.py` | Give each target a link type: `swd` (today's) or `isp`. Add `ATtiny85` (signature 1E 93 0B, 8 KB, 64-byte pages, 512 B EEPROM); ATtiny25/45 are the same family with smaller memories, easy to add once 85 works. |
| `filepicker.py` | `.hex` as well, for ISP targets; `describe()` gives the used range and the `SpaceUnicorn fw x.y` text when the image has it. |
| `tiles.py` | The tiles change with the link type (below). |
| `leds.py` | `hold()`, `show()` patterns and the ISP meanings (§2a); SWD meanings unchanged. |
| `pincheck.py` | ISP version: try Programming Enable on the expected pins, with HS_F/HS_G swapped and with HS_H/HS_I swapped, and report which answers. |

**Tiles in ISP mode:**

| Tile | ISP mode |
|------|----------|
| Connect | Enter programming mode, read the signature, name the chip, show the fuses and lock bits |
| Flash | Check the file fits and is for this chip (size, and the firmware text if any); **back up first** (flash + EEPROM to the SD card or badge flash, named with the signature and time); erase, program, verify, with the progress ring |
| Files | `.hex` and `.bin` |
| Memory | Flash and EEPROM, a screen at a time |
| Fuses (new) | Read and explain; write only from presets (§5) |
| Core, Serial | Hidden: no debug core, and the UART pins are taken |
| Settings | ISP speed, slot, Pin check |

## 5. Safety

- **Fuses only from presets**, each shown with what it changes and confirmed twice:
  - "Space Unicorn: 8 MHz" = E2 / DF / FF (what a new chip needs once);
  - "brown-out" = E2 / **DD** / FF: held in reset below 2.7 V, so a falling supply can't spoil the EEPROM;
  - "Space Unicorn + bootloader" = E2 / DF / **FE** (self-programming on; see the Space Unicorn's
    `plans/I2C_BOOTLOADER.md`).
  - Refuse any value that clears SPIEN or sets RSTDISBL or DWEN: those lock ISP out, and only a
    high-voltage programmer gets the chip back.
- **Backup before every erase**, kept until the user deletes it; "Restore backup" flashes it and puts
  the EEPROM back.
- Erase and write only after the signature matches the chosen target.
- Verify after programming; on a mismatch, say which address and leave the chip in programming mode
  so the user can retry without rewiring.
- Never flash a file bigger than the chip's flash, or one the checker couldn't read.

## 6. Tests

- **PC:** `ihex.py` against `main.hex` files from the Space Unicorn repo (byte image equals
  `avr-objcopy -O binary`); `flash_avr.py` against a fake chip that answers ISP commands
  (signature, page buffer, erase, fuses), including the "not in sync" retry and the refused fuses.
- **Badge, on the dev Space Unicorn**, with the Atmel-ICE as the reference:
  1. Read signature and fuses; compare with `avrdude`.
  2. Read the whole flash; compare with `avrdude -U flash:r`.
  3. Flash firmware 3.0, verify, then `avrdude` verify against the same `main.hex`.
  4. Put the Space Unicorn back in its slot: `test_registers.py` on the badge (164 tests) and the
     app's Firmware tile.
  5. Backup and restore round trip (including EEPROM: N_LEDS = 8 comes back).
  6. LEDs: green only while the chip is held, blue only during writes, white flicker during reads,
     the done and failed patterns; flash time with and without the LEDs differs by under 5%.

## 7. Work order

| Step | Work | Done when |
|------|------|-----------|
| 1 | `isp_avr.py` read-only: enter, signature, fuses; Pin check; green LED while in programming mode, white flicker | signature 1E 93 0B and fuses E2/DF/FF on the dev chip; green on only while held |
| 2 | `ihex.py`, read flash/EEPROM, backup to file | backup equals `avrdude`'s read |
| 3 | Erase, program, verify; Flash tile in ISP mode; blue while writing, done/failed patterns | firmware 3.0 flashed and passing `test_registers.py`; a deliberate verify failure (wrong file) shows the failed pattern |
| 4 | Fuses tile with presets and refusals; restore backup | E2/DF/FF written to a fresh chip from the badge |
| 4b | **Install the Space Unicorn bootloader** (Brian, 2026-12-17: yes): one action that backs up, flashes `full.hex` (bootloader + application), sets the "Space Unicorn + bootloader" fuse preset (EFUSE FE), verifies, and reads the bootloader's ID at 0x41 once the board is back in a slot | a stock board converted with a badge, the proto board and the lead; then updated over I²C |
| 5 | User guide section with the wiring table and a photo | — |

## 8. Open questions

- Power: option A (header 3V3 → J2, Space Unicorn out of its slot) or B (stay in the slot, take the
  LED lease), §2.
- ~~Six loose jumpers or a made-up lead?~~ **Made-up lead** with a 2×3 socket at the J2 end (Brian,
  2026-12-17: making it on 2026-12-18).
- ~~Where the firmware files live?~~ **The SD card when one is fitted, otherwise a folder in the app**
  (Brian, 2026-12-17). The Files tile opens on `/sd/firmware/` if it exists, else the app's own
  `firmware/` folder; backups go to the same place, in `backups/`.
