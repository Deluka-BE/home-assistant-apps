# Overdracht — Hevy MCP alpha.1

De bronkandidaat is door Carbon gereviewd en op RPi4 read-only geaccepteerd.
Deze GitHub-publicatievoorbereiding vereist nog onafhankelijke PR-review vóór merge;
geen RPi5-installatie of MCPHub-configwijziging maakt deel uit van deze fase.

## Herkomst en review

Catalogusbron lokaal 92174c55175ee1c70ddf75405de5c8426974184c, door Planning als
identieke tree van catalogus-main mergecommit c7a0b319583c597b892b073b3b016a2c2bc94395
goedgekeurd. Nieuwe branch/worktree hevy-mcp-standalone-alpha1; bestaande checkouts blijven staan.
UPSTREAM.json bevat originele blob-SHA’s, expliciete server/testadaptaties en contractbaselinehash.
De provider/client/models/sync/history/extensions/workout_create-bestanden zijn byte-identiek.
Alle 19 handler-AST’s zijn identiek; server.py gebruikt gewone MCPServer en een registerfunctie.

Review: controleer vooral 19-toolparity, alle 7 write-guards, aparte mcp_token/hevy_api_key,
interne Supervisor-hostvalidatie, private logs en het safe-failure bootpad in run.py.
De bootstrap vangt ook SystemExit uit Uvicorn, meldt een vaste stage-code en sluit
listener/logs. Readiness volgt Uvicorn.started ná startup/binding, niet build_app().

## Pakketcontrole

Release-directory bevat git-gearchiveerd tar.gz, MANIFEST.json en SHA256SUMS.
Manifest vermeldt branch/commit/base/toolcontracthash en SHA256 plus omvang voor elk bestand.
Controleer `sha256sum -c SHA256SUMS` en vergelijk tar-leden met manifest vóór latere installatie.
Het pakket bevat uitsluitend de gecommitteerde hevy_mcp-map, geen .git, credentials of caches.

## Bevestigde RPi4-proef en bewijs

De lokale RPi4-bronbuild/install is geslaagd: slug `local_hevy_mcp`, versie 0.1.0-alpha.1,
state started en `HEVY_MCP stage=http code=ready`. Verse MCPHub-discovery: alle 19 Hevy-
contracten gelijk. Alle 12 live READ-tools aangeroepen: 10 PASS, 2 NOT_APPLICABLE door
ontbrekende/ambigue standaardtitels, 0 FAILED, 0 SKIPPED. Geen accountinhoud in bewijs.
De 7 schrijftools blijven uitsluitend mock-bewezen. Eerder 124 offline Python-tests,
Node-log-UI en Carbon-bronreview PASS; ongewijzigde suite niet herhaald voor deze docs.

## Normale repository-installatie op RPi5

Gebruik na afzonderlijke merge/publicatie de HA-add-onwinkelrepository
`https://github.com/Deluka-BE/home-assistant-apps`, niet een lokale map.
De repository bevat `repository.yaml`; HA ontdekt de add-on via `hevy_mcp/config.yaml`.
Naam Hevy MCP, slug hevy_mcp, versie 0.1.0-alpha.1 en uitsluitend aarch64 blijven gelijk;
Supervisor bouwt uit Dockerfile/gepinde requirements.lock zonder `image`-tag.

Verwachte volledige slug `d0d7fc8a_hevy_mcp`, interne URL
`http://d0d7fc8a-hevy-mcp:8765/mcp`. Verifieer de actuele prefix in de HA UI en de echte
Supervisor-hostname; zie de onderbouwde ID/DNS-regels in README.md.
`http://local-hevy-mcp:8765/mcp` geldt alleen voor de bestaande RPi4 lokale map.
Hostpoort leeg laten. Authorization is `Bearer <eigen mcp_token>`, niet de Hevy API-key;
keys uitsluitend privé via de configuratie-interface invullen. Geen nieuwe grants/routes nodig.

RPi5 is alleen statisch aarch64-compatibel, niet fysiek getest. Geen offline ARM-
reproduceerbaarheidsbewijs; native HAOS-back-upuitsluiting is onbewezen ondanks
`backup_exclude: [hevy_logs]`. Behoud bij een latere geautoriseerde installatie/update
bestaande opties en data. Geen Pi-mutaties, merge of publicatie naar main in deze fase.
