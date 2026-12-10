"""Workflow state machine, receipt verification, archival, and foreground wait guards."""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from datetime import datetime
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


def set_agent_wait(
    data_dir: Path,
    stage: str,
    status: str,
    details: str = "",
    recommendation_sha256: str | None = None,
) -> None:
    """Expose the active AI handoff without giving the browser model access."""
    payload = {
        "schema_version": 1,
        "stage": stage,
        "status": status,
        "pid": os.getpid(),
        "execution_mode": "foreground_required",
        "background_forbidden": True,
        "wait_command": f"python3 scripts/bid_confirm_ui/server.py <project_dir> --wait-only --wait-stage {stage} --wait-timeout 0",
        "updated_at": utc_now(),
        "details": details,
        "recommendation_sha256": recommendation_sha256,
    }
    atomic_write_json(data_dir / AGENT_WAIT, payload)
    log_callback_event(data_dir, f"agent_wait_{status}", stage, details)


def archive_files(data_dir: Path, names: list[str], reason: str) -> list[str]:
    stamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S-%f")
    target = data_dir / HISTORY_DIR / f"{stamp}-{reason}"
    archived = []
    for name in names:
        source = data_dir / name
        if source.exists():
            target.mkdir(parents=True, exist_ok=True)
            destination = target / name
            os.replace(source, destination)
            archived.append(str(destination))
    return archived


def archive_delivery_workspace(project_dir: Path, reason: str) -> str | None:
    """Stop and invalidate a running delivery round without deleting its audit trail.

    The production page reads its workflow link on a short interval.  Moving
    the manifest out of the active location makes any waiting/generating host
    fail closed on its next protocol check.  Stop the detached delivery UI
    first so an upstream edit cannot leave the old production service running
    against the archived round.
    """
    source = project_dir / DELIVERY_DIR_NAME
    if not source.exists():
        return None
    stop_delivery_service(project_dir)
    stamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S-%f")
    target = project_dir / DELIVERY_HISTORY_DIR_NAME / f"{stamp}-{reason}"
    target.parent.mkdir(parents=True, exist_ok=True)
    os.replace(source, target)
    return str(target)


def delivery_status(project_dir: Path) -> dict[str, Any]:
    """Small, host-neutral handoff status used for same-tab Stage-4 switching."""
    data_dir = project_dir / DATA_DIR_NAME
    confirmed = stage4_confirmation_valid(data_dir)
    state = workflow_state(data_dir)
    result: dict[str, Any] = {
        "authorized": bool(confirmed),
        "delivery_ready": False,
        "delivery_url": None,
        "workflow": state,
    }
    if not confirmed:
        return result
    _source, _stage3_receipt, stage4_receipt = confirmed
    manifest_path = project_dir / DELIVERY_DIR_NAME / "manifest.json"
    if not manifest_path.exists():
        return result
    try:
        manifest = read_json(manifest_path)
        if manifest.get("stage4_confirmation_sha256") != stage4_receipt.get("confirmation_sha256"):
            return result
        result["delivery_ready"] = True
        lock = read_json(project_dir / DELIVERY_DIR_NAME / "lock.json")
        pid = int(lock.get("pid", 0))
        port = int(lock.get("port", 0))
        if process_alive(pid) and 1 <= port <= 65535:
            result["delivery_url"] = f"http://{HOST}:{port}"
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        pass
    return result


