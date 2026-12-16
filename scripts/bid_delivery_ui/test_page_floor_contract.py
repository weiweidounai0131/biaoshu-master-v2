"""Keep the page-floor and parallel-worker contracts in sync."""

from __future__ import annotations

import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


class PageFloorContractTest(unittest.TestCase):
    def test_primary_rules_require_page_floor_and_coordinator_recheck(self) -> None:
        for relative in (
            "SKILL.md",
            "references/stage4-writing-rules.md",
            "references/parallel-batch-production.md",
            "references/production-review.md",
        ):
            with self.subTest(path=relative):
                text = (ROOT / relative).read_text(encoding="utf-8")
                for term in (
                    "90%", "允许超标", "不设上限", "meets_page_floor: true",
                    "create_ai_recheck_template.py", "ai_recheck.py", "主协调者", "收齐",
                ):
                    self.assertIn(term, text)
                self.assertRegex(text, r"子代理[^\n。]*全程禁止[^\n。]*create_ai_recheck_template\.py")
                self.assertNotRegex(text, r"±\s*10\s*[%％]|正负\s*10\s*[%％]|110\s*[%％]|超标.{0,8}压缩|高于范围")

    def test_dispatch_prompt_passes_worker_preview_and_bans_early_export(self) -> None:
        text = (ROOT / "references/parallel-batch-production.md").read_text(encoding="utf-8")
        template = text.split("### 协调者派发子代理必带硬约束模板", 1)[1].split("```text", 1)[1].split("```", 1)[0]
        for term in (
            "严禁正式导出或交付",
            "export_word.py <project_dir> --batch <batch_id> --preview --source <worker_source.json>",
            "shortfall_pages", "thin_chapters", "meets_page_floor: true", "允许超标", "不设上限",
            "全程禁止运行 create_ai_recheck_template.py、ai_recheck.py",
            "禁止自行编写七项 AI 复校报告",
        ):
            with self.subTest(term=term):
                self.assertIn(term, template)


if __name__ == "__main__":
    unittest.main()
