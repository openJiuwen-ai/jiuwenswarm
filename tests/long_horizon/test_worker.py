"""Native transport integration tests with a fake executable, never a model."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from unittest.mock import patch

import yaml

from jiuwenswarm.channels.process_cli.protocol.model import OneShotRunInput
from jiuwenswarm.long_horizon import benchmark_write_guard as guard_module
from jiuwenswarm.long_horizon.worker import (
    BASE_COMMIT, JiuwenWorker, READ_ONLY_TOOLS, WorkerBudgetExhaustedError,
    WorkerConfigurationError, WorkerExecutionError, WorkerProtocolError,
    WorkerTimeoutError, _PUBLIC_REGRESSION_CHECK_GUIDANCE,
    normalize_tool_events, select_native_final_response,
)


_FAKE_HEADER = """
import json, os, pathlib, signal, subprocess, sys, time
request = json.load(sys.stdin)
assert sys.argv[1:] == ['--run-json', '-']
def event(sequence=0, kind='chat.final', payload=None):
    return dict(schema_version='0.1', type='event', sequence=sequence,
                request_id=request['request_id'], session_id='real-native-session',
                event_type=kind, payload=payload)
def result(sequence=0, status='completed', exit_code=0, output='done', error=None):
    return dict(schema_version='0.1', type='result', sequence=sequence,
                request_id=request['request_id'], session_id='real-native-session',
                status=status, exit_code=exit_code, output=output, error=error,
                usage={'input_tokens': 11, 'output_tokens': 7})
def emit(record):
    print(json.dumps(record), flush=True)