def workflow_state(data_dir: Path) -> dict[str, Any]:
    try:
        if stage4_confirmation_valid(data_dir):
            completed = ["intake", "stage1", "stage2", "stage3", "stage4"] if intake_receipt_valid(data_dir) else ["stage1", "stage2", "stage3", "stage4"]
            return {"active_stage": "stage4", "mode": "confirmed", "completed": completed}
    except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError):
        pass
    try:
        if recommendation_ready(data_dir, "stage4"):
            completed = ["intake", "stage1", "stage2", "stage3"] if intake_receipt_valid(data_dir) else ["stage1", "stage2", "stage3"]
            return {"active_stage": "stage4", "mode": "editing", "completed": completed}
    except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError):
        pass
    try:
        if stage3_confirmation_valid(data_dir):
            completed = ["intake", "stage1", "stage2", "stage3"] if intake_receipt_valid(data_dir) else ["stage1", "stage2", "stage3"]
            return {"active_stage": "stage3", "mode": "confirmed", "completed": completed}
    except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError):
        pass
    try:
        if recommendation_ready(data_dir, "stage3"):
            completed = ["intake", "stage1", "stage2"] if intake_receipt_valid(data_dir) else ["stage1", "stage2"]
            return {"active_stage": "stage3", "mode": "editing", "completed": completed}
    except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError):
        pass
    try:
        if stage2_confirmation_valid(data_dir):
            completed = ["intake", "stage1", "stage2"] if intake_receipt_valid(data_dir) else ["stage1", "stage2"]
            return {"active_stage": "stage2", "mode": "confirmed", "completed": completed}
    except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError):
        pass
    path = data_dir / WORKFLOW_STATE
    if path.exists():
        try:
            stored = read_json(path)
            active = stored.get("active_stage")
            mode = stored.get("mode")
            if active == "intake" and mode == "awaiting_analysis" and not intake_receipt_valid(data_dir):
                raise ValueError("stale intake workflow state")
            if active == "stage1" and mode == "editing" and not recommendation_ready(data_dir, "stage1"):
                raise ValueError("stale stage1 workflow state")
            if active == "stage1" and mode == "awaiting_stage2" and not stage1_confirmation_valid(data_dir):
                raise ValueError("stale stage1 confirmation state")
            if active == "stage1" and mode == "awaiting_stage2" and recommendation_ready(data_dir, "stage2"):
                raise ValueError("stage2 is ready; advance from stale stage1 waiting state")
            if active == "stage2" and mode == "editing":
                rebalance = stage2_rebalance_status(data_dir)
                adjustment = stage_ai_adjust_status(data_dir, "stage2")
                if rebalance.get("status") == "waiting" or adjustment.get("status") == "waiting":
                    return stored
            if active == "stage2" and not recommendation_ready(data_dir, "stage2"):
                raise ValueError("stale stage2 workflow state")
            if active == "stage2" and mode == "confirmed" and not stage2_confirmation_valid(data_dir):
                raise ValueError("stale stage2 confirmation state")
            if active == "stage2" and mode == "confirmed" and recommendation_ready(data_dir, "stage3"):
                raise ValueError("stage3 is ready; advance from stale stage2 waiting state")
            if active == "stage3" and mode == "editing" and stage_ai_adjust_status(data_dir, "stage3").get("status") == "waiting":
                return stored
            if active == "stage3" and not recommendation_ready(data_dir, "stage3"):
                raise ValueError("stale stage3 workflow state")
            if active == "stage3" and mode == "confirmed" and not stage3_confirmation_valid(data_dir):
                raise ValueError("stale stage3 confirmation state")
            if active == "stage3" and mode == "confirmed" and recommendation_ready(data_dir, "stage4"):
                raise ValueError("stage4 is ready; advance from stale stage3 waiting state")
            if active == "stage4" and not recommendation_ready(data_dir, "stage4"):
                raise ValueError("stale stage4 workflow state")
            if active == "stage4" and mode == "confirmed" and not stage4_confirmation_valid(data_dir):
                raise ValueError("stale stage4 confirmation state")
            return stored
        except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError):
            pass
    try:
        if recommendation_ready(data_dir, "stage2"):
            completed = ["intake", "stage1"] if intake_receipt_valid(data_dir) else ["stage1"]
            return {"active_stage": "stage2", "mode": "editing", "completed": completed}
    except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError):
        pass
    if stage1_confirmation_valid(data_dir):
        completed = ["intake", "stage1"] if intake_receipt_valid(data_dir) else ["stage1"]
        return {"active_stage": "stage1", "mode": "awaiting_stage2", "completed": completed}
    try:
        if recommendation_ready(data_dir, "stage1"):
            completed = ["intake"] if intake_receipt_valid(data_dir) else []
            return {"active_stage": "stage1", "mode": "editing", "completed": completed}
    except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError):
        pass
    if intake_receipt_valid(data_dir):
        return {"active_stage": "intake", "mode": "awaiting_analysis", "completed": ["intake"]}
    return {"active_stage": "intake", "mode": "editing", "completed": []}


def write_workflow_state(data_dir: Path, active_stage: str, mode: str, completed: list[str]) -> None:
    atomic_write_json(data_dir / WORKFLOW_STATE, {
        "schema_version": 1,
        "active_stage": active_stage,
        "mode": mode,
        "completed": completed,
        "updated_at": utc_now(),
    })
    log_callback_event(data_dir, "workflow_state_updated", active_stage, f"mode={mode}; completed={','.join(completed)}")


