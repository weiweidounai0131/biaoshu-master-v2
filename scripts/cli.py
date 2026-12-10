#!/usr/bin/env python3
"""Unified CLI dispatcher for biaoshu-master operational scripts.

All legacy standalone scripts remain directly executable for full backward
compatibility; this dispatcher simply provides one discoverable entrypoint.
"""

from __future__ import annotations

import runpy
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent

COMMANDS: dict[str, tuple[str, str]] = {
    "workspace": ("project_workspace.py", "解析、创建或管理项目工作区"),
    "intake": ("prepare_intake.py", "准备或恢复入口资料预填数据"),
    "guard": ("stage_runtime_guard.py", "运行阶段前守卫校验"),
    "confirm": ("bid_confirm_ui/server.py", "启动、等待或关闭本地确认台（Stage 1-4）"),
    "delivery": ("bid_delivery_ui/server.py", "初始化、启动、恢复、等待或关闭审校台"),
    "stage1-skeleton": ("build_stage1_recommendations.py", "生成 Stage 1 推荐骨架"),
    "stage2-from-docx": ("build_stage2_from_docx.py", "从已有 DOCX 提取 Stage 2 推荐骨架"),
    "stage3-skeleton": ("build_stage3_recommendations.py", "生成 Stage 3 图片规划骨架"),
    "stage4-recommend": ("build_stage4_recommendations.py", "生成 Stage 4 最终交付与批次推荐"),
    "export-word": ("bid_delivery_ui/export_word.py", "从结构化源稿导出并校验批次 Word"),
    "export-image-plan": ("bid_delivery_ui/export_image_plan.py", "导出单工作表图片规划 Excel"),
    "merge-word": ("bid_delivery_ui/merge_word.py", "确定性合并全部已确认批次为完整 Word"),
    "recheck-template": ("bid_delivery_ui/create_ai_recheck_template.py", "生成绑定哈希的 AI 复校报告模板"),
    "recheck": ("bid_delivery_ui/ai_recheck.py", "预检或正式登记 AI 复校报告"),
    "apply-ai-request": ("bid_delivery_ui/apply_ai_request.py", "应用审校台 AI 修改请求结果"),
    "page-check": ("bid_delivery_ui/record_wps_page_check.py", "登记 WPS 实测页数并校准"),
    "begin-revision": ("bid_delivery_ui/begin_revision.py", "开启批次审校修订版本"),
    "rules": ("rule_profiles.py", "管理 Stage 4 通用/领域/专属生成规则"),
    "audit": ("audit_bid_docx.py", "对成稿 DOCX 执行结构与格式终审检查"),
    "check-update": ("check_skill_update.py", "检查或更新 GitHub 技能版本"),
    "install-deps": ("install_dependencies.py", "安装 python-docx / openpyxl / xlrd 依赖"),
}


def print_usage() -> None:
    print("用法: python3 scripts/cli.py <子命令> [参数...]\n")
    print("可用子命令:")
    for name, (rel_script, desc) in COMMANDS.items():
        print(f"  {name:18s} {desc}  ({rel_script})")


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in {"-h", "--help", "help"}:
        print_usage()
        return 0
    command = args[0]
    entry = COMMANDS.get(command)
    if entry is None:
        sys.stderr.write(f"未知子命令: {command}\n")
        print_usage()
        return 2
    script_path = (SCRIPTS_DIR / entry[0]).resolve()
    if not script_path.is_file():
        sys.stderr.write(f"目标脚本不存在: {script_path}\n")
        return 1
    parent_dir = str(script_path.parent)
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    if parent_dir not in sys.path:
        sys.path.insert(0, parent_dir)
    old_argv = sys.argv
    try:
        sys.argv = [str(script_path), *args[1:]]
        runpy.run_path(str(script_path), run_name="__main__")
        return 0
    except SystemExit as exc:
        if exc.code is None:
            return 0
        return exc.code if isinstance(exc.code, int) else 1
    finally:
        sys.argv = old_argv


if __name__ == "__main__":
    raise SystemExit(main())