"""


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.template = self.root / "config.yaml"
        self.template.write_text("models:\n  default:\n    api_key: ${TEST_MODEL_API_KEY}\npermissions:\n  defaults:\n    '*': allow\n  rules:\n    - id: allow-bash\n      tools: [bash]\n      action: allow\n")

    def tearDown(self):
        self.temp.cleanup()

    def worker(self, body: str) -> JiuwenWorker:
        executable = self.root / "fake-native"
        executable.write_text(f"#!{sys.executable}\n" + textwrap.dedent(_FAKE_HEADER) + textwrap.dedent(body))
        executable.chmod(0o755)
        worker = JiuwenWorker(executable, self.template, default_timeout_seconds=3)
        native_startup = worker._native_startup

        def fake_startup(*, state, read_only, environment=None):
            # These protocol controls intentionally execute the fake binary.
            # Real companion bootstrap isolation is covered by test_native_stage_writes.
            return native_startup(state=state, read_only=False, environment=environment)

        worker._native_startup = fake_startup
        return worker

    async def run_worker(self, worker: JiuwenWorker, **kwargs):
        return await worker.run(stage="test", prompt="inspect task", workspace=self.workspace,
                                output_dir=self.root / "stage", **kwargs)

    def metadata(self) -> dict:
        return json.loads((self.root / "stage/metadata.json").read_text())

    async def test_benchmark_absolute_source_mapping_reaches_native_request(self):
        worker = self.worker("""
        assert request['input'].endswith('inspect task')
        assert request['workspace']['cwd'] in request['input']
        assert 'Preserve existing test files' in request['input']
        emit(result())
        """)
        worker.benchmark_source_root = self.root / 'original-source'
        await self.run_worker(worker)
        request = json.loads((self.root / 'stage/request.json').read_text())
        self.assertIn(str(worker.benchmark_source_root), request['input'])
        self.assertIn('Keep the original baseline unchanged', request['input'])
        self.assertEqual(self.metadata()['workspace'], str(self.workspace))

    async def test_guidance_reaches_fake_native_subprocess_only_for_writable_roles(self):
        """The fake executable receives the prompt built from the caller's role."""
        guidance = _PUBLIC_REGRESSION_CHECK_GUIDANCE
        for read_only, expected in ((True, 0), (False, 1)):
            with self.subTest(read_only=read_only):
                worker = self.worker(f"""
                expected = {expected}
                guidance = {guidance!r}
                received = request['input'].count(guidance)
                assert received == expected, received
                emit(result(output=str(received)))
                """)
                worker.benchmark_source_root = self.root / 'original-source'
                output_dir = self.root / f'stage-guidance-{expected}'
                result = await worker.run(
                    stage='test', prompt='inspect task', workspace=self.workspace,
                    output_dir=output_dir, read_only=read_only)
                request = json.loads((output_dir / 'request.json').read_text())
                self.assertEqual(request['input'].count(guidance), expected)
                self.assertEqual(result.final_text, str(expected))
                metadata = json.loads((output_dir / 'metadata.json').read_text())
                self.assertEqual(metadata['read_only'], read_only)

    async def test_guard_receipt_failure_rejects_native_success_and_preserves_candidate(self):
        """Real transport/audit with controller setup stubbed, without UID isolation."""
        tests = self.workspace / "tests"
        tests.mkdir()
        (tests / "original.py").write_text("public baseline\n")
        for args in (["init", "-q"], ["add", "tests/original.py"]):
            subprocess.run(["git", "-C", str(self.workspace), *args],
                           stdin=subprocess.DEVNULL, capture_output=True, check=True)
        untracked = tests / "untracked.dat"
        untracked.write_text("original untracked content\n")
        worker = self.worker('''
        root = pathlib.Path(request['workspace']['cwd'])
        target = root / 'tests/untracked.dat'
        target.chmod(0o644)
        target.write_text('retained violation')
        (root / 'source.py').write_text('retained source candidate')
        (root / 'checks').mkdir()
        (root / 'checks/new.py').write_text('retained check candidate')
        emit(result())
        ''')
        worker.benchmark_source_root = self.workspace
        worker.benchmark_write_guard = True
        real_prefix = guard_module.BenchmarkWriteGuard.command_prefix
        anchor = self.root / "guard-lock"
        def local_path(value):
            if str(value) == "/usr/bin/setpriv":
                # Only satisfy the setup preflight in this transport/audit
                # control; no privileged child is launched here.
                return Path(sys.executable)
            return anchor if str(value) == "/opt/jiuwenswarm-bench/.native-write-guard.lock" else Path(value)
        # Keep the content-audit control portable to case-insensitive filesystems.
        # LinuxWriteGuardTests separately exercises every reserved case variant.
        namespaces = tuple(sorted({name.casefold() for name in guard_module.reserved_names()}))
        with patch.object(guard_module, "reserved_names", return_value=namespaces), \
             patch.object(guard_module, "Path", side_effect=local_path), \
             patch.object(guard_module.sys, "platform", "linux"), \
             patch.object(guard_module.platform, "machine", return_value="x86_64"), \
             patch.object(guard_module.os, "geteuid", return_value=0), \
             patch.object(guard_module, "_pidfd_open", side_effect=lambda _: os.open(os.devnull, os.O_RDONLY)), \
             patch.object(guard_module.os, "chown"), \
             patch.object(guard_module.BenchmarkWriteGuard, "_traversable_parents"), \
             patch.object(guard_module.BenchmarkWriteGuard, "_processes", return_value=[]), \
             patch.object(guard_module.BenchmarkWriteGuard, "command_prefix", property(
                 lambda guard: () if guard.prepared else real_prefix.fget(guard))):
            with self.assertRaises(WorkerExecutionError) as caught:
                await self.run_worker(worker)
        self.assertEqual(caught.exception.code, "NATIVE_WRITE_GUARD_INTEGRITY_FAILED")
        receipt = json.loads((self.root / "stage/native-write-guard.json").read_text())
        metadata = self.metadata()
        policy = worker.benchmark_workspace_policy
        self.assertEqual(receipt, metadata["native_write_guard"])
        self.assertEqual(receipt["policy"], policy["native_write_guard"])
        self.assertEqual(receipt["public_inventory_sha256"], policy["public_inventory_sha256"])
        self.assertEqual(receipt["status"], "integrity_failed")
        self.assertIn("tests/untracked.dat", receipt["violations"])
        self.assertFalse(receipt["candidate_filtering"])
        self.assertEqual(untracked.read_text(), "retained violation")
        self.assertEqual((self.workspace / "source.py").read_text(), "retained source candidate")
        self.assertEqual((self.workspace / "checks/new.py").read_text(), "retained check candidate")

    async def test_workspace_policy_change_refuses_native_session_continuation(self):
        worker = self.worker('emit(result())')
        worker.benchmark_source_root = self.root / 'source-one'
        first = await self.run_worker(worker)
        worker.benchmark_source_root = self.root / 'source-two'
        with self.assertRaises(WorkerConfigurationError) as caught:
            await worker.run(stage='test', prompt='inspect task', workspace=self.workspace,
                output_dir=self.root / 'second', session_id=first.session_id)
        self.assertEqual(caught.exception.code, 'CONTINUATION_IDENTITY_MISMATCH')

    async def test_native_schema_state_and_readonly_policy(self):
        worker = self.worker("""
        state = pathlib.Path(os.environ['JIUWENSWARM_DATA_DIR'])
        assert state == pathlib.Path.cwd()
        assert os.environ['JIUWENSWARM_CONFIG_DIR'] == str(state / 'config')
        assert pathlib.Path(request['workspace']['cwd']).is_dir()
        assert request['mode'] == 'agent.code.normal'
        assert 'agent' not in request
        emit(event(payload={'content':'thinking'}))
        emit(result(sequence=1, output='{"locations":[]}'))
        """)
        result = await self.run_worker(worker, read_only=True, schema={"type": "object"})
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.session_id, "real-native-session")
        self.assertEqual(result.usage, {"input_tokens": 11, "output_tokens": 7})
        request = json.loads((self.root / "stage/request.json").read_text())
        OneShotRunInput.from_dict(request)
        self.assertIn("JSON Schema", request["input"])
        config = yaml.safe_load((self.root / "stage/state/config/config.yaml").read_text())
        self.assertEqual(config["permissions"]["defaults"], {"*": "deny"})
        self.assertEqual({name for name, level in config["permissions"]["tools"].items() if level == "allow"}, set(READ_ONLY_TOOLS))
        for name in ("bash", "write_file", "edit_file", "subagent_spawn", "tool_call"):
            self.assertEqual(config["permissions"]["tools"][name], "deny")
        self.assertEqual(config["permissions"]["rules"], [])
        self.assertEqual(config["models"]["default"]["api_key"], "${TEST_MODEL_API_KEY}")
        self.assertEqual(config["modes"]["code"]["tool_policy"], "configured")
        metadata = self.metadata()
        self.assertEqual(metadata["source"]["base_commit"], BASE_COMMIT)
        self.assertIn("checkout_commit", metadata["source"])
        self.assertEqual(metadata["actual_exit_code"], 0)
        self.assertEqual(metadata["automatic_stage_retries"], 0)
        self.assertEqual(result.events[0]["event_type"], "chat.final")
        self.assertEqual(len((self.root / "stage/events.jsonl").read_text().splitlines()), 2)

    async def test_normal_stage_uses_native_default_agent(self):
        worker = self.worker("assert 'agent' not in request\nemit(result())\n")
        await self.run_worker(worker)

    async def test_upstream_base_is_separate_from_actual_fork_commit(self):
        worker = self.worker("emit(result())")
        fork_sha = "a" * 40
        worker.source_commit = fork_sha
        with patch.dict(os.environ, {"JIUWENSWARM_AGENT_COMMIT": fork_sha}):
            await self.run_worker(worker)
        source = self.metadata()["source"]
        self.assertEqual(source["base_commit"], BASE_COMMIT)
        self.assertEqual(source["implementation_source_commit"], fork_sha)
        self.assertEqual(source["declared_source_commit"], fork_sha)

    async def test_final_segment_not_run_commentary_drives_structured_response(self):
        # Shape observed in synthetic v1: one output phase spans commentary,
        # tools and JSON deltas; final_mode explicitly identifies the last segment.
        worker = self.worker("""
        emit(event(kind='chat.output_phase', payload={'output_phase_id':'phase'}))
        emit(event(sequence=1, kind='chat.delta', payload={'content':"I'll inspect the frozen repository."}))
        emit(event(sequence=2, kind='chat.tool_call', payload={'tool_call':{'tool_call_id':'read1','name':'read_file','arguments':{'file_path':'cache.py'}}}))
        emit(event(sequence=3, kind='chat.tool_result', payload={'tool_result':{'tool_call_id':'read1','tool_name':'read_file','success':True,'result':'fixture bytes'}}))
        emit(event(sequence=4, kind='chat.delta', payload={'content':'{"ok":'}))
        emit(event(sequence=5, kind='chat.delta', payload={'content':'true}'}))
        emit(event(sequence=6, kind='chat.final', payload={'content':'{"ok":true}', 'final_mode':'patch_segment', 'output_phase_id':'phase', 'execution_id':'execution'}))
        emit(event(sequence=7, kind='chat.usage_summary', payload={'usage':{'output_tokens':7}}))
        emit(result(sequence=8, output='I will inspect the frozen repository.{"ok":true}'))
        """)
        result = await self.run_worker(worker, schema={"type": "object"})
        self.assertEqual(json.loads(result.final_text), {"ok": True})
        terminal = json.loads((self.root / "stage/terminal-result.json").read_text())
        self.assertTrue(terminal["output"].startswith("I will inspect"))
        selected = json.loads((self.root / "stage/final-response.json").read_text())
        self.assertEqual(selected["text"], '{"ok":true}')
        self.assertEqual(selected["native_sequence"], 6)
        self.assertEqual(self.metadata()["final_response"]["source"], "native_chat_final")

    async def test_native_config_rewrite_has_distinct_archived_hash(self):
        worker = self.worker("""
        path = pathlib.Path(os.environ['JIUWENSWARM_CONFIG_DIR']) / 'config.yaml'
        path.write_text(path.read_text() + '\\n# native defaults merged\\n')
        emit(result())
        """)
        await self.run_worker(worker)
        metadata = self.metadata()
        self.assertNotEqual(metadata["requested_config_sha256"], metadata["archived_config_sha256"])

    async def test_no_fake_session_resume(self):
        with self.assertRaises(WorkerConfigurationError) as context:
            await self.run_worker(self.worker("raise AssertionError('must not run')"), session_id="old")
        self.assertEqual(context.exception.code, "UNKNOWN_SESSION")

    async def continue_worker(self, worker, previous, **kwargs):
        arguments = dict(stage="test", prompt="correct the format", workspace=self.workspace,
                         output_dir=self.root / "correction", session_id=previous.session_id)
        arguments.update(kwargs)
        return await worker.run(**arguments)

    async def test_continuation_reuses_native_history_with_immutable_call_receipts(self):
        worker = self.worker("""
        state = pathlib.Path(os.environ['JIUWENSWARM_DATA_DIR'])
        history = state / 'history.json'
        config = state / 'config/config.yaml'
        if request.get('session_id'):
            assert request['session_id'] == 'real-native-session'
            assert json.loads(history.read_text()) == ['first native turn']
            assert '# native turn 1' in config.read_text()
            assert 'correct the format' in request['input']
            history.write_text(json.dumps(['first native turn', 'native correction']))
            config.write_text(config.read_text() + '\\n# native turn 2\\n')
            emit(event(payload={'content':'second', 'final_mode':'patch_segment'}))
            emit(result(sequence=1, output='second'))
        else:
            history.write_text(json.dumps(['first native turn']))
            config.write_text(config.read_text() + '\\n# native turn 1\\n')
            emit(event(payload={'content':'first', 'final_mode':'patch_segment'}))
            emit(result(sequence=1, output='first'))
        """)
        schema = {"type": "object", "description": "unicode 中文"}
        first = await self.run_worker(worker, read_only=True, schema=schema)
        first_metadata = self.metadata()
        original = {p.name: p.read_bytes() for p in (self.root / "stage").iterdir() if p.is_file()}
        second = await self.continue_worker(worker, first, read_only=True, schema=schema, timeout_seconds=600)
        metadata = json.loads((self.root / "correction/metadata.json").read_text())
        request = json.loads((self.root / "correction/request.json").read_text())
        self.assertEqual(request["session_id"], first.session_id)
        self.assertEqual(second.session_id, first.session_id)
        self.assertNotEqual(metadata["request_id"], first_metadata["request_id"])
        self.assertEqual(metadata["state_dir"], first_metadata["state_dir"])
        self.assertFalse((self.root / "correction/state").exists())
        self.assertEqual(second.final_text, "second")
        self.assertEqual(len(second.events), 1)
        self.assertEqual(second.usage, first.usage)  # per call, never accumulated twice
        self.assertEqual(metadata["session_deadline_monotonic"], first_metadata["session_deadline_monotonic"])
        self.assertEqual(metadata["session_budget_seconds"], first_metadata["requested_timeout_seconds"])
        self.assertLessEqual(metadata["timeout_seconds"], metadata["session_deadline_monotonic"] - metadata["timeout_admitted_monotonic"])
        self.assertEqual(metadata["requested_timeout_seconds"], 600)
        self.assertEqual(first_metadata["session_lineage"]["previous_artifact_sha256"], {})
        lineage = metadata["session_lineage"]
        self.assertEqual(lineage["continuation_index"], 1)
        self.assertEqual(lineage["origin_output_dir"], str((self.root / "stage").resolve()))
        self.assertEqual(lineage["previous_request_id"], first_metadata["request_id"])
        self.assertEqual(lineage["previous_receipt_sha256"], hashlib.sha256(original["metadata.json"]).hexdigest())
        self.assertEqual(set(lineage["previous_artifact_sha256"]), {
            "metadata.json", "request.json", "events.jsonl", "terminal-result.json", "final-response.json",
            "usage.json", "native-config.before.yaml", "native-config.after.yaml"})
        for name, digest in lineage["previous_artifact_sha256"].items():
            self.assertEqual(digest, hashlib.sha256(original[name]).hexdigest())
        for name, content in original.items():
            self.assertEqual((self.root / "stage" / name).read_bytes(), content)
        self.assertEqual(metadata["requested_config_sha256"], first_metadata["archived_config_sha256"])
        self.assertNotEqual(metadata["archived_config_sha256"], metadata["requested_config_sha256"])
        self.assertEqual(metadata["continuation_identity_sha256"], first_metadata["continuation_identity_sha256"])

    async def test_continuation_rejects_identity_and_environment_changes(self):
        worker = self.worker("emit(result())")
        with patch.dict(os.environ, {"TEST_MODEL_API_KEY": "original-provider-credential"}):
            first = await self.run_worker(worker)
            other_workspace = self.root / "other-workspace"
            other_workspace.mkdir()
            for changes in ({"stage": "different"}, {"workspace": other_workspace},
                            {"read_only": True}, {"schema": {"type": "object"}}, {"tool_policy": "none"}):
                with self.subTest(changes=changes):
                    with self.assertRaises(WorkerConfigurationError) as caught:
                        await self.continue_worker(worker, first, **changes)
                    self.assertEqual(caught.exception.code, "CONTINUATION_IDENTITY_MISMATCH")
            with patch.dict(os.environ, {"TEST_MODEL_API_KEY": "different-provider-credential"}):
                with self.assertRaises(WorkerConfigurationError) as caught:
                    await self.continue_worker(worker, first)
                self.assertEqual(caught.exception.code, "CONTINUATION_IDENTITY_MISMATCH")
            original_source = worker.source_commit
            worker.source_commit = "b" * 40
            with self.assertRaises(WorkerConfigurationError) as caught:
                await self.continue_worker(worker, first)
            self.assertEqual(caught.exception.code, "CONTINUATION_IDENTITY_MISMATCH")
            worker.source_commit = original_source
            original_template = self.template.read_bytes()
            self.template.write_bytes(original_template + b"\n# changed template\n")
            with self.assertRaises(WorkerConfigurationError) as caught:
                await self.continue_worker(worker, first)
            self.assertEqual(caught.exception.code, "CONTINUATION_IDENTITY_MISMATCH")
            self.template.write_bytes(original_template)
            # Rejected admission did not execute or consume an otherwise valid lease.
            self.assertFalse((self.root / "correction").exists())
            await self.continue_worker(worker, first)

    async def test_unknown_tool_policy_is_not_a_silent_config_fallback(self):
        worker = self.worker("raise AssertionError('must not execute')")
        with self.assertRaises(WorkerConfigurationError) as caught:
            await self.run_worker(worker, tool_policy="off")
        self.assertEqual(caught.exception.code, "INVALID_TOOL_POLICY")
        self.assertFalse((self.root / "stage").exists())

    async def test_tool_free_policy_requires_native_proof_on_each_request(self):
        worker = self.worker("""
        config = pathlib.Path(os.environ['JIUWENSWARM_CONFIG_DIR']) / 'config.yaml'
        assert 'tool_policy: none' in config.read_text()
        if not request.get('session_id'):
            emit(event(kind='chat.tool_policy', payload={'policy':'none','registered_tools':[],'verified':True,'profile':'code.no-tools.v1'}))
            emit(result(sequence=1))
        else:
            emit(result())
        """)
        first = await self.run_worker(worker, tool_policy="none", read_only=True)
        self.assertEqual(self.metadata()["tool_policy"], "none")
        self.assertEqual(self.metadata()["tool_policy_proof_sequences"], [0])
        with self.assertRaises(WorkerProtocolError) as caught:
            await self.continue_worker(worker, first, tool_policy="none", read_only=True)
        self.assertEqual(caught.exception.code, "MISSING_TOOL_POLICY_PROOF")

    async def test_tool_free_policy_stops_observed_tool_attempt(self):
        worker = self.worker("""
        emit(event(kind='chat.tool_policy', payload={'policy':'none','registered_tools':[],'verified':True,'profile':'code.no-tools.v1'}))
        emit(event(sequence=1, kind='chat.tool_call', payload={'tool_call':{'tool_call_id':'1','name':'read_file','arguments':{'file_path':'x'}}}))
        time.sleep(0.5)
        pathlib.Path('must-not-continue').touch()
        emit(result(sequence=2))
        """)
        with self.assertRaises(WorkerProtocolError) as caught:
            await self.run_worker(worker, tool_policy="none")
        self.assertEqual(caught.exception.code, "TOOL_POLICY_VIOLATION")
        self.assertFalse((self.root / "stage/state/must-not-continue").exists())

    async def test_tool_free_policy_rejects_unverified_registration_claim(self):
        worker = self.worker("""
        emit(event(kind='chat.tool_policy', payload={'policy':'none','registered_tools':['read_file'],'verified':True,'profile':'code.no-tools.v1'}))
        emit(result(sequence=1))
        """)
        with self.assertRaises(WorkerProtocolError) as caught:
            await self.run_worker(worker, tool_policy="none")
        self.assertEqual(caught.exception.code, "INVALID_TOOL_POLICY_PROOF")

    async def test_native_merged_environment_references_are_bound_to_session(self):
        worker = self.worker("""
        if not request.get('session_id'):
            config = pathlib.Path(os.environ['JIUWENSWARM_CONFIG_DIR']) / 'config.yaml'
            config.write_text(config.read_text() + '\\nextra_model: ${TEST_EXTRA_MODEL}\\n')
        emit(result())
        """)
        with patch.dict(os.environ, {"TEST_EXTRA_MODEL": "initial-model"}):
            first = await self.run_worker(worker)
            self.assertNotEqual(self.metadata()["requested_config_environment_sha256"], self.metadata()["archived_config_environment_sha256"])
            with patch.dict(os.environ, {"TEST_EXTRA_MODEL": "changed-model"}):
                with self.assertRaises(WorkerConfigurationError) as caught:
                    await self.continue_worker(worker, first)
                self.assertEqual(caught.exception.code, "CONTINUATION_ENVIRONMENT_CHANGED")
            await self.continue_worker(worker, first)

    async def test_continuation_rejects_shared_config_and_prior_receipt_drift(self):
        worker = self.worker("emit(result())")
        first = await self.run_worker(worker)
        config = self.root / "stage/state/config/config.yaml"
        original = config.read_bytes()
        config.write_bytes(original + b"\n# external change\n")
        with self.assertRaises(WorkerConfigurationError) as caught:
            await self.continue_worker(worker, first)
        self.assertEqual(caught.exception.code, "CONTINUATION_CONFIG_CHANGED")
        config.write_bytes(original)
        (self.root / "stage/usage.json").unlink()
        with self.assertRaises(WorkerConfigurationError) as caught:
            await self.continue_worker(worker, first)
        self.assertEqual(caught.exception.code, "CONTINUATION_RECEIPT_CHANGED")
        self.assertFalse((self.root / "correction").exists())

    async def test_continuation_cannot_reset_an_expired_deadline(self):
        worker = self.worker("emit(result())")
        first = await self.run_worker(worker)
        worker._sessions[first.session_id].deadline_monotonic = time.monotonic() - 1
        with self.assertRaises(WorkerTimeoutError):
            await self.continue_worker(worker, first, timeout_seconds=600)
        self.assertFalse((self.root / "correction").exists())
        with self.assertRaises(WorkerConfigurationError) as caught:
            await self.continue_worker(worker, first)
        self.assertEqual(caught.exception.code, "SESSION_NOT_RESUMABLE")

    async def test_three_call_chain_rejects_tampered_older_receipt(self):
        worker = self.worker("emit(result())")
        first = await self.run_worker(worker)
        second = await self.continue_worker(worker, first)
        (self.root / "stage/usage.json").write_text('{"input_tokens": 0}')
        with self.assertRaises(WorkerConfigurationError) as caught:
            await self.continue_worker(worker, second, output_dir=self.root / "third")
        self.assertEqual(caught.exception.code, "CONTINUATION_RECEIPT_CHANGED")
        self.assertFalse((self.root / "third").exists())

    async def test_correction_artifacts_cannot_live_in_mutable_native_state(self):
        worker = self.worker("emit(result())")
        first = await self.run_worker(worker)
        with self.assertRaises(WorkerConfigurationError) as caught:
            await self.continue_worker(worker, first, output_dir=self.root / "stage/state/logs/correction")
        self.assertEqual(caught.exception.code, "OUTPUT_INSIDE_STATE")
        self.assertFalse((self.root / "stage/state/logs/correction").exists())

    async def test_concurrent_continuation_is_rejected_without_forking(self):
        worker = self.worker("""
        if request.get('session_id'):
            pathlib.Path('correction-started').touch()
            time.sleep(0.25)
        emit(result())
        """)
        first = await self.run_worker(worker)
        pending = asyncio.create_task(self.continue_worker(worker, first))
        for _ in range(100):
            if (self.root / "stage/state/correction-started").exists():
                break
            await asyncio.sleep(0.01)
        with self.assertRaises(WorkerConfigurationError) as caught:
            await self.continue_worker(worker, first, output_dir=self.root / "competing-correction")
        self.assertEqual(caught.exception.code, "SESSION_BUSY")
        await pending
        self.assertFalse((self.root / "competing-correction").exists())

    async def test_shorter_continuation_timeout_includes_preparation_and_spawn(self):
        worker = self.worker("""
        if request.get('session_id'):
            time.sleep(0.45)
            pathlib.Path('past-call-deadline').touch()
        emit(result())
        """)
        first = await self.run_worker(worker)
        create_process = asyncio.create_subprocess_exec

        async def delayed_spawn(*args, **kwargs):
            process = await create_process(*args, **kwargs)
            await asyncio.sleep(0.2)
            return process

        with patch("jiuwenswarm.long_horizon.worker.asyncio.create_subprocess_exec", delayed_spawn):
            with self.assertRaises(WorkerTimeoutError):
                await self.continue_worker(worker, first, timeout_seconds=0.3)
        metadata = json.loads((self.root / "correction/metadata.json").read_text())
        self.assertAlmostEqual(metadata["call_deadline_monotonic"], metadata["call_admitted_monotonic"] + 0.3)
        self.assertLess(metadata["call_deadline_monotonic"], metadata["session_deadline_monotonic"])
        self.assertFalse((self.root / "stage/state/past-call-deadline").exists())

    async def test_failed_budget_timeout_and_cancelled_continuations_are_not_resumable(self):
        cases = {
            "failed": ("emit(result(status='failed', exit_code=1, error={'code':'TEST_FAILURE','message':'fixture failure','retryable':False,'details':{}})); sys.exit(1)", WorkerExecutionError),
            "budget": ("emit(event(kind='chat.usage_metadata', payload={'metadata':{'usage_metadata':{'finish_reason':'length'}}})); time.sleep(60)", WorkerBudgetExhaustedError),
            "timeout": ("time.sleep(60)", WorkerTimeoutError),
            "cancelled": ("time.sleep(60)", asyncio.CancelledError),
        }
        for name, (behavior, exception) in cases.items():
            with self.subTest(name=name):
                worker = self.worker("if request.get('session_id'):\n    " + behavior + "\nelse:\n    emit(result())\n")
                first = await worker.run(stage="test", prompt="initial", workspace=self.workspace,
                                         output_dir=self.root / (name + "-first"))
                output = self.root / (name + "-correction")
                task = asyncio.create_task(self.continue_worker(worker, first, output_dir=output, timeout_seconds=0.3))
                if name == "cancelled":
                    for _ in range(100):
                        if (output / "events.jsonl").exists():
                            break
                        await asyncio.sleep(0.01)
                    task.cancel()
                with self.assertRaises(exception):
                    await task
                with self.assertRaises(WorkerConfigurationError) as caught:
                    await self.continue_worker(worker, first, output_dir=self.root / (name + "-forbidden-retry"))
                self.assertEqual(caught.exception.code, "SESSION_NOT_RESUMABLE")

    async def test_continuation_does_not_accept_a_different_native_session(self):
        worker = self.worker("""
        record = result()
        if request.get('session_id'):
            record['session_id'] = 'different-session'
        emit(record)
        """)
        first = await self.run_worker(worker)
        with self.assertRaises(WorkerProtocolError):
            await self.continue_worker(worker, first)
        metadata = json.loads((self.root / "correction/metadata.json").read_text())
        self.assertEqual(metadata["status"], "failed")
        self.assertEqual(metadata["protocol_error"], "INVALID_JSONL")

    async def test_redaction_does_not_rewrite_native_persistent_history(self):
        worker = self.worker("""
        state = pathlib.Path(os.environ['JIUWENSWARM_DATA_DIR'])
        history = state / 'agent/sessions/history.json'
        if request.get('session_id'):
            assert history.read_text() == os.environ['TEST_MODEL_API_KEY']
        else:
            history.parent.mkdir(parents=True)
            history.write_text(os.environ['TEST_MODEL_API_KEY'])
            log = state / 'agent/.logs/provider.log'
            log.parent.mkdir(parents=True)
            log.write_text(os.environ['TEST_MODEL_API_KEY'])
        emit(result())
        """)
        secret = "private-provider-credential-12345678"
        with patch.dict(os.environ, {"TEST_MODEL_API_KEY": secret}):
            first = await self.run_worker(worker)
            await self.continue_worker(worker, first)
        self.assertEqual((self.root / "stage/state/agent/sessions/history.json").read_text(), secret)
        self.assertNotIn(secret, (self.root / "stage/state/agent/.logs/provider.log").read_text())
        self.assertEqual((self.root / "stage/state").stat().st_mode & 0o777, 0o700)
        for directory in (self.root / "stage", self.root / "correction"):
            for path in directory.iterdir():
                if path.is_file():
                    self.assertNotIn(secret, path.read_text())

    async def test_inline_credentials_rejected_before_start(self):
        self.template.write_text("models:\n  api_key: hardcoded-secret-value\n")
        with self.assertRaises(WorkerConfigurationError):
            await self.run_worker(self.worker("raise AssertionError('must not run')"))
        self.assertEqual(self.metadata()["status"], "configuration_failed")
        self.assertFalse((self.root / "stage/state/config/config.yaml").exists())

    async def test_packaged_config_reaches_native_with_browser_key_lookup(self):
        from importlib.resources import files

        self.template.write_bytes(files("jiuwenswarm.resources").joinpath("config.yaml").read_bytes())
        name = yaml.safe_load(self.template.read_text())["browser"]["decision"]["api_key_env"]
        worker = self.worker("""
        import yaml
        config = pathlib.Path(os.environ['JIUWENSWARM_CONFIG_DIR']) / 'config.yaml'
        assert yaml.safe_load(config.read_text())['browser']['decision']['api_key_env'] == 'OPENROUTER_API_KEY'
        emit(result())
        """)
        with patch.dict(os.environ, {name: "synthetic-browser-credential"}):
            first = await self.run_worker(worker)
        self.assertEqual(first.status, "completed")
        archived = (self.root / "stage/native-config.before.yaml").read_text()
        self.assertNotIn("synthetic-browser-credential", archived)
        with patch.dict(os.environ, {name: "rotated-synthetic-browser-credential"}):
            with self.assertRaises(WorkerConfigurationError) as caught:
                await self.continue_worker(worker, first)
        self.assertEqual(caught.exception.code, "CONTINUATION_IDENTITY_MISMATCH")

    async def test_browser_key_name_exception_is_scoped_to_its_config_field(self):
        worker = self.worker("raise AssertionError('must not run')")
        for index, config in enumerate((
            {"browser": {"decision": {"api_key": "OPENROUTER_API_KEY"}}},
            {"models": {"api_key_env": "OPENROUTER_API_KEY"}},
            {"extra": [{"browser": {"decision": {"api_key_env": "OPENROUTER_API_KEY"}}}]},
            {"browser": {"decision": {"api_key_env": "inline-test-credential"}}},
            {"browser": {"decision": {"api_key_env": "unverified_literal"}}},
            {"browser": {"decision": {"api_key_env": ["OPENROUTER_API_KEY"]}}},
        )):
            with self.subTest(config=config):
                self.template.write_text(yaml.safe_dump(config))
                output = self.root / f"invalid-{index}"
                with self.assertRaises(WorkerConfigurationError) as caught:
                    await worker.run(stage="test", prompt="inspect", workspace=self.workspace, output_dir=output)
                self.assertEqual(caught.exception.code, "INVALID_CONFIG")
                self.assertFalse((output / "state/config/config.yaml").exists())

    async def test_documented_browser_key_names_are_accepted_when_unset(self):
        for name in ("OPENROUTER_API_KEY", "TYPESAFE_API_KEY", "API_KEY"):
            with self.subTest(name=name):
                self.template.write_text(yaml.safe_dump({"browser": {"decision": {"api_key_env": name}}}))
                worker = self.worker("emit(result())")
                env = dict(os.environ)
                env.pop(name, None)
                result = await worker.run(stage="test", prompt="inspect", workspace=self.workspace,
                                          output_dir=self.root / name, environment=env)
                self.assertEqual(result.status, "completed")

    async def test_literal_default_credential_rejected(self):
        self.template.write_text("api_key: ${KEY:-literal-secret}\n")
        with self.assertRaises(WorkerConfigurationError):
            await self.run_worker(self.worker("raise AssertionError('must not run')"))

    async def test_immutable_output_and_no_retry(self):
        worker = self.worker("emit(result())")
        await self.run_worker(worker)
        original = (self.root / "stage/metadata.json").read_bytes()
        with self.assertRaises(WorkerConfigurationError):
            await self.run_worker(worker)
        self.assertEqual(original, (self.root / "stage/metadata.json").read_bytes())

    async def test_duplicate_terminal_is_protocol_failure(self):
        worker = self.worker("emit(result())\nemit(result(sequence=1))")
        with self.assertRaises(WorkerProtocolError) as context:
            await self.run_worker(worker)
        self.assertEqual(context.exception.result.status, "failed")
        self.assertIn("[record rejected (ValueError); no content retained]",
                      (self.root / "stage/stdout.jsonl").read_text())

    async def test_junk_stdout_and_duplicate_json_fields_are_rejected(self):
        for body in ("print('debug', flush=True)\nemit(result())",
                     "print('{\"type\":\"event\",\"type\":\"result\"}')\nemit(result())"):
            worker = self.worker(body)
            output = self.root / ("stage-" + str(len(list(self.root.glob("stage-*")))))
            with self.assertRaises(WorkerProtocolError):
                await worker.run(stage="test", prompt="inspect", workspace=self.workspace, output_dir=output)

    async def test_terminal_actual_exit_disagreement_fails(self):
        with self.assertRaises(WorkerProtocolError) as context:
            await self.run_worker(self.worker("emit(result())\nsys.exit(4)"))
        self.assertEqual(context.exception.result.exit_code, 4)
        self.assertEqual(self.metadata()["actual_exit_code"], 4)

    async def test_process_signal_without_cancellation_receipt_is_protocol_failure(self):
        worker = self.worker("os.kill(os.getpid(), signal.SIGTERM)")
        with self.assertRaises(WorkerProtocolError) as context:
            await self.run_worker(worker)
        self.assertEqual(context.exception.result.status, "failed")
        self.assertEqual(self.metadata()["signal"], 15)
        self.assertFalse(self.metadata()["budget_stop_observed"])

    async def test_missing_executable_records_startup_failure(self):
        worker = JiuwenWorker(self.root / "does-not-exist", self.template)
        with self.assertRaises(WorkerExecutionError) as context:
            await self.run_worker(worker)
        self.assertEqual(context.exception.code, "STARTUP_FAILED")
        self.assertIsNone(self.metadata()["actual_exit_code"])
        self.assertIn("finished_at_unix", self.metadata())

    async def test_runtime_failure_keeps_usage_and_safe_error(self):
        worker = self.worker("""
        emit(result(status='failed', exit_code=1,
                    error={'code':'PROVIDER_ERROR', 'message':os.environ['TEST_MODEL_API_KEY'],
                           'retryable':False, 'details':{}}))
        print(os.environ['TEST_MODEL_API_KEY'], file=sys.stderr)
        sys.exit(1)
        """)
        with patch.dict(os.environ, {"TEST_MODEL_API_KEY": "secret-model-key-abcdefghijkl"}):
            with self.assertRaises(WorkerExecutionError) as context:
                await self.run_worker(worker)
        self.assertEqual(context.exception.result.usage["output_tokens"], 7)
        self.assertNotIn("secret-model-key", str(context.exception))
        for path in (self.root / "stage").rglob("*"):
            if path.is_file():
                self.assertNotIn(b"secret-model-key", path.read_bytes())

    async def test_explicit_budget_signal_preserved(self):
        worker = self.worker("""
        emit(event(kind='chat.delta', payload={'delta':'partial'}))
        emit(event(sequence=1, kind='chat.usage_metadata', payload={'metadata': {'usage_metadata': {'finish_reason':'length', 'output_tokens':7}}}))
        time.sleep(2)
        pathlib.Path('should-not-run').write_text('native continued after budget')
        emit(result(sequence=2, output='partial'))
        """)
        with self.assertRaises(WorkerBudgetExhaustedError) as context:
            await self.run_worker(worker)
        self.assertEqual(context.exception.result.status, "budget_exhausted")
        self.assertEqual(context.exception.result.final_text, "partial")
        self.assertNotEqual(self.metadata()["actual_exit_code"], 0)
        self.assertEqual(self.metadata()["status"], "budget_exhausted")
        self.assertTrue(self.metadata()["budget_stop_observed"])
        self.assertEqual(context.exception.result.usage["output_tokens"], 7)
        self.assertFalse((self.root / "stage/state/should-not-run").exists())
        self.assertFalse(self.metadata()["terminal_result_received"])

    async def test_words_in_model_text_do_not_fake_budget(self):
        result = await self.run_worker(self.worker("emit(result(output='BUDGET_EXHAUSTED finish_reason length'))"))
        self.assertEqual(result.status, "completed")

    async def test_timeout_saves_partial_and_terminates_group(self):
        worker = self.worker("""
        child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
        pathlib.Path('child.pid').write_text(str(child.pid))
        emit(event(kind='chat.delta', payload={'delta':'partial'}))
        time.sleep(60)
        """)
        with self.assertRaises(WorkerTimeoutError) as context:
            await self.run_worker(worker, timeout_seconds=1.2)
        self.assertEqual(context.exception.result.status, "timed_out")
        self.assertEqual(len(context.exception.result.events), 1)
        self.assertTrue(self.metadata()["timed_out"])
        self.assertGreaterEqual(self.metadata()["finished_at_monotonic"], self.metadata()["call_deadline_monotonic"])
        child_pid = int((self.root / "stage/state/child.pid").read_text())
        # Linux may retain a reparented zombie briefly; a live process is not allowed.
        status = subprocess_status(child_pid)
        self.assertIn(status, (None, "Z"))

    async def test_async_cancellation_records_interruption(self):
        worker = self.worker("emit(event(payload={'content':'start'}))\ntime.sleep(60)")
        task = asyncio.create_task(self.run_worker(worker))
        for _ in range(100):
            if (self.root / "stage/events.jsonl").exists():
                break
            await asyncio.sleep(0.01)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.metadata()["status"], "cancelled")

    async def test_repeated_cancellation_cannot_abandon_native_process_cleanup(self):
        worker = self.worker("""
        if request.get('session_id'):
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            pathlib.Path('cancel-ready.pid').write_text(str(os.getpid()))
            emit(event(payload={'content':'ready'}))
            time.sleep(60)
        else:
            emit(result())
        """)
        first = await self.run_worker(worker)
        task = asyncio.create_task(self.continue_worker(worker, first))
        marker = self.root / "stage/state/cancel-ready.pid"
        for _ in range(100):
            if marker.exists():
                break
            await asyncio.sleep(0.01)
        self.assertTrue(marker.exists())
        pid = int(marker.read_text())
        for _ in range(5):
            task.cancel()
            await asyncio.sleep(0.03)
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertIn(subprocess_status(pid), (None, "Z"))
        metadata = json.loads((self.root / "correction/metadata.json").read_text())
        self.assertEqual(metadata["status"], "cancelled")
        self.assertEqual(metadata["actual_exit_code"], -9)
        with self.assertRaises(WorkerConfigurationError) as caught:
            await self.continue_worker(worker, first, output_dir=self.root / "forbidden")
        self.assertEqual(caught.exception.code, "SESSION_NOT_RESUMABLE")

    async def test_cancellation_while_spawning_still_reaps_owned_process(self):
        worker = self.worker("time.sleep(60)")
        processes = []
        create_process = asyncio.create_subprocess_exec

        async def delayed_spawn(*args, **kwargs):
            process = await create_process(*args, **kwargs)
            processes.append(process)
            await asyncio.sleep(0.1)
            return process

        with patch("jiuwenswarm.long_horizon.worker.asyncio.create_subprocess_exec", delayed_spawn):
            task = asyncio.create_task(self.run_worker(worker))
            for _ in range(100):
                if processes:
                    break
                await asyncio.sleep(0.01)
            self.assertTrue(processes)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertIsNotNone(processes[0].returncode)
        self.assertEqual(self.metadata()["status"], "cancelled")


