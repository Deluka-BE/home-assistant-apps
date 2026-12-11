# Overdracht — Health MCP 0.1.0-alpha.1

Status **READY voor onafhankelijke review**, uitsluitend lokale bron/tests/commit/pakket.
**NIET GEÏNSTALLEERD / NIET GEPUBLICEERD**. Geen live DB-verbinding of DB-mutatie.

## Bron en scope

Branch/worktree health-mcp-standalone-alpha1 begint op
b92467ad2a5a418da5afd86ac27221ed0516aaf0 (tree gelijk aan catalogus-main528f17c5).
Alle nieuwe bestanden staan uitsluitend onder health_mcp/. Bestaande gateway en
andere add-ons/worktrees/userchanges blijven intact.

De twee LoopData-bronbestanden zijn ongewijzigd uit gateway184aeb5 gekopieerd; alleen
hun pakketlocatie is health_mcp.providers.loopdata. UPSTREAM.json bevat originele
blob-SHA’s en testadaptatie. De twee exacte MCP-namen blijven behouden. Geen andere
provider of nieuwe analyzer opgenomen. Transport/Ingress/bootstrap volgt het bestaande
Hevy MCP alpha.1 patroon; alleen Health-identiteit en LoopData-config zijn nieuw.

README.md noemt alle DB-veldnamen zonder echte waarden. Gebruik later uitsluitend
bestaande read-only DB-credentials privé; MCP-token en DB-wachtwoord blijven apart.
De provider doet alleen vaste SELECTs plus de bestaande UTC-sessie-instelling;
geen schema/account/grants worden aangemaakt of veranderd.

## Pakketcontrole

Release-directory bevat git-gearchiveerd tar.gz, MANIFEST.json, SHA256SUMS en testlogs.
Manifest vermeldt exacte broncommit, branch/base, providerherkomst, toolcontracthash,
validatiestatus en size/mode/SHA256 van ieder archieflid. Het pakket bevat alleen
gecommitteerde health_mcp-bron, synthetische fixtures en docs, geen caches of secrets.
Controleer later sha256sum -c SHA256SUMS en het manifest vóór enige proefinstallatie.

## Latere uitvoering — nog niet verricht

Voor een afzonderlijk geautoriseerde RPi4-proef kan dit pakket later via de bestaande
RPi4 SMB-stagingroute in een nieuwe health_mcp-map worden geplaatst, na share/hash/
doelmapcontrole en met volledige byte-readback. In deze taak is geen SMB-map geopend
of aangemaakt en geen toestemming gevraagd; geen installatie of routewijziging gedaan.

Toekomstige lokale proef-URL (NIET GEÏNSTALLEERD): http://local-health-mcp:8765/mcp.
Toekomstige GitHub-repository-URL (NIET GEPUBLICEERD/GEÏNSTALLEERD):
http://d0d7fc8a-health-mcp:8765/mcp; actuele HA UI slug-prefix controleren.
Authorization is Bearer <eigen mcp_token>, geen DB-wachtwoord; hostpoort leeg laten.

Eerst onafhankelijke bronreview; later onder aparte scope native DB-login/SELECT/TLS,
aarch64 build, Supervisor-network/readiness, admin Ingress en native backupuitsluiting
bewijzen. Een lokale test-PASS of code=ready bewijst geen live databasebereikbaarheid.
Er is geen offline ARM-buildbewijs. Geen push/PR/merge of Pi4/Pi5-mutatie uitgevoerd.
