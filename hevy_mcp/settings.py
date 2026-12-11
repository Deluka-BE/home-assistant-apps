"""Authoritative HAOS options; diagnostics never include supplied values."""
import json
from pathlib import Path


class SettingsError(ValueError):
    pass


def load_settings(path=Path('/data/options.json')):
    try:
        options = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        raise SettingsError('options_invalid') from None
    if (not isinstance(options, dict) or not {'mcp_token', 'hevy_api_key'} <= set(options)
            or set(options) - {'mcp_token', 'hevy_api_key', 'log_level'}):
        raise SettingsError('options_fields_invalid')
    token = options['mcp_token']
    if (not isinstance(token, str) or not 32 <= len(token) <= 512
            or any(not 33 <= ord(c) <= 126 for c in token)):
        raise SettingsError('mcp_token_invalid')
    key = options['hevy_api_key']
    if (not isinstance(key, str) or not key.strip()
            or any(ord(c) < 32 or ord(c) == 127 for c in key)):
        raise SettingsError('hevy_api_key_invalid')
    level = options.get('log_level', 'info')
    if not isinstance(level, str) or level not in ('debug', 'info', 'warn', 'error'):
        raise SettingsError('log_level_invalid')
    return token, {'HEVY_API_KEY': key.strip()}, level