def intake_receipt_valid(data_dir: Path) -> tuple[dict[str, Any], dict[str, Any]] | None:
    source_path = data_dir / INTAKE_INPUT
    receipt_path = data_dir / INTAKE_RECEIPT
    if not source_path.exists() or not receipt_path.exists():
        return None
    source = read_json(source_path)
    receipt = read_json(receipt_path)
    validate_intake(source)
    if receipt.get("status") != "confirmed" or receipt.get("source_sha256") != sha256_data(source):
        return None
    if source.get("run_id") is not None and source.get("run_id") != receipt.get("run_id"):
        return None
    if not isinstance(receipt.get("background"), str):
        return None
    if receipt.get("schema_version") == 2 and (
        not isinstance(receipt.get("background_paths"), list)
        or not isinstance(receipt.get("reference_paths"), list)
    ):
        return None
    validate_material_separation(intake_materials(receipt))
    return source, receipt


def intake_gate_present(data_dir: Path) -> bool:
    """New-style runs must fail closed when their receipt is stale or invalid."""
    return (data_dir / INTAKE_INPUT).exists() or (data_dir / INTAKE_RECEIPT).exists()


def validate_stage1_binding(data_dir: Path, stage1: dict[str, Any]) -> None:
    """Bind newly generated Stage 1 content to the one-time intake receipt.

    Legacy projects created before the intake gate remain readable when they do
    not have an intake receipt.
    """
    bound = intake_receipt_valid(data_dir)
    if not bound:
        if intake_gate_present(data_dir):
            raise ValueError("入口确认回执无效或已过期，请重新开始项目流程")
        return
    _, intake_receipt = bound
    if stage1.get("project_id") != intake_receipt.get("project_id"):
        raise ValueError("stage1 project does not match intake confirmation")
    if stage1.get("intake_confirmation_sha256") != intake_receipt.get("confirmation_sha256"):
        raise ValueError("stage1 recommendation is stale because intake changed")
    if stage1.get("run_id") is not None and stage1.get("run_id") != intake_receipt.get("run_id"):
        raise ValueError("stage1 recommendation belongs to another intake run")
    expected_position = normalize_tender_position(intake_receipt.get("tender_position"))
    if normalize_tender_position(stage1.get("tender_position")) != expected_position:
        raise ValueError("stage1 tender position does not match intake confirmation")


def recommendation_ready(data_dir: Path, stage: str) -> tuple[dict[str, Any], str]:
    # Do not enter legacy compatibility mode merely because a new receipt is invalid.
    strict = intake_gate_present(data_dir)
    if stage == "intake":
        source = read_json(data_dir / INTAKE_INPUT)
        validate_intake_prefill_ready(source)
    elif stage == "stage1":
        source = read_json(data_dir / STAGE1_INPUT)
        validate_stage1(source)
        validate_stage1_binding(data_dir, source)
        project = source.get("project", {})
        if strict:
            if not str(project.get("project_name", "")).strip() or project.get("project_name") == "待AI分析后填写":
                raise ValueError("项目口径仍是生成骨架")
            if not str(project.get("summary", "")).strip():
                raise ValueError("项目口径尚未完整生成")
    elif stage == "stage2":
        stage1_bound = stage1_confirmation_valid(data_dir)
        if not stage1_bound:
            raise ValueError("项目口径确认回执已失效")
        _, stage1_receipt = stage1_bound
        source = read_json(data_dir / STAGE2_INPUT)
        validate_stage2(source, stage1_receipt)
        validate_outline(
            source.get("chapters"),
            int(source.get("target_pages", 0)),
            source.get("coverage"),
            tender_position_from_stage1_receipt(stage1_receipt),
        )
    elif stage == "stage3":
        bound = stage3_recommendation_valid(data_dir)
        if not bound:
            raise ValueError("图片规划尚未完整生成")
        source = bound[0]
    elif stage == "stage4":
        bound = stage4_recommendation_valid(data_dir)
        if not bound:
            raise ValueError("最终交付方案尚未完整生成")
        source = bound[0]
    else:
        raise ValueError(f"unsupported recommendation stage: {stage}")
    if not generation_complete(source, strict=strict and stage != "intake"):
        raise ValueError(f"{stage} recommendation generation is not complete")
    return source, sha256_data(source)


