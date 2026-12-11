# Health MCP — 0.1.0-alpha.1

Lokale voorbereide standalone HAOS add-on voor precies twee bestaande read-only
LoopData / Apple Health-tools. Status: **READY voor onafhankelijke review en een
latere proef; NIET GEÏNSTALLEERD en NIET GEPUBLICEERD**.

## Exacte tools en herkomst

| Tool | Verplichte argumenten | Optioneel | Resultaat |
| --- | --- | --- | --- |
| loopdata_list_running_sessions | start_date, end_date | limit (standaard 20), cursor | dict met sessions en next_cursor |
| loopdata_get_running_session | workout_id | — | dict met begrensde samenvatting, tijdreeksen, km-splits en dekking |

Beide tools behouden de exacte upstream namen, descriptions, inputs en annotations:
readOnlyHint=true, destructiveHint=false, idempotentHint=true, openWorldHint=true.
De upstream return-annotatie is generiek `dict`: er is geen geadverteerd outputSchema;
MCP kan de bestaande JSON-uitkomst als text-content leveren. Dit blijft voor parity
zo; er is geen nieuw outputmodel of nieuwe medische analyse toegevoegd.
Onbekende extra MCP-argumenten worden zoals upstream genegeerd; ze worden nooit SQL
of DB-verbindingsopties. Provider-validatie en de vaste queries begrenzen de toegang.

Bron: personal-mcp-gateway `184aeb5fc9ba54ba018eb37c2f4e2944a7aef3bf`, uitsluitend
`hevy_mcp/providers/loopdata/provider.py` en `tools.py`. Beide bestanden zijn
byte-identiek gekopieerd naar het pakket `health_mcp.providers.loopdata`.
UPSTREAM.json bevat originele blob-SHA’s, padmapping, testadaptatie en contractbaselinehash.
De standalone transport-/Ingress-/bootstrapcode volgt de Hevy MCP alpha.1 infrastructuur;
er is geen Hevy-, CalDav-, Spotify-, Node-RED- of HA-readerprovider opgenomen.

## Autoritatieve configuratie

Alleen onderstaande DB-veldnamen horen bij de configuratie; vul waarden uitsluitend
privé in de latere HA add-oninterface in, nooit in chat, bronbestanden of testlogs:

- loopdata_host
- loopdata_port
- loopdata_username
- loopdata_password
- loopdata_timeout
- loopdata_tls_mode
- loopdata_ca_file

Daarnaast: `mcp_token` en `log_level`. Het MCP-token is strikt apart van het
DB-wachtwoord en mag niet dezelfde waarde hebben. Het bevat 32–512 afdrukbare
ASCII-tekens zonder spaties. Logniveau: debug/info/warn/error, standaard info.
`/data/options.json` is autoritatief en vervangt ieder gebruikt LoopData-envveld.
Er is geen optionele enabled-schakelaar: geldige configuratie registreert beide tools;
een incomplete configuratie start geen lege server. Starten valideert geen live DB-login.

Gebruik uitsluitend een bestaande read-only DB-identiteit; de add-on maakt geen
accounts, grants of schema aan. TLS-verificatie staat standaard aan. Alleen een
expliciete keuze kan TLS uitzetten; er bestaat geen automatische downgrade. Een
optionele CA moet later binnen de private containerdata beschikbaar zijn; geen
sharemount of certificaatprovisioning is in deze voorbereiding uitgevoerd.

## Databasegedrag en databeperking

De provider gebruikt vaste, geparametriseerde SELECTs op de bestaande LoopData-tabel
met vaste Apple Health-bronfilter. Alleen de bestaande sessie-instelling
`SET time_zone = '+00:00'` wordt vóór de SELECT uitgevoerd. Geen DML, DDL, commit,
SET NAMES of extra autocommit-helper; driver charset wordt in de handshake onderhandeld.
De geverifieerde TLS-modus weigert een server zonder TLS-capability vóór authenticatie.
Connect/read/write timeouts blijven begrensd; write_timeout begrenst protocolverkeer,
niet een toegestane databasewrite. Er zijn geen write-tools.

