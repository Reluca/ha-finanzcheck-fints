"""Einrichtung und Optionen."""
from __future__ import annotations

import hashlib

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.selector import (
    SelectSelector, SelectSelectorConfig, TextSelector, TextSelectorConfig, TextSelectorType,
)

from . import pins, vault
from .bank import Bank, BankError, account_label
from .const import (
    CONF_ACCOUNTS, CONF_BLZ, CONF_DAYS, CONF_INTERVAL, CONF_MECHANISM, CONF_MEDIUM, CONF_PIN, CONF_PIN_ENC,
    CONF_PRODUCT_ID, CONF_SET_BALANCES, CONF_STORE_PIN, CONF_URL, CONF_USER, DEFAULT_DAYS, DEFAULT_URL, DOMAIN, INTERVALS,
)

PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
INTERVAL = SelectSelector(SelectSelectorConfig(options=list(INTERVALS), translation_key="interval"))
DAYS = vol.All(vol.Coerce(int), vol.Range(min=1, max=90))


def behaviour_fields(current: dict) -> dict:
    return {
        vol.Required(CONF_STORE_PIN, default=current.get(CONF_STORE_PIN, False)): cv.boolean,
        vol.Required(CONF_INTERVAL, default=current.get(CONF_INTERVAL, "0")): INTERVAL,
        vol.Required(CONF_DAYS, default=current.get(CONF_DAYS, DEFAULT_DAYS)): DAYS,
        vol.Required(CONF_SET_BALANCES, default=current.get(CONF_SET_BALANCES, False)): cv.boolean,
    }


class FintsConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._data: dict = {}
        self._pin = ""
        self._bank: Bank | None = None
        self._task = None
        self._error: str | None = None
        self._mechanisms: dict[str, str] = {}
        self._media: list[str] = []
        self._accounts: list[dict] = []
        self._names: dict[str, str] = {}

    @staticmethod
    @callback
    def async_get_options_flow(entry):
        return FintsOptionsFlow()

    async def async_step_user(self, user_input=None):
        if user_input is not None:
            self._pin = user_input.pop(CONF_PIN)
            self._data = {k: v.strip() for k, v in user_input.items()}
            unique = hashlib.sha256(f"{self._data[CONF_BLZ]}|{self._data[CONF_USER]}".encode()).hexdigest()[:16]
            await self.async_set_unique_id(unique)
            self._abort_if_unique_id_configured()
            if not self._data[CONF_URL].startswith("https://"):
                return self._user_form({CONF_URL: "https_required"})
            self._error = None
            return await self.async_step_connect()
        return self._user_form({"base": self._error} if self._error else {})

    def _user_form(self, errors):
        d = self._data
        return self.async_show_form(step_id="user", errors=errors, data_schema=vol.Schema({
            vol.Required(CONF_BLZ, default=d.get(CONF_BLZ, "")): str,
            vol.Required(CONF_USER, default=d.get(CONF_USER, "")): str,
            vol.Required(CONF_PIN): PASSWORD,
            vol.Required(CONF_URL, default=d.get(CONF_URL, DEFAULT_URL)): str,
            vol.Required(CONF_PRODUCT_ID, default=d.get(CONF_PRODUCT_ID, "")): str,
        }))

    async def _progress(self, step: str, job, next_step: str):
        """Bankzugriff mit Fortschrittsanzeige; bei Fehler zurück zur Eingabe."""
        if self._task is None:
            async def _run() -> None:
                await self.hass.async_add_executor_job(job)

            self._task = self.hass.async_create_task(_run())
        if not self._task.done():
            return self.async_show_progress(step_id=step, progress_action=step, progress_task=self._task)
        task, self._task = self._task, None
        try:
            task.result()
        except BankError as err:
            self._error = err.code
            next_step = "user"
        return self.async_show_progress_done(next_step_id=next_step)

    async def async_step_connect(self, user_input=None):
        def _connect():
            d = self._data
            self._bank = Bank(d[CONF_BLZ], d[CONF_USER], self._pin, d[CONF_URL], d[CONF_PRODUCT_ID])
            self._mechanisms = self._bank.tan_mechanisms()

        return await self._progress("connect", _connect, "mechanism")

    async def async_step_mechanism(self, user_input=None):
        if user_input is not None:
            self._data[CONF_MECHANISM] = user_input[CONF_MECHANISM]
            return await self.async_step_media()
        return self.async_show_form(step_id="mechanism", data_schema=vol.Schema({
            vol.Required(CONF_MECHANISM, default=next(iter(self._mechanisms), None)): vol.In(self._mechanisms)}))

    async def async_step_media(self, user_input=None):
        def _media():
            self._bank.select_mechanism(self._data[CONF_MECHANISM])
            self._media = self._bank.tan_media()

        return await self._progress("media", _media, "medium")

    async def async_step_medium(self, user_input=None):
        if user_input is not None:
            self._data[CONF_MEDIUM] = user_input[CONF_MEDIUM]
        elif len(self._media) > 1:
            return self.async_show_form(step_id="medium", data_schema=vol.Schema({
                vol.Required(CONF_MEDIUM): vol.In(self._media)}))
        elif self._media:
            self._data[CONF_MEDIUM] = self._media[0]
        return await self.async_step_login()

    async def async_step_login(self, user_input=None):
        def _login():
            self._bank.select_medium(self._data.get(CONF_MEDIUM))
            with self._bank.session(wait=True):
                self._accounts = self._bank.accounts()
            self._names = self._bank.account_names()

        return await self._progress("login", _login, "accounts")

    async def async_step_accounts(self, user_input=None):
        errors = {}
        labels = {a["iban"]: account_label(a, self._names) for a in self._accounts}
        if user_input is not None:
            chosen = user_input[CONF_ACCOUNTS]
            if chosen:
                self._data[CONF_ACCOUNTS] = [a for a in self._accounts if a["iban"] in chosen]
                return await self.async_step_behaviour()
            errors["base"] = "no_account"
        return self.async_show_form(step_id="accounts", errors=errors, data_schema=vol.Schema({
            vol.Required(CONF_ACCOUNTS, default=[]): cv.multi_select(labels)}))

    async def async_step_behaviour(self, user_input=None):
        if user_input is None:
            return self.async_show_form(step_id="behaviour", data_schema=vol.Schema(behaviour_fields({})))
        data = dict(self._data)
        if user_input[CONF_STORE_PIN]:
            data[CONF_PIN_ENC] = vault.encrypt(await vault.async_get_key(self.hass), self._pin)
        # PIN für diesen Lauf im Arbeitsspeicher bereitlegen, bevor der Eintrag geladen wird
        title = f"FinTS …{self._data[CONF_ACCOUNTS][0]['iban'][-4:]}"  # nie Teile des Anmeldenamens
        entry_result = self.async_create_entry(title=title, data=data, options=user_input)
        self.hass.data.setdefault(DOMAIN, {}).setdefault("new", {})[self.unique_id] = self._pin
        return entry_result


