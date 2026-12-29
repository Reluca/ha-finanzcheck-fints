"""FinanzCheck FinTS: Umsätze und Salden per FinTS abrufen (nur Lesen) und an FinanzCheck übergeben."""
from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

import voluptuous as vol
from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import vault
from .bank import Bank, BankError, collect
from .const import (
    CONF_ACCOUNTS, CONF_BLZ, CONF_DAYS, CONF_INTERVAL, CONF_MECHANISM, CONF_MEDIUM, CONF_PIN_ENC, CONF_PRODUCT_ID,
    CONF_SET_BALANCES, CONF_STORE_PIN, CONF_URL, CONF_USER, DEFAULT_DAYS, DOMAIN, INTERVALS, SOURCE,
)

_LOGGER = logging.getLogger(__name__)
PLATFORMS = ["button", "sensor"]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

FETCH_SCHEMA = vol.Schema({
    vol.Optional("entry_id"): cv.string,
    vol.Optional("days"): vol.All(vol.Coerce(int), vol.Range(min=1, max=400)),
    vol.Optional("dry_run", default=True): cv.boolean,
    vol.Optional("notify", default=True): cv.boolean,  # False: der Aufrufer zeigt das Ergebnis selbst
})

TEXTS = {
    "de": {
        "title": "FinanzCheck FinTS",
        "approve": "Bitte gib den Abruf jetzt in deiner Banking-App frei.",
        "done": "Abruf fertig: {neu} neue Umsätze, {dup} bereits vorhanden.",
        "unknown": " Nicht in FinanzCheck angelegt (Kontonummer fehlt): {konten}. Die volle IBAN steht im Fenster beim Abruf im Reiter Import.",
        "unsupported": " Von der Bank nicht geliefert: {konten}.",
        "approval_required": "Die Bank verlangt eine Freigabe. Bitte den Abruf von Hand starten.",
        "approval_timeout": "Keine Freigabe erhalten. Bitte den Abruf erneut starten.",
        "tan_unsupported": "Dieses TAN-Verfahren wird nicht unterstützt (nur Freigabe in der App).",
        "pin": "Die Bank hat die Anmeldung abgelehnt. Die PIN wurde verworfen, bitte neu eingeben.",
        "locked": "Der Zugang ist bei der Bank vorübergehend gesperrt. Die PIN wurde verworfen.",
        "registration": "Die Bank kennt die Registrierungsnummer nicht (9078). Neue Nummern werden erst mit Verzögerung übernommen.",
        "connection": "Keine sichere Verbindung zur Bank (nicht erreichbar oder Zertifikat ungültig, etwa durch einen Proxy).",
        "bank": "Der Abruf ist fehlgeschlagen.",
    },
    "en": {
        "title": "FinanzCheck FinTS",
        "approve": "Please approve the request in your banking app now.",
        "done": "Fetch finished: {neu} new transactions, {dup} already present.",
        "unknown": " Not set up in FinanzCheck (account number missing): {konten}. The full IBAN is shown in the window when fetching from the Import tab.",
        "unsupported": " Not delivered by the bank: {konten}.",
        "approval_required": "The bank requires an approval. Please start the fetch manually.",
        "approval_timeout": "No approval received. Please start the fetch again.",
        "tan_unsupported": "This TAN method is not supported (app approval only).",
        "pin": "The bank rejected the login. The PIN was discarded, please enter it again.",
        "locked": "Access is temporarily locked by the bank. The PIN was discarded.",
        "registration": "The bank does not know the registration number (9078). New numbers take a while to be taken over.",
        "connection": "No secure connection to the bank (not reachable or invalid certificate, e.g. caused by a proxy).",
        "bank": "The fetch failed.",
    },
}


def texts(hass: HomeAssistant) -> dict[str, str]:
    return TEXTS["de" if str(hass.config.language).startswith("de") else "en"]


def pins(hass: HomeAssistant) -> dict[str, str]:
    """PINs nur im Arbeitsspeicher, je Eintrag. Überlebt das Neuladen eines Eintrags, nicht den Neustart."""
    return hass.data.setdefault(DOMAIN, {}).setdefault("pins", {})


def issue_id(entry_id: str) -> str:
    return f"pin_required_{entry_id}"


