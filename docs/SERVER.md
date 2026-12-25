# Der Awin-Bot auf dem Server

Der Bot läuft auf dem Server in zwei getrennten Instanzen: `test` für einen Test-Server und `live` für den echten Discord-Server. Neue Versionen kommen zuerst auf `test`.

| | test | live |
| --- | --- | --- |
| Discord-Anwendung und Token | eigene | eigene |
| Ordner | `/opt/awin-affiliate-bot/test` | `/opt/awin-affiliate-bot/live` |
| Container | `awin-affiliate-test-bot-1` | `awin-affiliate-live-bot-1` |
| Backups | `/opt/awin-affiliate-bot/test/backups` | `/opt/awin-affiliate-bot/live/backups` |
| Stand | `main` oder ein Branch | nur `main` |

Der Bot braucht keinen offenen Port und keinen Docker-Socket. Compose begrenzt ihn auf 256 MB Arbeitsspeicher, eine halbe CPU und 30 MB Logs. Er läuft unter dem eigenen Konto `awin-bot`, das sich nicht anmelden kann. Er läuft auch mit SELinux, und der Container sieht nur `data` und `backups` seiner Instanz. Tokens stehen nur in der `.env` der Instanz, lesbar nur für root.

Test und Live nutzen dasselbe Awin-Konto. Links in Testposts sind deshalb echte Affiliate-Links: bitte nicht selbst darüber kaufen.

## 1. Discord-Anwendung anlegen

1. [Developer Portal](https://discord.com/developers/applications) öffnen, **New Application** klicken, zum Beispiel `Awin Test`.
2. Links **Bot** öffnen, **Reset Token** klicken und den Token kopieren. Er kommt nur auf den Server, nie in Chat oder GitHub.
3. In Discord mit Entwicklermodus (Benutzereinstellungen → Erweitert) Rechtsklick auf den Discord-Server → **Server-ID kopieren**.

Die Schalter unter **Privileged Gateway Intents** bleiben aus.

## 2. Code holen (einmalig, ändert etwas)

Als root:

```bash
install -d -m 700 /opt/awin-affiliate-bot
git clone https://github.com/Duy-Phan96/awin-discord-bot.git /opt/awin-affiliate-bot/repo &&
install -m 755 /opt/awin-affiliate-bot/repo/scripts/awin-bot.sh /usr/local/bin/awin-bot
```

Einstellungen, die nur diesen Server betreffen, stehen in `/opt/awin-affiliate-bot/local.conf` und nie im Repo. Die Datei und jede Zeile darin sind freiwillig:

```bash
# .env-Dateien anderer Discord-Bots. Deren Token lehnt das Skript ab.
OTHER_ENV_FILES="/opt/other-bot/.env"
# Öffentliches GitHub-Repo, dessen laufende Workflows einen Bau verschieben.
WAIT_FOR_REPO="owner/name"
# Awin-Partner-IDs, die der Coupon-Kanal auslässt.
AWIN_EXCLUDED_PARTNERS="1,2"
# Partner, die Awin unter Deutschland führt, deren Angebote aber englisch sind.
AWIN_ENGLISH_PARTNERS="3,4"
```

Änderungen an den Partnern gelten nach dem nächsten `awin-bot … update` und nur für eine neu eingerichtete Coupon-Kategorie.

## 3. Einrichten (ändert etwas)

```bash
awin-bot test setup
```

Das Skript legt das Konto `awin-bot` an, fragt Server-ID, Discord-Token und Awin-Token ab, zeigt den Einladungslink und startet den Bot. Danach in Discord `/awin` öffnen.

Ist `WAIT_FOR_REPO` gesetzt, prüft es vor jedem Bau bei GitHub, ob dort gerade ein Release oder Test läuft, und bricht dann ab. Antwortet GitHub nicht, fragt es nach. Es baut nie zweimal gleichzeitig und nur, wenn genug Arbeitsspeicher frei ist.

## Bedienen

| Befehl | Wirkung | |
| --- | --- | --- |
| `awin-bot test update` | neuesten Stand von `main` holen und starten | ändert nur test |
| `awin-bot test update <branch>` | einen Branch testen | ändert nur test |
| `awin-bot test stop` / `start` | anhalten / starten | ändert nur test |
| `awin-bot test setup` | Zugangsdaten neu eingeben | ändert nur test |
| `awin-bot test logs` / `status` | letzte Logzeilen / Version und Container | nur lesen |

Ein Update von `main` erneuert auch das Skript selbst.

Für den echten Bot `live` statt `test` schreiben. Nach einem Neustart des Servers startet `live` von selbst, `test` mit `awin-bot test start`.

## Überwachen

`docker ps` zeigt hinter dem Container `healthy`, solange der Bot mit Discord verbunden ist. Nach etwa sieben Minuten ohne Verbindung steht dort `unhealthy`.

## Backup

Der Bot sichert seine Datenbank einmal am Tag mit der Backup-Funktion von SQLite, prüft die Kopie und legt sie als `awin-JJJJ-MM-TT.sqlite` in den Ordner `backups` der Instanz. Der Tag wechselt um 0 Uhr UTC. Die letzten 14 Tage bleiben erhalten. Ändert ein Update den Aufbau der Datenbank, entsteht vorher zusätzlich `awin-before-upgrade-….sqlite`.

Die Backups liegen auf demselben Server. Gegen einen Ausfall des ganzen Servers hilft nur eine Kopie an einem anderen Ort.

Zurückspielen (ändert etwas), Datum anpassen:

```bash
cd /opt/awin-affiliate-bot/live
awin-bot live stop
mkdir -p old && mv data/awin.sqlite* old/
install -m 600 -o awin-bot -g awin-bot backups/awin-2027-01-15.sqlite data/awin.sqlite
awin-bot live start
```

Nach dem Zurückspielen kennt der Bot die Posts seit dem Backup nicht mehr und kann diese Angebote noch einmal posten.
