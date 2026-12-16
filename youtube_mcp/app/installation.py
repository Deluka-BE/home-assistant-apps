"""Persistent local credentials and a private, pre-upgrade recovery snapshot."""
import fcntl
import filecmp
import os
import re
import secrets
import shutil
import sqlite3
import stat
import tempfile
from contextlib import closing
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from .core import canonical, decode
from .store import private_directory

LEGACY_MANAGED_ERRORS = frozenset({
    "invalid_managed_channel", "invalid_managed_token", "invalid_managed_secrets_json",
    "invalid_managed_secrets_filename", "unsafe_managed_secrets_file", "managed_secrets_file_permissions",
    "missing_managed_secrets_file", "unreadable_managed_secrets_file", "managed_secrets_file_too_large",
    "keys_must_differ",
})
CREDENTIALS_FILE = "installation.json"
RECOVERY = "pre-v020"
INITIALIZED = ".installation-created"
INIT_LOCK = ".installation-lock"
TOKEN = re.compile(r"[!-~]{43,512}")
KEY = re.compile(r"[A-Za-z0-9_-]{43}=")
BINDING = re.compile(r"[A-Za-z0-9_-]{1,160}")
QUOTA_LIMITS = {"search_budget": 100, "unit_budget": 10000}
PREVIOUS_HAOS_DEFAULTS = {
    **QUOTA_LIMITS,
    "admin_origin": "",
    "google_client_id": "",
    "secrets_file": "youtube-mcp-secrets.json",
    "managed_channel": "",
    "managed_secrets_file": "youtube-mcp-managed.json",
}
MCP_PORT = 8765
INGRESS_PORT = 8099
HAOS_FLAGS = ("writes_enabled", "automation_enabled", "computed_diff")
HAOS_RUNTIME_DEFAULTS = {"key_file": "youtube-mcp.key", "mcp_port": MCP_PORT,
                         **dict.fromkeys(HAOS_FLAGS, False)}
HAOS_DEFAULTS = {**PREVIOUS_HAOS_DEFAULTS, **HAOS_RUNTIME_DEFAULTS}
CREDENTIALS_MAX_BYTES = 65536


class InstallationError(ValueError):
    """Fixed startup diagnostic with no local values."""


