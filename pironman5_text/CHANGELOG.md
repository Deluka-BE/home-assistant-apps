# 0.3.0-alpha.2

- Vier lokale RGB-effecten met de bestaande snelheid en groepshelderheid.
- Temperature Ember kleurt warmer bij hogere CPU-temperatuur en dimt bij een ontbrekende meting.

# 0.3.0-alpha.1

- Vier WS2812-leds afzonderlijk bedienen met Pironman 5 Control 0.2.0-alpha.1.
- De interne RGB-API ondersteunt een volledig frame en deelupdates met teruggelezen status.
- De groepslamp blijft de hoofdschakelaar en regelt de globale helderheid. Een groepskleur, groepseffect of herstart beëindigt de tijdelijke pixelmodus.
- OLED, ventilator en powerbutton doorliepen de softwaretests. Fysieke SPI en ledvolgorde zijn niet geverifieerd.

# 0.2.0 — 2026-09-12

- font_size 8, 12, 16 of 24; maximaal 4, 3, 2 of 1 tekstregel.
- Negen zelfgetekende pictogrammen, naast tekst of zelfstandig.
- Animaties none, blink, pulse en spin (fan/spinner), circa 1 beeld per seconde.
- Bestaande API-berichten zonder extra opties blijven werken.
- Duidelijke HTTP 400-fouten voor ongeldige opties; actieve inhoud blijft behouden.
- 18 lokale tests met Pillow en het originele OLED-lettertype; hardwaretest nog nodig.

# 0.1.1

Herstelt hassio_api: true en hassio_role: manager, zoals de originele
SunFounder-add-on. De bestaande statusbibliotheek gebruikt de Supervisor-API
voor network/info. Zonder deze toegang mislukte JSON-verwerking en daarna
het tekenen van het standaardscherm. Hardwarebevestiging na update is nog nodig.

# 0.1.0

Eerste testversie met tijdelijke en blijvende OLED-tekst via HTTP.
