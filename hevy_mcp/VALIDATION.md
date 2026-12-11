# Lokale validatie — 0.1.0-alpha.1

Uitgevoerd met bestaande `/home/philip/ai-machine/caldav-test-venv`, Python 3.14,
zonder downloads/install en met IP-connecties, DNS, datagrams, bind/listen geblokkeerd.

- `python -B -m tests.run_offline`: **124 tests, OK**; geen skips.
- Alle **83** upstream Hevy regressiemethodes behouden en groen.
- Alle **19** runtime input/output JSON-schema’s, beschrijvingen en annotations gelijk
  aan de uit ongewijzigde upstream 184aeb5 gegenereerde baseline; **12 READ / 7 WRITE**.
- Tweede onafhankelijke extractie met `tests/upstream_contract.py` tegen bestaande
  geverifieerde bronbackup: byte-identiek aan baseline (`cmp` exit 0).
- Alle 19 handler-AST’s en alle gekopieerde provider/client/model/sync-bestanden
  geverifieerd; wijzigingen beperkt tot registratie en geportte transporttests.
- Alle 7 schrijftools via Bearer HTTP tegen in-memory mock; stale tokens geweigerd.
- Node `tests/log_ui_runtime.cjs`: PASS (clear-race, textContent, runtime logniveau).
- `git diff --check` en `git diff --cached --check`: PASS.

Startupbewijs (`tests/test_startup.py`, 8 methodes):

```text
HEVY_MCP stage=imports code=failed
HEVY_MCP stage=logs code=failed
HEVY_MCP stage=options code=failed
HEVY_MCP stage=network code=failed
HEVY_MCP stage=application code=failed
HEVY_MCP stage=http code=failed
```

Tests controleren exacte centrale stderr-uitvoer terwijl synthetische uitzonderingen
private marker/tracebacktekst bevatten; die waarden komen niet in de uitvoer. Ook
bindfout, SystemExit en cleanupfouten worden afgevangen. Uvicorn-startupvolgorde is
met mocks gecontroleerd: `code=ready` pas na startup/binding, nooit bij fout of
afgemelde lifespan. Production framework-silencing laat uitsluitend de vaste stage-code
door en geen geïnjecteerde payload op stdout/stderr. Geen echte listener geopend.

Niet uitgevoerd: aarch64 imagebuild, HAOS/RPi4 runtime, live Hevy-verkeer,
onafhankelijke Carbon-review, deployment of MCPHub-configwijzigingen.
