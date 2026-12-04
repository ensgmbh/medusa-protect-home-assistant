<p align="center">
  <img src="custom_components/medusa_protect/brand/icon@2x.png" alt="Medusa Protect" width="88" height="88">
</p>

# Medusa Protect für Home Assistant

**Ihr Wasser. Ihr Smart Home. Alles im Blick.**

**Deutsch** · [English](README.md)

Medusa bringt die Wasserüberwachung direkt in Ihr gewohntes Dashboard. Sehen Sie
den gemeldeten Leckage- und Ventilzustand, verfolgen Sie Wasserdruck, Temperatur
und Tagesverbrauch und steuern Sie die Wasserzufuhr mit getrennten Schaltflächen
zum Absperren und Öffnen.

![Medusa Protect für Home Assistant — beobachten, verstehen, steuern](docs/images/medusa-home-assistant.svg)

[**Zur Einrichtung**](docs/CUSTOMER_GUIDE.de.md#installation) ·
[**Version herunterladen**](https://github.com/ensgmbh/medusa-protect-home-assistant/releases) ·
[**Medusa Support**](https://support.medusa-protect.com)

## Die Wasseranlage auf einen Blick

| Beobachten | Verstehen | Steuern |
| --- | --- | --- |
| Gemeldeter Leckagestatus und Ventilstellung | Wasserdruck in bar und Wassertemperatur in °C | Getrennte Buttons **Wasser absperren** und **Wasser öffnen** |
| Verbindung und Datenaktualität | Tagesverbrauch in Litern | Freigaben je Gerät und Aktion |
| Ergebnis und Zeitpunkt des letzten Drucktests | Verlauf im eigenen Home-Assistant-Dashboard | Auftragsfortschritt und vom Gerät bestätigtes Ergebnis |

Aktueller Leckagestatus und letzter Drucktest bleiben getrennt sichtbar. Ein
früher bestandener Test beschreibt nicht den aktuellen Zustand der Anlage.
Fehlende oder veraltete Messwerte bleiben unbekannt und werden nicht als
beruhigender Nullwert dargestellt.

## In wenigen Schritten verbunden

Sie benötigen **Home Assistant ab 2026.5.0**, ein Medusa-Kundenkonto mit
zugeordnetem Gerät und eine Internetverbindung. Die Integration verbindet sich
mit der Medusa-Cloud. Ein MQTT-Broker oder Modbus-Gateway ist dafür nicht nötig.

1. Unter **HACS → Benutzerdefinierte Repositories**
   `https://github.com/ensgmbh/medusa-protect-home-assistant` als **Integration** hinzufügen.
2. **Medusa Protect** herunterladen und Home Assistant neu starten.
3. **Einstellungen → Geräte & Dienste → Integration hinzufügen → Medusa Protect** öffnen.
4. **Produktion** beibehalten, mit dem Medusa-Kundenkonto anmelden und
   Gerätenamen sowie Seriennummer prüfen.
5. Die gewünschten Anzeigen ins Dashboard aufnehmen. Die Überwachung ist bereit;
   Ventilaktionen bleiben bis zur eigenen Freigabe unter **Konfigurieren** deaktiviert.

Die [vollständige Anleitung](docs/CUSTOMER_GUIDE.de.md) erklärt auch die manuelle
Installation, eine übersichtliche Dashboard-Gestaltung, Freigaben, Updates und
Fehlerbehebung. Die Installation erfolgt über ein **benutzerdefiniertes
HACS-Repository**. Eine Aufnahme in den HACS-Standardkatalog oder Home Assistant
Core ist damit nicht verbunden.

## Verständlicher Status. Bewusste Steuerung.

**Wasser absperren** schließt. **Wasser öffnen** öffnet. Jede Aktion benötigt eine
eigene Freigabe für das vorgesehene Gerät. Öffnen setzt außerdem die Berechtigung
des Medusa-Kontos und einen aktuellen, zum Öffnen geeigneten Zustand voraus.

Zunächst erscheint der Fortschritt des Auftrags. **Vom Gerät bestätigt** wird
erst angezeigt, wenn das Gerät die angeforderte Endstellung bestätigt hat.
Übertragung oder Annahme eines Auftrags bestätigt noch keine Bewegung. Bei
ungeklärtem Ausgang bleiben weitere Aktionen gesperrt; die Integration sendet
den Befehl nicht automatisch erneut.

Der Ventilsensor zeigt die gemeldete Stellung unabhängig vom Auftragsfortschritt.
Einrichtung, Neustart, Wiederverbindung und Updates lösen keine Ventilaktion aus.
Die Integration ergänzt Medusa-Gerät und App. Sie ersetzt weder den Schutz der
Anlage noch die Kontrolle vor Ort bei einem unklaren Ergebnis.

## Messwerte richtig einordnen

- **Geräteabruf:** standardmäßig alle 2 Minuten.
- **Verbrauchsabruf:** standardmäßig alle 30 Minuten unter Beachtung der Dienstgrenzen.
- **Messzeitpunkt:** Home Assistant liest den neuesten Stand der Medusa-Cloud.
  Ein Abruf erzwingt keine neue Messung; reguläre Messwerte können stündlich eintreffen.
- **Cloud-Verbindung:** Anzeigen und Befehle in Home Assistant benötigen Internet.
  Eine lokale oder offline nutzbare Geräteverbindung besteht nicht.

Der Tagesverbrauch ist eine Summe, kein Momentandurchfluss. Zeitstempel,
unbekannte Werte und zusätzliche, vom Backend abhängige Anzeigen erklärt die
[Entitätenübersicht](docs/CUSTOMER_GUIDE.de.md#anzeigen-und-ihre-bedeutung).

## Datenschutz und Hilfe

Das Passwort wird zur Anmeldung verwendet und von der Integration nicht
gespeichert. Home Assistant speichert die eigenen Sitzungstokens lokal.
Schützen Sie Ihre Installation und Sicherungen und prüfen Sie Diagnosedaten vor
der Weitergabe. Mehr unter [Daten und Datenschutz](docs/CUSTOMER_GUIDE.de.md#daten-und-datenschutz).

Bei Fragen zu Konto, Gerät oder Installation hilft der
[Medusa Support](https://support.medusa-protect.com). Reproduzierbare Fehler der
Integration können Sie über [GitHub Issues](https://github.com/ensgmbh/medusa-protect-home-assistant/issues)
melden. Sicherheitslücken bitte über den [vertraulichen Meldeweg](SECURITY.md).

[Versionshinweise](CHANGELOG.md) · [Mitwirken](CONTRIBUTING.md) ·
[Tests](docs/TESTING.md) · [Apache-2.0-Lizenz](LICENSE)
