"""Test der Bank-Logik ohne Netz und ohne Home Assistant (Attrappe statt Bank, erfundene Daten).

Start: python -X utf8 -I tests/test_bank.py   (braucht fints==5.0.1 und cryptography)
"""
import datetime
import importlib.util
import pathlib
import sys
import types
import unittest
from decimal import Decimal

from fints.client import FinTS3PinTanClient, NeedTANResponse
from fints.exceptions import FinTSClientPINError, FinTSUnsupportedOperation
from fints.models import Amount, SEPAAccount

base = pathlib.Path(__file__).parent.parent / "custom_components" / "finanzcheck_fints"
pkg = types.ModuleType("ffi")
pkg.__path__ = [str(base)]
sys.modules["ffi"] = pkg
for name in ("const", "bank", "vault"):
    spec = importlib.util.spec_from_file_location(f"ffi.{name}", base / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[f"ffi.{name}"] = mod
    spec.loader.exec_module(mod)
bank = sys.modules["ffi.bank"]
vault = sys.modules["ffi.vault"]

ACC = {"iban": "DE00123456780000000001", "bic": "X", "accountnumber": "1", "subaccount": None, "blz": "12345678"}
TODAY = datetime.date(2026, 12, 29)
CAMT = b"""<?xml version="1.0"?><Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.052.001.08"><BkToCstmrAcctRpt><Rpt><Acct><Ccy>EUR</Ccy></Acct>
<Ntry><Amt Ccy="EUR">12.50</Amt><CdtDbtInd>DBIT</CdtDbtInd><Sts><Cd>BOOK</Cd></Sts><BookgDt><Dt>2026-11-10</Dt></BookgDt><ValDt><Dt>2026-11-11</Dt></ValDt>
<BkTxCd><Prtry><Cd>NDDT+105</Cd></Prtry></BkTxCd><NtryDtls><TxDtls><RltdPties><Cdtr><Pty><Nm>Testladen</Nm></Pty></Cdtr></RltdPties>
<RmtInf><Ustrd>Einkauf</Ustrd></RmtInf></TxDtls></NtryDtls></Ntry></Rpt></BkToCstmrAcctRpt></Document>"""


def approval(decoupled=True):
    r = NeedTANResponse.__new__(NeedTANResponse)
    r.decoupled = decoupled
    return r


class Tx:
    def __init__(self, **kw):
        self.data = {"date": datetime.date(2026, 11, 11), "entry_date": datetime.date(2026, 11, 10),
                     "amount": Amount(Decimal("-12.50"), "EUR"), "applicant_name": "Testladen", "purpose": "Einkauf", **kw}


class Fake:
    init_tan_response = None
    script: dict = {}

    def __init__(self, *args, **kwargs):
        self.kwargs, self.polls, self.pending = kwargs, 0, None

    def add_response_callback(self, cb):
        self.cb = cb

    def __enter__(self):
        if "enter" in self.script:
            self.script["enter"](self)

    def __exit__(self, *a):
        pass

    def get_transactions(self, account, start, end):
        self.range = (start, end)
        return self.script.get("transactions", lambda s: [Tx()])(self)

    def get_balance(self, account):
        return self.script.get("balance", lambda s: types.SimpleNamespace(amount=Amount(Decimal("100.00"), "EUR")))(self)

    def send_tan(self, challenge, tan):
        self.polls += 1
        return approval() if self.polls < 3 else self.pending

    def deconstruct(self, including_private=False):
        return b"state"


def make(**script):
    Fake.script = script
    clock = iter(range(0, 10**6, 10))
    return bank.Bank("12345678", "u", "p", "https://x", "id", client_factory=Fake, sleep=lambda s: None, clock=lambda: next(clock))


class Abruf(unittest.TestCase):
    def test_payload(self):
        out, missing = bank.collect(make(), [ACC], 30, TODAY, wait=False)
        self.assertEqual(missing, [])
        self.assertEqual(out[0]["balance"], {"date": "2026-12-29", "amount": 100.0})
        t = out[0]["transactions"][0]
        self.assertEqual((t["date"], t["valuta"], t["amount"], t["status"], t["counterparty"]), ("2026-11-10", "2026-11-11", -12.5, "booked", "Testladen"))
        self.assertNotIn("iban", t)

    def test_approval_then_camt_tuple(self):
        def need(client):
            client.pending = ([CAMT], [])
            return approval()

        waited = []
        out, _ = bank.collect(make(transactions=need), [ACC], 180, TODAY, wait=True, on_approval=lambda: waited.append(1))
        t = out[0]["transactions"][0]
        self.assertEqual((waited, t["date"], t["amount"], t["type"], t["counterparty"], t["currency"]),
                         ([1], "2026-11-10", -12.5, "NDDT+105", "Testladen", "EUR"))

    def test_no_wait_timeout_and_other_tan(self):
        cases = [("approval_required", dict(transactions=lambda c: approval()), False),
                 ("tan_unsupported", dict(transactions=lambda c: approval(False)), True),
                 ("approval_timeout", dict(transactions=lambda c: (setattr(c, "send_tan", lambda *a: approval()), approval())[1]), True)]
        for code, script, wait in cases:
            with self.assertRaises(bank.BankError) as ctx:
                bank.collect(make(**script), [ACC], 30, TODAY, wait=wait)
            self.assertEqual(ctx.exception.code, code)

    def test_errors_carry_no_library_text(self):
        def pin(client):
            client.cb(None, types.SimpleNamespace(code="9942"))
            raise FinTSClientPINError("geheim DE00123456780000000001")

        def unregistered(client):
            client.cb(None, types.SimpleNamespace(code="9078"))
            raise FinTSClientPINError("x")

        for script, code in ((pin, "pin"), (unregistered, "registration")):
            with self.assertRaises(bank.BankError) as ctx:
                bank.collect(make(enter=script), [ACC], 30, TODAY, wait=True)
            self.assertEqual(ctx.exception.code, code)
            self.assertNotIn("geheim", str(ctx.exception))

    def test_unsupported_account(self):
        def no(client):
            raise FinTSUnsupportedOperation("x")

        out, missing = bank.collect(make(transactions=no, balance=no), [ACC], 30, TODAY, wait=True)
        self.assertEqual((missing, out[0]["transactions"], "balance" in out[0]), (["…0001"], [], False))


class Anzeige(unittest.TestCase):
    def test_label_and_names(self):
        self.assertEqual(bank.account_label(ACC, {ACC["iban"]: "Giro"}), "DE00 1234 5678 0000 0000 01 (Giro)")
        self.assertEqual(bank.account_label(ACC, {}), "DE00 1234 5678 0000 0000 01")
        self.assertEqual(make().account_names(), {})  # Bank liefert keine Namen: kein Fehler


class Ablage(unittest.TestCase):
    def test_encrypt(self):
        from cryptography.fernet import Fernet

        key = Fernet.generate_key().decode()
        token = vault.encrypt(key, "12345")
        self.assertNotIn("12345", token)
        self.assertEqual(vault.decrypt(key, token), "12345")
        self.assertIsNone(vault.decrypt(Fernet.generate_key().decode(), token))


class Bibliothek(unittest.TestCase):
    def test_used_methods_exist(self):
        for name in ("fetch_tan_mechanisms", "get_tan_mechanisms", "set_tan_mechanism", "is_tan_media_required", "get_tan_media",
                     "get_sepa_accounts", "get_balance", "get_transactions", "send_tan", "deconstruct", "add_response_callback", "get_information"):
            self.assertTrue(callable(getattr(FinTS3PinTanClient, name)), name)
        client = FinTS3PinTanClient("12345678", "u", "p", "https://x", product_id="id")
        client.add_response_callback(lambda s, r: None)
        state = client.deconstruct(including_private=True)
        FinTS3PinTanClient("12345678", "u", "p", "https://x", product_id="id", from_data=state)


if __name__ == "__main__":
    unittest.main()
