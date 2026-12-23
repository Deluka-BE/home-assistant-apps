"""Home Assistant ingress-only administration for the internal PC registry."""

import hashlib
import hmac
import json
import re
import secrets
import unicodedata
from html import escape
from urllib.parse import parse_qs, urlencode

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import ClientDisconnect
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from starlette.routing import Route

from connection import MCP_TRANSPORT
from device_actions import DEVICE_ACTIONS, action_family
from devices import CONNECTIONS, connection, connection_identity, validate
from hub_setup import BOOT_ID, SetupError

SUPERVISOR_IP = "172.30.32.2"
MAX_FORM_BYTES = 4096
USER_ID = re.compile(rb"[A-Za-z0-9_-]{1,128}")
HEADERS = {
    "cache-control": "no-store",
    "content-security-policy": (
        "default-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'self'"
    ),
    "referrer-policy": "no-referrer",
    "x-content-type-options": "nosniff",
}
FORM_REQUIRED = {"csrf", "mode", "id", "label", "kind", "connection"}
SSH_FIELDS = ("ipv4", "user", "host_key")
SSH_FIELD_SET = frozenset(SSH_FIELDS)
TYPES = {"windows": "Windows-pc", "linux": "Linux-pc", "vm": "Virtuele machine", "shed": "Shed-host"}
ROUTES = {"none": "Geen verbinding", "openssh": "OpenSSH", "shed": "Bestaande Shed-verbinding"}
ACTIONS = {"start": "Starten", "shutdown": "Afsluiten"} | DEVICE_ACTIONS
POWER_FIELDS = {f"allow_{action}": action for action in DEVICE_ACTIONS}
SHED_PERMISSIONS = {"start": "allow_wake", "shutdown": "allow_shutdown", "sleep": "allow_sleep"}


