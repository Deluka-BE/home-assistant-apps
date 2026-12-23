"""Private, versioned registry. Legacy Shed options remain a compatibility source."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile

from device_actions import action_family
from settings import host_pin, shed_ip, ssh_target

CONNECTIONS = {"windows": ("none", "openssh"), "linux": ("none", "openssh"), "vm": ("none", "shed")}
POWER_OPTIONS = ("allow_wake", "allow_shutdown")
SHED_POWER_OPTIONS = (*POWER_OPTIONS, "allow_sleep")
MAX_DEVICES = 32
MAX_BYTES = 65536
DEVICE_FIELDS = {"id", "label", "kind", "ipv4", "user", "host_key", "allow_shutdown"}
SHED_CONNECTION_FIELDS = ("shed_ipv4", "shed_ssh_user", "shed_host_key")
LEGACY_FIELDS = (*SHED_CONNECTION_FIELDS, "wol_mac", "wol_source_ipv4",
                 "wol_lan_prefix", "allow_wake", "allow_shutdown")


def connection(device):
    defaults = {"windows": "openssh", "shed": "shed"}
    return device.get("connection", defaults.get(device["kind"], "none"))


def validate(device):
    if not isinstance(device, dict) or set(device) - {"connection", "power_actions"} != DEVICE_FIELDS:
        raise ValueError("Ongeldige toestelvelden.")
    item = device.copy()
    ident, label, user, key = (item[k] for k in ("id", "label", "user", "host_key"))
    kind = item["kind"]
    if not isinstance(kind, str) or kind not in CONNECTIONS or connection(item) not in CONNECTIONS[kind]:
        raise ValueError("Ongeldig toesteltype of ongeldige verbinding.")
    if not isinstance(ident, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", ident) or ident == "shed":
        raise ValueError("Ongeldige of gereserveerde toestel-ID.")
    if not isinstance(label, str) or not 1 <= len(label.strip()) <= 60 or not label.isprintable():
        raise ValueError("Ongeldige toestelnaam.")
    if type(item["allow_shutdown"]) is not bool:
        raise ValueError("Ongeldige toestemming.")
    if "power_actions" in item:
        actions = item["power_actions"]
        if not isinstance(actions, list) or not all(
            isinstance(action, str) and action in action_family(kind, connection(item)) for action in actions
        ) or len(set(actions)) != len(actions):
            raise ValueError("Ongeldige powertoestemmingen.")
        item["power_actions"] = sorted(actions)
    if kind != "windows" and item["allow_shutdown"]:
        raise ValueError("Deze verbinding ondersteunt afsluiten via DESKTOP niet.")
    if connection(item) == "openssh":
        if not isinstance(user, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,31}", user):
            raise ValueError("Ongeldige SSH-gebruiker.")
        if not isinstance(key, str) or len(key) > 160 or not isinstance(item["ipv4"], str):
            raise ValueError("Ongeldige verbindingsinstellingen.")
        item["ipv4"] = shed_ip({"shed_ipv4": item["ipv4"]})
        _, key_type, blob = host_pin(key, item["ipv4"]).split()
        item["host_key"] = f"{key_type} {blob}"
    elif any(item[k] != "" for k in ("ipv4", "user", "host_key")) or item["allow_shutdown"]:
        raise ValueError("Deze verbinding ondersteunt deze instellingen niet.")
    item["label"] = label.strip()
    return item


def connection_identity(device):
    return device["kind"], connection(device), device["ipv4"], device["user"], device["host_key"]


class Registry:
    def __init__(self, path):
        self.path = Path(path)

    def _ensure_dir(self):
        directory = self.path.parent
        directory.mkdir(mode=0o700, exist_ok=True)
        s = directory.lstat()
        if not stat.S_ISDIR(s.st_mode) or s.st_mode & 0o077 or s.st_uid != os.getuid():
            raise ValueError("Onveilige toestelmap.")

    @contextmanager
    def _locked(self, exclusive=False):
        self._ensure_dir()
        fd = os.open(self.path.with_suffix(".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            s = os.fstat(fd)
            if not stat.S_ISREG(s.st_mode) or s.st_mode & 0o077 or s.st_uid != os.getuid():
                raise ValueError("Onveilige toestelvergrendeling.")
            fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
            yield
        finally:
            os.close(fd)

    def _read_json(self, path, default):
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        except FileNotFoundError:
            return default
        with os.fdopen(fd, "rb") as f:
            s = os.fstat(f.fileno())
            if not stat.S_ISREG(s.st_mode) or s.st_mode & 0o077 or s.st_uid != os.getuid():
                raise ValueError("Onveilig toestelbestand.")
            raw = f.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("Toestelbestand te groot.")
        return json.loads(raw)

    def _load(self):
        data = self._read_json(self.path, {"version": 1, "shed": {}, "devices": []})
        if (not isinstance(data, dict) or set(data) != {"version", "shed", "devices"}
                or type(data["version"]) is not int or data["version"] != 1
                or not isinstance(data["shed"], dict) or set(data["shed"]) - set(LEGACY_FIELDS)
                or not isinstance(data["devices"], list) or len(data["devices"]) > MAX_DEVICES):
            raise ValueError("Onbekend toestelregister.")
        data["devices"] = [validate(item) for item in data["devices"]]
        for field in ("id", "ipv4"):
            values = [item[field] for item in data["devices"] if item[field]]
            if len(set(values)) != len(values):
                raise ValueError("Dubbel toestel in het register.")
        if sum(connection(item) == "shed" for item in data["devices"]) > 1:
            raise ValueError("De Shed-VM is al gekoppeld.")
        if data["shed"].get("shed_ipv4") and data["shed"]["shed_ipv4"] in {item["ipv4"] for item in data["devices"]}:
            raise ValueError("Het Shed-adres is al in gebruik.")
        return data

    def _write(self, data, path=None):
        path = self.path if path is None else path
        fd, scratch = tempfile.mkstemp(prefix=".devices-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(scratch, path)
            dirfd = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dirfd)
            finally:
                os.close(dirfd)
        finally:
            try:
                os.unlink(scratch)
            except FileNotFoundError:
                pass

    def sync_legacy(self, options, *, known_hosts=None):
        """Refresh Shed options and recover the old connection if Supervisor omits it."""
        projected = {k: options[k] for k in LEGACY_FIELDS if k in options}
        if projected.get("shed_ipv4"):
            projected["shed_ipv4"] = shed_ip(projected)
        with self._locked(exclusive=True):
            data = self._load()
            # A filtered Supervisor start can precede a successful settings migration.
            for key in POWER_OPTIONS:
                if key not in projected and key in data["shed"]:
                    projected[key] = data["shed"][key]
            if known_hosts is not None and not any(k in projected for k in SHED_CONNECTION_FIELDS):
                saved = {k: data["shed"].get(k) for k in SHED_CONNECTION_FIELDS}
                if any(saved.values()):
                    if not all(isinstance(value, str) and value.strip() for value in saved.values()):
                        raise ValueError("Incomplete saved Shed connection")
                    target = ssh_target(saved).split("@", 1)[1]
                    if known_hosts.read_text() != host_pin(saved["shed_host_key"], target):
                        raise ValueError("Saved Shed connection differs from the SSH host pin")
                    projected.update(saved, shed_ipv4=target)
            if projected.get("shed_ipv4") and projected["shed_ipv4"] in {item["ipv4"] for item in data["devices"]}:
                raise ValueError("Shed-adres is al in gebruik.")
            if data["shed"] != projected or not self.path.exists():
                data["shed"] = projected
                self._write(data)

    def shed_config(self):
        with self._locked():
            return self._load()["shed"]

    def devices(self):
        with self._locked():
            data = self._load()
        cfg = data["shed"]
        shed = {"id": "shed", "label": "Shed", "kind": "shed",
                "ipv4": cfg.get("shed_ipv4") or "", "user": cfg.get("shed_ssh_user") or "",
                "host_key": cfg.get("shed_host_key") or "", "allow_shutdown": cfg.get("allow_shutdown") is True}
        return [shed, *data["devices"]]

    def device(self, ident):
        with self._locked():
            return next((d for d in self._load()["devices"] if d["id"] == ident), None)

    def windows(self, ident):
        device = self.device(ident)
        return device if device is not None and device["kind"] == "windows" and connection(device) == "openssh" else None

    def save(self, device, *, create, expected=None):
        candidate = validate(device)
        if create and candidate.get("power_actions"):
            raise ValueError("Nieuwe toestellen hebben geen powerrechten.")
        with self._locked(exclusive=True):
            data = self._load()
            items = data["devices"]
            index = next((i for i, d in enumerate(items) if d["id"] == candidate["id"]), None)
            if (index is None) is not create:
                raise ValueError("Toestel-ID bestaat al of werd niet gevonden.")
            if expected is not None and (index is None or items[index] != expected):
                raise ValueError("Het toestel is ondertussen gewijzigd.")
            if index is not None and connection_identity(items[index]) != connection_identity(candidate):
                candidate.pop("power_actions", None)
            existing = {d["ipv4"] for i, d in enumerate(items) if i != index}
            if candidate["ipv4"] and candidate["ipv4"] in existing | {data["shed"].get("shed_ipv4")}:
                raise ValueError("IP-adres is al in gebruik.")
            if connection(candidate) == "shed" and any(
                i != index and connection(d) == "shed" for i, d in enumerate(items)
            ):
                raise ValueError("De Shed-VM is al gekoppeld.")
            if index is None:
                if len(items) >= MAX_DEVICES:
                    raise ValueError("Toestellimiet bereikt.")
                items.append(candidate)
            else:
                items[index] = candidate
            self._write(data)

    @property
    def settings_path(self):
        return self.path.with_name("settings.json")

    def _load_settings(self):
        data = self._read_json(self.settings_path, None)
        if data is not None and (
            not isinstance(data, dict) or not {"hub_bearer", "shed_power"} <= set(data)
            or set(data) - {"hub_bearer", "shed_power", "onboarding", "lan_access"}
            or not isinstance(data["hub_bearer"], str)
            or not isinstance(data["shed_power"], dict)
            or set(data["shed_power"]) not in (set(POWER_OPTIONS), set(SHED_POWER_OPTIONS))
            or any(type(value) is not bool for value in data["shed_power"].values())
            or type(data.get("lan_access", False)) is not bool
            or not self._valid_onboarding(data.get("onboarding"))
        ):
            raise ValueError("Ongeldige app-instellingen.")
        if data is not None:
            data["shed_power"].setdefault("allow_sleep", False)
        return data

    @staticmethod
    def _valid_onboarding(value):
        if value is None:
            return True
        if not isinstance(value, dict) or not re.fullmatch(r"[a-f0-9]{32}", str(value.get("id", ""))):
            return False
        stage = value.get("stage")
        if stage == "new":
            return set(value) == {"id", "stage"}
        return (
            stage in ("pending", "complete")
            and set(value) == {"id", "stage", "hub", "server", "boot"}
            and all(isinstance(value[key], str) for key in ("hub", "server", "boot"))
        )

    def app_settings(self):
        with self._locked():
            return self._load_settings()

    def migrate_settings(self, legacy, *, check_registry=False, fresh=False):
        with self._locked(exclusive=True):
            if self._load_settings() is not None:
                return
            keys = ("hub_bearer", *POWER_OPTIONS)
            if any(isinstance(legacy.get(key), str) and legacy[key].startswith("!secret ") for key in keys):
                raise ValueError("Migratie vereist de effectieve alpha.10-opties.")
            bearer = legacy.get("hub_bearer", "")
            if not isinstance(bearer, str):
                raise ValueError("Ongeldig hubgeheim.")
            saved = self._load()["shed"] if check_registry else legacy
            data = {
                "hub_bearer": bearer if len(bearer) >= 32 and bearer.isascii() else "",
                "shed_power": {key: legacy.get(key) is True and saved.get(key) is True for key in POWER_OPTIONS},
            }
            data["shed_power"]["allow_sleep"] = False
            if fresh and not self.path.exists() and not any(key in legacy for key in keys):
                data["hub_bearer"] = secrets.token_urlsafe(32)
                data["onboarding"] = {"id": secrets.token_hex(16), "stage": "new"}
            self._write(data, self.settings_path)

    def save_settings(self, *, bearer="", shed_power=None, lan_access=None):
        if bearer and not re.fullmatch(r"[!-~]{32,512}", bearer):
            raise ValueError("Ongeldig hubgeheim.")
        if shed_power is not None and (
            set(shed_power) - set(SHED_POWER_OPTIONS) or any(type(value) is not bool for value in shed_power.values())
        ):
            raise ValueError("Ongeldige Shed-toestemming.")
        with self._locked(exclusive=True):
            data = self._load_settings()
            if data is None:
                raise OSError("De app-instellingen zijn nog niet gemigreerd.")
            if bearer:
                data["hub_bearer"] = bearer
            if shed_power is not None:
                data["shed_power"].update(shed_power)
            if lan_access is not None:
                if type(lan_access) is not bool:
                    raise ValueError("Ongeldige LAN-instelling.")
                data["lan_access"] = lan_access
            self._write(data, self.settings_path)

    def transition_setup(self, expected, updated, *, bearer=None):
        if not self._valid_onboarding(updated) or updated is None:
            raise ValueError("Ongeldige installatiestatus.")
        with self._locked(exclusive=True):
            data = self._load_settings()
            if data is None or data.get("onboarding") != expected:
                raise ValueError("De installatiestatus is inmiddels gewijzigd.")
            if bearer is not None and data["hub_bearer"] != bearer:
                raise ValueError("Het hubgeheim is inmiddels gewijzigd.")
            data["onboarding"] = updated
            self._write(data, self.settings_path)
