#!/usr/bin/env python3
"""HTTP and service-lifecycle tests for the delivery skeleton."""

from __future__ import annotations

import builtins
import contextlib
import importlib
import io
import json
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


SCRIPT_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = SCRIPT_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from bid_delivery_ui import export_image_plan, export_word, protocol, server, store
from bid_delivery_ui import test_protocol as protocol_fixtures


class DeliveryHandlerTest(unittest.TestCase):
    """Run the HTTP handler against real project fixtures without binding a socket."""

    def setUp(self) -> None:
        self.fixture = protocol_fixtures.DeliveryProtocolTest(methodName="runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.project_dir = self.fixture.project_dir
        self.handler_server = SimpleNamespace(
            project_dir=self.project_dir,
            io_lock=threading.RLock(),
            shutdown_after_requests=mock.Mock(),
        )

    def request(self, path: str, method: str = "GET", payload: dict | None = None, server_module=server) -> tuple[int, dict]:
        body = json.dumps(payload if payload is not None else {}).encode("utf-8") if method == "POST" else b""
        request = f"{method} {path} HTTP/1.0\r\nContent-Length: {len(body)}\r\n\r\n".encode("ascii") + body
        handler = server_module.DeliveryHandler.__new__(server_module.DeliveryHandler)
        handler.server = self.handler_server
        handler.client_address = ("127.0.0.1", 0)
        handler.rfile = io.BytesIO(request)
        handler.wfile = io.BytesIO()
        handler.handle_one_request()
        headers, response = handler.wfile.getvalue().split(b"\r\n\r\n", 1)
        self.assertIn(b"Content-Type: application/json; charset=utf-8", headers)
        self.assertIn(f"Content-Length: {len(response)}".encode("ascii"), headers)
        return int(headers.split(b" ", 2)[1]), json.loads(response)

    def prepare_final_delivery(self, *, single_batch: bool = False) -> None:
        if single_batch:
            stage4 = self.fixture.stage4
            delivery = stage4["delivery"]
            first, second = delivery["word_batches"]
            for key in ("chapter_ids", "chapter_numbers", "chapter_titles"):
                first[key] += second[key]
            first["planned_pages"] += second["planned_pages"]
            delivery["word_batches"] = [first]
            delivery["word_batch_count"] = 1
            self.fixture._write(protocol.confirm_ui.STAGE4_INPUT, stage4)
            receipt = self.fixture.stage4_receipt
            receipt.pop("confirmation_sha256")
            receipt["source_sha256"] = protocol.sha256_data(stage4)
            self.fixture._receipt(protocol.confirm_ui.STAGE4_RECEIPT, receipt)

        manifest, _ = protocol.initialize_delivery(self.project_dir)
        export_image_plan.export_image_plan(self.project_dir)
        protocol.confirm_image_plan(self.project_dir)
        for batch in manifest["word_batches"]:
            batch_id = batch["id"]
            protocol.begin_active_batch(self.project_dir)
            self.fixture._write_artifacts(batch_id, "http-confirm")
            if single_batch:
                source_path = protocol.delivery_dir(self.project_dir) / batch["source_path"]
                source = protocol.read_json(source_path)
                source["chapters"].append({"id": "chapter-2", "number": "2", "title": "第2章", "level": 1, "order": 2})
                source["blocks"].append({
                    "id": "chapter-2-body", "order": len(source["blocks"]) + 1,
                    "type": "paragraph", "chapter_id": "chapter-2", "text": "第二章范围与交付要求。",
                })
                protocol.atomic_write_json(source_path, source)
            export_word.export_word(self.project_dir, batch_id)
            self.fixture._pass_ai_recheck(batch_id)
            protocol.record_wps_page_check(self.project_dir, batch_id, batch["planned_pages"], "测试WPS")
            protocol.confirm_batch(self.project_dir, batch_id)

    def test_single_batch_final_confirm_is_idempotent(self) -> None:
        self.prepare_final_delivery(single_batch=True)
        endpoint = "/api/final-delivery/confirm"
        status, first = self.request(endpoint, "POST", {"merge_word": False})
        self.assertEqual(status, 200, first)
        self.assertTrue(first["ok"])
        self.assertEqual(first["manifest"]["word_batch_count"], 1)
        self.assertEqual(first["manifest"]["status"], "final_confirmed")
        self.assertIsNone(first["merged_word"])
        self.assertEqual(first["event"]["type"], "final-confirmed")

        status, retry = self.request(endpoint, "POST", {"merge_word": False})
        self.assertEqual(status, 200, retry)
        self.assertTrue(retry["ok"])
        self.assertTrue(retry["already_confirmed"])
        self.assertEqual(retry["manifest"], first["manifest"])
        self.assertEqual(retry["final_delivery"], first["final_delivery"])
        self.assertIsNone(retry["merged_word"])
        events = protocol.list_events(self.project_dir)
        self.assertEqual([event for event in events if event["type"] == "final-confirmed"], [first["event"]])

    def test_multi_batch_final_confirm_with_direct_imports(self) -> None:
        self.prepare_final_delivery()
        original_import = builtins.__import__

        def import_without_package_merge(name, globals=None, locals=None, fromlist=(), level=0):
            if name == "bid_delivery_ui" and "merge_word" in (fromlist or ()):
                raise ModuleNotFoundError("package-form merge import is unavailable in this CLI fixture")
            return original_import(name, globals, locals, fromlist, level)

        direct_module_names = (
            "server", "protocol", "store", "manifest", "validators", "revisions",
            "export_word", "export_image_plan", "merge_word", "image_prompt",
        )
        saved_modules = {name: sys.modules[name] for name in direct_module_names if name in sys.modules}
        saved_path = sys.path[:]
        try:
            for name in direct_module_names:
                sys.modules.pop(name, None)
            sys.path.insert(0, str(SCRIPT_DIR))
            direct_server = importlib.import_module("server")
            direct_revisions = importlib.import_module("revisions")
            self.assertEqual(direct_server.protocol.__package__, "")
            self.assertEqual(direct_revisions.__package__, "")
            with mock.patch("builtins.__import__", side_effect=import_without_package_merge):
                checklist = direct_revisions.final_delivery_payload(self.project_dir)
                self.assertEqual(checklist["default_merged_filename"], "测试标书-完整合并版.docx")
                status, confirmed = self.request(
                    "/api/final-delivery/confirm", "POST", {"merge_word": True}, server_module=direct_server,
                )
                self.assertEqual(status, 200, confirmed)
                self.assertTrue(confirmed["ok"])
                merged = confirmed["merged_word"]
                self.assertEqual(merged["batch_count"], 2)
                self.assertEqual(merged["delivery_output_sha256"], protocol.sha256_file(Path(merged["delivery_output_path"])))
                status, retry = self.request(
                    "/api/final-delivery/confirm", "POST", {"merge_word": True}, server_module=direct_server,
                )
                self.assertEqual(status, 200, retry)
                self.assertTrue(retry["already_confirmed"])
                self.assertEqual(retry["merged_word"], merged)
        finally:
            for name in direct_module_names:
                sys.modules.pop(name, None)
            sys.modules.update(saved_modules)
            sys.path[:] = saved_path

    def test_unexpected_get_and_post_errors_return_json(self) -> None:
        for path, method in (("/api/manifest", "GET"), ("/api/final-delivery/confirm", "POST")):
            with self.subTest(method=method), contextlib.redirect_stderr(io.StringIO()) as stderr:
                with mock.patch.object(protocol, "load_manifest", side_effect=RuntimeError("模拟内部故障")):
                    status, response = self.request(path, method)
                self.assertEqual(status, 500)
                self.assertEqual(response, {"ok": False, "error": "本地审校服务异常：模拟内部故障"})
                self.assertIn("RuntimeError: 模拟内部故障", stderr.getvalue())

    def test_final_manifest_retries_temporary_replacement_denials(self) -> None:
        self.prepare_final_delivery(single_batch=True)
        manifest_path = protocol.manifest_path(self.project_dir)
        real_replace = store.os.replace
        failures = 2

        def replace_after_reader_closes(source, target):
            nonlocal failures
            if target == manifest_path and failures:
                failures -= 1
                raise PermissionError("模拟Windows文件共享冲突")
            real_replace(source, target)

        with mock.patch.object(store.os, "replace", side_effect=replace_after_reader_closes):
            status, confirmed = self.request("/api/final-delivery/confirm", "POST", {"merge_word": False})
        self.assertEqual(status, 200, confirmed)
        self.assertEqual(failures, 0)
        self.assertEqual(confirmed["manifest"]["status"], "final_confirmed")

    def test_final_confirm_can_retry_after_replacement_retries_are_exhausted(self) -> None:
        self.prepare_final_delivery(single_batch=True)
        manifest_path = protocol.manifest_path(self.project_dir)
        real_replace = store.os.replace

        def deny_manifest_replace(source, target):
            if target == manifest_path:
                raise PermissionError("模拟持续锁定交付清单")
            real_replace(source, target)

        with mock.patch.object(store.os, "replace", side_effect=deny_manifest_replace), mock.patch.object(store.time, "sleep"):
            status, failed = self.request("/api/final-delivery/confirm", "POST", {"merge_word": False})
        self.assertEqual(status, 422)
        self.assertIn("持续锁定交付清单", failed["error"])
        self.assertFalse(any(event["type"] == "final-confirmed" for event in protocol.list_events(self.project_dir)))
        status, confirmed = self.request("/api/final-delivery/confirm", "POST", {"merge_word": False})
        self.assertEqual(status, 200, confirmed)
        self.assertEqual(confirmed["manifest"]["status"], "final_confirmed")

    def test_shutdown_replies_and_schedules_a_delayed_shutdown(self) -> None:
        with mock.patch.object(server.threading, "Timer") as timer:
            status, response = self.request("/api/shutdown", "POST", {})
        self.assertEqual((status, response), (200, {"ok": True}))
        timer.assert_called_once_with(0.35, self.handler_server.shutdown_after_requests)
        timer.return_value.start.assert_called_once_with()
        self.handler_server.shutdown_after_requests.assert_not_called()


class DeliveryServerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = protocol_fixtures.DeliveryProtocolTest(methodName="runTest")
        self.fixture.setUp()
        self.project_dir = self.fixture.project_dir
        protocol.initialize_delivery(self.project_dir)
        self.httpd = server.BidDeliveryServer(self.project_dir, 0)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://{server.HOST}:{self.httpd.server_port}"

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)
        self.fixture.tearDown()

    def request(self, path: str, method: str = "GET", payload: dict | None = None) -> tuple[int, dict]:
        data = json.dumps(payload if payload is not None else {}, ensure_ascii=False).encode("utf-8") if method == "POST" else None
        request = urllib.request.Request(self.base_url + path, data=data, method=method, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=3) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            try:
                return error.code, json.load(error)
            finally:
                error.close()

    def test_status_surface_is_local_and_read_only(self) -> None:
        status, health = self.request("/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(health["service"], "biaoshu-master-delivery-ui")
        self.assertEqual(health["project"], str(self.project_dir))
        status, session = self.request("/api/session")
        self.assertEqual(status, 200)
        self.assertEqual(session["status"], "preparing")
        self.assertEqual(session["word_batch_count"], 2)
        status, manifest = self.request("/api/manifest")
        self.assertEqual(status, 200)
        self.assertEqual(manifest["manifest"]["project_id"], "delivery-protocol-test")
        status, overview = self.request("/api/overview")
        self.assertEqual(status, 200)
        self.assertTrue(overview["overview"]["read_only"])
        status, unavailable = self.request("/api/batches/word-batch-1/reader?offset=0&limit=2")
        self.assertEqual(status, 422)
        self.assertIn("尚未生成", unavailable["error"])
        status, rejected = self.request("/api/not-yet-implemented", "POST")
        self.assertEqual(status, 404)
        self.assertIn("不支持", rejected["error"])

    def test_workflow_link_detects_stage4_reopen(self) -> None:
        status, active = self.request("/api/workflow-link")
        self.assertEqual(status, 200)
        self.assertTrue(active["delivery_active"])
        data_dir = self.project_dir / protocol.confirm_ui.DATA_DIR_NAME
        receipt = protocol.confirm_ui.read_json(data_dir / protocol.confirm_ui.STAGE4_RECEIPT)
        protocol.confirm_ui.atomic_write_json(data_dir / protocol.confirm_ui.STAGE4_DRAFT, {
            "data": receipt["data"],
            "source_sha256": receipt["source_sha256"],
            "stage3_confirmation_sha256": receipt["stage3_confirmation_sha256"],
            "based_on_confirmation_sha256": receipt["confirmation_sha256"],
            "reason": "test_reopen",
            "saved_at": protocol.confirm_ui.utc_now(),
        })
        (data_dir / protocol.confirm_ui.STAGE4_RECEIPT).unlink()
        status, inactive = self.request("/api/workflow-link")
        self.assertEqual(status, 200)
        self.assertFalse(inactive["delivery_active"])

    def test_reader_returns_registered_source_in_pages(self) -> None:
        protocol.begin_active_batch(self.project_dir)
        self.fixture._write_artifacts("word-batch-1", "http-reader")
        protocol.register_batch_artifacts(self.project_dir, "word-batch-1")
        status, rechecking = self.request("/api/overview")
        self.assertEqual(status, 200)
        self.assertEqual(rechecking["overview"]["batches"][0]["status"], "ai_rechecking")
        self.assertFalse(rechecking["overview"]["batches"][0]["readable"])
        self.assertEqual(rechecking["overview"]["batches"][0]["ai_recheck"]["status"], "running")
        status, report = self.request("/api/batches/word-batch-1/ai-recheck")
        self.assertEqual(status, 200)
        self.assertEqual(report["ai_recheck"]["report"]["status"], "running")
        self.fixture._pass_ai_recheck("word-batch-1")
        status, overview = self.request("/api/overview")
        self.assertEqual(status, 200)
        self.assertTrue(overview["overview"]["batches"][0]["readable"])
        status, page = self.request("/api/batches/word-batch-1/reader?offset=0&limit=2")
        self.assertEqual(status, 200)
        self.assertTrue(page["reader"]["read_only"])
        self.assertEqual(len(page["reader"]["blocks"]), 2)
        self.assertEqual(page["reader"]["paging"]["next_offset"], 2)

    def test_web_review_actions_persist_without_calling_ai(self) -> None:
        protocol.begin_active_batch(self.project_dir)
        self.fixture._write_artifacts("word-batch-1", "web-review")
        protocol.register_batch_artifacts(self.project_dir, "word-batch-1")
        self.fixture._pass_ai_recheck("word-batch-1")
        source_hash = protocol.load_manifest(self.project_dir)["word_batches"][0]["source_sha256"]
        status, edited = self.request("/api/batches/word-batch-1/direct-edits", "POST", {"block_id": "block-1", "source_sha256": source_hash, "replacement_text": "网页直接修改后的正文。"})
        self.assertEqual(status, 200)
        self.assertEqual(edited["direct_edit"]["manifest"]["status"], "export_pending")
        self.assertEqual(edited["export"]["manifest"]["status"], "ai_rechecking")
        self.fixture._pass_ai_recheck("word-batch-1")
        status, created = self.request("/api/batches/word-batch-1/ai-requests", "POST", {"block_id": "block-1", "source_sha256": edited["direct_edit"]["source_sha256"], "instruction": "需要AI进一步修改。"})
        self.assertEqual(status, 200)
        self.assertEqual(created["ai_request"]["request"]["status"], "pending")

    def test_final_delivery_accepts_high_estimates_and_reopens_only_for_wps_shortfall(self) -> None:
        protocol.begin_active_batch(self.project_dir)
        self.fixture._write_artifacts("word-batch-1", "wps-http")
        export_word.export_word(self.project_dir, "word-batch-1")
        self.fixture._pass_ai_recheck("word-batch-1")
        protocol.confirm_batch(self.project_dir, "word-batch-1")
        protocol.begin_active_batch(self.project_dir)
        self.fixture._write_artifacts("word-batch-2", "wps-http-2")
        export_word.export_word(self.project_dir, "word-batch-2")
        self.fixture._pass_ai_recheck("word-batch-2")
        protocol.confirm_batch(self.project_dir, "word-batch-2")
        export_image_plan.export_image_plan(self.project_dir)
        protocol.confirm_image_plan(self.project_dir)
        status, final_before = self.request("/api/final-delivery")
        self.assertEqual(status, 200)
        self.assertTrue(final_before["final_delivery"]["eligible"], final_before)
        self.assertIsNone(final_before["final_delivery"]["word_batches"][0]["actual_pages"])
        protocol.record_wps_page_check(self.project_dir, "word-batch-1", 25, "测试WPS")
        status, final_after = self.request("/api/final-delivery")
        self.assertEqual(status, 200)
        self.assertTrue(final_after["final_delivery"]["eligible"], final_after)
        self.assertEqual(final_after["final_delivery"]["word_batches"][0]["actual_pages"], 25)
        protocol.record_wps_page_check(self.project_dir, "word-batch-1", 8, "测试WPS")
        status, final_after_shortfall = self.request("/api/final-delivery")
        self.assertEqual(status, 200)
        self.assertFalse(final_after_shortfall["final_delivery"]["eligible"], final_after_shortfall)
        self.assertEqual(final_after_shortfall["final_delivery"]["word_batches"][0]["status"], "revision_pending")

    def test_web_can_save_ai_request_without_model_execution(self) -> None:
        protocol.begin_active_batch(self.project_dir)
        self.fixture._write_artifacts("word-batch-1", "web-ai")
        protocol.register_batch_artifacts(self.project_dir, "word-batch-1")
        self.fixture._pass_ai_recheck("word-batch-1")
        source_hash = protocol.load_manifest(self.project_dir)["word_batches"][0]["source_sha256"]
        status, created = self.request("/api/batches/word-batch-1/ai-requests", "POST", {"block_id": "block-1", "source_sha256": source_hash, "instruction": "请补充可执行的闭环描述。"})
        self.assertEqual(status, 200)
        request_id = created["ai_request"]["request"]["id"]
        self.assertTrue((protocol.delivery_dir(self.project_dir) / "requests" / f"{request_id}.json").is_file())
        status, records = self.request("/api/batches/word-batch-1/requests")
        self.assertEqual(status, 200)
        self.assertEqual(records["requests"][0]["status"], "pending")

    def test_export_validation_and_image_plan_surfaces_support_local_editing(self) -> None:
        protocol.begin_active_batch(self.project_dir)
        self.fixture._write_artifacts("word-batch-1", "http-export")
        export_word.export_word(self.project_dir, "word-batch-1")
        self.fixture._pass_ai_recheck("word-batch-1")
        status, word_validation = self.request("/api/batches/word-batch-1/validation")
        self.assertEqual(status, 200)
        self.assertTrue(word_validation["word_validation"]["read_only"])
        self.assertEqual(word_validation["word_validation"]["validation"]["page_verification"]["status"], "pending_wps_check")
        export_image_plan.export_image_plan(self.project_dir)
        status, image_plan = self.request("/api/image-plan")
        self.assertEqual(status, 200)
        self.assertFalse(image_plan["image_plan"]["read_only"])
        self.assertEqual(len(image_plan["image_plan"]["images"]), 1)
        image = image_plan["image_plan"]["images"][0]
        status, edited_plan = self.request("/api/image-plan/direct-edits", "POST", {
            "image_id": image["id"], "source_sha256": image_plan["image_plan"]["source_sha256"],
            "replacement": {"name": "HTTP更新图", "type": "流程图", "purpose": "表达闭环", "core_nodes": ["目标"],
                            "composition": "横向流程", "orientation": "landscape", "is_chapter_overview": True, "placement_note": "第1章导语后"},
        })
        self.assertEqual(status, 200)
        self.assertEqual(edited_plan["direct_edit"]["manifest"]["image_plan_workbook"]["status"], "export_pending")

    def test_http_batch_and_final_confirmation_flow(self) -> None:
        export_image_plan.export_image_plan(self.project_dir)
        status, image_confirmation = self.request("/api/image-plan/confirm", "POST", {})
        self.assertEqual(status, 200)
        self.assertEqual(image_confirmation["event"]["type"], "image-plan-confirmed")
        for batch_id, pages in (("word-batch-1", 9), ("word-batch-2", 10)):
            protocol.begin_active_batch(self.project_dir)
            self.fixture._write_artifacts(batch_id, "http-final")
            export_word.export_word(self.project_dir, batch_id)
            self.fixture._pass_ai_recheck(batch_id)
            protocol.record_wps_page_check(self.project_dir, batch_id, pages, "测试WPS")
            status, reply = self.request(f"/api/batches/{batch_id}/confirm", "POST", {})
            self.assertEqual(status, 200)
            self.assertEqual(reply["event"]["type"], "batch-confirmed")
        status, checklist = self.request("/api/final-delivery")
        self.assertEqual(status, 200)
        self.assertTrue(checklist["final_delivery"]["eligible"])
        status, final = self.request("/api/final-delivery/confirm", "POST", {})
        self.assertEqual(status, 200)
        self.assertEqual(final["manifest"]["status"], "final_confirmed")

    def test_shutdown_without_live_lock_is_idempotent(self) -> None:
        self.assertEqual(server.shutdown(self.project_dir), 0)
        self.assertEqual(server.shutdown(self.project_dir), 0)


class DeliveryDaemonTest(unittest.TestCase):
    """Exercise the real detached-process lifecycle, including lock recovery."""

    def setUp(self) -> None:
        self.fixture = protocol_fixtures.DeliveryProtocolTest(methodName="runTest")
        self.fixture.setUp()
        self.project_dir = self.fixture.project_dir
        protocol.initialize_delivery(self.project_dir)

    def tearDown(self) -> None:
        server.shutdown(self.project_dir)
        self.fixture.tearDown()

    def test_daemon_health_and_shutdown(self) -> None:
        self.assertEqual(server.launch_daemon(self.project_dir, None, no_browser=True), 0)
        lock = server.load_lock(self.project_dir)
        self.assertIsNotNone(lock)
        health = server.health(int(lock["port"]))
        self.assertIsNotNone(health)
        self.assertEqual(health["service"], "biaoshu-master-delivery-ui")
        self.assertEqual(server.shutdown(self.project_dir), 0)
        self.assertIsNone(server.load_lock(self.project_dir))


if __name__ == "__main__":
    unittest.main()
