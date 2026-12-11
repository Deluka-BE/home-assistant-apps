"""Full upstream two-tool contract and byte provenance verification."""
import ast
import asyncio
import hashlib
import json
import os
from unittest import TestCase
from unittest.mock import patch
from app import build_app
from tests.test_addon import ROOT,TOKEN,HOST,PROVIDER_ENV


def blob(data):
    return hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()


class ContractTests(TestCase):
    def test_exact_two_upstream_schemas_descriptions_annotations(self):
        expected = json.loads((ROOT/'tests/fixtures/upstream_contracts.json').read_text())
        with patch.dict(os.environ,PROVIDER_ENV,clear=True):
            _,mcp = build_app(TOKEN,HOST)
        actual = [t.model_dump(by_alias=True,exclude_none=True) for t in asyncio.run(mcp.list_tools())]
        self.assertEqual(actual,expected)
        self.assertEqual({t['name'] for t in actual},{'loopdata_get_running_session','loopdata_list_running_sessions'})
        self.assertTrue(all(t['annotations']=={'readOnlyHint':True,'destructiveHint':False,
            'idempotentHint':True,'openWorldHint':True} for t in actual))

    def test_copied_provider_and_adapted_tests_match_recorded_provenance(self):
        manifest = json.loads((ROOT/'UPSTREAM.json').read_text())
        self.assertEqual(manifest['commit'],'184aeb5fc9ba54ba018eb37c2f4e2944a7aef3bf')
        for entry in manifest['files']:
            expected = manifest['adaptations'].get(entry['path'],{}).get('sha',entry['sha'])
            self.assertEqual(blob((ROOT/entry['path']).read_bytes()),expected,entry['path'])
        self.assertEqual(hashlib.sha256((ROOT/'tests/fixtures/upstream_contracts.json').read_bytes()).hexdigest(),
                         manifest['contract_baseline']['sha256'])

    def test_no_other_business_provider_packaged(self):
        packages = {p.name for p in (ROOT/'health_mcp/providers').iterdir() if (p/'__init__.py').is_file()}
        self.assertEqual(packages,{'loopdata'})
        self.assertFalse((ROOT/'hevy_mcp').exists())
