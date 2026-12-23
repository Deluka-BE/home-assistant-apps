import asyncio
import base64
import json
from pathlib import Path
import sys

import pytest
import yaml

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

import settings
import smoke
from devices import Registry


HOST_KEY = "ssh-ed25519 " + base64.b64encode(
    bytes.fromhex("0000000b") + b"ssh-ed25519" + bytes.fromhex("00000020") + b"x" * 32
).decode("ascii")
SHED = {
    "shed_ipv4": "192.168.99.33",
    "shed_ssh_user": "fixture_reader",
    "shed_host_key": HOST_KEY,
}
DESKTOP = {
    "id": "desktop",
    "label": "Desktop",
    "kind": "windows",
    "ipv4": "192.168.99.29",
    "user": "pc_mcp",
    "host_key": HOST_KEY,
    "allow_shutdown": False,
}


@pytest.fixture
def lab(tmp_path, monkeypatch):
    registry = Registry(tmp_path / "pc-mcp" / "devices.json")
    defaults = yaml.safe_load((APP / "config.yaml").read_text())["options"]
    monkeypatch.setattr(settings, "DATA", tmp_path)
    monkeypatch.setattr(smoke, "REGISTRY", registry)
    monkeypatch.setattr(smoke.status, "legacy_ready", False)
    (tmp_path / "status_ed25519").write_bytes(b"dummy identity")

    def derive_public_key(argv, **kwargs):
        assert argv[:3] == ["ssh-keygen", "-y", "-f"]
        return HOST_KEY

    async def skip_listener(*args, **kwargs):
        pass

    class StopAfterStartup:
        async def wait(self):
            pass

    monkeypatch.setattr(settings.subprocess, "check_output", derive_public_key)
    monkeypatch.setattr(smoke, "prepare_windows_identity", lambda: HOST_KEY)
    monkeypatch.setattr(smoke, "serve", skip_listener)
    monkeypatch.setattr(smoke, "serve_admin", skip_listener)
    monkeypatch.setattr(smoke, "Event", StopAfterStartup)
    return tmp_path, registry, defaults


def boot(data, options):
    (data / "options.json").write_text(json.dumps(options))
    asyncio.run(smoke.main())


def test_upgrade_keeps_all_three_shed_values_from_alpha7_defaults(lab):
    data, registry, defaults = lab
    registry.save(DESKTOP, create=True)
    user_options = {"hub_bearer": "dummy-bearer"}
    # Alpha.7 defaults supplied the connection. Supervisor retained only user options.
    boot(data, defaults | SHED | {"allow_wake": True} | user_options)
    assert smoke.status.legacy_ready
    pin_before = (data / "known_hosts").read_bytes()

    for _ in range(2):
        boot(data, defaults | {"allow_wake": False, "allow_shutdown": False} | user_options)
        effective = registry.shed_config()
        assert {field: effective.get(field) for field in SHED} == SHED
        assert smoke.status.legacy_ready
        assert settings.ssh_target() == "fixture_reader@192.168.99.33"
        assert (data / "known_hosts").read_bytes() == pin_before
        assert registry.windows("desktop") == DESKTOP
        assert "hub_bearer" not in registry.shed_config()
        assert not settings.power_allowed("allow_wake")
        assert not settings.power_allowed("allow_shutdown")


def test_fresh_install_requires_an_explicit_connection(lab):
    data, registry, defaults = lab
    boot(data, defaults)
    assert not smoke.status.legacy_ready
    assert not (data / "known_hosts").exists()
    assert not any(registry.shed_config().get(field) for field in SHED)

    boot(data, defaults | SHED)
    assert smoke.status.legacy_ready
    assert settings.ssh_target() == "fixture_reader@192.168.99.33"


@pytest.mark.parametrize("with_onboarding", [False, True])
def test_alpha18_startup_preserves_existing_mcphub_link(lab, monkeypatch, with_onboarding):
    data, registry, defaults = lab
    registry.save(DESKTOP, create=True)
    bearer = "existing-fixture-mcphub-bearer-123456"
    boot(data, defaults | SHED | {"hub_bearer": bearer})
    assert registry.app_settings()["hub_bearer"] == bearer
    assert "onboarding" not in registry.app_settings()
    if with_onboarding:
        registry.transition_setup(None, {
            "id": "a" * 32,
            "stage": "complete",
            "hub": "https://mcphub.example.test",
            "server": "pi4_lab",
            "boot": "prior-fixture-boot",
        })
    saved_settings = registry.settings_path.read_bytes()

    monkeypatch.setattr(smoke, "supervisor_request", lambda: {
        "options": {},
        "hostname": "local-pc-mcp-shed",
        "ip_address": "172.30.32.1",
    })
    boot(data, defaults | SHED | {"shed_wake_hold_minutes": 30})

    assert registry.settings_path.read_bytes() == saved_settings
    assert registry.windows("desktop") == DESKTOP
    assert smoke.status.legacy_ready


def test_explicit_shed_config_can_start_with_an_unreadable_registry(lab):
    data, registry, defaults = lab
    registry.save(DESKTOP, create=True)
    registry.path.write_text("invalid JSON")

    boot(data, defaults | SHED)

    assert smoke.status.legacy_ready
    assert settings.ssh_target() == "fixture_reader@192.168.99.33"
    assert registry.path.read_text() == "invalid JSON"


@pytest.mark.parametrize("configured", [
    {key: "" for key in SHED},
    {"shed_ipv4": SHED["shed_ipv4"]},
    SHED | {"shed_ipv4": "203.0.113.42"},
    SHED | {"shed_ssh_user": "-unsafe"},
    SHED | {"shed_host_key": "unverified"},
])
def test_explicit_blank_partial_or_invalid_options_do_not_reuse_prior_connection(lab, configured):
    data, _, defaults = lab
    boot(data, defaults | SHED)
    assert smoke.status.legacy_ready
    pin_before = (data / "known_hosts").read_bytes()

    boot(data, defaults | configured)
    assert not smoke.status.legacy_ready
    assert (data / "known_hosts").read_bytes() == pin_before


@pytest.mark.parametrize("pin", [None, "different saved pin\n"])
def test_upgrade_requires_the_matching_saved_pin(lab, pin):
    data, registry, defaults = lab
    boot(data, defaults | SHED)
    original_registry = registry.path.read_bytes()
    pin_path = data / "known_hosts"
    if pin is None:
        pin_path.unlink()
    else:
        pin_path.write_text(pin)

    boot(data, defaults)
    assert not smoke.status.legacy_ready
    assert registry.path.read_bytes() == original_registry
    if pin is None:
        assert not pin_path.exists()
    else:
        assert pin_path.read_text() == pin


def test_restore_alpha7_appdata_keeps_original_options_and_registry(lab):
    data, registry, defaults = lab
    registry.save(DESKTOP, create=True)
    original_options = defaults | SHED | {"hub_bearer": "original-dummy-bearer"}
    boot(data, original_options)
    backup = {
        path: path.read_bytes()
        for path in (data / "options.json", data / "known_hosts",
                     data / "status_ed25519", registry.path)
    }

    boot(data, defaults | {"hub_bearer": "changed-dummy-bearer"})
    assert smoke.status.legacy_ready

    for path, content in backup.items():
        path.write_bytes(content)
    asyncio.run(smoke.main())
    assert smoke.status.legacy_ready
    assert settings.options() == original_options
    assert settings.ssh_target() == "fixture_reader@192.168.99.33"
    assert registry.windows("desktop") == DESKTOP
    assert {path: path.read_bytes() for path in backup} == backup