def subprocess_status(pid: int) -> str | None:
    import subprocess
    result = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    return result.stdout.strip()[:1] or None


class BenchmarkPromptGuidanceTests(unittest.TestCase):
    """Eight-cell prompt matrix at the real benchmark prompt entry point.

    PurePosixPath renders identical paths on POSIX and Windows. Frozen digests
    anchor the unchanged cells to the reviewed baseline, not to this checkout.
    """

    REQUEST = "Implement a public feature.\nTASK-CONTENT λ {} %s " + chr(92) + "relative\n"
    SOURCE = PurePosixPath("/example/source")
    CANDIDATE = PurePosixPath("/example/candidate")
    FROZEN = {
        (False, False, False): "b3754d5f7b88d9c56dc1d0167b5117ed7e4bd400c64fc9064babf3eda584c865",
        (False, False, True): "d8c0c29ad6eb9043656c9a62d508f79699fc90f808445a54187c643280398c21",
        (False, True, False): "b3754d5f7b88d9c56dc1d0167b5117ed7e4bd400c64fc9064babf3eda584c865",
        (False, True, True): "d8c0c29ad6eb9043656c9a62d508f79699fc90f808445a54187c643280398c21",
        (True, False, True): "11c99a25984fd92284a83a5f2debac20f9f42430bee072af2fe58e283cffe01f",
        (True, True, True): "202c8ceb3ad8862df5e9100295746be3ef997d44e16531702f8c75a97808d6cc",
    }
    FROZEN_WRITABLE_BASELINE = {
        (True, False, False): "bb0ac85f8ec8a08b0b289d1fd415d7a959b022f3588d86501374fdc1f8ec75b0",
        (True, True, False): "0ded0016bf399b06e9a383b6035ecd9b555c5c3fc74237c5c8271298c9afbbdc",
    }

    def prompt(self, benchmark: bool, guarded: bool, read_only: bool) -> str:
        worker = object.__new__(JiuwenWorker)
        worker.benchmark_source_root = self.SOURCE if benchmark else None
        worker.benchmark_write_guard = guarded
        return worker._benchmark_prompt(self.REQUEST, self.CANDIDATE, read_only)

    @staticmethod
    def digest(text: str) -> str:
        return hashlib.sha256(text.encode()).hexdigest()

    def test_six_frozen_cells_are_unchanged_and_both_writable_cells_add_one_guidance(self):
        for cell, expected in self.FROZEN.items():
            with self.subTest(cell=cell):
                text = self.prompt(*cell)
                self.assertEqual(self.digest(text), expected)
                self.assertNotIn(_PUBLIC_REGRESSION_CHECK_GUIDANCE, text)
        for cell, expected in self.FROZEN_WRITABLE_BASELINE.items():
            with self.subTest(cell=cell):
                text = self.prompt(*cell)
                self.assertEqual(text.count(_PUBLIC_REGRESSION_CHECK_GUIDANCE), 1)
                stripped = text.replace(_PUBLIC_REGRESSION_CHECK_GUIDANCE, "", 1)
                self.assertEqual(self.digest(stripped), expected)

    def test_original_request_suffix_is_verbatim_in_all_eight_cells(self):
        for benchmark in (False, True):
            for guarded in (False, True):
                for read_only in (False, True):
                    cell = (benchmark, guarded, read_only)
                    with self.subTest(cell=cell):
                        text = self.prompt(*cell)
                        self.assertEqual(text.count(self.REQUEST), 1)
                        if not benchmark and not read_only:
                            self.assertEqual(text, self.REQUEST)
                        else:
                            self.assertTrue(
                                text.endswith("\nOriginal role request follows verbatim:\n" + self.REQUEST))

    def test_guarded_writable_prompt_keeps_guard_restrictions(self):
        text = self.prompt(True, True, False)
        self.assertEqual(text.count(_PUBLIC_REGRESSION_CHECK_GUIDANCE), 1)
        for clause in (
            "Existing public test and fixture directories are read-only",
            "including creation of new files or subdirectories inside them",
            "Leave controller-owned namespace guard entries untouched",
        ):
            self.assertIn(clause, text)

    def test_guidance_scopes_withdrawal_and_reports_both_outcomes(self):
        guidance = " ".join(_PUBLIC_REGRESSION_CHECK_GUIDANCE.split())
        for clause in (
            "If that placement is not writable or is not permitted",
            "otherwise run only the new case with the project runner where supported. In both "
            "cases report the project suite outcome and the new case outcome separately, including "
            "when either is unavailable or not run.",
            "If the new check cannot build or collect only because of where it is placed or how "
            "its own files are set up, it has not run and is not a failed check: use an accessible "
            "interface without weakening the check, or withdraw only that check's files that you "
            "added and that are absent from the frozen source baseline, and state why.",
            "Treat a missing external dependency or tool as unavailable or not run, not as a "
            "layout error.",
            "For any other failure, including a product or compile failure or one whose cause is "
            "unclear, keep the check and report the failure; do not copy existing tests, weaken a "
            "check or mark it skipped.",
        ):
            with self.subTest(clause=clause):
                self.assertEqual(guidance.count(clause), 1)
        for stale in (
            "not writable or legal",
            "test layout or setup",
            "withdraw only files you added",
            "Keep and report a suspected product or compile failure",
            "where supported, and report",
        ):
            with self.subTest(stale=stale):
                self.assertNotIn(stale, guidance)