def is_recommendation_ready(data_dir: Path, stage: str) -> bool:
    try:
        recommendation_ready(data_dir, stage)
        return True
    except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError):
        return False


def maybe_advance_to_stage1(data_dir: Path) -> dict[str, Any]:
    state = workflow_state(data_dir)
    if state.get("active_stage") != "intake" or state.get("mode") != "awaiting_analysis":
        return state
    bound = intake_receipt_valid(data_dir)
    if not bound:
        return state
    try:
        recommendation_ready(data_dir, "stage1")
    except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError):
        return state
    write_workflow_state(data_dir, "stage1", "editing", ["intake"])
    return workflow_state(data_dir)


def stage2_rebalance_status(data_dir: Path) -> dict[str, Any]:
    """Report the one active chapter-page rebalance without treating old data as done."""
    path = data_dir / STAGE2_REBALANCE_REQUEST
    if not path.exists():
        return {"active": False}
    request = read_json(path)
    request_id = str(request.get("request_id", "")).strip()
    source_path = data_dir / STAGE2_INPUT
    source_hash = None
    ready = False
    if source_path.exists():
        try:
            source = read_json(source_path)
            source_hash = sha256_data(source)
            stage1_bound = stage1_confirmation_valid(data_dir)
            if stage1_bound:
                validate_stage2(source, stage1_bound[1])
                ready = (
                    source.get("generation_status") == "complete"
                    and source.get("rebalance_request_id") == request_id
                    and source_hash != request.get("source_sha256")
                )
        except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError):
            ready = False
    return {
        "active": True,
        "request_id": request_id,
        "status": "ready" if ready else "waiting",
        "source_sha256": source_hash,
        "requested_at": request.get("requested_at"),
        "chapter_pages": request.get("chapter_pages", []),
    }


def pending_stage2_rebalance(data_dir: Path, waiting_source_hash: str) -> dict[str, Any] | None:
    """Return a current rebalance request bound to this stage2 wait."""
    path = data_dir / STAGE2_REBALANCE_REQUEST
    if not path.exists():
        return None
    try:
        request = read_json(path)
        if (
            request.get("schema_version") != 1
            or request.get("stage") != "stage2-rebalance"
            or request.get("status") != "pending"
            or request.get("source_sha256") != waiting_source_hash
            or not str(request.get("request_id", "")).strip()
        ):
            return None
        bound = stage1_confirmation_valid(data_dir)
        if not bound or request.get("stage1_confirmation_sha256") != bound[1].get("confirmation_sha256"):
            return None
        source = read_json(data_dir / STAGE2_INPUT)
        if source.get("generation_status") != "generating":
            return None
        if source.get("rebalance_request_id") != request.get("request_id"):
            return None
        return request
    except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError):
        return None


def pending_stage_ai_adjust(data_dir: Path, stage: str, waiting_source_hash: str) -> dict[str, Any] | None:
    """Return an overall-adjustment request bound to the current stage wait."""
    path = ai_adjust_request_path(data_dir, stage)
    if path is None or not path.exists():
        return None
    try:
        request = read_json(path)
        if (
            request.get("schema_version") != 1
            or request.get("stage") != f"{stage}-ai-adjust"
            or request.get("status") != "pending"
            or request.get("source_sha256") != waiting_source_hash
            or not str(request.get("request_id", "")).strip()
        ):
            return None
        if stage == "stage2":
            bound = stage1_confirmation_valid(data_dir)
            binding_key = "stage1_confirmation_sha256"
        else:
            bound = stage2_confirmation_valid(data_dir)
            binding_key = "stage2_confirmation_sha256"
        if not bound or request.get(binding_key) != bound[1].get("confirmation_sha256"):
            return None
        source = read_json(data_dir / (STAGE2_INPUT if stage == "stage2" else STAGE3_INPUT))
        if source.get("generation_status") != "generating":
            return None
        if source.get("ai_adjust_request_id") != request.get("request_id"):
            return None
        return request
    except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError):
        return None