Datumfilters blijven halfopen kalenderdagen in Europe/Brussels, omgerekend naar UTC,
inclusief zomertijd. Lijsten bevatten maximaal 100 rijen per pagina, met gevalideerde
keysetcursor. Detail gebruikt maximaal 262144 bytes bron-JSON en 65536 bytes output.
Allowlisted units/origins, Decimal-waarden, ontbrekende waarden en output-budget-
omissietellingen blijven behouden. Ruwe JSON, persoonlijke metadata, GPS en onbekende
velden worden niet als vrije payload doorgegeven. De bestaande gezondheidsmetingen
in toolresultaten zijn gevoelig; de logger neemt nooit resultaten of parameters over.

## Intern MCP en private logs

Streamable HTTP gebruikt alleen POST /mcp, bodylimiet 65536, geen query/browser-Origin,
één Authorization-header en hmac.compare_digest. Supervisor self-info moet bridge
networking, lege hostpoorten en een geldige interne hostname bevestigen vóór binding.
Laat de HAOS-hostpoort leeg. MCPHub gebruikt `Authorization: Bearer <eigen mcp_token>`;
het DB-wachtwoord is geen MCP Bearer-token.

De private admin Ingress-viewer gebruikt echte Ingress-peercontrole, X-Health-CSRF,
CSP-nonces en textContent. Logs: `/data/health_logs/logs.sqlite3`, map0700/database0600,
10 dagen / 20000 records, view500. Geen health-records, SQL-parameters, PII,
credentials, headers of exceptiondetails in logs. Wisdialoog: “Gezondheidsgegevens
worden niet gewijzigd.” `backup_exclude: [health_logs]` is geconfigureerd, maar native
HAOS-back-upuitsluiting is nog niet getest.

Alle bootstrapfouten melden vóór exit op centrale stderr alleen
`HEALTH_MCP stage=<stage> code=failed` (imports/logs/options/network/application/http).
Dit werkt ook bij import-/SQLite-/bindfouten en SystemExit, zonder traceback of
configwaarden. `HEALTH_MCP stage=http code=ready` volgt pas nadat Uvicorn de ASGI-
lifespan en daadwerkelijke binding heeft voltooid (`self.started`). Readiness betekent
dat het MCP-verkeer kan worden ontvangen; het bewijst geen DB-connectiviteit.

## Toekomstige URL’s — NIET GEÏNSTALLEERD

| Mogelijke latere installatie | Verwachte interne URL, nog niet bereikbaar bewezen |
| --- | --- |
| RPi4 lokale proefmap | http://local-health-mcp:8765/mcp |
| GitHub HA-repository | http://d0d7fc8a-health-mcp:8765/mcp |

De repositoryvariant verwacht slug `d0d7fc8a_health_mcp`; controleer bij een latere
installatie de actuele slug-prefix in de HA UI en de echte Supervisor-hostname.
Deze voorbereide branch is niet gepusht; de Health-add-on staat niet in remote main.
Geen bestaande MCPHub-connector of grant is gewijzigd.

## Offline verificatie en dependencies

Python3.14 via python:3.14-slim-bookworm. requirements.lock bevat de bestaande gepinde
MCP2.2.0/ASGI dependency closure, PyMySQL1.1.2 en expliciete IANA-tzdata voor Brussels.
PyJWT/cryptography/cffi blijven SDK-transitives; er is geen Auth0-runtime. Geen
Hevy/CalDav/Pillow/websockets. PyYAML is alleen testdependency in de bestaande venv.

Vanaf deze map:

```sh
/home/philip/ai-machine/caldav-test-venv/bin/python -B -m tests.run_offline
node tests/log_ui_runtime.cjs
git diff --check
```

Alle DB-antwoorden zijn synthetisch/mock. De runner blokkeert IP-connecties, DNS,
datagrams, bind en listen met mocks plus een onverwijderbare proces-audit hook.
De 17 upstream LoopData-regressiemethodes zijn behouden; de packagingtest gebruikt
nu standalone opties. De twee tools worden 1-op-1 tegen een uit de ongewijzigde
upstreammodule gegenereerde baseline vergeleken; providerbytes worden geverifieerd.
Zie VALIDATION.md voor resultaten. Er is niets gedownload/geïnstalleerd of native gebouwd.

Nog uit te voeren onder aparte scope: native DB-connectiviteit/auth/SELECT-rechten,
TLS/CA-validatie, dekkings- en datumfilterchecks op de echte instance, HAOS-netwerk/
Ingress/back-upchecks en aarch64 imagebuild. Er is geen offline ARM-buildbewijs.
