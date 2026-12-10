#!/usr/bin/env python3
"""Host-neutral delivery manifest and state protocol (facade & lifecycle operations).

This module deliberately contains no model calls and no DOCX/XLSX generation.
Any compatible AI host may use the persisted manifest and events to continue
the same bid-delivery workflow after a chat, browser, or host restart.
"""

from __future__ import annotations

import math
import sys
import time
from pathlib import Path
from typing import Any

SCRIPT_ROOT = Path(__file__).resolve().parents[1]
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))

from bid_confirm_ui import server as confirm_ui
import rule_profiles
from bid_delivery_ui.image_prompt import compose_ai_image_prompt, prompt_for_image
from bid_delivery_ui.store import *  # noqa: F401,F403
from bid_delivery_ui.manifest import *  # noqa: F401,F403
from bid_delivery_ui.validators import *  # noqa: F401,F403
from bid_delivery_ui.revisions import *  # noqa: F401,F403


def record_wps_page_check(project_dir: Path, batch_id: str, actual_pages: int, verifier: str) -> dict[str, Any]:
    """Record a page count observed in WPS without altering the source draft.

    The execution host must call this only after opening the exported DOCX in
    WPS. It is intentionally a separate result record because pagination is a
    rendered-document fact, not generated bid text.
    """
    manifest, batch, _source = load_batch_source(project_dir, batch_id)
    if manifest["status"] == "final_confirmed":
        raise ValueError("最终交付已确认，不能再登记页数或开启审校版")
    if batch["status"] not in {"ready_for_review", "confirmed"}:
        raise ValueError("当前Word批次不能登记WPS页数")
    _require_ai_recheck_passed(project_dir, manifest, batch)
    pages = _require_positive_int(actual_pages, "WPS实际页数")
    actor = _require_nonempty_string(verifier, "WPS校验执行者")
    validation = _validated_word_check(project_dir, manifest, batch)
    page = validation["page_verification"]
    raw_estimated_pages = page.get("raw_estimated_pages", page.get("estimated_pages"))
    if not isinstance(raw_estimated_pages, int) or raw_estimated_pages < 1:
        raise ValueError("Word页数校验记录缺少原始预计页数，无法校准")
    calibration = record_page_calibration(project_dir, manifest, batch, raw_estimated_pages, pages)
    lower_bound, upper_bound = page_bounds(batch["planned_pages"])
    within_tolerance = lower_bound <= pages <= upper_bound
    calibrated_estimated_pages = max(1, int(math.ceil(raw_estimated_pages * calibration["ratio"])))
    replan_required = pages < batch["planned_pages"] * REPLAN_ACTUAL_RATIO
    page.update({"status": "verified_wps", "actual_pages": pages, "verified_at": utc_now(), "verifier": actor,
                 "raw_estimated_pages": raw_estimated_pages, "estimated_pages": calibrated_estimated_pages,
                 "calibration_ratio": calibration["ratio"], "calibration_sample_count": calibration["sample_count"],
                 "within_tolerance": within_tolerance, "revision_required": not within_tolerance,
                 "replan_required": replan_required,
                 "allowed_min_pages": lower_bound, "allowed_max_pages": upper_bound})
    path = _safe_delivery_file(project_dir, f"{RESULTS_DIR_NAME}/word-batch-{batch['order']:02d}-validation.json")
    atomic_write_json(path, validation)
    if not within_tolerance:
        action = "expand" if pages < lower_bound else "compress"
        prior_status = batch["status"]
        if prior_status == "confirmed":
            _prepare_revision_filename(project_dir, batch)
            _archive_confirmation(_batch_confirmation_path(project_dir, batch), project_dir, f"batch-{batch['order']:02d}-page-mismatch")
            batch["review_confirmation_sha256"] = None
        batch["status"] = "revision_pending"
        manifest["active_batch_id"] = batch["id"]
        manifest["status"] = "revision_pending"
        manifest["pending_request_count"] += 1
        updated, event = _persist_event_and_manifest(
            project_dir,
            manifest,
            "revision",
            {
                "batch_id": batch["id"],
                "kind": "page-count-mismatch",
                "actual_pages": pages,
                "planned_pages": batch["planned_pages"],
                "allowed_min_pages": lower_bound,
                "allowed_max_pages": upper_bound,
                "action": action,
                "replan_required": replan_required,
                "previous_status": prior_status,
                "revision_filename": batch["output_filename"],
                "instruction": (
                    f"WPS实际{pages}页，明显低于计划{batch['planned_pages']}页；请先复核已确认目录和章节粒度，"
                    "停止新增无归属独立模块，再按深度优先扩展现有段落或挂靠四级标题后重新导出登记。"
                    if replan_required and action == "expand" else
                    f"WPS实际{pages}页，不在允许范围{lower_bound}-{upper_bound}页；请{('扩充' if action == 'expand' else '压缩')}内容后重新导出并登记。"
                ),
            },
        )
        validation["revision_required"] = True
        validation["revision_action"] = action
        validation["replan_required"] = replan_required
        atomic_write_json(path, validation)
        validation["manifest"] = updated
        validation["event"] = event
        return validation
    if all(item["status"] == "confirmed" for item in manifest["word_batches"]) and manifest["image_plan_workbook"]["status"] == "confirmed" and _final_inputs_ready(project_dir, manifest):
        manifest["status"] = "final_ready"
        _write_manifest(project_dir, manifest)
    return validation