class Manager:
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass, self.entry = hass, entry
        self.lock = asyncio.Lock()
        self.store: Store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}", private=True)
        self.data: dict = {}
        self.state = "idle"

    @property
    def signal(self) -> str:
        return f"{DOMAIN}_{self.entry.entry_id}"

    @callback
    def set_state(self, state: str) -> None:
        self.state = state
        async_dispatcher_send(self.hass, self.signal)

    @callback
    def notify(self, message: str) -> None:
        persistent_notification.async_create(self.hass, message, texts(self.hass)["title"], self.signal)

    @callback
    def ask_for_pin(self) -> None:
        self.set_state("pin_required")
        ir.async_create_issue(
            self.hass, DOMAIN, issue_id(self.entry.entry_id), is_fixable=True, severity=ir.IssueSeverity.WARNING,
            translation_key="pin_required", translation_placeholders={"name": self.entry.title},
            data={"entry_id": self.entry.entry_id},
        )

    async def async_load(self) -> None:
        self.data = await self.store.async_load() or {}
        entry_id = self.entry.entry_id
        fresh = self.hass.data.get(DOMAIN, {}).get("new", {}).pop(self.entry.unique_id, None)
        if fresh:
            pins(self.hass)[entry_id] = fresh
        if entry_id not in pins(self.hass) and self.entry.data.get(CONF_PIN_ENC) and not self.data.get("rejected"):
            pin = vault.decrypt(await vault.async_get_key(self.hass), self.entry.data[CONF_PIN_ENC])
            if pin:
                pins(self.hass)[entry_id] = pin
        if entry_id in pins(self.hass):
            ir.async_delete_issue(self.hass, DOMAIN, issue_id(entry_id))
        else:
            self.ask_for_pin()

    async def async_set_pin(self, pin: str) -> None:
        pins(self.hass)[self.entry.entry_id] = pin
        self.data["rejected"] = False
        await self.store.async_save(self.data)
        if self.entry.options.get(CONF_STORE_PIN):
            token = vault.encrypt(await vault.async_get_key(self.hass), pin)
            self.hass.config_entries.async_update_entry(self.entry, data={**self.entry.data, CONF_PIN_ENC: token})
        ir.async_delete_issue(self.hass, DOMAIN, issue_id(self.entry.entry_id))
        self.set_state("idle")

    async def _discard_pin(self) -> None:
        """Nach abgelehnter PIN nie automatisch wiederholen (Sperrgefahr)."""
        pins(self.hass).pop(self.entry.entry_id, None)
        self.data["rejected"] = True
        data = {k: v for k, v in self.entry.data.items() if k != CONF_PIN_ENC}
        self.hass.config_entries.async_update_entry(self.entry, data=data)
        self.ask_for_pin()

    def _make_bank(self, pin: str) -> Bank:
        cfg = self.entry.data
        state = bytes.fromhex(self.data["client"]) if self.data.get("client") else None
        bank = Bank(cfg[CONF_BLZ], cfg[CONF_USER], pin, cfg[CONF_URL], cfg[CONF_PRODUCT_ID], state)
        if not state:
            bank.tan_mechanisms()
        bank.select_mechanism(cfg[CONF_MECHANISM])
        bank.select_medium(cfg.get(CONF_MEDIUM))
        return bank

    async def async_list_accounts(self) -> tuple[list[dict], dict[str, str]]:
        """Alle Konten des Zugangs für die Optionen. Wirft BankError; bei abgelehnter PIN wird sie verworfen."""
        pin = pins(self.hass)[self.entry.entry_id]

        def _list():
            bank = self._make_bank(pin)
            with bank.session(wait=True):
                accounts = bank.accounts()
            names = bank.account_names()
            return accounts, names, bank.state().hex()

        async with self.lock:
            try:
                accounts, names, client = await self.hass.async_add_executor_job(_list)
            except BankError as err:
                if err.code in ("pin", "locked"):
                    await self._discard_pin()
                raise
            self.data["client"] = client
            await self.store.async_save(self.data)
        return accounts, names

    def _run_bank(self, pin: str, days: int, wait: bool, notify: bool):
        """Im Executor-Thread: anmelden, abrufen, Sitzungszustand zurückgeben."""
        cfg = self.entry.data
        bank = self._make_bank(pin)

        @callback
        def _waiting() -> None:
            self.set_state("waiting_approval")
            if notify:
                self.notify(texts(self.hass)["approve"])

        accounts, unsupported = collect(bank, cfg[CONF_ACCOUNTS], days, dt_util.now().date(), wait,
                                        lambda: self.hass.loop.call_soon_threadsafe(_waiting))
        return accounts, unsupported, bank.state().hex()

    async def async_fetch(self, days: int | None = None, dry_run: bool = False, interactive: bool = True,
                          notify: bool = True) -> dict:
        text = texts(self.hass)
        if self.lock.locked():
            raise HomeAssistantError("Ein Abruf läuft bereits / a fetch is already running")
        async with self.lock:
            pin = pins(self.hass).get(self.entry.entry_id)
            if not pin:
                self.ask_for_pin()
                raise HomeAssistantError("PIN fehlt (siehe Reparaturen) / PIN missing (see Repairs)")
            if not self.hass.services.has_service("finanzcheck", "import_transactions"):
                raise HomeAssistantError("FinanzCheck mit Dienst import_transactions fehlt / service missing")
            self.data["last_run"] = dt_util.utcnow().isoformat()
            await self.store.async_save(self.data)
            self.set_state("running")
            try:
                accounts, unsupported, client = await self.hass.async_add_executor_job(
                    self._run_bank, pin, days or self.entry.options.get(CONF_DAYS, DEFAULT_DAYS), interactive, notify)
                self.data["client"] = client
                await self.store.async_save(self.data)
                result = await self.hass.services.async_call(
                    "finanzcheck", "import_transactions",
                    {"version": 1, "source": SOURCE, "accounts": accounts, "dry_run": dry_run,
                     "set_balances": self.entry.options.get(CONF_SET_BALANCES, False)},
                    blocking=True, return_response=True,
                )
            except BankError as err:
                _LOGGER.warning("Abruf fehlgeschlagen: %s %s", err.code, err.detail)
                message = text.get(err.code, text["bank"])
                if err.code in ("pin", "locked"):
                    await self._discard_pin()
                else:
                    self.set_state("approval_required" if err.code.startswith("approval") else "error")
                if notify:
                    self.notify(message)
                raise HomeAssistantError(f"{message} [{err.code} {err.detail}]".strip()) from None
            except Exception:
                self.set_state("error")
                raise
            self.data.update({"last_success": dt_util.utcnow().isoformat(), "last_new": result.get("neu", 0)})
            await self.store.async_save(self.data)
            self.set_state("ok")
            message = text["done"].format(neu=result.get("neu", 0), dup=result.get("duplikate", 0))
            if result.get("unbekannte_konten"):
                message += text["unknown"].format(konten=", ".join(result["unbekannte_konten"]))
            if unsupported:
                message += text["unsupported"].format(konten=", ".join(unsupported))
            if notify and (interactive or result.get("neu") or result.get("unbekannte_konten")):
                self.notify(message)
            return {**result, "nicht_geliefert": unsupported}

    async def async_scheduled(self, _now=None) -> None:
        hours = INTERVALS.get(str(self.entry.options.get(CONF_INTERVAL, "0")), 0)
        if not hours or self.lock.locked() or self.entry.entry_id not in pins(self.hass):
            return
        last = dt_util.parse_datetime(self.data.get("last_run") or "")
        if last and dt_util.utcnow() - last < timedelta(hours=hours):
            return
        try:
            await self.async_fetch(interactive=False)
        except HomeAssistantError:
            pass  # bereits gemeldet; nächster Versuch erst nach Ablauf des Abstands


