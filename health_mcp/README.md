# Health MCP — 0.1.0-alpha.1

Lokale voorbereide standalone HAOS add-on voor precies twee bestaande read-only
LoopData / Apple Health-hardloopsessietools, geen volledige Apple Health API.
Status: **RPi4 lokale proef geïnstalleerd; RPi5-releasevoorbereiding uitsluitend lokaal,
RPi5 NIET GEÏNSTALLEERD en Health MCP NIET GEPUBLICEERD**. Naam Health MCP, slug
health_mcp en versie 0.1.0-alpha.1 blijven gelijk; uitsluitend aarch64. Supervisor
bouwt uit Dockerfile + gepinde requirements.lock (PyMySQL==1.1.2), zonder image-tag.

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

Vul later op RPi5 uitsluitend via de privé HA add-oninterface onderstaande opties in.
Gebruik bestaande read-only DB-credentials; kopieer geen credentials naar chat,
bronbestanden of testlogs. Deze instructie wijzigt nu niets op een HAOS-host.

| Optie | RPi5-instructie |
| --- | --- |
| mcp_token | Eigen token: 32–512 afdrukbare ASCII-tekens zonder spaties, verschillend van DB-wachtwoord |
| loopdata_host | core-mariadb, door gebruiker opgegeven voor RPi5; alleen in dezelfde HAOS-context gebruiken |
| loopdata_port | 3306 |
| loopdata_timeout | 10 seconden |
| loopdata_tls_mode | verify; TLS-verificatie behouden |
| loopdata_ca_file | Leeg gebruikt systeem-CA; anders optioneel absoluut in-container CA-pad, zonder .. of control chars |
| loopdata_username | Bestaande read-only DB-gebruikersnaam privé invullen |
| loopdata_password | Bestaand DB-wachtwoord privé invullen; nooit als MCP-token gebruiken |
| log_level | info |

Laat de hostpoort leeg. Er is geen TLS-disable-advies en geen CA-/netwerk-/grantwijziging
onderdeel van deze voorbereiding. Als verificatie faalt, eerst de oorzaak vaststellen.

`/data/options.json` is autoritatief en vervangt ieder gebruikt LoopData-envveld.
Er is geen optionele enabled-schakelaar: geldige configuratie registreert beide tools;
een incomplete configuratie start geen lege server. Starten valideert geen live DB-login.

Gebruik uitsluitend een bestaande read-only DB-identiteit; de add-on maakt geen
accounts, grants of schema aan. TLS-verificatie blijft aan; er bestaat geen
automatische downgrade. Een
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

## RPi5 repository-installatie — nog niet gepubliceerd of geïnstalleerd

Voor een latere afzonderlijk goedgekeurde publicatie/installatie is de normale
HA-repository `https://github.com/Deluka-BE/home-assistant-apps` bedoeld, geen lokale
RPi5-map. Supervisor ontdekt de add-on via health_mcp/config.yaml in de repository.
Het HA repo-ID volgt sha1(lowercase(repository-URL))[:8]: voor die exacte URL is dat
`d0d7fc8a`. Verwachte volledige slug: `d0d7fc8a_health_mcp`; DNS vervangt underscores
door streepjes. Verwachte interne URL: **http://d0d7fc8a-health-mcp:8765/mcp**.
Controleer altijd de actuele slug-prefix in de HA UI en de echte Supervisor-hostname.
Een andere repository-URL/branch kan een andere prefix geven.

`http://local-health-mcp:8765/mcp` hoort alleen bij de al geïnstalleerde lokale
RPi4-testvariant (`local_health_mcp`), niet bij de RPi5-repository-installatie.
MCPHub gebruikt Authorization: Bearer <eigen mcp_token>, niet het DB-wachtwoord.
De Health-branch is nog niet gepusht; er is alleen een lokaal PR-concept. Geen
remote PR, merge, connector of grant gemaakt in deze releasevoorbereiding.

## Same-host DB-context en native bewijsgrens

De gebruiker heeft `core-mariadb` opgegeven als DB-host op RPi5. Health MCP op diezelfde
HAOS-host gebruikt de lokale container-DNS-context van MariaDB en vermijdt daarmee
de cross-host container-DNS-beperking van een RPi4-client. Dit is een andere topologie,
geen bewijs dat DNS/TLS/CA/auth/schema of SELECT-rechten op RPi5 correct zijn.
De eerdere RPi4-probe gaf na 3934 ms alleen loopdata_read_failed; die generieke fout
bewijst op zichzelf niet dat DNS de oorzaak was. Er is nu geen nieuwe DB-call gedaan.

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
VALIDATION.md bewaart het oorspronkelijke d701ae0-offlinebewijs. Voor deze drie
documentatiewijzigingen is alleen git diff --check uitgevoerd; geen suite herhaald.

Actueel hergebruikt bewijs: 60 offline tests + Node en Carbon-bronreview PASS.
Native RPi4 ARM64 build/install geslaagd, versie 0.1.0-alpha.1 gestart met
HEALTH_MCP stage=http code=ready; verse remote 2/2 Health-contractmatch PASS.
Eén minimale RPi4 DB-read faalde na 3,9s met loopdata_read_failed; dus geen succesvolle
native DB-validatie. Geen live gegevens of credentials in bewijs opgenomen.

RPi5 is niet fysiek getest. Native DB/TLS/auth/schema/SELECT-validatie op RPi5,
HAOS-back-upuitsluiting en offline ARM-reproduceerbaarheid blijven onbewezen.
Readiness is HTTP-readiness, geen DB-bewijs. Geen nieuwe build/install/DB-call of
publicatie uitgevoerd tijdens deze lokale RPi5-documentatievoorbereiding.
