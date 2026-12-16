"""Two independent HTTP listeners for MCP and HAOS ingress."""
import hmac
import http.client
import json
import math
import os
import re
import secrets
import signal
import stat
import sys
import threading
import time
from concurrent.futures import Future
from contextlib import contextmanager
from html import escape
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import admin_ui
from .accounts import Accounts, LinkAttempt, LinkDiagnostic, LinkProblem, SCOPES
from .core import VERSION, Problem, canonical, decode, identifier, integer
from .google import Google
from .installation import (
    HAOS_DEFAULTS, HAOS_FLAGS, HAOS_RUNTIME_DEFAULTS, INGRESS_PORT as ADMIN_PORT,
    LEGACY_MANAGED_ERRORS, MCP_PORT as PORT, PREVIOUS_HAOS_DEFAULTS, QUOTA_LIMITS,
    RECOVERY, Installation, InstallationError,
)
from .plans import DESTRUCTIVE, PLAYLIST_BATCH, ManagedPrincipal, Plans
from .store import Store
from .takeout import MAX_UPLOAD, Takeout
from .tools import Tools

INGRESS_PEER = "172.30.32.2"
INGRESS_SUPERVISOR_MIN = (2026, 10, 4)
VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
MAX_MCP = 65536
OPTION_ERROR_CODES = frozenset({
    "invalid_options_json", "invalid_mcp_port", "port_conflict",
    "invalid_search_budget", "invalid_unit_budget", "invalid_writes_enabled",
    "invalid_computed_diff", "invalid_admin_origin", "invalid_ingress_bootstrap",
    "invalid_automation_enabled", "invalid_managed_channel", "invalid_managed_token",
    "invalid_managed_secrets_json", "invalid_managed_secrets_filename", "unsafe_managed_secrets_file",
    "managed_secrets_file_permissions", "missing_managed_secrets_file", "unreadable_managed_secrets_file",
    "managed_secrets_file_too_large",
    "missing_ssl_directory", "unreadable_ssl_directory", "invalid_ssl_directory",
    "invalid_secrets_filename", "invalid_key_filename", "invalid_secrets_json",
    "unsafe_secrets_file", "unsafe_key_file", "secrets_file_permissions",
    "key_file_permissions", "invalid_mcp_token", "invalid_admin_token", "keys_must_differ",
    "invalid_key_format", "unexpected_options_error",
    "invalid_installation_credentials", "unsafe_installation_credentials",
    "installation_storage_unavailable", "installation_credentials_missing",
    "haos_options_migration_required", "invalid_legacy_haos_options",
    "installation_credentials_missing_after_migration", "unsafe_migration_source",
    *(f"missing_{kind}_file" for kind in ("options", "secrets", "key")),
    *(f"unreadable_{kind}_file" for kind in ("options", "secrets", "key")),
    *(f"{kind}_file_too_large" for kind in ("options", "secrets", "key")),
})


class OptionsError(ValueError):
    """Startup validation error with a fixed, log-safe code."""


def secret(value, code):
    if not isinstance(value, str) or not re.fullmatch(r"[!-~]{43,512}", value):
        raise OptionsError(code)
    return value


def supervisor():
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        raise ValueError("supervisor_unavailable")
    conn = http.client.HTTPConnection("supervisor", timeout=5)
    try:
        conn.request("GET", "/addons/self/info", headers={"Authorization": "Bearer " + token})
        reply = conn.getresponse()
        blob = reply.read(65537)
        if reply.status != 200 or len(blob) > 65536:
            raise ValueError("supervisor_unavailable")
        result = decode(blob)
        info = result["data"]
        network = info["network"]
        hostname = info["hostname"]
        if (result["result"] != "ok" or info["host_network"] is not False or "8765/tcp" not in network
            or any(value is not None for value in network.values())
            or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", hostname)):
            raise ValueError("unsafe_network")
        return hostname
    finally:
        conn.close()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    request_queue_size = 16
    request_slots = 12

    def __init__(self, address, handler, **settings):
        self.__dict__.update(settings)
        self.slots = threading.BoundedSemaphore(self.request_slots)
        super().__init__(address, handler)

    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(8)
        return sock, address

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        print("YOUTUBE_MCP stage=http code=connection_failed", file=sys.stderr)

    def drain_requests(self, deadline):
        # Both accept loops have stopped. Reserving every slot waits for active requests.
        for _ in range(self.request_slots):
            if not self.slots.acquire(timeout=max(0, deadline - time.monotonic())):
                return False
        return True


class AdminServer(Server):
    def service_actions(self):
        self.sessions.expire()


class Handler(BaseHTTPRequestHandler):
    server_version = "YouTubeMCP"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    referrer_policy = "no-referrer"

    def log_message(self, *_):
        pass

    def send_error(self, code, message=None, explain=None):
        self.error_response(code, "request_rejected")

    def error_response(self, code, reason, **payload):
        self.reply(code, {"status": reason, **payload})

    def header(self, name):
        values = self.headers.get_all(name, [])
        if len(values) > 1:
            raise Problem("duplicate_header")
        return values[0] if values else None

    def reply(self, status, result=None, *, extra=(), html=False, head=False):
        self.close_connection = True
        payload = result.encode() if html else canonical(result).encode() if result is not None else b""
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8" if html else "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Connection", "close")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", self.referrer_policy)
        for key, value in extra:
            self.send_header(key, value)
        self.end_headers()
        if not head and self.command != "HEAD":
            self.wfile.write(payload)

    def body(self, maximum):
        length = self.header("Content-Length")
        if self.header("Transfer-Encoding") is not None or not length or not re.fullmatch(r"[0-9]{1,9}", length):
            raise Problem("invalid_content_length")
        count = int(length)
        if not 0 < count <= maximum:
            raise Problem("body_limit")
        data = bytearray()
        deadline = time.monotonic() + 16
        while len(data) < count:
            if time.monotonic() >= deadline:
                raise Problem("upload_timeout")
            part = self.rfile.read1(min(65536, count-len(data)))
            if not part:
                raise Problem("incomplete_request")
            data.extend(part)
        return bytes(data)

    def do_GET(self):
        self.route()

    def do_HEAD(self):
        self.route()

    def do_POST(self):
        self.route()

    def do_DELETE(self):
        self.route()

    def route(self):
        try:
            self.dispatch()
        except Problem as exc:
            code = {"body_limit": 413, "csrf": 403, "invalid_admin_key": 401}.get(exc.code, 400)
            extra = {"personal_action": "select_or_create_channel_in_youtube"} if exc.code == "needs_channel" else {}
            self.error_response(code, exc.code, **extra)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except (ValueError, RecursionError, UnicodeError):
            self.error_response(400, "invalid_request")
        except Exception:
            print("YOUTUBE_MCP stage=http code=internal_error", file=sys.stderr)
            self.error_response(500, "internal_error")


def paired_auth(installation):
    channel = installation.data.get("managed_channel")
    if channel:
        key = installation.data["managed_token"]
        return ("Bearer " + key).encode(), ManagedPrincipal(
            channel, single_video=True, account=installation.data["managed_account"]
        )
    return None


