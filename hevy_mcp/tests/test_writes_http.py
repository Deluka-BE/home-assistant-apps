"""Exercise all seven write tools through authenticated HTTP with in-memory data."""
from copy import deepcopy
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from starlette.testclient import TestClient
from app import build_app
from hevy_mcp import server
from hevy_mcp.client import MockHevyClient
from hevy_mcp.models import RoutineInput
from tests.test_addon import ROOT, TOKEN, HOST, rpc
from tests.test_create_workout import INPUT
from tests.test_extensions import ROUTINE, completed


class HTTPWriteTests(TestCase):
    def test_all_seven_write_handlers_and_replay_guards_mock_only(self):
        client = MockHevyClient(ROOT/'tests/fixtures/routines.json')
        client.workouts['w1'] = {**completed(), 'id':'w1'}
        for routine in client.routines.values():
            for i, exercise in enumerate(routine['exercises']):
                exercise.update(index=i, title=exercise['exercise_template_id'])
                for j, row in enumerate(exercise['sets']):
                    row.update(index=j, rpe=None, custom_metric=None)
        application, _ = build_app(TOKEN, HOST)
        writes = set()
        with TestClient(application, base_url='http://'+HOST+':8765') as transport, \
             patch.object(server, '_client', return_value=client):
            def call(name, arguments, error=False):
                response = rpc(transport, 'tools/call', {'name':name,'arguments':arguments})
                self.assertEqual(response.status_code, 200)
                result = response.json()['result']
                self.assertEqual(result.get('isError', False), error, result)
                if error:
                    return result
                if name in {t.name for t in server.mcp._tool_manager.list_tools()
                            if not t.annotations.read_only_hint}:
                    writes.add(name)
                return result['structuredContent']
            names = {'routine_a_name':'Routine A','routine_b_name':'Routine B','full_workout_name':'Full Workout'}
            before_sources = deepcopy([client.routines['routine-a'], client.routines['routine-b']])
            preview = call('hevy_preview_full_sync', names)
            self.assertTrue(call('hevy_apply_full_sync', {**names,'preview_token':preview['preview_token']})['applied'])
            self.assertEqual(before_sources, [client.routines['routine-a'],client.routines['routine-b']])
            call('hevy_apply_full_sync', {**names,'preview_token':preview['preview_token']}, error=True)
            # Refresh richer GET-only indices after the intentionally minimal mock PUT.
            for i, exercise in enumerate(client.routines['full']['exercises']):
                exercise.update(index=i, title=exercise['exercise_template_id'])
                for j, row in enumerate(exercise['sets']):
                    row.update(index=j, rpe=None, custom_metric=None)
            detail = call('hevy_get_routine', {'routine_id':'full'})
            proposed = RoutineInput.model_validate(detail['routine']).model_dump()
            proposed['exercises'][0]['sets'][0]['reps'] = 7
            arguments = {'routine_id':'full','expected_revision_token':detail['revision_token'],'routine':proposed}
            self.assertTrue(call('hevy_update_routine', arguments)['updated'])
            call('hevy_update_routine', arguments, error=True)
            self.assertEqual(call('hevy_create_workout', INPUT)['workout']['id'], 'mock-workout-1')
            self.assertEqual(len(client.created_workouts), 1)
            self.assertEqual(call('hevy_create_routine', {'routine':ROUTINE})['routine']['id'], 'mock-routine-1')
            corrections = {'workout_id':'w1','is_private':True,
                           'corrections':[{'exercise_index':0,'set_index':0,'reps':6}]}
            before = deepcopy(client.workouts['w1'])
            preview = call('hevy_update_workout', corrections)
            self.assertFalse(preview['applied'])
            self.assertEqual(client.workouts['w1'], before)
            apply = {**corrections,'expected_revision_token':preview['revision_token']}
            self.assertTrue(call('hevy_update_workout', apply)['applied'])
            call('hevy_update_workout', apply, error=True)
            self.assertEqual(call('hevy_clone_routine', {'routine_id':'routine-a','title':'Copy'})['routine']['title'], 'Copy')
            self.assertEqual(call('hevy_create_routine_from_workout', {'workout_id':'w1','title':'From workout'})['routine']['title'], 'From workout')
        self.assertEqual(writes, {'hevy_apply_full_sync','hevy_update_routine','hevy_create_workout',
            'hevy_create_routine','hevy_update_workout','hevy_clone_routine','hevy_create_routine_from_workout'})
