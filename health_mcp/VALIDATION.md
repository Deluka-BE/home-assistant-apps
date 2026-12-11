# Lokale validatie — Health MCP 0.1.0-alpha.1

Status **READY lokaal — NIET GEÏNSTALLEERD / NIET GEPUBLICEERD**.
Alle DB-data in deze verificatie is synthetisch; er is geen live DB benaderd.

## Resultaten

- Bestaande /home/philip/ai-machine/caldav-test-venv: PyMySQL distribution1.1.2 offline aanwezig; import PASS zonder connectie. Geen pip-install of download.
- `python -B -m tests.run_offline`: **60 tests, OK, nul skips**.
- 17 geporteerde upstream LoopData-regressiemethodes groen; alleen package-import/patchpad en de Gateway-packagingtest aangepast.
- 3 contract/provenancetests: exact twee upstream tools, byte-identieke providerbestanden en geen andere provider opgenomen. Volledige inputSchema/descriptions/annotations en ontbrekend outputSchema gelijk aan upstream184aeb5.
- Tweede contractextractie met tests/upstream_contract.py tegen de ongewijzigde lokale upstreammodule: `cmp` exit0, byte-identiek aan baseline.
- 4 extra DB-safetytests: echte offline driverpin, vaste DB/geparametriseerde queries/timeouts, expliciet TLS-uit, CA-fout zonder connect/downgrade en driver TLS-capabilityweigering vóór authenticatie.
- 12 standalone opties/HTTP/netwerktests: beide tools via ASGI HTTP met mock DB, Bearer/host/body/Origin/method, Supervisor fail-closed, gescheiden tokens en autoritatieve DB-velden.
- 16 private logstore/Ingress/privacytests: 0700/0600, retentie, CSRF/CSP/textContent, geen records/SQL-params/PII/credentials in logs.
- 8 startupdiagnostiektests: imports/logs/options/network/application/http-fouten op centrale stderr, veilige SystemExit/cleanup, ready pas na binding en frameworklogredactie.
- Node tests/log_ui_runtime.cjs: PASS clear-race, veilige textContent en runtime logniveau.
- git diff --check en staged diff --check: PASS.

De runner blokkeert IP-connecties, DNS, datagrams, bind en listen met mocks én een
procesbrede audit hook. Tests gebruiken ASGI TestClient, geen echte HTTP-listener.
Driver-auth wordt uitsluitend met fake constructors en mocks gecontroleerd.

## Exacte centrale startupcodes

De tests injecteren uitzonderingen met synthetische private/tracebackmarkers en
controleren uitsluitend de volgende vaste stderr-vormen, zonder de markerwaarden:

```text
HEALTH_MCP stage=imports code=failed
HEALTH_MCP stage=logs code=failed
HEALTH_MCP stage=options code=failed
HEALTH_MCP stage=network code=failed
HEALTH_MCP stage=application code=failed
HEALTH_MCP stage=http code=failed
```

Ready verschijnt alleen ná Uvicorn startup en self.started; bij een mislukte
ASGI-startup/binding verschijnt geen klaar-melding. Normale stop meldt code=stopped.
Dit is synthetisch bewijs van het bootpad, geen native HAOS- of DB-readinessbewijs.

## Nog niet bewezen

Geen aarch64 imagebuild, native MariaDB-connectiviteit/auth/SELECT-rechten/TLS/CA,
geen HAOS/Ingress/back-upcontrole, geen fysieke RPi4/RPi5-test, geen live healthrecords.
Geen onafhankelijke review, installatie of publicatie uitgevoerd. Toekomstige URL’s
in README/OVERDRACHT zijn expliciet nog niet geïnstalleerd.