def begin_active_batch(project_dir: Path) -> dict[str, Any]:
    manifest = load_manifest(project_dir)
    if manifest["status"] == "generating":
        active = _batch_by_id(manifest, manifest["active_batch_id"])
        if active["status"] == "generating":
            return manifest
    if manifest["status"] not in {"preparing", "awaiting_next_batch"}:
        raise ValueError("当前交付状态不能开始新的Word批次")
    batch_id = manifest.get("active_batch_id")
    if not isinstance(batch_id, str):
        raise ValueError("当前没有待生成的Word批次")
    batch = _batch_by_id(manifest, batch_id)
    if batch["status"] != "pending":
        raise ValueError("当前Word批次不是待生成状态")
    batch["status"] = "generating"
    manifest["status"] = "generating"
    return _write_manifest(project_dir, manifest)


def pause_active_batch(project_dir: Path) -> dict[str, Any]:
    """Return an unstarted active batch to the explicit '准备中' state."""
    manifest = load_manifest(project_dir)
    batch_id = manifest.get("active_batch_id")
    if manifest["status"] != "generating" or not isinstance(batch_id, str):
        return manifest
    batch = _batch_by_id(manifest, batch_id)
    if batch["status"] != "generating" or batch.get("source_sha256") or batch.get("export_sha256"):
        raise ValueError("当前批次已开始产出，不能直接暂停；请先在生产台完成或回退第四阶段")
    batch["status"] = "pending"
    manifest["status"] = "preparing"
    return _write_manifest(project_dir, manifest)


def register_batch_artifacts(project_dir: Path, batch_id: str) -> dict[str, Any]:
    """Record files generated by a host without generating them here."""
    manifest = load_manifest(project_dir)
    batch = _batch_by_id(manifest, batch_id)
    if batch["status"] not in {"generating", "regenerating", "export_pending"}:
        raise ValueError("只能为正在生成的Word批次登记文件")
    source_path = _safe_delivery_file(project_dir, batch["source_path"])
    export_path = _safe_delivery_file(project_dir, batch["export_path"])
    if not source_path.is_file() or not export_path.is_file():
        raise ValueError("需要先由AI生成结构化源稿和Word导出文件")
    batch["source_sha256"] = sha256_file(source_path)
    batch["export_sha256"] = sha256_file(export_path)
    source = read_json(source_path)
    validate_batch_source(source, manifest, batch)
    validate_source_against_confirmed_outline(project_dir, source, batch)
    validate_batch_image_alignment(project_dir, source, batch)
    _require_source_page_floor(source, batch, load_page_calibration(project_dir)["ratio"])
    batch["status"] = "ai_rechecking"
    manifest["status"] = "ai_rechecking"
    _start_ai_recheck(project_dir, manifest, batch)
    return _write_manifest(project_dir, manifest)


