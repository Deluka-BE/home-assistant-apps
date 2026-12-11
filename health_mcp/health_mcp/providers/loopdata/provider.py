"""Bounded read-only access. No SQL or stored JSON is exposed to callers."""
import base64
from dataclasses import dataclass, field
from datetime import date, datetime, time, timezone
from decimal import Decimal
import json
import math
import re
import ssl
from zoneinfo import ZoneInfo

MAX_JSON = 262144
MAX_OUTPUT = 65536
ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}\Z')


class LoopdataError(ValueError):
    pass


@dataclass(frozen=True)
class Settings:
    host: str = field(repr=False)
    port: int
    username: str = field(repr=False)
    password: str = field(repr=False)
    timeout: int
    tls_mode: str
    ca_file: str = field(repr=False, default='')

    @classmethod
    def from_env(cls, env):
        enabled = env.get('LOOPDATA_ENABLED', 'false')
        if enabled not in ('true', 'false'):
            raise LoopdataError('loopdata_invalid_configuration')
        if enabled == 'false':
            return None
        def value(name, default=''):
            v = env.get('LOOPDATA_' + name, default)
            if not isinstance(v, str) or not v or v != v.strip() or any(ord(c) < 32 for c in v):
                raise LoopdataError('loopdata_invalid_configuration')
            return v
        try:
            host, user, password = value('HOST'), value('USERNAME'), value('PASSWORD')
            port, timeout = int(value('PORT')), int(value('TIMEOUT'))
            mode = value('TLS_MODE')
            ca = env.get('LOOPDATA_CA_FILE', '')
            if not 1 <= port <= 65535 or not 1 <= timeout <= 30 or mode not in ('verify', 'off'):
                raise ValueError
            if not isinstance(ca, str) or (ca and (not ca.startswith('/') or '..' in ca.split('/') or any(ord(c) < 32 for c in ca))):
                raise ValueError
            return cls(host, port, user, password, timeout, mode, ca)
        except (ValueError, TypeError):
            raise LoopdataError('loopdata_invalid_configuration') from None


def valid_id(value):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise LoopdataError('loopdata_invalid_id')
    return value


def utc_date(value):
    try:
        d = date.fromisoformat(value)
        if d.isoformat() != value:
            raise ValueError
        return datetime.combine(d, time(), ZoneInfo('Europe/Brussels')).astimezone(timezone.utc).replace(tzinfo=None)
    except (ValueError, TypeError):
        raise LoopdataError('loopdata_invalid_date') from None


def stamp(value):
    if not isinstance(value, datetime):
        raise LoopdataError('loopdata_invalid_record')
    return value.replace(tzinfo=timezone.utc).isoformat()


def bounded(value):
    if len(json.dumps(value, ensure_ascii=True, allow_nan=False).encode()) > MAX_OUTPUT:
        raise LoopdataError('loopdata_output_limit')
    return value