def stage_ai_adjust_status(data_dir: Path, stage: str) -> dict[str, Any]:
    path = ai_adjust_request_path(data_dir, stage)
    if path is None or not path.exists():
        return {"active": False}
    request = read_json(path)
    request_id = str(request.get("request_id", "")).strip()
    source_path = data_dir / (STAGE2_INPUT if stage == "stage2" else STAGE3_INPUT)
    source_hash = None
    ready = False
    if source_path.exists():
        try:
            source = read_json(source_path)
            source_hash = sha256_data(source)
            bound = stage1_confirmation_valid(data_dir) if stage == "stage2" else stage2_confirmation_valid(data_dir)
            if bound:
                if stage == "stage2":
                    validate_stage2(source, bound[1])
                else:
                    validate_stage3(source, bound[1])
                ready = (
                    source.get("generation_status") == "complete"
                    and source.get("ai_adjust_request_id") == request_id
                    and source_hash != request.get("source_sha256")
                )
        except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError):
            ready = False
    request_status = request.get("status")
    status = "ready" if ready else request_status if request_status in {"failed", "superseded"} else "waiting"
    return {
        "active": True,
        "request_id": request_id,
        "status": status,
        "source_sha256": source_hash,
        "requested_at": request.get("requested_at"),
    }


def confirmation_digest_valid(receipt: dict[str, Any]) -> bool:
    digest = receipt.get("confirmation_sha256")
    if not isinstance(digest, str) or not digest:
        return False
    content = dict(receipt)
    content.pop("confirmation_sha256", None)
    return digest == sha256_data(content)


def stage1_confirmation_valid(data_dir: Path) -> tuple[dict[str, Any], dict[str, Any]] | None:
    source_path = data_dir / STAGE1_INPUT
    receipt_path = data_dir / STAGE1_RECEIPT
    if not source_path.exists() or not receipt_path.exists():
        return None
    source = read_json(source_path)
    receipt = read_json(receipt_path)
    validate_stage1(source)
    validate_stage1_binding(data_dir, source)
    if receipt.get("schema_version") != 1 or receipt.get("stage") != "stage1" or receipt.get("status") != "confirmed":
        return None
    if receipt.get("project_id") != source.get("project_id"):
        return None
    if source.get("run_id") is not None and receipt.get("run_id") != source.get("run_id"):
        return None
    if receipt.get("source_sha256") != sha256_data(source) or not confirmation_digest_valid(receipt):
        return None
    return source, receipt


def stage2_confirmation_valid(data_dir: Path) -> tuple[dict[str, Any], dict[str, Any]] | None:
    source_path = data_dir / STAGE2_INPUT
    receipt_path = data_dir / STAGE2_RECEIPT
    stage1_bound = stage1_confirmation_valid(data_dir)
    if not source_path.exists() or not receipt_path.exists() or not stage1_bound:
        return None
    _, stage1_receipt = stage1_bound
    source = read_json(source_path)
    receipt = read_json(receipt_path)
    validate_stage2(source, stage1_receipt)
    if receipt.get("schema_version") != 1 or receipt.get("stage") != "stage2" or receipt.get("status") != "confirmed":
        return None
    if receipt.get("project_id") != source.get("project_id"):
        return None
    if receipt.get("stage1_confirmation_sha256") != stage1_receipt.get("confirmation_sha256"):
        return None
    if receipt.get("source_sha256") != sha256_data(source) or not confirmation_digest_valid(receipt):
        return None
    data = receipt.get("data")
    if not isinstance(data, dict):
        return None
    try:
        target_pages = int(source.get("target_pages", 0))
    except (TypeError, ValueError):
        return None
    validate_outline(
        data.get("chapters"),
        target_pages,
        data.get("coverage"),
        tender_position_from_stage1_receipt(stage1_receipt),
    )
    return source, receipt


def stage3_recommendation_valid(data_dir: Path) -> tuple[dict[str, Any], dict[str, Any]] | None:
    source_path = data_dir / STAGE3_INPUT
    stage2_bound = stage2_confirmation_valid(data_dir)
    if not source_path.exists() or not stage2_bound:
        return None
    _, stage2_receipt = stage2_bound
    source = read_json(source_path)
    validate_stage3(source, stage2_receipt)
    return source, stage2_receipt


def stage3_confirmation_valid(data_dir: Path) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]] | None:
    bound = stage3_recommendation_valid(data_dir)
    receipt_path = data_dir / STAGE3_RECEIPT
    if not bound or not receipt_path.exists():
        return None
    source, stage2_receipt = bound
    receipt = read_json(receipt_path)
    if receipt.get("schema_version") != 1 or receipt.get("stage") != "stage3" or receipt.get("status") != "confirmed":
        return None
    if receipt.get("project_id") != source.get("project_id"):
        return None
    if receipt.get("stage2_confirmation_sha256") != stage2_receipt.get("confirmation_sha256"):
        return None
    if receipt.get("source_sha256") != sha256_data(source) or not confirmation_digest_valid(receipt):
        return None
    data = receipt.get("data")
    if not isinstance(data, dict):
        return None
    validate_image_plan(data, stage2_receipt)
    return source, stage2_receipt, receipt


