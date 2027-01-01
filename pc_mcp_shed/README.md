# PC MCP

Open **PC MCP** via de Home Assistant-zijbalk of via **Webinterface openen** bij de app.

## Eerste installatie

1. Open **Instellingen**. De app genereert een willekeurig hubgeheim en bewaart het in de privé-appdata. De Streamable HTTP-URL en het transporttype zijn selecteerbaar. Kies **Hubgeheim tonen** om de bearer afzonderlijk te kunnen kopiëren.
2. Gebruik de interne URL voor MCPHub op dezelfde HA-host. De DNS-naam komt van Supervisor. Voor MCPHub op een andere host toont de app het IPv4-adres van de primaire private LAN-route. Schakel LAN-toegang bewust in en herstart de app om de LAN-URL te activeren. Deze HTTP-verbinding accepteert uitsluitend gebruikers van hetzelfde subnet met het hubgeheim. Gebruik haar op een vertrouwd LAN.
3. Kies **Registreren bij MCPHub** om de app via de API van MCPHub 1.4.1 toe te voegen. Geef de basis-URL en een beheerlogin op. Bij dezelfde HA-host mag HTTP met de interne DNS-naam van de MCPHub-app. Gebruik voor een andere host een HTTPS-URL met een vertrouwd certificaat. De app bewaart de beheerlogin en sessie niet, controleert bestaande servernamen en URL’s, en maakt uitsluitend de opgegeven nieuwe server aan.
4. Je kunt ook zelf in MCPHub een **Streamable HTTP**-server aanmaken met de selecteerbare URL en `Authorization: Bearer …`. Kies daarna **Handmatige koppeling vastleggen** in de app.
5. Herstart alleen de PC MCP-app. Gebruik **Verbinding controleren** met een MCPHub-toegangssleutel die de betreffende server mag aanroepen. De app stuurt via MCPHub een alleen-lezen statusaanroep naar deze installatie en controleert of die vanuit de huidige appstart antwoordt. Deze actie leest geen toestel uit. De toegangssleutel wordt alleen voor de aanvraag gebruikt.
6. Na de succesvolle controle blijft **MCPHub-diagnose** beschikbaar. De installatiestatus staat in de privé-appdata. Een latere fout leidt tot diagnose en behoud van die status.

Bij updates blijven opgeslagen bearers, SSH-sleutels en toestelrechten behouden. Een bestaande alpha.11-installatie krijgt de gegevens voor handmatige koppeling en geen registratieknop. Laat het veld voor een nieuw hubgeheim leeg om de huidige waarde te behouden. Als je een waarde vervangt, voer die ook in MCPHub door.

## Toestellen

Bij een Windows- of Linux-OpenSSH-verbinding staat de publieke SSH-clientsleutel in het toevoeg- en bewerkscherm. Nieuwe toestellen starten met poweracties uit. De bestaande DESKTOP-route kan afsluiten als het toestel en de Windows-ontvanger dit toestaan. De Shed-host gebruikt zijn bestaande regels voor afsluiten en Wake-on-LAN.

DESKTOP-slaap is beschikbaar via Home Assistant en via een expliciete MCP-aanroep van `pc_device_power` met `action="sleep"` wanneer het bestaande toestelrecht en de Windows-ontvanger slaapstand toelaten. Wek DESKTOP handmatig. Herstart, sluimerstand, VM-pauze en VM-hervatten vereisen het afzonderlijke bestaande toestelrecht en bevestiging door de ontvanger.

Shed controleert werkstatus, lokale sessies en slaapinhibitors opnieuw op de host. Na een eenmalige lokale autorisatie kan de geauthenticeerde Pi 4-statusroute één expliciete slaapaanvraag uitvoeren. De bestaande begeleide route blijft beschikbaar voor ontvangers zonder de nieuwe route. Gebruik **Starten** of `pc_device_power(device_id="shed", action="start")` voor de bestaande Shed-Wake-on-LAN-route.

Zet **Slaapstand via PC MCP toestaan** aan onder **Shed → Toestemmingen** om de app toestemming te geven voor een expliciete Shed-slaapaanvraag. Deze instelling staat standaard uit. De bestaande Shed-ontvanger moet de slaapcontrole bevestigen en alle werkbronnen, inclusief back-ups, moeten rust melden.

#### Shed zonder MAO

Gebruik de uitfasering alleen nadat MAO op Shed buiten gebruik is gesteld en de bestaande werkpublisher, slaapontvanger en PC MCP-app deze status ondersteunen. De lokale beheerder kan dan op Shed het bestand `/etc/pc-mcp-shed-mao-retired` plaatsen met exact `retired` en een afsluitende newline. Het moet een regulier bestand van root zijn, leesbaar voor de werkpublisher en alleen schrijfbaar door root. Verwijder het bestand om de oorspronkelijke controle te herstellen.

Met dit bestand blijft de normale MAO-controle gelden als Relay weer draait. Een onbereikbare Relay met open of onleesbare taken blijft blokkeren. Bij bevestigde uitfasering verschijnt MAO als `retired`. In deze modus is ook T3 een verplichte werkbron. De publisher leest uitsluitend statusvelden uit de lokale database die het draaiende T3-proces van dezelfde gebruiker daadwerkelijk open heeft. Het proces moet zijn gestart uit de beheerde installatie onder `~/.t3/runtime/versions/<versie>/t3`. Een compatibele update kan een andere versiemap gebruiken. Bij een ontbrekende server, een onbetrouwbaar installatiepad of een onbekend of achterlopend databaseschema blijft T3 `unknown`. De controles op Codex, Gemini, Antigravity, back-ups, sessies en systeeminhibitors blijven gelden. Automatische slaap blijft in deze modus geblokkeerd.