class Reader:
    def __init__(self, settings, connect=None):
        self.settings, self.connect = settings, connect

    def query(self, sql, args):
        connection = cursor = None
        try:
            connect = self.connect
            if connect is None:
                import pymysql
                # Fail before authentication if verified TLS was requested but the
                # server does not advertise TLS. PyMySQL otherwise permits downgrade.
                class Connection(pymysql.connections.Connection):
                    def set_character_set(inner, charset, collation=None):
                        # Charset is negotiated in the handshake. Avoid the driver's
                        # redundant SET NAMES session helper after authentication.
                        if charset != inner.charset or collation != inner.collation:
                            raise LoopdataError('loopdata_invalid_configuration')

                    def _request_authentication(inner):
                        if self.settings.tls_mode == 'verify' and not inner.server_capabilities & pymysql.constants.CLIENT.SSL:
                            raise LoopdataError('loopdata_tls_required')
                        return super()._request_authentication()
                connect = Connection
            s = self.settings
            context = ssl.create_default_context(cafile=s.ca_file or None) if s.tls_mode == 'verify' else None
            connection = connect(host=s.host, port=s.port, user=s.username, password=s.password,
                                 database='loopdata', connect_timeout=s.timeout, read_timeout=s.timeout,
                                 write_timeout=s.timeout, ssl=context, autocommit=None, charset='utf8mb4')
            cursor = connection.cursor()
            cursor.execute("SET time_zone = '+00:00'")
            cursor.execute(sql, args)
            return cursor.fetchall()
        except Exception:
            raise LoopdataError('loopdata_read_failed') from None
        finally:
            for resource in (cursor, connection):
                if resource is not None:
                    try:
                        resource.close()
                    except Exception:
                        pass

    def list(self, start_date, end_date, limit=20, cursor=None):
        start, end = utc_date(start_date), utc_date(end_date)
        if start >= end or type(limit) is not int or not 1 <= limit <= 100:
            raise LoopdataError('loopdata_invalid_bounds')
        args = ['apple_health', start, end]
        clause = ''
        if cursor is not None:
            try:
                if not isinstance(cursor, str) or len(cursor) > 512:
                    raise ValueError
                payload = json.loads(base64.b64decode(cursor, altchars=b'-_', validate=True))
                a, b, t, identifier = payload
                dt = datetime.fromisoformat(t)
                valid_id(identifier)
                if (a, b) != (start_date, end_date) or dt.tzinfo is not None or not start <= dt < end:
                    raise ValueError
            except Exception:
                raise LoopdataError('loopdata_invalid_cursor') from None
            clause = ' AND (started_at_utc > %s OR (started_at_utc = %s AND BINARY workout_id > BINARY %s))'
            args.extend([dt, dt, identifier])
        args.append(limit + 1)
        rows = self.query('SELECT workout_id, started_at_utc, distance_km, duration_s FROM running_workouts '
                          'WHERE BINARY source = BINARY %s AND started_at_utc >= %s AND started_at_utc < %s' + clause +
                          ' ORDER BY started_at_utc, BINARY workout_id LIMIT %s', tuple(args))
        items = [{'id': valid_id(r[0]), 'started_at_utc': stamp(r[1]),
                  'distance': quantity(r[2], 'km'), 'duration': quantity(r[3], 's')} for r in rows[:limit]]
        next_cursor = None
        if len(rows) > limit:
            r = rows[limit - 1]
            next_cursor = base64.urlsafe_b64encode(json.dumps([start_date, end_date, r[1].isoformat(), r[0]]).encode()).decode()
        return bounded({'sessions': items, 'next_cursor': next_cursor})

    def get(self, workout_id):
        valid_id(workout_id)
        # CASE prevents oversized LONGTEXT from crossing the connection; one SELECT avoids a size/read race.
        rows = self.query('SELECT workout_id, started_at_utc, distance_km, duration_s, OCTET_LENGTH(data_json), '
                          'CASE WHEN OCTET_LENGTH(data_json) <= %s THEN data_json ELSE NULL END '
                          'FROM running_workouts WHERE BINARY source = BINARY %s AND BINARY workout_id = BINARY %s LIMIT 1',
                          (MAX_JSON, 'apple_health', workout_id))
        if not rows:
            raise LoopdataError('loopdata_not_found')
        identifier, started, distance, duration, size, raw = rows[0]
        if not isinstance(size, int) or size > MAX_JSON or not isinstance(raw, (str, bytes)) or len(raw.encode() if isinstance(raw, str) else raw) > MAX_JSON:
            raise LoopdataError('loopdata_json_limit')
        try:
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError
            result = project(data)
        except (ValueError, TypeError, RecursionError):
            raise LoopdataError('loopdata_invalid_json') from None
        result.update(id=valid_id(identifier), started_at_utc=stamp(started),
                      distance=quantity(distance, 'km'), duration=quantity(duration, 's'))
        return bounded(trim_detail(result))


def trim_detail(result):
    """Fit the complete response, preserving summary and authoritative row fields.

    Remove tails in a fixed priority order; never slice serialized JSON. Counts
    continue to include exclusions made during the initial projection.
    """
    coverage = result['coverage']
    coverage['output_budget_truncated'] = False
    for key in ('walkingAndRunningDistance', 'stepCount', 'activeEnergy',
                'heartRateData', 'heartRateRecovery', 'km_splits'):
        counts = coverage['sections']['splits' if key == 'km_splits' else key]
        counts['output_budget_omitted'] = 0
    for key in ('walkingAndRunningDistance', 'stepCount', 'activeEnergy',
                'heartRateData', 'heartRateRecovery', 'km_splits'):
        counts = coverage['sections']['splits' if key == 'km_splits' else key]
        while result[key] and len(json.dumps(result, ensure_ascii=True, allow_nan=False).encode()) > MAX_OUTPUT:
            result[key].pop()
            counts['included'] -= 1
            counts['omitted'] += 1
            counts['output_budget_omitted'] += 1
            coverage['output_budget_truncated'] = True
    return result


def quantity(value, units):
    if isinstance(value, Decimal):
        if not value.is_finite() or value < 0:
            return None
        try:
            value = float(value)
        except (ValueError, OverflowError):
            return None
    if type(value) not in (float, int):
        return None
    try:
        if math.isfinite(value) and value >= 0:
            return {'qty': value, 'units': units}
    except OverflowError:
        pass
    return None


UNITS = {'distance': {'km', 'm'}, 'speed': {'km/hr', 'm/s'}, 'avgHeartRate': {'count/min'},
         'maxHeartRate': {'count/min'}, 'stepCadence': {'count/min'}, 'elevationUp': {'m'},
         'activeEnergyBurned': {'kJ', 'kcal'}, 'totalEnergy': {'kJ', 'kcal'},
         'effortScore': {'appleEffortScore'}, 'intensity': {'kcal/hr·kg'},
         'paceKilometre': {'s/km'}, 'heartRateAverage': {'bpm'}, 'heartRateMinimum': {'bpm'},
         'heartRateMaximum': {'bpm'}, 'activeEnergy': {'kcal', 'kJ'}}
