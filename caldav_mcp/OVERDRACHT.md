# CalDav MCP status en overdracht

Bijgewerkt op 8 december 2026. Project: `home-assistant-apps`.

## Aanvulling 11 december 2026 — backendcontrole en lokale schemafix

De lokale releasekandidaat heet nu `0.1.0-alpha.4`; app, add-onconfiguratie en
changelog gebruiken dezelfde versie. Zie [RELEASE_ACCEPTANCE.md](RELEASE_ACCEPTANCE.md)
voor bron, doel, native acceptatie, risico's en afzonderlijk goed te keuren
uitrol/terugval. De bestaande alpha.3-installatie blijft de live basis.

De gebruiker meldt dat de logpagina op 10 december goed oogde. De huidige
live-controle bevestigt via de bestaande read-only `lex-ha-lab info`/`logs`-route
dat alpha.3 op de RPi4 gestart is. Deze controles slaagden buiten de sandbox;
de eerdere SSH-blokkade hing samen met de eigendomsrepresentatie van bestanden
in de user namespace. Er zijn geen SSH-rechten, verbindingen of grants gewijzigd.
De private logdatabase, persistentie na een Pi-herstart en daadwerkelijke
uitsluiting uit native HAOS-back-ups zijn hiermee nog niet bewezen.

Een live afsprakenlijst gaf een uitvoerschemafout op `events[3].start/end`.
Lokaal is de onderliggende contractfout gereproduceerd: floating tijden behouden
terecht hun lokale kloktijd zonder offset, terwijl het gepubliceerde schema
alleen RFC3339-tijdstippen of datums toeliet. `models.py` bevat nu een lokale,
reviewbare schema-aanvulling voor offsetvrije datetimes. Python-validatie en
serialisatie blijven behouden; er wordt geen UTC of offset toegekend.

De nieuwe regressietest controleert met expliciete strikte date-time-validatie
de werkelijke SDK-schema's van alle vier tools die afspraken teruggeven. De test
faalde voor de fix en slaagt erna voor floating tijden, UTC-tijden en hele dagen.
Alle **214 netwerkgeblokkeerde offline tests** en de **Node-log-UI-test** slagen;
`git diff --check` slaagt. De schemafix is opgenomen in de lokale alpha.4-release;
het pakketmanifest identificeert de exacte commit. Onafhankelijke review vond
geen blokkerende bevindingen. De kandidaat is niet gepubliceerd of naar de Pi
uitgerold. De onderstaande tekst bewaart de eerdere overdracht van
8 december; de toenmalige melding dat alpha.3 nog niet geïnstalleerd was is
door deze aanvulling achterhaald.

## Eigen logging in ontwikkeling

De veilige publicatiebasis staat op GitHub `main` op commit `4805bbb` als
`CalDav MCP 0.1.0-alpha.2`. De nieuwe logfunctie staat op branch
`caldav-own-logging`, versie `0.1.0-alpha.3`.

Op verzoek van de gebruiker krijgt de add-on eigen opslag en een logpagina via
HAOS-ingress, met DEBUG/INFO/WARN/ERROR, tijdstempels met UTC-offset, maximaal
tien dagen en 20.000 regels, en een bevestigde wisactie. Nieuwe app-logregels
worden niet naar de centrale HAOS-journal doorgestuurd; de logmap is uitgesloten
van nieuwe add-onback-ups. Oude HAOS-historiek wordt niet in de pagina overgenomen.

De zeven MCP-toolcontracten zijn ongewijzigd. De offline-suite bevat nu 211
geslaagde tests, inclusief exacte toolcontractvergelijking, ingress/CSRF,
retentie, blijvend leegmaken en het blijven werken van kalendercalls bij een
runtime-logstoring. Node heeft ook de JavaScript-syntaxis en een offline
DOM/fetch-test voor late antwoorden na leegmaken, veilige tekstweergave en
live niveauwijziging gecontroleerd. De nieuwe
logpagina en gewijzigde HAOS-ingressconfiguratie zijn nog niet op de RPi4
geïnstalleerd of native getest. De live kalendercontroles hieronder beschrijven
de eerder bewezen kalenderfuncties.

