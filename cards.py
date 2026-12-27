"""The SD cards: where they are, what to call them, and the one that this app saves to."""
try:
    from . import sdcards
    choice = sdcards.Choice("swd_card")
except ImportError:   # off the badge
    choice = None


def sd_cards():
    """Where the SD cards are mounted, the chosen one first: /sdcard, /sdcard_1, /sdcard_6_2 ..."""
    if choice is None:
        return []
    cards, card = choice.look()
    return sorted([c.path for c in cards], key=lambda p: (card is None or p != card.path, p))


def save_card():
    """The card to save to, or None: no card, or several with none chosen (the app asks before that)."""
    card = choice.look()[1] if choice else None
    return card.path if card else None


def place(path):
    """A path as the screen says it: "PHOTOS (6_1)/serial" for /sdcard_6_1/serial."""
    top, slash, rest = path[1:].partition("/")
    for c in choice.look()[0] if choice else ():
        if c.path == "/" + top:
            return c.title + slash + rest
    return path


def sd_folder(tail):
    """`tail` on the card to save to, or None."""
    card = save_card()
    return card + tail if card else None