async def async_setup(hass: HomeAssistant, config) -> bool:
    async def fetch(call: ServiceCall):
        if call.context.user_id:
            user = await hass.auth.async_get_user(call.context.user_id)
            if user is None or not user.is_admin:
                raise Unauthorized()
        entries = hass.config_entries.async_loaded_entries(DOMAIN)
        if call.data.get("entry_id"):
            entries = [e for e in entries if e.entry_id == call.data["entry_id"]]
        if len(entries) != 1:
            raise HomeAssistantError("Bitte genau einen Bankzugang wählen (entry_id) / choose one entry")
        return await entries[0].runtime_data.async_fetch(call.data.get("days"), call.data["dry_run"], notify=call.data["notify"])

    hass.services.async_register(DOMAIN, "fetch", fetch, schema=FETCH_SCHEMA, supports_response=SupportsResponse.OPTIONAL)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    manager = Manager(hass, entry)
    await manager.async_load()
    entry.runtime_data = manager
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(async_call_later(hass, 300, manager.async_scheduled))
    entry.async_on_unload(async_track_time_interval(hass, manager.async_scheduled, timedelta(minutes=15)))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    pins(hass).pop(entry.entry_id, None)
    ir.async_delete_issue(hass, DOMAIN, issue_id(entry.entry_id))
    await Store(hass, 1, f"{DOMAIN}.{entry.entry_id}", private=True).async_remove()
