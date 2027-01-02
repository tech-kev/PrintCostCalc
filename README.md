<p align="center">
  <img src="static/icons/icon.svg" width="80" alt="PrintCostCalc Logo">
</p>

<h1 align="center">PrintCostCalc</h1>

<p align="center">
  <strong>3D-Druck Kostenrechner</strong><br>
  Berechne die tatsächlichen Kosten deiner 3D-Drucke:<br>
  Filament, Strom, Arbeitszeit und Maschinenverschleiß.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.13-blue?logo=python&logoColor=white" alt="Python">
  <img src="https://img.shields.io/badge/Flask-3.1-green?logo=flask&logoColor=white" alt="Flask">
  <img src="https://img.shields.io/badge/Docker-ready-blue?logo=docker&logoColor=white" alt="Docker">
  <img src="https://img.shields.io/badge/Lizenz-MIT-yellow" alt="MIT License">
</p>

<p align="center"><img src="https://raw.githubusercontent.com/tech-kev/PrintCostCalc/refs/heads/main/screenshots/Screenshot01.png"></p>
<p align="center"><img src="https://raw.githubusercontent.com/tech-kev/PrintCostCalc/refs/heads/main/screenshots/Screenshot02.png"></p>
<p align="center"><img src="https://raw.githubusercontent.com/tech-kev/PrintCostCalc/refs/heads/main/screenshots/Screenshot03.png"></p>

---

## Features

| | Feature | Beschreibung |
|---|---|---|
| 🧮 | **Kostenberechnung** | Filament-, Strom-, Arbeits- und Maschinenkosten mit Live-Vorschau |
| 🖨️ | **Druckerprofile** | Strom- und Maschinenkosten automatisch vorbelegen |
| 🎨 | **Multi-Filament** | Mehrere Filamente pro Kalkulation (z.B. Multicolor-Drucke) |
| 🔗 | **Spoolman-Integration** | Filamente direkt aus Spoolman laden inkl. Ort und Preis |
| 📂 | **Drucker-Dateien (FTP)** | 3MF-Dateien automatisch vom Bambu Lab Drucker abrufen |
| 📄 | **PDF-Export** | Übersichtliche Kostenaufstellung als PDF |
| 📱 | **PWA** | Zuletzt geöffnete Seiten auch ohne Verbindung lesbar, installierbar auf dem Homescreen |
| 📦 | **3MF/GCode-Parsing** | Druckzeit, Gewicht und Vorschaubild automatisch auslesen |
| 💰 | **Endpreis anpassen** | Manuelles Aufrunden auf 50ct oder 1€ |
| 💾 | **Import / Export** | Kalkulationen, Profile und Einstellungen als JSON sichern und wiederherstellen |
| 👥 | **Benutzerverwaltung** | Admin/User-System mit Login |
| 🔐 | **Login über Authentik (OIDC)** | Optional per OpenID Connect anmelden, Passwort-Login bleibt als Notzugang |
| 🗂️ | **Druckplanung** | Vorab geslicte Druckdateien in Projekten verwalten, Spulen zuordnen, Druckreihenfolge mit wenigen AMS-Wechseln planen |
| 🧾 | **Kalkulation aus Projekt** | Ein Druckplanungs-Projekt per Klick in eine Kostenkalkulation übernehmen (Zeit, Gramm, Spulenpreise) |
| 📡 | **Druckerüberwachung** | Laufende Drucke per lokalem MQTT erkennen und Plates automatisch als gedruckt markieren (nur lesend) |
| 🌙 | **Darkmode** | Hell / Dunkel / System – pro Gerät umschaltbar |

---

## Installation

### Option 1: Docker (empfohlen)

```yaml
services:
  printcostcalc:
    image: techkev/printcostcalc:latest
    ports:
      - "5002:5002"
    environment:
      # Optional: ohne SECRET_KEY erzeugt die App einmalig einen zufälligen Schlüssel im Volume
      - SECRET_KEY=${SECRET_KEY:-}
      # Anzahl Reverse-Proxys vor der App (z. B. 2 für Cloudflare + Nginx Proxy Manager)
      - PCC_TRUSTED_PROXIES=${PCC_TRUSTED_PROXIES:-0}
    volumes:
      - printcostcalc_data:/app/instance
    restart: unless-stopped

volumes:
  printcostcalc_data:
```

```bash
docker compose up -d
```

> Danach erreichbar unter **http://localhost:5002**

Der Container läuft als unprivilegierter Benutzer `app`. Volumes aus älteren Versionen (Dateien von root) übernimmt er beim Start automatisch.

### Option 2: Installer (Debian/Ubuntu/Fedora)

```bash
curl -sL https://raw.githubusercontent.com/tech-kev/PrintCostCalc/main/install.sh | sudo bash
```

Das Script klont das Repository, installiert alle Abhängigkeiten, erstellt einen Systembenutzer, richtet die Python-Umgebung ein und startet PrintCostCalc + PrintSync als systemd-Services.

> Danach erreichbar unter **http://localhost:5002**

#### Nicht-interaktive Installation

Ohne Rückfragen (z. B. für Automatisierung) steuern Umgebungsvariablen den Installer:

| Variable | Bedeutung | Standard |
|---|---|---|
| `PCC_NONINTERACTIVE` | `1` = keine Rückfragen | – (interaktiv) |
| `PCC_INSTALL_DIR` | Installationsverzeichnis | `/opt/printcostcalc` |
| `PCC_PORT` | Port des Webservers | `5002` |
| `PCC_REPO_URL` | Git-Repository | `https://github.com/tech-kev/PrintCostCalc.git` |
| `PCC_BRANCH` | Branch oder Tag | `main` |

```bash
curl -sL https://raw.githubusercontent.com/tech-kev/PrintCostCalc/main/install.sh \
  | sudo PCC_NONINTERACTIVE=1 PCC_PORT=5002 PCC_BRANCH=main bash
```

#### Update

```bash
sudo bash /opt/printcostcalc/update.sh
```

`update.sh` sichert zuerst die Datenbank nach `instance/backups/`, holt dann die neue Version, aktualisiert die Abhängigkeiten, startet die Services neu und prüft, ob `printcostcalc` (und `printsync`) wieder laufen. Das Script kopiert sich vorher nach `/tmp`, damit `git pull` es nicht während der Ausführung überschreibt. Andere Installationsverzeichnisse: `sudo PCC_INSTALL_DIR=/pfad bash update.sh`.