def durable_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_credentials(path, data):
    fd, temporary = tempfile.mkstemp(prefix=".installation-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(canonical(data).encode())
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
        durable_directory(path.parent)
    finally:
        Path(temporary).unlink(missing_ok=True)


def validate(data):
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1:
        raise InstallationError("invalid_installation_credentials")
    names = ("admin_token", "mcp_token", "managed_token")
    if "legacy_managed_token" in data:
        names += ("legacy_managed_token",)
    tokens = [data.get(name) for name in names]
    if any(not isinstance(value, str) or not TOKEN.fullmatch(value) for value in tokens):
        raise InstallationError("invalid_installation_credentials")
    if len(set(tokens)) != len(tokens):
        raise InstallationError("invalid_installation_credentials")
    if not isinstance(data.get("fernet_key"), str) or not KEY.fullmatch(data["fernet_key"]):
        raise InstallationError("invalid_installation_credentials")
    if any(not isinstance(data.get(name, ""), str) or len(data.get(name, "")) > 512
           for name in ("google_client_id", "google_client_secret")):
        raise InstallationError("invalid_installation_credentials")
    for field in ("managed_channel", "managed_account", "legacy_managed_channel"):
        if field in data and (not isinstance(data[field], str) or not BINDING.fullmatch(data[field])):
            raise InstallationError("invalid_installation_credentials")
    if any(type(data.get(field, False)) is not bool for field in ("managed_writes", "setup_grandfathered", "ingress_bootstrap")):
        raise InstallationError("invalid_installation_credentials")
    if ("managed_channel" in data) != ("managed_account" in data):
        raise InstallationError("invalid_installation_credentials")
    if "legacy_managed_error" in data and (
        not isinstance(data["legacy_managed_error"], str)
        or data["legacy_managed_error"] not in LEGACY_MANAGED_ERRORS
        or "legacy_managed_token" in data
    ):
        raise InstallationError("invalid_installation_credentials")
    if ("legacy_managed_token" in data) != ("legacy_managed_channel" in data):
        raise InstallationError("invalid_installation_credentials")
    if "haos_options" in data:
        options = data["haos_options"]
        if not isinstance(options, dict) or options.keys() not in (
            PREVIOUS_HAOS_DEFAULTS.keys(), HAOS_DEFAULTS.keys(), HAOS_DEFAULTS.keys() | {"ingress_bootstrap"}
        ):
            raise InstallationError("invalid_installation_credentials")
        for field, maximum in QUOTA_LIMITS.items():
            if type(options[field]) is not int or not 1 <= options[field] <= maximum:
                raise InstallationError("invalid_installation_credentials")
        for field in PREVIOUS_HAOS_DEFAULTS.keys() - QUOTA_LIMITS.keys():
            if not isinstance(options[field], str) or len(options[field]) > 512 or "\0" in options[field]:
                raise InstallationError("invalid_installation_credentials")
        if "ingress_bootstrap" in options:
            ingress = options["ingress_bootstrap"]
            if type(ingress) is not bool or data.get("ingress_bootstrap", ingress) != ingress:
                raise InstallationError("invalid_installation_credentials")
        if "mcp_port" in options:
            port, filename = options["mcp_port"], options["key_file"]
            if (type(port) is not int or not 1024 <= port <= 65535 or port == INGRESS_PORT
                    or not isinstance(filename, str) or not filename.strip() or len(filename) > 4096 or "\0" in filename
                    or any(type(options[field]) is not bool for field in HAOS_FLAGS)):
                raise InstallationError("invalid_installation_credentials")
    return data


def read_credentials(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as file:
            info = os.fstat(file.fileno())
            if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                    or info.st_uid != os.geteuid()):
                raise InstallationError("unsafe_installation_credentials")
            blob = file.read(CREDENTIALS_MAX_BYTES + 1)
        if len(blob) > CREDENTIALS_MAX_BYTES:
            raise InstallationError("invalid_installation_credentials")
        return validate(decode(blob))
    except FileNotFoundError:
        raise
    except InstallationError:
        raise
    except (OSError, ValueError, RecursionError):
        raise InstallationError("invalid_installation_credentials") from None


def private_copy(source, destination):
    if source.is_symlink() or not source.is_file():
        raise InstallationError("unsafe_migration_source")
    with source.open("rb") as original, open(destination, "xb", opener=private_open) as copy:
        shutil.copyfileobj(original, copy)
        copy.flush()
        os.fsync(copy.fileno())


def private_open(path, flags):
    return os.open(path, flags, 0o600)


def publish_snapshot(staging, destination):
    if not os.path.lexists(destination):
        os.rename(staging, destination)
        durable_directory(destination.parent)
        return
    if destination.is_symlink() or not destination.is_dir():
        raise InstallationError("unsafe_migration_source")

    expected = {path.relative_to(staging) for path in staging.rglob("*")}
    present = {path.relative_to(destination) for path in destination.rglob("*")}
    if present - expected:
        raise InstallationError("unsafe_migration_source")
    for relative in present:
        old, fresh = destination / relative, staging / relative
        if (old.is_symlink() or stat.S_IMODE(old.stat().st_mode) != stat.S_IMODE(fresh.stat().st_mode)
                or old.is_dir() != fresh.is_dir()
                or (fresh.is_file() and (not old.is_file() or not filecmp.cmp(old, fresh, shallow=False)))):
            raise InstallationError("unsafe_migration_source")
    for relative in sorted(expected - present):
        old, fresh = destination / relative, staging / relative
        if fresh.is_dir():
            old.mkdir(mode=0o700)
        else:
            os.link(fresh, old)
        durable_directory(old.parent)
    durable_directory(destination)


def snapshot(root, destination, old_files, data):
    with tempfile.TemporaryDirectory(prefix=".pre-v020-", dir=destination.parent) as temp:
        staging = Path(temp) / "snapshot"
        staging.mkdir(mode=0o700)
        for name, blob in old_files.items():
            with open(staging / name, "xb", opener=private_open) as file:
                file.write(blob)
                file.flush()
                os.fsync(file.fileno())
        accounts = root / "accounts"
        if accounts.is_symlink() or (accounts.exists() and not accounts.is_dir()):
            raise InstallationError("unsafe_migration_source")
        if accounts.is_dir():
            grants = staging / "accounts"
            grants.mkdir(mode=0o700)
            cipher = Fernet(data["fernet_key"].encode())
            for account in accounts.iterdir():
                if account.is_symlink() or not account.is_dir():
                    raise InstallationError("unsafe_migration_source")
                folder = grants / account.name
                folder.mkdir(mode=0o700)
                for file in account.iterdir():
                    copy = folder / file.name
                    private_copy(file, copy)
                    if file.name in {"grant", "pending_revoke"}:
                        try:
                            with copy.open("rb") as secured:
                                blob = secured.read(32769)
                            row = decode(cipher.decrypt(blob)) if len(blob) <= 32768 else None
                            if not isinstance(row, dict):
                                raise ValueError
                            if file.name == "grant" and row.get("account_id") != account.name:
                                raise ValueError
                        except (InvalidToken, ValueError, RecursionError):
                            raise InstallationError("unsafe_migration_source") from None
                durable_directory(folder)
            durable_directory(grants)
        for name in ("state.sqlite3", "takeout.sqlite3"):
            db = destination.parent / name
            if db.is_symlink() or (db.exists() and not db.is_file()):
                raise InstallationError("unsafe_migration_source")
            if db.is_file():
                copy_path = staging / name
                copy_path.touch(mode=0o600, exist_ok=False)
                with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as original:
                    with closing(sqlite3.connect(copy_path)) as copy:
                        original.backup(copy)
                        if copy.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                            raise InstallationError("unsafe_migration_source")
                with copy_path.open("rb") as file:
                    os.fsync(file.fileno())
        durable_directory(staging)
        publish_snapshot(staging, destination)


def mark_initialized(private):
    sentinel = private / INITIALIZED
    try:
        with open(sentinel, "xb", opener=private_open) as file:
            os.fsync(file.fileno())
    except FileExistsError:
        info = sentinel.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise InstallationError("unsafe_installation_credentials")
    durable_directory(private)


class Installation:
    def __init__(self, path, data):
        self.path = path
        self.data = validate(data)

    def update(self, **fields):
        proposed = validate({**self.data, **fields})
        atomic_credentials(self.path, proposed)
        self.data = proposed

    @classmethod
    def load(cls, root, legacy_loader, capture_options):
        private = private_directory(root / "private")
        try:
            fd = os.open(private / INIT_LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "rb+") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                return cls._load_locked(root, private, legacy_loader, capture_options)
        except (OSError, sqlite3.Error):
            raise InstallationError("installation_storage_unavailable") from None

    @classmethod
    def _load_locked(cls, root, private, legacy_loader, capture_options):
        path = private / CREDENTIALS_FILE
        try:
            data = read_credentials(path)
        except FileNotFoundError:
            pass
        else:
            installation = cls(path, data)
            stored = dict(data.get("haos_options", {}))
            preview_ingress = stored.pop("ingress_bootstrap", None)
            ingress = data.get("ingress_bootstrap", preview_ingress)
            if stored.keys() != HAOS_DEFAULTS.keys() or "ingress_bootstrap" not in data or preview_ingress is not None:
                options, ingress = capture_options(existing=True, stored=stored, ingress=ingress)
                installation.update(haos_options=options, ingress_bootstrap=ingress)
            mark_initialized(private)
            return installation

        if os.path.lexists(private / INITIALIZED):
            raise InstallationError("installation_credentials_missing")
        accounts = root / "accounts"
        if accounts.is_symlink() or (accounts.exists() and not accounts.is_dir()):
            raise InstallationError("installation_credentials_missing")
        private_files = {file.name for file in private.iterdir()} - {INIT_LOCK}
        legacy_databases = {"state.sqlite3", "takeout.sqlite3"}
        legacy_files = {name + suffix for name in legacy_databases for suffix in ("", "-wal", "-shm")}
        # A legacy retry can leave its snapshot or temporary staging behind.
        if any(name not in legacy_files and name != RECOVERY
               and not name.startswith((".installation-", ".pre-v020-")) for name in private_files):
            raise InstallationError("installation_credentials_missing")

        options, ingress = capture_options(existing=False, stored={}, ingress=None)
        old = legacy_loader(options)
        if old is None:
            if os.path.lexists(private / RECOVERY):
                raise InstallationError("installation_credentials_missing_after_migration")
            if private_files or (accounts.is_dir() and any(accounts.iterdir())):
                raise InstallationError("installation_credentials_missing")
            options = dict(HAOS_DEFAULTS)
            tokens = set()
            while len(tokens) < 3:
                tokens.add(secrets.token_urlsafe(48))
            admin_token, mcp_token, managed_token = tokens
            data = {"version": 1, "fernet_key": Fernet.generate_key().decode(), "managed_writes": False,
                    "admin_token": admin_token, "mcp_token": mcp_token, "managed_token": managed_token,
                    "ingress_bootstrap": ingress}
        else:
            data, old_files = old
            managed_token = secrets.token_urlsafe(48)
            while managed_token in (data["admin_token"], data["mcp_token"], data.get("legacy_managed_token")):
                managed_token = secrets.token_urlsafe(48)
            data = {**data, "version": 1, "managed_token": managed_token}
            validate(data)
            snapshot(root, private / RECOVERY, old_files, data)
        data["haos_options"] = options
        data["setup_grandfathered"] = False
        validate(data)
        atomic_credentials(path, data)
        mark_initialized(private)
        return cls(path, data)
