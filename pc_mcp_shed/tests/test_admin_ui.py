"""Offline ingress UI tests with a fake registry and no network sockets."""

import asyncio
import re
import sys
from pathlib import Path
from urllib.parse import urlencode

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from admin_ui import MAX_FORM_BYTES, build_app


class Registry:
    def __init__(self):
        self.items = {
            "shed": {
                "id": "shed", "kind": "shed", "label": "Shed", "ipv4": "192.168.10.2",
                "user": "shed", "host_key": "pub", "allow_shutdown": True,
            }
        }
        self.writes = []

    def devices(self):
        return list(self.items.values())

    def save(self, device, *, create):
        self.writes.append((device, create))
        if (device["id"] in self.items) == create:
            raise ValueError("fixture rejects duplicate or missing ID")
        self.items[device["id"]] = device


def request(
    app, method="GET", *, path="/", query="", user=b"user-11", peer="172.30.32.2",
    params=None, headers=(), chunks=None,
):
    raw_headers = [(b"host", b"ha.test"), *headers]
    if user is not None:
        raw_headers.append((b"x-remote-user-id", user))
    if params is not None:
        raw_headers.append((b"content-type", b"application/x-www-form-urlencoded"))
        chunks = [urlencode(params).encode("ascii")]
    if not chunks:
        chunks = [b""]
    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1", "method": method, "scheme": "http", "path": path,
        "raw_path": path.encode("ascii"), "query_string": query.encode("ascii"),
        "root_path": "", "headers": raw_headers,
        "client": (peer, 50100) if peer else None, "server": ("172.30.32.1", 62222),
    }
    messages = []
    remaining = list(chunks)

    async def receive():
        if remaining:
            return {"type": "http.request", "body": remaining.pop(0), "more_body": bool(remaining)}
        return {"type": "http.disconnect"}

    async def send(message):
        messages.append(message)

    asyncio.run(app(scope, receive, send))
    start = messages[0]
    return start["status"], dict(start["headers"]), b"".join(
        msg.get("body", b"") for msg in messages[1:]
    ).decode("utf-8")


def form_token(app, query, user=b"user-11", *, path="/"):
    status, _, text = request(app, query=query, user=user, path=path)
    assert status == 200
    return re.search(r'name="csrf" value="([a-f0-9]{64})"', text).group(1)


def form(app, **fields):
    return {
        "mode": "new", "csrf": form_token(app, "new=1&label=Werkkamer&kind=windows&connection=openssh"),
        "kind": "windows", "connection": "openssh",
        "id": "pc1", "label": "Werkkamer", "ipv4": "192.168.10.3",
        "user": "pc_mcp", "host_key": "ssh-ed25519 test", **fields,
    }


@pytest.mark.parametrize(
    "peer,user,headers",
    [
        ("192.168.10.12", b"user-11", ((b"x-forwarded-for", b"172.30.32.2"),)),
        (None, b"user-11", ()),
        ("172.30.32.2", None, ()),
        ("172.30.32.2", b"uid with space", ()),
        ("172.30.32.2", b"user-11", ((b"x-remote-user-id", b"user-11"),)),
    ],
)
def test_requires_actual_supervisor_and_one_valid_user(peer, user, headers):
    registry = Registry()
    app = build_app(registry, "client key")
    assert request(app, user=user, peer=peer, headers=headers)[0] == 403
    assert request(app, "POST", user=user, peer=peer, headers=headers, params={})[0] == 403
    assert registry.writes == []


def test_add_and_edit_through_relative_routes_with_opt_in():
    registry = Registry()
    app = build_app(registry, "ssh-ed25519 <not-markup>",
                    available_actions=lambda d: {"shutdown"} if d["id"] == "desktop" else set())
    status, headers, initial = request(app)
    assert status == 200
    assert headers[b"cache-control"] == b"no-store"
    assert b"form-action 'self'" in headers[b"content-security-policy"]
    assert b"frame-ancestors 'self'" in headers[b"content-security-policy"]
    assert "&lt;not-markup&gt;" not in initial
    assert '<a href="?edit=shed">' not in initial
    assert request(app, query="edit=shed")[0] == 404

    _, _, new_page = request(app, query="new=1")
    assert 'action="./"' in new_page
    assert 'value="yes" checked' not in new_page
    details = request(app, query='new=1&label=Desktop&kind=windows&connection=openssh')[2]
    assert '&lt;not-markup&gt;' in details

    result, headers, _ = request(app, "POST", params=form(app, id="desktop", label="<New desktop>"))
    assert result == 303
    assert headers[b"location"] == b"./"
    assert registry.writes[-1][1] is True
    assert registry.items["desktop"]["allow_shutdown"] is False
    assert "&lt;New desktop&gt;" in request(app)[2]
    assert '<a href="?edit=desktop">' in request(app)[2]
    _, _, edit = request(app, query="edit=desktop")
    assert 'value="desktop" required readonly' in edit
    edit_form = form(app, id="desktop", mode="edit", csrf=form_token(app, "edit=desktop"), allow_shutdown="yes")
    assert request(app, "POST", params=edit_form)[0] == 303
    assert registry.writes[-1][1] is False
    assert registry.items["desktop"]["allow_shutdown"] is True
    assert registry.items["shed"]["label"] == "Shed"
    assert request(app, "POST", params=form(app, id="desktop"))[0] == 400  # duplicate
    assert request(app, "POST", path="/poweroff", params=edit_form)[0] == 404


