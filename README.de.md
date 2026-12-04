# Medusa Protect für Home Assistant

[English](README.md) | **Deutsch**

Medusa-Geräte, Wasserdruck, Wassertemperatur und täglichen Wasserverbrauch in Home Assistant
anzeigen.

> **Private Testversion 0.1.0-beta.11, nicht öffentlich veröffentlicht.** Der Kundenstart
> benötigt noch die Abnahme der Produktions-API und Feldtests am echten Gerät.
> Die allgemeine HACS-Listung ist ein eigener späterer Schritt.
> Lokale Tests ersetzen diese Abnahme nicht.

Voraussetzungen: **Home Assistant 2026.5.0 oder neuer**, Internetzugang und ein
Medusa-Konto mit zugeordnetem Gerät in der gewählten Umgebung. Die Integration
arbeitet mit `cloud_polling` über die eigene kundenbezogene HA-API, ohne lokale
Direktverbindung zum Gerät.

## Erste Schritte

Ein öffentlicher Download ist noch nicht verfügbar. Installieren Sie nur das
geprüfte private Paket: `custom_components/medusa_protect` in das
Home-Assistant-Konfigurationsverzeichnis kopieren und Home Assistant neu starten.
Bewahren Sie vor einem Update die funktionierende Installation und eine
Home-Assistant-Sicherung auf.

Nach Bekanntgabe des öffentlichen Releases ist diese HACS-Installation vorgesehen:

1. In HACS über das Menü **Benutzerdefinierte Repositories** öffnen.
2. `https://github.com/ensgmbh/medusa-protect-home-assistant` mit dem Typ
   **Integration** hinzufügen.
3. **Medusa Protect** herunterladen, Home Assistant neu starten und anschließend
   die Einrichtung unten abschließen.

Dies ist der vorbereitete Installationsweg. Ein öffentlicher Download und eine
Aufnahme in den HACS-Standardkatalog sind damit noch nicht bestätigt.

1. **Einstellungen → Geräte & Dienste → Integration hinzufügen → Medusa Protect**
   öffnen.
2. **Entwicklung** für einen vereinbarten Entwicklungstest oder **Produktion**
   für das produktive Konto wählen. Konten und Geräte sind je Umgebung getrennt.
3. Medusa-E-Mail und Passwort für diese Umgebung eingeben. Das Passwort dient
   nur zur Anmeldung und wird von der Integration nicht gespeichert.
4. Die Geräteliste der Integration öffnen und Seriennummern mit der vorgesehenen
   Hardware vergleichen. Alle Geräte des angemeldeten Kundenkontos werden erkannt.
   Fehlt ein Gerät, muss seine Zuordnung bei Medusa geklärt werden; ein anderes
   Gerät ist kein Ersatz.

Eine Neuanmeldung ändert die Umgebung eines Eintrags nicht. Legen Sie für die
andere Umgebung einen separaten Eintrag an und kopieren Sie keine Tokens.
Ältere Einträge benötigen eine neue Anmeldung an der HA-API.
App-Zugangstokens werden nicht wiederverwendet.

## Das Gerät im Überblick

| Anzeige | Bedeutung |
| --- | --- |
| Wassertemperatur | Gemeldete Wassertemperatur in °C |
| Wasserdruck | Bestätigtes API-Feld `last_pressure_mbar`, in bar umgerechnet; fehlende oder veraltete Messwerte bleiben unbekannt |
| Letzter Drucktest | Bestanden, nicht bestanden oder uneindeutig; ohne bestätigtes Ergebnis unbekannt |
| Letzter Drucktest – Zeitpunkt | Abschlusszeit des zugehörigen Tests, unabhängig vom letzten Datenabruf |
| Wasserverbrauch heute | Liter des aktuellen Tages in der Home-Assistant-Zeitzone |
| Gesamtzählerstand | Originaler Gerätezähler in Litern mit Beobachtungszeit und Zählerperiode; kann zurückgesetzt werden, kein garantierter Lebenszeitverbrauch |
| Durchfluss Ø – letzte volle Stunde | Zeitanteilig geschätzte Liter der letzten abgeschlossenen UTC-Stunde geteilt durch 60; mit Zeitraum, bei unvollständigen Daten unbekannt |
| Verbindung | Vom Anbieter gemeldet: online, offline oder unbekannt |
| Leckage erkannt | Gemeldeter Leckagestatus; unbekannt bedeutet niemals keine Leckage |
| Ventilzustand | Gemeldete Ventilstellung als reine Anzeige; unklare Daten bleiben unbekannt |
| Datenaktualität | Gemeldete Aktualität der Gerätedaten |
| Letzter Absperrauftrag | Zustand des letzten Auftrags, nicht die aktuelle Ventilstellung; eingereiht oder zugestellt ist noch keine bestätigte Schließung |
| Letzter Öffnungsauftrag | Getrennter Fortschritt und Journalstatus beim Öffnen; ein Auftrag bestätigt keine physische Stellung |
| Letztes Geräteupdate | Gemeldeter Messzeitpunkt; standardmäßig deaktiviert |
| Wasser absperren | Bewusster Schließbutton; benötigt Freigabe und aktuellen bestätigten Gerätezustand |
| Wasser öffnen | Eigener Button; benötigt separate Gerätefreigabe, Sitzungsberechtigung und aktuellen sicheren Zustand |

