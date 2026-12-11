# Hevy MCP — 0.1.0-alpha.1

Standalone HAOS add-on met exact 19 Hevy-tools: 12 read-only en 7 schrijfbaar.
Gebaseerd op personal-mcp-gateway `184aeb5fc9ba54ba018eb37c2f4e2944a7aef3bf`.
Providerbestanden, validators en handlerlogica zijn behouden; zie UPSTREAM.json.
Geen Apple Music-, Calendar-, Spotify- of Auth0-runtime.

## Gebruik op HAOS

Alleen aarch64. Lokale build, handmatig starten, interne bridge networking.
Vul privé via de add-onconfiguratie `mcp_token` en `hevy_api_key` in.
Het MCP-token moet 32–512 afdrukbare ASCII-tekens zonder spaties bevatten.
De Hevy-key moet niet leeg zijn en mag geen control characters bevatten.
`log_level` is debug/info/warn/error (standaard info). Opties uit
`/data/options.json` zijn autoritatief. De bootstrap schakelt geërfde Hevy-mockmodus uit.

Laat de HAOS-hostpoort leeg. De add-on controleert Supervisor self-info en weigert
host networking of enige gepubliceerde hostpoort. MCP gebruikt intern uitsluitend
`POST http://<Supervisor-hostname>:8765/mcp` met `Authorization: Bearer <mcp_token>`.
Geen browser-Origin, queryparameters of extra Authorization-headers; bodylimiet 65536.
De uitgaande Hevy-call gebruikt apart de officiële `api-key` header over HTTPS naar
`https://api.hevyapp.com` met de bestaande 20s timeout. Er worden geen nieuwe API-routes toegevoegd.

## Installatie via de GitHub HA-repository (RPi5)

Na merge/publicatie: voeg `https://github.com/Deluka-BE/home-assistant-apps` toe via
Home Assistant > Instellingen > Add-ons > Add-onwinkel > Repositories, vernieuw de
winkel en selecteer **Hevy MCP 0.1.0-alpha.1**. Supervisor ontdekt `hevy_mcp/config.yaml`
in de catalogus; deze bronbuild gebruikt Dockerfile + requirements.lock, zonder image-tag.
Geen lokale add-onmap nodig. Deze voorbereiding installeert niets op RPi5.