class MCPHandler(Handler):
    def managed_binding(self, auth):
        for binding in (getattr(self.server, "paired_auth", None), getattr(self.server, "managed_auth", None)):
            if binding and hmac.compare_digest(auth, binding[0]):
                return binding
        return None

    def dispatch(self):
        if self.header("Origin") is not None or self.header("Host") not in self.server.hosts:
            self.reply(403, {"status": "origin_or_host_rejected"})
            return
        tools = self.server.tools
        if self.path == "/health" and self.command in {"GET", "HEAD"}:
            self.reply(200 if tools.ready else 503, tools.health_check())
            return
        if self.path != "/mcp":
            self.reply(404)
            return
        auth = (self.header("Authorization") or "").encode("latin-1")
        binding = self.managed_binding(auth)
        principal = binding[1] if binding else None
        if binding is None and not hmac.compare_digest(auth, self.server.bearer):
            self.reply(401, extra=(("WWW-Authenticate", 'Bearer realm="youtube-mcp"'),))
            return
        if self.command != "POST":
            self.reply(405, extra=(("Allow", "POST"),))
            return
        if self.header("MCP-Protocol-Version") not in (None, *VERSIONS):
            self.reply(400, {"status": "unsupported_protocol_version"})
            return
        if (self.header("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
            self.reply(415)
            return
        try:
            message = decode(self.body(MAX_MCP))
        except (ValueError, RecursionError):
            self.rpc(None, error=(-32700, "Parse error"), http_status=400)
            return
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            self.rpc(None, error=(-32600, "Invalid Request"), http_status=400)
            return
        uid, method = message.get("id"), message.get("method")
        if "id" not in message and isinstance(method, str) and method.startswith("notifications/"):
            self.reply(202)
            return
        if type(uid) not in (int, str) or not isinstance(method, str):
            self.rpc(None, error=(-32600, "Invalid Request"), http_status=400)
            return
        params = message.get("params", {})
        if not isinstance(params, dict):
            self.rpc(uid, error=(-32602, "Invalid params"))
            return
        if method == "initialize":
            version = params.get("protocolVersion")
            if not isinstance(version, str):
                self.rpc(uid, error=(-32602, "Invalid params"))
                return
            result = {"protocolVersion": version if version in VERSIONS else VERSIONS[0],
                      "serverInfo": {"name": "youtube-mcp", "version": VERSION}, "capabilities": {"tools": {}}}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": tools.catalog(principal=principal)}
        elif method == "tools/call":
            try:
                name, arguments = params.get("name"), params.get("arguments", {})
                if principal is not None and principal.single_video and name == "ensure_private_playlist_video":
                    with tools.lock:
                        if self.managed_binding(auth) != binding:
                            raise Problem("invalid_tool_call")
                        payload = tools.call(name, arguments, principal=principal)
                else:
                    payload = tools.call(name, arguments, principal=principal)
                is_error = False
            except Problem as exc:
                payload = {"status": exc.code}
                if exc.code == "needs_channel":
                    payload["personal_action"] = "select_or_create_channel_in_youtube"
                is_error = True
            except Exception:
                print("YOUTUBE_MCP stage=tool code=internal_error", file=sys.stderr)
                payload = {"status": "internal_error"}
                is_error = True
            result = {"content": [{"type": "text", "text": canonical(payload)}],
                      "structuredContent": payload, "isError": is_error}
        else:
            self.rpc(uid, error=(-32601, "Method not found"))
            return
        self.rpc(uid, result=result)

    def rpc(self, uid, *, result=None, error=None, http_status=200):
        obj = {"jsonrpc": "2.0", "id": uid}
        if error:
            obj["error"] = {"code": error[0], "message": error[1]}
        else:
            obj["result"] = result
        self.reply(http_status, obj)


class AdminSessions:
    def __init__(self, key, *, now=time.monotonic):
        self.key = key.encode()
        self.now = now
        self.lock = threading.Lock()
        self.rows = {}
        self.flows = {}
        self.starts = {}

    def create(self, authenticated=False, *, subject=None, origin=None):
        with self.lock:
            self._expire()
            if len(self.rows) >= 128:
                self._drop(next(iter(self.rows)))
            uid, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            self.rows[uid] = (nonce, authenticated, self.now() + (900 if authenticated else 300), {}, subject, origin)
            return uid, nonce

    def get(self, uid, *, subject=None, origin=None):
        with self.lock:
            self._expire()
            state = self.rows.get(uid)
            if not state:
                return None
            bound_subject, bound_origin = state[4:]
            if ((bound_subject is not None and bound_subject != subject)
                    or (bound_origin is not None and bound_origin != origin)):
                return None
            return state[:2]

    def drop(self, uid):
        with self.lock:
            self._drop(uid)

    def _drop(self, uid):
        self.rows.pop(uid, None)
        for flow_id, flow in list(self.flows.items()):
            if flow["owner"] == uid:
                del self.flows[flow_id]
        for intent, pending in list(self.starts.items()):
            if intent[0] == uid:
                del self.starts[intent]
                pending.set_result("csrf")

    def expire(self):
        with self.lock:
            self._expire()

    def _expire(self):
        now = self.now()
        for uid, state in list(self.rows.items()):
            if state[2] <= now:
                self._drop(uid)
        for flow_id, flow in list(self.flows.items()):
            if flow["expires"] <= now:
                flow["attempt"].expired(self.rows[flow["owner"]][3])
                del self.flows[flow_id]

    @contextmanager
    def device_flows(self, owner):
        # Release this lock before contacting Google so logout can invalidate in-flight requests.
        with self.lock:
            self._expire()
            state = self.rows.get(owner)
            if not state or not state[1]:
                raise Problem("csrf")
            yield self.flows, state[3]

    def start_link(self, owner, role, account, start):
        intent = (owner, role, account)
        with self.device_flows(owner):
            pending = self.starts.get(intent)
            leader = pending is None
            if leader:
                pending = self.starts[intent] = Future()
        if not leader:
            failure = pending.result()
            with self.device_flows(owner):
                if failure:
                    if isinstance(failure, LinkDiagnostic):
                        raise LinkProblem(failure)
                    if failure == "internal_error":
                        raise RuntimeError(failure)
                    raise Problem(failure)
            return

        failure = "internal_error"
        try:
            start()
            failure = None
        except Problem as exc:
            code = exc.code if exc.code in ADMIN_ERRORS else "request_rejected"
            failure = exc.diagnostic if isinstance(exc, LinkProblem) else code
            raise
        finally:
            with self.lock:
                # The session may have been dropped while Google was responding.
                if not pending.done():
                    del self.starts[intent]
                    pending.set_result(failure)


def field(name, *, placeholder="", kind="text", required=True):
    label = escape(placeholder)
    aria = f' aria-label="{label}"' if label else ""
    return f'<input name="{name}" type="{kind}" placeholder="{label}"{aria} {"required" if required else ""}>'


def hidden(name, value):
    return f'<input type="hidden" name="{name}" value="{escape(str(value), quote=True)}">'


def cookie(uid):
    return ("Set-Cookie", f"ymcp_admin={uid}; HttpOnly; Secure; SameSite=Strict; Max-Age=900")


ADMIN_ERRORS = {
    "untrusted_peer": "Open YouTube MCP via de Home Assistant-zijbalk.",
    "invalid_host": "Open het beheer via het ingestelde Home Assistant-adres.",
    "origin_null": "Open het paneel opnieuw via het ingestelde HTTPS-adres van Home Assistant.",
    "origin_malformed": "De browser stuurde geen geldige origin. Open het paneel opnieuw via Home Assistant.",
    "origin_foreign": "Open het paneel via het ingestelde HTTPS-adres van Home Assistant.",
    "missing_origin": "Open het paneel opnieuw in uw browser en verstuur het formulier opnieuw.",
    "authorization_header": "Meld aan met de beheersleutel in het formulier.",
    "duplicate_header": "De aanvraag bevat meerdere waarden voor een vereiste HTTP-header.",
    "invalid_admin_key": "De beheersleutel is niet geaccepteerd. Open het paneel opnieuw om het nogmaals te proberen.",
    "csrf": "De beheersessie is verlopen of komt niet overeen. Open het paneel opnieuw.",
    "invalid_cookie": "Open het paneel opnieuw om een geldige beheersessie te krijgen.",
    "invalid_path": "Deze beheerpagina is niet beschikbaar. Open YouTube MCP via de zijbalk.",
    "method_not_allowed": "Dit type aanvraag is niet toegestaan op de beheerpagina.",
    "unsupported_media_type": "Het formulier of bestand heeft een niet-ondersteund formaat.",
    "body_limit": "Het formulier of bestand overschrijdt de toegestane grootte.",
    "needs_channel": "Selecteer of maak eerst een kanaal in YouTube.",
    "oauth_configuration_required": "Vul eerst de OAuth-clientinstellingen in.",
    "invalid_oauth_project": "Vul het OAuth-client-ID en geheim van dezelfde Google-client in.",
    "oauth_project_locked": "De OAuth-clientinstellingen zijn vergrendeld omdat er opgeslagen accountgegevens zijn.",
    "oauth_dns_failed": "De add-on kan het adres van de Google OAuth-server niet opzoeken.",
    "oauth_tls_failed": "De beveiligde verbinding met de Google OAuth-server kon niet worden opgezet.",
    "oauth_timeout": "De Google OAuth-server antwoordde niet binnen de wachttijd.",
    "oauth_connect_failed": "De add-on kon geen verbinding met de Google OAuth-server maken.",
    "oauth_protocol_error": "De Google OAuth-server gaf een onverwacht HTTP-antwoord.",
    "oauth_response_unreadable": "Het Google OAuth-antwoord kon niet worden gelezen.",
    "oauth_response_invalid": "Google gaf geen geldige gegevens terug voor de koppeling.",
    "oauth_invalid_client": "Google herkende de ingestelde OAuth-client niet.",
    "oauth_unauthorized_client": "Google staat deze OAuth-client niet toe voor deze koppeling.",
    "oauth_invalid_scope": "Google accepteert de gevraagde YouTube-rechten niet.",
    "oauth_invalid_request": "Google vond de aanvraag voor de koppeling ongeldig.",
    "oauth_restricted_client": "Google heeft het gebruik van deze OAuth-client beperkt.",
    "oauth_rate_limited": "Google vraagt om te wachten. Probeer de koppeling later opnieuw.",
    "admin_policy_enforced": "Het Google-organisatiebeleid blokkeert de koppeling.",
    "org_internal": "Deze Google-app is beperkt tot accounts binnen de organisatie.",
    "oauth_provider_4xx": "Google heeft de aanvraag voor de koppeling geweigerd.",
    "oauth_provider_5xx": "Google meldde een serverfout. Probeer de koppeling later opnieuw.",
    "authorization_pending": "Google wacht nog op uw toestemming.",
    "expired_token": "Deze koppeling is niet meer beschikbaar in uw sessie. Klik op Koppelen om opnieuw te beginnen.",
    "access_denied": "De Google-toestemming is geweigerd.",
    "invalid_grant": "Google accepteerde de toestemming niet meer. Start een nieuwe koppeling.",
    "device_flow_limit": "De limiet voor lopende koppelingen of gekoppelde accounts is bereikt.",
    "invalid_id": "Het opgegeven ID is ongeldig.",
    "needs_auth": "Dit account heeft geen geldige koppeling.",
    "role_immutable": "Herkoppel het account met de rol waarmee het eerder is gekoppeld.",
    "channel_already_linked": "Dit YouTube-kanaal is al gekoppeld.",
    "channel_identity_ambiguous": "Selecteer één YouTube-kanaal en start een nieuwe koppeling.",
    "channel_mismatch": "Selecteer het eerder gekoppelde YouTube-kanaal.",
    "unexpected_oauth_scope": "Google gaf andere rechten terug dan de gekozen accountrol vereist.",
    "plan_expired": "Dit plan is verlopen. Vraag een nieuw plan aan.",
    "plan_not_found": "Het opgegeven plan is niet gevonden.",
    "plan_digest_mismatch": "Bekijk het plan opnieuw voordat u het goedkeurt.",
    "writes_disabled": "Schrijfbewerkingen zijn uitgeschakeld in de add-onopties.",
    "destructive_confirmation_required": "Bevestig iedere destructieve stap van het plan afzonderlijk.",
    "local_profile_deleted": "Dit lokale profiel is verwijderd.",
    "invalid_request": "De aanvraag is onvolledig of ongeldig.",
    "invalid_quota_budget": "Vul een zoeklimiet van 1–100 en een eenhedenlimiet van 1–10.000 in.",
    "request_rejected": "De aanvraag kon niet worden verwerkt. Open het paneel opnieuw om het nogmaals te proberen.",
    "internal_error": "Er is een interne fout opgetreden. Bekijk de add-onlogs voor de diagnosecode.",
}
LINK_FEEDBACK = {
    "device_started": "Open Google en voer de koppelcode in.",
    "authorization_pending": ADMIN_ERRORS["authorization_pending"],
    "slow_down": "Google vraagt om langer te wachten. Controleer de toestemming straks opnieuw.",
    "oauth_unavailable": "De toestemming kon nog niet worden gecontroleerd. Probeer het straks opnieuw.",
    "linked": "Het YouTube-account is gekoppeld.",
}
LINK_ERROR_STATUS = {
    "oauth_configuration_required": 400, "invalid_id": 400, "needs_auth": 400,
    "role_immutable": 409, "device_flow_limit": 429,
    "oauth_dns_failed": 503, "oauth_connect_failed": 503, "oauth_timeout": 504,
    "oauth_tls_failed": 502, "oauth_protocol_error": 502,
    "oauth_response_unreadable": 502, "oauth_response_invalid": 502,
    "oauth_invalid_client": 400, "oauth_unauthorized_client": 400,
    "oauth_invalid_scope": 400, "oauth_invalid_request": 400,
    "oauth_restricted_client": 403, "access_denied": 403,
    "admin_policy_enforced": 403, "org_internal": 403,
    "oauth_rate_limited": 503, "oauth_provider_4xx": 502, "oauth_provider_5xx": 502,
    "authorization_pending": 502, "expired_token": 410, "invalid_grant": 400,
    "needs_channel": 400, "channel_identity_ambiguous": 409, "channel_mismatch": 409,
    "channel_already_linked": 409, "unexpected_oauth_scope": 502,
    "invalid_text": 502, "invalid_integer": 502, "grant_save_failed": 500,
    "provider_forbidden": 403, "provider_response_invalid": 502, "provider_unavailable": 503,
    "provider_quota": 429, "local_quota_exhausted": 429, "provider_rejected": 502, "not_found": 404,
}
LINK_NEXT_STEP = {
    "form_read": "Open het beheerpanel opnieuw via Home Assistant en klik opnieuw op Koppelen.",
    "device_request": "Controleer de melding en start daarna opnieuw een koppeling.",
    "waiting": "Vraag met Koppelen een nieuwe Google-koppelcode aan.",
    "token_poll": "Controleer uw toestemming bij Google. Start zo nodig een nieuwe koppeling.",
    "token_validate": "De ontvangen toestemming kon niet worden verwerkt. Start opnieuw en kies het bedoelde account.",
    "channel_check": "Controleer bij YouTube of het gekozen Google-account toegang heeft tot het bedoelde kanaal.",
    "save": "Controleer de opslagruimte en de koppelstatus. Probeer opnieuw als het account nog niet gekoppeld is.",
}
LINK_ERROR_MESSAGES = {
    "unknown_role": "Kies Oud account lezen of Premium-account beheren.",
    "invalid_form": "Het koppelingsformulier kon niet worden gelezen.",
    "invalid_content_length": "De lengte van het formulier is ongeldig.",
    "incomplete_request": "Het formulier kwam onvolledig aan.",
    "upload_timeout": "Het formulier kwam niet op tijd aan.",
    "invalid_text": "Google gaf een ongeldig tekstveld terug.",
    "invalid_integer": "Google gaf een ongeldig getal terug.",
    "grant_save_failed": "De add-on kon het opslaan van de koppeling niet bevestigen.",
    "provider_forbidden": "YouTube heeft de kanaalcontrole geweigerd.",
    "provider_response_invalid": "YouTube gaf ongeldige kanaalgegevens terug.",
    "provider_unavailable": "De YouTube-kanaalcontrole is tijdelijk niet beschikbaar.",
    "provider_quota": "YouTube laat de kanaalcontrole momenteel niet toe wegens een limiet.",
    "local_quota_exhausted": "Het lokale YouTube-dagbudget is opgebruikt.",
    "provider_rejected": "YouTube heeft de kanaalcontrole geweigerd.",
    "not_found": "Het YouTube-kanaal kon niet worden gevonden.",
}
LINK_CODE_NEXT_STEP = {
    ("device_request", "oauth_dns_failed"): "Controleer de internetverbinding en DNS van de Pi 4 en probeer opnieuw.",
    ("device_request", "oauth_connect_failed"): "Controleer de internetverbinding van de Pi 4 en probeer opnieuw.",
    ("device_request", "oauth_tls_failed"): "Controleer de systeemtijd op de Pi 4. Deel de referentie als de fout blijft.",
    ("device_request", "oauth_invalid_client"): "Controleer de ingestelde OAuth-client voordat u opnieuw koppelt.",
    ("token_poll", "oauth_invalid_client"): "Vervang de OAuth-clientgegevens onder Google-project als er nog geen account gekoppeld is. Gebruik het ID en geheim van dezelfde client voor tv-apparaten en apparaten met beperkte invoer en start een nieuwe koppeling.",
    ("device_request", "oauth_unauthorized_client"): "Controleer of de ingestelde OAuth-client Device Flow toestaat.",
    ("channel_check", "provider_response_invalid"): "Probeer opnieuw te koppelen. Deel de referentie als de fout blijft.",
    ("channel_check", "local_quota_exhausted"): "Wacht tot het lokale dagbudget weer beschikbaar is en koppel opnieuw.",
}
LINK_FORM_ERRORS = {"invalid_content_length", "body_limit", "incomplete_request", "upload_timeout"}


def link_alert(diagnostic):
    code = diagnostic.code
    message = LINK_ERROR_MESSAGES.get(code, ADMIN_ERRORS.get(code, ADMIN_ERRORS["request_rejected"]))
    step = LINK_CODE_NEXT_STEP.get((diagnostic.stage, code), LINK_NEXT_STEP[diagnostic.stage])
    http = f' · Google HTTP {diagnostic.http}' if diagnostic.http is not None else ""
    return (f'<p role="alert">{escape(message)} {escape(step)} <code>{escape(code)}</code>{http} '
            f'· Referentie <code>{escape(diagnostic.ref)}</code></p>')


ADMIN_REFERRER_POLICY = admin_ui.REFERRER_POLICY
MCP_SETTINGS_QUERY = "view=mcphub"

class AdminHandler(Handler):
    # Preserve the real Origin for HTTPS form POSTs without sending the ingress path as Referer.
    referrer_policy = ADMIN_REFERRER_POLICY

    def error_response(self, code, reason, **payload):
        safe_reason = reason if reason in ADMIN_ERRORS else "request_rejected"
        print(f"YOUTUBE_MCP stage=admin code={safe_reason}", file=sys.stderr)
        media_type = getattr(self, "headers", {}).get("Content-Type", "").partition(";")[0].strip().lower()
        if media_type == "application/octet-stream":
            super().error_response(code, safe_reason, **payload)
            return
        self.error_page(code, safe_reason)

    def error_page(self, code, reason, *, diagnostic=None, restart=False):
        nonce = secrets.token_urlsafe(24)
        body = link_alert(diagnostic) if diagnostic else f'<p role="alert">{escape(ADMIN_ERRORS[reason])}</p>'
        if restart:
            body += '<p><a href="">Open het beheerpanel om opnieuw te koppelen</a></p>'
        document = (admin_ui.page_start(nonce) + '<main class="workspace"><div class="card single">'
                    '<h2>Aanvraag geweigerd</h2>' + body + '</div></main></body></html>')
        self.reply(code, document, html=True, extra=(admin_ui.policy(nonce, forms=False),))

    def dispatch(self):
        srv = self.server
        if self.client_address[0] != srv.peer:
            return self.error_response(403, "untrusted_peer")
        # Forwarded hosts and prefixes are not used to establish identity or build URLs.
        host = self.header("Host")
        if (srv.origin and host not in srv.hosts) or (not srv.origin and not canonical_browser_host(host)):
            return self.error_response(403, "invalid_host")
        if self.header("Authorization") is not None:
            return self.error_response(403, "authorization_header")
        origin = self.header("Origin")
        if origin == "null":
            return self.error_response(403, "origin_null")
        if origin is not None and not srv.origin:
            try:
                origin_host(origin)
            except OptionsError:
                return self.error_response(403, "origin_malformed")
            if origin != "https://" + host or (
                self.command == "POST" and self.header("Sec-Fetch-Site") != "same-origin"
            ):
                return self.error_response(403, "origin_foreign")
        elif origin is not None and origin != srv.origin:
            try:
                # HTTP origins can be classified as foreign but can never pass the HTTPS boundary.
                origin_host(origin, allow_http=True)
            except OptionsError:
                return self.error_response(403, "origin_malformed")
            return self.error_response(403, "origin_foreign")
        if self.command == "POST" and origin is None:
            return self.error_response(403, "missing_origin")
        if self.path not in ("/", "/?", f"/?{MCP_SETTINGS_QUERY}"):
            return self.error_response(404, "invalid_path")
        if self.command not in {"GET", "POST"}:
            return self.error_response(405, "method_not_allowed")
        cookies = SimpleCookie()
        try:
            cookies.load(self.header("Cookie") or "")
        except CookieError:
            raise Problem("invalid_cookie") from None
        uid = cookies["ymcp_admin"].value if "ymcp_admin" in cookies else None
        self.subject = self.ingress_subject()
        session_origin = origin or srv.origin or f"https://{host}"
        session = srv.sessions.get(uid, subject=self.subject, origin=session_origin)
        if self.command == "GET":
            if session and session[1]:
                self.page(*session, owner=uid)
            elif self.subject is not None and self.first_setup_needed():
                if session:
                    srv.sessions.drop(uid)
                new, nonce = srv.sessions.create(authenticated=True, subject=self.subject, origin=session_origin)
                self.page(nonce, True, owner=new, extra=(cookie(new),))
            elif session:
                self.page(*session, owner=uid)
            else:
                new, nonce = srv.sessions.create()
                self.page(nonce, False, signed_out=uid is not None, extra=(cookie(new),))
            return
        if not session:
            raise Problem("csrf")
        nonce, authenticated = session
        content_type = (self.header("Content-Type") or "").split(";")[0].strip().lower()
        if content_type == "application/octet-stream":
            if not authenticated or not self._csrf(nonce, self.header("X-CSRF-Token") or ""):
                raise Problem("csrf")
            profile = identifier(self.header("X-Takeout-Profile"))
            data = self.body(MAX_UPLOAD)
            with srv.tools.lock:
                self._profile_exists(profile, for_local_use=True)
                result = srv.tools.takeout.stage(profile, data, self.header("X-Takeout-Kind"))
            self.reply(200, result)
            return
        if content_type != "application/x-www-form-urlencoded":
            return self.error_response(415, "unsupported_media_type")
        try:
            fields = parse_qs(self.body(8192).decode(), keep_blank_values=True, strict_parsing=True,
                              max_num_fields=40, errors="strict")
        except (Problem, ValueError, TimeoutError) as exc:
            # An unreadable form can only receive a standalone error; it never reaches an action.
            if authenticated:
                reason = "upload_timeout" if isinstance(exc, TimeoutError) else "invalid_form"
                if isinstance(exc, Problem) and exc.code in LINK_FORM_ERRORS:
                    reason = exc.code
                return self.form_error(uid, reason)
            raise
        values = {key: vals[0] for key,vals in fields.items() if len(vals) == 1}
        if not self._csrf(nonce, values.get("csrf", "")):
            raise Problem("csrf")
        operation = values.get("action")
        if operation in {"login", "ingress_login"} and not authenticated:
            if operation == "ingress_login":
                if self.subject is None:
                    raise Problem("csrf")
            elif not hmac.compare_digest(values.get("admin_key", "").encode(), srv.sessions.key):
                srv.sessions.drop(uid)
                raise Problem("invalid_admin_key")
            srv.sessions.drop(uid)
            new, nonce = srv.sessions.create(authenticated=True, subject=self.subject, origin=origin)
            self.page(nonce, True, owner=new, extra=(cookie(new),))
            return
        if not authenticated:
            raise Problem("csrf")
        if operation is None:
            return self.form_error(uid, "invalid_form")
        if operation == "logout":
            srv.sessions.drop(uid)
            new, nonce = srv.sessions.create()
            self.page(nonce, False, signed_out=True, extra=(cookie(new),))
            return
        if operation in {"start_device", "poll_device"}:
            return self.link_action(uid, nonce, operation, values)
        if operation in {"pair_mcp", "rotate_mcp"}:
            return self.pair_mcp(uid, operation, values)
        if operation in {"enable_mcp_writes", "disable_mcp_writes"}:
            self.set_mcp_writes(uid, operation == "enable_mcp_writes")
            return self.page(nonce, True, owner=uid, result={"status": "managed_policy_saved"})
        if operation == "set_oauth_project":
            self.set_oauth_project(uid, values)
            return self.page(nonce, True, owner=uid, result={"status": "oauth_project_saved"},
                             initial_tab="overzicht" if values.get("return_tab") == "overzicht" else "geavanceerd")
        with srv.tools.lock:
            if operation == "set_quota_budgets":
                self.set_quota_budgets(values)
                result = {"status": "quota_budgets_saved"}
            else:
                result = self.action(operation, values, fields)
        self.page(nonce, True, owner=uid, result=result)

    def first_setup_needed(self):
        srv = self.server
        installation = getattr(srv, "installation", None)
        if installation is None:
            return False
        with srv.tools.lock:
            data = installation.data
            if data.get("setup_grandfathered", False):
                return False
            accounts = srv.tools.list_accounts()["accounts"]
            # Recovery plus an active grant identifies a configured legacy installation.
            if accounts and (installation.path.parent / RECOVERY).exists():
                return False
            first_setup_complete = (
                data.get("google_client_id") and data.get("google_client_secret")
                and any(account["role"] == "TARGET"
                        and account["account_id"] == data.get("managed_account")
                        and account["channel_id"] == data.get("managed_channel")
                        for account in accounts)
            )
            return not first_setup_complete

    def ingress_subject(self):
        srv = self.server
        if not getattr(srv, "ingress_bootstrap", False):
            return None
        uid = self.header("X-Remote-User-Id")
        groups = self.header("X-Remote-User-Groups")
        if (not uid or not re.fullmatch(r"[a-f0-9]{32}", uid) or not groups or len(groups) > 1024
                or "system-admin" not in groups.split(",") or not supervisor_attested()):
            return None
        return hmac.digest(srv.sessions.key, uid.encode(), "sha256")

    def pair_mcp(self, owner, operation, values):
        srv = self.server
        installation = getattr(srv, "installation", None)
        if installation is None:
            raise Problem("invalid_admin_operation")
        with srv.tools.lock, srv.sessions.device_flows(owner):
            channel = installation.data.get("managed_channel")
            current = installation.data.get("managed_account")
            account = identifier(values.get("account_id") or current)
            target = srv.tools.plans.target(account)
            selected = target["channel_id"]
            if len([row for row in srv.tools.accounts.list()
                    if row["role"] == "TARGET" and row["channel_id"] == selected]) != 1:
                raise Problem("managed_target_unavailable")
            if operation == "pair_mcp":
                if current is None:
                    installation.update(managed_channel=selected, managed_account=account)
                elif (current, channel) != (account, selected):
                    raise Problem("managed_target_changed")
            else:
                changed = (current, channel) != (account, selected)
                permitted = not changed and installation.data.get("managed_writes", False)
                installation.update(managed_channel=selected, managed_account=account,
                                    managed_token=secrets.token_urlsafe(48), managed_writes=permitted)
                srv.tools.plans.managed_writes = permitted
            srv.mcp.paired_auth = paired_auth(installation)
            key = installation.data["managed_token"]
            # Keep the browser’s Ingress path and change the query to force a new GET.
            # A fragment-only navigation would stay on the page displaying the key.
            return_query = "" if self.path == f"/?{MCP_SETTINGS_QUERY}" else MCP_SETTINGS_QUERY
            nonce = secrets.token_urlsafe(24)
            body = (admin_ui.page_start(nonce) + '<main class="workspace"><div class="card single">'
                    '<h2>MCPHub koppelen</h2>'
                    '<p>Gebruik deze Bearer in het persoonlijke credentialveld van je ene YouTube MCP-verbinding voor lezen en playlistbeheer.</p>'
                    + self.connector_fields() + self.copy_field("Bearer-waarde", "Bearer " + key) +
                    '<p>De Bearer verschijnt in deze beveiligde respons.</p>'
                    f'<p><a href="?{return_query}#mcphub-instellingen">Terug naar MCPHub-instellingen</a></p>'
                    '</div></main></body></html>')
            self.reply(200, body, html=True, extra=(admin_ui.policy(nonce, forms=False),))

    @staticmethod
    def copy_field(label, value):
        return f'<p><label>{escape(label)} <input value="{escape(value, quote=True)}" readonly></label></p>'

    def connector_fields(self):
        fields = (
            ("Server-URL", self.server.endpoint), ("Transport", "streamable-http"),
            ("Zichtbaarheid", "private"), ("Credentialtype", "headers"), ("Headernaam", "Authorization"),
        )
        return '<div class="two-up connector-fields">' + "".join(
            self.copy_field(label, value) for label, value in fields
        ) + '</div>'

    def set_mcp_writes(self, owner, enabled):
        srv = self.server
        installation = getattr(srv, "installation", None)
        if installation is None:
            raise Problem("invalid_admin_operation")
        with srv.tools.lock, srv.sessions.device_flows(owner):
            if not installation.data.get("managed_channel"):
                raise Problem("managed_target_unavailable")
            if enabled:
                account = srv.tools.plans.target(installation.data["managed_account"])
                if account["channel_id"] != installation.data["managed_channel"]:
                    raise Problem("managed_target_changed")
            installation.update(managed_writes=enabled)
            srv.tools.plans.managed_writes = enabled

    def set_quota_budgets(self, values):
        srv = self.server
        installation = getattr(srv, "installation", None)
        if installation is None:
            raise Problem("invalid_admin_operation")
        budgets = {}
        for field, maximum in QUOTA_LIMITS.items():
            value = values.get(field, "")
            if not re.fullmatch(r"[0-9]{1,5}", value) or not 1 <= int(value) <= maximum:
                raise Problem("invalid_quota_budget")
            budgets[field] = int(value)
        installation.update(haos_options={**installation.data["haos_options"], **budgets})
        srv.tools.store.budgets = {"search": budgets["search_budget"], "units": budgets["unit_budget"]}

    def set_oauth_project(self, owner, values):
        srv = self.server
        installation = getattr(srv, "installation", None)
        if installation is None:
            raise Problem("invalid_admin_operation")
        client_id, client_secret = values.get("oauth_client_id"), values.get("oauth_client_secret")
        if any(not isinstance(value, str) or not re.fullmatch(r"[!-~]{1,512}", value)
               for value in (client_id, client_secret)):
            raise Problem("invalid_oauth_project")
        accounts = srv.tools.accounts
        with srv.tools.lock, accounts.device_lock, srv.sessions.device_flows(owner) as (flows, _):
            if not accounts.oauth_project_editable():
                raise Problem("oauth_project_locked")
            installation.update(google_client_id=client_id, google_client_secret=client_secret)
            accounts.client_secret = client_secret
            accounts.client_id = client_id
            flows.clear()

    def form_error(self, owner, reason):
        with self.server.sessions.device_flows(owner):
            diagnostic = LinkAttempt("unknown").event("form_read", "error", reason)
            return self.error_page(413 if reason == "body_limit" else 400, reason,
                                   diagnostic=diagnostic, restart=True)

    def link_action(self, owner, csrf, operation, values):
        tools, sessions = self.server.tools, self.server.sessions
        try:
            if operation == "start_device":
                role = values.get("role")
                if role not in SCOPES:
                    return self.form_error(owner, "unknown_role")
                account = values.get("account_id", "").strip() or None
                sessions.start_link(owner, role, account, lambda: self.start_link(owner, role, account))
                linked = None
            else:
                with tools.lock:
                    flow_id = values.get("flow_id")
                    result = tools.accounts.poll(flow_id, sessions=sessions, owner=owner)
                    linked = (result["role"], result["ref"]) if result["status"] == "linked" else None
        except LinkProblem as exc:
            diagnostic = exc.diagnostic
            status = LINK_ERROR_STATUS.get(exc.code, 500 if diagnostic.stage == "save" else 502)
            return self.page(csrf, True, owner=owner, link_error=diagnostic, status=status)
        except Problem as exc:
            if operation != "poll_device" or exc.code != "expired_token":
                raise
            with sessions.device_flows(owner):
                return self.error_page(410, "expired_token", restart=True)
        self.page(csrf, True, owner=owner, linked=linked)

    def start_link(self, owner, role, account):
        tools = self.server.tools
        with tools.lock:
            tools.accounts.start(role, account, sessions=self.server.sessions, owner=owner)

    @staticmethod
    def _csrf(expected, supplied):
        return hmac.compare_digest(expected.encode(), supplied.encode())

    def _profile_exists(self, uid, *, for_local_use=False):
        tools = self.server.tools
        if for_local_use and tools.store.profile_deleted(uid):
            raise Problem("local_profile_deleted")
        if uid not in tools.takeout.owners():
            tools.accounts.load(uid)

    def action(self, operation, values, fields):
        tools = self.server.tools
        if operation == "review":
            return tools.plans.preview(values.get("plan_id"))
        if operation == "approve":
            plan = tools.plans.approve(values.get("plan_id"), values.get("digest"),
                                       [int(value) for value in fields.get("confirm_step", [])])
            return {"status": plan["status"], "plan_id": plan["plan_id"]}
        if operation == "new_profile":
            return tools.takeout.new_profile()
        if operation == "preferences":
            account = identifier(values.get("profile"))
            self._profile_exists(account, for_local_use=True)
            return tools.takeout.preferences(account, [term for term in values.get("terms", "").splitlines() if term.strip()])
        if operation == "retry_revoke":
            return tools.accounts.retry_revoke(identifier(values.get("account_id")))
        if operation in {"forget", "revoke", "delete_local"} and values.get("confirm_forget") == "yes":
            account = identifier(values.get("account_id"))
            self._profile_exists(account)
            if operation == "delete_local":
                tools.store.forget_profile_plans(account)
                tools.takeout.forget(account)
                return {"status": "local_profile_deleted"}
            return tools.accounts.forget(account, revoke=operation == "revoke")
        raise Problem("invalid_admin_operation")

    def page(self, csrf, authenticated, *, owner=None, result=None, linked=None, link_error=None,
             signed_out=False, status=200, extra=(), initial_tab=None):
        args = {"result": result, "linked": linked, "link_error": link_error, "signed_out": signed_out,
                "status": status, "extra": extra,
                "initial_tab": initial_tab or ("geavanceerd" if result is not None else "overzicht")}
        if not authenticated:
            return self.render_page(csrf, None, (), {}, **args)
        tools, sessions = self.server.tools, self.server.sessions
        if self.command == "GET" and getattr(self.server, "installation", None):
            tools.accounts.backfill_target_name()
        with tools.lock:
            overview = {"accounts": tools.list_accounts()["accounts"], "local_profiles": tools.takeout.owners(),
                        "pending_google_revocations": tools.accounts.pending_revocations(),
                        "oauth_project_editable": tools.accounts.oauth_project_editable()}
            installation = getattr(self.server, "installation", None)
            config = installation.data if installation is not None else None
            quota = tools.store.quota() if installation is not None else None
            setup_needed = self.first_setup_needed()
        # Serialize emission of any user code with logout. No provider or tools lock is taken here.
        with sessions.device_flows(owner) as (flows, expired_roles):
            links = [] if link_error else [(uid, flow) for uid, flow in flows.items() if flow["owner"] == owner]
            self.render_page(csrf, overview, links, expired_roles, quota=quota, config=config,
                             setup_needed=setup_needed, **args)

    def render_page(self, csrf, overview, links, expired_roles, *, result, linked, link_error, signed_out, status,
                    extra, initial_tab, quota=None, config=None, setup_needed=False):
        nonce = secrets.token_urlsafe(24)

        def form(op, inputs, label):
            return '<form method="post">' + hidden("csrf", csrf) + hidden("action", op) + inputs + (
                f'<button type="submit">{escape(label)}</button></form>')

        if overview is None:
            document = [admin_ui.page_start(nonce), '<main class="workspace"><div class="card single"><h2>Aanmelden</h2>']
            if signed_out:
                document.append('<p role="status">Meld opnieuw aan om een nieuwe Google-koppeling te starten.</p>')
            if getattr(self, "subject", None):
                document.append(form("ingress_login", "", "Aanmelden met Home Assistant"))
            document.append(form("login", field("admin_key", placeholder="Beheersleutel", kind="password"), "Aanmelden"))
            document.append('</div></main>')
        else:
            topbar = admin_ui.navigation(initial_tab, form("logout", "", "Afmelden"))
            document = [admin_ui.page_start(nonce, initial_tab=initial_tab, navigation=topbar,
                                            post_response=self.command == "POST"),
                        '<main class="workspace">']
            if result is not None:
                message = ("Google-project opgeslagen. Eerdere koppelcodes zijn vervallen. Klik op Koppelen."
                           if result.get("status") == "oauth_project_saved" else "Actie verwerkt.")
                document.append(f'<p class="feedback" role="status">{message} <code>action_completed</code></p>')

            accounts = overview["accounts"]
            targets = [row for row in accounts if row["role"] == "TARGET"]
            binding = config.get("managed_account") if config else None
            channel = config.get("managed_channel") if config else None
            paired = next((row for row in targets if row["account_id"] == binding and row["channel_id"] == channel), None)
            overview_left = self.account_cards(form, accounts, links, expired_roles, linked, link_error, config is not None)
            overview_right, advanced_right = self.budget_cards(form, quota)
            advanced_left = self.advanced_controls(form, overview, result)
            wizard = ""
            if config is not None:
                overview_left += self.mcp_overview(config, paired)
                advanced_left = self.mcp_settings(form, config, paired, targets) + advanced_left
                advanced_right = self.google_project(form, config, overview["oauth_project_editable"]) + advanced_right
                if setup_needed:
                    wizard = self.setup_wizard(form, config, overview["oauth_project_editable"], targets, paired,
                                               any(flow["role"] == "TARGET" for _, flow in links))
            document.append(admin_ui.panel("overzicht", initial_tab, wizard +
                            self.columns(overview_left, overview_right)))
            document.append(admin_ui.panel("geavanceerd", initial_tab,
                            self.columns(advanced_left, advanced_right)))
            document.append('</main>')
            document.append(f'<script nonce="{nonce}">' + admin_ui.NAVIGATION + """
const form = document.querySelector('#upload form');
form.addEventListener('submit', async (event) => {
  event.preventDefault();
  const values = new FormData(form);
  const headers = {'Content-Type': 'application/octet-stream',
    'X-CSRF-Token': """ + canonical(csrf) + """, 'X-Takeout-Profile': values.get('profile')};
  if (values.get('kind')) headers['X-Takeout-Kind'] = values.get('kind');
  const output = document.getElementById('upload-result');
  try {
    const response = await fetch(window.location.href, {method: 'POST', headers, body: values.get('file')});
    output.textContent = await response.text();
  } catch {
    output.textContent = 'Upload mislukt.';
  }
});
""" + "</script>")
        document.append("</body></html>")
        self.reply(status, "".join(document), html=True, extra=(*extra, admin_ui.policy(nonce)))

    @staticmethod
    def columns(left, right):
        return f'<div class="columns"><div class="stack">{left}</div><div class="stack">{right}</div></div>'

    def account_cards(self, form, accounts, links, expired_roles, linked, link_error, installed):
        document = ['<div class="card"><h2>YouTube-accounts</h2><div class="account-list" id="youtube-accounts" tabindex="-1">']
        linked_roles = {account["role"] for account in accounts}
        roles = (("TARGET", "YouTube-account beheren"), ("SOURCE", "Ander account lezen (optioneel)"))
        if not installed:  # Existing panel callers without provisioning.
            roles = (("SOURCE", "Oud account lezen"), ("TARGET", "Premium-account beheren"))
        for role, title in roles:
            state = "Gekoppeld" if role in linked_roles else "Niet gekoppeld"
            state_html = (f'<p class="pill{" active" if role in linked_roles else ""}">{state}</p>'
                          if installed else f'<p>{state}</p>')
            document.append(f'<section><h2>{title}</h2>{state_html}')
            for account in accounts:
                if account["role"] == role:
                    label = account.get("channel_name", account["channel_id"])
                    document.append(f'<p class="channel">{escape(label)} <code>{escape(account["channel_id"])}</code></p>')
                    if installed:
                        document.append('<div class="secondary">' + form(
                            "start_device", hidden("role", role) + hidden("account_id", account["account_id"]),
                            "Herkoppelen") + '</div>')
            if linked and linked[0] == role:
                document.append(f'<p role="status">{escape(LINK_FEEDBACK["linked"])} <code>linked</code> '
                                f'· Referentie <code>{escape(linked[1])}</code></p>')
            if link_error and link_error.role == role:
                document.append(link_alert(link_error))
            expired = expired_roles.get(role)
            if expired and expired != link_error:
                document.append('<p role="status">Een Google-koppelcode is verlopen. '
                                'Klik op Koppelen om opnieuw te beginnen. <code>expired_token</code> '
                                f'· Referentie <code>{escape(expired.ref)}</code></p>')
            for flow_id, flow in links:
                if flow["role"] != role:
                    continue
                code = flow["status"]
                url = escape(flow["verification_url"], quote=True)
                user_code = escape(flow["user_code"])
                wait = math.ceil(flow["next"] - self.server.sessions.now())
                document.append('<p>Koppeling bezig</p>')
                if flow["account"]:
                    document.append(f'<p>Herkoppelen van account {escape(flow["account"])}</p>')
                ref = escape(flow["attempt"].ref)
                document.append(f'<div role="status"><p>{escape(LINK_FEEDBACK[code])} <code>{code}</code> '
                                f'· Referentie <code>{ref}</code></p>'
                                f'<p><a href="{url}" target="_blank" rel="noopener noreferrer">'
                                f'Open Google-verificatie</a> · Koppelcode <strong>{user_code}</strong></p>')
                if wait > 0:
                    document.append(f'<p>Wacht {wait} seconden voordat u de toestemming controleert.</p>')
                document.append(form("poll_device", hidden("flow_id", flow_id), "Controleer toestemming") + '</div>')
            if not installed or role not in linked_roles:
                document.append(form("start_device", hidden("role", role), "Koppelen"))
            document.append('</section>')
        return "".join(document) + '</div></div>'

    @staticmethod
    def pill(label, active):
        return f'<span class="pill{" active" if active else ""}">{label}</span>'

    @staticmethod
    def channel_text(paired):
        if paired is None:
            return "Nog niet gekoppeld"
        label = paired.get("channel_name", paired["channel_id"])
        return f'{escape(label)} <code>{escape(paired["channel_id"])}</code>'

    def mcp_overview(self, config, paired):
        allowed = config.get("managed_writes", False)
        legacy_feedback = ""
        if config.get("legacy_managed_error"):
            reason = escape(config["legacy_managed_error"])
            legacy_feedback = ('<p role="status">Oude afgeschermde verbinding niet beschikbaar '
                               f'<code>managed_unavailable</code> · <code>{reason}</code></p>')
        return ('<div class="card"><div class="card-heading"><h2>MCPHub privéverbinding</h2>'
                '<a class="button-link" href="#mcphub-instellingen">Beheren</a></div>'
                + self.copy_field("Server-URL", self.server.endpoint)
                + '<div class="two-up"><div><h3>Schrijftoestemming</h3>'
                + self.pill("Aan" if allowed else "Uit", allowed)
                + f'<p>{"Privéplaylists schrijven" if allowed else "Alleen lezen"}</p></div>'
                f'<div><h3>Schrijfkanaal</h3><p class="channel">{self.channel_text(paired)}</p></div></div>'
                + legacy_feedback + '</div>')

    @staticmethod
    def target_select(targets, current):
        options = "".join(
            f'<option value="{escape(row["account_id"], quote=True)}"'
            f'{" selected" if row["account_id"] == current else ""}>'
            f'{escape(row.get("channel_name", row["channel_id"]))}</option>' for row in targets
        )
        return '<label>Schrijfkanaal <select name="account_id">' + options + '</select></label>'

    def mcp_settings(self, form, config, paired, targets):
        current = config.get("managed_account")
        document = ['<section class="card" id="mcphub-instellingen" tabindex="-1"><h2>MCPHub-instellingen</h2>',
                    self.connector_fields(), f'<p>Schrijfkanaal · {self.channel_text(paired)}</p>']
        if current:
            allowed = config.get("managed_writes", False)
            document.append('<p>MCPHub-sleutel <span aria-label="Afgeschermd">••••••••</span></p>')
            document.append(f'<p>Schrijftoestemming voor deze connector staat {"aan" if allowed else "uit"}.</p>')
            document.append(form("disable_mcp_writes" if allowed else "enable_mcp_writes", "",
                                 "Privéplaylists schrijven uitschakelen" if allowed else
                                 "Deze connector toestaan privéplaylists te schrijven"))
            document.append('<div class="stack" role="group" aria-label="MCPHub koppelen">')
            document.append(form("pair_mcp", hidden("account_id", current), "MCPHub-sleutel tonen"))
            if targets:
                document.append(form("rotate_mcp", self.target_select(targets, current), "Sleutel vernieuwen"))
            document.append('</div>')
        elif targets:
            document.append('<p>MCPHub-sleutel nog niet gekoppeld.</p>')
            document.append(form("pair_mcp", self.target_select(targets, current), "MCPHub koppelen"))
        else:
            document.append('<p>Koppel eerst het YouTube-account dat je wilt beheren.</p>')
        document.append('<p>Chatgoedkeuring is niet gekoppeld.</p></section>')
        return "".join(document)

    @staticmethod
    def oauth_fields(form, client_id, *, wizard=False):
        inputs = field("oauth_client_id", placeholder="OAuth-client-ID") + field(
            "oauth_client_secret", placeholder="OAuth-clientgeheim", kind="password"
        )
        if wizard:
            inputs += hidden("return_tab", "overzicht")
        return form("set_oauth_project", inputs,
                    "OAuth-clientgegevens vervangen" if client_id else "Google-project opslaan")

    def google_project(self, form, config, editable):
        client_id = config.get("google_client_id")
        document = ['<div class="card"><h2>Google-project</h2>']
        if client_id:
            document.append(self.copy_field("Ingesteld OAuth-client-ID", client_id))
        else:
            document.append('<p>OAuth-client-ID nog niet ingesteld.</p>')
        if config.get("google_client_secret"):
            document.append('<p>OAuth-clientgeheim <span aria-label="Afgeschermd">••••••••</span></p>')
        if editable:
            document.append(self.oauth_fields(form, client_id))
        else:
            document.append('<p>OAuth-clientgegevens zijn vergrendeld omdat er gekoppelde accountgegevens zijn.</p>')
        return "".join(document) + '</div>'

    def setup_wizard(self, form, config, editable, targets, paired, target_flow):
        oauth_ready = config.get("google_client_id") and config.get("google_client_secret")
        step = 1 if not oauth_ready else 2 if not targets else 3
        steps = "".join(
            ('<li aria-current="step">' if index == step else '<li>') +
            f'<span class="step-number">{index}.</span> {title}</li>'
            for index, title in enumerate(("Google-project", "YouTube-account beheren", "MCPHub koppelen"), 1)
        )
        document = ['<div class="card wizard"><h2>Eerste inrichting</h2><ol class="step-list">', steps, '</ol>']
        if step == 1 and editable:
            document.append('<p>Gebruik OAuth-clientgegevens voor tv-apparaten en apparaten met beperkte invoer.</p>')
            document.append(self.oauth_fields(form, config.get("google_client_id"), wizard=True))
        elif step == 1:
            document.append('<p>Controleer het vergrendelde OAuth-project bij <a href="#geavanceerd">Geavanceerd</a>.</p>')
        elif step == 2:
            if target_flow:
                document.append('<a href="#youtube-accounts">Ga naar de lopende Google-koppeling</a>')
            else:
                document.append('<p>Koppel je beheeraccount en geef toestemming bij Google.</p>')
                document.append(form("start_device", hidden("role", "TARGET"), "Koppelen"))
        elif paired is None and not config.get("managed_account"):
            document.append(form("pair_mcp", self.target_select(targets, None), "MCPHub koppelen"))
        else:
            document.append('<a href="#mcphub-instellingen">Controleer de MCPHub-koppeling</a>')
        return "".join(document) + '</div>'

    @staticmethod
    def budget_cards(form, quota):
        if quota is None:
            return "", ""
        meters = ['<div class="card"><h2>Lokaal dagbudget</h2>']
        limits = []
        for bucket, name, label in (("units", "unit_budget", "API-eenheden"),
                                    ("search", "search_budget", "Zoekopdrachten")):
            usage = quota["buckets"][bucket]
            budget, used = usage["budget"], usage["used"]
            meters.append(f'<div class="metric"><h3>{label}</h3>'
                          f'<progress aria-label="{label}" value="{used}" max="{budget}"></progress>'
                          f'<p>Limiet {budget} · Verbruik {used} · Saldo {max(0, budget - used)}</p></div>')
            limits.append(f'<label>Limiet {label} <input type="number" name="{name}" '
                          f'min="1" max="{QUOTA_LIMITS[name]}" value="{budget}" required></label>')
        meters.append('<p class="reset-zone">Reset dagelijks om 00:00 in America/Los_Angeles.</p></div>')
        settings = '<div class="card"><h2>Daglimieten</h2>' + form(
            "set_quota_budgets", "".join(limits), "Limieten opslaan"
        ) + '</div>'
        return "".join(meters), settings

    @staticmethod
    def advanced_controls(form, overview, result):
        document = []
        document.append('<details class="card diagnosis"><summary>Accounts en lokale profielen</summary><pre>'
                        + escape(canonical(overview)) + '</pre></details>')
        document.append('<div class="card"><h2>Herkoppelen op Account-ID</h2>')
        document.append(form("start_device", '<select name="role" aria-label="Accountrol"><option>SOURCE</option><option>TARGET</option></select>'
                             + field("account_id", placeholder="Account-ID voor herkoppeling", required=False), "Herkoppelen"))
        document.append('</div><div class="card"><h2>Takeout en lokale profielen</h2>')
        document.append(form("new_profile", "", "Maak lokaal Takeout-profiel"))
        document.append(form("preferences", field("profile", placeholder="Profiel-ID") +
                             '<textarea name="terms" aria-label="Voorkeuren" placeholder="Eén voorkeur per regel"></textarea>', "Bewaar voorkeuren"))
        document.append('<div id="upload"><form method="post">' + field("profile", placeholder="Profiel-ID") +
            '<select name="kind" aria-label="Takeout-formaat"><option value="">ZIP</option><option value="watch">Kijkgeschiedenis</option>'
            '<option value="search">Zoekgeschiedenis</option></select><input name="file" type="file" aria-label="Takeout-bestand" required>'
            '<button type="submit">Upload</button></form></div><pre id="upload-result" role="status"></pre></div>')
        document.append('<div class="card"><h2>Goedkeuring en gegevensbeheer</h2>')
        document.append(form("review", field("plan_id", placeholder="Plan-ID"), "Bekijk plan"))
        controls = field("account_id", placeholder="Account- of profiel-ID") + (
            '<label><input type="checkbox" name="confirm_forget" value="yes" required>Bevestig</label>')
        document.append(form("revoke", controls, "Trek Google-toegang in en wis API-data"))
        document.append(form("retry_revoke", field("account_id", placeholder="Wachtende account-ID"),
                             "Probeer Google-intrekking opnieuw"))
        document.append(form("forget", controls, "Vergeet lokaal opgeslagen Google-toegang en API-data"))
        document.append(form("delete_local", controls, "Wis lokale Takeout-data en profiel"))
        document.append('</div>')
        if result is not None:
            document.append('<div class="card"><h2>Resultaat</h2><pre role="status">' + escape(json.dumps(result, indent=2, ensure_ascii=True)) + '</pre>')
            if result.get("status") == "pending" and "steps" in result:
                required_steps = "".join(
                    f'<label><input type="checkbox" name="confirm_step" value="{index}" required>'
                    f'Bevestig verwijderen voor stap {index+1}</label>'
                    for index, step in enumerate(result["steps"]) if step["action"] in DESTRUCTIVE)
                label = (f"Keur alle {len(result['steps'])} stappen goed"
                         if result["kind"] == PLAYLIST_BATCH else "Keur exact plan goed")
                document.append(form("approve", hidden("plan_id", result["plan_id"]) +
                                     hidden("digest", result["digest"]) + required_steps, label))
            document.append('</div>')
        return "".join(document)


def read_configuration_file(path, kind, maximum):
    try:
        with path.open("rb") as file:
            data = file.read(maximum + 1)
    except FileNotFoundError:
        raise OptionsError(f"missing_{kind}_file") from None
    except OSError:
        raise OptionsError(f"unreadable_{kind}_file") from None
    if len(data) > maximum:
        raise OptionsError(f"{kind}_file_too_large")
    return data


def private_ssl_file(root, filename, kind, maximum):
    if not isinstance(filename, str) or not filename.strip() or "\0" in filename:
        raise OptionsError(f"invalid_{kind}_filename")
    try:
        path = (root / filename).resolve()
    except (OSError, RuntimeError, ValueError):
        raise OptionsError(f"unsafe_{kind}_file") from None
    if not path.is_relative_to(root):
        raise OptionsError(f"unsafe_{kind}_file")
    try:
        mode = path.stat().st_mode
    except FileNotFoundError:
        raise OptionsError(f"missing_{kind}_file") from None
    except OSError:
        raise OptionsError(f"unreadable_{kind}_file") from None
    if not stat.S_ISREG(mode):
        raise OptionsError(f"unsafe_{kind}_file")
    if mode & 0o077:
        raise OptionsError(f"{kind}_file_permissions")
    return read_configuration_file(path, kind, maximum)


def managed_ssl_file(root, filename):
    if not isinstance(filename, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\.json", filename):
        raise OptionsError("invalid_managed_secrets_filename")
    try:
        fd = os.open(root / filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as file:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise OptionsError("unsafe_managed_secrets_file")
            if info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o600:
                raise OptionsError("managed_secrets_file_permissions")
            data = file.read(8193)
    except FileNotFoundError:
        raise OptionsError("missing_managed_secrets_file") from None
    except OSError:
        raise OptionsError("unreadable_managed_secrets_file") from None
    if len(data) > 8192:
        raise OptionsError("managed_secrets_file_too_large")
    return configuration_object(data, "managed_secrets")


def configuration_object(data, kind):
    try:
        value = decode(data)
    except (ValueError, RecursionError):
        raise OptionsError(f"invalid_{kind}_json") from None
    if not isinstance(value, dict):
        raise OptionsError(f"invalid_{kind}_json")
    return value


def option_integer(options, field, default, low, high):
    try:
        return integer(options.get(field, default), low, high)
    except Problem:
        raise OptionsError(f"invalid_{field}") from None


def origin_host(value, *, allow_http=False):
    if (not isinstance(value, str) or not value or "\\" in value or "*" in value
        or any(char.isspace() or ord(char) < 33 or ord(char) == 127 for char in value)):
        raise OptionsError("invalid_admin_origin")
    try:
        origin = urlsplit(value)
        allowed_schemes = ("http", "https") if allow_http else ("https",)
        if (origin.scheme not in allowed_schemes or not origin.hostname or origin.username is not None
            or origin.password is not None
            or not re.fullmatch(r"(?:\[[^\]]+\]|[^:\[\]]+)(?::[0-9]+)?", origin.netloc)
            or origin.port == 0 or value != f"{origin.scheme}://{origin.netloc}"):
            raise ValueError
    except ValueError:
        raise OptionsError("invalid_admin_origin") from None
    return origin.netloc


def canonical_browser_host(host):
    if not isinstance(host, str) or not re.fullmatch(r"[a-z0-9.:[\]-]{1,260}", host):
        return False
    origin = "https://" + host
    try:
        origin_host(origin)
        parts = urlsplit(origin)
        name = parts.hostname
        port = parts.port
    except (OptionsError, ValueError):
        return False
    try:
        ip = ip_address(name)
    except ValueError:
        labels = name.split(".")
        if len(name) > 253 or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                                      for label in labels):
            return False
        if re.fullmatch(r"(?:[0-9]+|0x[0-9a-f]*)", labels[-1]):
            return False
        canonical_host = name
    else:
        canonical_host = f"[{ip}]" if ip.version == 6 else str(ip)
    if port is not None:
        canonical_host += f":{port}"
    return host == canonical_host


def public_settings(root):
    options = configuration_object(read_configuration_file(root / "options.json", "options", 32768), "options")
    if type(options.get("ingress_bootstrap", True)) is not bool:
        raise OptionsError("invalid_ingress_bootstrap")
    return options


def mcp_port(options):
    port = option_integer(options, "mcp_port", PORT, 1024, 65535)
    if port == ADMIN_PORT:
        raise OptionsError("port_conflict")
    return port


def settings(root, ssl_root=Path("/ssl"), *, strict_managed=True):
    options = public_settings(root)
    port = mcp_port(options)
    for field in HAOS_FLAGS:
        if type(options.get(field, False)) is not bool:
            raise OptionsError(f"invalid_{field}")
    for field, maximum in QUOTA_LIMITS.items():
        option_integer(options, field, maximum, 1, maximum)
    return legacy_settings(options, port, ssl_root, strict_managed=strict_managed)


def legacy_settings(options, port, ssl_root, *, strict_managed, allow_empty_origin=False):
    raw_origin = options.get("admin_origin")
    admin_host = None if allow_empty_origin and raw_origin == "" else origin_host(raw_origin)
    try:
        cert_root = ssl_root.resolve(strict=True)
        ssl_mode = cert_root.stat().st_mode
    except FileNotFoundError:
        raise OptionsError("missing_ssl_directory") from None
    except (OSError, RuntimeError):
        raise OptionsError("unreadable_ssl_directory") from None
    if not stat.S_ISDIR(ssl_mode):
        raise OptionsError("invalid_ssl_directory")
    keys = configuration_object(
        private_ssl_file(cert_root, options.get("secrets_file", "youtube-mcp-secrets.json"), "secrets", 8192),
        "secrets",
    )
    mcp_key = secret(keys.get("mcp_token"), "invalid_mcp_token")
    admin_key = secret(keys.get("admin_token"), "invalid_admin_token")
    if hmac.compare_digest(mcp_key, admin_key):
        raise OptionsError("keys_must_differ")
    keys.pop("managed_token", None)
    keys.pop("legacy_managed_error", None)
    if options.get("automation_enabled"):
        try:
            try:
                identifier(options.get("managed_channel"))
            except Problem:
                raise OptionsError("invalid_managed_channel") from None
            managed = managed_ssl_file(cert_root, options.get("managed_secrets_file", "youtube-mcp-managed.json"))
            managed_key = secret(managed.get("managed_token"), "invalid_managed_token")
            if any(hmac.compare_digest(managed_key, key) for key in (mcp_key, admin_key)):
                raise OptionsError("keys_must_differ")
        except OptionsError as exc:
            if strict_managed or exc.args[0] not in LEGACY_MANAGED_ERRORS:
                raise
            keys["legacy_managed_error"] = exc.args[0]
        else:
            keys["managed_token"] = managed_key
    key = private_ssl_file(cert_root, options.get("key_file", "youtube-mcp.key"), "key", 128).strip()
    if not re.fullmatch(rb"[A-Za-z0-9_-]{43}=", key):
        raise OptionsError("invalid_key_format")
    return options, keys, mcp_key, admin_key, raw_origin, admin_host, port, key


def runtime_settings(root, ssl_root=Path("/ssl")):
    options = {} if root.is_dir() and not os.path.lexists(root / "options.json") else public_settings(root)
    previous_source = not PREVIOUS_HAOS_DEFAULTS.keys().isdisjoint(options)
    runtime_source = not HAOS_RUNTIME_DEFAULTS.keys().isdisjoint(options)
    captured_from_haos = False

    def capture_options(*, existing, stored, ingress):
        nonlocal captured_from_haos
        missing_previous = not (PREVIOUS_HAOS_DEFAULTS.keys() <= stored.keys()) and not previous_source
        missing_runtime = not (HAOS_RUNTIME_DEFAULTS.keys() <= stored.keys()) and not runtime_source
        missing_ingress = ingress is None and "ingress_bootstrap" not in options
        if existing and (missing_previous or missing_runtime or missing_ingress):
            raise OptionsError("haos_options_migration_required")
        captured = dict(stored)
        for field, default in HAOS_DEFAULTS.items():
            if field in captured:
                continue
            value = options.get(field)
            if value is None or (isinstance(value, str) and not value.strip()):
                value = default
            if field in QUOTA_LIMITS:
                value = option_integer({field: value}, field, default, 1, default)
            elif field == "mcp_port":
                value = mcp_port({field: value})
            elif field in HAOS_FLAGS:
                if type(value) is not bool:
                    raise OptionsError(f"invalid_{field}")
            elif field == "key_file":
                if not isinstance(value, str) or len(value) > 4096 or "\0" in value:
                    raise OptionsError("invalid_key_filename")
            elif not isinstance(value, str) or len(value) > 512 or "\0" in value:
                raise OptionsError("invalid_legacy_haos_options")
            captured[field] = value
        if captured["admin_origin"]:
            origin_host(captured["admin_origin"])
        captured_from_haos = runtime_source or "ingress_bootstrap" in options
        return captured, options.get("ingress_bootstrap", True) if ingress is None else ingress

    def legacy_loader(old):
        ssl_names = old["secrets_file"], old["key_file"]
        evidence = any(os.path.lexists(ssl_root / name) for name in (*ssl_names, old["managed_secrets_file"]))
        if not evidence and not old["automation_enabled"] and old["key_file"] == HAOS_DEFAULTS["key_file"]:
            return None
        if not (runtime_source and previous_source):
            raise OptionsError("haos_options_migration_required")
        _, keys, mcp, admin, _, _, _, key = legacy_settings(
            old, old["mcp_port"], ssl_root, strict_managed=False, allow_empty_origin=True)
        data = {"fernet_key": key.decode(), "mcp_token": mcp, "admin_token": admin,
                "google_client_id": old.get("google_client_id", ""),
                "google_client_secret": keys.get("google_client_secret", "")}
        root_ssl = ssl_root.resolve()
        files = {"options.json": read_configuration_file(root / "options.json", "options", 32768),
                 "legacy-secrets.json": private_ssl_file(root_ssl, ssl_names[0], "secrets", 8192),
                 "legacy-fernet.key": private_ssl_file(root_ssl, ssl_names[1], "key", 128)}
        if "managed_token" in keys:
            data.update(legacy_managed_token=keys["managed_token"], legacy_managed_channel=old["managed_channel"])
            files["legacy-managed.json"] = canonical({"managed_token": keys["managed_token"]}).encode()
        if "legacy_managed_error" in keys:
            data["legacy_managed_error"] = keys["legacy_managed_error"]
        data["ingress_bootstrap"] = options.get("ingress_bootstrap", False)
        return data, files

    installation = Installation.load(root, legacy_loader, capture_options)
    captured = installation.data["haos_options"]
    origin = captured["admin_origin"]
    admin_host = origin_host(origin) if origin else None
    if captured_from_haos:
        print("YOUTUBE_MCP stage=options code=haos_ingress_only_options_captured", file=sys.stderr)
    return options, installation, origin, admin_host, captured["mcp_port"]


def supervisor_attested():
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        return False
    conn = http.client.HTTPConnection("supervisor", timeout=3)
    try:
        conn.request("GET", "/supervisor/info", headers={"Authorization": "Bearer " + token})
        reply = conn.getresponse()
        blob = reply.read(32769)
        if reply.status != 200 or len(blob) > 32768:
            return False
        info = decode(blob)
        version = info["data"]["version"]
        if info["result"] != "ok" or not re.fullmatch(r"[0-9]{4}\.(?:[1-9]|1[0-2])\.[0-9]{1,3}", version):
            return False
        return tuple(map(int, version.split("."))) >= INGRESS_SUPERVISOR_MIN
    except (OSError, ValueError, KeyError, TypeError, RecursionError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def finalize_setup_upgrade(installation, tools):
    # Only upgrades of pre-autosetup credentials lack this field. Run before serving any requests.
    with tools.lock:
        if "setup_grandfathered" not in installation.data:
            installation.update(setup_grandfathered=bool(tools.list_accounts()["accounts"]))


@contextmanager
def listeners(tools, hostname, port, mcp_key, admin_key, origin, admin_host, *,
              interface="0.0.0.0", admin_port=ADMIN_PORT, peer=INGRESS_PEER,
              managed_key=None, managed_channel=None, installation=None, ingress_bootstrap=False):
    tools.ready = False
    managed_auth = (("Bearer " + managed_key).encode(), ManagedPrincipal(managed_channel)) if managed_key else None
    with Server((interface, port), MCPHandler, tools=tools, hosts={hostname, f"{hostname}:{port}"},
                bearer=("Bearer " + mcp_key).encode(), managed_auth=managed_auth) as mcp, AdminServer(
                    (interface, admin_port), AdminHandler, tools=tools, origin=origin, peer=peer,
                    hosts={host for host in (admin_host, hostname, f"{hostname}:{admin_port}") if host},
                    sessions=AdminSessions(admin_key), installation=installation, mcp=mcp,
                    endpoint=f"http://{hostname}:{mcp.server_port}/mcp", ingress_bootstrap=ingress_bootstrap
                ) as admin:
        if installation:
            mcp.paired_auth = paired_auth(installation)
        tools.ready = True
        try:
            yield mcp, admin
        finally:
            tools.ready = False


def run():
    os.umask(0o077)
    stage = "options"
    stopping = False
    stop_maintenance = threading.Event()

    def request_shutdown(_signal, _frame):
        nonlocal stopping
        stopping = True

    previous_handler = signal.signal(signal.SIGTERM, request_shutdown)
    try:
        root = Path("/data")
        _, installation, origin, admin_host, port = runtime_settings(root)
        keys = installation.data
        mcp_key, admin_key, key = keys["mcp_token"], keys["admin_token"], keys["fernet_key"].encode()
        stage = "supervisor"
        hostname = supervisor()
        stage = "storage"
        config = keys["haos_options"]
        store = Store(root / "private", search_budget=config["search_budget"], unit_budget=config["unit_budget"])
        takeout = Takeout(root / "private", now=store.now)
        google = Google(store)
        accounts = Accounts(root / "accounts", key, store, google, keys.get("google_client_id", ""),
                            keys.get("google_client_secret", ""), takeout.forget)
        accounts.sweep()
        store.purge()
        for profile in store.deleted_profiles():
            takeout.forget(profile)
        plans = Plans(store, accounts, google, enabled=config["writes_enabled"],
                      managed_writes=keys.get("managed_writes", False))
        tools = Tools(store, accounts, google, takeout, plans, computed_diff=config["computed_diff"])
        finalize_setup_upgrade(installation, tools)
        if stopping:
            return 0
        stage = "bind"
        managed = ({"managed_key": keys["legacy_managed_token"], "managed_channel": keys["legacy_managed_channel"]}
                   if config["automation_enabled"] and "legacy_managed_token" in keys else {})
        with listeners(tools, hostname, port, mcp_key, admin_key, origin, admin_host,
                       installation=installation, ingress_bootstrap=keys["ingress_bootstrap"],
                       **managed) as (mcp, admin):
            admin_thread = threading.Thread(target=admin.serve_forever, daemon=True)
            admin_thread.start()
            mcp.timeout = 0.25

            def maintain():
                while not stop_maintenance.is_set():
                    try:
                        with tools.lock:
                            store.purge()
                            accounts.maintain()
                    except Exception:
                        print("YOUTUBE_MCP stage=maintenance code=failed", file=sys.stderr)
                    stop_maintenance.wait(3600)

            try:
                if not stopping:
                    threading.Thread(target=maintain, daemon=True).start()
                    print("YOUTUBE_MCP stage=http code=ready", file=sys.stderr)
                while not stopping:
                    mcp.handle_request()
            finally:
                tools.ready = False
                stop_maintenance.set()
                admin.shutdown()
                admin_thread.join()
                deadline = time.monotonic() + 3
                if not (mcp.drain_requests(deadline) and admin.drain_requests(deadline)):
                    print("YOUTUBE_MCP stage=http code=drain_timeout", file=sys.stderr)
        print("YOUTUBE_MCP stage=http code=stopped", file=sys.stderr)
    except Exception as exc:
        code = "failed"
        if stage == "options":
            reason = exc.args[0] if isinstance(exc, (OptionsError, InstallationError)) and len(exc.args) == 1 else None
            code = reason if isinstance(reason, str) and reason in OPTION_ERROR_CODES else "unexpected_options_error"
        print(f"YOUTUBE_MCP stage={stage} code={code}", file=sys.stderr)
        return 1
    finally:
        signal.signal(signal.SIGTERM, previous_handler)
    return 0


if __name__ == "__main__":
    sys.exit(run())
