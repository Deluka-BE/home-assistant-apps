# CalDav MCP — lokale kandidaat en native acceptatie

Datum: 11 december 2026. Project: `home-assistant-apps`.

## Bron en doel

De lokale kandidaat staat op branch `caldav-own-logging` in
`/home/philip/ai-machine/caldav-task-c29056d1-9`, gebaseerd op
`60f8def57ee3c84db5ee92c6ddfdb3a64d214ec0` (alpha.3).
De kandidaatversie is `0.1.0-alpha.4`. Het pakketmanifest legt na onafhankelijke
review de exacte lokale commit en archiefchecksum vast. Gebruik bij een latere
uitrol uitsluitend de commit uit dat manifest;
geen bewegende branch of een eerder klaargezet alpha.3-archief.

Doel van een later afzonderlijk goedgekeurde uitrol: de bestaande RPi4
HAOS-test-add-on met slug `caldav_mcp`, uitsluitend `aarch64`, via de bestaande
beheerroute. De RPi4-test-MCPHub gebruikt de bestaande `rpi4-test`-verbinding;
dit is niet `MCPHub Production`. Behoud accountopties, token, interne poort,
netwerkconfiguratie en de bestaande add-onidentiteit.

## Wijziging en lokaal bewijs

Een afsprakenlijst met een floating tijd kan bij een strikte MCP-client volledig
worden geweigerd: een offsetvrije kloktijd past niet in JSON Schema `date-time`
of `date`. De kandidaat beschrijft deze derde tijdsvorm expliciet in het
uitvoerschema. De opgeslagen afspraken en geretourneerde tijden worden niet
omgezet; floating blijft een kloktijd zonder toegewezen tijdzone.

De regressietest valideert de werkelijke SDK-schema's van afsprakenlijst,
afspraak ophalen, aanmaken en wijzigen met expliciete date-time-formaatcontrole.
De oorspronkelijke fout is vóór de fix gereproduceerd. Lokale bewijsvoering
omvat 214 geslaagde netwerkgeblokkeerde Python-tests, de geslaagde Node-log-UI-test
en een schone `git diff --check`; de definitieve validatie hoort bij de laatste
kandidaatcommit. Deze tests bewijzen geen native Pi-build of HAOS-back-upgedrag.

De huidige alpha.3-installatie is gestart volgens read-only `info`/`logs`.
De gebruiker heeft de logpagina visueel gecontroleerd. De private logdatabase,
retentie in de echte container, persistentie na herstart en daadwerkelijke
uitsluiting uit HAOS-back-ups zijn nog niet native bewezen.
De bestaande `info`/`logs`-wrapper en MCP-tools bieden geen toegang tot de
private database of een HA-ingresssessie. `/api/logs` vereist de echte
Supervisor-ingressroute en voert bij lezen de normale retentiepurge uit.
Zolang geen bestaande toegestane agent-observatie beschikbaar is, voert de
gebruiker de controles in de HA UI uit en rapporteert wat zichtbaar is.

## Afgebakende latere uitvoering

Dit document is een reviewbaar voorstel, geen uitroltoestemming. Vraag pas na
lokale afronding toestemming voor de concrete muterende stappen hieronder.

### Uitrol via de bestaande wrapper

1. Leg met de bestaande read-only route de actuele add-onversie, status en
   herstelbron vast zonder opties, tokens of kalenderinhoud in het rapport.
   Controleer dat een passende bestaande back-up/herstelvoorziening bestaat;
   maak of overschrijf geen back-up zonder toestemming.
2. Werk uitsluitend de bestaande test-add-on bij naar de goedgekeurde exacte
   kandidaatcommit en bouw/start via de bestaande route. Deze stap omvat een
   tijdelijke onderbreking en vereist expliciete toestemming voor update en
   herstart. Voeg geen tweede add-on, hostpoort of verbinding toe.

### Read-only MCP-controle en HA UI-acceptatie

1. Controleer de gerapporteerde versie en de zeven aangeboden tools. Voer
   uitsluitend leesacties uit: kalenderlijst, de eerder falende periode
   `2026-12-11T00:00:00+01:00` tot `2026-12-12T00:00:00+01:00`, en één afspraak
   ophalen met een ID uit een succesvolle lijst. De lijst mag geen
   uitvoerschemafout meer geven. Behoud floating kloktijden en registreer alleen
   aantallen, foutcategorieën en slagen/falen in de overdracht.
2. Laat de gebruiker via de logpagina controleren dat nieuwe leesacties eigen logregels geven,
   zonder kalendernamen, inhoud, IDs of credentials. Native retentie en
   bestandsrechten kunnen alleen via beschikbare, reeds toegestane read-only
   observatie worden bewezen; verander hiervoor geen hostklok of rechten.
3. Alleen indien afzonderlijk inbegrepen in de toestemming: wissel tijdelijk
   het opnameniveau naar DEBUG en ERROR en terug naar het oorspronkelijke niveau,
   wis uitsluitend eigen CalDav-logregels na bevestiging (onomkeerbaar) en
   herstart uitsluitend deze test-add-on. Controleer dat gewiste regels weg
   blijven na automatisch en handmatig vernieuwen, nieuwe regels verschijnen
   na een volgende read-only call, kalenderlezen werkt en het startniveau
   weer uit de bestaande add-onoptie komt. Zonder die toestemming blijft deze
   native acceptatiestap open; de offline equivalenten zijn wel geslaagd.
4. Controleer bij een bestaande normale back-up, indien read-only inspectie
   beschikbaar en toegestaan is, dat `caldav_logs` ontbreekt. Schrijf geen
   inspectiekopie met credentials naar een gedeelde map. Claim geen native
   back-upuitsluiting op basis van uitsluitend `backup_exclude` in YAML.

Ontbrekende browser- of ingressobservatie geeft geen toestemming om een nieuwe
browserverbinding, sessie of grant in te richten. Laat de gebruiker in dat geval
de HA UI-stappen uitvoeren via diens bestaande toegang.

## Risico en terugval

De schema-aanvulling verandert het gepubliceerde tool-uitvoerschema; een client
die schema's bewaart moet mogelijk de bestaande toolinventaris opnieuw ophalen.
Een native build kan mislukken door ontbrekende basisimage/wheels. Downloads of
installatie van nieuwe afhankelijkheden zijn niet binnen de lokale opdracht
goedgekeurd. De update/herstart onderbreekt de bestaande testdienst kort.

Bij mislukte start of kalenderregressie: stop de acceptatie, behoud het bewijs
zonder secrets en rapporteer. Een terugval is een aparte goed te keuren
bronupdate/build/herstart naar de vóór de uitrol vastgelegde bron; voor de nu
bekende alpha.3-kandidaat is dat `60f8def57ee3c84db5ee92c6ddfdb3a64d214ec0`.
Een bronarchief is geen back-up van accountopties, data of een container.
Behoud de bestaande data en configuratie; verwijder niets en reset geen opties.
Terugval naar alpha.3 herintroduceert de floating uitvoerschemafout.

Remote publicatie, push, merge, MCPHub-wijzigingen, kalenderwrites en wijzigingen
aan toegangsrechten, beveiliging of Windows vallen buiten dit voorstel.
