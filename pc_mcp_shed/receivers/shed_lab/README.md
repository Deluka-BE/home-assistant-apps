# Shed-ontvanger voor het Pi 4-lab

Installeer op Shed met `sudo bash install-lab-sleep.sh`. De installer bewaart de vorige ontvanger en wrapper onder `/var/backups`. Hij hergebruikt de bestaande systemd-dienst, SSH-route en Polkit-regel. Beide nieuwe modi staan uit na installatie.

Geef de bestaande Pi 4-statusroute eenmalig toestemming voor manuele slaap met `sudo bash install-lab-sleep.sh manual on`. Trek die toestemming in met `sudo bash install-lab-sleep.sh manual off`. De bestaande `status`-sleutel kan die route gebruiken. Heeft de labapp een `readonly`-sleutel, autoriseer dan alleen die ene sleutel met `sudo bash install-lab-sleep.sh authorize-key SHA256:…`. Bronadres, vervaldatum en de overige beperkingen blijven behouden.

Zet uitsluitend na de afwezigheidssimulaties en een afgesproken live proef de automatische ontvanger aan met `sudo bash install-lab-sleep.sh automatic on`. Zet daarna op de Pi 4 de appoptie `shed_automatic_sleep` op `true` en geef de `person.*`-entiteit van Flip op. Gebruik `automatic off` op Shed om de automatische route direct te sluiten. De appoptie kan ook afzonderlijk op `false`.

De automatische opdracht is uitsluitend voor de vertrouwde Pi 4-app. Die leest de aanwezigheid via de lokale Home Assistant-API. Shed controleert de SSH-herkomst, de lokale toestemming en de actuele werkbronnen vlak vóór het slaapverzoek. De Pi 5 gebruikt zijn bestaande afzonderlijke route.
