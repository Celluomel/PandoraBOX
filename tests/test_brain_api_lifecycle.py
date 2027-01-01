import ast
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


class BrainApiLifecycleTests(unittest.TestCase):
    def test_headless_chat_accepts_and_forwards_client_visible_transcript(self):
        tree = ast.parse((ROOT / "brain.py").read_text(encoding="utf-8"))
        request_model = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.ClassDef) and node.name == "ChatRequest"
        )
        fields = {
            node.target.id for node in request_model.body
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
        }
        self.assertIn("conversation_history", fields)
        handler = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "chat"
        )
        persona_calls = [
            node for node in ast.walk(handler)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get_response_stream"
        ]
        self.assertEqual(len(persona_calls), 2)
        for call in persona_calls:
            self.assertTrue(any(
                kw.arg == "conversation_history"
                and isinstance(kw.value, ast.Name)
                and kw.value.id == "visible_history"
                for kw in call.keywords
            ))
            self.assertTrue(any(
                kw.arg == "record_history"
                and isinstance(kw.value, ast.Compare)
                and isinstance(kw.value.left, ast.Name)
                and kw.value.left.id == "visible_history"
                and len(kw.value.ops) == 1
                and isinstance(kw.value.ops[0], ast.Is)
                and len(kw.value.comparators) == 1
                and isinstance(kw.value.comparators[0], ast.Constant)
                and kw.value.comparators[0].value is None
                for kw in call.keywords
            ))

    def test_full_app_starts_and_stops_brain_api_separately(self):
        tree = ast.parse((ROOT / "app.py").read_text(encoding="utf-8"))
        startup = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "_on_startup"
        )
        shutdown = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "_on_shutdown"
        )
        start_line = next(
            node.lineno for node in ast.walk(startup)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "start_brain_api_server"
        )
        initialize_line = next(
            node.lineno for node in ast.walk(startup)
            if isinstance(node, ast.Await)
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Attribute)
            and node.value.func.attr == "initialize"
        )
        self.assertLess(start_line, initialize_line)
        self.assertTrue(any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "stop_brain_api_server"
            for node in ast.walk(shutdown)
        ))

    def test_headless_launcher_uses_same_server_lifecycle(self):
        source = (ROOT / "brain.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        calls = {
            node.func.id for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        }
        self.assertIn("start_brain_api_server", calls)
        self.assertIn("stop_brain_api_server", calls)
        self.assertIn("parse_args([])", source)

    def test_audit_launcher_recomputes_revision_at_each_launch(self):
        source = (ROOT / "start.bat").read_text(encoding="utf-8")
        self.assertIn('set "LUMINA_AUDIT_GIT_COMMIT="', source)
        self.assertIn("git rev-parse HEAD", source)
        self.assertIn("git status --porcelain -- app.py brain.py core/ cognition/ managers/", source)
        self.assertIn("LUMINA_AUDIT_BRAIN_SOURCE_DIRTY", source)

    def test_headless_chat_passes_advisory_review_metadata_to_deferred_scheduler(self):
        tree = ast.parse((ROOT / "brain.py").read_text(encoding="utf-8"))
        chat = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "chat"
        )
        scheduler_calls = [
            node for node in ast.walk(chat)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "schedule_deferred_cognitive_stages"
        ]
        self.assertEqual(len(scheduler_calls), 2)
        for call in scheduler_calls:
            keyword_values = {keyword.arg: keyword.value for keyword in call.keywords}
            self.assertEqual(
                {"semantic_validation", "semantic_validation_context",
                 "semantic_validation_evidence_scope"} - keyword_values.keys(),
                set(),
            )
        captured_fields = {
            node.args[0].value
            for node in ast.walk(chat)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
            and node.args[0].value.startswith("semantic_validation_")
        }
        self.assertIn("semantic_validation_post_response", captured_fields)
        self.assertIn("semantic_validation_context", captured_fields)
        self.assertIn("semantic_validation_evidence_scope", captured_fields)

    def test_status_routes_tolerate_state_before_orchestrator_is_created(self):
        tree = ast.parse((ROOT / "brain.py").read_text(encoding="utf-8"))
        helper = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "_get_orchestrator"
        )
        self.assertTrue(any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "getattr"
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value == "orchestrator"
            for node in ast.walk(helper)
        ))
        status = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "status"
        )
        self.assertTrue(any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_get_orchestrator"
            for node in ast.walk(status)
        ))
        self.assertFalse(any(
            isinstance(node, ast.Attribute)
            and node.attr == "orchestrator"
            and isinstance(node.value, ast.Name)
            and node.value.id == "state"
            for node in ast.walk(status)
        ))

    def test_headless_status_exposes_audit_launch_identity(self):
        tree = ast.parse((ROOT / "brain.py").read_text(encoding="utf-8"))
        status = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "status"
        )
        self.assertTrue(any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "audit_runtime_identity"
            for node in ast.walk(status)
        ))

    def test_audit_restart_requires_status_and_profile_pid_to_match_listener(self):
        source = (ROOT / "scripts" / "restart_lumina_audit.ps1").read_text(encoding="utf-8")
        self.assertIn("$status.audit_runtime.process_id", source)
        self.assertIn("Get-AuditProfilePath $serverPid", source)
        self.assertIn("[int]$profile.pid -ne $serverPid", source)
        self.assertIn("[int]$status.audit_runtime.process_id -ne $serverPid", source)
        self.assertIn("Get-VerifiedAuditInstance -AllowLegacyApp", source)
        self.assertIn("$wrapper.ExecutablePath -ine $expectedVenv", source)
        self.assertIn("$legacyStatus.audit_runtime.enabled", source)
        self.assertIn("if (-not $AllowLegacyApp", source)
        self.assertIn("$script:LastReadinessFailure", source)
        self.assertIn("failed readiness verification: $reason", source)
        self.assertIn("No readiness reason was recorded.", source)
        self.assertIn("function Compare-AuditRuntimeRevision", source)
        self.assertIn("RuntimeCodeMatchesRepository", source)
        self.assertIn("docs/COGNITIVE_HARNESS_AUDIT_STATUS_", source)
        self.assertIn("AGENTS\\.md", source)
        self.assertIn("docs/COGNITIVE_HARNESS_AUDIT_METHOD\\.md", source)
        self.assertIn("docs/COGNITIVE_HARNESS_SCENARIO_MATRIX\\.md", source)
        self.assertIn("runtimeRelevantPaths.Count -eq 0", source)
        self.assertIn("brain_source_dirty_at_launch", source)
        self.assertIn("Last readiness check:", source)
        self.assertIn("function Get-ShutdownCompleteCount", source)
        self.assertIn("Graceful persistence flush completed", source)
        self.assertIn("ShutdownCompleteBaseline", source)
        self.assertIn("refusing to terminate it", source)
        import re
        pattern_source = re.search(r"\$normalized -notmatch '([^']+)'", source)
        self.assertIsNotNone(pattern_source)
        ignored_path_pattern = re.compile(pattern_source.group(1))
        for path in (
            "AGENTS.md",
            "docs/COGNITIVE_HARNESS_AUDIT_METHOD.md",
            "docs/COGNITIVE_HARNESS_AUDIT_STATUS_2026-11-11.md",
            "docs/COGNITIVE_HARNESS_SCENARIO_MATRIX.md",
            "scripts/restart_lumina_audit.ps1",
            "tests/test_brain_api_lifecycle.py",
        ):
            self.assertRegex(path, ignored_path_pattern)
        self.assertIsNone(ignored_path_pattern.fullmatch("cognition/persona_bridge.py"))

    def test_audit_wrapper_uses_process_specific_module_profile(self):
        source = (ROOT / "scripts" / "audit_llm_calls.py").read_text(encoding="utf-8")
        self.assertIn("_module_execution_profile_path(", source)
        self.assertIn('os.environ["LUMINA_MODULE_AUDIT_OUTPUT"] = str(profile_path)', source)

    def test_shared_brain_api_contains_health_chat_and_flux_peer_routes(self):
        # Avoid importing brain.py here: it initializes the full cognitive
        # runtime as an import side effect. Verify both launchers mount the
        # same route module; route-level behavior is covered separately.
        for filename in ("brain.py", "app.py"):
            tree = ast.parse((ROOT / filename).read_text(encoding="utf-8"))
            imports_shared_routes = any(
                isinstance(node, ast.ImportFrom)
                and node.module == "core.lumina_peer_api"
                and any(alias.name == "mount_lumina_peer_routes" for alias in node.names)
                for node in ast.walk(tree)
            )
            mounts_shared_routes = any(
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "mount_lumina_peer_routes"
                for node in ast.walk(tree)
            )
            self.assertTrue(imports_shared_routes, filename)
            self.assertTrue(mounts_shared_routes, filename)

    def test_listener_uses_configured_loopback_host_and_api_port(self):
        if importlib.util.find_spec("uvicorn") is None:
            self.skipTest("Uvicorn is not installed in this test environment")
        from core.brain_api_server import start_brain_api_server, stop_brain_api_server

        api = object()
        settings = SimpleNamespace(BRAIN_API_HOST="127.0.0.1", BRAIN_API_PORT=8765)
        class _ImmediateThread:
            def __init__(self, target, **_kwargs):
                self.target = target

            def start(self):
                self.target()

            def is_alive(self):
                return False

            def join(self, timeout=None):
                return None

        with patch("core.brain_api_server.uvicorn.Config") as config_cls, \
                patch("core.brain_api_server.uvicorn.Server") as server_cls, \
                patch("core.brain_api_server.asyncio.run") as asyncio_run, \
                patch("core.brain_api_server.threading.Thread", _ImmediateThread):
            server = server_cls.return_value
            server.started = True
            server.serve = lambda: None
            listener = start_brain_api_server(settings, api)
            asyncio_run.assert_called_once()
            config_cls.assert_called_once_with(
                app=api, host="127.0.0.1", port=8765,
                log_level="warning", access_log=False,
            )
            self.assertEqual((listener.host, listener.port), ("127.0.0.1", 8765))
            stop_brain_api_server(listener)
            self.assertTrue(server.should_exit)


if __name__ == "__main__":
    unittest.main()