## Bewezen kalenderwerking

De standalone CalDAV MCP werkt op de RPi4. Alle zeven tools zijn beschikbaar
via de RPi4-hub. De kalenderlijst, afsprakenlijst en het ophalen van één afspraak
zijn daadwerkelijk uitgevoerd vanuit een lokale Codex-sessie en geslaagd.
Ook aanmaken, wijzigen en verwijderen zijn inmiddels gecontroleerd en geslaagd
in de bestaande testkalender, na expliciete toestemming van de gebruiker.
De tijdelijke testafspraak is verwijderd; de afwezigheid is teruggelezen.
De gebruiker heeft publicatie op GitHub goedgekeurd onder de naam **CalDav MCP**.
De publicatieversie is `0.1.0-alpha.2`; de uitgevoerde live controles betroffen
de voorafgaande alpha. Publicatie wijzigt de draaiende installatie niet.

## Bevestigde werking

| Controle | Resultaat | Bewijs |
| --- | --- | --- |
| Add-on starten | Geslaagd | Gebruiker bevestigt werking op RPi4; gedeelde logs eindigen driemaal met `CalDAV MCP startup checks passed; opening internal HTTP port 8765.` |
| Tools beschikbaar | Zeven tools | Toolpagina van gebruiker en lokale `/mcp`-inventaris: `rpi4-test: connected (7 tools)` |
| `calendar_list_calendars` | Geslaagd, vijf kalenders | Eerst handmatig door gebruiker, daarna via `rpi4-test` vanuit lokale Codex |
| `calendar_list_events` | Geslaagd, twee afspraken | Via `rpi4-test`, periode 8 december 00:00 tot 9 december 00:00, beide met offset `+01:00` |
| `calendar_get_event` | Geslaagd, één afspraak | Via `rpi4-test`, met het eerste event-ID uit de geslaagde afsprakenlijst |
| `calendar_create_event` | Geslaagd | Eén tijdelijke afspraak in de testkalender aangemaakt en met `calendar_get_event` teruggelezen |
| `calendar_update_event` | Geslaagd | Titel van uitsluitend die eigen testafspraak gewijzigd en opnieuw teruggelezen |
| `calendar_delete_event` | Geslaagd | Eigen testafspraak verwijderd; een afgebakende `calendar_list_events`-call bevestigde de afwezigheid |
| Offline regressies | 192 van 192 geslaagd | Op 8 december opnieuw uitgevoerd met bestaande testvenv en geblokkeerde sockets/DNS |

De eerste live controles waren uitsluitend leesacties. De latere schrijftest
maakte, wijzigde en verwijderde uitsluitend één eigen tijdelijke testafspraak.
Er zijn geen bestaande afspraken of configuraties gewijzigd.
Kalendernamen, afspraakinhoud, IDs en credentials staan niet in deze overdracht.

## Werkende toegang voor vervolgwerk

Start lokaal op de toegewezen Linux-omgeving:

```bash
~/.local/bin/codex-rpi4-test
```

Deze bestaande starter gebruikt de lokaal ingerichte authenticatievoorziening.
Vraag geen token in de chat en toon geen credentialbestanden of uitvoer van de
headerfunctie van de starter.

Controleer in die Codex-sessie met `/mcp` dat server `rpi4-test` verbonden is.
De geslaagde calls liepen specifiek via:

- `rpi4-test.CalDav-calendar_list_calendars`
- `rpi4-test.CalDav-calendar_list_events`
- `rpi4-test.CalDav-calendar_get_event`

De vier overige aangeboden tools zijn `calendar_get_timezone_diagnostic`,
`calendar_create_event`, `calendar_update_event` en `calendar_delete_event`.
De schrijftools zijn daarna ook live getest. Alleen de timezone-diagnostiek
is in deze integratiecontrole niet aangeroepen.