def register_image_plan_artifacts(project_dir: Path) -> dict[str, Any]:
    """Register the sole planning workbook after a local XLSX export.

    The workbook is a hand-off brief for another image-generation AI. It is
    deliberately not treated as evidence that any image has been generated.
    """
    manifest = load_manifest(project_dir)
    workbook = manifest["image_plan_workbook"]
    if workbook["status"] not in {"generating", "export_pending"}:
        raise ValueError("图片规划Excel当前不处于可登记状态")
    source_path = _safe_delivery_file(project_dir, workbook["source_path"])
    export_path = _safe_delivery_file(project_dir, workbook["export_path"])
    if not source_path.is_file() or not export_path.is_file():
        raise ValueError("需要先生成图片规划结构化源稿和Excel导出文件")
    validate_image_plan_source(read_json(source_path), manifest, project_dir)
    workbook["source_sha256"] = sha256_file(source_path)
    workbook["export_sha256"] = sha256_file(export_path)
    workbook["status"] = "ready_for_review"
    # Image-only edits do not own a Word batch. Restore the surrounding Word
    # workflow state before validating the manifest after deterministic export.
    if manifest["status"] == "export_pending":
        active_id = manifest.get("active_batch_id")
        active = _batch_by_id(manifest, active_id) if isinstance(active_id, str) else None
        if active and active["status"] == "pending":
            manifest["status"] = "awaiting_next_batch" if any(item["status"] == "confirmed" for item in manifest["word_batches"]) else "preparing"
        elif active and active["status"] == "generating":
            manifest["status"] = "generating"
        elif active and active["status"] == "ai_rechecking":
            manifest["status"] = "ai_rechecking"
        elif active and active["status"] == "ready_for_review":
            manifest["status"] = "awaiting_batch_review"
        elif active and active["status"] == "revision_pending":
            manifest["status"] = "revision_pending"
        elif active and active["status"] == "regenerating":
            manifest["status"] = "revising"
        elif active and active["status"] == "export_pending":
            manifest["status"] = "export_pending"
        elif all(item["status"] == "confirmed" for item in manifest["word_batches"]):
            manifest["status"] = "all_batches_confirmed"
    updated = _write_manifest(project_dir, manifest)
    if all(item["status"] == "confirmed" for item in updated["word_batches"]) and _final_inputs_ready(project_dir, updated):
        updated["status"] = "final_ready"
        return _write_manifest(project_dir, updated)
    return updated


