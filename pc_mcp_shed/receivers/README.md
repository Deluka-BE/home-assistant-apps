# SSH-ontvangers voor toestelacties

De [Shed-werkstatusdienst](shed_work/shed-work.py) draait op de Shed-host. Deze versie herkent de wachtende terminal van Antigravity 1.6.3 vóór het eerste gesprek. Actieve lifecycle-markers blijven leidend. De dienst controleert ook bekende back-upprocessen en de dpkg-back-updienst.

De meegeleverde ontvangers zijn een uitbreiding voor de machines die al met PC MCP verbonden zijn. Een bestaande ontvanger zonder de nieuwe mogelijkheden geeft geen nieuwe actieknoppen. Installatie gebeurt op de ontvangende machine, dus de Pi 4-app hoeft geen algemene SSH-shell te krijgen.

Gebruik een toegewezen SSH-account en de publieke sleutel uit PC MCP. Bind de sleutel aan één beheerderseigen, vaste opdracht via OpenSSH `ForceCommand` of een `authorized_keys`-optie `restrict,command="…"`. Houd het script en de ForceCommand-configuratie buiten het schrijfrecht van het SSH-account. De app controleert de gepinde hostsleutel en zendt alleen de hieronder genoemde letterlijke opdrachten. De actieopties van de ontvanger zijn lokale opstartargumenten en komen nooit uit de SSH-opdracht.

## Windows

Plaats `PcMcpPower.ps1` in een beheerde map en gebruik een vaste Windows OpenSSH-ForceCommand die PowerShell met `-NoProfile -NonInteractive -File` start. Geef de geregistreerde toestel-ID op met `-DeviceId` en de computernaam met `-ExpectedHost`. Stel eventueel lokaal `-AllowSleep`, `-AllowHibernate` of `-AllowRestart` in. De ontvanger meldt alleen toegestane acties waarvoor hij de Windows-privilege en energiemogelijkheden bevestigt.

Op DESKTOP kan `-UseLegacyDesktopReceiver` de opdrachten `status` en `poweroff` aan de huidige vaste `C:\ProgramData\PCMCP\PcMcpDesktop.exe` doorgeven. Gebruik daarnaast `-LegacyShutdown` uitsluitend als de bestaande ForceCommand daarvoor al `--enable-shutdown` gebruikte. De bestaande ontvanger blijft de laatste controle op afsluiten uitvoeren.

## Linux

Gebruik voor een systemd-host een vaste opdracht zoals `/usr/bin/python3 /usr/local/libexec/pc_mcp_receiver.py --kind linux --device-id linux-test`. Voeg desgewenst een vast `--allow sleep`, `--allow hibernate` of `--allow restart` toe. De ontvanger vraagt respectievelijk `CanSuspend`, `CanHibernate` en `CanReboot` op bij logind. De actie is alleen beschikbaar bij een expliciet `yes` voor het effectieve SSH-account. De eigenlijke aanroep loopt via diezelfde logind-methodes met interactieve autorisatie uit. Gebruik de daarvoor bedoelde lokale logind/Polkit-rechten voor dit specifieke account.

## Shed-VM op VMware Workstation

Gebruik voor de bestaande Shed-SSH-verbinding een vaste opdracht met `--kind vm`, `--vmx /beheerd/pad/lab.vmx` en `--legacy-shed /beheerd/pad/bestaande-ontvanger`. Het VMX-pad is lokaal vastgesteld. De ontvanger delegeert `status`, `poweroff-check` en `poweroff` aan de opgegeven bestaande ontvanger met behoud van `SSH_ORIGINAL_COMMAND`. Het account moet de VM via VMware Workstation mogen beheren. Activeer `--allow pause` of `--allow resume` alleen voor deze VM. De ontvanger kijkt eerst of het geïnstalleerde `vmrun` de opdrachten kent en bereikbare VM-informatie kan lezen. Hij gebruikt `vmrun pause` en `vmrun unpause` voor het vaste VMX-pad.

## Protocol

Windows en Linux gebruiken `capabilities` en de vaste opdrachten `sleep`, `hibernate`, `restart`. De Shed-VM gebruikt `vm-capabilities`, `vm-pause`, `vm-resume` en het vaste antwoord-ID `shed-vm`.

Een capability-antwoord is JSON met `device_id`, `protocol: 1` en `actions`. Een succesvolle actie antwoordt met `device_id`, `host: "unknown"` en `outcome: "<actie>_requested"`. Dat bevestigt de aanvraag. Bij verlies van de SSH-verbinding blijft het resultaat onzeker.
