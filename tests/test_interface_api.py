"""Contract checks use fake dependencies; no models, devices or user data."""
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

spec = importlib.util.spec_from_file_location('interface_under_test', Path(__file__).parents[1] / 'core/interface_api.py')
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)


class Persona:
    is_ready = True

    def __init__(self):
        self.stream_kwargs = None
        self.feedback_calls = []
        self._organism = SimpleNamespace(_loop=SimpleNamespace(_slow_cycle_count=9))

    def receive_feedback(self, positive, user_id, last_response, **kwargs):
        self.feedback_calls.append((positive, user_id, last_response, kwargs))
        return {
            'feedback_received': True,
            'direction': 'positive' if positive else 'negative',
            'response_message_id': kwargs.get('response_message_id'),
            'response_turn_id': kwargs.get('response_turn_id'),
        }

    async def get_response_stream(self, text, **kwargs):
        self.stream_kwargs = kwargs
        yield 'Bonjour '
        yield 'Fred'
        yield {'__meta__': True, 'raw': 'Bonjour Fred'}


class InterfaceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        api._turn_lock = asyncio.Lock()
        api._events.clear()
        api._delivered_feedback_targets = api.DeliveredResponseLedger()
        self.user_turns = []
        self.deferred_turns = []
        self.runtime = SimpleNamespace(
            ready=True, persona=Persona(), vision=None, llm=None,
            get_uptime=lambda: 120,
            notify_user_turn=lambda text, user_id: self.user_turns.append((text, user_id)),
            schedule_deferred_cognitive_stages=lambda *args, **kwargs: self.deferred_turns.append((args, kwargs)),
        )
        self.modules = {
            'managers.settings_manager': SimpleNamespace(
                config=SimpleNamespace(
                    STT_PROVIDER='whisper', TTS_PROVIDER='pyttsx3',
                    AFFECT_EMBEDDING_MODEL='sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2',
                ),
                save_settings=lambda *_args, **_kwargs: None,
            ),
            'managers.user_manager': SimpleNamespace(user_manager=SimpleNamespace(active_id='test-user')),
            'managers.security_manager': SimpleNamespace(security=SimpleNamespace(allow_request=lambda _: True, sanitise_input=lambda text, _: text), SecurityViolation=ValueError),
        }
        self.patches = [patch.object(api, '_runtime', return_value=self.runtime), patch.dict(sys.modules, self.modules)]
        for item in self.patches:
            item.start()
        self.app = FastAPI()
        self.app.include_router(api.router)

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()

    def client(self, remote_addr=('127.0.0.1', 12345)):
        return AsyncClient(
            transport=ASGITransport(app=self.app, client=remote_addr),
            base_url='http://localhost',
        )

    def test_compact_turn_audit_keeps_historical_affect_snapshot(self):
        compact = api._compact_turn_audit_record({
            'turn_id': 'followup-turn-2',
            'scope': 'human',
            'status': 'completed',
            'stages': {
                'historical_affect_source_evidence': {
                    'status': 'completed',
                    'output_summary': {
                        'type': 'historical_affect_source_evidence_receipt',
                        'quality': 'present',
                        'status': 'linked_source_record',
                        'source_turn_id': 'source-turn-1',
                        'linked_exchange_turn_id': 'followup-turn-1',
                        'evidence_chain_depth': 2,
                        'evidence_chain_type': 'linked_historical_receipt',
                        'cause_recording_status': 'no_event_records',
                        'event_count': 0,
                        'modeled_affect_snapshot': {
                            'source': 'EmotionalStateManager.affective_profile',
                            'channel_values': {'relational_curiosity': 0.75},
                            'instant_affect': {'valence': 0.55, 'arousal': 0.69},
                            'slow_mood': {},
                        },
                        'private_note': 'must not escape',
                    },
                },
            },
        })
        receipt = compact['stages']['historical_affect_source_evidence']['output_summary']
        assert receipt['modeled_affect_snapshot']['channel_values'] == {
            'relational_curiosity': 0.75,
        }
        assert receipt['source_turn_id'] == 'source-turn-1'
        assert receipt['linked_exchange_turn_id'] == 'followup-turn-1'
        assert receipt['evidence_chain_depth'] == 2
        assert 'private_note' not in repr(receipt)

    def test_compact_turn_audit_preserves_bounded_stage_duration(self):
        compact = api._compact_turn_audit_record({
            'turn_id': 'turn-duration-1',
            'stage_event_count': 520,
            'stage_event_dropped_count': 8,
            'stages': {
                'response_turn_lock_wait': {
                    'status': 'completed', 'duration_ms': 41.23456,
                },
                'invalid_duration': {
                    'status': 'completed', 'duration_ms': float('inf'),
                },
            },
            'stage_events': [
                {'stage': 'response_turn_lock_wait', 'status': 'completed', 'duration_ms': 41.23456},
                {'stage': 'untrusted', 'status': 'completed', 'duration_ms': 600001},
            ],
        })

        assert compact['stages']['response_turn_lock_wait']['duration_ms'] == 41.235
        assert 'duration_ms' not in compact['stages']['invalid_duration']
        assert compact['stage_events'][0]['duration_ms'] == 41.235
        assert 'duration_ms' not in compact['stage_events'][1]
        assert compact['stage_event_count'] == 520
        assert compact['stage_event_dropped_count'] == 8

    async def test_audit_shutdown_is_local_token_gated_and_uses_nicegui_lifespan(self):
        server = SimpleNamespace(should_exit=False)
        fake_nicegui_server = SimpleNamespace(
            Server=SimpleNamespace(instance=server),
        )
        with patch.dict(os.environ, {'LUMINA_AUDIT_SHUTDOWN_TOKEN': 'audit-secret'}):
            with patch.dict(sys.modules, {'nicegui.server': fake_nicegui_server}):
                async with self.client() as client:
                    denied = await client.post('/api/interface/audit/shutdown')
                    wrong_token = await client.post(
                        '/api/interface/audit/shutdown',
                        headers={'x-lumina-audit-token': 'wrong'},
                    )
                async with self.client(('192.168.1.25', 12345)) as remote_client:
                    remote = await remote_client.post(
                        '/api/interface/audit/shutdown',
                        headers={'x-lumina-audit-token': 'audit-secret'},
                    )
                async with self.client() as client:
                    accepted = await client.post(
                        '/api/interface/audit/shutdown',
                        headers={'x-lumina-audit-token': 'audit-secret'},
                    )
                await asyncio.sleep(0.3)

        self.assertEqual(denied.status_code, 403)
        self.assertEqual(wrong_token.status_code, 403)
        self.assertEqual(remote.status_code, 403)
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(accepted.json(), {'ok': True, 'status': 'shutdown_scheduled'})
        self.assertTrue(server.should_exit)

    async def test_audit_shutdown_is_disabled_without_launcher_secret(self):
        server = SimpleNamespace(should_exit=False)
        fake_nicegui_server = SimpleNamespace(Server=SimpleNamespace(instance=server))
        with patch.dict(os.environ, {'LUMINA_AUDIT_SHUTDOWN_TOKEN': ''}):
            with patch.dict(sys.modules, {'nicegui.server': fake_nicegui_server}):
                async with self.client() as client:
                    response = await client.post(
                        '/api/interface/audit/shutdown',
                        headers={'x-lumina-audit-token': 'anything'},
                    )
        self.assertEqual(response.status_code, 404)
        self.assertFalse(server.should_exit)

    def test_cognitive_trace_returns_planner_snapshot(self):
        snapshot = {'active_goals': [], 'dominant_plan': {'objective': 'Test objective'}}
        planner = SimpleNamespace(factual_self_report_snapshot=lambda: snapshot)
        loop = self.runtime.persona._organism._loop
        with patch.object(loop, '_long_horizon_planner', planner, create=True):
            self.assertEqual(api._cognitive_telemetry_snapshot(), snapshot)

    def test_orchestrator_snapshot_exposes_live_scheduler(self):
        self.runtime.orchestrator = SimpleNamespace(
            status=lambda: {'running': True, 'cycle_count': 12,
                            'last_activity': 'reflection', 'drives': {'coherence': .7},
                            'clock': {'medium_in_sec': 42}},
            event_system=SimpleNamespace(peek=lambda: [SimpleNamespace(type='user_message')]),
        )
        result = api._orchestrator_snapshot()
        self.assertTrue(result['available'])
        self.assertEqual(result['queued_events'], 1)
        self.assertEqual(result['pending_event_types'], ['user_message'])
        self.assertEqual(result['clock']['medium_in_sec'], 42)

    def test_missing_orchestrator_is_unavailable_not_active(self):
        self.assertEqual(api._orchestrator_snapshot(), {'available': False, 'running': False})

    async def test_status_exposes_lightweight_affect_summary(self):
        calls = []
        self.runtime.persona._organism = SimpleNamespace(
            _loop=SimpleNamespace(_slow_cycle_count=9),
            ai_system=SimpleNamespace(
                emotional_state=SimpleNamespace(
                    get_state_description=lambda: calls.append('read') or 'curiosity is elevated'
                )
            ),
        )

        result = await api.status()

        self.assertEqual(result['emotional_state'], 'curiosity is elevated')
        self.assertEqual(calls, ['read'])

    async def test_status_exposes_audit_launch_revision(self):
        with patch.dict(os.environ, {
            'LUMINA_MODULE_EXECUTION_AUDIT': '1',
            'LUMINA_AUDIT_GIT_COMMIT': '1234567890abcdef',
            'LUMINA_AUDIT_BRAIN_SOURCE_DIRTY': '0',
        }):
            result = await api.status()

        self.assertEqual(result['audit_runtime'], {
            'enabled': True,
            'process_id': os.getpid(),
            'launch_revision': '1234567890abcdef',
            'brain_source_dirty_at_launch': False,
        })

    async def test_cognitive_execution_exposes_passive_tick_and_cycle_receipts(self):
        calls = []
        loop = SimpleNamespace(
            _running=True,
            _slow_cycle_count=8,
            _last_fast_cycle_at=10.0,
            _last_slow_cycle_at=9.0,
            module_tick_snapshot=lambda: calls.append('ticks') or {
                'goal_engine': {'initialized': True, 'tick_count': 2,
                                'state': 'healthy', 'last_output': {'quality': 'present'}},
            },
            module_tick_analysis=lambda: calls.append('analysis') or {
                'module_count': 1, 'executed_module_count': 1,
                'total_ticks': 2, 'total_errors': 0,
            },
            cycle_evidence_snapshot=lambda limit=5: calls.append(('cycles', limit)) or {
                'retained': 1, 'cycles': [{
                    'cycle_id': 8, 'status': 'completed', 'stages': [{
                        'stage': 'goal_engine_tick',
                        'inputs': {'args': [{'ref': 'input-ref', 'summary': {'kind': 'mapping'}}]},
                        'output_summary': {'kind': 'mapping', 'field_count': 2},
                    }],
                }],
            },
        )
        self.runtime.persona._organism._loop = loop

        async with self.client() as client:
            response = await client.get('/api/interface/cognitive-execution')

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload['available'])
        self.assertTrue(payload['loop_running'])
        self.assertEqual(payload['slow_cycle_count'], 8)
        self.assertEqual(payload['module_tick_analysis']['executed_module_count'], 1)
        self.assertEqual(payload['modules']['goal_engine']['tick_count'], 2)
        self.assertEqual(payload['recent_cycle_evidence']['cycles'][0]['cycle_id'], 8)
        stage = payload['recent_cycle_evidence']['cycles'][0]['stages'][0]
        self.assertIsInstance(stage['inputs'], dict)
        self.assertEqual(stage['inputs']['args'][0]['summary']['kind'], 'mapping')
        self.assertEqual(stage['output_summary']['field_count'], 2)
        self.assertEqual(calls, ['ticks', 'analysis', ('cycles', 3)])

    async def test_cognitive_turns_exposes_redacted_causal_stage_links(self):
        self.runtime.persona.get_last_turn_trace = lambda: {
            'turn_id': 'turn-audit-1', 'scope': 'human', 'user_id': 'private-user',
            'status': 'completed', 'started_at': 1.0, 'completed_at': 2.0,
            'stages': {
                'memory_recall': {
                    'status': 'completed', 'output_fingerprint': 'memory-hash',
                    'output_summary': {'kind': 'mapping', 'field_count': 2},
                    'detail': 'private memory text',
                },
                'prompt_assembly': {
                    'status': 'completed', 'output_fingerprint': 'prompt-hash',
                    'consumes': [{'stage': 'memory_recall', 'fingerprint': 'memory-hash'}],
                },
                'global_workspace_prompt_source': {
                    'status': 'injected', 'output_fingerprint': 'gw-source-hash',
                    'output_summary': {'type': 'dict', 'keys': ['source_cycle', 'focus_ref']},
                },
                'cognitive_prompt_context': {
                    'status': 'completed', 'output_fingerprint': 'cognitive-prompt-hash',
                    'consumes': [{
                        'stage': 'global_workspace_prompt_source',
                        'fingerprint': 'gw-source-hash',
                    }],
                },
            },
            'context_sources': {
                'profile': {'status': 'injected', 'record_count': 2},
                'global_workspace_state': {
                    'status': 'injected', 'source_cycle': 12016,
                    'age_cycles': 0, 'source_evidence_ref': 'cycle-winner-ref',
                    'focus_type': 'goal', 'focus_score': 0.63,
                    'focus_ref': 'opaque-focus-ref', 'context_included': True,
                    'state_focus_source': 'workspace_competition',
                    'state_focus_updated_at': 1234.5,
                    'state_focus_age_seconds': 2.0,
                    'focus_text': 'private raw workspace topic',
                },
            },
            'pipeline_integrity': {
                'status': 'incomplete_evidence',
                'scope': 'execution_order_and_data_flow_only',
                'semantic_correctness': 'not_assessed',
                'missing_core_stages': ['response_validation'],
                'private_detail': 'private pipeline detail',
            },
            'semantic_answer_validation': {
                'status': 'not_performed', 'scope': 'none',
                'stage_status': 'unavailable', 'reason': 'private validator detail',
                'relevant': True, 'claim_basis': 'factual',
                'evidence_support': 'supported', 'contract_compliant': True,
                'material_issue_count': 0, 'repair_rechecked': False,
                'response_replaced': False,
            },
            'stage_events': [], 'recent_turns': [],
        }

        payload = api._cognitive_turn_audit_snapshot()
        self.assertTrue(payload['available'])
        turn = payload['turns'][0]
        self.assertEqual(turn['turn_id'], 'turn-audit-1')
        self.assertEqual(
            turn['stages']['prompt_assembly']['consumes'][0]['fingerprint'],
            'memory-hash',
        )
        self.assertEqual(
            turn['stages']['cognitive_prompt_context']['consumes'][0]['fingerprint'],
            'gw-source-hash',
        )
        self.assertNotIn('user_id', turn)
        self.assertNotIn('detail', turn['stages']['memory_recall'])
        workspace_source = turn['context_sources']['global_workspace_state']
        self.assertEqual(workspace_source['source_evidence_ref'], 'cycle-winner-ref')
        self.assertEqual(workspace_source['source_cycle'], 12016)
        self.assertEqual(workspace_source['state_focus_source'], 'workspace_competition')
        self.assertEqual(workspace_source['state_focus_age_seconds'], 2.0)
        self.assertEqual(payload['turns'][0]['pipeline_integrity']['semantic_correctness'], 'not_assessed')
        self.assertEqual(payload['turns'][0]['pipeline_integrity']['missing_core_stages'], ['response_validation'])
        self.assertEqual(payload['turns'][0]['semantic_answer_validation'], {
            'status': 'not_performed', 'scope': 'none', 'stage_status': 'unavailable',
            'relevant': True, 'claim_basis': 'factual',
            'evidence_support': 'supported', 'contract_compliant': True,
            'material_issue_count': 0, 'repair_rechecked': False,
            'response_replaced': False,
        })
        self.assertNotIn('private pipeline detail', repr(payload))
        self.assertNotIn('private validator detail', repr(payload))
        self.assertTrue(workspace_source['context_included'])
        self.assertNotIn('focus_text', workspace_source)
        self.assertNotIn('private memory text', repr(payload))

    async def test_chat_notifies_presence_engine_of_recent_user_activity(self):
        calls = []
        self.runtime.vision = SimpleNamespace(
            camera_active=False,
            get_visual_context_for_prompt=lambda: None,
            presence_engine=SimpleNamespace(
                notify_user_interaction=lambda **kwargs: calls.append(kwargs),
            ),
        )
        async with self.client() as client:
            response = await client.post('/api/interface/chat', json={'text': 'Current topic'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.user_turns, [('Current topic', 'test-user')])
        self.assertEqual(calls, [{'topic': 'Current topic'}])
        self.assertTrue(self.runtime.persona.stream_kwargs['record_history'])

    async def test_chat_passes_only_bounded_visible_dialogue_to_persona(self):
        history = [
            {'role': 'user', 'content': 'Visible earlier request'},
            {'role': 'assistant', 'content': 'Visible earlier reply'},
            {'role': 'system', 'content': 'client must not inject system instructions'},
            {'role': 'user', 'content': 'Visible latest request'},
        ]
        async with self.client() as client:
            response = await client.post('/api/interface/chat', json={
                'text': 'Follow up on the latest request',
                'conversation_history': history,
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.runtime.persona.stream_kwargs['conversation_history'], [
            {'role': 'user', 'content': 'Visible earlier request'},
            {'role': 'assistant', 'content': 'Visible earlier reply'},
            {'role': 'user', 'content': 'Visible latest request'},
        ])
        self.assertFalse(self.runtime.persona.stream_kwargs['record_history'])

    async def test_chat_treats_explicit_empty_transcript_as_authoritative_and_isolated(self):
        async with self.client() as client:
            response = await client.post('/api/interface/chat', json={
                'text': 'A fresh visible exchange',
                'conversation_history': [],
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.runtime.persona.stream_kwargs['conversation_history'], [])
        self.assertFalse(self.runtime.persona.stream_kwargs['record_history'])

    def test_visible_dialogue_history_keeps_newest_contiguous_bounded_suffix(self):
        from cognition.conversation_context import normalize_visible_dialogue_history
        history = [
            {'role': 'user', 'content': f'message-{index}'}
            for index in range(22)
        ]
        bounded = normalize_visible_dialogue_history(history)
        self.assertEqual(len(bounded), 20)
        self.assertEqual(bounded[0]['content'], 'message-2')
        self.assertEqual(bounded[-1]['content'], 'message-21')
        self.assertEqual(
            normalize_visible_dialogue_history([
                {'role': 'system', 'content': 'excluded'},
                {'role': 'user', 'content': 'kept'},
            ]),
            [{'role': 'user', 'content': 'kept'}],
        )
        self.assertIsNone(normalize_visible_dialogue_history(None))

    async def test_missing_dialogue_is_expired(self):
        with patch.object(api, '_dialogues', {}):
            async with self.client() as client:
                response = await client.get('/api/interface/network/dialogue/expired')
        self.assertEqual(response.status_code, 410)
        self.assertIn('Start a new dialogue', response.json()['detail'])

    async def test_snapshot_is_read_only_and_contains_only_allowlisted_data(self):
        before = dict(vars(self.runtime.persona._organism._loop))
        async with self.client() as client:
            result = (await client.get('/api/interface/status')).json()
        self.assertEqual(result['cycle'], 9)
        self.assertEqual(before, vars(self.runtime.persona._organism._loop))
        self.assertNotIn('config', result)

    async def test_settings_snapshot_exposes_affect_embedding_model(self):
        async with self.client() as client:
            result = (await client.get('/api/interface/settings')).json()
        self.assertEqual(
            result['values']['AFFECT_EMBEDDING_MODEL'],
            'sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2',
        )

    async def test_camera_frame_skips_jpeg_when_sequence_is_unchanged(self):
        class Vision:
            camera_active = True
            face_detection_enabled = True
            frame_sequence = 7
            frame_updated_at = time.time()
            last_face_detection_at = time.time()
            last_detected_faces = []

            def __init__(self):
                self.reads = 0

            def get_latest_clean_encoded_frame(self):
                self.reads += 1
                return 'jpeg-data'

        vision = Vision()
        self.runtime.vision = vision
        async with self.client() as client:
            changed = await client.get('/api/interface/camera/frame?after_sequence=6')
            unchanged = await client.get('/api/interface/camera/frame?after_sequence=7')
        self.assertEqual(changed.json()['frame'], 'jpeg-data')
        self.assertIsNone(unchanged.json()['frame'])
        self.assertEqual(vision.reads, 1)

    async def test_camera_frame_hides_face_identity_when_detection_is_stale(self):
        class Vision:
            camera_active = True
            face_detection_enabled = True
            frame_sequence = 12
            frame_updated_at = time.time()
            last_face_detection_at = time.time() - 7.0
            last_detected_faces = [{
                'name': 'Fred', 'confidence': 0.99,
                'location': {'top': 1, 'right': 2, 'bottom': 3, 'left': 4},
            }]

            def get_latest_clean_encoded_frame(self):
                return 'fresh-jpeg'

        self.runtime.vision = Vision()
        async with self.client() as client:
            response = await client.get('/api/interface/camera/frame')
        result = response.json()
        self.assertEqual(result['frame'], 'fresh-jpeg')
        self.assertEqual(result['faces'], [])
        self.assertFalse(result['face_detection_fresh'])
        self.assertGreater(result['face_detection_age_ms'], 6000)

    async def test_camera_frame_exposes_fresh_face_detection_age(self):
        class Vision:
            camera_active = True
            face_detection_enabled = True
            frame_sequence = 13
            frame_updated_at = time.time()
            last_face_detection_at = time.time() - 1.0
            last_detected_faces = [{
                'name': 'Fred', 'confidence': 0.99,
                'location': {'top': 1, 'right': 2, 'bottom': 3, 'left': 4},
            }]

            def get_latest_clean_encoded_frame(self):
                return 'fresh-jpeg'

        self.runtime.vision = Vision()
        async with self.client() as client:
            response = await client.get('/api/interface/camera/frame')
        result = response.json()
        self.assertTrue(result['face_detection_fresh'])
        self.assertEqual([face['name'] for face in result['faces']], ['Fred'])
        self.assertGreaterEqual(result['face_detection_age_ms'], 900)

    async def test_camera_frame_suppresses_identity_when_face_detection_is_disabled(self):
        class Vision:
            camera_active = True
            face_detection_enabled = False
            frame_sequence = 14
            frame_updated_at = time.time()
            last_face_detection_at = time.time()
            last_detected_faces = [{
                'name': 'Fred', 'confidence': 0.99,
                'location': {'top': 1, 'right': 2, 'bottom': 3, 'left': 4},
            }]

            def get_latest_clean_encoded_frame(self):
                return 'fresh-jpeg'

        self.runtime.vision = Vision()
        async with self.client() as client:
            response = await client.get('/api/interface/camera/frame')
        result = response.json()
        self.assertTrue(result['active'])
        self.assertFalse(result['face_detection_enabled'])
        self.assertFalse(result['face_detection_fresh'])
        self.assertEqual(result['faces'], [])

    async def test_affect_embedding_model_can_be_saved_through_settings_api(self):
        selected = 'sentence-transformers/alternate-model'
        async with self.client() as client:
            response = await client.post('/api/interface/settings', json={
                'values': {'AFFECT_EMBEDDING_MODEL': selected},
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['values']['AFFECT_EMBEDDING_MODEL'], selected)

    async def test_web_search_settings_update_persists_and_applies_backend_live(self):
        calls = []
        config = self.modules['managers.settings_manager'].config
        config.WEB_SEARCH_MODE = 'off'
        config.RESEARCH_SEARCH_BACKEND = 'auto'
        config.ANTHROPIC_API_KEY = ''
        config.BRAVE_SEARCH_KEY = 'test-key'
        config.SERPAPI_KEY = ''
        web_agent = SimpleNamespace(
            set_search_backend=lambda **kwargs: calls.append(kwargs),
        )
        with patch.dict(sys.modules, {
            'cognition.research_mcp.web_agent': web_agent,
        }):
            async with self.client() as client:
                response = await client.post('/api/interface/settings', json={
                    'values': {
                        'WEB_SEARCH_MODE': 'always',
                        'RESEARCH_SEARCH_BACKEND': 'rss',
                    },
                })

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['values']['WEB_SEARCH_MODE'], 'always')
        self.assertEqual(body['values']['RESEARCH_SEARCH_BACKEND'], 'rss')
        self.assertFalse(body['restart_recommended'])
        self.assertEqual(calls, [{
            'backend': 'rss',
            'anthropic_key': '',
            'brave_key': 'test-key',
            'serpapi_key': '',
        }])

    async def test_web_search_quick_preference_persists_mode_without_restart(self):
        config = self.modules['managers.settings_manager'].config
        config.WEB_SEARCH_MODE = 'off'
        config.RESPONSE_VERBOSITY = 'concise'
        async with self.client() as client:
            response = await client.post('/api/interface/preferences', json={
                'web_search_mode': 'always',
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['web_search_mode'], 'always')
        self.assertEqual(config.WEB_SEARCH_MODE, 'always')

    async def test_location_settings_are_saved_as_validated_numbers(self):
        async with self.client() as client:
            response = await client.post('/api/interface/settings', json={
                'values': {
                    'LOCATION_LATITUDE': '48.863878',
                    'LOCATION_LONGITUDE': '2.119038',
                },
            })
        self.assertEqual(response.status_code, 200)
        config = self.modules['managers.settings_manager'].config
        self.assertEqual(config.LOCATION_LATITUDE, 48.863878)
        self.assertEqual(config.LOCATION_LONGITUDE, 2.119038)
        self.assertIsInstance(config.LOCATION_LATITUDE, float)
        self.assertIsInstance(config.LOCATION_LONGITUDE, float)

    async def test_invalid_location_settings_are_rejected(self):
        async with self.client() as client:
            response = await client.post('/api/interface/settings', json={
                'values': {'LOCATION_LATITUDE': '120'},
            })
        self.assertEqual(response.status_code, 400)
        self.assertIn('between -90.0 and 90.0', response.json()['detail'])

    async def test_stream_keeps_api_turn_id_for_deferred_receipts_without_meta_id(self):
        async with self.client() as client:
            response = await client.post('/api/interface/chat', json={
                'text': 'Hello', 'assistant_message_id': 'assistant-ui-1',
            })
            events = [json.loads(line) for line in response.text.splitlines()]
            self.assertEqual(response.status_code, 200)
            self.assertEqual([e['type'] for e in events], ['start', 'delta', 'delta', 'done'])
            self.assertTrue(events[-1]['feedback_target_registered'])
            self.assertEqual([e['seq'] for e in events], [1, 2, 3, 4])
            self.assertEqual(len({e['turn_id'] for e in events}), 1)
            self.assertEqual(
                self.runtime.persona.stream_kwargs['turn_id'], events[0]['turn_id']
            )
            self.assertEqual(len(self.deferred_turns), 1)
            self.assertEqual(self.deferred_turns[0][1]['turn_id'], events[0]['turn_id'])
            self.assertEqual(self.deferred_turns[0][0][2], 'test-user')
            self.assertFalse(api._turn_lock.locked())
            feedback = await client.post('/api/interface/feedback', json={
                'positive': True,
                'response': 'Bonjour Fred',
                'message_id': 'assistant-ui-1',
            })
            self.assertEqual(feedback.status_code, 200)
            self.assertEqual(
                feedback.json()['result']['feedback_target']['turn_id'],
                events[0]['turn_id'],
            )
            self.assertEqual(
                self.runtime.persona.feedback_calls[0][3]['response_message_id'],
                'assistant-ui-1',
            )

    async def test_feedback_endpoint_rejects_text_not_delivered_for_message_id(self):
        api._delivered_feedback_targets.register(
            'assistant-ui-2', 'test-user', 'server-turn-2', 'The delivered answer.',
        )
        async with self.client() as client:
            rejected = await client.post('/api/interface/feedback', json={
                'positive': True,
                'response': 'A different answer supplied by the client.',
                'message_id': 'assistant-ui-2',
            })
            accepted = await client.post('/api/interface/feedback', json={
                'positive': True,
                'response': 'The delivered answer.',
                'message_id': 'assistant-ui-2',
            })
            duplicate = await client.post('/api/interface/feedback', json={
                'positive': True,
                'response': 'The delivered answer.',
                'message_id': 'assistant-ui-2',
            })

        self.assertEqual(rejected.status_code, 409)
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(
            accepted.json()['result']['feedback_target'],
            {
                'message_id': 'assistant-ui-2',
                'turn_id': 'server-turn-2',
                'response_verified': True,
            },
        )
        self.assertEqual(duplicate.status_code, 409)
        self.assertEqual(self.runtime.persona.feedback_calls, [
            (True, 'test-user', 'The delivered answer.', {
                'response_message_id': 'assistant-ui-2',
                'response_turn_id': 'server-turn-2',
            }),
        ])

    async def test_feedback_requires_a_registered_delivery_target(self):
        async with self.client() as client:
            response = await client.post('/api/interface/feedback', json={
                'positive': False,
                'response': 'unverified client text',
                'message_id': 'missing-message',
            })
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.runtime.persona.feedback_calls, [])

    async def test_synthetic_lumina_action_cannot_inject_response_feedback(self):
        async with self.client() as client:
            response = await client.post('/api/interface/lumina/action', json={
                'action': 'feedback_positive',
            })
        self.assertEqual(response.status_code, 409)
        self.assertIn('verified delivered response', response.json()['detail'])
        self.assertEqual(self.runtime.persona.feedback_calls, [])

    async def test_chat_preserves_complete_affect_review_context_across_sse_handoff(self):
        evidence = json.dumps({
            'learned_patterns': [{
                'appraisal_dimensions': {'before': 0.15, 'reduction': 0.05},
                'measurement_refs': {'before': 'pressure.level_before'},
                'provenance': 'x' * 5200,
            }],
            'episodes': 45,
        }, separators=(',', ':'))

        class EvidencePersona(Persona):
            async def get_response_stream(self, text, **kwargs):
                self.stream_kwargs = kwargs
                yield {
                    '__meta__': True,
                    'raw': 'The recorded dimensions are 0.15 and 0.05.',
                    'semantic_validation_post_response': True,
                    'semantic_validation_context': evidence,
                    'semantic_validation_evidence_scope': 'affect_self_evidence',
                }

        self.runtime.persona = EvidencePersona()
        async with self.client() as client:
            response = await client.post('/api/interface/chat', json={
                'text': 'State the measured dimensions in the learned affect pattern.',
            })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self.deferred_turns), 1)
        kwargs = self.deferred_turns[0][1]
        self.assertEqual(kwargs['semantic_validation_context'], evidence)
        self.assertGreater(len(kwargs['semantic_validation_context']), 4000)
        self.assertEqual(kwargs['semantic_validation_evidence_scope'], 'affect_self_evidence')

    def test_post_response_context_handoff_omits_malformed_or_overbound_json(self):
        valid_overbound = json.dumps({'payload': 'x' * 8100}, separators=(',', ':'))
        self.assertEqual(api._bounded_post_response_review_context('{broken'), '')
        causal_evidence = (
            'LINKED PRIOR AFFECT CAUSAL EVIDENCE\n'
            '{"source_turn_id":"turn-1",'
            '"recorded_causal_link_count":0,"events_with_established_causal_link":[]}'
        )
        self.assertEqual(
            api._bounded_post_response_review_context(causal_evidence, 'historical_affect_followup'),
            causal_evidence,
        )
        self.assertEqual(
            api._bounded_post_response_review_context(causal_evidence, 'conditional_prior_affect'),
            causal_evidence,
        )
        self.assertEqual(
            api._bounded_post_response_review_context(
                causal_evidence.replace('"recorded_causal_link_count":0', '"recorded_causal_link_count":1'),
                'conditional_prior_affect',
            ),
            '',
        )
        self.assertEqual(
            api._bounded_post_response_review_context(
                causal_evidence.replace('"source_turn_id":"turn-1",',
                                        '"source_turn_id":"turn-1","recorded_event_count":4,'),
                'conditional_prior_affect',
            ),
            '',
        )
        self.assertEqual(api._bounded_post_response_review_context(valid_overbound), '')
        valid = json.dumps({'payload': 'x' * 5200}, separators=(',', ':'))
        self.assertEqual(api._bounded_post_response_review_context(valid), valid)

    def test_post_response_context_handoff_accepts_bounded_research_text_only_for_research_scope(self):
        evidence = 'Retrieved paper title and source excerpt.'
        self.assertEqual(
            api._bounded_post_response_review_context(evidence, 'external_research'),
            evidence,
        )
        self.assertEqual(api._bounded_post_response_review_context(evidence), '')
        self.assertEqual(
            api._bounded_post_response_review_context('x' * 8001, 'external_research'),
            '',
        )

    def test_post_response_context_handoff_accepts_only_linked_historical_affect_record(self):
        record = {
            'status': 'linked_source_record',
            'source_turn_id': 'source-turn-1',
            'event_count': 1,
            'events': [{'cause_attribution': 'internal_drive_tag_only'}],
        }
        evidence = (
            '━━ LINKED PRIOR AFFECT SOURCE RECORD ━━\n'
            'Bounded source-turn provenance follows.\n'
            + json.dumps(record, ensure_ascii=False)
        )
        self.assertEqual(
            api._bounded_post_response_review_context(
                evidence, 'historical_affect_followup',
            ),
            evidence,
        )
        self.assertEqual(
            api._bounded_post_response_review_context(
                evidence.replace('source-turn-1', ''), 'historical_affect_followup',
            ),
            '',
        )
        self.assertEqual(
            api._bounded_post_response_review_context(evidence, 'affect_self_evidence'),
            '',
        )

    async def test_terminal_response_replaces_progressive_prefix_for_clients_and_learning(self):
        class ReplacingPersona(Persona):
            async def get_response_stream(self, text, **kwargs):
                self.stream_kwargs = kwargs
                yield 'A safe progressive sentence. '
                yield {'__meta__': True, 'raw': 'Final approved response'}

        self.runtime.persona = ReplacingPersona()
        async with self.client() as client:
            response = await client.post('/api/interface/chat', json={'text': 'Hello'})

        events = [json.loads(line) for line in response.text.splitlines()]
        self.assertEqual(response.status_code, 200)
        self.assertEqual(events[1], {
            'type': 'delta', 'turn_id': events[0]['turn_id'], 'seq': 2,
            'text': 'A safe progressive sentence. ',
        })
        self.assertEqual(events[-1]['type'], 'done')
        self.assertEqual(events[-1]['final_text'], 'Final approved response')
        self.assertEqual(self.deferred_turns[0][0][1], 'Final approved response')

    async def test_debug_introspection_is_an_explicit_structured_capability(self):
        async with self.client() as client:
            response = await client.post('/api/interface/chat', json={
                'text': 'How are you?', 'debug_introspection': True,
            })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(self.runtime.persona.stream_kwargs['debug_introspection'])

    async def test_rejects_unready_busy_empty_and_cross_site(self):
        async with self.client() as client:
            self.runtime.ready = False
            self.assertEqual((await client.post('/api/interface/chat', json={'text': 'Hi'})).status_code, 503)
            self.runtime.ready = True
            self.assertEqual((await client.post('/api/interface/chat', json={'text': '  '})).status_code, 400)
            self.assertEqual((await client.post('/api/interface/chat', json={'text': ''})).status_code, 422)
            self.assertEqual((await client.post('/api/interface/chat', json={'text': 'Hi'}, headers={'Origin': 'https://untrusted.example'})).status_code, 403)
            self.assertEqual((await client.get('/api/interface/status', headers={'Sec-Fetch-Site': 'cross-site'})).status_code, 403)
            api._turn_lock = SimpleNamespace(locked=lambda: True)
            self.assertEqual((await client.post('/api/interface/chat', json={'text': 'Hi'})).status_code, 409)

    async def test_consecutive_turns_release_reservation(self):
        from unittest.mock import Mock
        self.runtime.llm = Mock()
        async with self.client() as client:
            for number in range(6):
                response = await client.post('/api/interface/chat', json={'text': f'Turn {number}'})
                events = [json.loads(line) for line in response.text.splitlines()]
                self.assertEqual(events[-1]['type'], 'done')
                self.assertFalse(api._turn_lock.locked())
        self.assertEqual(self.runtime.llm.begin_interactive_turn.call_count, 6)
        self.assertEqual(self.runtime.llm.end_interactive_turn.call_count, 6)

    async def test_transcription_rejects_non_wav_and_oversized_uploads(self):
        async with self.client() as client:
            self.assertEqual((await client.post('/api/interface/transcribe', content=b'not audio')).status_code, 400)
            self.assertEqual((await client.post('/api/interface/transcribe', content=b'x' * 4_000_001)).status_code, 413)


if __name__ == '__main__':
    unittest.main()
