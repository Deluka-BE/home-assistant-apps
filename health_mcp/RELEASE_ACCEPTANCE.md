# Release acceptance — Health MCP 0.1.0-alpha.1

Status **READY lokaal; NIET GEÏNSTALLEERD en NIET GEPUBLICEERD**.

## Lokaal te bewijzen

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

## Toekomstig connectorvoorstel — NIET GEÏNSTALLEERD

| Veld | Bedoeling, geen bestaande configwijziging |
| --- | --- |
| Naam | Health MCP |
| Transport | Streamable HTTP, stateless JSON |
| Lokale RPi4-proef-URL | http://local-health-mcp:8765/mcp |
| GitHub-repository-URL | http://d0d7fc8a-health-mcp:8765/mcp |
| Authorization | Bearer <eigen mcp_token>, niet DB-wachtwoord |
| Scope | Alleen de twee bestaande read-only LoopData-tools |
| Hostpoort | Leeg |

Controleer later de daadwerkelijke HA UI slug-prefix en Supervisor-hostname. De
repositoryvariant en beide URL’s zijn toekomstvoorstellen, geen bereikbaarheidsbewijs.
DB-opties worden alleen met veldnamen in README.md beschreven; waarden privé invoeren.
Geen bestaande connector of grant wijzigen binnen deze voorbereiding.

## Open native checks

Onafhankelijke review, aarch64 imagebuild, echte DB-connectiviteit/auth/SELECT/TLS/CA,
UTC/Brussels-resultaatvalidatie, HAOS bridge/Ingress en native backupuitsluiting blijven
ongetest. backup_exclude is alleen configuratief vastgesteld. Eventuele latere RPi4
SMB-staging/installatie is een aparte uitvoering; nu geen SMB/Pi/publish-actie.
