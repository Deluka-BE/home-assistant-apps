# Installatie en eerste inrichting

Gebruik vóór de configuratie een **vertrouwde HTTPS-URL van Home Assistant**.
Open Home Assistant als beheerder op een `https://`-adres waarvan je browser
het certificaat zonder waarschuwing accepteert. De wizard vereist ook
Supervisor 2026.10.4 of hoger.

1. Voeg indien nodig [Deluka’s Home Assistant Apps](https://github.com/Deluka-BE/home-assistant-apps)
   toe bij **Instellingen → Apps → Appwinkel → Repositories**. Installeer
   **YouTube MCP**, laat de hostpoort leeg en start de app.
2. Kies **Webinterface openen** vanuit die HTTPS-sessie en doorloop de wizard.
   De app maakt nieuwe lokale sleutels aan in de eigen afgeschermde `/data`-opslag.
3. Schakel in Google Cloud de **YouTube Data API v3** in en gebruik een OAuth-client
   van het type **TVs and Limited Input devices**. Voeg de accounts toe als
   testgebruikers als het Google-project in testmodus staat. Vul het client-ID
   en geheim alleen in op de wizardpagina. Zie [Google Device Authorization Flow](https://developers.google.com/identity/protocols/oauth2/limited-input-device).
4. Koppel het gewenste YouTube-kanaal als TARGET en controleer de getoonde
   kanaalnaam. De eigenaar geeft zelf Google-toestemming. TARGET gebruikt
   `youtube`, een optioneel SOURCE-kanaal gebruikt `youtube.readonly`.
5. Open **MCPHub koppelen**. Kopieer de getoonde interne server-URL naar de
   MCPHub-instance op dezelfde HAOS-host. Kies Streamable HTTP en voeg de
   gegenereerde sleutel toe aan de afgeschermde `Authorization: Bearer`-header.
   Controleer `health_check`, de 16 tools en één leesproef op TARGET. Privéplaylists
   schrijven staat standaard uit en vereist een aparte keuze voor deze connector.

### Formulier geweigerd via HTTP

Via `http://` kan het Ingress-paneel zichtbaar zijn terwijl een formulieractie
zoals **Google-project opslaan** een **403 (Aanvraag geweigerd)** geeft. Open
Home Assistant opnieuw via de vertrouwde HTTPS-URL, meld je zo nodig opnieuw
aan als beheerder en kies daar **Webinterface openen**. Herhaal de formulieractie
in die sessie. Een herinstallatie is daarvoor niet nodig.

## Een aparte installatie per HAOS-host

Een catalogusinstallatie krijgt een eigen app-ID en eigen `/data`. Neem geen
accountopslag, sleutels of Pi 4-configuratie over. De interne hostnaam bevat een
repositoryprefix en verschilt van de lokale testinstallatie. Gebruik de URL uit
het beheerpanel. Gebruik aparte MCPHub-connectors met elk hun eigen sleutel.
De twee apps hebben eigen lokale budgettellers. Als ze hetzelfde Google
Cloud-project gebruiken, blijven de Google-quota van dat project gedeeld.

Een schone installatie heeft geen handgemaakte bestanden in `/ssl` nodig.
Kopieer ook geen oude YouTube MCP-sleutel- of secretsbestanden naar `/ssl`.
De app herkent zulke bestanden als aanwijzing voor een bestaande installatie.

## Toegang en opslag

De beheerinterface staat achter Home Assistant Ingress en vereist een
beheerder. Het interne MCP-verkeer gebruikt Bearer-authenticatie en heeft
standaard geen hostpoort. De app gebruikt de standaard Supervisor-rol om de
eigen appgegevens en de Supervisor-versie op te vragen. De account- en private
staatstores vallen buiten de standaard app-back-up. Een nieuwe installatie of
standaard back-up levert daarom geen bestaande Google-koppelingen op.
