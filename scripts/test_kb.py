#!/usr/bin/env python3
"""kb.py 核心纯逻辑的最小测试集。

运行：python3 scripts/test_kb.py
锁住最容易悄悄改坏的部分：frontmatter 解析、检索打分、code-map 反查、lint 核心规则。
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import kb


class ParseFrontmatterTest(unittest.TestCase):
    def test_scalar_inline_list_and_block_list(self) -> None:
        text = "\n".join(
            [
                "---",
                "type: decision",
                'description: "带引号的描述"',
                "tags: [a, b]",
                "source_refs:",
                '  - "[raw](../raw/x.md)"',
                "---",
                "",
                "# 标题",
                "正文",
            ]
        )
        metadata, body = kb.parse_frontmatter(text)
        self.assertEqual(metadata["type"], "decision")
        self.assertEqual(metadata["description"], "带引号的描述")
        self.assertEqual(metadata["tags"], ["a", "b"])
        self.assertEqual(metadata["source_refs"], ["[raw](../raw/x.md)"])
        self.assertIn("# 标题", body)

    def test_no_frontmatter(self) -> None:
        metadata, body = kb.parse_frontmatter("# 没有 frontmatter")
        self.assertEqual(metadata, {})
        self.assertEqual(body, "# 没有 frontmatter")


class ScoreDocTest(unittest.TestCase):
    @staticmethod
    def doc(**overrides: object) -> dict[str, object]:
        base: dict[str, object] = {
            "title": "支付回调",
            "summary": "回调处理链路",
            "type": "model",
            "tags": [],
            "topic": "architecture",
            "confidence": "medium",
            "scope": "project",
            "text": "正文提到支付回调的链路",
            "kind": "article",
            "status": "active",
        }
        base.update(overrides)
        return base

    def test_title_hit_outweighs_text_hit(self) -> None:
        tokens = kb.tokenize("支付回调")
        title_hit = kb.score_doc(self.doc(), tokens)
        text_only = kb.score_doc(self.doc(title="别的", summary="别的", text="支付回调"), tokens)
        self.assertGreater(title_hit, text_only)

    def test_superseded_downweighted(self) -> None:
        tokens = kb.tokenize("支付回调")
        self.assertGreater(
            kb.score_doc(self.doc(), tokens),
            kb.score_doc(self.doc(status="superseded"), tokens),
        )

    def test_high_confidence_beats_low(self) -> None:
        tokens = kb.tokenize("支付回调")
        self.assertGreater(
            kb.score_doc(self.doc(confidence="high"), tokens),
            kb.score_doc(self.doc(confidence="low"), tokens),
        )

    def test_no_match_scores_zero(self) -> None:
        self.assertEqual(kb.score_doc(self.doc(), kb.tokenize("毫无瓜葛词")), 0)


class CodeMapTest(unittest.TestCase):
    def test_path_related(self) -> None:
        self.assertTrue(kb.path_related("src/pay", "src/pay/callback.py"))
        self.assertTrue(kb.path_related("src/pay/callback.py", "src/pay"))
        self.assertFalse(kb.path_related("src/payment", "src/pay"))

    def test_normalize_code_ref_target(self) -> None:
        self.assertEqual(kb.normalize_code_ref_target("[x](src/a.py#L3)"), "src/a.py")
        self.assertEqual(kb.normalize_code_ref_target("src/a.py:12"), "src/a.py")
        self.assertEqual(kb.normalize_code_ref_target("https://example.com/a.py"), "")

    def test_lookup_orders_active_before_superseded(self) -> None:
        def page(path: str, title: str, confidence: str, status: str) -> dict[str, object]:
            return {
                "kind": "article",
                "path": path,
                "title": title,
                "topic": "architecture",
                "confidence": confidence,
                "status": status,
                "summary": "",
                "code_refs": ["src/pay"],
            }

        docs = [page("a.md", "旧页", "high", "superseded"), page("b.md", "新页", "low", "active")]
        hits = kb.code_map_lookup(kb.build_code_map(docs), "src/pay/callback.py")
        self.assertEqual([hit["title"] for hit in hits], ["新页", "旧页"])
        self.assertEqual(hits[0]["matched_refs"], ["src/pay"])


class LintTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.paths = kb.paths_for(self.root)
        for key in ("raw", "wiki"):
            self.paths[key].mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def write_article(self, rel: str, frontmatter_lines: list[str], body: str) -> None:
        kb.write_text(self.paths["wiki"] / rel, "\n".join(["---", *frontmatter_lines, "---", "", body]))

    def lint_issues(self) -> str:
        kb.rebuild_index(self.paths, should_log=False)
        return "\n".join(kb.collect_lint_issues(self.paths))

    def test_healthy_kb_passes(self) -> None:
        (self.root / "src").mkdir()
        (self.root / "src" / "app.py").write_text("print()\n", encoding="utf-8")
        self.write_article(
            "architecture/app.md",
            [
                "type: model",
                "scope: project",
                "confidence: high",
                "status: active",
                'description: "应用结构"',
                f"updated: {kb.today()}",
                "source_refs:",
                '  - "代码 + 测试交叉验证"',
                "code_refs:",
                '  - "src/app.py"',
            ],
            "# 应用结构\n\n## 结论\n\n说明。",
        )
        self.assertEqual(self.lint_issues(), "")

    def test_reports_offtopic_missing_metadata_and_broken_link(self) -> None:
        self.write_article("随意主题/bad.md", ["type: model"], "# 坏页\n\n[断链](missing.md)")
        issues = self.lint_issues()
        self.assertIn("主题不在固定 taxonomy", issues)
        self.assertIn("metadata 缺少", issues)
        self.assertIn("断裂链接", issues)

    def test_archives_topic_exempt_from_taxonomy(self) -> None:
        self.write_article(
            "archives/answer.md",
            ["type: archive", 'description: "快照"', f"archived: {kb.today()}"],
            "# 答案\n\n内容。",
        )
        self.assertNotIn("主题不在固定 taxonomy", self.lint_issues())


if __name__ == "__main__":
    unittest.main()
