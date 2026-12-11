"""Compare all nineteen upstream runtime contracts and copied source bytes."""
import ast
import asyncio
import hashlib
import json
from pathlib import Path
from unittest import TestCase
from app import build_app
from hevy_mcp import server
from tests.test_addon import ROOT, TOKEN, HOST


def blob(data):
    return hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()


class ContractTests(TestCase):
    def test_all_nineteen_schemas_annotations_descriptions_match_upstream(self):
        expected = json.loads((ROOT/'tests/fixtures/upstream_contracts.json').read_text())
        _, standalone = build_app(TOKEN, HOST)
        for registry in (server.mcp, standalone):
            actual = [t.model_dump(by_alias=True, exclude_none=True)
                      for t in asyncio.run(registry.list_tools())]
            self.assertEqual(len(actual), 19)
            self.assertEqual(actual, expected)
            self.assertEqual(sum(t['annotations']['readOnlyHint'] for t in actual), 12)
            self.assertEqual(sum(t['annotations']['destructiveHint'] for t in actual), 7)
            self.assertTrue(all(t['annotations']['openWorldHint'] for t in actual))

    def test_vendored_sources_tests_and_baseline_match_provenance(self):
        manifest = json.loads((ROOT/'UPSTREAM.json').read_text())
        self.assertEqual(manifest['commit'], '184aeb5fc9ba54ba018eb37c2f4e2944a7aef3bf')
        for item in manifest['files']:
            expected = manifest['adaptations'].get(item['path'], {}).get('sha', item['sha'])
            self.assertEqual(blob((ROOT/item['path']).read_bytes()), expected, item['path'])
        self.assertEqual(hashlib.sha256((ROOT/'tests/fixtures/upstream_contracts.json').read_bytes()).hexdigest(),
                         manifest['contract_baseline']['sha256'])

    def test_all_83_regression_methods_retained(self):
        count = 0
        for name in ('sync', 'named_routines', 'history', 'create_workout', 'extensions', 'tool_registration'):
            tree = ast.parse((ROOT/f'tests/test_{name}.py').read_text())
            count += sum(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith('test_')
                         for n in ast.walk(tree))
        self.assertEqual(count, 83)

    def test_no_other_provider_runtime_is_packaged(self):
        self.assertEqual({p.name for p in (ROOT/'hevy_mcp/providers').iterdir() if p.is_dir() and (p/'__init__.py').is_file()}, {'hevy'})
        for path in (ROOT/'hevy_mcp').rglob('*.py'):
            self.assertNotIn('Auth0', path.read_text())
            self.assertNotIn('apple_music', path.read_text())

    def test_all_handler_asts_equal_unmodified_upstream(self):
        manifest = json.loads((ROOT/'UPSTREAM.json').read_text())
        tree = ast.parse((ROOT/'hevy_mcp/server.py').read_text())
        actual = {n.name: hashlib.sha256(ast.dump(n, include_attributes=False).encode()).hexdigest()
                  for n in tree.body if isinstance(n, ast.FunctionDef) and n.name.startswith('hevy_')}
        self.assertEqual(len(actual), 19)
        self.assertEqual(actual, manifest['handler_ast_sha256'])
