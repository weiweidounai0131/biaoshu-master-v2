"""Constants and low-level serialization helpers for bid_confirm_ui."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any


HOST = "127.0.0.1"
DEFAULT_PORT = 5380
LOCK_NAME = ".bid_confirm_ui.lock"
DATA_DIR_NAME = "bid_confirm_ui"
INTAKE_INPUT = "intake-recommendations.json"
INTAKE_RECEIPT = "intake-confirmation.json"
STAGE1_INPUT = "stage1-recommendations.json"
STAGE1_RECEIPT = "stage1-confirmation.json"
STAGE2_INPUT = "stage2-recommendations.json"
STAGE2_RECEIPT = "stage2-confirmation.json"
STAGE3_INPUT = "stage3-recommendations.json"
STAGE3_RECEIPT = "stage3-confirmation.json"
STAGE4_INPUT = "stage4-recommendations.json"
STAGE4_RECEIPT = "stage4-confirmation.json"
WORKFLOW_STATE = "workflow-state.json"
CALLBACK_LOG = "callback-events.jsonl"
AGENT_WAIT = "agent-wait.json"
PAGE_PRESENCE = "page-presence.json"
PAGE_HEARTBEAT_STALE_SECONDS = 120
PAGE_REOPEN_COOLDOWN_SECONDS = 180
PROCESS_MAX_AGE_SECONDS = 4 * 60 * 60
PROCESS_REGISTRY = ".bid_confirm_ui.processes.json"
PROCESS_CLEANUP_INTERVAL_SECONDS = 60
STAGE1_DRAFT = "stage1-edit-draft.json"
STAGE2_DRAFT = "stage2-edit-draft.json"
STAGE2_REBALANCE_REQUEST = "stage2-rebalance-request.json"
STAGE2_AI_ADJUST_REQUEST = "stage2-ai-adjust-request.json"
STAGE3_DRAFT = "stage3-edit-draft.json"
STAGE3_AI_ADJUST_REQUEST = "stage3-ai-adjust-request.json"
STAGE4_DRAFT = "stage4-edit-draft.json"
HISTORY_DIR = "history"
STATIC_DIR = Path(__file__).resolve().parent / "static"
IMAGE_TYPES = {"章首总览图", "流程图", "泳道图", "矩阵图", "时间轴", "生命周期图", "对比图", "其他"}
DELIVERY_DIR_NAME = "bid_delivery"
DELIVERY_HISTORY_DIR_NAME = "bid_delivery-history"
MATERIAL_POLICY = {
    "background": "需求书、招标文件、评分表、澄清文件和客户正式资料是本项目写作的权威底层依据。",
    "reference": "历史项目、成熟策略和公司经验仅作为可选参考；采用前必须核对与本项目背景的一致性，不得直接当作项目事实。",
}

VISUAL_DIRECTION_TEXT_KEYS: dict[str, tuple[str, ...]] = {
    "palette": ("palette", "primary_colors", "main_colors", "color_palette", "colour_palette", "color_scheme", "colour_scheme", "colors", "colour", "配色", "配色方案", "主色", "主辅色"),
    "style": ("style", "visual_style", "style_description", "风格", "视觉风格"),
    "background": ("background", "background_style", "background_description", "背景", "背景风格"),
    "density": ("density", "information_density", "info_density", "density_description", "信息密度", "信息密度说明"),
}
VISUAL_DIRECTION_AVOID_KEYS = ("avoid", "avoid_styles", "avoid_style", "negative_prompt", "avoid_visuals", "avoid_visual_features", "避免的风格", "应避免", "避免")

AI_ADJUST_REQUESTS = {
    "stage2": STAGE2_AI_ADJUST_REQUEST,
    "stage3": STAGE3_AI_ADJUST_REQUEST,
}

STAGE_WAIT_RULES = {
    "intake": "入口回执后读取资料并生成完整项目口径；不得跳过阶段1。",
    "stage1": "读取用户确认的必需二级标题与项目口径，逐项生成并校验标书框架；不得遗漏、改名或重排。",
    "stage2": "按已确认项目口径生成完整标书框架；收到整体调整请求时先处理请求，不得开始图片规划或正文生产。",
    "stage3": "按已确认标书框架生成完整图片规划；收到整体调整请求时先处理请求，不得开始正文生产。",
    "stage4": "仅在最终授权后初始化生产审校台；逐批确认并保持前台等待。",
}

SCRIPTS_ROOT = Path(__file__).resolve().parents[1]
if str(SCRIPTS_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT))


def canonical_json(data: Any) -> bytes:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sha256_data(data: Any) -> str:
    return hashlib.sha256(canonical_json(data)).hexdigest()


def visual_direction_text(visual_direction: dict[str, Any], field: str) -> str:
    """Read canonical and legacy field names without changing the source hash."""
    for key in VISUAL_DIRECTION_TEXT_KEYS[field]:
        value = visual_direction.get(key)
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            continue
        text = str(value).strip()
        if text:
            return text
    return ""


def visual_direction_avoid(visual_direction: dict[str, Any]) -> list[str]:
    for key in VISUAL_DIRECTION_AVOID_KEYS:
        value = visual_direction.get(key)
        if isinstance(value, list):
            result = [str(item).strip() for item in value if str(item).strip()]
            if result:
                return result
        elif isinstance(value, str) and value.strip():
            result = [item.strip() for item in value.replace("；", "\n").replace(";", "\n").replace("，", "\n").replace(",", "\n").splitlines() if item.strip()]
            if result:
                return result
    return []


def utc_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _timestamp_age(value: Any) -> int | None:
    try:
        timestamp = datetime.fromisoformat(str(value))
        return max(0, int((datetime.now().astimezone() - timestamp).total_seconds()))
    except (TypeError, ValueError):
        return None


def read_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} must contain a JSON object")
    return data


def atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    temp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(temp, path)
    except Exception:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def log_callback_event(data_dir: Path, event: str, stage: str, details: str = "") -> None:
    """Persist each confirmation handoff locally without exposing source files."""
    entry = {
        "timestamp": utc_now(),
        "event": event,
        "stage": stage,
        "details": details,
    }
    with (data_dir / CALLBACK_LOG).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def normalized_paths(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    result = []
    for item in value:
        path = str(item).strip()
        if path and path not in result:
            result.append(path)
    return result


def intake_materials(data: dict[str, Any] | None) -> dict[str, list[str]]:
    """Return separated material paths while keeping legacy intake readable."""
    source = data or {}
    if "background_paths" in source or "reference_paths" in source:
        return {
            "background_paths": normalized_paths(source.get("background_paths")),
            "reference_paths": normalized_paths(source.get("reference_paths")),
        }
    return {
        "background_paths": normalized_paths(source.get("source_paths")),
        "reference_paths": [],
    }


def validate_material_separation(materials: dict[str, list[str]]) -> None:
    overlap = sorted(set(materials["background_paths"]) & set(materials["reference_paths"]))
    if overlap:
        raise ValueError("同一路径不能同时归入背景资料和参考资料：" + overlap[0])


def normalize_tender_position(value: Any) -> str:
    position = str(value or "main").strip().lower()
    if position not in {"main", "companion"}:
        raise ValueError("标书定位必须选择主标或陪标")
    return position


def default_intake(project_dir: Path) -> dict[str, Any]:
    project_id = hashlib.sha256(str(project_dir).encode("utf-8")).hexdigest()[:20]
    return {
        "schema_version": 2,
        "stage": "intake",
        "project_id": project_id,
        "generated_at": utc_now(),
        "prefill_ready": False,
        "background": "",
        "background_paths": [],
        "reference_paths": [],
        "tender_position": "main",
    }


def generation_complete(source: dict[str, Any], *, strict: bool) -> bool:
    """Only expose new-workflow recommendations after an explicit final write.

    Legacy projects without the intake gate remain readable. New workflows
    must atomically change this marker from ``generating`` to ``complete``.
    """
    return source.get("generation_status") == "complete" or not strict


def ai_adjust_request_path(data_dir: Path, stage: str) -> Path | None:
    name = AI_ADJUST_REQUESTS.get(stage)
    return data_dir / name if name else None

__all__ = [
    "HOST",
    "DEFAULT_PORT",
    "LOCK_NAME",
    "DATA_DIR_NAME",
    "INTAKE_INPUT",
    "INTAKE_RECEIPT",
    "STAGE1_INPUT",
    "STAGE1_RECEIPT",
    "STAGE2_INPUT",
    "STAGE2_RECEIPT",
    "STAGE3_INPUT",
    "STAGE3_RECEIPT",
    "STAGE4_INPUT",
    "STAGE4_RECEIPT",
    "WORKFLOW_STATE",
    "CALLBACK_LOG",
    "AGENT_WAIT",
    "PAGE_PRESENCE",
    "PAGE_HEARTBEAT_STALE_SECONDS",
    "PAGE_REOPEN_COOLDOWN_SECONDS",
    "PROCESS_MAX_AGE_SECONDS",
    "PROCESS_REGISTRY",
    "PROCESS_CLEANUP_INTERVAL_SECONDS",
    "STAGE1_DRAFT",
    "STAGE2_DRAFT",
    "STAGE2_REBALANCE_REQUEST",
    "STAGE2_AI_ADJUST_REQUEST",
    "STAGE3_DRAFT",
    "STAGE3_AI_ADJUST_REQUEST",
    "STAGE4_DRAFT",
    "HISTORY_DIR",
    "STATIC_DIR",
    "IMAGE_TYPES",
    "DELIVERY_DIR_NAME",
    "DELIVERY_HISTORY_DIR_NAME",
    "MATERIAL_POLICY",
    "VISUAL_DIRECTION_TEXT_KEYS",
    "VISUAL_DIRECTION_AVOID_KEYS",
    "AI_ADJUST_REQUESTS",
    "STAGE_WAIT_RULES",
    "SCRIPTS_ROOT",
    "canonical_json",
    "sha256_data",
    "visual_direction_text",
    "visual_direction_avoid",
    "utc_now",
    "_timestamp_age",
    "read_json",
    "atomic_write_json",
    "log_callback_event",
    "normalized_paths",
    "intake_materials",
    "validate_material_separation",
    "normalize_tender_position",
    "default_intake",
    "generation_complete",
    "ai_adjust_request_path",
]