def test_csrf_required_and_bound_to_user_and_operation():
    registry = Registry()
    app = build_app(registry, "")
    valid = form(app)
    assert request(app, "POST", user=b"user-22", params=valid)[0] == 403
    assert request(app, "POST", params={**valid, "csrf": "0" * 64})[0] == 403
    assert request(app, "POST", params={**valid, "csrf": "é" * 64})[0] == 403
    assert request(app, "POST", params={**valid, "mode": "edit"})[0] == 403
    assert request(app, "POST", params={**valid, "id": "shed"})[0] == 403
    assert request(app, "POST", params={**valid, "allow_shutdown": "true"})[0] == 400
    assert not registry.writes
    assert request(app, "POST", params=valid)[0] == 303
    edit = {**valid, "mode": "edit", "csrf": form_token(app, "edit=pc1"), "id": "pc2"}
    assert request(app, "POST", params=edit)[0] == 403
    assert len(registry.writes) == 1


def test_stream_bound_type_duplicate_and_malformed_requests():
    registry = Registry()
    app = build_app(registry, "")
    content = (b"content-type", b"application/x-www-form-urlencoded")
    assert request(app, "POST", chunks=[b"{}"])[0] == 415
    assert request(app, "POST", headers=(content, (b"content-length", b"99999")))[0] == 413
    assert request(app, "POST", headers=(content,), chunks=[b"x" * MAX_FORM_BYTES, b"x"])[0] == 413
    assert request(app, "POST", headers=(content,), chunks=[b"\xff"])[0] == 400
    data = urlencode(list(form(app).items()) + [("id", "pc2")]).encode("ascii")
    assert request(app, "POST", headers=(content,), chunks=[data])[0] == 400
    assert request(app, "POST", params={**form(app), "admin": "1"})[0] == 400
    assert not registry.writes


def test_status_button_only_reads_the_exact_device_and_requires_its_own_token():
    registry = Registry()
    calls = []

    async def status_callback(device_id):
        calls.append(device_id)
        return {"device_id": device_id, "host": "online", "outcome": "checked", "vm": "ready"}

    app = build_app(registry, "test key", read_status=status_callback)
    status, _, text = request(app)
    assert status == 200 and ">Test status</button>" in text
    assert 'action="./test-status"' in text
    token = re.search(r'name="csrf" value="([a-f0-9]{64})"', text).group(1)
    assert request(app, "GET", path="/test-status")[0] == 405
    form_data = {"id": "shed", "csrf": token}
    assert request(app, "POST", path="/test-status", params={**form_data, "action": "poweroff"})[0] == 400
    assert request(app, "POST", path="/test-status", params={**form_data, "id": "other"})[0] == 403
    assert request(app, "POST", path="/test-status", user=b"other", params=form_data)[0] == 403
    assert request(app, "POST", path="/test-status", peer="192.168.0.29", params=form_data)[0] == 403
    assert not calls and not registry.writes
    status, _, response = request(app, "POST", path="/test-status", params=form_data)
    assert status == 200 and "checked" in response and "ready" in response
    assert calls == ["shed"] and not registry.writes


def test_windows_button_uses_device_bound_token_after_save():
    registry = Registry()
    calls = []

    async def status_callback(device_id):
        calls.append(device_id)
        return {"device_id": device_id, "host": "unknown", "outcome": "not_verified"}

    app = build_app(registry, "", read_status=status_callback)
    assert request(app, "POST", params=form(app))[0] == 303
    _, _, html = request(app)
    status_forms = re.findall(r'<form method="post" action="./test-status"><input type="hidden" name="csrf" value="([a-f0-9]{64})"><input type="hidden" name="id" value="([^"]+)">', html)
    tokens = {id_: token for token, id_ in status_forms}
    assert set(tokens) == {"shed", "pc1"}
    assert request(app, "POST", path="/test-status", params={"id": "pc1", "csrf": tokens["shed"]})[0] == 403
    code, _, response = request(app, "POST", path="/test-status", params={"id": "pc1", "csrf": tokens["pc1"]})
    assert code == 200 and "not_verified" in response
    assert calls == ["pc1"] and len(registry.writes) == 1
