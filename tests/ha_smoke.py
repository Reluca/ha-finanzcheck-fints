"""Rauchtest in echtem Home Assistant mit simulierter Bank: Einrichtung, Abruf, PIN nach Neustart, Reparatur, Optionen.

Im HA-Container ausführen: python ha_smoke.py <Ordner custom_components>   (nutzt einen eigenen, leeren Konfigordner)
"""
import asyncio
import datetime
import faulthandler
import pathlib
import shutil
import sys
import tempfile
import types
from decimal import Decimal

from homeassistant import bootstrap, config_entries, loader
from homeassistant.auth import auth_manager_from_config
from homeassistant.core import HomeAssistant, SupportsResponse
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

IBAN = "DE00123456780000000001"
calls: list = []


def fake_client_class():
    from fints.client import NeedTANResponse  # noqa: F401
    from fints.models import Amount, SEPAAccount

    class Fake:
        init_tan_response = None
        selected_tan_medium = None

        def __init__(self, blz, user, pin, url, **kw):
            self.pin = pin

        def add_response_callback(self, cb):
            pass

        def fetch_tan_mechanisms(self):
            pass

        def get_tan_mechanisms(self):
            return {"946": types.SimpleNamespace(name="App (Direktfreigabe)")}

        def set_tan_mechanism(self, m):
            pass

        def get_information(self):
            return {"accounts": [{"iban": IBAN, "product_name": "Girokonto"}]}

        def is_tan_media_required(self):
            return False

        def __enter__(self):
            if self.pin == "falsch":
                from fints.exceptions import FinTSClientPINError

                raise FinTSClientPINError("x")

        def __exit__(self, *a):
            pass

        def get_sepa_accounts(self):
            return [SEPAAccount(IBAN, "X", "1", None, "12345678")]

        def get_balance(self, a):
            return types.SimpleNamespace(amount=Amount(Decimal("100"), "EUR"))

        def get_transactions(self, a, start, end):
            data = {"date": datetime.date(2026, 11, 10), "amount": Amount(Decimal("-12.5"), "EUR"), "applicant_name": "Testladen"}
            return [types.SimpleNamespace(data=data)]

        def deconstruct(self, including_private=False):
            return b"state"

    return Fake


async def start(config: str) -> HomeAssistant:
    hass = HomeAssistant(config)
    hass.config.language = "de"
    hass.config_entries = config_entries.ConfigEntries(hass, {})
    loader.async_setup(hass)
    await bootstrap.async_load_base_functionality(hass)  # Register, Einträge, Übersetzungen wie beim echten Start
    hass.auth = await auth_manager_from_config(hass, [], [])

    async def take(call):
        calls.append(dict(call.data))
        return {"neu": 1, "duplikate": 0, "unbekannte_konten": []}

    hass.services.async_register("finanzcheck", "import_transactions", take, supports_response=SupportsResponse.ONLY)
    return hass


def check(cond, what):
    print(("ok    " if cond else "FEHLER ") + what)
    if not cond:
        raise SystemExit(1)


async def drive(hass, result, inputs):
    """Fortschrittsschritte abwarten und Formulare ausfüllen."""
    flows = hass.config_entries.flow
    for _ in range(40):
        if result["type"] == "progress":
            await hass.async_block_till_done()
            result = await flows.async_configure(result["flow_id"])
        elif result["type"] == "progress_done":
            result = await flows.async_configure(result["flow_id"])
        elif result["type"] == "form" and result["step_id"] in inputs:
            result = await flows.async_configure(result["flow_id"], dict(inputs.pop(result["step_id"])))
        else:
            return result
    return result


async def settings_form(hass, entry, choice="settings"):
    menu = await hass.config_entries.options.async_init(entry.entry_id)
    return await hass.config_entries.options.async_configure(menu["flow_id"], {"next_step_id": choice})


async def accounts_form(hass, entry):
    result = await settings_form(hass, entry, "accounts")
    for _ in range(10):
        if result["type"] not in ("progress", "progress_done"):
            break
        await hass.async_block_till_done()
        result = await hass.config_entries.options.async_configure(result["flow_id"])
    return result


