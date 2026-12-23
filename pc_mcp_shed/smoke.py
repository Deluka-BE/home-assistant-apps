"""Run the bearer-authenticated MCP and the separate HA ingress listeners."""
import asyncio
from asyncio import Event
from contextlib import nullcontext
import http.client
import json
import os
import subprocess

import uvicorn

import settings
import status
from admin_ui import build_app
from connection import EndpointAddresses
from device_actions import DEVICE_ACTIONS
from devices import POWER_OPTIONS, connection
from endpoint import serve
from hub_setup import HubSetup
from settings import options, prepare_identity
from windows_transport import (
    REGISTRY, cached_actions, pc_device_shutdown, pc_device_status, prepare_windows_identity, request_device_power,
    probe_actions,
)


MOVED_OPTIONS = {"hub_bearer", *POWER_OPTIONS}


def supervisor_request(method="GET", resource="info", body=None):
    token = os.environ.get("SUPERVISOR_TOKEN", "")
    if not token:
        raise ValueError("No Supervisor token")
    headers = {"Authorization": f"Bearer {token}"}
    arguments = {}
    if body is not None:
        headers["Content-Type"] = "application/json"
        arguments["body"] = json.dumps(body)
    client = http.client.HTTPConnection("supervisor", timeout=5)
    try:
        client.request(method, f"/addons/self/{resource}", headers=headers, **arguments)
        response = client.getresponse()
        if response.status != 200:
            raise ValueError("Supervisor app API unavailable")
        return json.loads(response.read(65536)).get("data")
    finally:
        client.close()


def ingress_port():
    port = supervisor_request()["ingress_port"]
    if type(port) is not int or not 62000 <= port <= 65535:
        raise ValueError("Invalid dynamic ingress port")
    return port


def migrate_options(effective):
    if MOVED_OPTIONS & effective.keys():
        # An effective alpha.10 snapshot also handles resolved !secret references.
        REGISTRY.migrate_settings(effective)
        return None
    legacy = supervisor_request()["options"]
    if not isinstance(legacy, dict):
        raise ValueError("Missing Supervisor app options")
    REGISTRY.migrate_settings(
        legacy, check_registry=True,
        fresh=not any(path.exists() for path in (
            settings.DATA / "status_ed25519", settings.DATA / "known_hosts",
            REGISTRY.path.parent / "windows_ed25519",
        )),
    )
    return legacy


def remove_migrated_options(legacy):
    if legacy is None or not MOVED_OPTIONS & legacy.keys():
        return
    if supervisor_request()["options"] != legacy:
        raise ValueError("Supervisor options changed during migration")
    remainder = {key: value for key, value in legacy.items() if key not in MOVED_OPTIONS}
    supervisor_request("POST", "options", {"options": remainder})


async def read_device_status(device_id):
    return (await pc_device_status(device_id)).model_dump(exclude_none=True)


def available_actions(device, client_key):
    kind, route = device["kind"], connection(device)
    if kind in ("windows", "linux") and route == "openssh" and client_key:
        actions = {"status"} | cached_actions(device)
        if kind == "windows" and device["id"] == "desktop":
            actions.add("shutdown")
        return actions
    if not status.legacy_ready or route != "shed":
        return set()
    if kind == "vm":
        return {"status"} | cached_actions(device)
    if kind == "shed":
        actions = {"status", "shutdown"}
        try:
            settings.wol_mac()
            settings.wol_route()
        except (OSError, ValueError):
            return actions
        return actions | {"start"}
    return set()


async def run_power_action(device_id, action):
    if device_id == "shed" and action == "start":
        reply = await status.shed_start()
    elif device_id == "shed" and action == "shutdown":
        reply = await status.shed_shutdown()
    elif device_id == "desktop" and action == "shutdown":
        reply = await pc_device_shutdown(device_id)
    elif action in DEVICE_ACTIONS:
        reply = await request_device_power(device_id, action)
    else:
        raise ValueError("Unsupported device action")
    return reply.model_dump(exclude_none=True)


def admin_app(client_key, addresses=None):
    return build_app(
        REGISTRY, client_key, read_status=read_device_status, run_power=run_power_action,
        available_actions=lambda device: available_actions(device, client_key),
        shed_permission=settings.power_allowed,
        probe_power=probe_actions,
        guided_sleep_status=status.shed_guided_sleep_status,
        request_guided_sleep=status.request_guided_sleep,
        hub_setup=HubSetup(REGISTRY, addresses) if addresses is not None else None,
    )


async def serve_admin(client_key, addresses=None):
    try:
        port = await asyncio.to_thread(ingress_port)
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        print("PC_MCP_INGRESS_UNAVAILABLE", flush=True)
        return
    config = uvicorn.Config(admin_app(client_key, addresses), host="172.30.32.1", port=port,
                            access_log=False, log_level="warning", proxy_headers=False)
    server = uvicorn.Server(config)
    server.capture_signals = nullcontext
    await server.serve()


async def _listener(coro, label):
    try:
        await coro
    except (OSError, SystemExit):
        print(label, flush=True)


async def main():
    status.legacy_ready = False
    configured = None
    registry_synced = False
    legacy = None
    try:
        configured = options()
        legacy = migrate_options(configured)
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        print("PC_MCP_OPTIONS_MIGRATION_INCOMPLETE", flush=True)
    try:
        if configured is None:
            raise ValueError("Missing effective options")
        REGISTRY.sync_legacy(configured, known_hosts=settings.DATA / "known_hosts")
        registry_synced = True
        try:
            remove_migrated_options(legacy)
        except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
            print("PC_MCP_LEGACY_OPTIONS_CLEANUP_PENDING", flush=True)
    except (OSError, ValueError):
        print("PC_MCP_DEVICE_REGISTRY_UNAVAILABLE", flush=True)
    try:
        # If the register is unavailable, the original Supervisor options can
        # still be used. Never start Shed with a stale register after a failed sync.
        if registry_synced or configured == settings.shed_options():
            status.legacy_ready = prepare_identity()
    except (OSError, ValueError, subprocess.SubprocessError):
        print("PC_MCP_SHED_CONFIGURATION_REQUIRED", flush=True)
    try:
        key = prepare_windows_identity()
    except (OSError, ValueError, subprocess.SubprocessError):
        print("PC_MCP_WINDOWS_IDENTITY_UNAVAILABLE", flush=True)
        key = ""
    try:
        private = REGISTRY.app_settings() or {}
        info = supervisor_request()
        addresses = EndpointAddresses.from_supervisor(info, enable_lan=private.get("lan_access", False))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException):
        addresses = EndpointAddresses()
        print("PC_MCP_ENDPOINT_ADDRESSES_INCOMPLETE", flush=True)
    addresses, lan_socket = addresses.reserve_lan()
    await asyncio.gather(
        _listener(serve(addresses, lan_socket=lan_socket), "PC_MCP_ENDPOINT_UNAVAILABLE"),
        _listener(serve_admin(key, addresses), "PC_MCP_INGRESS_UNAVAILABLE"),
    )
    await Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
