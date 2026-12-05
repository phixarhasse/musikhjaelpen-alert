# Musikhjälpen Alert

Donationsalerts för din egen [Musikhjälpen](https://musikhjalpen.se)-bössa – för Twitch/OBS.
Ett enda program: hämtar donationer, visar gif + text på streamen, spelar ljud, skriver i Twitch-chatten och blinkar Hue-lampor.

*English summary at the bottom.*

## Snabbstart

1. Starta `./dist/mh-alert` på Linux eller `mh-alert.exe` på Windows (eller kör från källkod, se nedan). Adminsidan öppnas automatiskt: <http://localhost:8080/admin>
2. Klistra in länken till din bössa (t.ex. `https://bossan.musikhjalpen.se/min-bossa-2026`), klicka **Kontrollera** och **Spara**.
3. I OBS: lägg till en **Browser Source** med URL `http://localhost:8080/overlay`, bredd/höjd = din canvas (t.ex. 1920×1080).
   Bakgrunden är transparent. Aktivera "Control audio via OBS" för att få overlayns ljud som en ljudkälla i OBS.
4. Klicka **Skicka test** under *Testa en alert* på adminsidan och kontrollera att det syns i OBS och hörs.

Alla inställningar, uppladdad media, kö och loggar sparas i mappen `data/` bredvid exe-filen. Flytta mappen så följer allt med.

## Så funkar det

- **Ingen webbskrapa.** Programmet läser samma JSON-API som bössans webbsida (`bossan-api.musikhjalpen.se`) med villkorlig hämtning (ETag), så det är billigt att fråga ofta (standard var 4:e sekund).
- **Beständig insamling.** Donationer, tillhörande alerts och pollerns framsteg sparas tillsammans i en SQLite-transaktion. Vid många gåvor samtidigt bläddrar programmet bakåt i donationslistan tills det hittar en redan sedd gåva (högst 40 sidor per kontroll). Om listan inte går att hämta efter tre försök skapas en alert för mellanskillnaden i totalbeloppet i stället. Vid återhämtning skapas en ny baslinje; gåvor under den perioden kan därför sakna individuella alerts.
- **Tål avbrott.** Nätverksfel ger automatiska omförsök med backoff. Alert-kön ligger i databasen och överlever omstart. En alert som spelades vid avbrottet spelas igen efter omstart. Overlayn återansluter av sig själv.
- **Första start** med en ny bössa: befintliga gåvor markeras som sedda utan att visas (ingen alert-storm).
- **Dolda belopp** visas som "en gåva" – programmet gissar aldrig beloppet.

## Adminsidan

- **Status**: totalbelopp, mål, antal gåvor, API-status, kö och historik (spela upp igen).
- **Pausa / Hoppa över / Töm kön** – pausade alerts köas och spelas när du återupptar.
- **Rensa sparad data** (under *Bössa*): glömmer alla sparade gåvor för bössan och sparar en ny utgångspunkt. Gåvor som redan finns ger inga alerts, bara nya.
- **Alert-nivåer**: olika gif, ljud, volym, text, visningstid, Hue-effekt och chattmeddelande beroende på belopp.
  Platshållare: `{name}`, `{amount}`, `{total}`, `{goal}`.
- **Media**: ladda upp gif/webp/png/webm/mp4 och mp3/wav/ogg.
- **Ljud** spelas i varje ansluten overlay, medan förhandslyssning spelas i adminsidans webbläsare. Öppna inte flera överlays med ljud på samma dator om du vill undvika dubbelt ljud. Vid återanslutning mitt i en alert återupptas bilden men ljudet startas inte om. Vanliga webbläsare kan kräva användarinteraktion eller tillstånd för automatisk ljuduppspelning.
- **Cooldown** mellan alerts, overlay-färg/typsnitt/storlek, namn för anonyma givare.
- **Typsnitt**: välj ett typsnitt eller ladda upp en egen TTF-, OTF-, WOFF- eller WOFF2-fil under *Overlay*. Spara för att använda valet. Förhandsvisningen visar de sparade inställningarna; installerade typsnitt måste finnas på datorn som kör overlayn.
- **Logg** i realtid (sparas även i `data/logs/`).

### Twitch-chatt

1. Skapa en token med scopet `chat:edit` (och `chat:read`) för kontot som ska skriva, t.ex. via <https://twitchtokengenerator.com> (välj *Bot Chat Token*).
2. Fyll i kanal, användarnamn och token under **Twitch-chatt**, bocka i, spara och klicka **Skicka testmeddelande**.

### Philips Hue

1. Klicka **Sök** för att hitta bryggan (eller skriv in IP-adressen).
2. Tryck på den runda knappen på bryggan och klicka **Parkoppla** inom 30 sekunder.
3. Bocka i, spara och testa effekterna.

## Kommandoradsflaggor

```
mh-alert [--port 8080] [--host 127.0.0.1] [--allow-host NAMN] [--no-browser] [--debug]
```

Programmet lyssnar bara på den egna datorn som standard. Använd `--host 0.0.0.0` om OBS körs på en annan dator (adminsidan blir då nåbar från hela nätverket). Öppna den då via datorns IP-adress, t.ex. `http://192.168.1.10:8080/overlay`. Vill du använda ett datornamn, t.ex. `minpc.local`, måste det tillåtas med `--allow-host minpc.local` (skyddar mot s.k. DNS rebinding-attacker från webbsidor).
Uppladdade mediafiler får vara högst 25 MB.
Datamappen kan styras med miljövariabeln `MH_ALERT_DATA_DIR`.

## Utveckling

Krav: Python 3.11+ och Node 20.19+ eller 22.12+.

```bash
# Backend
cd backend
python -m venv .venv
# Linux/macOS
.venv/bin/python -m pip install -e ".[dev]"
.venv/bin/python -m mh_alert --debug
# Windows PowerShell: use .venv\Scripts\python instead of .venv/bin/python
# (.venv\Scripts\python -m pip install -e ".[dev]")
# (.venv\Scripts\python -m mh_alert --debug)

# Frontend (hot reload på http://localhost:5173, proxar API till :8080)
cd frontend
npm install
npm run dev

# Tester
cd backend && .venv/bin/python -m pytest
# Windows PowerShell: cd backend; .venv\Scripts\python -m pytest
```

`npm run build` bygger frontend in i Python-paketet (`backend/mh_alert/static`).

### Bygga körbar fil

```powershell
.\scripts\build.ps1     # -> dist\mh-alert.exe
```

På Linux/macOS kör du `./scripts/build.sh` från repo-roten; den skapar `dist/mh-alert`.
Bygg Windows-exe på Windows med `scripts/build.ps1`; PyInstaller korskompilerar inte mellan operativsystem.

### Struktur

```
backend/mh_alert/
  mh_client.py   Musikhjälpen-API (bössa, totalbelopp, donationslista)
  poller.py      Hämtning, dubblettskydd, reservläge
  alerts.py      Persistent alert-kö, nivåer, mallar
  sinks/         Twitch (IRC), Hue
  app.py         FastAPI: REST + WebSocket + statiska filer
frontend/src/
  overlay/       OBS-overlayn
  admin/         Adminsidan
```

## Observera

Musikhjälpen/SVT har inget officiellt publikt API. Programmet använder samma endpoints som bössans webbsida och kan sluta fungera om de ändras. Felet syns då tydligt på adminsidan och i loggen.

---

## English summary

A single program that polls the (unofficial) Musikhjælpen fundraiser JSON API and turns donations to your bössa into stream alerts. The alert is a gif, text and sound in an OBS browser source at `/overlay`, an optional Twitch chat message and an optional Philips Hue effect. Enable "Control audio via OBS" for the browser source. Sound previews play in the admin browser; browsers may require permission or interaction for autoplay. Each connected overlay plays sound, but reconnecting mid-alert does not restart it. Everything is configured from the admin page at `/admin`. Donations, queued alerts and polling progress are committed atomically to SQLite under `data/`. Unfinished alerts replay after restart. API outages and paging limits mean individual donation alerts cannot be guaranteed. Run `./dist/mh-alert` on Linux, `mh-alert.exe` on Windows, or `python -m mh_alert` from source. Build a platform-specific executable with `scripts/build.sh` on Linux/macOS or `scripts/build.ps1` on Windows.
