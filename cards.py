"""The SD cards, whatever their hexpansion's driver calls them."""
import os


def sd_cards():
    """Where the SD cards are mounted, by any driver: /sdcard, /sdcard_1, /sdcard_6_2 ..."""
    try:
        import vfs
        return sorted(m[1] for m in vfs.mount() if m[1].startswith("/sdcard"))
    except (ImportError, OSError):
        return []


def sd_folder(tail):
    """`tail` on the first card that has it, else on the first card; None with no card."""
    cards = sd_cards()
    for card in cards:
        try:
            os.listdir(card + tail)
            return card + tail
        except OSError:
            pass
    return cards[0] + tail if cards else None
