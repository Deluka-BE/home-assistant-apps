"""Fixed Google HTTPS endpoints with bounded time, size and retry budgets."""
import http.client
import re
import socket
import ssl
import time
from urllib.parse import urlencode

from .core import Problem, decode, http_status

API_HOST = "www.googleapis.com"
OAUTH_HOST = "oauth2.googleapis.com"
READS = frozenset({"channels", "subscriptions", "playlists", "playlistItems", "videos", "search"})
MUTATIONS = {
    "create_playlist": ("POST", "playlists"),
    "update_playlist": ("PUT", "playlists"),
    "add_video_to_playlist": ("POST", "playlistItems"),
    "remove_video_from_playlist": ("DELETE", "playlistItems"),
    "subscribe_channel": ("POST", "subscriptions"),
    "unsubscribe_channel": ("DELETE", "subscriptions"),
}
OAUTH_PATHS = {"device": "/device/code", "token": "/token", "revoke": "/revoke"}
LEGACY_OAUTH_ERRORS = {
    "authorization_pending", "slow_down", "expired_token", "access_denied",
    "invalid_grant", "invalid_client", "admin_policy_enforced", "org_internal",
}
OAUTH_ERRORS = {
    "invalid_client": "oauth_invalid_client",
    "unauthorized_client": "oauth_unauthorized_client",
    "invalid_scope": "oauth_invalid_scope",
    "invalid_request": "oauth_invalid_request",
    "restricted_client": "oauth_restricted_client",
    "slow_down": "oauth_rate_limited",
    "rate_limit_exceeded": "oauth_rate_limited",
    **{code: code for code in ("authorization_pending", "expired_token", "invalid_grant",
                               "access_denied", "admin_policy_enforced", "org_internal")},
}
OAUTH_TRANSPORT_ERRORS = {
    socket.gaierror: "oauth_dns_failed",
    ssl.SSLError: "oauth_tls_failed",
    TimeoutError: "oauth_timeout",
    OSError: "oauth_connect_failed",
    http.client.HTTPException: "oauth_protocol_error",
}
PROVENANCE = {"field_default": "youtube_api", "wrapper_fields": "local_transport"}


