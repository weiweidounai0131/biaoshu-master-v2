#!/usr/bin/env python3
"""Tests for deterministic multi-batch Word merging at final delivery."""

from __future__ import annotations

import json
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from docx import Document


SCRIPT_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = SCRIPT_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from bid_delivery_ui import export_image_plan, export_word, merge_word, protocol, server
from bid_delivery_ui import test_protocol as protocol_fixtures


class MergeWordTest(unittest.TestCase):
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
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            try:
                return error.code, json.load(error)
            finally:
                error.close()

    def _prepare_all_batches_confirmed(self) -> None:
        protocol.begin_active_batch(self.project_dir)
        self.fixture._write_artifacts("word-batch-1", "merge-b1")
        export_word.export_word(self.project_dir, "word-batch-1")
        self.fixture._pass_ai_recheck("word-batch-1")
        protocol.record_wps_page_check(self.project_dir, "word-batch-1", 10, "测试WPS")
        protocol.confirm_batch(self.project_dir, "word-batch-1")

        protocol.begin_active_batch(self.project_dir)
        self.fixture._write_artifacts("word-batch-2", "merge-b2")
        export_word.export_word(self.project_dir, "word-batch-2")
        self.fixture._pass_ai_recheck("word-batch-2")
        protocol.record_wps_page_check(self.project_dir, "word-batch-2", 10, "测试WPS")
        protocol.confirm_batch(self.project_dir, "word-batch-2")

        export_image_plan.export_image_plan(self.project_dir)
        protocol.confirm_image_plan(self.project_dir)

    def test_default_merged_filename_strips_batch_suffix(self) -> None:
        manifest = protocol.load_manifest(self.project_dir)
        filename = merge_word.default_merged_filename(manifest)
        self.assertTrue(filename.endswith("-完整合并版.docx"))
        self.assertNotIn("第1批", filename)
        self.assertNotIn("第2批", filename)

    def test_final_confirm_with_merge_word_true_generates_validated_docx(self) -> None:
        self._prepare_all_batches_confirmed()

        status, before = self.request("/api/final-delivery")
        self.assertEqual(status, 200)
        final_info = before["final_delivery"]
        self.assertTrue(final_info["eligible"])
        self.assertTrue(final_info["can_merge_word"])
        self.assertEqual(final_info["word_batch_count"], 2)
        self.assertTrue(final_info["default_merged_filename"].endswith("-完整合并版.docx"))

        status, confirmed = self.request("/api/final-delivery/confirm", "POST", {"merge_word": True})
        self.assertEqual(status, 200)
        merged = confirmed["merged_word"]
        self.assertIsNotNone(merged)
        self.assertEqual(merged["batch_count"], 2)
        self.assertGreaterEqual(merged["chapter_count"], 2)

        merged_path = Path(merged["delivery_output_path"])
        self.assertTrue(merged_path.is_file())
        self.assertEqual(protocol.sha256_file(merged_path), merged["delivery_output_sha256"])

        doc = Document(merged_path)
        all_text = "\n".join(p.text for p in doc.paragraphs)
        self.assertIn("1 第1章", all_text)
        self.assertIn("2 第2章", all_text)
        self.assertIn("merge-b1版正文说明。", all_text)
        self.assertIn("merge-b2版正文说明。", all_text)
        self.assertGreaterEqual(len(doc.tables), 1)
        # Verify both original split Word files remain untouched in delivery_output_dir
        output_dir = Path(final_info["delivery_output_dir"])
        for batch in final_info["word_batches"]:
            self.assertTrue((output_dir / batch["filename"]).is_file())

        # Verify GET /api/final-delivery reflects final_confirmed + merged_word metadata
        status, after = self.request("/api/final-delivery")
        self.assertEqual(status, 200)
        self.assertTrue(after["final_delivery"]["final_confirmed"])
        self.assertEqual(after["final_delivery"]["merged_word"]["filename"], merged["filename"])

        # Verify receipt validation passes cleanly with merged_word present
        protocol.load_manifest(self.project_dir)

    def test_final_confirm_with_merge_word_false_skips_merged_file(self) -> None:
        self._prepare_all_batches_confirmed()

        status, confirmed = self.request("/api/final-delivery/confirm", "POST", {"merge_word": False})
        self.assertEqual(status, 200)
        self.assertIsNone(confirmed["merged_word"])

        status, after = self.request("/api/final-delivery")
        self.assertEqual(status, 200)
        self.assertTrue(after["final_delivery"]["final_confirmed"])
        self.assertIsNone(after["final_delivery"]["merged_word"])


if __name__ == "__main__":
    unittest.main()