async def main(source: str) -> None:
    faulthandler.dump_traceback_later(80, exit=True)
    config = tempfile.mkdtemp()
    shutil.copytree(pathlib.Path(source) / "finanzcheck_fints", pathlib.Path(config) / "custom_components" / "finanzcheck_fints",
                    ignore=shutil.ignore_patterns("__pycache__"))
    sys.path.insert(0, config)
    import custom_components.finanzcheck_fints.bank as bank

    bank.Bank.__init__.__defaults__ = (None, fake_client_class(), *bank.Bank.__init__.__defaults__[2:])
    dom = "finanzcheck_fints"
    user = {"blz": "12345678", "user": "testnutzer", "pin": "12345", "url": "https://bank.invalid", "product_id": "TEST"}

    hass = await start(config)
    check(await async_setup_component(hass, "repairs", {"http": {"server_port": 18123}}), "Reparaturen geladen")
    flows = hass.config_entries.flow

    bad = await drive(hass, await flows.async_init(dom, context={"source": "user"}), {"user": {**user, "pin": "falsch"}, "mechanism": {"tan_mechanism": "946"}})
    check(bad["type"] == "form" and bad["step_id"] == "user" and bad["errors"] == {"base": "pin"}, "falsche PIN führt zurück zur Eingabe")
    flows.async_abort(bad["flow_id"])

    result = await drive(hass, await flows.async_init(dom, context={"source": "user"}), {
        "user": user, "mechanism": {"tan_mechanism": "946"}, "accounts": {"accounts": [IBAN]},
        "behaviour": {"store_pin": False, "interval": "0", "days": 30, "set_balances": False}})
    check(result["type"] == "create_entry", f"Einrichtung abgeschlossen ({result.get('step_id', result['type'])})")
    await hass.async_block_till_done()
    entry = result["result"]
    check(entry.state.value == "loaded" and "pin_encrypted" not in entry.data and "12345" not in str(dict(entry.data)).replace("12345678", ""), "Eintrag geladen, keine PIN gespeichert")

    r = await hass.services.async_call(dom, "fetch", {}, blocking=True, return_response=True)
    check(r["neu"] == 1 and calls[-1]["dry_run"] and calls[-1]["accounts"][0]["transactions"][0]["amount"] == -12.5, "Abruf (Probelauf) übergibt Daten")
    states = {s.entity_id: s.state for s in hass.states.async_all()}
    check("ok" in states.values() and any(e.startswith("button.") for e in states), f"Entitäten vorhanden {sorted(states)}")

    from homeassistant.components import persistent_notification as pn

    notes = pn._async_get_or_create_notifications(hass)
    notes.clear()
    await hass.services.async_call(dom, "fetch", {"notify": False}, blocking=True, return_response=True)
    check(not notes, "notify: false erzeugt keine Benachrichtigung")
    await hass.services.async_call(dom, "fetch", {}, blocking=True, return_response=True)
    check(bool(notes), "ohne Angabe kommt die Benachrichtigung")

    form = await accounts_form(hass, entry)
    check(form["type"] == "form" and form["step_id"] == "choose", f"Kontoauswahl in den Optionen ({form.get('step_id', form.get('reason'))})")
    empty = await hass.config_entries.options.async_configure(form["flow_id"], {"accounts": []})
    check(empty.get("errors") == {"base": "no_account"}, "ohne Konto wird abgelehnt")
    done = await hass.config_entries.options.async_configure(form["flow_id"], {"accounts": [IBAN]})
    check(done["type"] == "create_entry" and [a["iban"] for a in entry.data["accounts"]] == [IBAN], "Kontoauswahl gespeichert")
    await hass.async_block_till_done()

    button = next(e for e in states if e.startswith("button."))
    await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)
    check(calls[-1]["dry_run"] is False, "Taste holt echt ab")
    await hass.async_stop(force=True)

    hass = await start(config)  # Neustart: PIN ist weg
    check(await async_setup_component(hass, "repairs", {"http": {"server_port": 18123}}), "Reparaturen geladen")
    check(await async_setup_component(hass, dom, {}), "Integration nach Neustart geladen")
    await hass.async_block_till_done()
    entry = hass.config_entries.async_entries(dom)[0]
    issue = ir.async_get(hass).async_get_issue(dom, f"pin_required_{entry.entry_id}")
    check(issue is not None and entry.runtime_data.state == "pin_required", "nach Neustart wird die PIN verlangt")

    from homeassistant.components.repairs import repairs_flow_manager

    manager = repairs_flow_manager(hass)
    form = await manager.async_init(dom, data={"issue_id": issue.issue_id})
    done = await manager.async_configure(form["flow_id"], {"pin": "12345"})
    check(done["type"] == "create_entry" and entry.runtime_data.state == "idle", "PIN über Reparatur eingegeben")

    opts = await settings_form(hass, entry)
    await hass.config_entries.options.async_configure(opts["flow_id"], {"store_pin": True, "interval": "24", "days": 30, "set_balances": True})
    await hass.async_block_till_done()
    check(bool(entry.data.get("pin_encrypted")) and "12345" not in entry.data["pin_encrypted"], "PIN verschlüsselt gespeichert")
    await hass.async_stop(force=True)

    hass = await start(config)  # Neustart mit gespeicherter PIN
    check(await async_setup_component(hass, dom, {}), "Integration geladen")
    await hass.async_block_till_done()
    entry = hass.config_entries.async_entries(dom)[0]
    check(entry.runtime_data.state == "idle", "gespeicherte PIN wird verwendet")
    before = len(calls)
    await entry.runtime_data.async_scheduled()
    check(len(calls) in (before, before + 1), "zeitgesteuerter Lauf ohne Fehler")

    # abgelehnte PIN: verwerfen, nicht wiederholen
    sys.modules[f"custom_components.{dom}"].pins(hass)[entry.entry_id] = "falsch"
    try:
        await entry.runtime_data.async_fetch()
    except Exception as err:  # noqa: BLE001
        check("pin" in str(err), "abgelehnte PIN wird gemeldet")
    await hass.async_block_till_done()
    check("pin_encrypted" not in entry.data and entry.runtime_data.state == "pin_required", "abgelehnte PIN ist verworfen")
    before = len(calls)
    await entry.runtime_data.async_scheduled()
    check(len(calls) == before, "kein automatischer neuer Versuch")

    opts = await settings_form(hass, entry)
    again = await hass.config_entries.options.async_configure(opts["flow_id"], {"store_pin": True, "interval": "0", "days": 30, "set_balances": False})
    check(again["type"] == "form" and again["errors"] == {"pin": "pin_needed"}, "Speichern ohne PIN wird abgelehnt")
    opts = await settings_form(hass, entry)
    await hass.config_entries.options.async_configure(opts["flow_id"], {"store_pin": True, "interval": "0", "days": 30, "set_balances": False, "pin": "12345"})
    await hass.async_block_till_done()
    check(entry.runtime_data.data.get("rejected") is False and bool(entry.data.get("pin_encrypted")), "neue PIN in den Optionen hebt die Sperre auf")
    await hass.config_entries.async_remove(entry.entry_id)
    check(not list(pathlib.Path(config, ".storage").glob(f"{dom}.{entry.entry_id}")), "Entfernen räumt auf")
    await hass.async_stop(force=True)
    shutil.rmtree(config, ignore_errors=True)


asyncio.run(main(sys.argv[1]))