Beide Umgebungen haben sechzehn Entitätstypen je Gerät: zwölf Sensoren, zwei
Binärsensoren und zwei Buttons. Aktionen bleiben ohne ihre Voraussetzungen gesperrt.
Die bisherige Ventilentität bleibt bei vorhandenen Installationen
deaktiviert erhalten, damit ihre Historie bewahrt wird. Sie wird durch den Sensor
**Ventilzustand** und getrennte Aktionsbuttons ersetzt; es gibt keinen aktiven
Medusa-Ventildienst und keinen Auf/Zu-Schalter.

Aktivieren Sie **Letztes Geräteupdate** bei Bedarf in den Entitätseinstellungen.
Verbindung und Aktualität bleiben getrennt: Alte Daten allein bedeuten nicht
offline. Fehlende oder unklare Werte bleiben unbekannt. Nach einem fehlgeschlagenen
Abruf wird ein früherer sicherer Leckage- oder Ventilzustand nicht als aktuell
angezeigt.

Die Entwickler haben mbar als Einheit bestätigt; 1.000 mbar entsprechen 1 bar.
Der neue Drucksensor benötigt einen gültigen Messzeitpunkt und aktuelle Telemetrie.
Das letzte Drucktestergebnis wird zusammen mit seinem Abschlusszeitpunkt
ausgewertet. Es kann älter als die aktuellen Messwerte sein. Ein bestandener
Test bestätigt nur diesen damaligen Test; er ersetzt keine aktuelle
Leckagemeldung. „Unbekannt“ bedeutet kein bestätigtes Ergebnis verfügbar.
Raumtemperatur, WLAN-Signal und Alarmanzahl werden nicht
hergeleitet. Eine leere Verbrauchsantwort bedeutet unbekannt, nicht null Liter.
Der Tagesverbrauch ist eine Summe, kein momentaner Durchfluss.

Die beiden zusätzlichen Verbrauchssensoren brauchen den ausdrücklichen
API-Vertrag für Zählerperioden und vollständig abgedeckte Stunden. Bis dahin
bleiben diese Anzeigen unbekannt. Der originale Gerätezähler wird nicht aus
Tageswerten zusammengerechnet. Ein Rückgang wird nur mit neuer Zählerperiode
und späterer Resetbeobachtung übernommen. Diese belegt weder den genauen
Resetzeitpunkt noch einen Neustart bei null; deshalb erzeugt der Sensor keine
Verbrauchsstatistik für das Energie-Dashboard. Normaler Zustandsverlauf und
Datenexport bleiben verfügbar. Der Stundenmittelwert ist eine rückblickende
Schätzung: Mengen werden zwischen Zählerbeobachtungen zeitanteilig aufgeteilt
und für eine vollständig abgedeckte Stunde durch 60 geteilt. Er zeigt weder
aktuelle Zapfungen noch kurze Spitzen. Zeitraum, Berechnungsmethode und Datenstand
stehen in den Attributen; spätere Korrekturen können nachgeführt werden. Der
Wert wird nicht als aktuelle Messung in die Langzeitstatistik geschrieben.

## Aktualisierung und Ventilaktionen

Unter **Konfigurieren** gelten standardmäßig **120 Sekunden** für den
Gerätezustand (60–900 möglich) und **30 Minuten** für den Tagesverbrauch
(bestehende Einstellungen von 15–60 Minuten bleiben lesbar). Die gemeinsamen
Tages- und Stundenabfragen erfolgen frühestens alle 30 Minuten, mit höchstens
vier Verbrauchsabfragen pro Stunde und Gerät. Serverwartezeiten werden eingehalten.

