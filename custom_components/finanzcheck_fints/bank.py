"""FinTS-Zugriff (nur Lesen) ohne Home Assistant. Alle Aufrufe blockieren und gehören in einen Executor-Thread.

Fehler werden zu `BankError` mit einem festen Code; Texte der Bank oder der Bibliothek werden nie weitergereicht (nur Antwortcodes),
damit keine Zugangs- oder Kontodaten in Logs landen.
"""
from __future__ import annotations

import datetime
import time
from contextlib import contextmanager
from typing import Any, Callable

from fints.camt_parser import camt053_to_dict
from fints.client import FinTS3PinTanClient, NeedTANResponse
from fints.exceptions import (
    FinTSClientPINError,
    FinTSClientTemporaryAuthError,
    FinTSConnectionError,
    FinTSUnsupportedOperation,
)
from fints.models import SEPAAccount

SCA_TIMEOUT = 300  # Sekunden, die auf die Freigabe in der App gewartet wird
SCA_POLL = 4


class BankError(Exception):
    """code: pin, locked, registration, approval_required, approval_timeout, tan_unsupported, connection, bank."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code} {detail}".strip())
        self.code = code
        self.detail = detail


def normalize(data: dict[str, Any]) -> dict[str, Any]:
    """Umsatz der Bibliothek (CAMT oder MT940) in die Felder der FinanzCheck-Schnittstelle."""
    booked = data.get("entry_date") or data.get("guessed_entry_date") or data.get("date")
    valuta = data.get("date") or booked
    amount = data["amount"]
    value = float(amount.amount)
    if str(data.get("ReversalIndicator") or "").lower() == "true":  # Storno: umgekehrte Richtung (wie beim CAMT-Import)
        value = -value
    status = data.get("Status.Code")
    out = {
        "date": booked.isoformat()[:10],
        "valuta": valuta.isoformat()[:10],
        "amount": round(value, 2),
        "currency": data.get("currency") or amount.currency,
        "counterparty": data.get("applicant_name"),
        "purpose": data.get("purpose") or data.get("AdditionalEntryInformation"),
        "iban": data.get("applicant_iban"),
        "type": data.get("BankTransactionCode.Proprietary.Code") or data.get("BankTransactionCode.Domain.Code") or data.get("posting_text"),
        "status": "pending" if status and status not in ("BOOK", "BOOKED") else "booked",
    }
    return {k: v for k, v in out.items() if v is not None}


class Bank:
    def __init__(self, blz: str, user: str, pin: str, url: str, product_id: str, state: bytes | None = None,
                 client_factory: Callable[..., Any] = FinTS3PinTanClient, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.codes: list[str] = []
        self._sleep, self._clock = sleep, clock
        kwargs: dict[str, Any] = {"product_id": product_id}
        if state:
            kwargs["from_data"] = state
        self.client = client_factory(blz, user, pin, url, **kwargs)
        self.client.add_response_callback(lambda segment, response: self.codes.append(response.code))

    @contextmanager
    def _errors(self):
        try:
            yield
        except BankError:
            raise
        except Exception as err:  # noqa: BLE001 - Meldungen der Bibliothek nie weiterreichen
            codes = ",".join(sorted({c for c in self.codes if c.startswith("9")}))
            if "9078" in self.codes:  # Registrierungsnummer (noch) nicht bei der Bank bekannt
                code = "registration"
            elif isinstance(err, FinTSClientPINError):
                code = "pin"
            elif isinstance(err, FinTSClientTemporaryAuthError):
                code = "locked"
            elif isinstance(err, (FinTSConnectionError, OSError)):
                code = "connection"
            else:
                code = "bank"
            raise BankError(code, " ".join(x for x in (type(err).__name__, codes) if x)) from None

    def tan_mechanisms(self) -> dict[str, str]:
        with self._errors():
            self.client.fetch_tan_mechanisms()
            return {code: str(getattr(m, "name", code)) for code, m in self.client.get_tan_mechanisms().items()}

    def select_mechanism(self, mechanism: str) -> None:
        with self._errors():
            self.client.set_tan_mechanism(mechanism)

    def tan_media(self) -> list[str]:
        """Namen der TAN-Medien, nur wenn die Bank eine Auswahl verlangt."""
        with self._errors():
            if not self.client.is_tan_media_required():
                return []
            return [m.tan_medium_name for m in self.client.get_tan_media()[1]]

    def select_medium(self, medium: str | None) -> None:
        if medium is not None:
            self.client.selected_tan_medium = medium

    def _confirm(self, response: Any, wait: bool, on_approval: Callable[[], None] | None) -> Any:
        """Entkoppelte Freigabe (App) abwarten. Andere TAN-Verfahren werden nicht unterstützt."""
        deadline = None
        while isinstance(response, NeedTANResponse):
            if not wait:
                raise BankError("approval_required")
            if not response.decoupled:
                raise BankError("tan_unsupported")
            if deadline is None:
                deadline = self._clock() + SCA_TIMEOUT
                if on_approval:
                    on_approval()
            if self._clock() > deadline:
                raise BankError("approval_timeout")
            self._sleep(SCA_POLL)
            response = self.client.send_tan(response, "")
        return response

    @contextmanager
    def session(self, wait: bool, on_approval: Callable[[], None] | None = None):
        with self._errors():
            with self.client:
                if isinstance(self.client.init_tan_response, NeedTANResponse):
                    self._confirm(self.client.init_tan_response, wait, on_approval)
                yield self

    def accounts(self, wait: bool = True, on_approval: Callable[[], None] | None = None) -> list[dict[str, Any]]:
        found = self._confirm(self.client.get_sepa_accounts(), wait, on_approval)
        return [dict(a._asdict()) for a in found if a.iban]

    def account_names(self) -> dict[str, str]:
        """Kontoname je IBAN, soweit die Bank ihn liefert (nur für die Auswahl)."""
        try:
            info = self.client.get_information()["accounts"]
            return {a["iban"]: str(a["product_name"]) for a in info if a.get("iban") and a.get("product_name")}
        except Exception:  # noqa: BLE001 - Namen sind nur Zugabe
            return {}

    def balance(self, account: dict[str, Any], wait: bool, on_approval=None) -> float | None:
        try:
            result = self._confirm(self.client.get_balance(SEPAAccount(**account)), wait, on_approval)
        except FinTSUnsupportedOperation:
            return None
        return None if result is None else round(float(result.amount.amount), 2)

    def transactions(self, account: dict[str, Any], start: datetime.date, end: datetime.date, wait: bool,
                     on_approval=None) -> list[dict[str, Any]]:
        result = self._confirm(self.client.get_transactions(SEPAAccount(**account), start, end), wait, on_approval)
        if isinstance(result, tuple):  # CAMT nach einer Freigabe: (gebuchte XML-Dokumente, vorgemerkte)
            return [normalize(t) for stream in result[0] for t in camt053_to_dict(stream)]
        return [normalize(t.data) for t in result or []]

    def state(self) -> bytes:
        """Systemkennung und Bankparameter für den nächsten Lauf (ohne PIN). Danach den Client nicht mehr benutzen."""
        return self.client.deconstruct(including_private=True)


def account_label(account: dict[str, Any], names: dict[str, str]) -> str:
    """Volle IBAN (Unterkonten enden oft gleich), dazu der Kontoname."""
    iban = account["iban"]
    text = " ".join(iban[i:i + 4] for i in range(0, len(iban), 4))
    return f"{text} ({names[iban]})" if names.get(iban) else text


def collect(bank: Bank, accounts: list[dict[str, Any]], days: int, today: datetime.date, wait: bool,
            on_approval: Callable[[], None] | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    """Umsätze und Salden je Konto für `finanzcheck.import_transactions`. Zweiter Wert: Konten (Ende), die die Bank so nicht liefert."""
    out: list[dict[str, Any]] = []
    unsupported: list[str] = []
    start = today - datetime.timedelta(days=days)
    with bank.session(wait, on_approval):
        for account in accounts:
            entry: dict[str, Any] = {"iban": account["iban"], "transactions": []}
            try:
                entry["transactions"] = bank.transactions(account, start, today, wait, on_approval)
            except FinTSUnsupportedOperation:
                unsupported.append(f"…{account['iban'][-4:]}")
            value = bank.balance(account, wait, on_approval)
            if value is not None:
                entry["balance"] = {"date": today.isoformat(), "amount": value}
            out.append(entry)
    return out, unsupported