def confirmed_stage2_chapters(data_dir: Path) -> list[dict[str, Any]]:
    bound = stage2_confirmation_valid(data_dir)
    if not bound:
        raise ValueError("标书框架确认回执已失效")
    chapters = bound[1].get("data", {}).get("chapters")
    if not isinstance(chapters, list) or not chapters:
        raise ValueError("已确认的标书框架缺少一级章节")
    return chapters


def stage4_recommendation_valid(data_dir: Path) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]] | None:
    source_path = data_dir / STAGE4_INPUT
    stage3_bound = stage3_confirmation_valid(data_dir)
    if not source_path.exists() or not stage3_bound:
        return None
    _, _, stage3_receipt = stage3_bound
    chapters = confirmed_stage2_chapters(data_dir)
    source = read_json(source_path)
    validate_stage4(source, stage3_receipt, chapters)
    return source, stage3_receipt, chapters


def stage4_confirmation_valid(data_dir: Path) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]] | None:
    bound = stage4_recommendation_valid(data_dir)
    receipt_path = data_dir / STAGE4_RECEIPT
    if not bound or not receipt_path.exists():
        return None
    source, stage3_receipt, chapters = bound
    receipt = read_json(receipt_path)
    if receipt.get("schema_version") != 1 or receipt.get("stage") != "stage4" or receipt.get("status") != "confirmed":
        return None
    if receipt.get("project_id") != source.get("project_id"):
        return None
    if receipt.get("stage3_confirmation_sha256") != stage3_receipt.get("confirmation_sha256"):
        return None
    if receipt.get("source_sha256") != sha256_data(source) or not confirmation_digest_valid(receipt):
        return None
    try:
        validate_delivery_plan(
            receipt.get("data"), chapters,
            len(stage3_receipt.get("data", {}).get("images", [])),
            stage3_receipt.get("data", {}).get("images", []),
            (source.get("production_capabilities") or {}).get("subagents"),
        )
        capabilities = (source.get("production_capabilities") or {}).get("subagents", {})
        if capabilities.get("subagents_available") is True and receipt.get("data", {}).get("word_batch_count", 1) > 1 and "subagent_execution" not in receipt.get("data", {}):
            raise ValueError("多批生产必须保存用户对子代理安排方式的选择")
    except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError):
        return None
    return source, stage3_receipt, receipt


def callback_handoff(state: dict[str, Any]) -> tuple[str, str] | None:
    return {
        ("intake", "awaiting_analysis"): ("第一阶段项目口径", "stage1"),
        ("stage1", "awaiting_stage2"): ("第二阶段标书框架", "stage2"),
        ("stage2", "confirmed"): ("第三阶段图片规划", "stage3"),
        ("stage3", "confirmed"): ("第四阶段交付方案", "stage4"),
    }.get((state.get("active_stage"), state.get("mode")))


def handoff_wait_failed(active_wait: dict[str, Any] | None, target_stage: str | None) -> bool:
    if not active_wait or active_wait.get("stage") != target_stage:
        return False
    return bool(
        active_wait.get("status") in {"timed_out", "interrupted", "superseded"}
        or (active_wait.get("status") == "waiting" and not active_wait.get("process_alive"))
    )


