# Overdracht — Health MCP 0.1.0-alpha.1

Status **READY als lokale RPi5-releasevoorbereiding, NIET GEPUBLICEERD; RPi5 NIET
GEÏNSTALLEERD**. De eerdere RPi4 lokale proef is wel geïnstalleerd. Geen nieuwe
Pi-/DB-actie of remote mutatie in deze documentatiefase.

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

README.md geeft de door gebruiker bevestigde niet-geheime RPi5-host/defaults;
DB-gebruikersnaam en wachtwoord blijven uitsluitend privé. Gebruik later uitsluitend
bestaande read-only DB-credentials privé; MCP-token en DB-wachtwoord blijven apart.
De provider doet alleen vaste SELECTs plus de bestaande UTC-sessie-instelling;
geen schema/account/grants worden aangemaakt of veranderd.

## Pakketcontrole

Release-directory bevat git-gearchiveerd tar.gz, MANIFEST.json, SHA256SUMS en testlogs.
Manifest vermeldt exacte broncommit, branch/base, providerherkomst, toolcontracthash,
validatiestatus en size/mode/SHA256 van ieder archieflid. Het pakket bevat alleen
gecommitteerde health_mcp-bron, synthetische fixtures en docs, geen caches of secrets.
Controleer later sha256sum -c SHA256SUMS en het manifest vóór enige proefinstallatie.

## RPi4-bewijs en RPi5-vervolg

Hergebruikt bronbewijs d701ae0: 60 offline tests + Node + Carbon-bronreview PASS.
Native RPi4 ARM64 build/install geslaagd; local_health_mcp versie 0.1.0-alpha.1,
state started, HEALTH_MCP stage=http code=ready. Verse Health-contractmatch 2/2 PASS.
De ene minimale DB-read gaf na 3934 ms loopdata_read_failed, geen specifieke oorzaak.
Een eerdere SMB-staging/installatie gebeurde alleen onder eigen scope; in deze
releasevoorbereiding is geen share of Pi aangeraakt. Geen 60-testsuite herhaald.

Voor een latere RPi5-installatie is de normale GitHub HA-repository bedoeld,
geen lokale add-onmap. Repo-ID sha1(lowercase('https://github.com/Deluka-BE/home-assistant-apps'))[:8]
is d0d7fc8a; verwachte slug d0d7fc8a_health_mcp, interne URL
http://d0d7fc8a-health-mcp:8765/mcp. Controleer de actuele prefix in HA UI en de echte
Supervisor-hostname. local-health-mcp is alleen de RPi4 lokale proefvariant.
Naam Health MCP, slug health_mcp, versie 0.1.0-alpha.1, aarch64 en bronbuild zonder
image-tag blijven intact; Dockerfile/requirements.lock incl. PyMySQL==1.1.2 onveranderd.
Alleen de twee LoopData running-session leestools, geen volledige Apple Health API.

De gebruiker gaf core-mariadb als DB-host op RPi5. Same-host plaatsing vermijdt de
cross-host container-DNS-grens van RPi4, maar de generieke RPi4-fout bewijst geen
DNS-oorzaak en same-host bewijst geen correcte RPi5 DB/TLS/auth/schema/rechten.
README.md bevat de exacte privé HA UI-velden en veilige defaults: apart MCP-token,
TLS verify behouden, hostpoort leeg; geen CA/netwerk/grantwijziging of TLS-disable-advies.

RPi5 niet fysiek getest; native DB/TLS/auth/schema en HAOS-back-upuitsluiting zijn
onbewezen. Eerst eventuele aparte publicatiegoedkeuring; deze fase levert uitsluitend
lokale commit/pakket/PR-concept. Geen push, remote PR, merge, tag/release of nieuwe
RPi4/RPi5-mutatie uitgevoerd. Runtime/contracten blijven byte-identiek aan d701ae0.