class FintsOptionsFlow(config_entries.OptionsFlow):
    def __init__(self) -> None:
        self._task = None
        self._error: str | None = None
        self._accounts: list[dict] = []
        self._names: dict[str, str] = {}

    async def async_step_init(self, user_input=None):
        return self.async_show_menu(step_id="init", menu_options=["settings", "accounts"])

    async def async_step_accounts(self, user_input=None):
        """Konten nachträglich wählen: dafür wird die Kontoliste neu bei der Bank geholt."""
        manager = getattr(self.config_entry, "runtime_data", None)
        if manager is None or self.config_entry.entry_id not in pins(self.hass):
            return self.async_abort(reason="pin_needed")
        if self._task is None:
            async def _load() -> None:
                self._accounts, self._names = await manager.async_list_accounts()

            self._task = self.hass.async_create_task(_load())
        if not self._task.done():
            return self.async_show_progress(step_id="accounts", progress_action="login", progress_task=self._task)
        try:
            self._task.result()
        except BankError as err:
            self._error = err.code
            return self.async_show_progress_done(next_step_id="failed")
        return self.async_show_progress_done(next_step_id="choose")

    async def async_step_failed(self, user_input=None):
        return self.async_abort(reason=self._error if self._error in ("pin", "locked", "connection", "approval_timeout", "registration") else "bank")

    async def async_step_choose(self, user_input=None):
        entry = self.config_entry
        errors = {}
        if user_input is not None:
            chosen = [a for a in self._accounts if a["iban"] in user_input[CONF_ACCOUNTS]]
            if chosen:
                self.hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_ACCOUNTS: chosen})
                return self.async_create_entry(title="", data=dict(entry.options))
            errors["base"] = "no_account"
        labels = {a["iban"]: account_label(a, self._names) for a in self._accounts}
        current = [a["iban"] for a in entry.data[CONF_ACCOUNTS] if a["iban"] in labels]
        return self.async_show_form(step_id="choose", errors=errors, data_schema=vol.Schema({
            vol.Required(CONF_ACCOUNTS, default=current): cv.multi_select(labels)}))

    async def async_step_settings(self, user_input=None):
        entry = self.config_entry
        errors = {}
        if user_input is not None:
            entered = user_input.pop(CONF_PIN, None)
            pin = entered or pins(self.hass).get(entry.entry_id)
            data = {k: v for k, v in entry.data.items() if k != CONF_PIN_ENC}  # Abschalten löscht die gespeicherte PIN
            if user_input[CONF_STORE_PIN] and not pin:
                errors[CONF_PIN] = "pin_needed"
            else:
                if pin:
                    pins(self.hass)[entry.entry_id] = pin
                manager = getattr(entry, "runtime_data", None)
                if entered and manager:  # neu eingegebene PIN: Sperre nach Ablehnung aufheben
                    manager.data["rejected"] = False
                    await manager.store.async_save(manager.data)
                if user_input[CONF_STORE_PIN]:
                    data[CONF_PIN_ENC] = vault.encrypt(await vault.async_get_key(self.hass), pin)
                self.hass.config_entries.async_update_entry(entry, data=data, options=user_input)
                self.hass.config_entries.async_schedule_reload(entry.entry_id)
                return self.async_create_entry(title="", data=user_input)
        fields = behaviour_fields(dict(entry.options))
        fields[vol.Optional(CONF_PIN)] = PASSWORD
        return self.async_show_form(step_id="settings", errors=errors, data_schema=vol.Schema(fields))
