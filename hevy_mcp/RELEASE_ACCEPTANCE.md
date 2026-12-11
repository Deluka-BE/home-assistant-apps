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
| Repository-URL (verwacht) | http://d0d7fc8a-hevy-mcp:8765/mcp |
| Authorization | Bearer <eigen mcp_token>, niet de Hevy API-key |
| Scope | 19 Hevy-tools; geen andere providers |
| Hostpoort | Geen |

Controleer de actuele repositoryprefix in de HA UI: verwacht `d0d7fc8a_hevy_mcp`,
DNS `d0d7fc8a-hevy-mcp` (onderbouwing in README.md). Gebruik de feitelijk bevestigde
hostname. `local-hevy-mcp` hoort alleen bij de RPi4 lokale proefmap.
De bestaande RPi4-test connector en alle andere connectors blijven ongewijzigd.
De 7 schrijfbare tools blijven als zodanig gemarkeerd; hun previews/revisionchecks
zijn onderdeel van het contract en mogen niet door connector retries worden omzeild.

## Hergebruikte acceptatie en open grenzen

- 124 offline Python-tests (83 upstream, 19-toolparity, 7 HTTP mock-writes, 8 startupdiagnostiek), Node en Carbon-bronreview PASS; voor deze docwijziging alleen git diff --check, geen suite herhaald.
- RPi4 lokale bronbuild/install geslaagd; `local_hevy_mcp` versie 0.1.0-alpha.1, started en centrale `HEVY_MCP stage=http code=ready` bevestigd.
- Verse remote 19/19 Hevy-contractmatch; alle 12 READ-tools live: 10 PASS, 2 NOT_APPLICABLE (ontbrekende/ambigue standaardtitels), 0 FAILED, 0 SKIPPED. Begrensde scans blijven partial waar aangegeven.
- Alle 7 writes uitsluitend mock-bewezen, nooit live aangeroepen.
- RPi5 statisch aarch64-compatibel, niet fysiek getest; geen RPi5-deploy in deze fase.
- Offline reproduceerbare ARM-build en native HAOS-back-upuitsluiting zijn onbewezen. `backup_exclude: [hevy_logs]` is alleen configuratief vastgesteld.
- Deze GitHub-PR moet vóór merge onafhankelijk worden beoordeeld. Geen merge, Pi-mutatie of MCPHub-configwijziging in de publicatievoorbereiding.
