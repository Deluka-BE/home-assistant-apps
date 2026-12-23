# Testplan voor PC MCP

De Python-suite controleert verse installatie en migratie van alpha.11, private opslag, lokale en LAN-URL’s, Ingress, dubbele registratie, onjuiste authenticatie, netwerkfouten en het sluiten van de registratieflow na herstart en succesvolle hubstatus. De regressiesuite simuleert alle opdrachten aan toestellen.

De integratieproef gebruikt MCPHub 1.4.1 met een lege testconfiguratie en een lokale alpha.12-endpoint. Registreer de server via de beheer-API, probeer een tweede naam voor dezelfde URL, herstart de alpha.12-testapp en voer met een geldige MCP-toegangssleutel uitsluitend de statusopdracht `pc_mcp_link_status` uit via MCPHub. Controleer dat een onjuiste MCP-sleutel wordt geweigerd, dat de nieuwe appstart klopt en dat de registratieoptie na de geslaagde aanroep wegblijft.

Een live Pi 4-proef vereist een bevoegde MCPHub-gebruiker, de aangemelde Home Assistant-beheersessie en een testvenster voor een appherstart. Gebruik voor bestaande toestellen uitsluitend **Test status**.

## Toestelacties

De regressiesuite controleert dat de productiebuild alleen de begeleide slaaproute voor Shed en de toegestane slaapstand voor DESKTOP via Home Assistant aanbiedt. Afzonderlijke gesimuleerde tests oefenen de routes en toestemmingen. Voer op een Pi 4 de gerichte tests uit met de Python-runtime van de bestaande labapp in een geïsoleerde container met netwerk uit:

```sh
python -m unittest discover -s tests -p test_device_actions.py -v
```

De tests gebruiken vervangers voor SSH, logind en vmrun. Zij controleren oude registerdata, standaardrechten, de Ingress-knoppen, een gewijzigde toestemming tijdens de probe, de ontvangers die een opdracht weigeren en het uitblijven van een retry. Er is geen wijziging aan bestaande forced commands nodig om deze proef uit te voeren.