def callback_status(data_dir: Path) -> dict[str, Any]:
    """Report an observable local handoff state for pages waiting on the agent."""
    state = workflow_state(data_dir)
    handoff = callback_handoff(state)
    waiting_for = handoff[0] if handoff else None
    target_stage = handoff[1] if handoff else None
    seconds = 0
    state_path = data_dir / WORKFLOW_STATE
    if waiting_for and state_path.exists():
        try:
            updated_at = datetime.fromisoformat(str(read_json(state_path).get("updated_at", "")))
            seconds = max(0, int((datetime.now().astimezone() - updated_at).total_seconds()))
        except (OSError, ValueError, TypeError):
            seconds = 0
    active_wait = None
    wait_path = data_dir / AGENT_WAIT
    if wait_path.exists():
        try:
            candidate = read_json(wait_path)
            candidate["process_alive"] = process_alive(int(candidate.get("pid", 0)))
            active_wait = candidate
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            active_wait = None
    wait_targets_handoff = bool(active_wait and active_wait.get("stage") == target_stage)
    handoff_failed = handoff_wait_failed(active_wait, target_stage)
    return {
        "ok": True,
        "workflow": state,
        "waiting_for": waiting_for,
        "target_stage": target_stage,
        "waiting_seconds": seconds,
        # Long generation is not a timeout. Only an explicit failure belonging
        # to the target stage is allowed to surface as a handoff error.
        "generation_delayed": bool(waiting_for and seconds >= 90 and not handoff_failed),
        "handoff_failed": handoff_failed,
        "timed_out": bool(
            wait_targets_handoff and active_wait.get("status") == "timed_out"
        ),
        "log_file": str(data_dir / CALLBACK_LOG),
        "agent_wait": active_wait,
    }


def wait_prerequisite_valid(data_dir: Path, stage: str) -> bool:
    """Return whether the confirmation immediately before ``stage`` still binds.

    A user may reopen an earlier stage while an agent is blocked waiting for a
    later receipt.  Once that upstream receipt is archived, the old wait must
    end instead of timing out against a receipt that can no longer exist.
    """
    if stage == "stage2":
        return bool(stage1_confirmation_valid(data_dir))
    if stage == "stage3":
        return bool(stage2_confirmation_valid(data_dir))
    if stage == "stage4":
        return bool(stage3_confirmation_valid(data_dir))
    return True


def stage_runtime_guard(project_dir: Path, stage: str) -> str:
    """Validate a ready stage and print the minimal non-negotiable runtime rule."""
    data_dir = project_dir / DATA_DIR_NAME
    if stage not in STAGE_WAIT_RULES:
        raise ValueError(f"unsupported confirmation stage: {stage}")
    if not wait_prerequisite_valid(data_dir, stage):
        raise ValueError("前序确认无效，不能进入当前阶段等待")
    _source, ready_hash = recommendation_ready(data_dir, stage)
    wait_command = (
        f"python3 scripts/bid_confirm_ui/server.py <project_dir> "
        f"--wait-only --wait-stage {stage} --wait-timeout 0"
    )
    print(
        f"[stage-guard:{stage}] {STAGE_WAIT_RULES[stage]} "
        f"必须以前台阻塞方式执行：{wait_command}；"
        "禁止工具参数 run_in_background=true、background=true、异步/分离任务或结束对话。",
        flush=True,
    )
    return ready_hash


