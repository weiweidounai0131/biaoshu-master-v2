#!/usr/bin/env python3
"""Local browser confirmation service for biaoshu-master.

The browser never calls an AI provider. The agent writes stage recommendations;
the page edits them and this server persists a hash-bound user receipt.
"""

from __future__ import annotations

import argparse
import json
import hashlib
import re
import signal
import webbrowser
import os
import subprocess
import sys
import time
import shutil
import urllib.parse
import urllib.request
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

SCRIPTS_ROOT = Path(__file__).resolve().parents[1]
if str(SCRIPTS_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT))

import rule_profiles
from bid_confirm_ui import stage4_batches
from bid_confirm_ui.constants import *  # noqa: F401,F403
from bid_confirm_ui.process_runtime import *  # noqa: F401,F403
from bid_confirm_ui.validators import *  # noqa: F401,F403
from bid_confirm_ui.workflow_state import *  # noqa: F401,F403


class BidConfirmHandler(SimpleHTTPRequestHandler):
    server: "BidConfirmServer"

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write("[bid-confirm-ui] " + fmt % args + "\n")

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        super().end_headers()

    def send_json(self, data: dict[str, Any], status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/api/health":
            self.send_json({"ok": True, "service": "biaoshu-master-confirm-ui", "project": str(self.server.project_dir), "pid": os.getpid(), "port": self.server.server_port})
            return
        if self.path == "/api/session":
            state = maybe_advance_to_stage1(self.server.data_dir)
            stage = state["active_stage"]
            ready_hash = None
            try:
                _, ready_hash = recommendation_ready(self.server.data_dir, stage)
            except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError):
                pass
            wait = None
            wait_path = self.server.data_dir / AGENT_WAIT
            if wait_path.exists():
                try:
                    wait = read_json(wait_path)
                except (OSError, ValueError, json.JSONDecodeError):
                    wait = None
            handoff_ready = bool(
                ready_hash
                and wait
                and wait.get("stage") == stage
                and wait.get("status") == "waiting"
                and wait.get("recommendation_sha256") == ready_hash
                and process_alive(int(wait.get("pid", 0)))
            )
            self.send_json({
                "ok": True,
                "stage": stage,
                "mode": state["mode"],
                "completed": state.get("completed", []),
                "project": str(self.server.project_dir),
                "recommendation_ready": bool(ready_hash),
                "recommendation_sha256": ready_hash,
                "handoff_ready": handoff_ready,
            })
            return
        if self.path == "/api/callback-status":
            self.send_json(callback_status(self.server.data_dir))
            return
        if self.path == "/api/delivery-status":
            self.send_json({"ok": True, **delivery_status(self.server.project_dir)})
            return
        if self.path == "/api/generation-rules":
            try:
                self.send_json({"ok": True, "generation_rules": rule_profiles.list_profiles()})
            except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError) as exc:
                self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.UNPROCESSABLE_ENTITY)
            return
        if self.path == "/api/intake":
            try:
                source_path = self.server.data_dir / INTAKE_INPUT
                if not source_path.exists():
                    raise ValueError("入口预填尚未完成；请先生成项目背景和资料路径")
                source = read_json(source_path)
                validate_intake_prefill_ready(source)
                receipt_path = self.server.data_dir / INTAKE_RECEIPT
                receipt = read_json(receipt_path) if receipt_path.exists() else None
                valid = bool(receipt and receipt.get("status") == "confirmed" and receipt.get("source_sha256") == sha256_data(source))
                if valid:
                    valid = intake_receipt_valid(self.server.data_dir) is not None
                self.send_json({
                    "ok": True,
                    "recommendation": source,
                    "source_sha256": sha256_data(source),
                    "receipt": receipt if valid else None,
                    "materials": intake_materials(source),
                    "receipt_materials": intake_materials(receipt) if valid else None,
                    "material_policy": source.get("material_policy", MATERIAL_POLICY),
                    "workflow": maybe_advance_to_stage1(self.server.data_dir),
                })
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.UNPROCESSABLE_ENTITY)
            return
        if self.path == "/api/stage3":
            try:
                bound = stage3_recommendation_valid(self.server.data_dir)
                if not bound:
                    raise ValueError("图片规划尚未生成，或标书框架确认回执已经失效")
                source, stage2_receipt = bound
                source_hash = sha256_data(source)
                confirmed = stage3_confirmation_valid(self.server.data_dir)
                receipt = confirmed[2] if confirmed else None
                if not receipt and stage_ai_adjust_status(self.server.data_dir, "stage3").get("status") != "waiting":
                    recommendation_ready(self.server.data_dir, "stage3")
                state = workflow_state(self.server.data_dir)
                draft_path = self.server.data_dir / STAGE3_DRAFT
                draft = read_json(draft_path) if draft_path.exists() and state.get("active_stage") == "stage3" and state.get("mode") == "editing" else None
                if draft and (
                    draft.get("source_sha256") != source_hash
                    or draft.get("stage2_confirmation_sha256") != stage2_receipt.get("confirmation_sha256")
                ):
                    draft = None
                self.send_json({
                    "ok": True,
                    "recommendation": source,
                    "source_sha256": source_hash,
                    "receipt": receipt,
                    "draft": draft,
                    "workflow": state,
                    "warnings": stage3_plan_warnings(receipt.get("data", source) if receipt else draft.get("data", source) if draft else source),
                })
            except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError) as exc:
                self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.UNPROCESSABLE_ENTITY)
            return
        if self.path == "/api/stage4":
            try:
                bound = stage4_recommendation_valid(self.server.data_dir)
                if not bound:
                    raise ValueError("最终交付方案尚未生成，或图片规划确认回执已经失效")
                source, stage3_receipt, chapters = bound
                source_hash = sha256_data(source)
                confirmed = stage4_confirmation_valid(self.server.data_dir)
                receipt = confirmed[2] if confirmed else None
                if not receipt:
                    recommendation_ready(self.server.data_dir, "stage4")
                state = workflow_state(self.server.data_dir)
                draft_path = self.server.data_dir / STAGE4_DRAFT
                draft = read_json(draft_path) if draft_path.exists() and state.get("active_stage") == "stage4" and state.get("mode") == "editing" else None
                if draft and (
                    draft.get("source_sha256") != source_hash
                    or draft.get("stage3_confirmation_sha256") != stage3_receipt.get("confirmation_sha256")
                ):
                    draft = None
                self.send_json({
                    "ok": True,
                    "recommendation": source,
                    "source_sha256": source_hash,
                    "receipt": receipt,
                    "draft": draft,
                    "workflow": state,
                    "chapters": chapters,
                    "word_batch_capacity": stage4_batches.max_batch_count(chapters),
                })
            except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError) as exc:
                self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.UNPROCESSABLE_ENTITY)
            return
        batch_plan_match = re.fullmatch(r"/api/stage4/batch-plan\?count=(\d+)", self.path)
        if batch_plan_match:
            try:
                bound = stage4_recommendation_valid(self.server.data_dir)
                if not bound:
                    raise ValueError("最终交付方案尚未生成，或上游确认回执已经失效")
                source, stage3_receipt, chapters = bound
                count = int(batch_plan_match.group(1))
                images = stage3_receipt.get("data", {}).get("images", [])
                batches, capacity = stage4_batches.build_word_batches(
                    chapters, count, source["summary"]["project_name"], images,
                )
                delivery = dict(source["delivery"])
                delivery.pop("subagent_execution", None)
                delivery["word_batch_count"] = count
                delivery["word_batches"] = batches
                subagent_caps = source.get("production_capabilities", {}).get("subagents") if isinstance(source.get("production_capabilities"), dict) else None
                validate_delivery_plan(delivery, chapters, len(images), images, subagent_caps)
                self.send_json({"ok": True, "word_batch_count": count, "word_batch_capacity": capacity, "word_batches": batches})
            except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError) as exc:
                self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.UNPROCESSABLE_ENTITY)
            return
        if self.path == "/api/stage2":
            try:
                stage1_bound = stage1_confirmation_valid(self.server.data_dir)
                if not stage1_bound:
                    raise ValueError("项目口径确认回执已失效，请返回第一阶段重新确认")
                _, stage1_receipt = stage1_bound
                source = read_json(self.server.data_dir / STAGE2_INPUT)
                validate_stage2(source, stage1_receipt)
                source_hash = sha256_data(source)
                confirmed = stage2_confirmation_valid(self.server.data_dir)
                receipt = confirmed[1] if confirmed else None
                if not receipt and stage_ai_adjust_status(self.server.data_dir, "stage2").get("status") != "waiting" and stage2_rebalance_status(self.server.data_dir).get("status") != "waiting":
                    recommendation_ready(self.server.data_dir, "stage2")
                state = workflow_state(self.server.data_dir)
                draft_path = self.server.data_dir / STAGE2_DRAFT
                draft = read_json(draft_path) if draft_path.exists() and state.get("active_stage") == "stage2" and state.get("mode") == "editing" else None
                if draft and draft.get("source_sha256") != source_hash:
                    draft = None
                try:
                    stage3_available = bool(stage3_recommendation_valid(self.server.data_dir))
                except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError):
                    stage3_available = False
                self.send_json({"ok": True, "recommendation": source, "source_sha256": source_hash, "receipt": receipt, "draft": draft, "workflow": state, "stage3_available": stage3_available, "tender_position": tender_position_from_stage1_receipt(stage1_receipt)})
            except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError) as exc:
                self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.UNPROCESSABLE_ENTITY)
            return
        if self.path == "/api/stage2/rebalance-status":
            try:
                self.send_json({"ok": True, **stage2_rebalance_status(self.server.data_dir)})
            except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError) as exc:
                self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.UNPROCESSABLE_ENTITY)
            return
        if self.path == "/api/stage2/ai-adjust-status":
            try:
                self.send_json({"ok": True, **stage_ai_adjust_status(self.server.data_dir, "stage2")})
            except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError) as exc:
                self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.UNPROCESSABLE_ENTITY)
            return
        if self.path == "/api/stage3/ai-adjust-status":
            try:
                self.send_json({"ok": True, **stage_ai_adjust_status(self.server.data_dir, "stage3")})
            except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError) as exc:
                self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.UNPROCESSABLE_ENTITY)
            return
        if self.path == "/api/stage1":
            try:
                source = read_json(self.server.data_dir / STAGE1_INPUT)
                validate_stage1(source)
                validate_stage1_binding(self.server.data_dir, source)
                source_hash = sha256_data(source)
                confirmed = stage1_confirmation_valid(self.server.data_dir)
                receipt = confirmed[1] if confirmed else None
                if not receipt:
                    recommendation_ready(self.server.data_dir, "stage1")
                state = maybe_advance_to_stage1(self.server.data_dir)
                draft_path = self.server.data_dir / STAGE1_DRAFT
                draft = read_json(draft_path) if draft_path.exists() and state.get("active_stage") == "stage1" and state.get("mode") == "editing" else None
                if draft and draft.get("source_sha256") and draft.get("source_sha256") != source_hash:
                    draft = None
                self.send_json({
                    "ok": True,
                    "recommendation": source,
                    "source_sha256": source_hash,
                    "receipt": receipt,
                    "draft": draft,
                    "workflow": state,
                    "stage2_available": is_recommendation_ready(self.server.data_dir, "stage2"),
                })
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.UNPROCESSABLE_ENTITY)
            return
        if self.path in ("/", "/index.html"):
            self.path = "/index.html"
        return super().do_GET()

    def do_POST(self) -> None:
        if self.path == "/api/page-presence":
            self.record_page_presence()
            return
        if self.path == "/api/intake/confirm":
            self.confirm_intake()
            return
        if self.path == "/api/stage1/confirm":
            self.confirm_stage1()
            return
        if self.path == "/api/stage2/confirm":
            self.confirm_stage2()
            return
        if self.path == "/api/stage2/rebalance":
            self.rebalance_stage2()
            return
        if self.path == "/api/stage2/ai-adjust":
            self.adjust_stage_ai("stage2")
            return
        if self.path == "/api/stage3/confirm":
            self.confirm_stage3()
            return
        if self.path == "/api/stage3/ai-adjust":
            self.adjust_stage_ai("stage3")
            return
        if self.path == "/api/stage4/confirm":
            self.confirm_stage4()
            return
        if self.path == "/api/generation-rules/default":
            self.set_generation_rule_default()
            return
        if self.path == "/api/stage1/reopen":
            self.reopen_stage1()
            return
        if self.path == "/api/stage2/reopen":
            self.reopen_stage2()
            return
        if self.path == "/api/stage3/reopen":
            self.reopen_stage3()
            return
        if self.path == "/api/stage4/reopen":
            self.reopen_stage4()
            return
        if self.path == "/api/materials/select":
            self.select_materials()
            return
        if self.path == "/api/shutdown":
            self.send_json({"ok": True})
            self.server.stop_requested = True
            return
        self.send_json({"ok": False, "error": "not found"}, HTTPStatus.NOT_FOUND)

    def record_page_presence(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 10_000:
                raise ValueError("确认台页面状态请求无效")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("确认台页面状态请求无效")
            status = record_page_presence(self.server.data_dir, payload.get("page"), payload.get("instance_id"))
            self.send_json({"ok": True, "presence": status})
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.UNPROCESSABLE_ENTITY)

    def confirm_stage1(self) -> None:
        try:
            state = workflow_state(self.server.data_dir)
            if state.get("active_stage") != "stage1" or state.get("mode") != "editing":
                raise ValueError("项目口径已经确认；如需修改，请先使用“修改本阶段”重新开启")
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 2_000_000:
                raise ValueError("invalid request size")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            source = read_json(self.server.data_dir / STAGE1_INPUT)
            validate_stage1(source)
            validate_stage1_binding(self.server.data_dir, source)
            source_hash = sha256_data(source)
            if payload.get("source_sha256") != source_hash:
                raise ValueError("项目口径已更新，请刷新页面后重新确认")
            editable = payload.get("data")
            if not isinstance(editable, dict):
                raise ValueError("data must be an object")
            project = editable.get("project")
            formatting = editable.get("formatting")
            if not isinstance(project, dict) or not str(project.get("project_name", "")).strip():
                raise ValueError("project name is required")
            if not isinstance(formatting, dict):
                raise ValueError("formatting is required")
            validate_scoring_extraction(editable.get("scoring_extraction"))
            intake_bound = intake_receipt_valid(self.server.data_dir)
            tender_position = normalize_tender_position(
                intake_bound[1].get("tender_position") if intake_bound else source.get("tender_position")
            )
            try:
                target_pages = int(formatting.get("target_pages", 0))
            except (TypeError, ValueError):
                raise ValueError("target pages must be an integer")
            if target_pages < 1 or target_pages > 5000:
                raise ValueError("target pages must be between 1 and 5000")
            receipt = {
                "schema_version": 1,
                "stage": "stage1",
                "status": "confirmed",
                "project_id": source["project_id"],
                "run_id": source.get("run_id"),
                "tender_position": tender_position,
                "source_sha256": source_hash,
                "data": editable,
                "confirmed_at": utc_now(),
            }
            receipt["confirmation_sha256"] = sha256_data(receipt)
            archive_files(self.server.data_dir, [STAGE2_INPUT, STAGE2_RECEIPT, STAGE2_DRAFT, STAGE2_REBALANCE_REQUEST, STAGE2_AI_ADJUST_REQUEST, STAGE3_INPUT, STAGE3_RECEIPT, STAGE3_DRAFT, STAGE3_AI_ADJUST_REQUEST, STAGE4_INPUT, STAGE4_RECEIPT, STAGE4_DRAFT], "confirm-stage1")
            atomic_write_json(self.server.data_dir / STAGE1_RECEIPT, receipt)
            archive_files(self.server.data_dir, [STAGE1_DRAFT], "confirm-stage1-draft")
            completed = ["intake", "stage1"] if intake_receipt_valid(self.server.data_dir) else ["stage1"]
            write_workflow_state(self.server.data_dir, "stage1", "awaiting_stage2", completed)
            self.send_json({"ok": True, "receipt": receipt})
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.UNPROCESSABLE_ENTITY)

    def adjust_stage_ai(self, stage: str) -> None:
        try:
            if stage not in {"stage2", "stage3"}:
                raise ValueError("不支持的阶段整体调整")
            state = workflow_state(self.server.data_dir)
            if state.get("active_stage") != stage or state.get("mode") != "editing":
                label = "标书框架" if stage == "stage2" else "图片规划"
                raise ValueError(f"请先将{label}置于可编辑状态")
            if stage == "stage2" and stage2_rebalance_status(self.server.data_dir).get("status") == "waiting":
                raise ValueError("已有篇幅重新调整请求正在处理，请等待AI完成")
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 8_000_000:
                raise ValueError("invalid request size")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            instruction = payload.get("instruction")
            if not isinstance(instruction, str) or not instruction.strip():
                raise ValueError("请填写整体调整要求")
            instruction = instruction.strip()
            if len(instruction) > 20_000:
                raise ValueError("整体调整要求不能超过20000字")
            current_data = payload.get("data")
            if current_data is not None and not isinstance(current_data, dict):
                raise ValueError("data must be an object")
            if stage == "stage2":
                bound = stage1_confirmation_valid(self.server.data_dir)
                source_path = self.server.data_dir / STAGE2_INPUT
            else:
                bound = stage2_confirmation_valid(self.server.data_dir)
                source_path = self.server.data_dir / STAGE3_INPUT
            if not bound:
                raise ValueError("前序确认回执已失效，请先恢复前序阶段")
            source = read_json(source_path)
            if stage == "stage2":
                validate_stage2(source, bound[1])
                binding_key = "stage1_confirmation_sha256"
            else:
                validate_stage3(source, bound[1])
                binding_key = "stage2_confirmation_sha256"
            source_hash = sha256_data(source)
            if payload.get("source_sha256") != source_hash:
                raise ValueError("当前推荐内容已更新，请刷新页面后重新提交整体调整")
            request_path = ai_adjust_request_path(self.server.data_dir, stage)
            if request_path is None:
                raise ValueError("不支持的阶段整体调整")
            if request_path.exists():
                existing = read_json(request_path)
                if existing.get("status") == "pending":
                    existing_status = stage_ai_adjust_status(self.server.data_dir, stage)
                    if existing_status.get("status") == "waiting":
                        raise ValueError("已有整体调整请求正在处理，请等待AI完成")
                archive_files(self.server.data_dir, [request_path.name], f"replace-{stage}-ai-adjust")
            request = {
                "schema_version": 1,
                "stage": f"{stage}-ai-adjust",
                "status": "pending",
                "request_id": hashlib.sha256(f"{stage}:{source_hash}:{time.time_ns()}".encode("utf-8")).hexdigest()[:24],
                "project_id": source["project_id"],
                binding_key: bound[1]["confirmation_sha256"],
                "source_sha256": source_hash,
                "instruction": instruction,
                "current_data": current_data,
                "requested_at": utc_now(),
            }
            atomic_write_json(request_path, request)
            generating = dict(source)
            generating["generation_status"] = "generating"
            generating["ai_adjust_request_id"] = request["request_id"]
            if stage == "stage2":
                generating.pop("rebalance_request_id", None)
                archive_files(
                    self.server.data_dir,
                    [STAGE2_REBALANCE_REQUEST, STAGE3_INPUT, STAGE3_RECEIPT, STAGE3_DRAFT, STAGE3_AI_ADJUST_REQUEST, STAGE4_INPUT, STAGE4_RECEIPT, STAGE4_DRAFT],
                    "ai-adjust-stage2",
                )
            else:
                archive_files(self.server.data_dir, [STAGE4_INPUT, STAGE4_RECEIPT, STAGE4_DRAFT], "ai-adjust-stage3")
            atomic_write_json(source_path, generating)
            completed = ["intake", "stage1"] if stage == "stage2" and intake_receipt_valid(self.server.data_dir) else ["stage1"] if stage == "stage2" else ["intake", "stage1", "stage2"] if intake_receipt_valid(self.server.data_dir) else ["stage1", "stage2"]
            write_workflow_state(self.server.data_dir, stage, "editing", completed)
            self.send_json({"ok": True, "request": request})
        except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError) as exc:
            self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.UNPROCESSABLE_ENTITY)

    def rebalance_stage2(self) -> None:
        try:
            state = workflow_state(self.server.data_dir)
            if state.get("active_stage") != "stage2" or state.get("mode") != "editing":
                raise ValueError("请先将标书框架置于可编辑状态")
            if stage_ai_adjust_status(self.server.data_dir, "stage2").get("status") == "waiting":
                raise ValueError("已有整体调整请求正在处理，请等待AI完成")
            if stage2_rebalance_status(self.server.data_dir).get("status") == "waiting":
                raise ValueError("已有页数重分配请求正在处理，请等待AI完成")
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 200_000:
                raise ValueError("invalid request size")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            stage1_bound = stage1_confirmation_valid(self.server.data_dir)
            if not stage1_bound:
                raise ValueError("项目口径确认回执已失效，请返回第一阶段重新确认")
            _, stage1_receipt = stage1_bound
            source = read_json(self.server.data_dir / STAGE2_INPUT)
            validate_stage2(source, stage1_receipt)
            source_hash = sha256_data(source)
            if payload.get("source_sha256") != source_hash:
                raise ValueError("标书框架已更新，请刷新页面后重新调整")
            requested = payload.get("chapter_pages")
            if not isinstance(requested, list) or len(requested) != len(source["chapters"]):
                raise ValueError("章节页数必须完整覆盖全部一级章节")
            old_map = {str(chapter.get("id", "")).strip(): chapter for chapter in source["chapters"]}
            seen: set[str] = set()
            chapter_pages: list[dict[str, Any]] = []
            total = 0
            for item in requested:
                if not isinstance(item, dict):
                    raise ValueError("章节页数项必须是对象")
                chapter_id = str(item.get("id", "")).strip()
                if not chapter_id or chapter_id in seen or chapter_id not in old_map:
                    raise ValueError("章节页数包含重复或未知章节")
                raw_pages = item.get("pages")
                if isinstance(raw_pages, bool) or not isinstance(raw_pages, int) or raw_pages < 1:
                    raise ValueError("每个一级章节至少保留1页")
                chapter = old_map[chapter_id]
                chapter_pages.append({"id": chapter_id, "number": chapter.get("number"), "title": chapter.get("title"), "pages": raw_pages})
                seen.add(chapter_id)
                total += raw_pages
            if seen != set(old_map):
                raise ValueError("章节页数必须完整覆盖全部一级章节")
            old_total = sum(int(chapter.get("pages", 0) or 0) for chapter in source["chapters"])
            if total != old_total:
                raise ValueError("重新调整只能重新分配页数，章节总页数必须保持不变")
            request = {
                "schema_version": 1,
                "stage": "stage2-rebalance",
                "status": "pending",
                "request_id": hashlib.sha256(f"{source_hash}:{time.time_ns()}".encode("utf-8")).hexdigest()[:24],
                "project_id": source["project_id"],
                "stage1_confirmation_sha256": stage1_receipt["confirmation_sha256"],
                "source_sha256": source_hash,
                "target_pages": int(source["target_pages"]),
                "total_pages": total,
                "chapter_pages": chapter_pages,
                "requested_at": utc_now(),
            }
            atomic_write_json(self.server.data_dir / STAGE2_REBALANCE_REQUEST, request)
            generating = dict(source)
            generating["generation_status"] = "generating"
            generating["rebalance_request_id"] = request["request_id"]
            atomic_write_json(self.server.data_dir / STAGE2_INPUT, generating)
            archive_files(self.server.data_dir, [STAGE3_INPUT, STAGE3_RECEIPT, STAGE3_DRAFT, STAGE4_INPUT, STAGE4_RECEIPT, STAGE4_DRAFT], "rebalance-stage2")
            write_workflow_state(self.server.data_dir, "stage2", "editing", ["intake", "stage1"] if intake_receipt_valid(self.server.data_dir) else ["stage1"])
            self.send_json({"ok": True, "request": request})
        except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError) as exc:
            self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.UNPROCESSABLE_ENTITY)

    def confirm_intake(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 2_000_000:
                raise ValueError("invalid request size")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            source_path = self.server.data_dir / INTAKE_INPUT
            if not source_path.exists():
                raise ValueError("入口预填尚未完成；请先生成项目背景和资料路径")
            source = read_json(source_path)
            validate_intake_prefill_ready(source)
            source_hash = sha256_data(source)
            if payload.get("source_sha256") != source_hash:
                raise ValueError("入口信息已更新，请刷新页面后重新提交")
            background = str(payload.get("background", "")).strip()
            tender_position = normalize_tender_position(payload.get("tender_position"))
            background_value = payload.get("background_paths")
            if background_value is None:
                background_value = payload.get("source_paths")
            materials = {
                "background_paths": normalized_paths(background_value),
                "reference_paths": normalized_paths(payload.get("reference_paths")),
            }
            validate_material_separation(materials)
            all_paths = materials["background_paths"] + materials["reference_paths"]
            relative_paths = [path for path in all_paths if not Path(path).is_absolute()]
            if relative_paths:
                raise ValueError("资料路径必须是本地绝对路径：" + relative_paths[0])
            missing_paths = [path for path in all_paths if not Path(path).exists()]
            if missing_paths:
                raise ValueError("本地资料路径不存在：" + missing_paths[0])
            if not background:
                raise ValueError("请填写项目背景后再开始分析")
            receipt_path = self.server.data_dir / INTAKE_RECEIPT
            existing_receipt = read_json(receipt_path) if receipt_path.exists() else None
            if existing_receipt:
                valid_existing = existing_receipt.get("status") == "confirmed" and existing_receipt.get("source_sha256") == source_hash
                if (valid_existing and existing_receipt.get("background") == background
                        and intake_materials(existing_receipt) == materials
                        and normalize_tender_position(existing_receipt.get("tender_position")) == tender_position):
                    self.send_json({"ok": True, "action": "analysis_required", "receipt": existing_receipt, "idempotent": True})
                    return
                self.send_json({"ok": False, "error": "背景与资料已经提交。如需更换，请重新开始整个项目流程。"}, HTTPStatus.CONFLICT)
                return
            state = workflow_state(self.server.data_dir)
            if state.get("active_stage") != "intake" or state.get("mode") != "editing":
                self.send_json({"ok": False, "error": "当前项目已经进入正式流程，不能再次修改背景与资料。"}, HTTPStatus.CONFLICT)
                return
            receipt = {
                "schema_version": 2,
                "stage": "intake",
                "status": "confirmed",
                "project_id": source["project_id"],
                "run_id": source.get("run_id"),
                "source_sha256": source_hash,
                "background": background,
                "background_paths": materials["background_paths"],
                "reference_paths": materials["reference_paths"],
                "material_policy": MATERIAL_POLICY,
                "tender_position": tender_position,
                "confirmed_at": utc_now(),
            }
            receipt["confirmation_sha256"] = sha256_data(receipt)
            archive_files(self.server.data_dir, [STAGE1_INPUT, STAGE1_RECEIPT, STAGE2_INPUT, STAGE2_RECEIPT, STAGE3_INPUT, STAGE3_RECEIPT, STAGE4_INPUT, STAGE4_RECEIPT, STAGE1_DRAFT, STAGE2_DRAFT, STAGE3_DRAFT, STAGE4_DRAFT, STAGE2_REBALANCE_REQUEST, STAGE2_AI_ADJUST_REQUEST, STAGE3_AI_ADJUST_REQUEST], "new-intake")
            atomic_write_json(self.server.data_dir / INTAKE_RECEIPT, receipt)
            write_workflow_state(self.server.data_dir, "intake", "awaiting_analysis", ["intake"])
            self.send_json({"ok": True, "action": "analysis_required", "receipt": receipt})
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.UNPROCESSABLE_ENTITY)

    def confirm_stage2(self) -> None:
        try:
            state = workflow_state(self.server.data_dir)
            if state.get("active_stage") != "stage2" or state.get("mode") != "editing":
                raise ValueError("标书框架已经确认；如需修改，请先使用“修改本阶段”重新开启")
            if stage_ai_adjust_status(self.server.data_dir, "stage2").get("status") == "waiting":
                raise ValueError("AI正在按整体调整意见重新生成标书框架，请等待完成后再确认")
            if stage2_rebalance_status(self.server.data_dir).get("status") == "waiting":
                raise ValueError("AI正在重新分配章节页数，请等待完成后再确认")
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 8_000_000:
                raise ValueError("invalid request size")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            stage1_bound = stage1_confirmation_valid(self.server.data_dir)
            if not stage1_bound:
                raise ValueError("项目口径确认回执已失效，请返回第一阶段重新确认")
            _, stage1_receipt = stage1_bound
            source = read_json(self.server.data_dir / STAGE2_INPUT)
            validate_stage2(source, stage1_receipt)
            source_hash = sha256_data(source)
            if payload.get("source_sha256") != source_hash:
                raise ValueError("标书框架已更新，请刷新页面后重新确认")
            data = payload.get("data")
            if not isinstance(data, dict):
                raise ValueError("data must be an object")
            target = int(source["target_pages"])
            planned = validate_outline(
                data.get("chapters"),
                target,
                data.get("coverage"),
                tender_position_from_stage1_receipt(stage1_receipt),
            )
            validate_scorepoint_outline(
                data.get("chapters"),
                stage1_receipt.get("data", {}).get("scoring_extraction"),
            )
            if not isinstance(data.get("coverage"), dict):
                data["coverage"] = {}
            data["planned_pages"] = planned
            receipt = {
                "schema_version": 1,
                "stage": "stage2",
                "status": "confirmed",
                "project_id": source["project_id"],
                "stage1_confirmation_sha256": stage1_receipt["confirmation_sha256"],
                "source_sha256": source_hash,
                "data": data,
                "authority": {
                    "latest": True,
                    "overrides_stage1_generated_outline": True,
                    "scope": ["chapters", "coverage", "planned_pages"],
                },
                "confirmed_at": utc_now(),
            }
            receipt["confirmation_sha256"] = sha256_data(receipt)
            archive_files(self.server.data_dir, [STAGE3_INPUT, STAGE3_RECEIPT, STAGE3_DRAFT, STAGE3_AI_ADJUST_REQUEST, STAGE4_INPUT, STAGE4_RECEIPT, STAGE4_DRAFT, STAGE2_REBALANCE_REQUEST, STAGE2_AI_ADJUST_REQUEST], "confirm-stage2")
            atomic_write_json(self.server.data_dir / STAGE2_RECEIPT, receipt)
            archive_files(self.server.data_dir, [STAGE2_DRAFT], "confirm-stage2-draft")
            completed = ["intake", "stage1", "stage2"] if intake_receipt_valid(self.server.data_dir) else ["stage1", "stage2"]
            write_workflow_state(self.server.data_dir, "stage2", "confirmed", completed)
            self.send_json({"ok": True, "receipt": receipt})
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.UNPROCESSABLE_ENTITY)

    def confirm_stage3(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 8_000_000:
                raise ValueError("invalid request size")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            bound = stage3_recommendation_valid(self.server.data_dir)
            if not bound:
                raise ValueError("图片规划尚未生成，或标书框架确认回执已经失效")
            source, stage2_receipt = bound
            source_hash = sha256_data(source)
            if payload.get("source_sha256") != source_hash:
                raise ValueError("图片规划已更新，请刷新页面后重新确认")
            data = payload.get("data")
            if not isinstance(data, dict):
                raise ValueError("data must be an object")
            state = workflow_state(self.server.data_dir)
            existing_path = self.server.data_dir / STAGE3_RECEIPT
            if state.get("active_stage") != "stage3" or state.get("mode") != "editing":
                if existing_path.exists():
                    existing = read_json(existing_path)
                    if (existing.get("source_sha256") == source_hash and existing.get("data") == data
                            and confirmation_digest_valid(existing)):
                        self.send_json({"ok": True, "receipt": existing,
                                        "warnings": stage3_plan_warnings(existing["data"]),
                                        "already_confirmed": True})
                        return
                raise ValueError("图片规划已经确认；如需修改，请先使用“修改本阶段”重新开启")
            if stage_ai_adjust_status(self.server.data_dir, "stage3").get("status") == "waiting":
                raise ValueError("AI正在按整体调整意见重新生成图片规划，请等待完成后再确认")
            validate_image_plan(data, stage2_receipt)
            receipt = {
                "schema_version": 1,
                "stage": "stage3",
                "status": "confirmed",
                "project_id": source["project_id"],
                "stage2_confirmation_sha256": stage2_receipt["confirmation_sha256"],
                "source_sha256": source_hash,
                "data": {
                    "visual_direction": data["visual_direction"],
                    "chapter_settings": data["chapter_settings"],
                    "images": data["images"],
                    "cleanup_actions": data["cleanup_actions"],
                },
                "authority": {"latest": True, "overrides_stage3_recommendation": True},
                "confirmed_at": utc_now(),
            }
            receipt["confirmation_sha256"] = sha256_data(receipt)
            archive_files(self.server.data_dir, [STAGE4_INPUT, STAGE4_RECEIPT, STAGE4_DRAFT], "confirm-stage3")
            atomic_write_json(self.server.data_dir / STAGE3_RECEIPT, receipt)
            archive_files(self.server.data_dir, [STAGE3_DRAFT, STAGE3_AI_ADJUST_REQUEST], "confirm-stage3-draft")
            completed = ["intake", "stage1", "stage2", "stage3"] if intake_receipt_valid(self.server.data_dir) else ["stage1", "stage2", "stage3"]
            write_workflow_state(self.server.data_dir, "stage3", "confirmed", completed)
            self.send_json({"ok": True, "receipt": receipt, "warnings": stage3_plan_warnings(receipt["data"])})
        except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError) as exc:
            self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.UNPROCESSABLE_ENTITY)

    def confirm_stage4(self) -> None:
        try:
            state = workflow_state(self.server.data_dir)
            if state.get("active_stage") != "stage4" or state.get("mode") != "editing":
                raise ValueError("最终交付方案已经确认；如需修改，请先使用“修改本阶段”重新开启")
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 2_000_000:
                raise ValueError("invalid request size")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            bound = stage4_recommendation_valid(self.server.data_dir)
            if not bound:
                raise ValueError("最终交付方案尚未生成，或图片规划确认回执已经失效")
            source, stage3_receipt, chapters = bound
            source_hash = sha256_data(source)
            if payload.get("source_sha256") != source_hash:
                raise ValueError("最终交付建议已经变化，请刷新后重新确认")
            data = payload.get("data")
            image_count = len(stage3_receipt.get("data", {}).get("images", []))
            if "generation_rule" not in data:
                data["generation_rule"] = rule_profiles.default_selection()
            validate_delivery_plan(
                data, chapters, image_count,
                stage3_receipt.get("data", {}).get("images", []),
                (source.get("production_capabilities") or {}).get("subagents"),
            )
            capabilities = (source.get("production_capabilities") or {}).get("subagents", {})
            if capabilities.get("subagents_available") is True and data.get("word_batch_count", 1) > 1 and "subagent_execution" not in data:
                raise ValueError("请先选择是否启用子代理及其安排方式")
            rule_profiles.validate_selection(data["generation_rule"])
            data["delivery_output_dir"] = validate_delivery_output_dir(data)
            receipt = {
                "schema_version": 1,
                "stage": "stage4",
                "status": "confirmed",
                "project_id": source["project_id"],
                "stage3_confirmation_sha256": stage3_receipt["confirmation_sha256"],
                "source_sha256": source_hash,
                "data": data,
                "confirmed_at": utc_now(),
            }
            receipt["confirmation_sha256"] = sha256_data(receipt)
            atomic_write_json(self.server.data_dir / STAGE4_RECEIPT, receipt)
            archive_files(self.server.data_dir, [STAGE4_DRAFT], "confirm-stage4-draft")
            completed = ["intake", "stage1", "stage2", "stage3", "stage4"] if intake_receipt_valid(self.server.data_dir) else ["stage1", "stage2", "stage3", "stage4"]
            write_workflow_state(self.server.data_dir, "stage4", "confirmed", completed)
            self.send_json({"ok": True, "receipt": receipt})
        except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError) as exc:
            self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.UNPROCESSABLE_ENTITY)

    def reopen_stage1(self) -> None:
        try:
            receipt = read_json(self.server.data_dir / STAGE1_RECEIPT)
            source_path = self.server.data_dir / STAGE1_INPUT
            source_hash = sha256_data(read_json(source_path)) if source_path.exists() else receipt.get("source_sha256")
            archived_delivery = archive_delivery_workspace(self.server.project_dir, "reopen-stage1")
            atomic_write_json(self.server.data_dir / STAGE1_DRAFT, {
                "data": receipt["data"],
                "source_sha256": source_hash,
                "based_on_confirmation_sha256": receipt["confirmation_sha256"],
                "reason": "user_reopened_stage1",
                "saved_at": utc_now(),
            })
            archived = archive_files(self.server.data_dir, [STAGE1_RECEIPT, STAGE2_INPUT, STAGE2_RECEIPT, STAGE2_DRAFT, STAGE2_REBALANCE_REQUEST, STAGE2_AI_ADJUST_REQUEST, STAGE3_INPUT, STAGE3_RECEIPT, STAGE3_DRAFT, STAGE3_AI_ADJUST_REQUEST, STAGE4_INPUT, STAGE4_RECEIPT, STAGE4_DRAFT], "reopen-stage1")
            completed = ["intake"] if intake_receipt_valid(self.server.data_dir) else []
            write_workflow_state(self.server.data_dir, "stage1", "editing", completed)
            self.send_json({"ok": True, "stage": "stage1", "mode": "editing", "archived": archived, "archived_delivery": archived_delivery})
        except (OSError, ValueError, json.JSONDecodeError, KeyError) as exc:
            self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.UNPROCESSABLE_ENTITY)

    def reopen_stage2(self) -> None:
        try:
            state = workflow_state(self.server.data_dir)
            if state.get("active_stage") == "stage2" and state.get("mode") == "editing":
                raise ValueError("只有已确认的标书框架可以重新开启修改")
            bound = stage2_confirmation_valid(self.server.data_dir)
            if not bound:
                raise ValueError("标书框架确认回执已失效，请刷新后重试")
            source, receipt = bound
            source_hash = sha256_data(source)
            archived_delivery = archive_delivery_workspace(self.server.project_dir, "reopen-stage2")
            atomic_write_json(self.server.data_dir / STAGE2_DRAFT, {
                "data": receipt["data"],
                "source_sha256": source_hash,
                "based_on_confirmation_sha256": receipt["confirmation_sha256"],
                "reason": "user_reopened_stage2",
                "saved_at": utc_now(),
            })
            archived = archive_files(self.server.data_dir, [STAGE2_RECEIPT, STAGE3_INPUT, STAGE3_RECEIPT, STAGE3_DRAFT, STAGE3_AI_ADJUST_REQUEST, STAGE4_INPUT, STAGE4_RECEIPT, STAGE4_DRAFT, STAGE2_REBALANCE_REQUEST, STAGE2_AI_ADJUST_REQUEST], "reopen-stage2")
            completed = ["intake", "stage1"] if intake_receipt_valid(self.server.data_dir) else ["stage1"]
            write_workflow_state(self.server.data_dir, "stage2", "editing", completed)
            self.send_json({"ok": True, "stage": "stage2", "mode": "editing", "archived": archived, "archived_delivery": archived_delivery})
        except (OSError, ValueError, json.JSONDecodeError, KeyError) as exc:
            self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.UNPROCESSABLE_ENTITY)

    def reopen_stage3(self) -> None:
        try:
            state = workflow_state(self.server.data_dir)
            if state.get("active_stage") == "stage3" and state.get("mode") == "editing":
                raise ValueError("图片规划已处于可编辑状态")
            confirmed = stage3_confirmation_valid(self.server.data_dir)
            if not confirmed:
                raise ValueError("图片规划确认回执已失效，请刷新后重试")
            source, stage2_receipt, receipt = confirmed
            source_hash = sha256_data(source)
            archived_delivery = archive_delivery_workspace(self.server.project_dir, "reopen-stage3")
            atomic_write_json(self.server.data_dir / STAGE3_DRAFT, {
                "data": receipt["data"],
                "source_sha256": source_hash,
                "stage2_confirmation_sha256": stage2_receipt["confirmation_sha256"],
                "based_on_confirmation_sha256": receipt["confirmation_sha256"],
                "reason": "user_reopened_stage3",
                "saved_at": utc_now(),
            })
            archived = archive_files(self.server.data_dir, [STAGE3_RECEIPT, STAGE4_INPUT, STAGE4_RECEIPT, STAGE4_DRAFT, STAGE3_AI_ADJUST_REQUEST], "reopen-stage3")
            completed = ["intake", "stage1", "stage2"] if intake_receipt_valid(self.server.data_dir) else ["stage1", "stage2"]
            write_workflow_state(self.server.data_dir, "stage3", "editing", completed)
            self.send_json({"ok": True, "stage": "stage3", "mode": "editing", "archived": archived, "archived_delivery": archived_delivery})
        except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError) as exc:
            self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.UNPROCESSABLE_ENTITY)

    def reopen_stage4(self) -> None:
        try:
            state = workflow_state(self.server.data_dir)
            if state.get("active_stage") == "stage4" and state.get("mode") == "editing":
                raise ValueError("最终交付方案已处于可编辑状态")
            confirmed = stage4_confirmation_valid(self.server.data_dir)
            if not confirmed:
                raise ValueError("最终交付确认回执已失效，请刷新后重试")
            source, stage3_receipt, receipt = confirmed
            archived_delivery = archive_delivery_workspace(self.server.project_dir, "reopen-stage4")
            atomic_write_json(self.server.data_dir / STAGE4_DRAFT, {
                "data": receipt["data"],
                "source_sha256": sha256_data(source),
                "stage3_confirmation_sha256": stage3_receipt["confirmation_sha256"],
                "based_on_confirmation_sha256": receipt["confirmation_sha256"],
                "reason": "user_reopened_stage4",
                "saved_at": utc_now(),
            })
            archived = archive_files(self.server.data_dir, [STAGE4_RECEIPT], "reopen-stage4")
            completed = ["intake", "stage1", "stage2", "stage3"] if intake_receipt_valid(self.server.data_dir) else ["stage1", "stage2", "stage3"]
            write_workflow_state(self.server.data_dir, "stage4", "editing", completed)
            self.send_json({"ok": True, "stage": "stage4", "mode": "editing", "archived": archived, "archived_delivery": archived_delivery})
        except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError) as exc:
            self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.UNPROCESSABLE_ENTITY)

    def select_materials(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            self.send_json({"ok": True, "paths": choose_local_paths(str(payload.get("kind", "files")))})
        except (OSError, ValueError, json.JSONDecodeError, subprocess.TimeoutExpired) as exc:
            self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.UNPROCESSABLE_ENTITY)

    def set_generation_rule_default(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 10_000:
                raise ValueError("规则默认设置请求无效")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("规则默认设置请求必须是对象")
            profile = rule_profiles.set_default(payload.get("id"))
            self.send_json({"ok": True, "default_profile": profile})
        except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError) as exc:
            self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.UNPROCESSABLE_ENTITY)


class BidConfirmServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, project_dir: Path, port: int):
        self.project_dir = project_dir
        self.data_dir = project_dir / DATA_DIR_NAME
        self.stop_requested = False
        super().__init__((HOST, port), lambda *args, **kwargs: BidConfirmHandler(*args, directory=str(STATIC_DIR), **kwargs))


def run_server(project_dir: Path, port: int) -> int:
    data_dir = project_dir / DATA_DIR_NAME
    data_dir.mkdir(parents=True, exist_ok=True)
    intake_path = data_dir / INTAKE_INPUT
    stage1_path = data_dir / STAGE1_INPUT
    if not intake_path.exists() and not stage1_path.exists():
        raise ValueError("入口预填尚未完成；请先运行 prepare_intake.py，再启动确认台")
    if intake_path.exists():
        validate_intake_prefill_ready(read_json(intake_path))
    if stage1_path.exists():
        stage1 = read_json(stage1_path)
        validate_stage1(stage1)
        validate_stage1_binding(data_dir, stage1)
    server = BidConfirmServer(project_dir, port)
    server.timeout = 0.5
    register_process(project_dir, os.getpid())
    atomic_write_json(project_dir / LOCK_NAME, {"pid": os.getpid(), "port": port, "project": str(project_dir), "started_at": utc_now()})
    last_process_cleanup = time.monotonic()
    try:
        print(f"http://{HOST}:{port}", flush=True)
        while not server.stop_requested:
            server.handle_request()
            if time.monotonic() - last_process_cleanup >= PROCESS_CLEANUP_INTERVAL_SECONDS:
                cleanup_stale_processes(project_dir)
                last_process_cleanup = time.monotonic()
    finally:
        server.server_close()
        unregister_process(project_dir, os.getpid())
        lock_path = project_dir / LOCK_NAME
        try:
            current_lock = read_json(lock_path)
            if int(current_lock.get("pid", 0)) == os.getpid():
                lock_path.unlink(missing_ok=True)
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            pass
    return 0