class ToolNormalizationTests(unittest.TestCase):
    def native(self, kind: str, payload: dict, sequence=0) -> dict:
        return dict(type="event", event_type="chat." + kind, sequence=sequence,
                    request_id="req", session_id="session", schema_version="0.1", payload={kind: payload})

    def test_native_tool_evidence_has_explicit_success_and_provenance(self):
        call = self.native("tool_call", {"tool_call_id": "1", "name": "read_file",
                                        "arguments": '{"file_path":"a.py","offset":1,"limit":5}'})
        result = self.native("tool_result", {"tool_call_id": "1", "tool_name": "read_file",
                                            "success": True, "raw_output": {"content": "actual bytes"}}, 1)
        normalized = normalize_tool_events([call, result])
        self.assertEqual(normalized[0]["arguments"]["file_path"], "a.py")
        self.assertIs(normalized[1]["is_error"], False)
        self.assertEqual(normalized[1]["result"], {"content": "actual bytes"})
        self.assertEqual(normalized[1]["provenance"]["sequence"], 1)

    def test_missing_success_never_means_success(self):
        result = self.native("tool_result", {"tool_call_id": "1", "tool_name": "read_file", "result": "text"})
        self.assertIsNone(normalize_tool_events([result])[0]["success"])

    def test_failure_wins_over_conflicting_success(self):
        result = self.native("tool_result", {"tool_call_id": "1", "tool_name": "read_file",
                                            "success": True, "is_error": True, "result": "text"})
        self.assertFalse(normalize_tool_events([result])[0]["success"])


