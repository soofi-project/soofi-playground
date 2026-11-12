# Betriebsanleitung Hydraulische Presse HP-250

Synthetisches Beispieldokument für usecases/manual-qa. Hersteller, Maschine
und alle Werte sind erfunden.

Dokument-Nr. BA-HP250-DE, Ausgabe 3.2, Stand 2026-06

## 1 Sicherheit

### 1.1 Bestimmungsgemäße Verwendung

Die HP-250 ist eine hydraulische Säulenpresse zum Umformen, Stanzen und
Einpressen von Metallteilen. Sie darf nur mit einem geprüften Werkzeug und nur
bei geschlossener Schutzeinrichtung betrieben werden. Das Verpressen von
Kunststoffen mit Glasfaseranteil über 30 % ist nicht zulässig.

### 1.2 Personal

Bedienen darf die Presse nur unterwiesenes Personal ab 18 Jahren. Arbeiten am
Hydrauliksystem sind ausschließlich Hydraulikfachkräften vorbehalten; Arbeiten
an der elektrischen Ausrüstung ausschließlich Elektrofachkräften nach
DIN VDE 0105-100.

### 1.3 Schutzeinrichtungen

Der Arbeitsraum ist vorne durch einen Sicherheitslichtvorhang (Typ 4,
Auflösung 14 mm) und seitlich und hinten durch feste trennende
Schutzeinrichtungen gesichert. Der Sicherheitsabstand des Lichtvorhangs zum
Gefahrenbereich beträgt 320 mm und darf nicht verringert werden. Die
Nachlaufzeit des Stößels ist jährlich mit einem Nachlaufmessgerät zu prüfen;
der Grenzwert beträgt 180 ms.

### 1.4 Not-Halt

Not-Halt-Taster befinden sich am Bedienpult und an der Zweihandbedienung.
Nach Betätigen eines Not-Halt-Tasters fährt der Stößel nicht zurück, sondern
bleibt in seiner Position stehen. Zum Wiederanlauf: Ursache beseitigen,
Not-Halt-Taster entriegeln, an der HMI „Quittieren" drücken, dann die
Taste „Grundstellung" betätigen.

## 2 Technische Daten

| Größe | Wert |
|---|---|
| Nennpresskraft | 2500 kN |
| Hub max. | 400 mm |
| Eilganggeschwindigkeit ab | 220 mm/s |
| Pressgeschwindigkeit | 5–25 mm/s |
| Rückhubgeschwindigkeit | 180 mm/s |
| Tischfläche (B × T) | 1200 × 900 mm |
| Max. Systemdruck | 280 bar |
| Antriebsleistung | 37 kW |
| Tankinhalt | 450 l |
| Hydrauliköl | HLP 46 nach DIN 51524-2 |
| Anschlussspannung | 400 V, 50 Hz, 3/PE |
| Vorsicherung | 80 A gL |
| Schalldruckpegel am Arbeitsplatz | 78 dB(A) |
| Gewicht | 14,8 t |

## 3 Inbetriebnahme

### 3.1 Aufstellung

Die Presse ist auf einem Fundament nach Fundamentplan FP-HP250 aufzustellen
und mit vier Ankerbolzen M30 zu befestigen. Die Tischoberfläche ist mit einer
Maschinenwasserwaage auszurichten; zulässige Abweichung 0,05 mm/m.

### 3.2 Erstbefüllung Hydraulik

Das Öl ist ausschließlich über den Befüllfilter (10 µm) am Tankdeckel
einzufüllen, nie direkt in den Tank. Füllstand bis zur Markierung MAX am
Schauglas. Nach dem ersten Einschalten die Anlage im Einrichtbetrieb fünf
vollständige Hübe ohne Werkzeug fahren lassen, um das System zu entlüften,
und den Füllstand danach erneut prüfen.

### 3.3 Drehrichtung der Pumpe

Vor dem ersten Start ist die Drehrichtung des Pumpenmotors durch kurzes
Antippen zu prüfen (Pfeil auf dem Lüfterdeckel). Falsche Drehrichtung zerstört
die Pumpe innerhalb weniger Sekunden. Bei falscher Drehrichtung zwei Phasen
an der Einspeisung tauschen — nicht am Motor.

## 4 Betrieb

### 4.1 Betriebsarten

- **Einrichtbetrieb**: Stößelbewegung nur mit Tippbetrieb, Geschwindigkeit auf
  10 mm/s begrenzt, Lichtvorhang aktiv.
- **Einzelhub**: ein Hub pro Betätigung der Zweihandbedienung.
- **Automatik**: Dauerhub, nur mit angeschlossener Zuführung und
  freigegebenem Werkzeugdatensatz.

### 4.2 Werkzeugwechsel

1. Stößel in die untere Stellung fahren, bis Ober- und Unterwerkzeug
   aufeinanderliegen.
2. Hauptschalter aus und mit Vorhängeschloss sichern.
3. Schnellspanner des Oberwerkzeugs lösen (hydraulische Spannelemente,
   Spanndruck 160 bar), Stößel im Einrichtbetrieb nach oben fahren.