def confirm_image_plan(project_dir: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Publish and lock the independently reviewed image-plan Excel."""
    manifest = load_manifest(project_dir)
    if manifest["status"] == "final_confirmed":
        raise ValueError("最终交付已确认；不能再次确认图片规划Excel")
    workbook = manifest["image_plan_workbook"]
    if workbook["status"] != "ready_for_review":
        raise ValueError("只有已导出并待审校的图片规划Excel可以确认")
    image_plan_payload(project_dir)
    published = publish_confirmed_file(
        project_dir,
        manifest,
        _safe_delivery_file(project_dir, workbook["export_path"]),
        workbook["filename"],
    )
    receipt = {
        "schema_version": SCHEMA_VERSION, "kind": "bid_delivery_image_plan_confirmation", "status": "confirmed",
        "project_id": manifest["project_id"], "stage4_confirmation_sha256": manifest["stage4_confirmation_sha256"],
        "filename": workbook["filename"], "source_sha256": workbook["source_sha256"], "export_sha256": workbook["export_sha256"],
        "delivery_output_path": published["path"], "delivery_output_sha256": published["sha256"], "confirmed_at": utc_now(),
    }
    receipt["confirmation_sha256"] = _confirmation_digest(receipt)
    atomic_write_json(_image_plan_confirmation_path(project_dir), receipt)
    workbook["status"] = "confirmed"
    if all(item["status"] == "confirmed" for item in manifest["word_batches"]) and _final_inputs_ready(project_dir, manifest):
        manifest["status"] = "final_ready"
    updated, event = _persist_event_and_manifest(project_dir, manifest, "image-plan-confirmed", {"confirmation_sha256": receipt["confirmation_sha256"], "delivery_output_path": published["path"]})
    return updated, event


def set_production_control(project_dir: Path, state: str, reason: str = "") -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Persist a pause/resume request without stopping the review service."""
    if state not in {"running", "paused"}:
        raise ValueError("生产状态只能是运行或暂停")
    if not isinstance(reason, str) or len(reason) > 500:
        raise ValueError("暂停说明必须是500字以内的文本")
    manifest = load_manifest(project_dir)
    if manifest["status"] == "final_confirmed":
        raise ValueError("最终交付已经确认，不能再更改生产状态")
    current = manifest.get("production_control", {"state": "running", "updated_at": manifest["updated_at"], "reason": ""})
    if current.get("state") == state:
        return manifest, None
    manifest["production_control"] = {"state": state, "updated_at": utc_now(), "reason": reason.strip()}
    event_type = "production-paused" if state == "paused" else "production-resumed"
    return _persist_event_and_manifest(project_dir, manifest, event_type, {"state": state, "reason": reason.strip()})


def request_revision(project_dir: Path, batch_id: str, reason: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Move one reviewed batch into a persisted revision-pending state.

    The natural-language request file/UI is intentionally deferred to the next
    development stage. This function establishes the durable state and event
    contract needed by a compatible AI host.
    """
    manifest = load_manifest(project_dir)
    batch = _batch_by_id(manifest, batch_id)
    if manifest["status"] != "awaiting_batch_review" or batch["status"] != "ready_for_review":
        raise ValueError("只有待审校的Word批次可以请求修改")
    _require_recorded_artifacts(project_dir, batch)
    _require_ai_recheck_passed(project_dir, manifest, batch)
    clean_reason = _require_nonempty_string(reason, "修改说明")
    batch["status"] = "revision_pending"
    manifest["status"] = "revision_pending"
    manifest["pending_request_count"] += 1
    return _persist_event_and_manifest(project_dir, manifest, "revision", {"batch_id": batch_id, "reason": clean_reason})


def begin_revision(project_dir: Path, batch_id: str) -> dict[str, Any]:
    manifest = load_manifest(project_dir)
    batch = _batch_by_id(manifest, batch_id)
    if manifest["status"] != "revision_pending" or batch["status"] != "revision_pending":
        raise ValueError("当前Word批次没有待处理的修改请求")
    # AI requests raised against an already delivered batch start a new
    # review-version filename.  A first-pass revision has no prior receipt and
    # keeps the original filename until it is delivered for the first time.
    if batch.get("review_confirmation_sha256"):
        _prepare_revision_filename(project_dir, batch)
    batch["status"] = "regenerating"
    manifest["status"] = "revising"
    manifest["pending_request_count"] -= 1
    return _write_manifest(project_dir, manifest)


def confirm_batch(project_dir: Path, batch_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    manifest = load_manifest(project_dir)
    batch = _batch_by_id(manifest, batch_id)
    if batch["status"] == "ai_rechecking":
        _require_ai_recheck_passed(project_dir, manifest, batch)
    if manifest["status"] != "awaiting_batch_review" or batch["status"] != "ready_for_review":
        raise ValueError("只有待审校的Word批次可以确认")
    _require_recorded_artifacts(project_dir, batch)
    _require_ai_recheck_passed(project_dir, manifest, batch)
    published = publish_confirmed_file(project_dir, manifest, _safe_delivery_file(project_dir, batch["export_path"]), batch["output_filename"])
    batch["status"] = "confirmed"
    receipt = {
        "schema_version": SCHEMA_VERSION, "kind": "bid_delivery_batch_confirmation", "status": "confirmed",
        "project_id": manifest["project_id"], "batch_id": batch_id, "batch_order": batch["order"],
        "stage4_confirmation_sha256": manifest["stage4_confirmation_sha256"],
        "source_sha256": batch["source_sha256"], "export_sha256": batch["export_sha256"],
        "delivery_output_path": published["path"], "delivery_output_sha256": published["sha256"],
        "confirmed_at": utc_now(),
    }
    receipt["confirmation_sha256"] = _confirmation_digest(receipt)
    atomic_write_json(_batch_confirmation_path(project_dir, batch), receipt)
    batch["review_confirmation_sha256"] = receipt["confirmation_sha256"]
    remaining = [item for item in manifest["word_batches"] if item["status"] != "confirmed"]
    if remaining:
        next_batch = remaining[0]
        manifest["active_batch_id"] = next_batch["id"]
        if next_batch["status"] == "ready_for_review":
            manifest["status"] = "awaiting_batch_review"
        elif next_batch["status"] == "ai_rechecking":
            manifest["status"] = "ai_rechecking"
        else:
            next_batch["status"] = "generating"
            manifest["status"] = "generating"
    else:
        manifest["active_batch_id"] = None
        manifest["status"] = "all_batches_confirmed"
    updated, event = _persist_event_and_manifest(project_dir, manifest, "batch-confirmed", {"batch_id": batch_id, "confirmation_sha256": receipt["confirmation_sha256"], "delivery_output_path": published["path"]})
    if updated["status"] == "all_batches_confirmed" and _final_inputs_ready(project_dir, updated):
        updated["status"] = "final_ready"
        updated = _write_manifest(project_dir, updated)
    return updated, event


def confirm_final_delivery(project_dir: Path, *, merge_word: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
    """Lock the exact N Word files plus the one planning Excel (and optional merged Word) as final output."""
    manifest = load_manifest(project_dir)
    if manifest["status"] not in {"all_batches_confirmed", "final_ready"}:
        raise ValueError("当前交付尚未完成全部批次确认，不能最终确认")
    if not _final_inputs_ready(project_dir, manifest):
        raise ValueError("最终交付条件未完成：请确认全部Word和图片规划Excel均已校验")
    if not isinstance(merge_word, bool):
        raise ValueError("merge_word 必须是布尔值")
    word_batches = [
        {"id": batch["id"], "source_sha256": batch["source_sha256"], "export_sha256": batch["export_sha256"], "batch_confirmation_sha256": batch["review_confirmation_sha256"]}
        for batch in manifest["word_batches"]
    ]
    workbook = manifest["image_plan_workbook"]
    image_receipt = _require_image_plan_confirmation(project_dir, manifest)
    merged_summary: dict[str, Any] | None = None
    if merge_word and manifest["word_batch_count"] > 1:
        try:
            from . import merge_word as merge_word_mod
        except ImportError:
            import merge_word as merge_word_mod
        merged_full = merge_word_mod.merge_batch_words(project_dir)
        merged_summary = {
            "filename": merged_full["filename"],
            "export_path": merged_full["export_path"],
            "export_sha256": merged_full["export_sha256"],
            "delivery_output_path": merged_full["delivery_output_path"],
            "delivery_output_sha256": merged_full["delivery_output_sha256"],
            "batch_count": merged_full["batch_count"],
            "chapter_count": merged_full["chapter_count"],
            "block_count": merged_full["block_count"],
            "merged_at": merged_full["merged_at"],
        }
    receipt: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION, "kind": "bid_delivery_final_confirmation", "status": "confirmed",
        "project_id": manifest["project_id"], "stage4_confirmation_sha256": manifest["stage4_confirmation_sha256"],
        "word_batches": word_batches,
        "image_plan_workbook": {"filename": workbook["filename"], "source_sha256": workbook["source_sha256"], "export_sha256": workbook["export_sha256"], "delivery_output_path": image_receipt["delivery_output_path"], "delivery_output_sha256": image_receipt["delivery_output_sha256"]},
        "confirmed_at": utc_now(),
    }
    if merged_summary is not None:
        receipt["merged_word"] = merged_summary
    receipt["confirmation_sha256"] = _confirmation_digest(receipt)
    atomic_write_json(_final_confirmation_path(project_dir), receipt)
    manifest["final_confirmation_sha256"] = receipt["confirmation_sha256"]
    manifest["active_batch_id"] = None
    manifest["status"] = "final_confirmed"
    event_payload: dict[str, Any] = {
        "confirmation_sha256": receipt["confirmation_sha256"],
        "word_batch_count": manifest["word_batch_count"],
        "image_plan_filename": workbook["filename"],
        "delivery_output_path": image_receipt["delivery_output_path"],
        "merge_word_requested": bool(merge_word),
    }
    if merged_summary is not None:
        event_payload["merged_word_filename"] = merged_summary["filename"]
        event_payload["merged_word_output_path"] = merged_summary["delivery_output_path"]
        event_payload["merged_word_sha256"] = merged_summary["delivery_output_sha256"]
    return _persist_event_and_manifest(project_dir, manifest, "final-confirmed", event_payload)


def list_events(project_dir: Path) -> list[dict[str, Any]]:
    root = event_dir(project_dir)
    if not root.exists():
        return []
    events: list[dict[str, Any]] = []
    for path in sorted(root.glob("event-*.json")):
        try:
            event = read_json(path)
        except FileNotFoundError:
            # A writer can roll back an event when committing its manifest fails.
            continue
        validate_event(event)
        events.append(event)
    return events


def wait_for_event(project_dir: Path, event_type: str, timeout: int, after_event_id: int = 0) -> Path | None:
    if event_type not in EVENT_TYPES | {"user-action"}:
        raise ValueError("不支持的等待事件")
    if isinstance(after_event_id, bool) or not isinstance(after_event_id, int) or after_event_id < 0:
        raise ValueError("等待事件序号无效")
    deadline = None if timeout == 0 else time.time() + timeout
    while deadline is None or time.time() < deadline:
        manifest = load_manifest(project_dir)
        for event in list_events(project_dir):
            if event["project_id"] != manifest["project_id"]:
                raise ValueError("交付事件项目与清单不一致")
            # A direct edit is fully handled by the local deterministic
            # exporter.  Only AI requests and real confirmation gates resume
            # the host conversation.
            matches = event["type"] == event_type if event_type != "user-action" else event["type"] in {"revision", "batch-confirmed", "image-plan-confirmed", "final-confirmed", "production-paused", "production-resumed"}
            if after_event_id < event["event_id"] <= manifest["last_event_id"] and matches:
                return event_dir(project_dir) / f"event-{event['event_id']:06d}.json"
        time.sleep(0.2)
    return None