De lokale sessie is daadwerkelijk gestart en gebruikt. Daardoor hoeft het
vervolgwerk niet opnieuw te beginnen met onderzoek naar ontbrekende toegang.
Een MAO-terminalverbinding en een MCP-serververbinding zijn verschillende zaken:
de starter configureert geen MAO-agentprofiel. Voor taken via MAO moet de
betreffende terminal daarnaast als agent geregistreerd staan.

`/home/philip/.local/bin/lex-ha-lab` is een afzonderlijke bestaande beheerroute
voor lokaal gebouwde add-ons. De beschikbare subcommands zijn `deploy`, `info`
en `logs`; alleen `info` en `logs` zijn leesacties. Deze wrapper is niet nodig
voor de nu bewezen kalendercalls. Gebruik de muterende deploy-route uitsluitend
binnen een expliciet goedgekeurde deploymentopdracht.

## RPi4 en MCPHub Production uit elkaar houden

De gebruiker heeft expliciet verduidelijkt dat de MCPHub op de RPi4 niet de
bestaande OpenAI-verbinding met de naam `MCPHub Production` is. Gebruik voor
dit project de bewezen lokale server `rpi4-test`.

De logs van de aparte `MCPHub Production` bevatten wel een serverconfiguratie
`CalDav_MCP`. Op 8 december om 18:33:04 CET gaf een verbindingspoging daar
`ERA_NEGOTIATION_FAILED` met `fetch failed`. Dat is bewijs over die afzonderlijke
route en geen tegenbewijs van de geslaagde RPi4-calls. Het verbinden van de
RPi4-hub rechtstreeks met OpenAI of het herstellen van de Production-koppeling
is geen vereiste voor lokaal vervolgwerk en is hier niet uitgevoerd.

## Broncode en versie

| Onderdeel | Vastgelegde waarde |
| --- | --- |
| Checkout | `/home/philip/ai-machine/caldav-task-c29056d1-9` |
| Branch | `caldav-standalone-task-c29056d1-9` |
| Lokale code van de live gevalideerde alpha | `795f0387ef72d3a885d2430358dc5893b7ea1146` |
| Add-onversie voor publicatie | `0.1.0-alpha.2`, naam `CalDav MCP`, alleen `aarch64` |
| Catalogusbasis | `b507fb8aa6cc591eb45e5506f9fb923d2a1b54d7` |
| Providerbron | `Deluka-BE/personal-mcp-gateway` op `184aeb5fc9ba54ba018eb37c2f4e2944a7aef3bf` |

De relevante lokale commits zijn:

- `71c9f56`: standalone ARM64-add-on en offline regressies.
- `367c598`: geredigeerde opstartdiagnostiek per fase.
- `795f038`: waardevrije foutmeldingen per ongeldig CalDAV-optieveld.

De bronconfiguratie gebruikt intern Streamable HTTP op `POST /mcp`, poort 8765,
Bearer-authenticatie, `host_network: false` en `8765/tcp: null`. Een lokale
versie of bronbestandvergelijking bewijst niet welke containerbuild draait.
De exacte draaiende commit is niet vastgesteld; dat blokkeert de functionele
vervolgtest niet.

De oorspronkelijke code en offline-validatie staan in [VALIDATION.md](VALIDATION.md).
Planning heeft een eerdere onafhankelijke review van `71c9f56` zonder bevindingen
gerapporteerd. Een afzonderlijke review van beide diagnostische commits is nog
niet bevestigd.

## Opgeloste blokkades en correcties

De gedeelde opstartlogs bevatten eerst algemene weigeringen en daarna een
specifieke melding over het Apple app-specifieke wachtwoordformaat. De daarop
volgende geslaagde opstartmeldingen en live calls bevestigen dat die eerdere
optieblokkade is verholpen. Heropen die diagnose niet op basis van oude logs.

De eerder gebruikte losse `lex-ha-lab info`-status meldde `error`; zonder
correlatie met de later geslaagde sessie mag die niet als actuele eindstatus
worden gebruikt. Ook het ontbreken van tools in de OpenAI-connectorlijst
bewees niet dat de RPi4-hub geen werkende koppeling had.

