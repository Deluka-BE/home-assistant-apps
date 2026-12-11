import base64
from datetime import datetime
from decimal import Decimal
import json
import os
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from health_mcp.providers.loopdata.provider import (Settings, Reader, LoopdataError, MAX_JSON, MAX_OUTPUT,
                                                utc_date, project, bounded, quantity, trim_detail)
from health_mcp.providers.loopdata import tools

ENV = {'LOOPDATA_ENABLED': 'true', 'LOOPDATA_HOST': 'synthetic.local', 'LOOPDATA_PORT': '3306',
       'LOOPDATA_USERNAME': 'reader', 'LOOPDATA_PASSWORD': 'synthetic-password',
       'LOOPDATA_TIMEOUT': '10', 'LOOPDATA_TLS_MODE': 'off'}
FIXTURE = Path(__file__).parent / 'fixtures/loopdata_synthetic.json'


class LoopdataTests(unittest.TestCase):
    def reader(self, rows):
        connection, cursor, connect = Mock(), Mock(), Mock()
        connect.return_value = connection
        connection.cursor.return_value = cursor
        cursor.fetchall.return_value = rows
        return Reader(Settings.from_env(ENV), connect), connection, cursor, connect

    def test_config_disabled_and_incomplete(self):
        self.assertIsNone(Settings.from_env({}))
        self.assertIsNone(Settings.from_env({'LOOPDATA_ENABLED': 'false', 'LOOPDATA_PASSWORD': 'unused'}))
        for changes in ({'LOOPDATA_ENABLED': '1'}, {'LOOPDATA_HOST': ''}, {'LOOPDATA_PORT': '0'},
                        {'LOOPDATA_TIMEOUT': '31'}, {'LOOPDATA_TLS_MODE': ''}, {'LOOPDATA_TLS_MODE': 'required'},
                        {'LOOPDATA_PASSWORD': ''}, {'LOOPDATA_CA_FILE': '../secret'}):
            with self.subTest(changes=changes), self.assertRaisesRegex(LoopdataError, '^loopdata_invalid_configuration$'):
                Settings.from_env({**ENV, **changes})
        self.assertNotIn('synthetic-password', repr(Settings.from_env(ENV)))

    def test_registration_zero_connections_and_idempotent(self):
        from mcp.server.mcpserver import MCPServer
        mcp = MCPServer('test')
        with patch.dict(os.environ, {}, clear=True), patch.object(Reader, 'query') as query:
            tools.register(mcp)
            self.assertIsNone(mcp._tool_manager.get_tool('loopdata_get_running_session'))
            with patch.dict(os.environ, ENV, clear=True):
                tools.register(mcp)
                tools.register(mcp)
            query.assert_not_called()
        for name in ('loopdata_get_running_session', 'loopdata_list_running_sessions'):
            self.assertTrue(mcp._tool_manager.get_tool(name).annotations.read_only_hint)

    def test_bound_list_keyset_and_closure(self):
        rows = [('synthetic-workout-1', datetime(2026, 10, 19, 3), 5.44, 2501.95),
                ('synthetic-workout-2', datetime(2026, 10, 19, 3), None, None)]
        r, conn, cur, connect = self.reader(rows)
        result = r.list('2026-10-19', '2026-10-20', 1)
        self.assertIsNotNone(result['next_cursor'])
        sql, args = cur.execute.call_args.args
        self.assertNotIn('apple_health', sql)
        self.assertEqual(args, ('apple_health', datetime(2026,10,18,22), datetime(2026,10,19,22), 2))
        r.list('2026-10-19', '2026-10-20', 1, result['next_cursor'])
        self.assertIn('BINARY workout_id > BINARY %s', cur.execute.call_args.args[0])
        self.assertEqual(cur.execute.call_args.args[1][-2], 'synthetic-workout-1')
        self.assertEqual(conn.close.call_count, 2)
        self.assertEqual(cur.close.call_count, 2)
        self.assertEqual(connect.call_args.kwargs['database'], 'loopdata')
        self.assertIsNone(connect.call_args.kwargs['autocommit'])
        for c in cur.execute.call_args_list:
            self.assertTrue(c.args[0].startswith(('SELECT ', "SET time_zone = '+00:00'")))

    def test_dst_dates(self):
        self.assertEqual((utc_date('2026-03-30') - utc_date('2026-03-29')).total_seconds(), 23*3600)
        self.assertEqual((utc_date('2026-10-26') - utc_date('2026-10-25')).total_seconds(), 25*3600)
        for d in ('20261019', '2026-10-19T01:00:00', '2026-02-30'):
            with self.assertRaises(LoopdataError): utc_date(d)

    def test_invalid_cursor_bounds_and_id_no_query(self):
        r, conn, cur, _ = self.reader([])
        for c in ('!', 'x'*513, base64.urlsafe_b64encode(b'{}').decode(),
                  base64.urlsafe_b64encode(json.dumps(['2026-10-19','2026-10-20','2026-10-19T00:00:00+00:00','x']).encode()).decode()):
            with self.assertRaisesRegex(LoopdataError, 'invalid_cursor'):
                r.list('2026-10-19','2026-10-20',cursor=c)
        for limit in (0,101,True):
            with self.assertRaises(LoopdataError): r.list('2026-10-19','2026-10-20',limit)
        for identifier in ("x' OR 1=1", '../secret', 'x'*65, ''):
            with self.assertRaises(LoopdataError): r.get(identifier)
        cur.execute.assert_not_called()

    def test_errors_sanitized_and_closed(self):
        r, conn, cur, _ = self.reader([])
        cur.execute.side_effect = RuntimeError('synthetic-password private-host')
        with self.assertRaisesRegex(LoopdataError, '^loopdata_read_failed$'):
            r.list('2026-10-19','2026-10-20')
        conn.close.assert_called_once()
        cur.close.assert_called_once()
        r, conn, cur, connect = self.reader([])
        connect.side_effect = RuntimeError('secret')
        with self.assertRaisesRegex(LoopdataError, '^loopdata_read_failed$'): r.get('x')


    def test_driver_guard_and_no_extra_session_helpers(self):
        import sys
        from types import SimpleNamespace
        authenticated = []
        capabilities = [0]
        class Base:
            def __init__(inner, **kwargs):
                inner.charset, inner.collation = kwargs['charset'], None
                inner.server_capabilities = capabilities[0]
                inner._request_authentication()
                inner.set_character_set(inner.charset, inner.collation)
                self.assertIsNone(kwargs['autocommit'])
            def _request_authentication(inner):
                authenticated.append(True)
            def set_character_set(inner, *args):
                self.fail('unexpected SET NAMES')
            def cursor(inner):
                return Mock(**{'fetchall.return_value': []})
            def close(inner):
                pass
        driver = SimpleNamespace(connections=SimpleNamespace(Connection=Base),
                                 constants=SimpleNamespace(CLIENT=SimpleNamespace(SSL=2048)))
        with patch.dict(sys.modules, {'pymysql': driver}):
            r = Reader(Settings.from_env({**ENV,'LOOPDATA_TLS_MODE':'verify'}))
            with self.assertRaisesRegex(LoopdataError,'read_failed'):
                r.query('SELECT 1', ())
            self.assertEqual(authenticated, [])
            capabilities[0] = 2048
            self.assertEqual(r.query('SELECT 1', ()), [])
            self.assertEqual(authenticated, [True])

    def test_tls_verified(self):
        r, _, _, connect = self.reader([])
        r.settings = Settings.from_env({**ENV,'LOOPDATA_TLS_MODE':'verify'})
        r.get = lambda _: r.query('SELECT 1', ())
        r.get('x')
        import ssl
        context = connect.call_args.kwargs['ssl']
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)

    def test_get_fixture_projection_and_binding(self):
        raw = FIXTURE.read_text()
        r, _, cur, _ = self.reader([('synthetic-workout-1',datetime(2026,10,19,3,0,4),5.44,2501.95,len(raw.encode()),raw)])
        out = r.get('synthetic-workout-1')
        self.assertFalse(out['coverage']['output_budget_truncated'])
        self.assertTrue(all(c.get('output_budget_omitted', 0) == 0 for c in out['coverage']['sections'].values()))
        self.assertEqual(len(out['heartRateData']),42)
        self.assertEqual(len(out['heartRateRecovery']),25)
        self.assertEqual(len(out['km_splits']),6)
        self.assertEqual(out['coverage']['sections']['splits']['omitted'],4)
        self.assertEqual(out['summary']['effortScore']['units'],'appleEffortScore')
        self.assertEqual(out['summary']['intensity']['units'],'kcal/hr·kg')
        self.assertEqual(out['km_splits'][0]['metrics']['distance']['origin'],'sampleOverlapEstimate')
        serialized = json.dumps(out)
        for secret in ('Buiten Rennen','untrusted-event','private-source','metadata-secret'):
            self.assertNotIn(secret,serialized)
        self.assertLess(len(serialized.encode()),MAX_OUTPUT)
        sql,args=cur.execute.call_args.args
        self.assertIn('CASE WHEN OCTET_LENGTH(data_json) <= %s',sql)
        self.assertEqual(args,(MAX_JSON,'apple_health','synthetic-workout-1'))

    def test_decimal_driver_rows_list_and_get(self):
        # PyMySQL DECIMAL/NEWDECIMAL converters produce Decimal from column text;
        # DOUBLE produces float. These are decoded DB-row fixtures, not JSON.
        for distance, duration in ((Decimal('5.440'), Decimal('2501.950')),
                                   (5.44, 2501.95)):
            with self.subTest(column_type=type(distance).__name__):
                r, _, _, _ = self.reader([('x', datetime(2026, 10, 19), distance, duration)])
                item = r.list('2026-10-19', '2026-10-20')['sessions'][0]
                raw = FIXTURE.read_text()
                r, _, _, _ = self.reader([('x', datetime(2026, 10, 19), distance, duration,
                                           len(raw.encode()), raw)])
                detail = r.get('x')
                for out in (item, detail):
                    self.assertEqual(out['distance'], {'qty': 5.44, 'units': 'km'})
                    self.assertEqual(out['duration'], {'qty': 2501.95, 'units': 's'})
                    json.dumps(out, allow_nan=False)

    def test_quantity_decimal_boundaries(self):
        for value in ('NaN', 'sNaN', 'Infinity', '-Infinity', '-0.01', '1e10000'):
            with self.subTest(value=value):
                self.assertIsNone(quantity(Decimal(value), 'km'))
        for value in (True, False, '5.44', None, 10**10000):
            self.assertIsNone(quantity(value, 'km'))
        for value in ('0', '-0', '1e-20', '1e308'):
            result = quantity(Decimal(value), 'km')
            self.assertEqual(result['qty'], float(value))
            json.dumps(result, allow_nan=False)

    def test_large_valid_get_trims_details_and_counts(self):
        data = json.loads(FIXTURE.read_text())
        for key in ('heartRateData', 'heartRateRecovery', 'walkingAndRunningDistance',
                    'stepCount', 'activeEnergy'):
            if key in ('heartRateData', 'heartRateRecovery'):
                point = {'date': '2026-10-19 03:00:00 +0000', 'units': 'count/min',
                         'Avg': 150, 'Min': 120, 'Max': 180}
            else:
                point = {'date': '2026-10-19 03:00:00 +0000', 'qty': 1,
                         'units': {'walkingAndRunningDistance': 'km', 'stepCount': 'count',
                                   'activeEnergy': 'kcal'}[key]}
            data[key] = [point.copy() for _ in range(100)]
        split = next(g for g in data['splits'] if g['targetDistance']['units'] == 'km')['items'][0]
        data['splits'] = [{'targetDistance': {'qty': 1, 'units': 'km'}, 'items': [split] * 20}]
        raw = json.dumps(data)
        self.assertLessEqual(len(raw.encode()), MAX_JSON)
        initial = project(data)
        self.assertGreater(len(json.dumps(initial).encode()), MAX_OUTPUT)
        r, _, _, _ = self.reader([('x' * 64, datetime(2026, 10, 19), Decimal('5.44'),
                                   Decimal('2501.95'), len(raw.encode()), raw)])
        out = r.get('x' * 64)
        self.assertLessEqual(len(json.dumps(out, ensure_ascii=True, allow_nan=False).encode()), MAX_OUTPUT)
        self.assertTrue(out['coverage']['output_budget_truncated'])
        self.assertEqual(out['summary'], initial['summary'])
        self.assertEqual(out['id'], 'x' * 64)
        self.assertEqual(out['started_at_utc'], '2026-10-19T00:00:00+00:00')
        self.assertEqual(out['distance']['qty'], 5.44)
        self.assertEqual(out['duration']['qty'], 2501.95)
        for key in ('heartRateData', 'heartRateRecovery', 'walkingAndRunningDistance',
                    'stepCount', 'activeEnergy', 'km_splits'):
            name = 'splits' if key == 'km_splits' else key
            counts = out['coverage']['sections'][name]
            self.assertEqual(counts['included'], len(out[key]))
            self.assertEqual(counts['omitted'], counts['total'] - len(out[key]))
            self.assertEqual(counts['output_budget_omitted'], len(initial[key]) - len(out[key]))
            self.assertEqual(out[key], initial[key][:len(out[key])])
        self.assertEqual(out['km_splits'], initial['km_splits'])
        self.assertEqual(out['heartRateData'], initial['heartRateData'])
        self.assertEqual(out['heartRateRecovery'], initial['heartRateRecovery'])
        self.assertEqual(out, r.get('x' * 64))

    def test_tight_budget_all_detail_counts_and_existing_exclusions(self):
        data = json.loads(FIXTURE.read_text())
        data['heartRateData'] *= 4
        data['heartRateData'][0]['units'] = 'unknown'
        initial = project(data)
        for budget in (12000, 6000, 4000):
            with self.subTest(budget=budget):
                raw = json.dumps(data)
                r, _, _, _ = self.reader([('x', datetime(2026, 10, 19), 5.44, 2501.95,
                                           len(raw.encode()), raw)])
                with patch('health_mcp.providers.loopdata.provider.MAX_OUTPUT', budget):
                    out = r.get('x')
                self.assertLessEqual(len(json.dumps(out).encode()), budget)
                self.assertEqual(out['summary'], initial['summary'])
                for key in ('heartRateData', 'heartRateRecovery', 'walkingAndRunningDistance',
                            'stepCount', 'activeEnergy', 'km_splits'):
                    name = 'splits' if key == 'km_splits' else key
                    counts = out['coverage']['sections'][name]
                    self.assertEqual(counts['included'], len(out[key]))
                    self.assertEqual(counts['omitted'], counts['total'] - len(out[key]))
                    self.assertEqual(counts['output_budget_omitted'], len(initial[key]) - len(out[key]))
                self.assertEqual(out['coverage']['sections']['events'], initial['coverage']['sections']['events'])
                if budget == 4000:
                    self.assertEqual(out['heartRateData'], [])
                    self.assertEqual(out['heartRateRecovery'], [])
                    self.assertLess(len(out['km_splits']), len(initial['km_splits']))

    def test_output_budget_checked_after_row_fields(self):
        # Budget fits the projection exactly, but row fields force trimming.
        data = json.loads(FIXTURE.read_text())
        baseline = trim_detail(project(data))
        budget = len(json.dumps(baseline, ensure_ascii=True, allow_nan=False).encode())
        raw = json.dumps(data)
        r, _, _, _ = self.reader([('x' * 64, datetime(2026, 10, 19), 5.44, 2501.95,
                                   len(raw.encode()), raw)])
        with patch('health_mcp.providers.loopdata.provider.MAX_OUTPUT', budget):
            out = r.get('x' * 64)
            self.assertLessEqual(len(json.dumps(out).encode()), budget)
            self.assertTrue(out['coverage']['output_budget_truncated'])
        impossible = project({})
        impossible['summary']['unexpected'] = 'x' * MAX_OUTPUT
        with self.assertRaisesRegex(LoopdataError, 'output_limit'):
            bounded(trim_detail(impossible))

    def test_json_errors_and_limits(self):
        for size,raw,error in ((MAX_JSON+1,None,'json_limit'),(1,'[','invalid_json'),(2,'[]','invalid_json'),
                               (2,'x'*(MAX_JSON+1),'json_limit')):
            r,_,_,_=self.reader([('x',datetime(2026,1,1),None,None,size,raw)])
            with self.assertRaisesRegex(LoopdataError,error): r.get('x')
        r,_,_,_=self.reader([])
        with self.assertRaisesRegex(LoopdataError,'not_found'): r.get('x')
        with self.assertRaisesRegex(LoopdataError,'output_limit'): bounded({'x':'a'*MAX_OUTPUT})

    def test_unknown_units_missing_values_and_omissions(self):
        data=json.loads(FIXTURE.read_text())
        data['distance']={'qty':42,'units':'unknown'}
        data['heartRateData'] *= 4
        data['heartRateData'][0]['units']='unknown'
        out=project(data)
        self.assertNotIn('distance',out['summary'])
        self.assertEqual(out['coverage']['summary_metrics']['omitted'],1)
        self.assertEqual(out['coverage']['sections']['heartRateData'],{'total':168,'included':97,'omitted':71})
        self.assertEqual(out['coverage']['sections']['events']['omitted'],1)
        self.assertNotIn('effortScore',project({})['summary'])

    def test_packaging_configuration(self):
        from settings import load_settings, SettingsError
        from tests.test_addon import options
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'options.json'
            path.write_text(json.dumps(options()))
            _, env, _ = load_settings(path)
            self.assertIsNotNone(Settings.from_env(env))
            self.assertEqual(env['LOOPDATA_ENABLED'], 'true')
            path.write_text(json.dumps({**options(), 'loopdata_port':True}))
            with self.assertRaises(SettingsError):
                load_settings(path)
