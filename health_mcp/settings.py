"""HAOS options are authoritative; errors contain fixed codes, never values."""
import hmac
import json
from pathlib import Path
from health_mcp.providers.loopdata.provider import Settings, LoopdataError

LOOPDATA_ENV = {'loopdata_' + key: 'LOOPDATA_' + key.upper() for key in
                ('host', 'port', 'username', 'password', 'timeout', 'tls_mode', 'ca_file')}


class SettingsError(ValueError):
    pass


def load_settings(path=Path('/data/options.json')):
    try:
        options = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        raise SettingsError('options_invalid') from None
    required = {'mcp_token', *LOOPDATA_ENV}
    if (not isinstance(options, dict) or not required <= set(options)
            or set(options) - required - {'log_level'}):
        raise SettingsError('options_fields_invalid')
    token = options['mcp_token']
    if (not isinstance(token, str) or not 32 <= len(token) <= 512
            or any(not 33 <= ord(c) <= 126 for c in token)):
        raise SettingsError('mcp_token_invalid')
    for key, low, high in [('loopdata_port', 1, 65535), ('loopdata_timeout', 1, 30)]:
        if type(options[key]) is not int or not low <= options[key] <= high:
            raise SettingsError('loopdata_options_invalid')
    for key in set(LOOPDATA_ENV) - {'loopdata_port', 'loopdata_timeout'}:
        if not isinstance(options[key], str):
            raise SettingsError('loopdata_options_invalid')
    env = {'LOOPDATA_ENABLED': 'true', **{
        variable: str(options[key]) if key in {'loopdata_port', 'loopdata_timeout'} else options[key]
        for key, variable in LOOPDATA_ENV.items()}}
    try:
        if Settings.from_env(env) is None:
            raise LoopdataError('loopdata_disabled')
    except LoopdataError:
        raise SettingsError('loopdata_options_invalid') from None
    if hmac.compare_digest(token.encode('ascii'), options['loopdata_password'].encode('utf-8')):
        raise SettingsError('mcp_token_must_differ_from_database_password')
    level = options.get('log_level', 'info')
    if not isinstance(level, str) or level not in ('debug', 'info', 'warn', 'error'):
        raise SettingsError('log_level_invalid')
    return token, env, level