Auch eine alte `update.sh` (v1.0.1) funktioniert: Die Datenbank-Migration läuft beim Start der App, nicht im Update-Script. Die systemd-Units müssen nicht angepasst werden.

#### Deinstallation

```bash
sudo bash /opt/printcostcalc/uninstall.sh
```

---

## Konfiguration

### Erster Start

Beim ersten Aufruf erscheint automatisch der **Setup-Assistent** zur Erstellung des Admin-Accounts.

### Einstellungen

| Einstellung | Beschreibung | Standard |
|---|---|---|
| **Spoolman-URL** | Verbindung zu einer Spoolman-Instanz | — |
| **Standard-Aufschlag** | Prozentualer Markup auf Materialpreis | 20% |
| **MwSt.-Satz** | Mehrwertsteuersatz | 19% |
| **Währung** | Währungssymbol | € |
| **Arbeitskosten** | Stundensatz für Vor-/Nachbearbeitung | 15€/Std |
| **Drucker-IP** | IP-Adresse des Bambu Lab Druckers | — |
| **FTP-Zugriffscode** | Access Code des Druckers | — |
| **Auto-Sync** | Automatische Synchronisation alle 5 Minuten | Aus |
| **Seriennummer** | Seriennummer des Druckers (für MQTT) | — |
| **Druckerüberwachung aktiv** | Laufende Drucke per MQTT erkennen | Aus |
| **Farbabstand sicher / unsicher** | ΔE2000-Schwellen für die automatische Spulenzuordnung | 10 / 25 |
| **Planer-Modus** | „Wenig Wechsel“ oder „Wenig Wechsel + Abwesenheiten nutzen“ | Wenig Wechsel |
| **Zeit pro Spulenwechsel** | Wechselzeit auf der Zeitachse | 5 min |
| **1 Wechsel ist so viel Leerlauf wert** | Abwägung Spulenwechsel ↔ Stillstand im Modus „Abwesenheiten nutzen“ | 60 min |
| **Zeit pro Düsenwechsel** | Wechselzeit auf der Zeitachse; es muss jemand da sein | 10 min |
| **1 Düsenwechsel zählt wie … Spulenwechsel** | Wie stark der Planer Drucke mit gleicher Düse bündelt; 0 = Wechsel nur anzeigen, nicht gezielt bündeln (seine Zeit zählt weiter) | 3 |
| **Abwesenheiten** | Wochenkalender mit Serien (jede Woche) und einmaligen Terminen, in denen niemand am Drucker ist; Änderungen gelten sofort | Nacht 23:00–07:00 täglich |
| **Zeitzone** | Für Abwesenheiten und Start-/Endzeiten | Europe/Berlin |

Die Einstellungen (inkl. Druckplanung) sind im JSON-Export/-Import enthalten – nur für Admins und ohne den FTP-Zugriffscode, der als Geheimnis nie exportiert wird. Beim Import werden alle Werte auf Typ und Wertebereich geprüft; ungültige werden übersprungen und gemeldet. Normale Benutzer exportieren und importieren über ihr Benutzermenü nur ihre eigenen Kalkulationen.

### Darkmode

Oben rechts in der Navigation (auf Login/Setup oben rechts) lässt sich die Darstellung auf **Hell**, **Dunkel** oder **System** stellen. Die Wahl wird pro Gerät im Browser gespeichert und schon beim Laden der Seite gesetzt, damit nichts aufblitzt. Das PDF bleibt immer hell.

### Umgebungsvariablen

| Variable | Beschreibung | Standard |
|---|---|---|
| `SECRET_KEY` | Schlüssel für Sitzungs-Cookies, mindestens 16 zufällige Zeichen (`openssl rand -hex 32`). Fehlt er, ist er zu kurz oder ein früherer Beispielwert, erzeugt die App einmalig einen zufälligen Schlüssel in `instance/secret_key`. | zufällig erzeugt |
| `PCC_TRUSTED_PROXIES` | Anzahl Reverse-Proxys vor der App. Nur dann wird `X-Forwarded-For` als Client-IP genutzt (Login-Sperre pro IP, Logs). Hinter Cloudflare + Nginx Proxy Manager: `2` | `0` |
| `DATABASE_URL` | Andere Datenbank als die SQLite-Datei in `instance/` | SQLite |
| `PCC_WORKER_MODE` | `auto` (Standard), `off` = in diesem Prozess keinen Hintergrund-Worker starten | `auto` |