def launch_daemon(project_dir: Path, requested_port: int | None, no_browser: bool) -> int:
    project_dir = project_dir.expanduser().resolve()
    cleanup_stale_processes(project_dir)
    existing = load_lock(project_dir)
    if existing:
        port = int(existing["port"])
        url = f"http://{HOST}:{port}"
        # A live service already opened its page on first launch.  Reattaching
        # after a retry or workflow recovery must not create another tab.
        print(url)
        return 0
    port = requested_port if requested_port is not None else find_port(DEFAULT_PORT)
    # Keep browser ownership in this launcher so the result can be reported to
    # the calling AI. The detached child only serves HTTP and never opens a tab.
    # The legacy --no-browser flag is intentionally ignored for --daemon: a
    # confirmation workflow must always try to open its local confirmation page.
    command = [sys.executable, str(Path(__file__).resolve()), str(project_dir), "--serve", "--port", str(port), "--no-browser"]
    subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    deadline = time.time() + 10
    while time.time() < deadline:
        result = health(port)
        if result and result.get("service") == "biaoshu-master-confirm-ui" and result.get("project") == str(project_dir):
            url = f"http://{HOST}:{port}"
            browser_opened, browser_method = open_local_browser(url)
            mark_page_open_attempt(project_dir / DATA_DIR_NAME, url, browser_opened, browser_method)
            if not browser_opened:
                print(f"自动打开浏览器失败（{browser_method}）；确认台服务已启动，请使用输出地址恢复。", file=sys.stderr)
            print(f"{url} [browser_opened={'true' if browser_opened else 'false'} method={browser_method} page_heartbeat=pending]")
            return 0
        time.sleep(0.15)
    print("Confirmation service failed to start", file=sys.stderr)
    return 3


