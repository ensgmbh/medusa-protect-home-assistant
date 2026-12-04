"""Disk-shaped test double for Home Assistant's public Store API."""

from copy import deepcopy


class MemoryStore:
    def __init__(self, hass, version, key, **options):
        self.hass = hass
        self.key = key
        self.version = version
        self.options = options
        if not hasattr(hass, "session_storage"):
            hass.session_storage = {}

    async def async_load(self):
        return deepcopy(self.hass.session_storage.get(self.key))

    async def async_save(self, data):
        if getattr(self.hass, "fail_session_save", False):
            raise OSError("storage unavailable")
        if not getattr(self.hass, "skip_session_save", False):
            self.hass.session_storage[self.key] = deepcopy(data)

    async def async_remove(self):
        self.hass.session_storage.pop(self.key, None)
