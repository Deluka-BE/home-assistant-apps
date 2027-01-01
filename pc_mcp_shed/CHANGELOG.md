# Changelog

## 0.1.11
- Ondersteun expliciete uitfasering van MAO op Shed. Werkstatus toont dan `retired` voor MAO en vereist een actuele status van het draaiende T3-proces.
- Blokkeer handmatige slaap bij actief, onbekend of verouderd werk. Compatibele T3-updates kunnen hun eigen versiemap gebruiken.
- Automatische slaap blijft uit in de uitfaseringsmodus.

## 0.1.10
- Voeg de afzonderlijke toestemming **Slaapstand** toe onder **Shed → Toestemmingen**. De keuze blijft na een herstart bewaard en staat standaard uit.
- Vereis voor Shed-slaap zowel de opgeslagen toestemming als bevestiging van de vaste ontvanger. Actief werk, back-ups en onbetrouwbare werkstatus blokkeren slaap.
- Automatische slaap blijft standaard uit.

## 0.1.9
- Gebruik uniforme MCP-tools voor toestellen, werkstatus en poweracties. Controleer acties met `pc_device_power` en `check_only: true`, zonder de actie uit te voeren.
- Controleer de werkstatus bij Shed-slaap, Shed-afsluiten en acties op de Shed-VM. De Shed-statusdienst herkent een wachtende Antigravity 1.6.3-CLI. Actieve taken en back-ups blokkeren slaap.
- Behoud de bestaande toestelrechten, de MCPHub-koppeling en de geauthenticeerde Shed-Wake-on-LAN-route.
- Automatische Shed-slaap staat standaard uit. De productie-app behoudt zijn bestaande rechten. Aanwezigheidsdetectie vereist afzonderlijke toestemming voor de Home Assistant Core-API.

## 0.1.8
- Add read-only Shed work status for MAO, Codex, Gemini, Antigravity and backups. Report unknown and stale sources separately from active work.
- Add guided Shed sleep in Home Assistant when the existing receiver authorizes it. Keep the existing Shed Wake-on-LAN action for manual recovery.
- Offer manual DESKTOP sleep in Home Assistant when the saved device permission and the Windows receiver both allow it. Wake DESKTOP manually. Automatic sleep stays disabled.

## 0.1.7
- Add device management in Home Assistant and read-only PC and VM status through MCPHub.
- Add MCPHub connection diagnostics and migrate existing Shed and hub settings to private app storage.
- Keep sleep, hibernate, restart, VM pause and resume disabled in the production build.

## 0.1.6
- Recognize an optional backup-first shutdown handler without claiming the host is off while its backup is queued.

## 0.1.5
- Configure host, SSH account and wake parameters at install time instead of using test site values.
- Keep wake and shutdown disabled until explicitly enabled.
- Add an installable ARM64 package with isolated regression tests.
