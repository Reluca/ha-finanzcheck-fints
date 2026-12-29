# FinanzCheck FinTS

Add-on zu FinanzCheck: ruft Kontoumsätze und Salden per FinTS ab (nur Lesen, keine Überweisungen) und übergibt sie an den Dienst `finanzcheck.import_transactions`. 

> **Beta. Noch nie mit einer echten Bank aus Home Assistant getestet.** Die Abfrage selbst wurde nur mit einer Genossenschaftsbank in einem Testskript geprüft. Nutzung auf eigenes Risiko, zuerst im Probelauf.

*English: read-only FinTS add-on for [FinanzCheck](https://github.com/Reluca/ha-finanzcheck) (German banks). Beta, untested against a real bank inside Home Assistant.*

## Voraussetzungen
- FinanzCheck mit dem Dienst `import_transactions` ([ha-finanzcheck](https://github.com/Reluca/ha-finanzcheck) ab 0.22.0).
- **Eine eigene FinTS-Registrierungsnummer.** Die Registrierung ist kostenlos und wird bei der Deutschen Kreditwirtschaft beantragt (Formular auf der FinTS-Seite, Versand an registrierung@hbci-zka.de). Antwort nach 10 bis 15 Werktagen. Die Bank übernimmt neue Nummern erst mit Verzögerung; bis dahin meldet sie Fehler 9078.
- Ein TAN-Verfahren mit Freigabe in der App. Andere Verfahren werden nicht unterstützt.
- In FinanzCheck muss jedes abzurufende Konto die IBAN als Kontonummer haben. Unbekannte Konten werden gemeldet, nicht angelegt.

## Installation
1. Einstellungen > Marketplace > oben rechts **Über Link hinzufügen** > `https://github.com/Reluca/ha-finanzcheck-fints`.
2. **FinanzCheck FinTS** installieren, Home Assistant neu starten.
3. Einstellungen > Geräte & Dienste > Integration hinzufügen > **FinanzCheck FinTS**.

## Netzwerk
Die Verbindung zur Bank wird immer geprüft. In Netzen, die TLS aufbrechen (z. B. Firmen-Proxy), schlägt sie fehl. Dort keine PIN eingeben und die Prüfung nicht abschalten.

## Konten
Die Auswahl zeigt die volle IBAN und, falls die Bank ihn liefert, den Kontonamen. Ändern unter Konfigurieren > **Konten wählen** (die PIN muss dafür eingegeben sein).

## Abruf
- Taste **Jetzt abrufen**: holt und importiert.
- Dienst `finanzcheck_fints.fetch`: `days` (1 bis 400), `dry_run` (Standard `true`), `notify` (Standard `true`; `false` unterdrückt die Benachrichtigungen, das nutzt FinanzCheck für die Taste im Reiter Import).
- Zeitgesteuert (aus, 6, 12 oder 24 Stunden). Verlangt die Bank dabei eine Freigabe, bricht der Lauf ab und meldet das.
- Zeiträume über 90 Tage können eine Freigabe verlangen.

## PIN
- **Standard:** nur im Arbeitsspeicher. Nach jedem Neustart unter Einstellungen > Reparaturen eingeben.
- **Optional:** verschlüsselt gespeichert. Der Schlüssel liegt in Home Assistant selbst. Das schützt nur vor zufälligem Mitlesen, nicht vor jemandem mit allen Dateien oder einem lesbaren Backup. Backups mit Passwort verschlüsseln.
- Lehnt die Bank die PIN ab, wird sie verworfen und nicht erneut versucht. Mehrere Fehlversuche sperren den Zugang.

## Gespeicherte Daten
Bankleitzahl, Anmeldename, Registrierungsnummer und ausgewählte Konten im Konfigurationseintrag; Systemkennung und Bankparameter in `.storage`. Diese Dateien sind in Backups enthalten.

## Bekannte Einschränkung
Home Assistant bringt eine eigene Integration `fints` mit, die `fints` 3.1.0 verlangt. Dieses Add-on braucht 5.0.1. Beide gleichzeitig zu nutzen ist nicht geprüft und kann zu Störungen führen. Deshalb schlägt auch die Prüfung `hassfest` in diesem Repo fehl. Wer die eingebaute Integration `fints` nutzt, sollte dieses Add-on nicht installieren.

## Tests
`python -X utf8 -I tests/test_bank.py` (Bank-Logik, simulierte Bank). `tests/ha_smoke.py` läuft in einem Home-Assistant-Container.

Verwendete Bibliothek: python-fints (LGPL-3.0-or-later).
