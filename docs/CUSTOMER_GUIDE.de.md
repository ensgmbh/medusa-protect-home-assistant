# Medusa Protect — Anleitung für Home Assistant

**Deutsch** · [English](CUSTOMER_GUIDE.md) · [Übersicht](../README.de.md)

[Installation](#installation) · [Einrichtung](#kundenkonto-verbinden) ·
[Fragen zur Installation](#fragen-zur-installation) ·
[Dashboard](#dashboard-gestalten) · [Ventilsteuerung](#ventilsteuerung) ·
[Anzeigen](#anzeigen-und-ihre-bedeutung) · [Fehlerbehebung](#fehlerbehebung) ·
[Updates](#updates-und-wiederherstellung) · [Datenschutz](#daten-und-datenschutz)

## Voraussetzungen

- **Home Assistant ab 2026.5.0** mit einer aktuellen Sicherung.
- Ein installiertes Medusa-Gerät, das Ihrem Medusa-Kundenkonto zugeordnet ist.
- E-Mail-Adresse und Passwort dieses Kontos aus der Medusa-App.
- Internetzugang von Home Assistant zur Medusa-Cloud.
- Ein Administratorkonto in Home Assistant für die Installation.
- Der integrierte Marketplace ab Home Assistant 2026.11 oder
  [HACS](https://www.hacs.xyz/docs/use/) bei Home Assistant 2026.5–2026.10.
  Die manuelle Installation benötigt Zugriff auf das Home-Assistant-Konfigurationsverzeichnis.

Home Assistant verbindet sich über eine eigene Kundensitzung mit der
Medusa-Cloud und erkennt die Geräte dieses Kontos. Ein Operations-Konto, lokales
Gateway, MQTT-Broker oder eine eingehende Portweiterleitung ist dafür nicht nötig.
Diese Angaben beschreiben die Verbindung von Home Assistant. Sie sind keine
vollständige Firewall-Spezifikation für das installierte Wassergerät.

## Installation

### Aus dem Katalog (empfohlen)

Medusa Protect ist im HACS-Katalog gelistet. Eine eigene Repository-URL muss
nicht hinzugefügt werden. Der Einstieg hängt von Ihrer Home-Assistant-Version ab:

| Home-Assistant-Version | Einstieg |
| --- | --- |
| Ab 2026.11 | **Einstellungen → Marketplace** |
| 2026.5–2026.10 | **HACS** in der Seitenleiste; falls noch nicht vorhanden, zuerst HACS installieren |

1. Den Katalog für Ihre Version öffnen. Bei der ersten Nutzung gegebenenfalls
   den Hinweis zu Community-Inhalten lesen und bestätigen.
2. Nach **Medusa Protect** suchen. Bei aktiven Filtern **Integrationen** wählen
   und auch noch nicht installierte Projekte anzeigen.
3. Medusa Protect öffnen und die aktuelle stabile Version installieren.
   Das zugehörige Repository ist `ensgmbh/medusa-protect-home-assistant`.
4. Bei HACS nach dem Herunterladen Home Assistant neu starten. Der Marketplace
   kann direkt zur Einrichtung führen; einer angezeigten Neustartaufforderung folgen.
5. Mit der [Einrichtung des Kundenkontos](#kundenkonto-verbinden) fortfahren.

Die [offizielle Marketplace-Anleitung](https://www.home-assistant.io/integrations/marketplace/)
beschreibt den Katalog ab Home Assistant 2026.11. Medusa Protect bleibt eine
separat installierte und von Medusa gepflegte Integration, kein Bestandteil
von Home Assistant Core.

### Manuelle Installation

1. Die [Versionsseite](https://github.com/ensgmbh/medusa-protect-home-assistant/releases)
   öffnen und das Integrations-ZIP der gewünschten stabilen Version herunterladen.
2. Daraus den Ordner `custom_components/medusa_protect` in das
   Home-Assistant-Konfigurationsverzeichnis entpacken. Der fertige Pfad muss
   `<config>/custom_components/medusa_protect/manifest.json` lauten.
3. Prüfen, dass kein zweiter verschachtelter Ordner `custom_components` entstanden ist.
4. Home Assistant neu starten und das Konto verbinden.

Verwenden Sie das vollständige Versionspaket und mischen Sie keine Dateien
unterschiedlicher Versionen.

### Fragen zur Installation

**Muss ich noch ein benutzerdefiniertes Repository hinzufügen?**
Nein. Suchen Sie Medusa Protect direkt im oben beschriebenen Katalog.

**Ich habe Medusa Protect bereits über ein eigenes Repository installiert. Muss ich neu anfangen?**
Nein. Behalten Sie den bestehenden Medusa-Eintrag, Geräte, Dashboards und
Freigaben. Aktualisieren Sie über den vorhandenen Installationsweg. Beim Update
auf Home Assistant ab 2026.11 übernimmt der Marketplace bestehende
HACS-Installationen. Löschen Sie den Medusa-Eintrag oder gespeicherte Daten
nicht allein wegen des geänderten Installationswegs.

**Ist Medusa Protect damit in Home Assistant Core enthalten?**
Nein. Die Integration wird separat installiert und von Medusa gepflegt. Die
Katalogaufnahme bedeutet keine Zertifizierung oder Supportzusage von Home Assistant.

**Funktioniert die Integration ohne Internet?**
Home Assistant benötigt die Medusa-Cloud für Messwerte und Befehle. Die
Katalogaufnahme ergänzt keine lokale MQTT- oder Modbus-Verbindung.

## Kundenkonto verbinden

1. **Einstellungen → Geräte & Dienste → Integration hinzufügen** öffnen.
2. Nach **Medusa Protect** suchen.
3. Für ein normales Medusa-Kundenkonto **Produktion** beibehalten.
4. Medusa-E-Mail-Adresse und Passwort eingeben. Die Integration speichert das
   Passwort nicht, sondern ihre eigenen Sitzungstokens lokal.
5. Das erkannte Gerät öffnen und Name sowie Seriennummer prüfen.

Die Integration startet mit aktiven Anzeigen und deaktivierten Ventilaktionen.
Einrichtung und Speichern der Optionen bewegen das Ventil nicht.

**Entwicklung** ist eine getrennte Umgebung für vereinbarte Entwicklungstests.
Dort bestehen eigene Konten und Geräte. Eine erneute Anmeldung behält Konto und
Umgebung des Eintrags bei. Wechseln Sie nicht die Umgebung, um eine Störung zu
umgehen, und kopieren Sie keine Zugangstokens aus der App.

Fehlt das erwartete Gerät, prüfen Sie seine Kontozuordnung in der Medusa-App und
wenden Sie sich an den [Medusa Support](https://support.medusa-protect.com).
Ein anderes gefundenes Gerät ersetzt nicht die vorgesehene Hardware.

## Dashboard gestalten

Öffnen Sie das Medusa-Gerät unter **Einstellungen → Geräte & Dienste** und
übernehmen Sie die gewünschten Entitäten über **Zum Dashboard hinzufügen**.
Die Standardkarten von Home Assistant reichen dafür aus; eine zusätzliche
Dashboard-Erweiterung wird nicht benötigt.

Für einen schnellen Überblick eignen sich drei Bereiche:

| Bereich | Empfohlene Anzeigen |
| --- | --- |
| Aktueller Zustand | Leckage erkannt, Ventilzustand, Verbindung, Datenaktualität |
| Messwerte und Verlauf | Wasserdruck, Wassertemperatur, Wasserverbrauch heute, Letzter Drucktest, Letzter Drucktest – Zeitpunkt |
| Wasser steuern | Aktueller Absperrauftrag, Aktueller Öffnungsauftrag, Wasser absperren, Wasser öffnen |

Zeigen Sie den aktuellen Leckagestatus neben dem letzten Drucktestergebnis und
dessen Zeitpunkt an. Beide beantworten unterschiedliche Fragen und sollten nicht
zu einer einzigen grünen „Alles in Ordnung“-Anzeige zusammengefasst werden.
Eine Bestätigungsabfrage in der Steuerungskarte kann einen zusätzlichen bewussten
Schritt vor dem Tastendruck schaffen. Gerätefreigaben und Auftragsprüfungen
gelten unabhängig von der verwendeten Karte.

Namen und Entitätskennungen hängen vom Gerät und Ihrer bisherigen Einrichtung ab.
Wählen Sie die Entitäten Ihres Geräts aus, statt Kennungen eines anderen Kunden
zu übernehmen. Die Seriennummer hilft bei der Zuordnung, sollte aber nicht
öffentlich geteilt werden.

## Ventilsteuerung

### Gewünschte Aktionen freigeben

Unter **Einstellungen → Geräte & Dienste → Medusa Protect → Konfigurieren**:

1. Das vorgesehene Gerät unter **Wasserabsperren für diese Geräte erlauben**
   auswählen, wenn Home Assistant die Wasserzufuhr schließen dürfen soll.
2. Dasselbe Gerät zusätzlich unter **Wasseröffnen für diese Geräte erlauben**
   auswählen, wenn Home Assistant sie öffnen dürfen soll.
3. Seriennummer prüfen und speichern.

Beide Listen sind anfangs leer. Neu erkannte Geräte bleiben bis zu ihrer Auswahl
gesperrt. Die Absperrfreigabe erlaubt kein Öffnen. Um eine Freigabe zurückzunehmen,
entfernen Sie das Gerät aus der jeweiligen Liste.

Öffnen benötigt außerdem die entsprechende Berechtigung Ihres Medusa-Kontos.
Das Gerät muss aktuell lesbar und online sein, mit frischen Daten, bekannter
Ventilstellung und ausdrücklichem Status „keine Leckage“. Vor dem Auftrag wird
der Zustand erneut geprüft. Die Integration quittiert keinen Alarm, um das
Öffnen zu ermöglichen.

### Aktion auslösen und Ergebnis lesen

**Wasser absperren** schließt, **Wasser öffnen** öffnet. Es sind getrennte
Schaltflächen: Ein zweiter Druck auf den Absperrbutton öffnet das Ventil nicht.

| Auftragsanzeige | Bedeutung |
| --- | --- |
| Absperren angefordert / Öffnen angefordert | Die Aktion wurde angestoßen; eine Bewegung ist noch nicht bestätigt |
| Wartet auf Übertragung / Übertragen, unbestätigt / Bestätigung wird geprüft | Die abschließende Gerätebestätigung steht aus |
| Vom Gerät bestätigt | Das Gerät hat die Endstellung zu diesem Auftrag bestätigt |
| Abgelehnt | Der Auftrag wurde abgelehnt |
| Zeitüberschreitung, ungeklärt / Ausgang ungeklärt / Nicht bestätigt – prüfen | Das Ergebnis steht nicht fest; Anlage vor weiterer Aktion prüfen |

Der **Ventilzustand** zeigt davon unabhängig die vom Gerät gemeldete Stellung.
Ein früher bestätigter Auftrag beweist nicht die heutige Ventilstellung.
Die Bestätigung kann länger dauern als die erste API-Antwort: Die Nachprüfung
liest ausschließlich den Status und beachtet die Abfragegrenzen des Dienstes.

Pro bewusster Aktion wird ein Auftrag gesendet. Bleibt sein Ausgang unklar,
sind beide Richtungen gesperrt. Neustart, Wiederverbindung und Updates senden
den Auftrag nicht erneut und heben diese Sperre nicht auf. Prüfen Sie die
Medusa-App und bei Bedarf die Anlage mit einer Person vor Ort. Kann der Ausgang
nicht geklärt werden, hilft der Medusa Support. Löschen Sie weder den Eintrag
noch sein Journal, um eine Sperre zu umgehen.

### Auftragsverlauf

**Aktueller Absperrauftrag** und **Aktueller Öffnungsauftrag** beschreiben den
Fortschritt von Schaltaufträgen, keine vollständige Schalthistorie. Dauerhaft
bleibt der neueste Auftrag je Gerät gespeichert. Ein geklärter Auftrag kann
durch eine spätere Aktion in der Gegenrichtung ersetzt werden. Nach einem
Neustart kann die ältere Richtung deshalb **Kein Auftrag** anzeigen. Das
bedeutet nicht, dass die frühere Aktion nie stattgefunden hat. Der von Home
Assistant aufgezeichnete Entitätsverlauf ist davon unabhängig.

### Automationen

Home-Assistant-Automationen können `button.press` mit dem jeweiligen Medusa-Button
als Ziel verwenden. Dabei gelten dieselben Gerätefreigaben, Zustandsprüfungen
und Sperren bei ungeklärten Aufträgen. Die Integration stellt keinen allgemeinen
Auf/Zu-Schalter bereit.

Planen Sie Aktionen passend zur tatsächlichen Anlage. Öffnen Sie insbesondere
nicht automatisch nach einer Leckagemeldung, Netzunterbrechung oder einem
Neustart. Die Integration selbst öffnet oder schließt nicht allein durch
Installation, Neuladen oder Wiederverbindung.

## Anzeigen und ihre Bedeutung

| Anzeige | Einheit oder Zustände | Bedeutung |
| --- | --- | --- |
| Wasserdruck | bar | Bestätigter Druckmesswert; ohne aktuellen Wert unbekannt |
| Wassertemperatur | °C | Gemeldete Wassertemperatur |
| Wasserverbrauch heute | L | Summe des aktuellen Tages in der Home-Assistant-Zeitzone |
| Leckage erkannt | Leckage / keine Leckage / unbekannt | Aktuell gemeldeter Leckagestatus; unbekannt bedeutet nicht keine Leckage |
| Ventilzustand | Offen / geschlossen / öffnet / schließt / unbekannt | Vom Gerät gemeldete Stellung, unabhängig vom Auftragsfortschritt |
| Verbindung | Online / offline / unbekannt | Gemeldete Geräteverbindung, getrennt vom Alter der Messwerte |
| Datenaktualität | Aktuell / veraltet / unbekannt | Gemeldete Aktualität der Gerätedaten |
| Letzter Drucktest | Bestanden / nicht bestanden / nicht eindeutig / unbekannt | Letztes bestätigtes Testergebnis |
| Letzter Drucktest – Zeitpunkt | Zeitstempel | Abschlusszeit dieses Tests, nicht der letzte Datenabruf |
| Letztes Geräteupdate | Zeitstempel | Gemeldeter Datenzeitpunkt; standardmäßig deaktiviert |
| Aktueller Absperrauftrag | Auftragsstatus | Aktuell gespeicherter Schließauftrag gemäß dem oben beschriebenen Auftragsverlauf |
| Aktueller Öffnungsauftrag | Auftragsstatus | Aktuell gespeicherter Öffnungsauftrag gemäß dem oben beschriebenen Auftragsverlauf |
| Wasser absperren | Button | Bewusster Schließauftrag; Freigabe erforderlich |
| Wasser öffnen | Button | Bewusster Öffnungsauftrag; eigene Geräte- und Kontofreigabe erforderlich |

Ein nicht bestandener letzter Drucktest bleibt als solcher sichtbar, auch wenn
das Gerät aktuell keine Leckage meldet. Umgekehrt garantiert ein bestandener
Test nicht den aktuellen Zustand. Ein unbekanntes Ergebnis bedeutet, dass kein
bestätigter Testausgang vorliegt. Die Integration zeigt vorhandene Tests an;
sie startet keinen Drucktest.

Eine leere Verbrauchsantwort bedeutet unbekannt, nicht null Liter. Nach einem
fehlgeschlagenen Geräteabruf wird ein früherer sicherer Leckage- oder Ventilwert
nicht als aktuell angezeigt. Momentandurchfluss, Raumtemperatur, WLAN-Signal
und Alarmanzahl werden nicht hergeleitet.

### Zusätzliche Verbrauchsanzeigen

**Gesamtzählerstand** und **Durchfluss Ø – letzte volle Stunde** sind standardmäßig
deaktiviert. Die dafür nötigen Daten stehen im produktiven Dienst derzeit nicht
zur Verfügung. Diese Anzeigen gehören daher nicht zum aktuell verfügbaren
Funktionsumfang. Lassen Sie sie deaktiviert, bis Medusa die Unterstützung für
Ihr Konto bekannt gibt.

Bei vorhandener Unterstützung stammt der Zähler aus Gerätebeobachtungen und
wird nicht aus Tageswerten aufsummiert. Er kann zurückgesetzt werden und ist
kein garantierter Lebenszeitzähler. Der Stundenwert ist eine rückblickende
Schätzung für eine vollständig abgedeckte Stunde, kein Momentandurchfluss.
Beide liefern derzeit keine Verbrauchsstatistik für das Energie-Dashboard.

## Aktualisierungsintervalle

| Daten | Standard | Was der Abruf bedeutet |
| --- | --- | --- |
| Gerätezustand und Messwerte | 120 Sekunden | Neuesten gespeicherten Stand aus der Medusa-Cloud lesen |
| Verbrauch | 30 Minuten | Tageswert und gegebenenfalls verfügbare unterstützte Verbrauchsdaten lesen |
| Auftragsbestätigung | Begrenzte Nachprüfungen nach einer bewussten Aktion | Ausgang lesen, ohne die Aktion erneut zu senden |

Der Geräteabruf ist zwischen 60 und 900 Sekunden einstellbar. Häufigeres Abfragen
erzwingt keine neue Messung am Wassergerät. Reguläre Messwerte können stündlich
eintreffen; Datenzeitpunkt und Aktualitätsanzeige helfen bei der Einordnung.

Gemeinsame Verbrauchsabfragen erfolgen frühestens alle 30 Minuten, mit höchstens
vier Versuchen pro Stunde und Gerät. Ein früher eingestellter niedrigerer Wert
umgeht diese Grenze nicht. Eine serverseitige Wartezeit kann den Abruf zusätzlich
verzögern und bleibt über Home-Assistant-Neustarts gespeichert. Ein Verbrauchslimit
betrifft die Verbrauchswerte; die Geräteüberwachung bleibt davon getrennt.
Aktionen benötigen weiterhin alle normalen Voraussetzungen.

## Fehlerbehebung

### Automatische Wiederverbindung

Die Integration erneuert ihre Medusa-Anmeldung automatisch. Unterstützt der
Medusa-Dienst die sichere Wiederherstellung, werden vorübergehende
Verbindungsfehler mit zunehmenden Wartezeiten erneut geprüft, auch nach einem
Home-Assistant-Neustart. Behalten Sie den vorhandenen Eintrag und seine privaten
Speicherdateien. Nicht verfügbare Werte während einer Störung bestätigen keinen
aktuellen Geräte- oder Ventilzustand.

Dabei wird kein Ventilbefehl wiederholt und kein Passwort gespeichert. Ein
ausdrücklich widerrufener Zugang, abgelaufene Zugangsdaten oder ein überschrittenes
Wiederherstellungsfenster benötigen weiterhin eine erneute Anmeldung. Bei einem
älteren Medusa-Dienst gilt dies auch für einen unklaren Ausgang der Erneuerung:
Ein möglicherweise bereits verbrauchter Anmeldeschlüssel wird nicht blind erneut
verwendet.

| Beobachtung | Nächster Schritt |
| --- | --- |
| Medusa Protect fehlt im Katalog | Nach Medusa Protect suchen, Kategoriefilter entfernen und noch nicht installierte Integrationen anzeigen; Katalog-/GitHub-Erreichbarkeit prüfen und die Katalogaktualisierung abwarten |
| Medusa Protect fehlt unter Integration hinzufügen | Abgeschlossenen Download/Installation prüfen, einer Neustartaufforderung folgen und Browserseite neu laden; bei manueller Installation auch den Verzeichnispfad prüfen |
| Anmeldung scheitert | Medusa-Kundenzugang und Umgebung prüfen; bei entsprechender Aufforderung den vorhandenen Eintrag neu anmelden |
| Erwartetes Gerät fehlt | Kontozuordnung mit Medusa Support klären |
| Werte sind unbekannt oder nicht verfügbar | Verbindung, Aktualität und Medusa-App prüfen; keinen sicheren Zustand ableiten |
| Verbrauch fehlt, andere Werte funktionieren | Wartezeit des Dienstes ablaufen lassen; wiederholtes Neuladen verkürzt sie nicht |
| Ventilbutton ist nicht verfügbar | Separate Gerätefreigabe, aktuelle Daten und ungeklärte Aufträge prüfen; Öffnen benötigt zusätzlich Kontoberechtigung und Status „keine Leckage“ |
| Keine sichere Bestätigung einer Aktion | Auftragsstatus und tatsächliche Anlage prüfen; nicht automatisch wiederholen oder Gegenbefehl senden |
| Letzter Drucktest nicht bestanden, aktuell keine Leckage | Unterschiedliche Beobachtungen; Testzeitpunkt und Medusa-Gerätehinweise prüfen |
| Ältere Auftragsrichtung zeigt nach Neustart Kein Auftrag | Dauerhaft bleibt nur der neueste Auftrag je Gerät gespeichert; siehe Auftragsverlauf |

Für einen Integrationsfehler helfen Versionsnummern von Integration und Home
Assistant, Installationsweg, ungefähre Uhrzeit und eine kurze Beschreibung zur
Reproduktion. Prüfen Sie Diagnosedownloads vor dem Anhängen. Veröffentlichen Sie
keine Passwörter, Tokens, Kontodaten, Seriennummern, vollständigen Serverantworten
oder persönlichen Verbrauchsverläufe.

## Updates und Wiederherstellung

1. Home Assistant sichern und die Versionshinweise des Ziels lesen.
2. Bei Marketplace-Installation über **Einstellungen → Updates** aktualisieren,
   bei älteren unterstützten Versionen über HACS oder den Integrationsordner durch den vollständigen
   Laufzeitordner des Versionspakets ersetzen.
3. Home Assistant neu starten und Integrationsversion sowie das richtige Gerät prüfen.
4. Aktuelle Ventilstellung und vorhandene Aufträge kontrollieren. Das Update
   selbst löst keine Aktion aus.

Behalten Sie das letzte funktionierende Paket und die Sicherung. Ein Rückstieg
muss den Kompatibilitätshinweisen der Zielversion folgen: Ältere Versionen
verstehen möglicherweise neuere Sitzungs- oder Auftragsjournalformate nicht.
Löschen Sie keine `.storage`-Dateien und spielen Sie kein älteres Journal ein,
um einen ungeklärten Auftrag freizugeben. Bei einem offenen Auftrag oder unklarer
Kompatibilität vor der Wiederherstellung Medusa Support kontaktieren. Version
1.0.0 kann eine ausstehende wiederherstellbare Sitzungserneuerung aus 1.0.1 nicht
fortsetzen. Lassen Sie die Erneuerung abschließen oder wenden Sie sich vor einem
Rückstieg an Medusa Support. Behalten Sie die bestehenden privaten Speicherdateien.

## Daten und Datenschutz

Das Passwort wird nur zur Anmeldung verwendet und von der Integration nicht
gespeichert. Home Assistant speichert E-Mail-Adresse, Kunden-/Sitzungskennungen
sowie Zugangs- und Aktualisierungstokens lokal, auch in privaten `.storage`-Dateien.
Ein eigenes Journal bewahrt ungeklärte Ventilaufträge; ein Verbrauchsspeicher
erhält Abfragekontingente und Wartezeiten. Schützen Sie diese Daten und Ihre
Home-Assistant-Sicherungen.

Zugangsdaten werden ausschließlich an die gewählte feste HTTPS-Umgebung von
Medusa übertragen. Weiterleitungen werden abgelehnt. Logs enthalten keine
Passwörter, Tokens oder vollständigen Serverantworten. Diagnosedownloads lassen
Zugangsdaten, Konto-/Gerätekennungen und Verbrauchswerte aus. Prüfen Sie sie
trotzdem vor einer Weitergabe.

Zum Lesen von Medusa-Daten und Senden von Befehlen ist eine Internetverbindung
nötig. Ein Verbindungsfehler in Home Assistant belegt für sich keinen Gerätedefekt.
Verwenden Sie bei Bedarf die Medusa-App und das vorgesehene Sicherheitsverfahren
der Anlage.

### Integration entfernen

Den Eintrag unter **Einstellungen → Geräte & Dienste** entfernen. Die Integration
versucht, ihre eigene Medusa-Sitzung zu widerrufen, und entfernt lokale
Sitzungsdaten. Offline kann das lokale Entfernen ohne bestätigten Widerruf am
Server abgeschlossen werden. Normales Neuladen widerruft die Sitzung nicht.

Ein ungeklärtes Auftragsjournal bleibt nach dem Entfernen bewusst erhalten.
Lassen Sie den Ausgang klären, bevor diese Historie entfernt wird. Entfernen der
Integration bewegt das Ventil nicht. Vorhandener Home-Assistant-Verlauf bleibt
gemäß dessen eigenen Aufbewahrungseinstellungen erhalten.

## Hilfe

[Medusa Support](https://support.medusa-protect.com) unterstützt bei Konto, Gerät
und Installation. [GitHub Issues](https://github.com/ensgmbh/medusa-protect-home-assistant/issues)
ist für reproduzierbare Integrationsfehler und Funktionswünsche vorgesehen.
[Sicherheitslücken](../SECURITY.md) haben einen eigenen vertraulichen Meldeweg.