Die Variablen für den Login über Authentik (`OIDC_*`, `APP_BASE_URL`) stehen im Abschnitt [Login über Authentik](#login-über-authentik-oidc).

### Datenbank, Migrationen und Backups

- Beim Start prüft die App die Tabelle `schema_version` und führt fehlende, nummerierte Migrationen aus. Mehrere gleichzeitig startende Prozesse (Web + PrintSync) warten über `instance/migrate.lock` aufeinander.
- **Vor jeder Migration** wird eine SQLite-Datenbank automatisch nach `instance/backups/printcostcalc_<zeitstempel>_v<alte-version>.db` gesichert; die letzten 10 Sicherungen bleiben erhalten. Bei einer anderen `DATABASE_URL` wird nur ein Hinweis geloggt – dann bitte selbst sichern.
- Schlägt eine Migration fehl, bricht der Start mit einer klaren Meldung im Log ab (statt mit halbem Schema weiterzulaufen).
- Wiederherstellen: Dienst stoppen, gewünschte Datei aus `instance/backups/` nach `instance/printcostcalc.db` kopieren, Dienst starten.

### Hintergrund-Worker

FTP-Sync und Druckerüberwachung laufen in **genau einem** Hintergrund-Worker. Alle Prozesse (Docker/gunicorn, `printcostcalc.service`, `printsync.service`) versuchen, die Sperre `instance/worker.lock` zu bekommen; nur der Halter arbeitet, die anderen versuchen es alle 60 s erneut und übernehmen, falls der Halter ausfällt. Den Zustand (PID, letzter Sync, MQTT-Status, letzter Fehler) zeigen die Einstellungen unter „Druckplanung“.

---

### Diagnose-Schnittstelle

Für die Fehlersuche lässt sich der Zustand der App nur lesend abrufen. Ab Werk ist das aus; unter **Einstellungen → Diagnose-Zugriff** erzeugt ein Admin einen Token (er wird nur einmal angezeigt, gespeichert wird nur sein Hash).

```bash
curl -H "Authorization: Bearer $PCC_DIAG_TOKEN" "$PCC_URL/api/diag/logs?q=Drucker%20meldet&limit=50"
```

| Endpunkt | Inhalt | Parameter |
|---|---|---|
| `/api/diag` | Übersicht der Endpunkte | — |
| `/api/diag/state` | Version, Worker, MQTT, letzter Druckerbericht, laufende Plates | — |
| `/api/diag/events` | Protokoll der Druckerüberwachung (Start, Ende, Abbruch, nicht zuordenbar) | `limit`, `plate`, `kind`, `q` |
| `/api/diag/plates` | Plates mit Status, Zählern, Zeiten und Spulen, zuletzt geänderte zuerst | `limit`, `q`, `status` |
| `/api/diag/plan` | Plan, AMS-Zuordnung, letzter Berechnungsstand | — |
| `/api/diag/logs` | Logzeilen als Text | `limit`, `level`, `q`, `since` (`2027-01-02 12:00`), `process` (`web`, `printsync`) |

Die Logs liegen in `instance/logs/` (je Prozess höchstens 4 × 1 MB). Darin steht jeder Statuswechsel, den der Drucker meldet, und jede Statusänderung von Hand. Zeiten in den Logs sind Serverzeit, alle anderen UTC.

## Login über Authentik (OIDC)

Optional meldet man sich per OpenID Connect an, zum Beispiel über [Authentik](https://goauthentik.io). Ab Werk ist das aus. Der Passwort-Login bleibt immer als Notzugang erhalten.

![Login-Seite mit Authentik-Button](screenshots/login-authentik.png)
![Konto: Mit Authentik verbinden](screenshots/konto-authentik.png)

**So funktioniert es**

- Authorization Code Flow mit PKCE (S256), `state` und `nonce`, umgesetzt mit [Authlib](https://authlib.org). Das ID-Token wird vollständig geprüft:
  - Signatur per JWKS, nur RS256. Bei unbekannter Schlüssel-ID lädt die App den JWKS neu, damit eine Schlüssel-Rotation keinen Login bricht.
  - `iss`, `aud` (= Client-ID), `exp`/`iat` mit 60 s Toleranz und `nonce`.
- Konten werden **nur über `(issuer, sub)`** zugeordnet (Tabelle `oidc_identity`), nie über die E-Mail. Eine gleiche E-Mail oder ein gleicher Benutzername verknüpft nichts.
- Ein unbekannter Authentik-Login wird abgelehnt: „Kein Konto mit diesem Authentik-Login verknüpft. Bitte an den Admin wenden.“
- Benutzername, Rolle und Passwort in PrintCostCalc werden beim Login über Authentik nicht verändert.
- Nach dem Login bekommt man eine eigene Sitzung, wie beim Passwort-Login: Cookie `HttpOnly`, `SameSite=Lax`, bei HTTPS `Secure`. Die alte Sitzung wird dabei verworfen.
  - Tokens von Authentik landen weder im Browser noch in der Sitzung.
  - Nur mit `OIDC_RP_LOGOUT=true` speichert die App das ID-Token serverseitig, als `id_token_hint` fürs Abmelden.
- Discovery und JWKS lädt die App erst beim ersten Klick auf den Button. Ist Authentik nicht erreichbar, startet die App trotzdem, der Passwort-Login geht, und der Button zeigt eine Meldung.
- MFA erledigt Authentik. PrintCostCalc hat keine eigene 2FA.
- FTP-Sync, Druckerüberwachung (MQTT), API-Aufrufe und bestehende Sitzungen sind davon nicht betroffen.

**Variablen** (Docker: `environment`, Installer: `/opt/printcostcalc/.env`, danach Dienste neu starten)

| Variable | Standard | Zweck |
|---|---|---|
| `OIDC_ENABLED` | `false` | Schaltet Button und Routen frei. Ohne den Schalter gibt es weder Button noch Routen (404). |
| `OIDC_ISSUER` | – | z. B. `https://auth.example.org/application/o/printcostcalc/`. Endpunkte kommen aus `<issuer>.well-known/openid-configuration`. |
| `OIDC_CLIENT_ID` | – | aus Authentik |
| `OIDC_CLIENT_SECRET` / `OIDC_CLIENT_SECRET_FILE` | – | Client-Secret (confidential Client), wahlweise als Datei (Docker-Secret) |
| `OIDC_SCOPES` | `openid profile email` | Authentik liefert `groups` im Scope `profile` mit. |
| `OIDC_BUTTON_LABEL` | `Mit Authentik anmelden` | Text des Buttons |
| `OIDC_AUTO_CREATE` | `false` | Unbekannte Logins als einfachen Benutzer (nie Admin) anlegen. Nur zusammen mit `OIDC_ALLOWED_GROUPS`. Ein vorhandenes Konto mit gleichem Namen wird nie übernommen. |
| `OIDC_ALLOWED_GROUPS` | leer | Kommagetrennt, z. B. `Admins`. Ist der Wert gesetzt, muss eine der Gruppen im `groups`-Claim stehen (zusätzlich zur Freigabe in Authentik). |
| `OIDC_ONLY` | `false` | Blendet das Passwortformular aus. Notzugang siehe unten. |
| `OIDC_RP_LOGOUT` | `false` | Beim Abmelden auch bei Authentik abmelden (`end_session_endpoint` mit `id_token_hint`). Ab Werk meldet man sich nur in PrintCostCalc ab, andere Apps bleiben angemeldet. |
| `APP_BASE_URL` | – | Öffentliche Adresse, z. B. `https://printcostcalc.example.org`. Daraus entsteht die `redirect_uri`. Hinter einem Reverse Proxy unbedingt setzen, sonst sieht die App `http://` oder die interne IP. |

**In Authentik eintragen**

- Redirect-URI (strict): `https://<app-adresse>/auth/oidc/callback`
- Login-Start in der App: `/auth/oidc/login`
- Nur mit `OIDC_RP_LOGOUT=true`: Post-Logout-Redirect `https://<app-adresse>/login`
- Der Provider braucht einen Signaturschlüssel (RS256).

**Konten verknüpfen**

1. **Per CLI** (der Admin, ohne dass sich jemand anmelden muss). Den `sub` zeigt Authentik am Benutzer, er besteht aus 64 Hex-Zeichen:
   ```bash
   # Installer (liest OIDC_ISSUER aus /opt/printcostcalc/.env)
   cd /opt/printcostcalc
   sudo -u printcostcalc venv/bin/python manage_users.py link-oidc <benutzername> <sub>
   sudo -u printcostcalc venv/bin/python manage_users.py unlink-oidc <benutzername>

   # Docker
   docker compose exec -u app printcostcalc python manage_users.py link-oidc <benutzername> <sub>
   docker compose exec -u app printcostcalc python manage_users.py unlink-oidc <benutzername>
   ```
   `manage_users.py list` zeigt die verknüpften `sub`. Mit `--issuer` lässt sich ein anderer Issuer angeben.
2. **Selbst:** Mit Passwort anmelden, im Benutzermenü „Authentik-Login“ öffnen und „Mit Authentik verbinden“ wählen. Dort lässt sich die Verbindung auch wieder trennen.

In der Benutzerverwaltung tragen verknüpfte Konten das Abzeichen „Authentik“.

**Notzugang**

- Der Passwort-Login funktioniert weiter. Das lokale Admin-Konto bleibt immer nutzbar.
- Mit `OIDC_ONLY=true` ist das Passwortformular ausgeblendet. Admins melden sich dann über **`/login?local=1`** mit Passwort an, andere Benutzer dort nicht.
- Weitere Notwege: `OIDC_ONLY` bzw. `OIDC_ENABLED` aus der Konfiguration entfernen und den Dienst neu starten, oder `manage_users.py reset-password <benutzername>`.
- Benutzer ohne bekanntes Passwort, zum Beispiel automatisch angelegte, warten bei einem Authentik-Ausfall.

**Android/Apps:** PrintCostCalc hat keine native App. Die PWA nutzt die normale Browser-Sitzung, der Login läuft also wie im Browser über Authentik. Für eine spätere native App gilt:
- Den Login über den Server abwickeln (Custom Tab auf `/auth/oidc/login`, danach ein einmaliger, kurzlebiger Code für die App).
- Kein Client-Secret in die App und keine WebView für den Login, sonst funktionieren Passkeys nicht.

---

## PrintSync — Bambu Lab FTP-Sync

**PrintSync** synchronisiert automatisch 3MF-Dateien von deinem Bambu Lab Drucker und stellt sie in PrintCostCalc als Kalkulationsgrundlage bereit.

**Einrichtung:**

1. **Access Code** am Drucker-Display unter *Netzwerk/LAN* ablesen
2. In PrintCostCalc → **Einstellungen** → *Drucker-Synchronisation*:
   - IP-Adresse des Druckers eintragen
   - Access Code eintragen
   - *Verbindung testen* klicken
3. Unter **Drucker-Dateien** auf *Synchronisieren* klicken

Die Dateien erscheinen als Karten mit Vorschaubild, Druckzeit und Gewicht. Per Klick auf *Kalkulation erstellen* werden die Daten ins Formular übernommen — inklusive automatischer Spoolman-Zuordnung anhand des Dateinamens.

> **Dateiname-Schema:** `11+1+49_Modellname.gcode.3mf`
> Die Zahlen vor dem `_` sind Spoolman-Spulenorte und werden automatisch zugeordnet.

PrintSync läuft als eigenständiger Service (`printsync`) und prüft bei aktiviertem Auto-Sync alle 5 Minuten auf neue Dateien.

---

## Druckplanung

Ein eigenständiges Modul (Navigation → **Druckplanung**) für vorab geslicte Druckdateien. Gemeinsam genutzt werden Einstellungen, der FTP-Sync und Spoolman; aus einem Projekt lässt sich eine Kostenkalkulation erstellen (siehe unten).

![Druckplanung – Ordneransicht](screenshots/druckplanung-ordner.png)
![Druckplanung – Planer](screenshots/druckplanung-planer.png)
![Druckplanung – Spule zuordnen](screenshots/druckplanung-zuordnung.png)
![Druckplanung – Abwesenheiten als Wochenkalender](screenshots/druckplanung-abwesenheiten.png)
![Druckplanung – Abwesenheit im Kalender bearbeiten](screenshots/druckplanung-abwesenheit-bearbeiten.png)
<img src="screenshots/druckplanung-mobil-dunkel.png" width="300" alt="Druckplanung – Handy, Darkmode">
<img src="screenshots/druckplanung-naechste-schritte.png" width="300" alt="Druckplanung – Nächste Schritte (Handy)">

![Druckplanung – Düsenwechsel im Planer](screenshots/planer-duesenwechsel.png)
<img src="screenshots/naechste-schritte-duesenwechsel.png" width="300" alt="Druckplanung – Düsenwechsel zum Abhaken (Handy)">

> Die Screenshots zeigen Demo-Daten (synthetische Dateien, `tests/demo/seed_app.py`) mit einer lokalen Spoolman-Testinstanz und dem Drucker-Simulator `tests/demo/printer_sim.py`.

**Ordneransicht**
- Neue Dateien aus dem FTP-Sync erscheinen automatisch unter „Unsortiert“ – pro Datei mit allen geslicten Plates (Vorschaubild, Zeit, Gramm, Filamente mit Farbpunkt und Ort-Nummer).
- Jede Plate zeigt die Düse, für die sie geslicet wurde: „0.4“ (Standard) bzw. „0.4 HF“ (High Flow), aus `slice_info.config` der 3MF. Steht in der Datei keine Angabe (ältere Slicer), fehlt das Badge; nur der Durchmesser ohne Flussart wird ohne „HF“ gezeigt. Der Planer nutzt die Angabe für die Düsenwechsel (siehe Planer).
- Projekte (Ordner) mit Priorität (normal/hoch/dringend), Fortschrittsbalken, Restzeit, Rest-Gramm und Status (offen / in Arbeit / fertig).
- Dateien per Drag & Drop (Desktop) oder über das Kartenmenü (Handy) verschieben; Priorität pro Datei überschreibt die des Projekts.
- Suche und Filter mit Anzahl: offen, gedruckt, alle, unsicher zugeordnet, nicht mehr auf dem Drucker, ausgeblendet. Gedruckte Dateien bleiben sichtbar (Filter „Gedruckt“), es gibt kein automatisches Archiv. Dateien, die nie gedruckt werden sollen (z. B. Kalibrierungen), lassen sich **ausblenden**. „Unsortiert“ zeigt nur offene Dateien und deren Restzeit; fertige Projekte stehen eingeklappt unter der Projektliste. Dateien, die vom Drucker verschwinden, bleiben im Tool und bekommen einen Hinweis.
- Plate-Status manuell setzbar (offen / gedruckt / abgebrochen). „Neu einlesen“ lädt eine Datei erneut per FTP (nur lesend) und parst sie.
- Pro Plate: **Anzahl** (z. B. 10× drucken), gedruckte Exemplare, **Ausschuss** (ein Exemplar ist kaputt/fehlgeschlagen → wird neu eingeplant) und ein **Kommentar**, der im Planer und auf dem Handy erscheint.
- Sind alle offenen Exemplare eines Projekts eingeplant, zeigt die Projektliste den voraussichtlichen Fertigstellungszeitpunkt.
- Nicht zuordenbare Drucke lassen sich einer Plate **zuordnen** (Name wird gemerkt) oder als erledigt ausblenden; interne Kalibrierdrucke (`auto_cali…`) werden automatisch ignoriert.
- Bestehende Drucker-Dateien aus älteren Versionen werden nach dem Update einmalig per FTP neu eingelesen, sobald der Drucker erreichbar ist.

**Spulen-Zuordnung**
- Dateinamen wie `11+1+49_name.gcode.3mf`: Die Zahlen sind Spoolman-**Orte** (location). Die Reihenfolge ist egal – die Zuordnung ist ein optimales Matching nach Material (muss passen) und Farbabstand (CIEDE2000). Ergebnis: **sicher** oder deutlich markiert **unsicher**.
- Ohne Zahlen im Namen wird nichts automatisch zugeordnet; es gibt bis zu 3 Vorschläge zum Bestätigen.
- Jede Zuordnung ist per Klick auf den Farbpunkt korrigierbar. Die Auswahl zeigt nur Spulen mit passendem Material (andere per Schalter) und markiert Refills (SpoolDesk-Feld `refill`). Für Refills ohne Nummer zeigt der Dialog, ob noch eine freie Leerspule des passenden Typs (Standard bzw. ABS/ASA, Logik wie [SpoolDesk](https://github.com/tech-kev/spooldesk)) da ist. Vorschläge bevorzugen angebrochene Spulen mit Ort und genug Rest.
- Wird eine zugeordnete Spule in Spoolman archiviert oder gelöscht, ordnet PrintCostCalc das Filament über die Orte im Dateinamen neu zu. Klappt das nicht, bleibt es offen und wird manuell zugeordnet.
- Nutzen zwei Slicer-Farbslots dieselbe Spule, erklärt das der Hover-Text des Farbpunkts.
- **Nachfüllspule (zentral je Spule):** Im Zuordnungsdialog oder im Hinweis „reicht nicht“ legst du fest, welche Spule nachfüllt (sonst sucht der Planer automatisch). Reicht eine Spule nicht, kommt die Nachfüllspule in dem Druck, in dem die alte leer wird, mit ins AMS (Auto-Nachfüllen) – die alte wird aufgebraucht, danach plant der Planer nur noch mit der neuen. Der Farbpunkt zeigt sie als „25 +29“. Ist sie **festgelegt**, plant der Planer mit Puffer (Einstellungen, Standard 30 g), weil Wiegen nie genau ist: Bleiben nach einem Druck weniger als 30 g übrig, liegt die Nachfüllspule vorsorglich mit im AMS (in „Benötigte Spulen“ als „Reserve“). Bei „automatisch“ zählt weiter genau die Waage.
- Spulennamen enthalten den Hersteller (z. B. „Ort 82 (Bambu Lab Black PLA)“).
- Die Spulensuche findet Ort, Spoolman-ID (`#12`), Name, Hersteller, Material, Farbe und „refill“ – jedes Suchwort am Wortanfang („29“ findet Ort 29, nicht „1290 g“).
- Bezeichnungen kommen aus Spoolman (z. B. „Ort 53 (Matte Latte Brown PLA)“).
- Beim Zuordnen und beim Druckstart wird eine Momentaufnahme der Spule gespeichert und neben den Live-Werten aus Spoolman angezeigt (Abweichungen markiert).
- Prognose: Gramm aller offenen Plates gegen das Restgewicht jeder Spule, mit Ersatzvorschlag (gleiches Spoolman-Filament, sonst gleiches Material + ähnliche Farbe, anderer Ort, genug Rest).
- Spoolman wird **nur gelesen**. Ist es nicht erreichbar, funktioniert das Modul weiter und zeigt einen Hinweis.

**Planer**
- Links „Verfügbar“ (offene Plates nach Projekt), rechts „Im Plan“ – per Knöpfen, Checkboxen oder Drag & Drop; auf dem Handy als zwei Reiter. Der Plan wird gespeichert, gedruckte Plates erscheinen als erledigt.
- Ressourcen sind einzelne Spulen; 1 AMS mit 4 Slots, keine externe Spule. Plates mit mehr als 4 Spulen werden als „nicht planbar“ markiert.
- Wechselstrategie KTNS (die Spule, die am spätesten oder nie wieder gebraucht wird, fliegt raus), Reihenfolge per Greedy + lokaler Suche (deterministisch, < 2 s für 50 Plates). Im Modus „Abwesenheiten nutzen“ startet die Suche zusätzlich von einer zeitbewussten Reihenfolge, die die Lücke bis zur nächsten Abwesenheit füllt; Kopien derselben Plate werden nur einmal bewertet.
- **Prioritäten:** „Dringend“ steht immer vorne, „am niedrigsten“ immer hinten – auch hinter fixierten Plates. „Hoch“ zieht nach vorne und „niedrig“ nach hinten, aber weich: eine Position ist einen halben bzw. einen viertel Spulenwechsel wert, Wechsel in Serie werden dafür nicht erkauft.
- **Nachfüllspulen sind Teil der Optimierung:** Der Planer kennt den zusätzlichen Wechsel und die Bedingung „ein freier Slot für beide“ schon bei der Wahl der Reihenfolge, nicht erst danach.
- **Laufender Druck:** Braucht ein späterer Schritt eine Spule in einem Slot, den der laufende Druck nicht nutzt, und fiele der Wechsel sonst in eine „keine Wechsel“-Zone (z. B. morgens vor der Arbeit), schlägt der Planer vor, sie jetzt schon einzulegen („Jetzt schon, während der laufende Druck läuft: …“; Handy-Ansicht: Abzeichen „jetzt“).
- **Stabile Reihenfolge:** Die gespeicherte Reihenfolge bleibt, solange eine andere nicht deutlich besser ist (mindestens ein halber Spulenwechsel bzw. 30 Minuten Leerlauf). Sonst würde der Plan bei jedem Aufruf kippen, weil sich mit der Uhrzeit die Gesamtdauer jeder Reihenfolge minimal verschiebt.
- **Abwesenheiten** (z. B. Nacht 23:30–05:00 täglich, Arbeit 05:50–16:00 Mo–Fr): Ein Druck startet nur, wenn jemand da ist (Spulenwechsel inklusive). Endet er während einer Abwesenheit, steht der Drucker bis zu deren Ende – der Ablauf zeigt diesen Leerlauf. Im Modus „Abwesenheiten nutzen“ minimiert der Planer Spulenwechsel und Leerlauf gemeinsam; lange Drucke landen so von selbst in der Nacht bzw. während der Arbeit, kurze passen davor.
- **Wochenkalender** (Einstellungen und Planer → „Abwesenheiten“): zeigt je Kalenderwoche, wann jemand da ist; mit den Pfeilen blätterst du zwischen den Wochen.
  - *Eintragen:* im Kalender einen Block aufziehen (auch über Mitternacht in den nächsten Tag), ins Leere tippen oder „+ Abwesenheit“. Im Popup stehen Name, „Weg ab“/„Wieder da“, „Direkt davor keine Spulenwechsel“ und „Jede Woche wiederholen (Serie)“ mit Wochentagen. Eine in einer späteren Woche angelegte Serie gilt ab dieser Woche; Beginn und Ende lassen sich unter „Zeitraum der Serie“ ändern.
  - *Ändern:* Block antippen, verschieben oder am Rand ziehen. Bei Serien wählst du „Nur dieser Termin“ oder „Ganze Serie“. Einzelne Termine können ausfallen (gestrichelt) und wiederhergestellt werden.
  - *Pausieren* (z. B. Urlaub): in der Serie Zeitraum von/bis wählen. Angeschnittene Termine werden gekürzt (Arbeit 05:50–16:00, Pause ab 12:00 → ab 12:00 da), danach gilt die Serie von selbst wieder.
  - In der Handy-Ansicht öffnet „Weg“ dasselbe Popup ab jetzt. Serien ändern nur Admins, einmalige Termine und einzelne Ausnahmen darf jeder eintragen.

  <img src="screenshots/druckplanung-einmalige-abwesenheit.png" width="300" alt="Druckplanung – Abwesenheit auf dem Handy eintragen">
- **„Bin da“:** Läuft gerade eine Abwesenheit (z. B. nachts noch wach), setzt der Knopf im Planer bzw. in der Handy-Ansicht sie für 30 Minuten aus – Zeit zum Umrüsten und Starten. Danach gilt sie wieder wie eingetragen.
- **Keine Wechsel vor einer Abwesenheit** (Option je Abwesenheit, z. B. morgens vor der Arbeit): Der Planer legt die Spule schon vorher ein (z. B. am Vorabend, wenn der Slot frei ist) oder wählt eine andere Reihenfolge. Geht das nicht sinnvoll, wechselt er trotzdem – mit Hinweis.
- **Düsenwechsel:** Der Planer behandelt einen Düsenwechsel wie einen Spulenwechsel – er kostet etwas (Einstellung „1 Düsenwechsel zählt wie … Spulenwechsel“), braucht Zeit („Zeit pro Düsenwechsel“) und es muss jemand da sein. Drucke mit gleicher Düse stehen dadurch von selbst zusammen, statt HF und Standard abzuwechseln. Im Schritt steht „Düse wechseln: 0.4 HF → 0.4 Standard“ mit Begründung, in der Handy-Ansicht zum Abhaken. Welche Düse eingebaut ist, meldet der Drucker per MQTT (Typcode wie `HS01` = Standard, `HH01` = HF; P1/A1 über `flag3`, wie Bambu Studio). Meldet er nur den Durchmesser, übernimmt der Planer Standard/HF vom laufenden bzw. zuletzt gedruckten Plate mit diesem Durchmesser; ohne Meldung gilt die Düse des laufenden bzw. zuletzt gedruckten Plates, sonst „passt“. Ist die Düse nur angenommen oder zuletzt gemeldet (Drucker gerade nicht verbunden), steht das gekennzeichnet im Planer-Kopf. Plates ohne Düsenangabe passen zu jeder Düse; fehlt die Flussart in der Datei, zählt allein der Durchmesser. Vorziehen lässt sich ein Düsenwechsel nicht (die Düse wird bis dahin gebraucht) – fällt er in eine „keine Wechsel“-Zone, wählt der Planer möglichst eine andere Reihenfolge, sonst steht ein Hinweis am Schritt.
- **Fixieren:** Per Pin-Knopf (in der Liste oder im Ablauf) bleibt ein Druck fest an seiner Position (mit ↑/↓ verschiebbar); der Planer sortiert nur den Rest.
- Plates mit Anzahl > 1 stehen einmal pro offenem Exemplar im Plan (1/10, 2/10 …) und lassen sich einzeln fixieren oder entfernen.
- Reicht eine Spule nicht, ist die **Nachfüllspule** im Hinweis wählbar (sonst automatisch). Bleiben weniger als 2 g übrig oder ist kein Slot für beide frei, wird stattdessen vor dem Druck getauscht. Das gilt auch für externe Spulen (TPU) und für Nachfüllspulen, die selbst im Plan gebraucht werden oder ihrerseits leer werden.
- Alle auswählen / abwählen; „Hinzufügen“ und „Entfernen“ sind nur mit Auswahl aktiv. Projektzugehörigkeit steht an jedem Druck.
- Ausgabe als Schrittliste: Vorschaubild, Dauer, voraussichtlicher Start/Ende, Düsenwechsel, AMS-Aktion („Ort 4 (Orange PLA) raus, Ort 6 (Lila PLA) rein“), AMS-Belegung danach und eine Begründung pro Schritt. Reicht eine Spule nicht, plant der Planer den Wechsel auf die Ersatzspule ein.
- **Plan eingefroren:** Ändert sich das AMS (z. B. mitten im Spulenwechsel), bleibt der Plan stehen – gleiche Reihenfolge, dieselben Wechsel in denselben Slots und dieselben Nachfüllspulen, auch wenn sich zwischendurch Restgewichte in Spoolman ändern. Neu gerechnet wird, wenn ein Druck startet/endet, der Plan geändert wird oder per „Neu berechnen“.
- Startzustand des AMS kommt per MQTT vom Drucker oder wird manuell gesetzt (4 Slots: Spule – Material und Farbe kommen dann aus Spoolman – oder Material + Farbe).
- Mit MQTT ordnest **nur du** die Spulen den Slots zu („AMS jetzt“ → Slot antippen). Die App ändert eine Zuordnung nie selbst, auch nicht beim Druckstart. Sie fällt nur weg, wenn der Drucker den Slot leer meldet (Spule entnommen). Zugeordnete Slots zeigen die Farbe der Spule aus Spoolman – was der Drucker zur Farbe meldet, spielt dann keine Rolle.

**Kalkulation aus einem Projekt**
- In der Projektkarte (Projekt links auswählen) → **Kalkulation erstellen**. Das normale Kalkulationsformular öffnet sich vorbefüllt; gespeichert wird erst mit „Speichern“.
- Grundlage ist die **geplante Menge**: alle Plates der nicht ausgeblendeten Dateien × Anzahl. Druckzeit und Gewicht werden summiert, Strom und Maschine kommen aus dem Standard-Druckerprofil.
- Filamente werden **pro zugeordneter Spule** zusammengefasst – Name, Preis und Spulengewicht aus Spoolman. Filamente ohne Zuordnung erscheinen nach Material + Farbe gruppiert mit Preis 0 und der Markierung „ohne Spule“.
- Die Kalkulation bleibt mit dem Projekt verknüpft: Die Projektkarte zeigt sie mit Endpreis, **Aus Projekt aktualisieren** übernimmt geänderte Plates/Anzahlen/Zuordnungen (von Hand eingetragene Preise nicht zugeordneter Filamente bleiben erhalten). Wird das Projekt gelöscht, bleibt die Kalkulation bestehen.

![Kalkulation aus Projekt](screenshots/kalkulation-aus-projekt.png)
![Kalkulation aus Projekt – Filamente](screenshots/kalkulation-aus-projekt-filamente.png)

**Nächste Schritte (Handy)**
- `/plan/jetzt`: laufender Druck und die nächsten Schritte als große Karten – Datei, Projekt, Kommentar, Zeiten, Düsen- und AMS-Wechsel als Checkliste (Haken werden auf dem Server gespeichert; ein Düsenwechsel, der wegfällt, verliert seinen Haken) und AMS-Belegung danach.
- Am laufenden Druck stehen die geplanten Wechsel unter „AMS vorher“ bzw. „Vorher“, geprüft gegen die Belegung beim Druckstart (der Düsenwechsel gegen die Düse, die der Drucker meldet): Ausgelassene erscheinen durchgestrichen als „nicht gemacht“.
- Aufklappbar oben: alle **benötigten Spulen** für den Plan zum Abhaken („vorbereitet“); neu dazugekommene erscheinen wieder offen.
- **Überspringen** (z. B. bei Druckproblemen): Die Plate wandert unter „Übersprungen“, der Planer rechnet sofort ohne sie; im Planer per „Wieder einplanen“ zurückholen.
- Falls der Drucker nichts meldet: „Gestartet“ (übernimmt bei manuellem AMS die Belegung nach dem Schritt), „Fertig“ (+1 Exemplar), „Abgebrochen“ (zählt als Ausschuss, bleibt eingeplant) und „Als gedruckt markieren“.

### Druckerüberwachung (MQTT)

1. In den Einstellungen unter **Druckplanung** die **Seriennummer** des Druckers eintragen (Drucker-Display → Einstellungen → Gerät, oder Bambu Studio). IP-Adresse und Zugriffscode kommen aus der FTP-Verbindung.
2. **Druckerüberwachung aktiv** einschalten.

PrintCostCalc verbindet sich per TLS (max. TLS 1.2) mit `<IP>:8883`, Benutzer `bblp`, abonniert `device/<Seriennummer>/report` und sendet nach dem Verbindungsaufbau **einmal** die Statusabfrage `pushall` – sonst nichts. Es werden keine Steuerbefehle gesendet. Erkannt werden Druckstart (Plate → „druckt“, Momentaufnahme der Spulen), Ende („gedruckt“) und Abbruch („abgebrochen“, bleibt planbar).

**Zuordnung Druck → Datei:** Der Drucker meldet den Auftrag oft nicht unter dem Dateinamen, sondern unter dem Projektnamen aus der 3MF (z. B. „vase4“ statt „64_MW-RectangularPod…“). Zugeordnet wird deshalb in dieser Reihenfolge:
1. Dateiname (gemeldeter Auftragsname oder `gcode_file`),
2. Namen aus der 3MF (Projekttitel, Plate- und Objektnamen) und früher gelernte Namen,
3. Notlösung: Druckdauer – passt genau eine Datei im Plan (±3 %, mind. 3 min), wird sie genommen,
4. Druckende ohne passenden Namen: die einzige Plate, die gerade „druckt“.

Passt nichts, erscheint der Druck unter „Nicht zuordenbare Drucke“ – mit **Zuordnen** wählst du die Plate (passende Dauer steht oben), der Status wird nachgeholt und der Name gemerkt, sodass künftige Drucke dieser Datei automatisch erkannt werden. Namen aus der 3MF werden beim Einlesen gelesen; vorhandene Dateien werden nach dem Update einmalig neu eingelesen.

<img src="screenshots/druckplanung-druck-zuordnen.png" width="300" alt="Druckplanung – nicht zuordenbaren Druck zuordnen">

> **Verbindungslimit:** Bambu-Drucker erlauben nur wenige gleichzeitige lokale MQTT-Verbindungen (Bambu Studio, Handy-App, Home Assistant …). Wird die Verbindung abgelehnt oder getrennt, versucht PrintCostCalc es mit wachsendem Abstand (5 s bis 5 min) erneut; der Status steht in den Einstellungen und in der Druckplanung.
>
> **Developer Mode:** Laut ha-bambulab-Dokumentation ist das *Lesen* von Statusdaten auch ohne Developer/LAN-Modus möglich; gesperrt sind dort nur Steuerbefehle. Für PrintCostCalc wurde das nicht am echten Drucker verifiziert.

## Spoolman-Integration

1. In **Einstellungen** die Spoolman-URL eintragen (z.B. `http://192.168.1.100:7912`)
2. Mit *Verbindung testen* prüfen
3. Im Kalkulationsformular bei jedem Filament über den <kbd>☁</kbd>-Button eine Spule auswählen — Preis, Gewicht und Typ werden automatisch übernommen

---

## Sicherheit

PrintCostCalc ist für den Betrieb im Heimnetz gebaut, lässt sich aber auch hinter einem Reverse-Proxy (z. B. Cloudflare + Nginx Proxy Manager) im Internet betreiben.

- **Anmeldung:** Passwörter brauchen mindestens 12 Zeichen. Nach 10 Fehlversuchen für einen Benutzernamen (bzw. 30 von einer IP) innerhalb von 15 Minuten wird die Anmeldung für den Rest des Zeitfensters gesperrt. Die IP-Sperre greift nur, wenn die Client-IP verlässlich ist: bei direkter Verbindung oder mit gesetztem `PCC_TRUSTED_PROXIES`.
- **Login über Authentik (optional):** siehe [Login über Authentik](#login-über-authentik-oidc). Zuordnung nur über `(issuer, sub)`, der Passwort-Login bleibt Notzugang.
- **Sitzung:** Cookies sind `HttpOnly` und `SameSite=Lax`; bei HTTPS (auch per `X-Forwarded-Proto` vom Proxy) zusätzlich `Secure`. Abmelden geht nur per POST.
- **CSRF:** Alle ändernden Anfragen (Formulare und API) brauchen ein CSRF-Token. Formulare enthalten es als verstecktes Feld, `fetch()`-Aufrufe der App senden es automatisch im Header `X-CSRFToken`.
- **Header:** Content-Security-Policy mit Nonce für Skripte (keine Inline-Handler), `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin`, bei HTTPS HSTS.
- **Rechte:** Einstellungen, Druckerprofile (anlegen/ändern/löschen), Verbindungstests, Update und Benutzerverwaltung nur für Admins. Kalkulationen sind pro Benutzer getrennt; die Druckplanung ist bewusst gemeinsam.
- **Diagnose-Schnittstelle:** ab Werk aus, nur lesend, nur mit Token im `Authorization`-Header. Zugriffscode, Seriennummer und Schlüssel werden nie ausgegeben.
- **Ausgehende Verbindungen:** Spoolman-URL (nur `http`/`https`) und Drucker-Adresse dürfen im LAN und auf `localhost` liegen; gesperrt sind Link-Local (inkl. Cloud-Metadaten `169.254.169.254`), Multicast, `0.0.0.0` und reservierte Bereiche. Fehlermeldungen geben keine Antworttexte der Gegenseite weiter.
- **Dateien:** Hochgeladene 3MF-/G-Code-Dateien werden mit Größengrenzen für entpackte Inhalte (ZIP-Bomben) und linear laufender Auswertung gelesen.
- **Drucker-FTP:** Bambu-Drucker nutzen ein selbstsigniertes Zertifikat, das nicht geprüft werden kann. Die Verbindung ist verschlüsselt, aber nicht gegen einen Angreifer im selben Netz geschützt – den Drucker daher in ein vertrauenswürdiges LAN/VLAN hängen.

**Hinter Cloudflare + Nginx Proxy Manager** zusätzlich empfohlen: In `.env` (Installer) bzw. im Compose-File `PCC_TRUSTED_PROXIES=2` setzen, in Cloudflare „Always Use HTTPS“ und SSL-Modus „Full (strict)“ aktivieren, im Nginx Proxy Manager „Force SSL“ einschalten.

## Tests

Alle Tests laufen in Docker (benötigt nur Docker, git, curl und python3 auf dem Host):

```bash
# Unit-/Integrationstests (pytest) unter Python 3.10 und 3.13, inkl. Mosquitto als Drucker-Simulator
tests/run_unit.sh

# Docker: Neuinstallation + Upgrade von v1.0.1 und main mit bestehendem Volume
tests/integration/docker.sh

# Installer in systemd-Containern (Debian 12, Ubuntu 24.04): Neuinstallation und Upgrades
# mit alter und neuer update.sh (benötigt docker run --privileged)
tests/integration/installer.sh            # alles
tests/integration/installer.sh debian12 new
```

Der Planer hat zusätzlich **Eigenschaftstests**: `tests/test_planner_invariants.py` würfelt einige hundert Konstellationen aus allen Dimensionen (Zeitpunkt, AMS, Plates, Spulenreste, Prioritäten, Pins, Abwesenheiten, Modus, eingefrorener Plan) und prüft Regeln, die ein Plan nie verletzen darf; `test_random_plan_states_build_and_render` in `tests/test_plan_module.py` macht dasselbe auf Datenbank-Ebene inklusive Seitenaufruf. Mehr Durchläufe: `PLANNER_FUZZ_SEEDS=5000` bzw. `PLANNER_DB_SEEDS=200`; ein gemeldeter Seed lässt sich mit `scenario(seed)` exakt nachstellen.

Es liegen keine echten Druckdateien im Repository; die Parser-Tests erzeugen minimal nachgebaute 3MF-Dateien. Eigene echte Dateien (`*.gcode.3mf`) in `tests/fixtures/` werden zusätzlich geprüft (sie sind per `.gitignore` ausgeschlossen). Testdaten für Spoolman stammen aus einer lokalen Spoolman-0.22.1-Testinstanz (`tests/demo/seed_spoolman.py`).

## CLI-Benutzerverwaltung

```bash
# Docker
docker compose exec -u app printcostcalc python manage_users.py list
docker compose exec -u app printcostcalc python manage_users.py create <username>
docker compose exec -u app printcostcalc python manage_users.py reset-password <username>

# Installer
cd /opt/printcostcalc
sudo -u printcostcalc venv/bin/python manage_users.py list
sudo -u printcostcalc venv/bin/python manage_users.py create <username>
sudo -u printcostcalc venv/bin/python manage_users.py reset-password <username>
```

Verknüpfung mit Authentik: `link-oidc <username> <sub>` und `unlink-oidc <username>`, siehe [Login über Authentik](#login-über-authentik-oidc).

---

## Lizenz

MIT License — siehe [LICENSE](LICENSE) für Details.
