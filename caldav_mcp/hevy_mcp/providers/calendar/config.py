"""Optional configuration; validation errors never include input values."""
from dataclasses import dataclass, field
import re
from urllib.parse import urlsplit
from pydantic import SecretStr


class CalendarError(ValueError):
    pass


def safe_url(url: str) -> bool:
    try:
        p = urlsplit(url)
        return bool(p.scheme == "https" and p.hostname and
                    (p.hostname == "icloud.com" or p.hostname.endswith(".icloud.com"))
                    and not p.username and not p.password and not p.query and not p.fragment
                    and p.port in (None, 443) and not any(ord(c) < 33 for c in url))
    except (ValueError, TypeError):
        return False


@dataclass(frozen=True)
class Settings:
    url: str
    username: str = field(repr=False)
    password: SecretStr = field(repr=False)
    timeout: int = 20

    @classmethod
    def from_env(cls, env):
        names = ("CALDAV_URL", "CALDAV_USERNAME", "CALDAV_PASSWORD")
        values = [env.get(key, "") for key in names]
        if not any(values):
            return None
        if not all(isinstance(v, str) and v.strip() and v == v.strip() and not any(ord(c) < 32 or ord(c) == 127 for c in v) for v in values):
            raise CalendarError("CalDAV requires URL, username and an Apple app-specific password together.")
        url, username, password = values
        if not safe_url(url):
            raise CalendarError("CALDAV_URL must be an HTTPS iCloud URL without credentials, query or fragment.")
        if not re.fullmatch(r"[a-z]{4}(?:-[a-z]{4}){3}", password):
            raise CalendarError("CALDAV_PASSWORD must have the Apple app-specific password format; never use your normal Apple Account password.")
        timeout = env.get("CALDAV_TIMEOUT", "20")
        if not isinstance(timeout, str) or not timeout.isdigit() or not 1 <= int(timeout) <= 60:
            raise CalendarError("CALDAV_TIMEOUT must be an integer from 1 to 60 seconds.")
        return cls(url, username, SecretStr(password), int(timeout))
