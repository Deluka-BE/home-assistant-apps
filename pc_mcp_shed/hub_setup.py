"""One-time MCPHub registration and a read-only post-restart verification."""

import asyncio
import ipaddress
import json
import re
import secrets
import socket
from urllib.parse import quote, urlsplit

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from connection import MCP_PATH, MCP_TRANSPORT
from settings import HA_INTERNAL

BOOT_ID = secrets.token_hex(16)
TOOL = "pc_mcp_link_status"
HUB_DNS = re.compile(r"(?:local|[0-9a-f]{8})-mcphub(?:\.local\.hass\.io)?")
SERVER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}")


class SetupError(ValueError):
    def __init__(self, message, *, rejected=False):
        super().__init__(message)
        self.rejected = rejected


def hub_url(value):
    """Allow verified TLS, or plain HTTP to the named HA-internal MCPHub app."""
    value = value.strip()
    if not value.isascii() or any(ord(char) <= 32 or ord(char) >= 127 for char in value):
        raise SetupError("Geef een geldige basis-URL van MCPHub op.")
    try:
        url = urlsplit(value)
        port = url.port
        host = url.hostname
    except ValueError as err:
        raise SetupError("Geef een geldige basis-URL van MCPHub op.") from err
    if (
        url.scheme not in ("http", "https") or not host or url.username is not None
        or url.password is not None or url.query or url.fragment or not url.netloc.isascii()
        or not re.fullmatch(r"(?:/[A-Za-z0-9_-]+)*/?", url.path)
        or port == 0
    ):
        raise SetupError("Geef de basis-URL van MCPHub op, zonder accountgegevens of query.")
    if url.scheme == "http" and not HUB_DNS.fullmatch(host):
        raise SetupError("Gebruik HTTPS voor MCPHub op een andere host.")
    return value.rstrip("/")


async def validate_destination(base):
    url = urlsplit(base)
    if url.scheme == "http":
        try:
            addresses = await asyncio.wait_for(
                asyncio.get_running_loop().getaddrinfo(url.hostname, url.port or 80,
                                                       type=socket.SOCK_STREAM), 5,
            )
        except (OSError, TimeoutError) as err:
            raise SetupError("De interne MCPHub-DNS-naam is niet bereikbaar.") from err
        if not addresses or any(ipaddress.ip_address(row[4][0]) not in HA_INTERNAL for row in addresses):
            raise SetupError("De interne MCPHub-naam wijst buiten het Supervisor-netwerk.")


async def json_request(client, method, url, *, token=None, body=None):
    headers = {"x-auth-token": token} if token else {}
    try:
        async with asyncio.timeout(18), client.stream(method, url, headers=headers, json=body) as response:
            if response.status_code in (401, 403):
                raise SetupError("MCPHub weigert de authenticatie of de bevoegdheid.", rejected=True)
            if 400 <= response.status_code < 500:
                raise SetupError("MCPHub heeft het verzoek geweigerd. Controleer de servernaam en instellingen.",
                                 rejected=True)
            if response.status_code != 200:
                raise SetupError("MCPHub heeft het verzoek niet bevestigd.")
            raw = bytearray()
            async for chunk in response.aiter_bytes():
                if len(raw) + len(chunk) > 1024 * 1024:
                    raise SetupError("Het antwoord van MCPHub is te groot.")
                raw.extend(chunk)
    except (httpx.HTTPError, TimeoutError) as err:
        raise SetupError("MCPHub is niet bereikbaar of reageert te laat.") from err
    try:
        result = json.loads(raw)
    except ValueError as err:
        raise SetupError("Ongeldig antwoord van de MCPHub-API.") from err
    if not isinstance(result, dict) or result.get("success") is not True:
        raise SetupError("MCPHub heeft het verzoek niet bevestigd.")
    return result


def same_endpoint(url, addresses):
    if not isinstance(url, str):
        return False
    try:
        parsed = urlsplit(url.rstrip("/"))
        host_port = f"{parsed.hostname}:{parsed.port}"
    except ValueError:
        return False
    known = set(addresses.allowed_hosts)
    if addresses.lan_url is not None:
        known.add(urlsplit(addresses.lan_url).netloc)
    return parsed.path == MCP_PATH and host_port in known


async def call_status(base, server, token, *, client_factory=httpx.AsyncClient):
    url = f"{base}/mcp/{quote(server, safe='')}"
    async with client_factory(
        headers={"Authorization": f"Bearer {token}"}, trust_env=False, timeout=8,
    ) as client:
        try:
            async with asyncio.timeout(20), streamable_http_client(url, http_client=client) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    values = (await session.list_tools()).tools
                    matches = [tool.name for tool in values
                               if tool.name == TOOL or tool.name.endswith(f"-{TOOL}")
                               or tool.name.endswith(f"_{TOOL}")]
                    if len(matches) != 1:
                        raise SetupError("De statusopdracht van deze app ontbreekt in MCPHub.")
                    reply = await session.call_tool(matches[0], {})
                    if reply.isError:
                        raise SetupError("MCPHub meldt een fout bij de statusaanroep.")
                    if isinstance(reply.structuredContent, dict):
                        return reply.structuredContent
                    for part in reply.content:
                        if part.type == "text":
                            value = json.loads(part.text)
                            if isinstance(value, dict):
                                return value
                    raise SetupError("MCPHub gaf geen bruikbare status terug.")
        except Exception as err:
            # SDK task groups can wrap HTTP errors; keep their URLs and responses private.
            errors = list(getattr(err, "exceptions", (err,)))
            while errors:
                error = errors.pop()
                if isinstance(error, SetupError):
                    raise error from None
                if isinstance(error, httpx.HTTPStatusError) and error.response.status_code in (401, 403):
                    raise SetupError("MCPHub weigert de MCP-toegangssleutel.") from None
                errors.extend(getattr(error, "exceptions", ()))
            raise SetupError("De statusaanroep via MCPHub is mislukt.") from None


