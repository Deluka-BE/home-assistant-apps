# Overdracht — Hevy MCP alpha.1

Dit pakket is voorbereid voor onafhankelijke Carbon-review; er is geen Pi-installatie,
publish, merge of MCPHub-configwijziging uitgevoerd.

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

## Latere RPi4-proef (afzonderlijk autoriseren)

Eerst onafhankelijke review en buildtoegang/ARM-dependencies afhandelen. De laatst toegestane
read-only `lex-ha-lab info hevy_mcp` eindigde met `Expected a locally built add-on`;
installatiestatus is dus niet vastgesteld. De bestaande rpi4-test connector biedt alleen
CalDav-tools. Maak geen nieuwe SSH/security/grants. Geen Pi5 of productie wijzigen.

De beheerroute blijft het bestaande lex-ha-lab, met add-onmap hevy_mcp. Deploy/start,
artifacttransport en live Hevy reads/writes vereisen hun eigen expliciete scope.
Bewaar bij een latere update bestaande opties en data. Lees of kopieer geen keys naar chat/logs.
MCPHub-voorstel staat in RELEASE_ACCEPTANCE.md; geen bestaande connector aangepast.
