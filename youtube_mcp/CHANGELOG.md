# Changelog

## 0.2.2

- Herhaalt tijdelijk lege playlist-readbacks binnen een vaste limiet na aanmaak.
- Hervat een onderbroken opdracht alleen via het geregistreerde playlist-ID
  na controle van eigenaar, privéstatus, titel en inhoud.
- Bewaart het bewijs van verzending of waarneming zodat herhalen geen tweede
  exemplaar van de video toevoegt.

## 0.2.1

- Eerste bronrelease van YouTube MCP voor deze Home Assistant-appcatalogus.
- Eigen appcode en documentatie in `youtube_mcp/` onder de MIT-licentie.
- Lokale eerste inrichting via Home Assistant Ingress met eigen app-sleutels,
  Google-accountkoppeling en een aparte MCPHub-sleutel.
- FigCraft-beheerinterface met Overzicht, Geavanceerd en de inrichtingswizard.
- De teruglink op het scherm met de MCPHub-sleutel opent de MCPHub-instellingen
  opnieuw binnen hetzelfde Ingress-pad en verplaatst de toetsenbordfocus.
- Behoudt 16 tools en gescheiden lees- en beheerrollen. Privéplaylists schrijven
  staat bij eerste inrichting uit.