class IngressBoundary:
    """Only trust Supervisor identity headers from the actual socket peer."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def secured_send(message):
            if message["type"] == "http.response.start":
                message = {
                    **message,
                    "headers": [
                        *message.get("headers", []),
                        *((k.encode("ascii"), v.encode("ascii")) for k, v in HEADERS.items()),
                    ],
                }
            await send(message)

        client = scope.get("client")
        users = [
            value
            for key, value in scope.get("headers", ())
            if key.lower() == b"x-remote-user-id"
        ]
        if not client or client[0] != SUPERVISOR_IP or len(users) != 1 or not USER_ID.fullmatch(users[0]):
            await PlainTextResponse("Alleen beschikbaar via Home Assistant.", 403)(
                scope, receive, secured_send
            )
            return
        scoped = {**scope, "state": {**scope.get("state", {}), "ingress_user": users[0]}}
        await self.app(scoped, receive, secured_send)


def page(title, contents):
    title = escape(title)
    return HTMLResponse(
        '<!doctype html><html lang="nl"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{title}</title><main><h1>{title}</h1>"
        f"{contents}</main></html>"
    )


def as_html(value):
    return escape(str(value), quote=True)


def select(name, label, values, current=""):
    options = "".join(
        f'<option value="{value}"{" selected" if value == current else ""}>{text}</option>'
        for value, text in values.items()
    )
    return f'<p><label>{label}<br><select name="{name}">{options}</select></label></p>'


def add_form(label="", kind="", route=""):
    return (
        '<form method="get" action="./"><input type="hidden" name="new" value="1">'
        f'<p><label>Naam<br><input name="label" maxlength="60" required value="{as_html(label)}"></label></p>'
        + select("kind", "Type", {k: TYPES[k] for k in CONNECTIONS}, kind)
        + select("connection", "Verbinding", ROUTES, route)
        + '<button type="submit">Verder</button></form><p><a href="./">Terug</a></p>'
    )


def edit_form(device, token, *, create, actions, client_key=""):
    mode = "new" if create else "edit"
    kind, route = device["kind"], connection(device)
    readonly = "" if create else " readonly"
    form = (
        '<form method="post" action="./" accept-charset="UTF-8">'
        f'<input type="hidden" name="csrf" value="{as_html(token)}">'
        f'<input type="hidden" name="mode" value="{mode}">'
        f'<input type="hidden" name="kind" value="{kind}">'
        f'<input type="hidden" name="connection" value="{route}">'
        f'<p><label>Naam<br><input name="label" maxlength="60" required value="{as_html(device["label"])}"></label></p>'
        f'<p>{TYPES[kind]} · {ROUTES[route]}</p>'
        f'<p><label>Toestel-ID<br><input name="id" maxlength="32" '
        f'value="{as_html(device["id"])}" required{readonly}></label></p>'
    )
    if route == "openssh":
        if client_key:
            form += (
                '<details><summary>Publieke SSH-clientsleutel</summary>'
                '<p>Voeg deze sleutel toe aan de bevoegde SSH-gebruiker.</p>'
                f'<pre>{as_html(client_key)}</pre></details>'
            )
        for name, label, size in (
            ("ipv4", "Lokaal IPv4-adres", 15),
            ("user", "SSH-gebruiker", 32),
            ("host_key", "Publieke SSH-hostsleutel (ssh-ed25519)", 128),
        ):
            form += (
                f'<p><label>{label}<br><input name="{name}" maxlength="{size}" '
                f'value="{as_html(device.get(name, ""))}" required></label></p>'
            )
    if not create and "shutdown" in actions:
        form += checkbox("allow_shutdown", "Afsluiten via PC MCP toestaan", device["allow_shutdown"])
        form += "<p>Afsluiten moet ook op Windows zijn ingeschakeld.</p>"
    controls = [action for action in DEVICE_ACTIONS if action in actions]
    if not create and controls:
        form += f'<input type="hidden" name="power_fields" value="{",".join(controls)}">'
        form += "".join(
            checkbox(f"allow_{action}", f"{DEVICE_ACTIONS[action]} toestaan", action in device.get("power_actions", []))
            for action in controls
        )
    if not create and not controls and action_family(kind, route):
        form += "<p>De SSH-ontvanger heeft geen nieuwe poweracties bevestigd.</p>"
    return form + '<button type="submit">Opslaan</button></form><p><a href="./">Terug</a></p>'


def checkbox(name, label, enabled):
    checked = " checked" if enabled else ""
    return f'<p><label><input type="checkbox" name="{name}" value="yes"{checked}> {label}</label></p>'


def device_id(label):
    ascii_label = unicodedata.normalize("NFKD", label).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_label.lower()).strip("-")
    if not slug or not slug[0].isalpha() or slug == "shed":
        slug = f"pc-{slug}".rstrip("-")
    return slug[:32].rstrip("-")


async def read_form(request, required, optional=frozenset()):
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/x-www-form-urlencoded":
        return None, 415
    length = request.headers.get("content-length")
    if length is not None:
        if not re.fullmatch(r"[0-9]{1,10}", length):
            return None, 400
        if int(length) > MAX_FORM_BYTES:
            return None, 413
    body = bytearray()
    try:
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_FORM_BYTES:
                return None, 413
            body.extend(chunk)
        parsed = parse_qs(
            body.decode("ascii"), strict_parsing=True, errors="strict",
            keep_blank_values=True, max_num_fields=len(required) + len(optional),
        )
    except (ValueError, ClientDisconnect):
        return None, 400
    if (
        not required <= parsed.keys()
        or parsed.keys() - required - optional
        or any(len(values) != 1 for values in parsed.values())
    ):
        return None, 400
    return {key: values[0] for key, values in parsed.items()}, None


def build_app(
    registry, client_key: str, *, read_status=None, run_power=None,
    available_actions=None, shed_permission=None, hub_setup=None, probe_power=None,
    guided_sleep_status=None, request_guided_sleep=None,
):
    csrf_secret = secrets.token_bytes(32)

    def form_token(request, mode, device_id=""):
        binding = b"\0".join(
            (request.state.ingress_user, mode.encode("ascii"), device_id.encode("utf-8"))
        )
        return hmac.new(csrf_secret, binding, hashlib.sha256).hexdigest()

    def valid_token(request, value, mode, ident=""):
        return re.fullmatch(r"[a-f0-9]{64}", value) and hmac.compare_digest(
            value, form_token(request, mode, ident)
        )

    def supported(device):
        if available_actions is not None:
            return available_actions(device)
        return {"status"} if connection(device) != "none" else set()

    def permission(device, action):
        if device["kind"] == "shed":
            return action in SHED_PERMISSIONS and shed_permission is not None and shed_permission(SHED_PERMISSIONS[action])
        if action in DEVICE_ACTIONS:
            return action in device.get("power_actions", [])
        return action == "shutdown" and device["allow_shutdown"] is True

    def shed_permission_fields(actions):
        if "status" in actions and guided_sleep_status is not None:
            actions = actions | {"sleep"}
        return {action: option for action, option in SHED_PERMISSIONS.items() if action in actions}

    def csrf_field(request, mode, ident=""):
        return f'<input type="hidden" name="csrf" value="{form_token(request, mode, ident)}">'

    async def get_page(request):
        try:
            devices = registry.devices()
        except (ValueError, OSError):
            return PlainTextResponse("Toestelregister is niet beschikbaar.", 503)

        query = request.query_params
        if query.get("new") == "1":
            label, kind, route = (query.get(key, "") for key in ("label", "kind", "connection"))
            if not any((label, kind, route)):
                return page("Toestel toevoegen", add_form())
            if not 1 <= len(label.strip()) <= 60 or not label.isprintable() or route not in CONNECTIONS.get(kind, ()):
                result = page("Toestel toevoegen",
                              "<p>Kies een geldige naam, type en verbinding.</p>" + add_form(label[:60], kind, route))
                result.status_code = 400
                return result
            device = {"id": device_id(label), "label": label, "kind": kind, "connection": route}
            return page("Verbinding instellen", edit_form(
                device, form_token(request, "new"), create=True, actions=set(), client_key=client_key,
            ))

        selected = query.get("edit")
        if selected is not None:
            device = next((d for d in devices if d["id"] == selected), None)
            if device is None:
                return PlainTextResponse("Toestel niet gevonden.", 404)
            actions = supported(device)
            if selected != "shed":
                if probe_power is not None:
                    confirmed = await probe_power(device)
                    actions = (actions - DEVICE_ACTIONS.keys()) | confirmed
                return page("Toestel bewerken", edit_form(
                    device, form_token(request, "edit", selected), create=False, actions=actions, client_key=client_key,
                ))
            fields = shed_permission_fields(actions)
            if not fields:
                return PlainTextResponse("Shed-verbinding niet beschikbaar.", 404)
            controls = "".join(
                checkbox(option, f"{ACTIONS[action]} via PC MCP toestaan", permission(device, action))
                for action, option in fields.items()
            )
            return page("Shed · Toestemmingen",
                        '<form method="post" action="./shed-permissions">'
                        + csrf_field(request, "shed-permissions") + controls
                        + '<button type="submit">Opslaan</button></form><p><a href="./">Terug</a></p>')

        rows = []
        for device in devices:
            ident, kind = device["id"], device["kind"]
            actions = supported(device)
            buttons = ""
            if kind != "shed" or shed_permission_fields(actions):
                buttons = f'<a href="?{as_html(urlencode({"edit": ident}))}">Bewerken</a>'
            if kind == "shed" and "status" in actions and guided_sleep_status is not None:
                buttons += ' <a href="./shed-guided-sleep">Begeleide slaaptest</a>'
            if read_status is not None and "status" in actions:
                buttons += action_form(request, "status", ident, "Test status")
            if run_power is not None:
                for action, label in ACTIONS.items():
                    if action in actions and permission(device, action):
                        buttons += action_form(request, action, ident, label)
            rows.append(
                f"<tr><td>{as_html(device['label'])}</td><td>{TYPES[kind]}</td>"
                f"<td>{ROUTES[connection(device)]} {as_html(device['ipv4'])}</td><td>{buttons}</td></tr>"
            )
        return page(
            "PC MCP · Toestellen",
            '<nav><a href="?new=1">Toestel toevoegen</a> · <a href="./settings">Instellingen</a></nav>'
            '<table><thead><tr><th>Naam</th><th>Type</th><th>Verbinding</th>'
            "<th>Acties</th></tr></thead><tbody>" + "".join(rows) + "</tbody></table>",
        )

    def action_form(request, action, ident, label):
        route = "test-status" if action == "status" else action
        return (
            f'<form method="post" action="./{route}">'
            + csrf_field(request, action, ident)
            + f'<input type="hidden" name="id" value="{as_html(ident)}">'
            f'<button type="submit">{label}</button></form>'
        )

    async def save(request):
        form, error = await read_form(
            request, FORM_REQUIRED, SSH_FIELD_SET | {"allow_shutdown", "power_fields"} | POWER_FIELDS.keys(),
        )
        if error is not None:
            return PlainTextResponse("Ongeldig formulier.", error)
        mode, ident, kind, route = (form[key] for key in ("mode", "id", "kind", "connection"))
        if mode not in ("new", "edit") or not valid_token(request, form["csrf"], mode, ident if mode == "edit" else ""):
            return PlainTextResponse("Ongeldige sessie of formulier.", 403)
        if ident == "shed":
            return PlainTextResponse("Gereserveerd toestel-ID.", 403)
        ssh_fields = form.keys() & SSH_FIELD_SET
        if route not in CONNECTIONS.get(kind, ()) or ssh_fields != (SSH_FIELD_SET if route == "openssh" else set()):
            return PlainTextResponse("Verbindingsinstellingen passen niet bij het toesteltype.", 400)
        candidate = {key: form.get(key, "") for key in ("id", "label", "kind", "connection", *SSH_FIELDS)}
        candidate["allow_shutdown"] = False
        requested = {POWER_FIELDS[key] for key in form.keys() & POWER_FIELDS.keys()}
        presented = set(form["power_fields"].split(",")) if "power_fields" in form else set()
        if (
            (mode == "new" and (requested or presented))
            or not requested <= presented <= action_family(kind, route)
            or any(form[f"allow_{action}"] != "yes" for action in requested)
        ):
            return PlainTextResponse("Ongeldige powertoestemming.", 400)
        try:
            existing = next((d for d in registry.devices() if d["id"] == ident), None)
            if mode == "edit":
                if existing is None or existing["kind"] != kind or connection(existing) != route:
                    return PlainTextResponse("Het toestel is gewijzigd of niet gevonden.", 409)
                candidate["allow_shutdown"] = existing["allow_shutdown"]
            if "allow_shutdown" in form and (
                mode == "new" or form["allow_shutdown"] != "yes" or "shutdown" not in supported(candidate)
            ):
                return PlainTextResponse("Ongeldige optie voor afsluiten.", 400)
            if mode == "edit" and "shutdown" in supported(candidate):
                candidate["allow_shutdown"] = "allow_shutdown" in form
            if mode == "edit" and probe_power is not None:
                candidate = validate(candidate)
                unchanged = connection_identity(candidate) == connection_identity(existing)
                if requested and (not unchanged or not requested <= await probe_power(existing)):
                    return PlainTextResponse("De SSH-ontvanger heeft de gevraagde acties niet bevestigd.", 409)
                if unchanged:
                    allowed = (set(existing.get("power_actions", [])) - presented) | requested
                    if allowed or "power_actions" in existing:
                        candidate["power_actions"] = sorted(allowed)
                registry.save(candidate, create=False, expected=existing)
            else:
                if requested or presented:
                    return PlainTextResponse("Geen geverifieerde poweracties.", 400)
                registry.save(candidate, create=mode == "new")
        except ValueError:
            response = page(
                "Niet opgeslagen",
                '<p>Controleer het toestel-ID en de verbinding. Gebruik voor een nieuw toestel een uniek ID.</p>'
                '<p><a href="./">Terug naar de toestellen</a></p>',
            )
            response.status_code = 400
            return response
        except OSError:
            return PlainTextResponse("Toestelregister is niet beschikbaar.", 503)
        return RedirectResponse("./", status_code=303)

    def text_input(name, label, *, password=False, initial="", required=True):
        field_type = "password" if password else "text"
        mandatory = " required" if required else ""
        value = f' value="{as_html(initial)}"' if initial else ""
        return (f'<p><label>{label}<br><input type="{field_type}" name="{name}"'
                f'{value}{mandatory} autocomplete="off"></label></p>')

    def setup_forms(request, current):
        addresses = hub_setup.addresses
        state = current.get("onboarding")
        items = '<h2>MCPHub-koppeling</h2>'
        items += f'<p>Transport <input aria-label="Transport" value="{MCP_TRANSPORT}" readonly></p>'
        items += f'<p><label>Interne MCP-URL<br><input readonly value="{as_html(addresses.internal_url)}"></label></p>'
        if addresses.lan_url:
            items += f'<p><label>LAN MCP-URL<br><input readonly value="{as_html(addresses.lan_url)}"></label></p>'
            items += '<p>LAN actief.</p>' if addresses.lan_active else '<p>LAN wordt actief na inschakelen en herstarten.</p>'
            items += (
                '<form method="post" action="./settings/lan">' + csrf_field(request, "lan")
                + checkbox("lan", "MCP via dit LAN toestaan", current.get("lan_access", False))
                + '<p>Op dit LAN gebruikt MCP HTTP. Gebruik een vertrouwd lokaal netwerk.</p>'
                  '<button type="submit">LAN-instelling opslaan</button></form>'
            )
        else:
            items += '<p>Geen geschikt IPv4-adres op het LAN gevonden.</p>'
        if current["hub_bearer"]:
            items += ('<form method="post" action="./settings/reveal">' + csrf_field(request, "reveal")
                      + '<button type="submit">Hubgeheim tonen</button></form>')
        if state is None:
            return items + '<p>Beheer de bestaande server in MCPHub met de bovenstaande gegevens.</p>'
        if state["stage"] == "new":
            base = text_input("hub", "Basis-URL van MCPHub")
            name = text_input("server", "MCPHub-servernaam", initial="pc-mcp-shed-lab")
            routes = {"internal": "MCPHub op dezelfde HA-host"}
            if addresses.lan_active:
                routes["lan"] = "MCPHub op een andere host"
            return items + (
                '<h3>Registreren bij MCPHub</h3><form method="post" action="./settings/register" autocomplete="off">'
                + csrf_field(request, "register") + base + name + select("connection", "Verbinding", routes)
                + text_input("username", "MCPHub-beheerder")
                + text_input("password", "MCPHub-wachtwoord", password=True)
                + '<button type="submit">Registreren bij MCPHub</button></form>'
                  '<h3>Handmatig koppelen</h3><p>Voeg in MCPHub een Streamable HTTP-server toe met de geschikte URL en '
                  'Authorization: Bearer gevolgd door het hubgeheim.</p>'
                  '<form method="post" action="./settings/manual" autocomplete="off">'
                + csrf_field(request, "manual") + base + name
                + '<button type="submit">Handmatige koppeling vastleggen</button></form>'
            )
        if state["stage"] == "pending" and state["boot"] == BOOT_ID:
            return items + '<p>Herstart alleen deze app. Controleer daarna de verbinding via MCPHub.</p>'
        if state["stage"] == "complete":
            items += '<p>Installatie voltooid.</p>'
        return items + (
            '<h3>MCPHub-diagnose</h3><form method="post" action="./settings/verify" autocomplete="off">'
            + csrf_field(request, "verify") + text_input("token", "MCP-toegangssleutel van MCPHub", password=True)
            + '<button type="submit">Verbinding controleren</button></form>'
        )

    async def settings_page(request):
        if request.method == "POST":
            form, error = await read_form(request, {"csrf", "hub_bearer"}, frozenset())
            if error is not None or not valid_token(request, form["csrf"], "settings"):
                return PlainTextResponse("Ongeldige sessie of formulier.", error or 403)
            try:
                registry.save_settings(bearer=form["hub_bearer"].strip())
            except ValueError:
                return PlainTextResponse("Gebruik 32 tot 512 zichtbare ASCII-tekens voor het hubgeheim.", 400)
            except OSError:
                return PlainTextResponse("App-instellingen zijn niet beschikbaar.", 503)
            return RedirectResponse("./settings?saved=1", status_code=303)
        try:
            current = registry.app_settings()
        except (ValueError, OSError):
            current = None
        if current is None:
            return PlainTextResponse("App-instellingen zijn nog niet beschikbaar.", 503)
        state = "Ingesteld" if current["hub_bearer"] else "Nog niet ingesteld"
        saved = "<p>Opgeslagen.</p>" if request.query_params.get("saved") == "1" else ""
        if request.query_params.get("verified") == "1":
            saved = "<p>De alleen-lezen aanroep via MCPHub is geslaagd.</p>"
        setup = setup_forms(request, current) if hub_setup is not None else ""
        return page("Instellingen",
                    saved + f'<p>Hubkoppeling · {state}</p>' + setup
                    + '<form method="post" action="./settings" autocomplete="off">'
                    + csrf_field(request, "settings")
                    + '<p><label>Nieuw hubgeheim<br><input type="password" name="hub_bearer" '
                      'maxlength="512" autocomplete="new-password"></label></p><p>Leeg laten om te behouden.</p>'
                      '<button type="submit">Opslaan</button></form><p><a href="./">Terug</a></p>')

    async def hub_action(request):
        if hub_setup is None:
            return PlainTextResponse("MCPHub-instellingen zijn niet beschikbaar.", 404)
        action = request.scope["route"].name
        required = {
            "register": {"hub", "server", "connection", "username", "password"},
            "manual": {"hub", "server"},
            "verify": {"token"},
            "reveal": set(),
            "lan": set(),
        }[action]
        form, error = await read_form(request, {"csrf"} | required, {"lan"} if action == "lan" else frozenset())
        if error is not None or not valid_token(request, form["csrf"], action):
            return PlainTextResponse("Ongeldige sessie of formulier.", error or 403)
        try:
            if action == "reveal":
                current = registry.app_settings()
                if not current or not current["hub_bearer"]:
                    return PlainTextResponse("Er is nog geen hubgeheim ingesteld.", 404)
                return page("Hubgeheim",
                            '<p><label>Bearer<br><input readonly value="' + as_html(current["hub_bearer"])
                            + '"></label></p><p><a href="../settings">Verbergen</a></p>')
            if action == "register":
                await hub_setup.register(form)
            elif action == "manual":
                hub_setup.manual(form)
            elif action == "verify":
                await hub_setup.verify(form["token"].strip())
                return RedirectResponse("../settings?verified=1", status_code=303)
            elif action == "lan":
                if form.get("lan") not in (None, "yes"):
                    return PlainTextResponse("Ongeldige LAN-instelling.", 400)
                if form.get("lan") == "yes" and hub_setup.addresses.lan is None:
                    return PlainTextResponse("LAN-verbinding niet beschikbaar.", 400)
                registry.save_settings(lan_access=form.get("lan") == "yes")
        except SetupError as err:
            response = page("MCPHub", f'<p>{as_html(err)}</p><p><a href="../settings">Terug naar Instellingen</a></p>')
            response.status_code = 400
            return response
        except (OSError, ValueError):
            return PlainTextResponse("Deze MCPHub-actie kon niet worden afgerond.", 503)
        return RedirectResponse("../settings?saved=1", status_code=303)

    async def save_shed_permissions(request):
        form, error = await read_form(request, {"csrf"}, set(SHED_PERMISSIONS.values()))
        if error is not None or not valid_token(request, form["csrf"], "shed-permissions"):
            return PlainTextResponse("Ongeldige sessie of formulier.", error or 403)
        try:
            shed = next(d for d in registry.devices() if d["id"] == "shed")
            allowed = set(shed_permission_fields(supported(shed)).values())
            if not allowed or any(key not in allowed or value != "yes" for key, value in form.items() if key != "csrf"):
                return PlainTextResponse("Ongeldige toestemming.", 400)
            registry.save_settings(shed_power={option: option in form for option in allowed})
        except (OSError, ValueError):
            return PlainTextResponse("Toestemmingen zijn niet beschikbaar.", 503)
        return RedirectResponse("./", status_code=303)

    async def dispatch(request):
        action = request.scope["route"].name
        form, error = await read_form(request, {"csrf", "id"}, frozenset())
        if error is not None:
            return PlainTextResponse("Ongeldig actieformulier.", error)
        ident = form["id"]
        if not valid_token(request, form["csrf"], action, ident):
            return PlainTextResponse("Ongeldige sessie of formulier.", 403)
        try:
            device = next((d for d in registry.devices() if d["id"] == ident), None)
            if device is None:
                return PlainTextResponse("Toestel niet gevonden.", 404)
            if action not in supported(device):
                return PlainTextResponse("Actie niet beschikbaar voor dit toestel.", 403)
            if action == "status" and read_status is not None:
                result = await read_status(ident)
            elif action in ACTIONS and run_power is not None and permission(device, action):
                result = await run_power(ident, action)
            else:
                return PlainTextResponse("Actie niet toegestaan.", 403)
        except (ValueError, OSError):
            return PlainTextResponse("Actie niet beschikbaar.", 503)
        report = json.dumps(result, ensure_ascii=False, indent=2)
        return page("Statusproef" if action == "status" else ACTIONS[action],
                    f'<pre>{as_html(report)}</pre><p><a href="./">Terug</a></p>')

    async def guided_sleep(request):
        if guided_sleep_status is None or request_guided_sleep is None:
            return PlainTextResponse("Begeleide slaaptest niet beschikbaar.", 404)
        if request.method == "POST":
            form, error = await read_form(request, {"csrf", "confirm"})
            if error is not None:
                return PlainTextResponse("Bevestiging ontbreekt.", error)
            if form["confirm"] != "yes" or not valid_token(request, form["csrf"], "shed-guided-sleep", "shed"):
                return PlainTextResponse("Ongeldige bevestiging.", 403)
            report = as_html(json.dumps(await request_guided_sleep(), ensure_ascii=False))
            return page("Begeleide slaaptest", f'<pre>{report}</pre><p><a href="./">Terug</a></p>')
        capability = await guided_sleep_status()
        body = "<p>De lokale vrijgave op Shed ontbreekt of de ontvanger weigert de proef.</p>"
        if capability["available"]:
            body = (
                '<form method="post" action="./shed-guided-sleep">'
                + csrf_field(request, "shed-guided-sleep", "shed")
                + checkbox("confirm", "Flip is ter plaatse en alle werkzaamheden zijn gestopt", False)
                + '<button type="submit">Shed in slaapstand zetten</button></form>'
            )
        return page("Begeleide slaaptest", body + '<p><a href="./">Terug</a></p>')

    return Starlette(
        routes=[
            Route("/", get_page, methods=["GET"]), Route("/", save, methods=["POST"]),
            Route("/settings", settings_page, methods=["GET", "POST"]),
            *(Route(f"/settings/{action}", hub_action, methods=["POST"], name=action)
              for action in ("register", "manual", "verify", "reveal", "lan")),
            Route("/shed-permissions", save_shed_permissions, methods=["POST"]),
            Route("/shed-guided-sleep", guided_sleep, methods=["GET", "POST"]),
            Route("/test-status", dispatch, methods=["POST"], name="status"),
            Route("/start", dispatch, methods=["POST"], name="start"),
            Route("/shutdown", dispatch, methods=["POST"], name="shutdown"),
            *(Route(f"/{action}", dispatch, methods=["POST"], name=action) for action in DEVICE_ACTIONS),
        ],
        middleware=[Middleware(IngressBoundary)],
    )
