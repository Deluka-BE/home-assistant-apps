"""Authoritative HAOS options; never print configuration values."""
import json
from pathlib import Path
from hevy_mcp.providers.calendar.config import CalendarError, Settings

CALENDAR_ENV = {"caldav_url": "CALDAV_URL", "caldav_username": "CALDAV_USERNAME",
                "caldav_password": "CALDAV_PASSWORD", "caldav_timeout": "CALDAV_TIMEOUT"}


def load_settings(path=Path('/data/options.json')):
    try:
        options = json.loads(Path(path).read_text(encoding='utf-8'))
        if not isinstance(options, dict) or set(options) != {'mcp_token', *CALENDAR_ENV}:
            raise ValueError()
        token = options['mcp_token']
        if (not isinstance(token, str) or not 32 <= len(token) <= 512
                or any(not 33 <= ord(c) <= 126 for c in token)):
            raise ValueError()
        if type(options['caldav_timeout']) is not int:
            raise ValueError()
        env = {variable: str(options[option]) if option == 'caldav_timeout' else options[option]
               for option, variable in CALENDAR_ENV.items()}
        if Settings.from_env(env) is None:
            raise ValueError()
        return token, env
    except (OSError, ValueError, TypeError, KeyError, CalendarError):
        raise ValueError('Invalid CalDAV add-on options; configure a 32+ character ASCII '
                         'MCP token, HTTPS iCloud URL, account, app password and timeout 1..60.') from None
