# Performance Overview — by SB

Live-Anzeige direkt in der Windows-Taskleiste: **CPU** (mit Takt), **GPU**, **RAM**, **FPS** und **Netzwerk** –
Auslastung und Temperaturen. Ein Klick öffnet die grosse Ansicht mit allen Werten und der kompletten Hardware-Übersicht.

## ⬇️ Download
**[Neueste Version herunterladen](../../releases/latest)** → `PerformanceOverview.exe`

1. `PerformanceOverview.exe` starten (Admin-Abfrage mit „Ja“ bestätigen).
   Falls Windows „Der Computer wurde durch Windows geschützt“ meldet: **Weitere Informationen → Trotzdem ausführen**.
2. Die Ersteinrichtung erscheint: **Einrichten** klicken. Das Programm
   - installiert sich an einen festen Ort,
   - lädt LibreHardwareMonitor (für CPU-/RAM-Temperatur),
   - startet ab jetzt automatisch mit Windows und legt eine Desktop-Verknüpfung an.
3. Fertig – die Anzeige sitzt links neben der Uhr.

**Updates kommen automatisch:** Gibt es eine neue Version, erscheint unten rechts ein Hinweis → „Jetzt aktualisieren“.

## Funktionen
- Taskleisten-Anzeige: CPU · GPU · RAM · FPS · Netzwerk (Spalten wählbar und sortierbar)
- Grosse Ansicht: Auslastungsringe, Verlauf, FPS-Statistik, WLAN, Laufwerke, Systemübersicht (Windows, Mainboard/BIOS,
  CPU, GPU/Treiber, RAM-Riegel, SSDs, Netzwerk, alle Monitore)
- RAM-Ansicht: welche Programme wie viel Speicher belegen, mit „Beenden“-Knopf
- Einstellungen: Farbschema (Dunkel, OLED, Mitternacht, Hell), eigene Farben, Kacheln verschieben/ausblenden
- Overlay oben links in Vollbild-Spielen (abschaltbar)

## Optional: FPS
[RivaTuner Statistics Server (RTSS)](https://www.guru3d.com/download/rtss-rivatuner-statistics-server-download/)
installieren und „Start with Windows“ aktivieren. In RTSS kann „Show On-Screen Display“ aus bleiben.

## Hinweise
- Windows 10/11, 64 Bit. NVIDIA-GPUs werden direkt erkannt, AMD/Intel über LibreHardwareMonitor.
- Gelbe Hinweise in der Anzeige: **LHM aus** = LibreHardwareMonitor läuft nicht · **Admin?** = ohne Adminrechte ·
  **RTSS aus** = RTSS läuft nicht (nur für FPS).
- Deinstallieren: Rechtsklick auf die Anzeige → „Einrichtung…“ → „Autostart entfernen“, dann den Ordner
  `%LOCALAPPDATA%\Programs\PerformanceOverview` löschen.