Standardmäßig zeigt die Integration nur Daten an. Unter **Wasserabsperren für
diese Geräte erlauben** wählen Sie das vorgesehene Gerät anhand von Name und
Seriennummer für einen autorisierten, beaufsichtigten Test unter sicheren
Bedingungen. Die zunächst leere Auswahl erlaubt kein Gerät. Frühere globale
Freigaben werden nicht übernommen; andere und neu erkannte Geräte bleiben gesperrt.
Die Liste enthält nur aktuell lesbare Geräte dieses Kontos mit Seriennummer.
Speichern lädt die Integration neu, ohne einen Befehl zu senden. Entfernen Sie
die Auswahl, um die Freigabe zurückzunehmen.
Verwenden Sie **Wasser absperren** am vorgesehenen Gerät.
Automationen nutzen `button.press` mit diesem Button als Ziel. Dabei gelten
dieselben Prüfungen für Freigabe, aktuellen Zustand und Auftragsjournal.
Ein Button bleibt nicht verfügbar, solange seine Gerätefreigabe oder die
Prüfung des aktuellen Zustands fehlt.

**Öffnen benötigt eine eigene Freigabe.** Wählen Sie die vorgesehene Seriennummer
zusätzlich unter **Wasseröffnen für diese Geräte erlauben**.
Die zunächst leere Auswahl erlaubt kein Gerät.
Die Absperrfreigabe und frühere globale Optionen erlauben kein Öffnen. Die
Sitzung der ausgewählten Umgebung benötigt ausdrücklich die Berechtigung `customer:valve:open`.
Ältere Sitzungen ohne diese Berechtigung behalten ihre Lese- und Absperrfunktion,
können aber nicht öffnen. Nach Freigabe des Kontos kann die Sitzung durch erneute
Anmeldung aktualisiert werden.
Auswählbar sind nur aktuell lesbare, identifizierte und online gemeldete Geräte
mit aktueller Telemetrie, bekannter Ventilstellung und ausdrücklichem Status
„keine Leckage“. Öffnen prüft den Gerätezustand erneut und quittiert keine Leckage
automatisch. Eine Ablehnung des Servers bleibt eine Ablehnung. Verwenden Sie
**Wasser öffnen** in dieser privaten Testversion nur im autorisierten,
beaufsichtigten Test. Die Vorbereitung des Clients bestätigt noch keine
Bereitstellung oder Abnahme der Produktions-API.

Die Buttons sind getrennte Aktionen. Erneutes Drücken von **Wasser absperren**
öffnet das Ventil nicht. Es gibt keine Medusa-Aktion für `valve.open_valve` oder
`valve.close_valve`. Ein ungeklärter Auftrag in beliebiger Richtung oder eine
laufende Anfrage/Nachprüfung sperrt beide Buttons. Das bisherige unbekannte
Journal bleibt erhalten; Optionsänderungen, Neuladen und Updates löschen es nicht,
um einen Gegenbefehl zu ermöglichen.

Die getrennten Auftragssensoren zeigen **Absperren angefordert** beziehungsweise
**Öffnen angefordert**, **Bestätigung wird geprüft** und anschließend ein
bestätigtes oder unbestätigtes Ergebnis. Aktion, Fortschritt, Journalstatus und
bereinigte Diagnose stehen zusätzlich in getrennten Attributen. Diese Meldungen
beschreiben den Auftrag; der Ventilsensor zeigt ausschließlich die gemeldete
physische Stellung. Befehlsabfragen laufen zeitlich begrenzt, ohne den Auftrag
erneut zu senden. Die zusätzliche Geräteabfrage zur Bestätigung wartet
mindestens 60 Sekunden seit der letzten Geräteabfrage und beachtet gemeldete
Abfragesperren. Die Aktualisierung der physischen Stellung kann deshalb länger
dauern. Ein neuer bewusster Auftrag benötigt weiterhin eine frische
Vorabfrage; gespeicherte Daten ersetzen diese Prüfung nicht.

Jeder Auftrag wird höchstens einmal gesendet. Die Annahme bestätigt noch
keine Ventilbewegung: Dafür muss der aktuelle Gerätezustand die angeforderte Stellung
bestätigen. Nach Timeout oder Neustart bleibt ein ungeklärter Auftrag ungewiss,
während der Zustand abgefragt wird; er wird nicht automatisch wiederholt.
Wiederholen Sie einen unklaren Auftrag nicht. Prüfen Sie das Gerät nach dem
vorgesehenen Medusa-Ablauf.