ORIGINS = {'activeTimeCalculation', 'sampleOverlapEstimate', 'sampleSummary', 'distanceInterpolation'}


def metric(value, units):
    if not isinstance(value, dict) or value.get('units') not in units:
        return None
    result = quantity(value.get('qty'), value['units'])
    if result and value.get('origin') in ORIGINS:
        result['origin'] = value['origin']
    if result:
        for key in ('sampleCount', 'coveredDuration'):
            q = quantity(value.get(key), '')
            if q:
                result[key] = q['qty']
    return result


def export_time(value):
    try:
        return datetime.strptime(value, '%Y-%m-%d %H:%M:%S %z').astimezone(timezone.utc).isoformat()
    except (ValueError, TypeError):
        return None


SUMMARY_KEYS = ('distance', 'speed', 'avgHeartRate', 'maxHeartRate', 'stepCadence',
                'elevationUp', 'activeEnergyBurned', 'totalEnergy', 'effortScore', 'intensity')


def project(data):
    summary = {k: v for k in SUMMARY_KEYS if (v := metric(data.get(k), UNITS[k])) is not None}
    for key in ('start', 'end'):
        if (v := export_time(data.get(key))):
            summary[key + '_utc'] = v
    if type(data.get('isIndoor')) is bool:
        summary['isIndoor'] = data['isIndoor']
    hr = data.get('heartRate')
    if isinstance(hr, dict):
        summary['heartRate'] = {k: v for k in ('min', 'avg', 'max') if (v := metric(hr.get(k), {'count/min'}))}
    supplied_metrics = sum(k in data for k in SUMMARY_KEYS)
    included_metrics = sum(k in summary for k in SUMMARY_KEYS)
    result = {'summary': summary, 'coverage': {'raw_json_exposed': False, 'unknown_fields_excluded': True,
              'personal_metadata_excluded': True,
              'summary_metrics': {'supplied': supplied_metrics, 'included': included_metrics,
                                  'omitted': supplied_metrics - included_metrics}, 'sections': {}}}
    for key, units in [('heartRateData', {'count/min'}), ('heartRateRecovery', {'count/min'}),
                       ('walkingAndRunningDistance', {'km', 'm'}), ('stepCount', {'count'}), ('activeEnergy', {'kJ', 'kcal'})]:
        raw = data.get(key, [])
        raw = raw if isinstance(raw, list) else []
        items = []
        for item in raw[:100]:
            if not isinstance(item, dict) or not (t := export_time(item.get('date'))):
                continue
            if key in ('heartRateData', 'heartRateRecovery'):
                if item.get('units') not in units:
                    continue
                values = {k: q for k in ('Avg', 'Min', 'Max') if (q := quantity(item.get(k), item['units']))}
            else:
                q = metric(item, units)
                values = {'value': q} if q else {}
            if values:
                items.append({'date_utc': t, **values})
        result[key] = items
        result['coverage']['sections'][key] = {'total': len(raw), 'included': len(items), 'omitted': len(raw) - len(items)}
    groups = data.get('splits', [])
    intervals = []
    total = 0
    if isinstance(groups, list):
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get('items'), list):
                continue
            total += len(group['items'])
            if metric(group.get('targetDistance'), {'km'}) != {'qty': 1, 'units': 'km'}:
                continue
            for item in group['items'][:20]:
                if not isinstance(item, dict) or len(intervals) >= 20:
                    continue
                metrics = item.get('metrics', {})
                if not isinstance(metrics, dict):
                    continue
                projected = {'metrics': {k: v for k in UNITS if (v := metric(metrics.get(k), UNITS[k]))}}
                for k in ('start', 'end'):
                    if (v := export_time(item.get(k))):
                        projected[k + '_utc'] = v
                for k in ('index', 'activeDuration', 'elapsedDuration'):
                    if (q := quantity(item.get(k), '')):
                        projected[k] = q['qty']
                if type(item.get('isPartial')) is bool:
                    projected['isPartial'] = item['isPartial']
                if item.get('boundaryOrigin') in ORIGINS:
                    projected['boundaryOrigin'] = item['boundaryOrigin']
                intervals.append(projected)
    result['km_splits'] = intervals
    result['coverage']['sections']['splits'] = {'total': total, 'included': len(intervals), 'omitted': total - len(intervals)}
    for key in ('segments', 'events'):
        raw = data.get(key, [])
        result['coverage']['sections'][key] = {'included': 0, 'omitted': len(raw) if isinstance(raw, list) else 0}
    return result