def wait_for_stage(project_dir: Path, stage: str, timeout: int) -> int:
    data_dir = project_dir / DATA_DIR_NAME
    paths = {
        "intake": (data_dir / INTAKE_INPUT, data_dir / INTAKE_RECEIPT),
        "stage1": (data_dir / STAGE1_INPUT, data_dir / STAGE1_RECEIPT),
        "stage2": (data_dir / STAGE2_INPUT, data_dir / STAGE2_RECEIPT),
        "stage3": (data_dir / STAGE3_INPUT, data_dir / STAGE3_RECEIPT),
        "stage4": (data_dir / STAGE4_INPUT, data_dir / STAGE4_RECEIPT),
    }
    if stage not in paths:
        raise ValueError(f"unsupported confirmation stage: {stage}")
    source_path, receipt_path = paths[stage]
    if not wait_prerequisite_valid(data_dir, stage):
        current = workflow_state(data_dir)
        details = (
            "检测到前序阶段已重新开启，已撤销旧等待；"
            f"请从{current.get('active_stage', '当前阶段')}"
            f"（{current.get('mode', 'unknown')}）恢复"
        )
        set_agent_wait(data_dir, stage, "superseded", details)
        print(details, file=sys.stderr)
        return 5
    ready_hash = stage_runtime_guard(project_dir, stage)
    ensure_confirmation_page(project_dir, stage)
    set_agent_wait(
        data_dir,
        stage,
        "waiting",
        "推荐内容已完整生成，当前调用技能的AI正在等待本阶段用户确认回执",
        ready_hash,
    )
    try:
        deadline = None if timeout == 0 else time.time() + timeout
        while deadline is None or time.time() < deadline:
            try:
                if not wait_prerequisite_valid(data_dir, stage):
                    current = workflow_state(data_dir)
                    details = (
                        "检测到前序阶段已重新开启，已撤销旧等待；"
                        f"请从{current.get('active_stage', '当前阶段')}"
                        f"（{current.get('mode', 'unknown')}）恢复"
                    )
                    set_agent_wait(data_dir, stage, "superseded", details)
                    print(details, file=sys.stderr)
                    return 5
                if stage == "stage2":
                    rebalance = pending_stage2_rebalance(data_dir, ready_hash)
                    if rebalance:
                        details = (
                            "检测到阶段2章节页数重新调整请求；请读取 "
                            f"{STAGE2_REBALANCE_REQUEST}，重生成 stage2-recommendations.json，"
                            "然后重新执行阶段2前台等待。"
                        )
                        set_agent_wait(data_dir, stage, "rebalance_requested", details, ready_hash)
                        print(details, file=sys.stderr)
                        print(str(data_dir / STAGE2_REBALANCE_REQUEST))
                        return 6
                if stage in {"stage2", "stage3"}:
                    adjustment = pending_stage_ai_adjust(data_dir, stage, ready_hash)
                    if adjustment:
                        label = "阶段2标书框架" if stage == "stage2" else "阶段3图片规划"
                        details = (
                            f"检测到{label}整体调整请求；请读取 "
                            f"{AI_ADJUST_REQUESTS[stage]}，结合其中的current_data和instruction重生成当前阶段推荐，"
                            "完成后更新请求状态并重新执行当前阶段前台等待。"
                        )
                        set_agent_wait(data_dir, stage, "ai_adjust_requested", details, ready_hash)
                        print(details, file=sys.stderr)
                        print(str(data_dir / AI_ADJUST_REQUESTS[stage]))
                        return 7
                _, current_hash = recommendation_ready(data_dir, stage)
                if current_hash != ready_hash:
                    details = "等待期间推荐内容发生变化，旧等待已撤销；请完成新版本后重新进入等待"
                    set_agent_wait(data_dir, stage, "superseded", details, current_hash)
                    print(details, file=sys.stderr)
                    return 5
                if stage == "stage2":
                    valid = bool(stage2_confirmation_valid(data_dir))
                elif stage == "stage3":
                    valid = bool(stage3_confirmation_valid(data_dir))
                elif stage == "stage4":
                    valid = bool(stage4_confirmation_valid(data_dir))
                else:
                    source = read_json(source_path)
                    receipt = read_json(receipt_path) if receipt_path.exists() else {}
                    valid = receipt.get("status") == "confirmed" and receipt.get("source_sha256") == sha256_data(source)
                    if stage == "stage1":
                        validate_stage1_binding(data_dir, source)
                if valid:
                    set_agent_wait(data_dir, stage, "received", "检测到有效用户确认回执，当前调用技能的AI可继续下一步", ready_hash)
                    print(str(receipt_path))
                    return 0
            except (OSError, ValueError, json.JSONDecodeError, KeyError, TypeError):
                pass
            time.sleep(0.5)
        set_agent_wait(data_dir, stage, "timed_out", f"等待{timeout}秒未收到有效用户确认回执", ready_hash)
        print(f"Timed out waiting for {stage} confirmation; the page remains available", file=sys.stderr)
        return 4
    except KeyboardInterrupt:
        set_agent_wait(data_dir, stage, "interrupted", "等待被执行宿主中断")
        raise

__all__ = [
    "SCRIPTS_ROOT",
    "set_agent_wait",
    "archive_files",
    "archive_delivery_workspace",
    "delivery_status",
    "workflow_state",
    "write_workflow_state",
    "intake_receipt_valid",
    "intake_gate_present",
    "validate_stage1_binding",
    "recommendation_ready",
    "is_recommendation_ready",
    "maybe_advance_to_stage1",
    "stage2_rebalance_status",
    "pending_stage2_rebalance",
    "pending_stage_ai_adjust",
    "stage_ai_adjust_status",
    "confirmation_digest_valid",
    "stage1_confirmation_valid",
    "stage2_confirmation_valid",
    "stage3_recommendation_valid",
    "stage3_confirmation_valid",
    "confirmed_stage2_chapters",
    "stage4_recommendation_valid",
    "stage4_confirmation_valid",
    "callback_handoff",
    "handoff_wait_failed",
    "callback_status",
    "wait_prerequisite_valid",
    "stage_runtime_guard",
    "wait_for_stage",
]
