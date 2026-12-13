from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect


API_DATABASE_PATH = Path(tempfile.gettempdir()) / f"lyra-platform-api-{os.getpid()}.db"
ORIGINAL_ENV = {
    name: os.environ.get(name)
    for name in ("DATABASE_URL", "LYRA_WORKER_MODE", "LYRA_MODE", "LYRA_API_TOKEN", "LYRA_ADMIN_TOKEN")
}
os.environ["DATABASE_URL"] = f"sqlite:///{API_DATABASE_PATH.as_posix()}"
os.environ["LYRA_WORKER_MODE"] = "external"
os.environ["LYRA_MODE"] = "demo"
os.environ.pop("LYRA_API_TOKEN", None)
os.environ.pop("LYRA_ADMIN_TOKEN", None)

from app import main as main_module  # noqa: E402


class MainApiTests(unittest.TestCase):
    def test_audit_write_does_not_block_event_loop_and_is_awaited(self):
        import asyncio
        import threading
        from starlette.requests import Request
        from starlette.responses import Response
        started, release, persisted = threading.Event(), threading.Event(), threading.Event()
        def audit(*args):
            started.set()
            if not release.wait(3):
                return False
            persisted.set()
            return True
        async def scenario():
            request = Request({"type":"http", "method":"POST", "path":"/api/perf/batch",
                "headers":[(b"x-lyra-token",b"audit-test")], "scheme":"http", "query_string":b"",
                "server":("127.0.0.1",80), "client":("127.0.0.1",1234)})
            async def next_handler(_):
                return Response(status_code=202)
            task = asyncio.create_task(main_module.require_api_token(request, next_handler))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
                self.assertFalse(task.done(), "audit blocked the request loop instead of yielding")
                self.assertFalse(persisted.is_set())
            finally:
                release.set()
            response = await task
            self.assertEqual(response.status_code,202)
            self.assertTrue(persisted.is_set(), "response returned before audit persistence finished")
        with patch.object(main_module,"api_token","audit-test"), patch.object(main_module,"admin_token","audit-test"), \
             patch.object(main_module,"record_audit_event",side_effect=audit) as write:
            asyncio.run(scenario())
        write.assert_called_once()

    @classmethod
    def setUpClass(cls) -> None:
        cls.client = TestClient(main_module.app)
        cls.client.__enter__()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client.__exit__(None, None, None)
        main_module.platform_database.engine.dispose()
        API_DATABASE_PATH.unlink(missing_ok=True)
        for name, value in ORIGINAL_ENV.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    def test_openapi_describes_both_supported_platform_families(self) -> None:
        response = self.client.get("/openapi.json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["info"]["title"],
            "Unreal Game Test Platform",
        )
        paths = response.json()["paths"]
        self.assertIn("/api/chaos/plans/preview", paths)
        self.assertIn("/api/chaos/cases/generate", paths)
        self.assertIn("/api/chaos/runs", paths)
        self.assertIn("/api/chaos/runs/{run_id}/cancel", paths)
        self.assertIn("/api/test-design/jobs", paths)
        self.assertIn("/api/test-design/jobs/{job_id}/blocks", paths)
        self.assertIn("/api/test-design/cases/{case_id}/create-automation-task", paths)
        self.assertIn("/api/artifacts/manifest", paths)
        self.assertIn("/api/artifacts/download", paths)
        self.assertIn("/api/artifacts/retention/cleanup", paths)
        self.assertIn("/api/ready", paths)
        self.assertIn("/metrics", paths)
        self.assertIn("/api/execution/jobs/{job_id}/assign", paths)
        self.assertIn("/api/integrations/v1/capabilities", paths)
        self.assertIn("/api/integrations/v1/runs", paths)
        self.assertIn("/api/integrations/v1/runs/{external_run_id}/evidence", paths)
        self.assertIn("/api/integrations/v1/investigations", paths)
        self.assertIn("/api/agent-investigations", paths)
        self.assertIn("/api/agent-investigations/{investigation_id}", paths)
        self.assertIn("/api/agent-investigations/{investigation_id}/inputs", paths)
        self.assertIn("/api/agent-investigations/{investigation_id}/cancel", paths)
        self.assertIn("/api/agent-investigations/{investigation_id}/reopen", paths)

    def test_cors_preflight_needs_no_token_but_actual_request_does(self) -> None:
        with patch.object(main_module, "api_token", "reader"), patch.object(main_module, "admin_token", "admin"):
            headers = {"Origin": main_module.allowed_origins[0],
                       "Access-Control-Request-Method": "GET",
                       "Access-Control-Request-Headers": "x-lyra-token"}
            preflight = self.client.options("/api/execution/nodes", headers=headers)
            self.assertEqual(preflight.status_code, 200, preflight.text)
            self.assertEqual(preflight.headers["access-control-allow-origin"], headers["Origin"])
            self.assertEqual(self.client.get("/api/execution/nodes").status_code, 401)
            self.assertEqual(self.client.get("/api/execution/nodes", headers={"X-Lyra-Token": "reader"}).status_code, 200)
            headers["Origin"] = "https://untrusted.invalid"
            self.assertEqual(self.client.options("/api/execution/nodes", headers=headers).status_code, 400)

    def test_agent_non_json_gateway_error_returns_service_unavailable(self) -> None:
        import httpx

        with patch("app.services.integrations.agent_client.httpx.request",
                   return_value=httpx.Response(502, text="<html>Bad Gateway</html>")):
            response = self.client.post("/api/agent-investigations", json={"goal": "Investigate failure"})
        self.assertEqual(response.status_code, 503, response.text)
        self.assertNotIn("<html>", response.text)

    def test_queue_cancel_updates_the_design_task_projection(self) -> None:
        from app.services.test_design.schemas import TestDesignJobCreate

        with patch("app.services.test_design.orchestrator.validate_llm_config"):
            job = main_module.test_design_orchestrator.create_job(TestDesignJobCreate(
                title="queued cancellation", content="开火后弹药减少", llm={"provider": "fixture"}))
        queue_key = job.result["queue_job_key"]
        queued = main_module.execution_queue.get_by_key(queue_key)
        response = self.client.post(f"/api/execution/jobs/{queued['id']}/cancel")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(main_module.test_design_orchestrator.get_job(job.id)["status"], "CANCELLED")

    def test_agent_investigation_projection_is_available_to_operator_ui(self) -> None:
        response = self.client.get("/api/agent-investigations", params={"project_id": "default"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("items", response.json())

    def test_game_test_integration_submit_replay_lookup_and_cancel(self) -> None:
        capabilities = self.client.get(
            "/api/integrations/v1/capabilities", params={"project_id": "default"}
        )
        self.assertEqual(capabilities.status_code, 200, capabilities.text)
        self.assertEqual(capabilities.json()["capabilities"][0]["capability_id"], "test.run")

        cases = self.client.get(
            "/api/integrations/v1/tests",
            params={"project_id": "default", "target_kind": "android"},
        ).json()["items"]
        selected = next(item for item in cases if item["status"] == "ready")
        request = {
            "project_id": "default",
            "action_id": "api-integration-action",
            "idempotency_key": "api-integration/action-1",
            "test_ref": selected["test_ref"],
            "target_selector": {"target_kind": "android", "target_id": "api-device"},
            "parameters": {"capture_profile": "none"},
        }
        created = self.client.post("/api/integrations/v1/runs", json=request)
        replay = self.client.post("/api/integrations/v1/runs", json=request)
        self.assertEqual(created.status_code, 202, created.text)
        self.assertEqual(replay.status_code, 202, replay.text)
        self.assertFalse(created.json()["idempotent_replay"])
        self.assertTrue(replay.json()["idempotent_replay"])
        self.assertEqual(created.json()["run_ref"], replay.json()["run_ref"])

        external_run_id = created.json()["run_ref"]["run_id"]
        lookup = self.client.get(
            "/api/integrations/v1/runs/by-action/api-integration-action",
            params={"project_id": "default"},
        )
        self.assertEqual(lookup.status_code, 200, lookup.text)
        self.assertEqual(lookup.json()["run_ref"]["run_id"], external_run_id)

        denied = self.client.get(
            f"/api/integrations/v1/runs/{external_run_id}",
            params={"project_id": "other-project"},
        )
        self.assertEqual(denied.status_code, 403, denied.text)
        self.assertEqual(denied.json()["error"]["code"], "PERMISSION_DENIED")

        canceled = self.client.post(
            f"/api/integrations/v1/runs/{external_run_id}/cancel",
            params={"project_id": "default"},
        )
        self.assertEqual(canceled.status_code, 200, canceled.text)
        self.assertEqual(canceled.json()["execution_status"], "canceled")

    def test_readiness_and_prometheus_metrics_are_available(self) -> None:
        readiness = self.client.get("/api/ready")
        metrics = self.client.get("/metrics")

        self.assertEqual(readiness.status_code, 200, readiness.text)
        self.assertEqual(readiness.json()["status"], "ready")
        self.assertEqual(metrics.status_code, 200, metrics.text)
        self.assertIn("lyra_execution_jobs", metrics.text)
        self.assertRegex(readiness.headers["x-request-id"], r"^[0-9a-f]{32}$")
        observed = self.client.get("/metrics")
        self.assertIn("lyra_http_requests_total", observed.text)

    def test_production_artifact_open_returns_download_instead_of_starting_desktop(self) -> None:
        artifact = main_module.artifact_root / "runs" / "api-artifact" / "result.json"
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_text('{"ok": true}', encoding="utf-8")
        try:
            with (
                patch.object(main_module, "production_mode", True),
                patch.object(main_module.os, "startfile", create=True) as startfile,
            ):
                response = self.client.post("/api/artifacts/open", json={"path": str(artifact)})

            self.assertEqual(response.status_code, 200, response.text)
            self.assertFalse(response.json()["opened"])
            self.assertEqual(response.json()["artifact_id"], "runs/api-artifact/result.json")
            self.assertNotIn(str(main_module.artifact_root), response.text)
            startfile.assert_not_called()

            download = self.client.get(response.json()["download_url"])
            self.assertEqual(download.status_code, 200, download.text)
            self.assertIn("sha256:", download.headers["etag"])
        finally:
            artifact.unlink(missing_ok=True)
            artifact.parent.rmdir()

    def test_production_insights_open_never_launches_a_server_process(self) -> None:
        trace = main_module.artifact_root / "automation_reports" / "api-trace.utrace"
        trace.parent.mkdir(parents=True, exist_ok=True)
        trace.write_bytes(b"trace")
        try:
            with (
                patch.object(main_module, "production_mode", True),
                patch.object(main_module.subprocess, "Popen") as popen,
            ):
                response = self.client.post("/api/unreal-insights/open", json={"path": str(trace)})

            self.assertEqual(response.status_code, 200, response.text)
            self.assertFalse(response.json()["opened"])
            self.assertEqual(response.json()["action"], "download")
            self.assertNotIn(str(main_module.artifact_root), response.text)
            popen.assert_not_called()
        finally:
            trace.unlink(missing_ok=True)

    def test_replay_bridge_accepts_only_the_scoped_client_token(self) -> None:
        with (
            patch.object(main_module, "api_token", "operator-token"),
            patch.object(main_module, "admin_token", "admin-token"),
            patch.object(main_module, "replay_bridge_client_token", "bridge-token"),
        ):
            with self.assertRaises(WebSocketDisconnect):
                with self.client.websocket_connect(
                    "/api/replay-bridge/ws?device_id=unauthorized&token=wrong-token"
                ):
                    pass

            with self.client.websocket_connect(
                "/api/replay-bridge/ws?device_id=scoped-client&token=bridge-token"
            ):
                devices = self.client.get(
                    "/api/replay-bridge/devices",
                    headers={"X-Lyra-Token": "operator-token"},
                )
                self.assertEqual(devices.status_code, 200, devices.text)
                self.assertTrue(
                    any(item["device_id"] == "scoped-client" for item in devices.json())
                )

    def test_performance_batch_endpoint_accepts_action_window_frames_idempotently(self) -> None:
        payload = {
            "session_id": "api-perf-window",
            "platform": "Windows",
            "device_id": "windows-client",
            "batch_time_us": 2_000_000,
            "memory": {"physical_used_mb": 1500, "physical_total_mb": 32000},
            "frames": [{"fps": 60, "frame_time_ms": 16.67, "timestamp_us": 1_900_000}],
        }
        first = self.client.post("/api/perf/batch", json=payload)
        second = self.client.post("/api/perf/batch", json=payload)
        self.assertEqual(first.status_code, 202, first.text)
        self.assertFalse(first.json()["duplicate"])
        self.assertTrue(second.json()["duplicate"])

    def test_mq_performance_accepts_durably_to_local_spool_and_returns_503_when_full(self):
        from app.services.performance_delivery import PerformanceSpool
        payload = dict(session_id="api-local-spool", platform="android", device_id="sample-device",
                       batch_time_us=123, memory={}, frames=[dict(fps=60, frame_time_ms=16.67, timestamp_us=123)])
        with tempfile.TemporaryDirectory() as directory:
            spool = PerformanceSpool(Path(directory) / "node.db")
            with patch.object(main_module, "performance_spool", spool):
                response = self.client.post("/api/perf/batch", json=payload)
                self.assertEqual(response.status_code, 202, response.text)
                self.assertFalse(response.json()["persisted"])
                self.assertEqual(response.json()["delivery"], "local_spool")
                self.assertEqual(spool.status()["pending"], 1)
                self.assertEqual(main_module.performance_ingest_store.samples_for_session(payload["session_id"]), [])
            full = PerformanceSpool(Path(directory) / "full.db", max_bytes=1)
            with patch.object(main_module, "performance_spool", full):
                response = self.client.post("/api/perf/batch", json=payload)
                self.assertEqual(response.status_code, 503, response.text)
                self.assertEqual(full.status()["pending"], 0)

    def test_worker_batch_cursor_endpoint_preserves_pages_and_reports_summary(self):
        from app.services.performance import PerformanceCollector
        from app.services.performance_mq import WorkerSamples
        sample = PerformanceCollector().capture_demo_samples(1)[0]
        session = "api-worker-pages"
        main_module.performance_ingest_store.ingest_many([("worker_samples", WorkerSamples(
            stream_id="api-page-stream", session_id=session, job_id="job", node_id="node", device_id="device",
            sequence=index, samples=[] if index == 4 else [sample], is_final=index == 4,
            expected_batches=3 if index == 4 else None)) for index in range(1, 5)])
        url = f"/api/perf/sessions/{session}/worker-batches"
        first = self.client.get(url, params=dict(limit=2))
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual([row["sequence"] for row in first.json()["batches"]], [4, 3])
        second = self.client.get(url, params=dict(limit=2, cursor=first.json()["next_cursor"]))
        self.assertEqual([row["sequence"] for row in second.json()["batches"]], [2, 1])
        self.assertIsNone(second.json()["next_cursor"])
        status = self.client.get(f"/api/perf/sessions/{session}/delivery")
        self.assertTrue(status.json()["complete"])
        self.assertEqual(status.json()["streams"][0]["persisted_batches"], 3)
        self.assertEqual(self.client.get(url, params=dict(cursor="bad!")).status_code, 400)
        self.assertEqual(self.client.get(url, params=dict(received_after="2026-11-08T00:00:00")).status_code, 400)

    def test_performance_delivery_reports_configured_publisher_without_connecting(self):
        from app.services.performance_delivery import SpoolPublisher
        with patch.dict("os.environ", {"LYRA_PERFORMANCE_PUBLISH_WINDOW": "32"}):
            publisher = SpoolPublisher(None, "unused", mode="async")
        with patch.object(main_module, "performance_publisher", publisher):
            response = self.client.get("/api/perf/delivery")
        self.assertEqual(response.status_code, 200, response.text)
        state = response.json()["publisher"]
        self.assertEqual(state["mode"], "async")
        self.assertEqual(state["window"], 32)
        self.assertFalse(state["thread_alive"])
        self.assertIsNone(state["transport"])

    def test_performance_delivery_reports_each_consumer_health_without_starting_processes(self):
        from app.services.performance_process import PerformanceConsumerGroup
        group = PerformanceConsumerGroup(Path(tempfile.gettempdir()) / "lyra-consumer-api-test", 2)
        with patch.object(group.children[0], "status", return_value=dict(
                healthy=True, restarts=1, last_error="", pid=123)), \
             patch.object(group.children[1], "status", return_value=dict(
                healthy=False, restarts=2, last_error="stale", pid=124)), \
             patch.object(main_module, "performance_consumer", group):
            response = self.client.get("/api/perf/delivery")
        self.assertEqual(response.status_code, 200, response.text)
        state = response.json()["consumer"]
        self.assertEqual(state["mode"], "process_group")
        self.assertEqual(state["processes"], 2)
        self.assertEqual(state["healthy_processes"], 1)
        self.assertFalse(state["healthy"])
        self.assertEqual(state["restarts"], 3)
        self.assertEqual(state["last_error"], "stale")
        self.assertEqual([child["pid"] for child in state["children"]], [123, 124])

    def test_worker_archive_metadata_endpoint_reports_durable_archive_state(self):
        metadata = dict(stream_id="stream", manifest_path="archive/manifest.json", sha256="a" * 64,
            expected_batches=3, deleted_batches=3, cleanup_complete=1)
        with patch.object(main_module.performance_ingest_store, "worker_archives", return_value=[metadata]) as read:
            response = self.client.get("/api/perf/sessions/archived-session/archives")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), dict(session_id="archived-session", archives=[metadata]))
        read.assert_called_once_with("archived-session")

    def test_editor_matrix_endpoint_expands_profiles_as_dry_runs(self) -> None:
        response = self.client.post(
            "/api/automation/editor-matrix-runs",
            json={
                "map_name": "/Engine/Maps/Entry",
                "rhis": ["dx11", "dx12"],
                "scalability_levels": ["high"],
                "data_layer_sets": [
                    {"name": "baseline", "layers": []},
                    {
                        "name": "fx_off",
                        "layers": [{"name": "FX", "state": "unloaded"}],
                    },
                ],
                "warmup_seconds": 1,
                "sample_seconds": 3,
                "repeat_count": 1,
                "performance_tool": "csv_profiler",
                "execute": False,
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        runs = payload["runs"]
        self.assertEqual(payload["count"], 4)
        self.assertEqual(len(runs), 4)
        self.assertTrue(all(run["status"] == "dry_run" for run in runs))
        self.assertEqual({run["target_id"] for run in runs}, {"windows_editor"})
        self.assertEqual(len({run["editor_experiment"]["matrix_id"] for run in runs}), 1)
        control_id = runs[0]["editor_experiment"]["control_variant_id"]
        self.assertEqual(control_id, runs[0]["editor_experiment"]["variant_id"])

    def test_run_batch_preview_uses_existing_case_configuration(self) -> None:
        cases = [
            item for item in self.client.get("/api/test-cases").json()
            if item["status"] == "ready" and "android" in item["target_platforms"]
        ]
        selected = cases[:2]
        response = self.client.post(
            "/api/test-run-batches/preview",
            json={
                "name": "API ordered batch preview",
                "target": {"platform": "android", "device_id": "api-batch-device"},
                "cases": [
                    {"case_id": item["id"], "order": index + 1}
                    for index, item in enumerate(selected)
                ],
                "execute": False,
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        preview = response.json()
        self.assertEqual(preview["selected_case_count"], len(selected))
        self.assertEqual(
            [item["case_id"] for item in preview["resolved_config"]["cases"]],
            [item["id"] for item in selected],
        )
        self.assertEqual(
            preview["resolved_config"]["cases"][0]["map_name"],
            selected[0]["execution_configs"][0]["map_name"],
        )

    def test_active_catalog_run_must_be_canceled_before_deletion(self) -> None:
        cases = self.client.get("/api/test-cases", params={"target_platform": "android"}).json()
        test_case = next(item for item in cases if item["status"] == "ready")
        created = self.client.post(
            f"/api/test-cases/{test_case['id']}/runs",
            json={"device_id": "api-catalog-device", "target_platform": "android"},
        )
        self.assertEqual(created.status_code, 200, created.text)
        run_id = created.json()["id"]

        blocked = self.client.delete(f"/api/test-case-runs/{run_id}")
        self.assertEqual(blocked.status_code, 409)

        jobs = self.client.get("/api/execution/jobs", params={"kind": "test_case_run"}).json()["items"]
        job = next(item for item in jobs if item["payload"]["run_id"] == run_id)
        self.assertEqual(
            self.client.post(f"/api/execution/jobs/{job['id']}/cancel").json()["status"],
            "canceled",
        )
        deleted = self.client.delete(f"/api/test-case-runs/{run_id}")
        self.assertEqual(deleted.status_code, 200)

    def test_basic_runs_queue_android_client_and_server_resources_and_can_cancel(self) -> None:
        requests = (
            ("android", "api-android-device", "android:api-android-device"),
            ("windows_client", "local-windows-client", "windows:client"),
            ("windows_server", "local-windows-server", "windows:server"),
        )
        created_runs = []
        for platform, device_id, _ in requests:
            response = self.client.post(
                "/api/runs",
                json={
                    "name": f"api-{platform}",
                    "device_id": device_id,
                    "target_platform": platform,
                },
            )
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["status"], "queued")
            created_runs.append(response.json())

        jobs = self.client.get("/api/execution/jobs", params={"kind": "basic_run"}).json()["items"]
        by_run_id = {job["payload"]["run"]["id"]: job for job in jobs}
        for created, (_, _, expected_resource) in zip(created_runs, requests, strict=True):
            job = by_run_id[created["id"]]
            self.assertEqual(job["target_id"], expected_resource)
            cancel = self.client.post(f"/api/execution/jobs/{job['id']}/cancel")
            self.assertEqual(cancel.status_code, 200)
            self.assertEqual(cancel.json()["status"], "canceled")
            run = self.client.get(f"/api/runs/{created['id']}").json()
            self.assertEqual(run["status"], "canceled")

        self.assertEqual(self.client.get("/api/execution/resources").json(), [])

    def test_ci_pipeline_is_durable_and_cancel_is_synchronized(self) -> None:
        test_case = next(
            item for item in self.client.get("/api/test-cases").json()
            if item["status"] == "ready"
        )
        created = self.client.post(
            "/api/ci/pipelines",
            json={
                "external_id": "api-durable-ci",
                "case_ids": [test_case["id"]],
                "device_id": "demo-device-001",
                "target_platform": "android",
                "performance_tool": "none",
                "execute": True,
            },
        )
        self.assertEqual(created.status_code, 201, created.text)
        pipeline = created.json()
        self.assertEqual(pipeline["status"], "queued")

        jobs = self.client.get(
            "/api/execution/jobs", params={"kind": "ci_pipeline"}
        ).json()["items"]
        job = next(item for item in jobs if item["payload"]["pipeline_id"] == pipeline["id"])
        self.assertEqual(job["target_id"], "coordinator:ci:demo-device-001")

        canceled = self.client.post(f"/api/ci/pipelines/{pipeline['id']}/cancel")
        self.assertEqual(canceled.status_code, 200)
        self.assertEqual(canceled.json()["status"], "canceled")
        self.assertEqual(
            self.client.get(f"/api/execution/jobs/{job['id']}").json()["status"],
            "canceled",
        )


if __name__ == "__main__":
    unittest.main()