def send(host: str, method: str, path: str, headers: dict, body: bytes | None):
    conn = http.client.HTTPSConnection(host, timeout=8, context=ssl.create_default_context())
    deadline = time.monotonic() + 16
    try:
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        data = bytearray()
        while True:
            if time.monotonic() >= deadline:
                raise TimeoutError
            chunk = response.read1(min(65536, 2097153 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > 2097152:
                raise ValueError("provider_response_too_large")
        return response.status, bytes(data)
    finally:
        conn.close()


class Google:
    def __init__(self, store, *, request=send, sleep=time.sleep):
        self.store = store
        self.request = request
        self.sleep = sleep

    def probe(self):
        try:
            status, _ = self.request(API_HOST, "GET", "/discovery/v1/apis/youtube/v3/rest",
                                     {"Accept": "application/json"}, None)
        except (OSError, ValueError, http.client.HTTPException):
            return "unavailable"
        return "reachable" if status == 200 else "unexpected_status"

    def oauth(self, operation: str, fields: dict):
        if operation != "device":
            return self._token_or_revoke(operation, fields)
        try:
            status, body = self._oauth_request(operation, fields)
        except tuple(OAUTH_TRANSPORT_ERRORS) as exc:
            code = next(code for kind, code in OAUTH_TRANSPORT_ERRORS.items() if isinstance(exc, kind))
            raise Problem(code) from None
        except (ValueError, RecursionError):
            raise Problem("oauth_response_unreadable") from None
        if http_status(status) is None:
            raise Problem("oauth_protocol_error")
        if status == 429:
            raise Problem("oauth_rate_limited", status=status)
        try:
            payload = decode(body) if body else {}
        except (ValueError, RecursionError):
            code = "oauth_response_invalid" if status == 200 else "oauth_response_unreadable"
            raise Problem(code, status=status) from None
        if status == 200:
            if isinstance(payload, dict) and "error" not in payload and "error_code" not in payload:
                return payload
            raise Problem("oauth_response_invalid", status=status)
        if isinstance(payload, dict):
            error = payload.get("error")
            code = OAUTH_ERRORS.get(error) if isinstance(error, str) else None
            if status == 403 and payload.get("error_code") == "rate_limit_exceeded":
                code = "oauth_rate_limited"
            if code:
                raise Problem(code, status=status)
        if 400 <= status < 600:
            code = "oauth_provider_4xx" if status < 500 else "oauth_provider_5xx"
            raise Problem(code, status=status)
        raise Problem("oauth_protocol_error", status=status)

    def _oauth_request(self, operation, fields):
        return self.request(OAUTH_HOST, "POST", OAUTH_PATHS[operation],
                            {"Content-Type": "application/x-www-form-urlencoded"},
                            urlencode(fields).encode())

    def _token_or_revoke(self, operation, fields):
        status = None
        try:
            status, body = self._oauth_request(operation, fields)
            if http_status(status) is None:
                raise ValueError("invalid_oauth_http_status")
            payload = decode(body) if body else {}
        except (OSError, ValueError, http.client.HTTPException, RecursionError):
            raise Problem("oauth_unavailable", status=status) from None
        if status == 200 and isinstance(payload, dict):
            return payload
        error = payload.get("error") if isinstance(payload, dict) else None
        raise Problem(error if isinstance(error, str) and error in LEGACY_OAUTH_ERRORS else "oauth_unavailable",
                      status=status)

    def get(self, resource: str, token: str, params: dict, *, with_status=False):
        if resource not in READS:
            raise ValueError("invalid_resource")
        return self._api("GET", resource, token, params, with_status=with_status)

    def mutation(self, action: str, token: str, params: dict, body: dict | None):
        method, resource = MUTATIONS[action]
        return self._api(method, resource, token, params, body)

    def _api(self, method, resource, token, params, body=None, *, with_status=False):
        if not re.fullmatch(r"[!-~]{1,4096}", token):
            raise Problem("needs_auth")
        headers = {"Authorization": "Bearer " + token, "Accept": "application/json"}
        data = None
        if body is not None:
            from .core import canonical
            data = canonical(body).encode()
            headers["Content-Type"] = "application/json"
        path = "/youtube/v3/" + resource + "?" + urlencode(params)
        read = method == "GET"
        for attempt in range(2 if read else 1):
            self.store.charge("search" if resource == "search" else "units", 1 if read else 50)
            status = None
            try:
                status, raw = self.request(API_HOST, method, path, headers, data)
                if http_status(status) is None:
                    raise ValueError("invalid_provider_http_status")
                if 200 <= status < 300:
                    payload = decode(raw) if raw else {}
                    if not isinstance(payload, dict):
                        raise ValueError("invalid_provider_response")
                    return (payload, status) if with_status else payload
                if status >= 500 or status == 408 or (not read and 300 <= status < 400):
                    raise OSError
            except (OSError, ValueError, http.client.HTTPException, RecursionError):
                if read and attempt == 0:
                    self.sleep(0.25)
                    continue
                raise Problem("provider_unavailable", ambiguous=not read, status=status) from None
            if status == 429 and read and attempt == 0:
                self.sleep(0.5)
                continue
            if status == 403:
                try:
                    errors = decode(raw)["error"]["errors"]
                    if any(row.get("reason") in {"quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded"}
                           for row in errors):
                        raise Problem("provider_quota", status=status)
                except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                    pass
            raise Problem({401: "needs_auth", 403: "provider_forbidden", 404: "not_found",
                           429: "provider_quota"}.get(status, "provider_rejected"), status=status)

    def pages(self, resource, token, params, *, limit=50, max_pages=4, strict_cursor=False):
        items = []
        next_page = params.get("pageToken")
        seen = {next_page} if next_page else set()
        for _ in range(max_pages):
            page_params = dict(params)
            if "id" not in params:
                page_params["maxResults"] = min(50, limit-len(items))
                if next_page:
                    page_params["pageToken"] = next_page
            page, status = self.get(resource, token, page_params, with_status=True)
            rows = page.get("items")
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                raise Problem("provider_response_invalid", status=status)
            if len(rows) > min(50, limit-len(items)):
                raise Problem("provider_response_invalid", status=status)
            items.extend(rows)
            next_page = page.get("nextPageToken")
            if strict_cursor and "nextPageToken" in page and not next_page:
                raise Problem("provider_response_invalid", status=status)
            if not next_page:
                return {"items": items, "next_page": None}
            if not isinstance(next_page, str) or len(next_page) > 512 or next_page in seen:
                raise Problem("provider_response_invalid", status=status)
            if len(items) >= limit:
                break
            seen.add(next_page)
        return {"items": items, "next_page": next_page}
