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

De slaapknop voor DESKTOP is beschikbaar via Home Assistant wanneer het bestaande toestelrecht en de Windows-ontvanger slaapstand toelaten. Wek DESKTOP handmatig. Sluimerstand, herstart, VM-pauze en VM-hervatten blijven uitgeschakeld.

Begeleide Shed-slaap vereist een lokale vrijgave op Shed en een geverifieerde, bevoegd ingerichte SSH-ontvanger. Home Assistant vraagt een expliciete bevestiging. Gebruik de bestaande Shed-knop **Starten** om de host te wekken. De app bevat geen automatische slaaproute. De alleen-lezen MCP-tool `shed_work_status` meldt de beschikbare werkstatus per bron. Als de bestaande SSH-route die opdracht niet ondersteunt, geeft de tool `not_verified` terug.


## Overgang van alpha.10

Supervisor 2026.12.4 valideert het nieuwe schema en filtert de drie vervallen opties uit `/data/options.json` vóór de start. De app leest de nog bewaarde opties via `/addons/self/info`, schrijft de interne instellingen in een privébestand en ruimt pas daarna de vervallen Supervisor-opties op. De resterende opties worden meegegeven, inclusief de verplichte LAN-prefix. Bij een mislukte opruiming volgt een nieuwe poging bij herstart. Een eerdere interne migratie of wijziging wordt daarbij behouden.

Als een vervallen optie een HA-`!secret`-verwijzing gebruikt, bevat het info-endpoint de verwijzing. Maak in dat geval vooraf een afgeschermde kopie van de effectieve alpha.10-appdata met `options.json` en `pc-mcp/devices.json`. Voer op die kopie lokaal `python migrate_alpha10.py /pad/naar/appdatakopie` uit. Het script gebruikt de opgeloste waarden en schrijft alleen `pc-mcp/settings.json` in de kopie. Neem dat privébestand mee bij een latere, geplande migratie. De uitvoer bevat geen waarden.

Het opgeslagen SSH-hostpin blijft vereist bij herstel van de oude Shed-verbinding. De bestaande transportcontroles blijven actief. Een gerapporteerde afsluitaanvraag bevestigt dat de aanvraag werd aangenomen. Alleen een volgende statuscontrole kan bevestigen dat het toestel uit staat.
