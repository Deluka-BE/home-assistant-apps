# Release acceptance — Health MCP 0.1.0-alpha.1

Status **READY als lokale RPi5-releasevoorbereiding; NIET GEPUBLICEERD en niet op
RPi5 geïnstalleerd**. De RPi4 lokale proef is eerder geïnstalleerd; geen nieuwe Pi-actie.

## Behouden lokale acceptatiecriteria

- Exact twee READ-tools: loopdata_get_running_session en loopdata_list_running_sessions.
- Originele toolnamen, descriptions, volledige inputs, ontbrekend outputSchema en annotations gelijk aan gateway184aeb5; beide providerbestanden byte-identiek.
- Alle 17 upstream LoopData-regressiemethodes behouden en groen met uitsluitend synthetische fixtures.
- Geparametriseerde SELECTs, vaste database/source, UTC/Brussels-DST, keysetcursor/limits, Decimal/output-budgets, units en PII-allowlist behouden.
- Alleen bestaande UTC-sessie-instelling naast de SELECT; geen DML/DDL/commit/helperqueries.
- PyMySQL offline-status eerlijk; native authenticatie en SELECT-rechten niet afleiden uit mocks.
- TLS-verificatie en expliciet uit, timeoutlimieten, geen downgrade vóór auth; foutdetails/SQL-parameters/credentials niet geopenbaard.
- Autoritatieve options en apart MCP-token, Bearer/host/body/Origin/method-boundary, Supervisor fail-closed.
- Private map0700/database0600, retentie10d/20000, Ingress-peer/Health-CSRF/CSP/textContent en geen health/PII-logs.
- Centrale vaste HEALTH_MCP stage/code vóór falende exit; ready pas na ASGI-binding, geen verborgen bootfouten of traceback.
- Node log-UI test, git diff --check en pakketmanifest/checksums groen.

## Toekomstige RPi5-repositoryverbinding — NIET GEPUBLICEERD/GEÏNSTALLEERD

| Veld | Bedoeling, geen bestaande configwijziging |
| --- | --- |
| Naam | Health MCP |
| Transport | Streamable HTTP, stateless JSON |
| Bestaande lokale RPi4-testvariant | http://local-health-mcp:8765/mcp; uitsluitend RPi4 |
| GitHub-repository-URL | http://d0d7fc8a-health-mcp:8765/mcp |
| Authorization | Bearer <eigen mcp_token>, niet DB-wachtwoord |
| Scope | Alleen de twee bestaande read-only LoopData-tools |
| Hostpoort | Leeg |

Repo-ID sha1(lowercase('https://github.com/Deluka-BE/home-assistant-apps'))[:8] is
d0d7fc8a; verwacht d0d7fc8a_health_mcp. Controleer de actuele HA UI slug-prefix en
Supervisor-hostname; de RPi5-URL is een voorstel, geen bereikbaarheidsbewijs.
README.md beschrijft privé invullen: mcp_token 32–512 printable ASCII zonder spaties,
verschillend van DB-wachtwoord; loopdata_host=core-mariadb, loopdata_port=3306,
loopdata_timeout=10, loopdata_tls_mode=verify, loopdata_ca_file leeg=systeem-CA of
optioneel absoluut in-container CA-pad, loopdata_username en loopdata_password privé,
log_level=info. Hostpoort leeg. Geen TLS-disable-advies of CA/netwerkwijziging.
Alleen twee bestaande LoopData/Apple Health-leestools, geen volledige Apple Health API.

## Hergebruikt bewijs en open native checks

- 60 offline tests + Node + Carbon-bronreview PASS op runtimekandidaat d701ae0; suite niet herhaald voor deze drie docs.
- Native RPi4 ARM64 build/install geslaagd; local_health_mcp 0.1.0-alpha.1 started + HEALTH_MCP stage=http code=ready.
- Verse remote twee-toolcontractmatch 2/2 PASS. Eén minimale RPi4 DB-read: loopdata_read_failed na 3934 ms; geen oorzaakdiagnose of succesvolle DB-read geclaimd.
- Same-host Health/MariaDB op RPi5 vermijdt de cross-host container-DNS-grens bij de opgegeven core-mariadb-host; geen bewijs voor correcte DNS/TLS/CA/auth/schema/SELECT-rechten. De RPi4-foutcode bewijst geen DNS-oorzaak.
- RPi5 niet fysiek getest; native DB/TLS/auth/schema en HAOS-back-upuitsluiting onbewezen. backup_exclude alleen configuratief vastgesteld; geen offline ARM-reproduceerbaarheidsbewijs.
- Naam Health MCP/slug health_mcp/version0.1.0-alpha.1/arch[aarch64]/bronbuild zonder image-tag/PyMySQL==1.1.2 en beide toolcontracten blijven byte-identiek aan d701ae0.
- Alleen lokaal pakket en PR-concept gereedmaken; geen push, remote PR/merge/tag/release of andere remote mutatie, geen Pi/SMB/DB-acties in deze fase.
