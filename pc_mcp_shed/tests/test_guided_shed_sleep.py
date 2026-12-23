import asyncio
import json
import re
from unittest.mock import AsyncMock

import httpx
import pytest

import admin_ui
import status


def test_work_status_preserves_active_and_unreadable_sources(monkeypatch):
    sources = dict.fromkeys(status.WORK_SOURCES, "idle")
    sources.update(gemini="unknown", codex="active")
    payload = {"sources": sources, "guided_blockers": ["gemini_unknown", "codex_active"],
               "automatic_blockers": ["gemini_unknown", "codex_active"]}
    invoke = AsyncMock(side_effect=[(0, json.dumps(payload).encode()), (0, b"unreadable")])
    monkeypatch.setattr(status, "invoke", invoke)
    assert asyncio.run(status.shed_work_status()) == {"receiver": "confirmed", **payload}
    assert asyncio.run(status.shed_work_status()) == {
        "receiver": "not_verified", "sources": dict.fromkeys(status.WORK_SOURCES, "unknown"),
    }


def test_guided_status_requires_exact_response(monkeypatch):
    async def verify():
        command = AsyncMock(side_effect=[
            (0, b'{"device_id":"shed","protocol":true,"guided_sleep":true}'),
            (0, b'{"device_id":"shed","protocol":1,"guided_sleep":true}'),
            (65, b""),
        ])
        monkeypatch.setattr(status, "invoke", command)
        assert not (await status.shed_guided_sleep_status())["available"]
        assert await status.request_guided_sleep() == {"outcome": "refused"}
        assert [c.args for c in command.await_args_list] == [
            (status.GUIDED_CAPABILITIES,), (status.GUIDED_CAPABILITIES,), (status.GUIDED_SLEEP,),
        ]
    asyncio.run(verify())


@pytest.mark.parametrize("available", [False, True])
def test_ingress_guided_sleep_only_submits_explicit_confirmation(available):
    async def verify():
        submitted = AsyncMock(return_value={"outcome": "fixture"})
        app = admin_ui.build_app(
            object(), "", guided_sleep_status=AsyncMock(return_value={"available": available}),
            request_guided_sleep=submitted,
        )
        proxy = httpx.ASGITransport(app=app, client=(admin_ui.SUPERVISOR_IP, 50000))
        async with httpx.AsyncClient(
            transport=proxy, base_url="http://ha.test", headers={"x-remote-user-id": "admin-fixture"},
        ) as client:
            response = await client.get("/shed-guided-sleep")
            assert response.status_code == 200
            assert ("Shed in slaapstand zetten" in response.text) is available
            assert (await client.post("/shed-guided-sleep", data={"confirm": "yes", "csrf": "forged"})).status_code == 403
            submitted.assert_not_awaited()
            if available:
                token = re.search(r'name="csrf" value="([a-f0-9]+)"', response.text)[1]
                assert (await client.post("/shed-guided-sleep", data={"csrf": token})).status_code == 400
                submitted.assert_not_awaited()
                assert (await client.post("/shed-guided-sleep", data={"confirm": "yes", "csrf": token})).status_code == 200
                submitted.assert_awaited_once()
    asyncio.run(verify())