Nach erneuter Anmeldung lässt sich ein vorhandener Auftrag ausschließlich lesend
unter demselben geprüften Kundenkonto und derselben API-Umgebung nachprüfen.
Verwendet werden nur seine gespeicherte Auftrags-ID oder der exakte ursprüngliche
Idempotenzschlüssel; kein anderer Auftrag wird anhand von Zeit oder Ventilstellung
zugeordnet. Ursprüngliche Sitzung und Aktion bleiben im Journal erhalten.
Unbekannte, abgelaufene, fehlende (404) oder ungültige Antworten sperren beide
Aktionen weiterhin. Das genaue Neun-Felder-Schema und die Zeitstempelregeln
bleiben unverändert.

Einrichtung, Start, Wiederverbindung, Optionsänderungen und Neuanmeldung lösen
keine automatische Ventilaktion aus. Die Integration **ersetzt weder** den
Medusa-Geräteschutz noch die Medusa-App, fachliche Alarmbearbeitung oder die
Kontrolle vor Ort.

## Hilfe

| Beobachtung | Nächster Schritt |
| --- | --- |
| Neue Anmeldung nötig | In derselben Umgebung anmelden |
| Erwartetes Gerät fehlt | Konto und Umgebung prüfen; Gerätezuordnung durch Medusa klären lassen |
| Zustand unbekannt oder nicht verfügbar | Aktualität und Medusa-App prüfen; keinen sicheren Zustand ableiten |
| Server nicht verfügbar oder Abfragelimit erreicht | Wiederholung bzw. Wartezeit abwarten; erneute Einrichtung behebt keine Backend-Störung |
| Ausgang der Absperrung unklar | Physisches Ventil im vorgesehenen Verfahren kontrollieren; nicht automatisch erneut senden |
| Öffnen nicht verfügbar | Gewählte Umgebung, separate Seriennummernfreigabe, Sitzungsberechtigung, aktuellen Status „keine Leckage“ und ungeklärte Aufträge prüfen |

Entfernen Sie den Eintrag unter **Einstellungen → Geräte & Dienste**.
Die Integration versucht, ihre eigene HA-Sitzung zu widerrufen, und entfernt ihre
lokalen Sitzungsdaten. Offline kann das lokale Entfernen ohne bestätigten Widerruf
beim Server abgeschlossen werden. Normales Neuladen widerruft die Sitzung nicht.
Die Home-Assistant-Historie bleibt erhalten.
Ein ungeklärtes Ventilauftragsjournal bleibt auch nach Entfernen des Eintrags lokal
erhalten. Lassen Sie den Ausgang prüfen, bevor diese Historie entfernt wird;
löschen Sie sie nicht, um einen ungeklärten Auftrag zu umgehen. Ein früher
bestätigter Auftrag bestätigt nicht die aktuelle Ventilstellung.

## Datenschutz und Rückmeldungen

Home Assistant speichert E-Mail, Kunden-/Sitzungskennungen und Zugangs-/
Aktualisierungstokens lokal, auch in einer privaten `.storage`-Datei.
Ein privates lokales Auftragsjournal erhält unklare Ventilaufträge über
Neustarts hinweg, ohne sie erneut zu senden.
Schützen Sie Home Assistant und seine Sicherungen; geben Sie diese Dateien nicht
weiter. Zugangsdaten gehen nur an die gewählte feste HTTPS-Umgebung.
Weiterleitungen werden blockiert. Passwörter, Tokens und vollständige
Serverantworten werden nicht protokolliert. Diagnosedaten lassen Zugangsdaten,
Konto-/Gerätekennungen und Verbrauchswerte aus; vor Weitergabe trotzdem prüfen.

Rückmeldungen zum privaten Test gehen an das Medusa-Projektteam. Bei einem
Geräteproblem, Leck oder unklaren physischen Ventilzustand nutzen Sie den
[Medusa Support](https://support.medusa-protect.com). Sicherheitslücken über
den privaten Meldeweg unter [Sicherheit](SECURITY.md) melden.

[Änderungen](CHANGELOG.md) · [Tests](docs/TESTING.md) ·
[Mitwirken](CONTRIBUTING.md) · [Apache-2.0-Lizenz](LICENSE)