4. Werkzeug mit dem Werkzeugwechselwagen WW-2 entnehmen.
5. Neues Werkzeug einsetzen, Werkzeugdatensatz an der HMI anwählen und die
   Schließhöhe prüfen.

Werkzeuge über 800 kg dürfen nur mit dem Werkzeugwechselwagen WW-2 bewegt
werden.

### 4.3 Schließhöhe und Kraftbegrenzung

Die Schließhöhe ist im Werkzeugdatensatz hinterlegt. Die Kraftbegrenzung ist
werkseitig auf 2500 kN eingestellt und kann an der HMI pro Werkzeug
niedriger, aber nie höher eingestellt werden.

## 5 Wartung

### 5.1 Wartungsplan

| Intervall | Tätigkeit |
|---|---|
| täglich | Ölstand am Schauglas prüfen; Lichtvorhang mit Prüfstab 14 mm testen |
| wöchentlich | Hydraulikleitungen und Verschraubungen auf Leckage sichtprüfen |
| alle 500 Betriebsstunden | Rücklauffilter-Verschmutzungsanzeige prüfen; Säulenführungen schmieren (Fett KP2K) |
| alle 2000 Betriebsstunden oder jährlich | Hydrauliköl-Probe zur Laboranalyse; Rücklauffilter wechseln |
| alle 6000 Betriebsstunden | Hydrauliköl komplett wechseln; Saugfilter reinigen |
| jährlich | Nachlaufmessung (siehe 1.3); Prüfung der Druckspeicher durch befähigte Person |
| alle 6 Jahre | Hydraulikschlauchleitungen austauschen |

### 5.2 Ölwechsel

1. Presse in Grundstellung fahren, Hauptschalter aus und sichern.
2. Druckspeicher über das Entlastungsventil V12 entladen und am Manometer
   prüfen, dass 0 bar anliegen.
3. Öl im betriebswarmen Zustand (ca. 40 °C) über den Ablasshahn ablassen.
4. Saugfilter ausbauen und reinigen, Tank mit fusselfreiem Tuch auswischen.
5. Neues Öl über den Befüllfilter einfüllen (siehe 3.2) und entlüften.

Altöl ist als gefährlicher Abfall zu entsorgen (Abfallschlüssel 13 01 10*).

### 5.3 Ersatzteile

| Teil | Bestellnummer |
|---|---|
| Rücklauffilterelement 10 µm | HP250-F-110 |
| Saugfilter | HP250-F-020 |
| Dichtungssatz Hauptzylinder | HP250-D-300 |
| Dichtungssatz Spannelement | HP250-D-160 |
| Prüfstab Lichtvorhang 14 mm | HP250-S-014 |
| Proportionalventil Hauptzylinder | HP250-V-050 |

## 6 Störungen

### 6.1 Fehlercodes an der HMI

| Code | Meldung | Ursache | Abhilfe |
|---|---|---|---|
| E101 | Öltemperatur hoch | Öl über 60 °C; Kühler verschmutzt oder Kühlwasser fehlt | Kühler reinigen, Kühlwasserzulauf prüfen; Presse schaltet bei 70 °C ab |
| E102 | Ölstand niedrig | Leckage oder zu wenig Öl | Leckage suchen, Öl nachfüllen (siehe 3.2) |
| E115 | Filter verschmutzt | Differenzdruck am Rücklauffilter über 3,5 bar | Rücklauffilter wechseln |
| E203 | Systemdruck nicht erreicht | Pumpe verschlissen, Druckbegrenzungsventil verstellt, interne Leckage | Hydraulikfachkraft hinzuziehen |
| E310 | Lichtvorhang unterbrochen | Gegenstand im Schutzfeld, Verschmutzung | Schutzfeld freimachen, Sender und Empfänger reinigen, quittieren |
| E311 | Lichtvorhang Fehler | Interner Fehler, Kabelbruch | Gerät tauschen; Presse darf nicht ohne Lichtvorhang betrieben werden |
| E420 | Nachlaufzeit überschritten | Nachlauf über 180 ms | Presse stilllegen, Hersteller-Service verständigen |
| E501 | Werkzeugdatensatz fehlt | Kein oder ungültiger Datensatz angewählt | Datensatz an der HMI anwählen |

### 6.2 Stößel sinkt langsam ab

Sinkt der Stößel bei abgeschalteter Pumpe mehr als 2 mm pro Minute ab, liegt
eine interne Leckage am Hauptzylinder oder am Senkbremsventil vor. Presse
nicht weiter betreiben; Dichtungssatz HP250-D-300 bereithalten und
Hydraulikfachkraft hinzuziehen.

### 6.3 Ungleichmäßiges Presskraftbild

Zeigt die Kraftkurve an der HMI Schwankungen über ±5 %, zuerst die
Ölviskosität (Öltemperatur unter 30 °C?) prüfen, dann das Proportionalventil.
Unter 30 °C Öltemperatur die Presse 15 Minuten im Leerlauf warmlaufen lassen.

## 7 Service

Hersteller-Service: Musterpressen GmbH, Hotline +49 681 000 000 (Mo–Fr
7–18 Uhr). Für Garantiefälle die Seriennummer vom Typenschild an der rechten
Säule angeben.
