"""The shared buttons (inputs.py), one press for each frame, for the tiles."""
from .inputs import Inputs


class Keys:
    def __init__(self, app):
        self.inputs = Inputs(app)
        self._waiting = []
        self._key = None

    def next(self, delta):
        """Once a frame. A press that nothing takes in its frame is gone."""
        self._waiting += self.inputs.keys(delta)
        self._key = self._waiting.pop(0) if self._waiting else None

    def pressed(self, name):
        if self._key != name:
            return False
        self._key = None
        return True

    def held(self, name):
        return self.inputs.held(name)

    def typed(self):
        """A letter or digit from a keyboard, or None."""
        k = self._key
        return k.lower() if k and len(k) == 1 and k.isalnum() else None

    def clear(self):
        self._waiting, self._key = [], None


class NoKeys:
    """For the open tile while something else has the buttons: its own work goes on."""
    def pressed(self, name):
        return False

    held = pressed

    def typed(self):
        return None
