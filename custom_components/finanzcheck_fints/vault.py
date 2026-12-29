"""Verschlüsselte PIN-Ablage (nur wenn bewusst eingeschaltet).

Der Schlüssel liegt in Home Assistant selbst (.storage). Das schützt nur vor zufälligem Mitlesen, nicht vor jemandem, der alle
Dateien oder ein lesbares Backup hat.
"""
from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken

from .const import DOMAIN


def encrypt(key: str, pin: str) -> str:
    return Fernet(key.encode()).encrypt(pin.encode()).decode()


def decrypt(key: str, token: str) -> str | None:
    try:
        return Fernet(key.encode()).decrypt(token.encode()).decode()
    except (InvalidToken, ValueError):
        return None


async def async_get_key(hass) -> str:
    from homeassistant.helpers.storage import Store

    store = Store(hass, 1, f"{DOMAIN}.key", private=True)
    data = await store.async_load()
    if not data:
        data = {"key": Fernet.generate_key().decode()}
        await store.async_save(data)
    return data["key"]
