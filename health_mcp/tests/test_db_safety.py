"""Additional synthetic driver/auth/TLS/query policy coverage; never connect."""
from importlib.metadata import version,PackageNotFoundError
import ssl
from unittest import TestCase
from unittest.mock import Mock,patch
from health_mcp.providers.loopdata.provider import Settings,Reader,LoopdataError
from tests.test_loopdata import ENV


class DatabaseSafetyTests(TestCase):
    def test_pymysql_offline_exact_pin(self):
        try:
            import pymysql
        except ImportError:
            self.skipTest('PyMySQL unavailable offline; no installation attempted')
        self.assertEqual(version('PyMySQL'),'1.1.2')

    def test_fixed_database_timeouts_bound_queries_and_explicit_tls_off(self):
        connection,cursor,connect = Mock(),Mock(),Mock()
        connect.return_value=connection
        connection.cursor.return_value=cursor
        cursor.fetchall.return_value=[]
        reader=Reader(Settings.from_env(ENV),connect)
        self.assertEqual(reader.list('2026-10-19','2026-10-20',1)['sessions'],[])
        args=connect.call_args.kwargs
        self.assertEqual(args['database'],'loopdata')
        self.assertIsNone(args['ssl'])
        self.assertIsNone(args['autocommit'])
        self.assertEqual([args[k] for k in ('connect_timeout','read_timeout','write_timeout')],[10,10,10])
        self.assertEqual(cursor.execute.call_args_list[0].args,("SET time_zone = '+00:00'",))
        sql,params=cursor.execute.call_args_list[1].args
        self.assertTrue(sql.startswith('SELECT '))
        self.assertNotIn('apple_health',sql)
        self.assertEqual(params[-1],2)
        connection.commit.assert_not_called()
        connection.rollback.assert_not_called()

    def test_verify_ca_failure_does_not_connect_or_downgrade(self):
        connect=Mock()
        reader=Reader(Settings.from_env({**ENV,'LOOPDATA_TLS_MODE':'verify','LOOPDATA_CA_FILE':'/synthetic/ca.pem'}),connect)
        with patch('health_mcp.providers.loopdata.provider.ssl.create_default_context',side_effect=OSError('PRIVATE-PII')) as tls:
            with self.assertRaisesRegex(LoopdataError,'^loopdata_read_failed$'):
                reader.list('2026-10-19','2026-10-20')
        tls.assert_called_once_with(cafile='/synthetic/ca.pem')
        connect.assert_not_called()

    def test_actual_driver_subclass_blocks_non_tls_before_authentication(self):
        try:
            import pymysql
        except ImportError:
            self.skipTest('PyMySQL unavailable offline; no installation attempted')
        def initialize(connection,**kwargs):
            connection.charset,connection.collation=kwargs['charset'],None
            connection.server_capabilities=0
            connection._request_authentication()
        with patch.object(pymysql.connections.Connection,'__init__',initialize), \
             patch.object(pymysql.connections.Connection,'_request_authentication') as auth:
            with self.assertRaisesRegex(LoopdataError,'^loopdata_read_failed$'):
                Reader(Settings.from_env({**ENV,'LOOPDATA_TLS_MODE':'verify'})).list('2026-10-19','2026-10-20')
            auth.assert_not_called()
