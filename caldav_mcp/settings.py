"""Authoritative HAOS options; never print configuration values."""
import json
from pathlib import Path
from hevy_mcp.providers.calendar.config import CalendarError, Settings
from addon_logs import LEVELS

CALENDAR_ENV = {"caldav_url": "CALDAV_URL", "caldav_username": "CALDAV_USERNAME",
                "caldav_password": "CALDAV_PASSWORD", "caldav_timeout": "CALDAV_TIMEOUT"}


class SettingsError(ValueError):
    """Startup diagnostics containing only fixed messages."""


def load_settings(path=Path('/data/options.json')):
    try:
        options = json.loads(Path(path).read_text(encoding='utf-8'))
    except OSError:
        raise SettingsError('Cannot read /data/options.json.') from None
    except ValueError:
        raise SettingsError('/data/options.json is not valid UTF-8 JSON.') from None

    required = {'mcp_token', *CALENDAR_ENV}
    if (not isinstance(options, dict) or not required <= set(options)
            or set(options) - required - {'log_level'}):
        raise SettingsError('Add-on options have missing or unexpected fields.')
    token = options['mcp_token']
    if (not isinstance(token, str) or not 32 <= len(token) <= 512
            or any(not 33 <= ord(c) <= 126 for c in token)):
        raise SettingsError('mcp_token must contain 32–512 printable ASCII characters without spaces.')
    timeout = options['caldav_timeout']
    if type(timeout) is not int or not 1 <= timeout <= 60:
        raise SettingsError('caldav_timeout must be an integer from 1 to 60 seconds.')
    level = options.get('log_level', 'info')
    if not isinstance(level, str) or level not in LEVELS:
        raise SettingsError('log_level must be debug, info, warn or error.')
    env = {variable: str(timeout) if option == 'caldav_timeout' else options[option]
           for option, variable in CALENDAR_ENV.items()}
    for key in ('caldav_url', 'caldav_username', 'caldav_password'):
        value = options[key]
        if not isinstance(value, str) or not value.strip():
            raise SettingsError(f'{key} is missing or empty.')
    try:
        if Settings.from_env(env) is None:
            raise CalendarError()
    except CalendarError as error:
        # Only known, static provider diagnostics may reach the startup log.
        messages = {
            'CalDAV requires URL, username and an Apple app-specific password together.':
                'Check the CalDAV fields for surrounding whitespace or control characters.',
            'CALDAV_URL must be an HTTPS iCloud URL without credentials, query or fragment.':
                'caldav_url must be an HTTPS iCloud URL without credentials, query or fragment.',
            'CALDAV_PASSWORD must have the Apple app-specific password format; never use your normal Apple Account password.':
                'caldav_password is not in the Apple app-specific format (four groups of four lowercase letters).',
        }
        raise SettingsError(messages.get(str(error), 'Invalid CalDAV options.')) from None
    return token, env, level