De afzonderlijke vertraging in MAO-aflevering aan Planning staat los van CalDAV.
Een taak-ID of status `delivered` bewijst niet dat een agent de taak heeft
verwerkt. De geldende werkroute is gebruiker → Milo → Planning → uitvoerder,
zonder Werfleider. Planning coördineert en rapporteert; de uitvoerder voert
het concrete werk uit.

## Afgeronde schrijftest

De gebruiker gaf toestemming voor de voorgestelde beperkte schrijftest met
"je mag mijn fout bewijzen". Op 8 december is het volgende uitgevoerd:

1. De kalender met exact de naam `test` geselecteerd uit een actuele kalenderlijst.
2. Eén tijdelijke, niet-herhalende afspraak aangemaakt voor 9 december,
   10:00–10:05 CET, met expliciete offsets en een canonieke UUIDv4-testsleutel.
3. De eigen afspraak teruggelezen; kalender, titel, beschrijving, tijden en
   tijdsemantiek gecontroleerd.
4. Alleen de titel gewijzigd, met de volledige gewenste set bewerkbare velden.
   De gewijzigde afspraak opnieuw teruggelezen en gecontroleerd.
5. Uitsluitend deze eigen testafspraak verwijderd. Een afsprakenlijst voor
   dezelfde kalender en 09:55–10:10 CET bevestigde dat de testafspraak weg was.

De eerste lokale Codex-aanroep leverde geen definitief aanmaakresultaat op.
De uitvoer meldde een nog lopende codecel; bij het uitlezen volgde
`stale code-mode host generation`. Dat was geen bewezen CalDAV-serverfout.
Afzonderlijke leescontroles vonden geen eigen testafspraak. Vervolgens is de
test rechtstreeks met de bestaande Python MCP-client uitgevoerd, via exact
de `rpi4-test`-URL en authenticatiehelper uit de bestaande Codex-configuratie.
Dezelfde testsleutel en identieke aanmaakvelden zijn behouden. Er zijn geen
configuratie-, toegangs- of beveiligingsinstellingen gewijzigd.

De rechtstreekse uitvoering bevestigde: `create`, `read_after_create`, `update`
en `read_after_update` geslaagd; de delete-tool keerde terug en
`absence_verified=true`, `cleanup=removed`. De geslaagde schrijftest bewijst
de MCP/iCloud-functies; de eerdere vastgelopen Codex-aanroep blijft een apart
clientprobleem. Er zijn geen automatische mutatieretries uitgevoerd.

Daarna is op verzoek van de gebruiker nog één grappige sportafspraak aangemaakt
voor 9 december om 10:00 CET, teruggelezen en in de afsprakenlijst gevonden.
De gebruiker heeft zelf bevestigd dat de afspraak en het icoon zichtbaar waren.
Op diens afzonderlijke verwijderopdracht is exact die afspraak verwijderd;
een nieuwe afsprakenlijst bevestigde dat ze verdwenen was.

## Concrete volgende opdracht

Publiceer de goedgekeurde add-on onder de naam `CalDav MCP` op GitHub.
De basislees- en schrijfcontrole hoeft niet opnieuw als ontbrekende functionaliteit
te worden onderzocht. De huidige publicatieopdracht geeft geen toestemming voor
deployment, toegangs- of beveiligingswijzigingen.
Er is voor de geslaagde lees- en schrijfintegratie geen nieuwe deployment of ruimere toegang
nodig.

## Bewijs voor de overdracht

De belangrijkste bronnen zijn de door de gebruiker gedeelde opstartlogs en
handmatige tooluitvoer, de lokaal waargenomen `/mcp`-inventaris en geslaagde
calls via `codex-rpi4-test`, de rechtstreekse MCP-schrijftest via dezelfde
configuratie, de lokale Git-broncode en offline testrun.
Planning heeft de geslaagde lokale leesintegratie bevestigd vastgelegd in
`task-2648030d-16`. Het eerdere statusoverzicht staat in `task-2648030d-6` en
`task-2648030d-7`; de daaropvolgende live tests vervangen de toen openstaande
vragen over kalenderuitlezing en RPi4-toolbereikbaarheid.