class FinalResponseBoundaryTests(unittest.TestCase):
    def final(self, content: str, *, mode="patch_segment", **fields) -> dict:
        return {"type": "event", "sequence": 3, "event_type": "chat.final",
                "payload": {"content": content, "final_mode": mode, **fields}}

    def select(self, records: list[dict], aggregate: str = 'earlier commentary{"ok":true}'):
        return select_native_final_response(records, {"type": "result", "sequence": 9,
                                                     "status": "completed", "output": aggregate})

    def test_modes_select_complete_final_message_verbatim(self):
        for mode in ("patch_segment", "replace_turn", "append"):
            with self.subTest(mode=mode):
                text, source = self.select([self.final('  {"ok":true}\n', mode=mode)])
                self.assertEqual(text, '  {"ok":true}\n')
                self.assertEqual(source["source"], "native_chat_final")

    def test_never_extracts_json_substring_or_strips_markdown(self):
        for text in ('Here is the result: {"ok":true}', '```json\n{"ok":true}\n```'):
            selected, _ = self.select([self.final(text)])
            self.assertEqual(selected, text)
            with self.assertRaises(json.JSONDecodeError):
                json.loads(selected)

    def test_does_not_choose_earlier_json_final_over_later_message(self):
        selected, _ = self.select([self.final('{"ok":true}'), self.final("Actually, this is unresolved.")])
        self.assertEqual(selected, "Actually, this is unresolved.")

    def test_missing_or_unknown_final_mode_keeps_terminal_contract(self):
        for mode in (None, "unknown"):
            selected, source = self.select([self.final('"tail"', mode=mode)], '"head-and-tail"')
            self.assertEqual(selected, '"head-and-tail"')
            self.assertEqual(source["source"], "native_terminal_aggregate")

    def test_empty_control_final_and_suppressed_output_are_not_selected(self):
        for last in (self.final(""), self.final('{"ok":true}', output_suppressed=True)):
            selected, source = self.select([self.final('{"earlier":true}'), last])
            self.assertTrue(selected.startswith("earlier commentary"))
            self.assertEqual(source["source"], "native_terminal_aggregate")

    def test_later_execution_or_text_prevents_dropping_the_tail(self):
        for kind, payload in (("chat.delta", {"content": "but not finished"}),
                              ("chat.tool_call", {}), ("chat.output_phase", {})):
            selected, source = self.select([self.final('{"ok":true}'),
                                            {"type": "event", "sequence": 4, "event_type": kind, "payload": payload}])
            self.assertTrue(selected.startswith("earlier commentary"))
            self.assertEqual(source["source"], "native_terminal_aggregate")


if __name__ == "__main__":
    unittest.main()