class HubSetup:
    def __init__(self, registry, addresses, *, client_factory=httpx.AsyncClient):
        self.registry = registry
        self.addresses = addresses
        self.client_factory = client_factory

    def state(self):
        data = self.registry.app_settings() or {}
        return data.get("onboarding")

    @staticmethod
    def target(form):
        base = hub_url(form["hub"])
        name = form["server"].strip()
        if not SERVER_NAME.fullmatch(name):
            raise SetupError("Gebruik een servernaam met letters, cijfers, streepjes of underscores.")
        return base, name

    async def register(self, form):
        state = self.state()
        if state is None or state["stage"] != "new":
            raise SetupError("Registratie is voor deze installatie niet beschikbaar.")
        base, name = self.target(form)
        endpoint = self.addresses.internal_url
        if form["connection"] == "lan":
            if not self.addresses.lan_active:
                raise SetupError("Schakel de LAN-verbinding in en herstart de app.")
            endpoint = self.addresses.lan_url
        elif form["connection"] != "internal":
            raise SetupError("Kies een geldige verbinding.")
        bearer = self.registry.app_settings()["hub_bearer"]
        if not bearer:
            raise SetupError("Stel eerst het hubgeheim in.")
        username, password = form["username"].strip(), form["password"]
        if not username or not password:
            raise SetupError("Vul de eenmalige MCPHub-beheertoegang in.")
        await validate_destination(base)
        pending = {**state, "stage": "pending", "hub": base, "server": name, "boot": BOOT_ID}
        async with self.client_factory(trust_env=False, follow_redirects=False, timeout=8) as client:
            login = await json_request(client, "POST", f"{base}/api/auth/login",
                                       body={"username": username, "password": password})
            token = login.get("token")
            if not isinstance(token, str) or not re.fullmatch(r"[!-~]{16,8192}", token):
                raise SetupError("MCPHub leverde geen geldige beheersessie.")
            if not isinstance(login.get("user"), dict) or login["user"].get("isAdmin") is not True:
                raise SetupError("Een MCPHub-beheerder is nodig om alle bestaande servers te kunnen controleren.")
            listing = await json_request(client, "GET", f"{base}/api/servers", token=token)
            servers = listing.get("data")
            if not isinstance(servers, list):
                raise SetupError("De bestaande servers konden niet worden gecontroleerd.")
            for server in servers:
                if not isinstance(server, dict) or not isinstance(server.get("name"), str):
                    raise SetupError("De bestaande servers konden niet worden gecontroleerd.")
                existing = server["name"]
                if existing.casefold() == name.casefold():
                    raise SetupError("Deze servernaam bestaat al. Gebruik de handmatige koppeling.")
                config = server.get("config")
                url = config.get("url") if isinstance(config, dict) else None
                if not url and (not isinstance(config, dict) or config.get("type") in (None, "sse", MCP_TRANSPORT)):
                    # MCPHub 1.4.1 lists type/status without the upstream URL.
                    details = await json_request(client, "GET", f"{base}/api/servers/{quote(existing, safe='')}",
                                                 token=token)
                    data = details.get("data")
                    config = data.get("config") if isinstance(data, dict) else None
                    if not isinstance(config, dict):
                        raise SetupError("De bestaande serverconfiguratie kon niet worden gecontroleerd.")
                    url = config.get("url")
                if same_endpoint(url or server.get("url"), self.addresses):
                    raise SetupError("Deze MCP-URL bestaat al. Gebruik de handmatige koppeling.")
            try:
                self.registry.transition_setup(state, pending, bearer=bearer)
            except ValueError as err:
                raise SetupError("De app-instellingen zijn gewijzigd. Open Instellingen opnieuw.") from err
            try:
                await json_request(
                    client, "POST", f"{base}/api/servers", token=token,
                    body={"name": name, "config": {"type": MCP_TRANSPORT, "url": endpoint,
                                                   "headers": {"Authorization": f"Bearer {bearer}"}}},
                )
            except SetupError as err:
                if err.rejected:
                    self.registry.transition_setup(pending, state)
                    raise
                raise SetupError("De registratie is niet bevestigd. Controleer de server in MCPHub en verifieer de verbinding.") from None

    def manual(self, form):
        state = self.state()
        if state is None or state["stage"] != "new":
            raise SetupError("De handmatige installatiebevestiging is niet beschikbaar.")
        base, name = self.target(form)
        self.registry.transition_setup(state, {
            **state, "stage": "pending", "hub": base, "server": name, "boot": BOOT_ID,
        })

    async def verify(self, token):
        state = self.state()
        if state is None or state["stage"] not in ("pending", "complete"):
            raise SetupError("Er staat geen MCPHub-koppeling klaar om te controleren.")
        if state["stage"] == "pending" and state["boot"] == BOOT_ID:
            raise SetupError("Herstart eerst alleen deze app en controleer daarna de koppeling.")
        if not re.fullmatch(r"[!-~]{16,4096}", token):
            raise SetupError("Vul de MCP-toegangssleutel van MCPHub in.")
        base = hub_url(state["hub"])
        await validate_destination(base)
        status = await call_status(base, state["server"], token, client_factory=self.client_factory)
        if status != {"installation": state["id"], "boot": BOOT_ID}:
            raise SetupError("MCPHub gaf status van een andere installatie of een eerdere appstart.")
        if state["stage"] == "pending":
            self.registry.transition_setup(state, {**state, "stage": "complete"})
