# Pironman 5 OLED tekst — testversie

Stop de originele Pironman-add-on (inclusief watchdog en automatisch starten)
voordat je deze start. Er mag maar één hardwarebesturing actief zijn.

Deze versie voegt `/api/v1.0/set-oled-text`, `clear-oled-text` en `get-oled-text`
toe op poort 34001. Gebruik voor Node-RED de hostnaam van DEZE add-on.

## Pixelbediening in 0.3.0-alpha.1

Gebruik Pironman 5 Control 0.2.0-alpha.1 voor vier aparte HA-lampen, LED 1 t/m 4.
De groepslamp blijft de hoofdschakelaar en begrenst de helderheid van alle leds.
Kies een groepseffect of groepskleur om de pixelmodus te verlaten. Na een
herstart gelden de opgeslagen groepsinstellingen.

Op de bestaande interne API leest `GET /api/v1.0/rgb-pixels` de ingestelde
kleuren, aan/uitstand en helderheid per pixel, plus de actieve modus en de
hoofdschakelaar. Met een POST op hetzelfde adres stel je het hele frame in:
`{"colors":[[255,0,0],[0,255,0],[0,0,255],[255,128,0]]}`. Een deelupdate gebruikt
de index 0 t/m 3 en een of meer velden `rgb`, `on` en `brightness` (0–255),
bijvoorbeeld `{"index":1,"rgb":[0,128,255]}`. Een eerste deelupdate na een
groepseffect schakelt alleen de gekozen pixel in.

Voorbeeld POST naar set-oled-text:
`{"lines":["Hallo!"],"duration":30}` met Content-Type application/json.

Nieuw in 0.2.0: voeg `font_size` (8/12/16/24), `icon` en `animation` toe.
Bijvoorbeeld `{"icon":"heart","animation":"pulse","duration":30}`.
De animaties wisselen ongeveer één keer per seconde van beeld.
Zie [VISUALS.md in de bronrepository](https://github.com/Deluka-BE/pironman5-oled-text/blob/main/VISUALS.md) voor alle opties en voorbeelden.

Zie [LEESMIJ.md in de bronrepository](https://github.com/Deluka-BE/pironman5-oled-text/blob/main/LEESMIJ.md) voor installatie, instellingenovername,
Node-RED, testresultaten en terugschakelen. Tien lokale softwaretests geslaagd; een eerste gebruiker heeft tekstweergave
en terugkeer naar het standaardscherm op een Pi bevestigd. Verdere hardwaretests blijven nodig.

## RGB-effecten

Kies **Ember**, **Aurora**, **Scanner** of **Temperature Ember** via de groepslamp
of **RGB effect**. **RGB effect speed** bepaalt het tempo (0 is langzaam,
100 snel) en de groepshelderheid bepaalt de intensiteit. De effecten gebruiken
eigen kleuren. Kies **solid** om de ingestelde groepskleur te gebruiken.
Een losse led bedienen onderbreekt het effect tijdelijk. Kies het effect opnieuw
om het te hervatten. Het laatst gekozen groepseffect blijft na een herstart bewaard.

- **Ember** geeft elke led een eigen trage rood-oranje-gouden gloed.
- **Aurora** laat blauw, groen en violet vloeiend langs de vier leds schuiven.
- **Scanner** laat een rood lichtpunt heen en weer lopen met een uitdovende staart.
- **Temperature Ember** loopt op van gedimd rood bij 40 °C tot helder goudrood
  bij 80 °C. Bij ontbrekende of ongeldige metingen fadet het naar het gedimde
  profiel. Het effect leest alleen de CPU-temperatuur en wijzigt de fanregeling niet.