### MCP-tools

| Tool | Gebruik |
| --- | --- |
| `pc_devices` | Lijst met geregistreerde toestellen. |
| `pc_device_status` | Status van één toestel. |
| `pc_device_power` | Eén expliciete toestelactie. Met `check_only: true` doorloopt de app de machtigingscontroles zonder uitvoering. |
| `pc_device_work_status` | Werkstatus van Shed, ook via de gekoppelde Shed-VM. Andere toestellen melden `not_supported`. |

`pc_mcp_link_status` blijft de alleen-lezen verbindingsdiagnose voor de MCPHub-koppeling.

Vervang `shed_status` door `pc_device_status("shed")`, `shed_start` en `shed_shutdown` door `pc_device_power("shed", "start")` en `pc_device_power("shed", "shutdown")`. Gebruik `pc_device_power("desktop", "shutdown")` voor de oude `pc_device_shutdown` en `pc_device_work_status("shed")` voor `shed_work_status`. Controleer een specifieke actie met `pc_device_power(device_id, action, check_only=true)` in plaats van `pc_device_capabilities` of `shed_guided_sleep_status`. `guided_blockers` in het werkrapport blijft de diagnose van de oude eenmalige proefvrijgave.

Het powerresultaat geeft het toestel, de actie, `outcome` en `reason`. `ready` betekent dat een controle is geslaagd. `executed` betekent dat de gewenste toestand is geverifieerd. `requested` betekent dat de opdracht is verstuurd en de eindtoestand nog onbevestigd is. `refused` en `not_supported` onderscheiden een weigering van een onbeschikbare actie. Bij een onzekere uitkomst verifieer je eerst de toestelstatus.

Voor oudere Windows-afsluitontvangers betekent `legacy_shutdown_checked_on_request` dat het lokale toestelrecht en de vaste ontvanger zijn gecontroleerd. De oudere ontvanger controleert zijn eigen afsluittoestemming tijdens de aanvraag. De meegeleverde nieuwe ontvanger biedt daarvoor ook een afzonderlijke alleen-lezen controle.

### Automatische Shed-slaap

Deze functie staat standaard uit. De productie-app behoudt zijn bestaande rechten. Voor automatische slaap zijn toegang tot de Home Assistant Core-API en lokale toestemming op Shed vereist. Laat `shed_automatic_sleep` op `false` totdat Flip de functie expliciet inschakelt. De aanwezigheid wordt dan gelezen van de bestaande `person.*`-entiteit die via `shed_presence_entity` is ingesteld. De [labontvanger](receivers/shed_lab/README.md) beschrijft de afzonderlijke toestemming op Shed.

De app vraagt alleen slaap aan bij een bevestigde `not_home`-melding die maximaal vijf minuten oud is, een actuele ruststatus voor alle werkbronnen en een bevoegde ontvanger. Die ontvanger controleert de werkbronnen opnieuw. Na een slaapaanvraag wacht de app op een verse `home`-melding voordat ze opnieuw een automatische aanvraag kan doen. Zet `shed_automatic_sleep: false` om te stoppen. De app plant geen automatische actie voor DESKTOP.

Na een manuele Shed-Wake-on-LAN-aanvraag wacht de app standaard 30 minuten. Stel met `shed_wake_hold_minutes` een waarde van 1 tot 1440 minuten in. De wachttijd blijft bewaard bij een appherstart. Daarna leest de app aanwezigheid, back-ups en werkstatus opnieuw.


## Overgang van alpha.10

Supervisor 2026.12.4 valideert het nieuwe schema en filtert de drie vervallen opties uit `/data/options.json` vóór de start. De app leest de nog bewaarde opties via `/addons/self/info`, schrijft de interne instellingen in een privébestand en ruimt pas daarna de vervallen Supervisor-opties op. De resterende opties worden meegegeven, inclusief de verplichte LAN-prefix. Bij een mislukte opruiming volgt een nieuwe poging bij herstart. Een eerdere interne migratie of wijziging wordt daarbij behouden.

Als een vervallen optie een HA-`!secret`-verwijzing gebruikt, bevat het info-endpoint de verwijzing. Maak in dat geval vooraf een afgeschermde kopie van de effectieve alpha.10-appdata met `options.json` en `pc-mcp/devices.json`. Voer op die kopie lokaal `python migrate_alpha10.py /pad/naar/appdatakopie` uit. Het script gebruikt de opgeloste waarden en schrijft alleen `pc-mcp/settings.json` in de kopie. Neem dat privébestand mee bij een latere, geplande migratie. De uitvoer bevat geen waarden.

Het opgeslagen SSH-hostpin blijft vereist bij herstel van de oude Shed-verbinding. De bestaande transportcontroles blijven actief. Een gerapporteerde afsluitaanvraag bevestigt dat de aanvraag werd aangenomen. Alleen een volgende statuscontrole kan bevestigen dat het toestel uit staat.
