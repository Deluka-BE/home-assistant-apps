# Release acceptance — 0.1.0-alpha.1

## Lokaal vereist

- Alle 83 upstream regressiemethodes behouden en groen met netwerk geblokkeerd.
- Exact 19 tools: 12 READ en 7 WRITE-capable; alle input/output-schema’s en annotations gelijk aan upstream 184aeb5.
- Providerbytes en alle 19 handler-AST’s gelijk; geportte transporttests expliciet in UPSTREAM.json verantwoord.
- Alle 7 writes via authenticated HTTP met uitsluitend in-memory fixtures; stale preview/revision wordt geweigerd.
- Bearer/host/body/method/Origin checks, Supervisor self-info fail-closed, Ingress-peer en CSRF/CSP tests groen.
- Logmap 0700/database 0600; retentie 10 dagen/20000, geen private waarden in logrecords.
- Startup imports/logs/options/network/application/http-fouten schrijven vóór exit uitsluitend veilige stage-code op centrale stderr.
- Geen klaar-melding bij een mislukte startup; ready pas na Uvicorn startup/binding.
- Node log-UI test en git diff --check groen. Release-tar en elk manifestbestand geverifieerd.

## MCPHub-connectorvoorstel ter review

Concept, nog geen wijziging aan bestaande MCPHub-config. De exacte MCPHub-configstructuur
moet bij uitvoering tegen diens bestaande schema worden gecontroleerd; onderstaande
velden beschrijven de bedoelde verbinding en zijn geen ongeverifieerde importconfig.

| Veld | Voorgestelde waarde |
| --- | --- |
| Naam | Hevy MCP |
| Transport | Streamable HTTP, stateless JSON |
| URL | http://<door Supervisor bevestigde add-on-hostname>:8765/mcp |
| Authorization | Bearer <privé ingevulde mcp_token> |
| Scope | 19 Hevy-tools; geen andere providers |
| Hostpoort | Geen |

Gebruik geen verzonnen hash/hostname of Hevy API-key als connector Bearer-token.
De bestaande RPi4-test connector en alle andere connectors blijven ongewijzigd.
De 7 schrijfbare tools blijven als zodanig gemarkeerd; hun previews/revisionchecks
zijn onderdeel van het contract en mogen niet door connector retries worden omzeild.

## Nog niet geaccepteerd door deze lokale fase

Onafhankelijke Carbon-review, reproduceerbare aarch64 imagebuild en HAOS/RPi4 runtime
zijn nog uit te voeren. Geen offline ARM-buildbewijs: lokale venv is x86_64, wheelhouse
is ontoereikend. Geen live Hevy read/write-validatie, deploy/restart of publieke release.
Wijzigingen aan MCPHub en live writes vallen buiten deze fase.