[Supervisor-ID/DNS-regels](https://contributors.home-assistant.io/apps/how-apps-work/#names-and-ids):
een repository-add-on krijgt `<repo_prefix>_hevy_mcp`; voor interne DNS worden
underscores streepjes. Voor de bovenstaande URL is de SHA-1-prefix `d0d7fc8a`, dus
verwachte slug `d0d7fc8a_hevy_mcp` en URL **`http://d0d7fc8a-hevy-mcp:8765/mcp`**.
Controleer altijd de actuele volledige slug/prefix in de HA UI (add-onpagina-URL)
en de door Supervisor bevestigde hostname; een andere repository-URL/branch kan een
andere prefix geven. `local_hevy_mcp` / `http://local-hevy-mcp:8765/mcp` hoort alleen
bij de bestaande RPi4 lokale proefinstallatie en is niet de RPi5 repository-hostname.

Vul opties privé in, laat de hostpoort leeg en start via de HA UI. Verwacht in het
centrale log `HEVY_MCP stage=http code=ready`. Een MCPHub-connector op dezelfde HAOS-host
gebruikt de geverifieerde interne URL en **`Authorization: Bearer <eigen mcp_token>`**;
dit token is niet de Hevy API-key. Er wordt hier geen connector of grant gewijzigd.

## Tools en contracten

Alle input/output JSON-schema’s, beschrijvingen en annotations staan volledig in
`tests/fixtures/upstream_contracts.json`, rechtstreeks gegenereerd uit upstream runtime
met MCP 2.2.0. De volledige vergelijking bewaakt alle 19 tools (de oude upstream
`hevy_tool_schemas.json` bevat slechts 9). Runtimevalidators staan ongewijzigd in
`hevy_mcp/models.py` en `hevy_mcp/providers/hevy/{history_models,history,extensions,workout_create}.py`.
Nullable is niet automatisch optioneel: gebruik de required-lijsten in het schema.

| Tool | Klasse | Parameters (default indien optioneel) | Outputmodel |
| --- | --- | --- | --- |
| hevy_list_routines | READ |  | RoutineList |
| hevy_get_routine | READ | routine_id:string | RoutineDetail |
| hevy_get_named_routines | READ | full_workout_name:string, routine_a_name:string, routine_b_name:string | NamedRoutines |
| hevy_preview_full_sync | READ | full_workout_name:string="Full Workout", routine_a_name:string="Routine A", routine_b_name:string="Routine B" | SyncPreview |
| hevy_apply_full_sync | WRITE-capable | full_workout_name:string="Full Workout", preview_token:string, routine_a_name:string="Routine A", routine_b_name:string="Routine B" | SyncApplied |
| hevy_update_routine | WRITE-capable | allow_exercise_additions:boolean=false, allow_set_count_changes:boolean=false, expected_revision_token:string, routine:RoutineInput, routine_id:string | RoutineUpdated |
| hevy_list_workouts | READ | page:integer=1, page_size:integer=5 | WorkoutPage |
| hevy_get_workouts_by_date | READ | end_date:string, max_pages:integer=5, page_size:integer=10, start_date:string, start_page:integer=1 | WorkoutPeriod |
| hevy_get_workout | READ | workout_id:string | WorkoutDetail |
| hevy_get_exercise_history | READ | end_date:string, exercise_template_id:string, start_date:string | ExerciseHistory |
| hevy_create_workout | WRITE-capable | end_time:string, exercises:array, start_time:string, title:string | WorkoutDetail |
| hevy_search_exercises | READ | max_pages:integer=10, query:string, start_page:integer=1 | TemplateSearch |
| hevy_get_exercise_template | READ | exercise_template_id:string | ExerciseTemplate |
| hevy_create_routine | WRITE-capable | routine:NewRoutine | RoutineCreated |
| hevy_update_workout | WRITE-capable | corrections:array, expected_revision_token:nullable=null, is_private:boolean, workout_id:string | WorkoutEdit |
| hevy_get_personal_records | READ | end_date:string, max_pages:integer=20, start_date:string, start_page:integer=1 | Statistics |
| hevy_get_exercise_stats | READ | end_date:string, exercise_template_id:string, max_pages:integer=20, start_date:string, start_page:integer=1 | Statistics |
| hevy_clone_routine | WRITE-capable | folder_id:nullable=null, routine_id:string, title:string | RoutineCreated |
| hevy_create_routine_from_workout | WRITE-capable | folder_id:nullable=null, rest_seconds:integer=90, title:string, workout_id:string | RoutineCreated |

Sync vereist een verse preview; alleen de bestemming wordt bijgewerkt.
Routine-update vereist een revision token en expliciete structuurvlaggen; oefeningen
verwijderen is verboden. De oudere RoutineInput-schema’s blijven onderscheiden van
strengere create-schema’s. Workout-update doet zonder token alleen een preview en
vereist expliciete privacy; bij toepassen volgt een extra revisieread. Hevy biedt
geen atomische conditional PUT, dus gelijktijdige edits blijven een beperking.
Onzekere create/update-uitkomsten krijgen geen automatische mutatieretry.
Stats/records worden lokaal uit gepagineerde workouts berekend; partial scans zijn
geen volledige periode- of all-time records. Er zijn geen delete-tools.

## Logs en opstartdiagnostiek

De admin Ingress-pagina heeft eigen authenticatie via de echte Supervisor Ingress-peer,
CSRF voor mutaties, CSP met nonce en textContent voor logtekst. Het MCP-token geeft geen
UI-toegang. Logs staan uitsluitend privé in `/data/hevy_logs/logs.sqlite3`: map 0700,
database 0600, retentie 10 dagen en maximaal 20000 records; viewer maximaal 500.
Geen credentials, argumenten, resultaten, headers of payloads in de diagnostiek.
Logniveau kan in de viewer tijdelijk worden veranderd; een herstart gebruikt de optie.
`backup_exclude: [hevy_logs]` is geconfigureerd; de uitsluiting uit een native HAOS-backup
is nog niet operationeel bewezen. Wissen via de viewer wist alleen deze logdatabase.

Bootstrapfouten verschijnen ook bij defecte SQLite/dependencies/config/netwerk/binding
op centrale HA stderr als vaste `HEVY_MCP stage=<stage> code=failed`.
Stages: imports/logs/options/network/application/http (bootstrap voor vroege fouten).
Geen exceptionwaarden of traceback. De klaar-melding `stage=http code=ready`
verschijnt pas nadat Uvicorn de ASGI-lifespan en binding heeft afgerond.
Normale afsluiting meldt `stage=http code=stopped`. Runtimeframeworklogs blijven onderdrukt.

## Dependencies en offline verificatie

Python 3.14 via `python:3.14-slim-bookworm`. requirements.lock bevat uitsluitend de
bestaande MCP 2.2.0/ASGI dependency closure met upstream pins. PyJWT/cryptography/cffi
blijven nodig omdat de MCP SDK zelf `pyjwt[crypto]` vereist, ook zonder Auth0.
httpx2/httpcore2/truststore zijn eveneens SDK-dependencies; de Hevy API-client zelf
gebruikt urllib uit de standaardbibliotheek. Geen CalDav/PyMySQL/Pillow/lxml stack.
Websocketondersteuning is uitgezet; geen extra websocket dependency. Test-only PyYAML
komt uit de bestaande venv en wordt niet in de image geïnstalleerd.

Vanaf deze map:

```sh
/home/philip/ai-machine/caldav-test-venv/bin/python -B -m tests.run_offline
node tests/log_ui_runtime.cjs
git diff --check
```

De runner blokkeert IP-connecties, DNS, datagrams, bind en listen met mocks plus een
procesbrede audit hook die ook intact blijft na patch.stopall in upstream tests.
De stdio-testchild heeft een eigen audit hook. Tests gebruiken alleen synthetische
fixtures/in-memory writes en ASGI TestClient, geen echte Hevy-calls.
Alle 83 upstream regressiemethodes zijn behouden; alleen Gateway/Auth0-bootstrap in
transporttests is vervangen. Aanvullend: alle 7 schrijftools via Bearer HTTP, exacte
19-toolcontracten, onveranderde handler-AST’s/providerbytes, netwerk/Bearer/UI/logs/boot.

Er is lokaal geen image gebouwd en niets gedownload/geïnstalleerd. De bestaande venv
bewijst lokale tests, geen offline ARM-build: de aangetroffen wheelhouse heeft andere
pins/x86_64 wheels. Dockerfile pip-install vereist een later goedgekeurde build met
beschikbare ARM-wheels/baseimage of netwerktoegang. Geen offline buildgarantie.

## Actuele acceptatie en grenzen

Bronkandidaat 276d99e (runtime gelijk aan 867230c, alleen cosmetische logtekst aangepast):
124 offline Python-tests groen, inclusief 83 upstream regressietests, 19-toolparity,
alle 7 HTTP mock-writes en 8 startupdiagnostiektests; Node-log-UI en Carbon-bronreview PASS.
Deze bewijsvoering wordt hergebruikt; voor de publicatiedocumentatie geen testsuite herhaald.

De RPi4 lokale bronbuild/install is geslaagd: `local_hevy_mcp`, versie 0.1.0-alpha.1,
state started, centrale ready-marker bevestigd. Verse remote MCPHub-discovery geeft
19/19 Hevy-tools met identieke namen na Hub-prefix, input/output-schema’s en annotations.
Alle 12 READ-tools zijn live aangeroepen: 10 PASS, 2 NOT_APPLICABLE wegens ontbrekende/
ambigue standaardtitels (named lookup en sync-preview), 0 FAILED en 0 SKIPPED.
Begrensde paginering bleef waar aangegeven partial; geen volledige-periodeclaims.
Alle 7 WRITE-tools zijn uitsluitend mock-bewezen, nooit live aangeroepen.

RPi5 is statisch aarch64-compatibel maar niet fysiek getest. De succesvolle RPi4-build
bewijst geen offline reproduceerbare ARM-build en geen native HAOS-backupuitsluiting.
Deze branch/PR blijft ter onafhankelijke review vóór merge; er wordt geen Pi5-deploy uitgevoerd.
