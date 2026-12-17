"""Intel HEX files, as avr-gcc and avrdude write them. No badge imports.

read() checks every line and insists on the end-of-file record, so a file cut short by a pulled
card or a flat battery is refused rather than half used.
"""

REC = 16   # data bytes per line written


class HexError(Exception):
    pass


def read(path, size):
    """(image, start, end): a bytearray of `size` bytes, FF where the file says nothing, and the
    range the file covers (end is one past the last byte)."""
    image = bytearray(b"\xff" * size)
    lo, hi, base, ended, n = size, 0, 0, False, 0
    with open(path, "rb") as f:
        for line in f:
            n += 1
            line = line.strip()
            if not line:
                continue
            if ended:
                raise HexError("Data after the end, line %d" % n)
            try:
                if line[:1] != b":":
                    raise ValueError
                rec = bytes([int(line[i:i + 2], 16) for i in range(1, len(line), 2)])
                if len(rec) < 5 or len(rec) != rec[0] + 5:
                    raise ValueError
            except ValueError:
                raise HexError("Not a hex file, line %d" % n)
            if sum(rec) & 0xFF:
                raise HexError("Damaged hex file, line %d" % n)
            kind, data = rec[3], rec[4:-1]
            if kind == 0:
                a = base + (rec[1] << 8 | rec[2])
                if a + len(data) > size:
                    raise HexError("Too big for the chip")
                if data:
                    image[a:a + len(data)] = data
                    lo, hi = min(lo, a), max(hi, a + len(data))
            elif kind == 1:
                ended = True
            elif kind in (2, 4) and len(data) == 2:   # extended segment / linear address
                base = (data[0] << 8 | data[1]) << (4 if kind == 2 else 16)
            elif kind not in (3, 5):                  # 3 and 5: start address, no use to an AVR
                raise HexError("Not a hex file, line %d" % n)
    if not ended:
        raise HexError("Hex file is cut short")
    if hi == 0:
        raise HexError("File is empty")
    return image, lo, hi


def write(path, image):
    """Write image (under 64 KB) from address 0, leaving out the blank FF tail; blank reads back as
    FF anyway. One line is always written, so an empty chip still makes a valid file."""
    end = len(image)
    while end > REC and image[end - 1] == 0xFF:
        end -= 1
    with open(path, "w") as f:
        for a in range(0, end, REC):
            data = bytes(image[a:min(a + REC, end)])
            rec = bytes([len(data), a >> 8, a & 0xFF, 0]) + data
            f.write(":" + "".join(["%02X" % b for b in rec]) + "%02X\n" % (-sum(rec) & 0xFF))
        f.write(":00000001FF\n")