def shutdown(project_dir: Path) -> int:
    lock = load_lock(project_dir)
    if not lock:
        (project_dir / LOCK_NAME).unlink(missing_ok=True)
        return 0
    port = int(lock["port"])
    request = urllib.request.Request(f"http://{HOST}:{port}/api/shutdown", data=b"{}", method="POST", headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(request, timeout=2).read()
    except (OSError, urllib.error.URLError):
        try:
            os.kill(int(lock["pid"]), signal.SIGTERM)
        except OSError:
            pass
    for _ in range(30):
        if not process_alive(int(lock["pid"])):
            break
        time.sleep(0.1)
    (project_dir / LOCK_NAME).unlink(missing_ok=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("project_dir", type=Path)
    parser.add_argument("--daemon", action="store_true")
    parser.add_argument("--wait", action="store_true", help="启动确认台后等待本阶段用户确认回执")
    parser.add_argument("--serve", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--wait-only", action="store_true")
    parser.add_argument("--wait-stage", choices=["intake", "stage1", "stage2", "stage3", "stage4"], default="stage1")
    parser.add_argument("--wait-timeout", type=int, default=0, help="Seconds to wait; 0 waits indefinitely (default)")
    parser.add_argument("--shutdown", action="store_true")
    parser.add_argument("--port", type=int)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    project_dir = args.project_dir.expanduser().resolve()
    project_dir.mkdir(parents=True, exist_ok=True)
    if args.shutdown:
        return shutdown(project_dir)
    if args.wait_only:
        return wait_for_stage(project_dir, args.wait_stage, args.wait_timeout)
    if args.daemon:
        status = launch_daemon(project_dir, args.port, args.no_browser)
        return wait_for_stage(project_dir, args.wait_stage, args.wait_timeout) if status == 0 and args.wait else status
    port = args.port if args.port is not None else find_port(DEFAULT_PORT)
    if not args.no_browser:
        webbrowser.open(f"http://{HOST}:{port}")
    return run_server(project_dir, port)


if __name__ == "__main__":
    raise SystemExit(main())
