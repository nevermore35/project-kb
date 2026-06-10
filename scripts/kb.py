#!/usr/bin/env python3
"""项目知识库命令行工具。

脚本只依赖 Python 标准库，便于在普通项目工作区直接运行。
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import datetime as dt
import html.parser
import json
import os
import re
import subprocess
import sys
import textwrap
import unicodedata
import urllib.request
from pathlib import Path


SKILL_ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_DIR = SKILL_ROOT / "assets" / "templates"
# 生成类文件不当作知识文章；下划线前缀（如 _scope 等元文件）一律忽略，见 iter_articles。
ARTICLE_IGNORE = {"index.md", "log.md", "catalog.md"}
KNOWLEDGE_TYPES = {"model", "decision", "guideline", "pitfall", "process"}
CONFIDENCE_VALUES = {"low", "medium", "high"}
STATUS_VALUES = {"active", "stale", "superseded", "deprecated"}
REQUIRED_METADATA = ("type", "scope", "confidence", "description", "updated", "source_refs")
# 归档页（问答快照）统一落在该主题下；它在固定 taxonomy 之外，lint 对其豁免。
ARCHIVE_TOPIC = "archives"
# brief 项目地图的最大列出页数，防止 overview/architecture 长大后 brief 头部无限膨胀。
BRIEF_MAP_LIMIT = 10

# 固定 taxonomy：顶层主题钉死，文章（叶子）仍按概念自由命名。
# 第一性原理：目录只表达"知识讲什么内容领域"，"知识是什么形态"交给 frontmatter 的 type 字段
# （model/decision/guideline/pitfall/process），两个维度分离，避免目录与 type 撞车。
# 每个主题的边界（什么进/什么不进）详见 skill 的 assets/reference.md，那是单一事实源。
# 任何初始化路径都收敛到同一棵骨架；--git-history 的产物落在 architecture。
TAXONOMY_NAMES = ("overview", "architecture", "domain", "integrations", "practices")
# architecture 是认知地图的回码骨架，文章应带 code_refs，方便从知识一跳回代码。
CODE_HEAVY_TOPICS = {"architecture"}
ROOT_AGENTS_START = "<!-- project-kb:start -->"
ROOT_AGENTS_END = "<!-- project-kb:end -->"
CLAUDE_AGENT_FILES = ("CLAUDE.md", "claude.md")
GIT_NOISE_SUBJECT_RE = re.compile(
    r"\b(merge|format|formatter|lint|prettier|black|gofmt|typo|lockfile|bump|deps?|dependency|"
    r"version|snapshot|whitespace|readme|comment)\b",
    re.IGNORECASE,
)
GIT_MIGRATION_RE = re.compile(
    r"\b(migrat|upgrade|refactor|rewrite|replace|rename|split|extract|modular|"
    r"vue\s*2|vue\s*3|react|webpack|vite|database|schema|auth|permission|policy|"
    r"monolith|microservice|typescript|java|spring|rails|django)\b",
    re.IGNORECASE,
)
GIT_BUGFIX_RE = re.compile(r"\b(fix|bug|hotfix|rollback|revert|crash|race|deadlock|timeout|idempot|并发|幂等|回滚)\b", re.IGNORECASE)
GIT_GENERATED_PATH_RE = re.compile(
    r"(^|/)(node_modules|vendor|dist|build|target|coverage|generated|gen|\.idea|\.vscode|\.next|\.nuxt|"
    r"Pods|DerivedData)(/|$)|"
    r"(^|/)(package-lock\.json|yarn\.lock|pnpm-lock\.yaml|composer\.lock|Cargo\.lock|Gemfile\.lock)$"
)


def today() -> str:
    return dt.date.today().isoformat()


def slugify(value: str, fallback: str = "未命名") -> str:
    value = unicodedata.normalize("NFKC", value.strip().lower())
    parts: list[str] = []
    last_was_sep = False
    for char in value:
        if char.isalnum():
            parts.append(char)
            last_was_sep = False
        elif parts and not last_was_sep:
            parts.append("-")
            last_was_sep = True
    value = "".join(parts)
    value = re.sub(r"-+", "-", value).strip("-")
    return value[:80].strip("-") or fallback


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content.rstrip() + "\n", encoding="utf-8")


def load_template(name: str) -> str:
    template_path = TEMPLATE_DIR / name
    if not template_path.exists():
        raise SystemExit(
            f"模板缺失: {template_path}。"
            f"{SKILL_ROOT} 中的项目知识库 skill 似乎不完整。"
        )
    return read_text(template_path)


def render_template(name: str, values: dict[str, str]) -> str:
    content = load_template(name)
    for key, value in values.items():
        content = content.replace("{{" + key + "}}", value)
    return content


def yaml_quote(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def yaml_list(items: list[str]) -> str:
    if not items:
        return " []"
    return "\n" + "\n".join(f"  - {yaml_quote(item)}" for item in items)


def clean_yaml_scalar(value: str) -> str:
    value = value.strip()
    if not value:
        return ""
    if value in {"[]", "null", "None"}:
        return ""
    if (value.startswith('"') and value.endswith('"')) or (value.startswith("'") and value.endswith("'")):
        value = value[1:-1]
    return value


def parse_inline_list(value: str) -> list[str]:
    value = value.strip()
    if not value or value == "[]":
        return []
    if value.startswith("[") and value.endswith("]"):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, list):
                return [str(item) for item in parsed if str(item).strip()]
        except json.JSONDecodeError:
            value = value[1:-1]
    return [clean_yaml_scalar(part) for part in value.split(",") if clean_yaml_scalar(part)]


def parse_frontmatter(text: str) -> tuple[dict[str, str | list[str]], str]:
    match = re.match(r"^---\s*\n([\s\S]*?)\n---\s*\n?", text)
    if not match:
        return {}, text

    metadata: dict[str, str | list[str]] = {}
    current_key: str | None = None
    for line in match.group(1).splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.startswith("  - ") and current_key:
            current = metadata.setdefault(current_key, [])
            if not isinstance(current, list):
                current = []
                metadata[current_key] = current
            current.append(clean_yaml_scalar(line[4:]))
            continue
        if ":" not in line or line.startswith(" "):
            continue
        key, value = line.split(":", 1)
        current_key = key.strip()
        value = value.strip()
        if value == "":
            metadata[current_key] = []
        elif current_key in {"tags", "source_refs", "code_refs", "related_code"}:
            metadata[current_key] = parse_inline_list(value)
        else:
            metadata[current_key] = clean_yaml_scalar(value)
    return metadata, text[match.end() :]


def metadata_text(metadata: dict[str, str | list[str]], key: str, default: str = "") -> str:
    value = metadata.get(key)
    if isinstance(value, list):
        return ", ".join(value) or default
    return str(value).strip() if value else default


def metadata_list(metadata: dict[str, str | list[str]], key: str) -> list[str]:
    value = metadata.get(key)
    if isinstance(value, list):
        return [item for item in value if str(item).strip()]
    if isinstance(value, str):
        return parse_inline_list(value)
    return []


def table_cell(value: object) -> str:
    return str(value or "").replace("\n", " ").replace("|", "\\|").strip()


def write_if_missing(path: Path, content: str) -> bool:
    if path.exists():
        return False
    write_text(path, content)
    return True


def root_agents_block(content: str) -> str:
    return f"{ROOT_AGENTS_START}\n{content.strip()}\n{ROOT_AGENTS_END}\n"


def upsert_root_agents(path: Path, content: str) -> str:
    block = root_agents_block(content)
    if not path.exists():
        write_text(path, block)
        return "created"

    text = read_text(path)
    managed_re = re.compile(
        rf"{re.escape(ROOT_AGENTS_START)}[\s\S]*?{re.escape(ROOT_AGENTS_END)}",
        re.MULTILINE,
    )
    if managed_re.search(text):
        updated = managed_re.sub(block.rstrip(), text)
        if updated != text:
            write_text(path, updated)
            return "updated"
        return "unchanged"

    legacy_re = re.compile(
        r"(?:^|\n)#{1,2}\s+Project Knowledge\s*\n"
        r"本项目使用智能体维护型知识库[\s\S]*?"
        r"- 编译后的知识保存在 `wiki/`，只沉淀 AI 难以从代码中稳定发现的信息。\s*",
        re.MULTILINE,
    )
    if legacy_re.search(text):
        updated = legacy_re.sub("\n" + block.rstrip() + "\n", text).strip() + "\n"
        write_text(path, updated)
        return "updated"

    separator = "\n\n" if text.strip() else ""
    write_text(path, text.rstrip() + separator + block)
    return "appended"


def file_identity(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
        return stat.st_dev, stat.st_ino
    except OSError:
        return None


def existing_claude_files(root: Path, root_agents: Path) -> list[Path]:
    files: list[Path] = []
    seen: set[tuple[int, int]] = set()
    root_agents_identity = file_identity(root_agents)
    for filename in CLAUDE_AGENT_FILES:
        candidate = root / filename
        if not candidate.exists():
            continue
        identity = file_identity(candidate)
        if not identity:
            continue
        if root_agents_identity and identity == root_agents_identity:
            continue
        if identity in seen:
            continue
        seen.add(identity)
        files.append(candidate)
    return files


def agents_status_message(filename: str, status: str) -> str:
    if status == "created":
        return f"- {filename}: 已创建知识库入口"
    if status == "appended":
        return f"- {filename}: 已自动追加项目知识库入口"
    if status == "updated":
        return f"- {filename}: 已更新项目知识库托管块"
    return f"- {filename}: 项目知识库入口已存在，无需更新"


def append_log(paths: dict[str, Path], action: str, title: str, lines: list[str] | None = None) -> None:
    log_path = paths["wiki"] / "log.md"
    if not log_path.exists():
        write_text(log_path, "# Wiki 日志\n")
    entry = [f"## [{today()}] {action} | {title}"]
    entry.extend(lines or [])
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write("\n" + "\n".join(entry).rstrip() + "\n")


def parse_config(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    data: dict[str, str] = {}
    for line in read_text(path).splitlines():
        if not line.strip() or line.lstrip().startswith("#") or ":" not in line:
            continue
        key, value = line.split(":", 1)
        data[key.strip()] = value.strip().strip("\"'")
    return data


def paths_for(root: Path) -> dict[str, Path]:
    """固定 .kb 布局：知识库全部产物归拢到项目根的 .kb/ 下，不污染项目根目录。
    config 的 raw_path/wiki_path 仍可覆盖具体位置（兜底，正常不需要动）。
    """
    root = root.resolve()
    config_path = root / ".kb" / "kb.config.yml"
    config = parse_config(config_path)
    raw = root / config.get("raw_path", ".kb/raw")
    wiki = root / config.get("wiki_path", ".kb/wiki")
    return {
        "root": root,
        "base": root / ".kb",
        "config": config_path,
        "raw": raw,
        "wiki": wiki,
    }


def relative(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def ensure_initialized(paths: dict[str, Path]) -> None:
    if not paths["wiki"].exists() or not paths["raw"].exists():
        raise SystemExit("项目知识库尚未初始化。请先运行 kb.py setup。")


def canonical_topics(paths: dict[str, Path]) -> list[str]:
    """固定 taxonomy 主题名，叠加 config 里 extra_topics 声明的项目级扩展。"""
    config = parse_config(paths["config"])
    names = list(TAXONOMY_NAMES)
    extra = parse_inline_list(config.get("extra_topics", "")) if config.get("extra_topics") else []
    for item in extra:
        slug = slugify(item)
        if slug and slug not in names:
            names.append(slug)
    return names


def normalize_path_key(value: str) -> str:
    return value.strip().replace("\\", "/").strip("/")


def path_related(a: str, b: str) -> bool:
    """两个路径是否同一条线：相等，或一个是另一个的祖先目录。"""
    a = normalize_path_key(a)
    b = normalize_path_key(b)
    if not a or not b:
        return False
    if a == b:
        return True
    return a.startswith(b + "/") or b.startswith(a + "/")


def run_git(root: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", root.as_posix(), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def is_git_repo(root: Path) -> bool:
    result = run_git(root, ["rev-parse", "--is-inside-work-tree"])
    return result.returncode == 0 and result.stdout.strip() == "true"


def is_generated_or_vendor_path(path: str) -> bool:
    return bool(GIT_GENERATED_PATH_RE.search(path.replace("\\", "/")))


def top_dir_for(path: str) -> str:
    parts = [part for part in path.replace("\\", "/").split("/") if part]
    if not parts:
        return "(root)"
    if parts[0] in {"src", "app", "apps", "packages", "services", "modules", "lib"} and len(parts) > 1:
        return "/".join(parts[:2])
    return parts[0]


def load_git_commits(root: Path, limit: int, since: str | None = None) -> list[dict[str, object]]:
    git_args = [
        "log",
        f"--max-count={max(1, limit)}",
        "--date=short",
        "--name-only",
        "--pretty=format:%H%x09%ad%x09%an%x09%s",
    ]
    if since:
        git_args.insert(1, f"--since={since}")
    result = run_git(root, git_args)
    if result.returncode != 0:
        raise SystemExit(result.stderr.strip() or "读取 git log 失败。")

    commits: list[dict[str, object]] = []
    current: dict[str, object] | None = None
    for line in result.stdout.splitlines():
        if "\t" in line:
            parts = line.split("\t", 3)
            if len(parts) == 4 and re.match(r"^[0-9a-f]{7,40}$", parts[0]):
                if current:
                    commits.append(current)
                current = {
                    "hash": parts[0],
                    "date": parts[1],
                    "author": parts[2],
                    "subject": parts[3].strip(),
                    "files": [],
                }
                continue
        if current is not None and line.strip():
            files = current.setdefault("files", [])
            if isinstance(files, list):
                files.append(line.strip())
    if current:
        commits.append(current)
    return commits


def git_commit_short(commit: dict[str, object]) -> str:
    return str(commit.get("hash", ""))[:8]


def meaningful_git_files(commit: dict[str, object]) -> list[str]:
    files = [str(item) for item in commit.get("files", []) if str(item).strip()]
    return [path for path in files if not is_generated_or_vendor_path(path)]


def existing_code_refs(root: Path, candidates: list[str], limit: int = 10) -> list[str]:
    refs: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        normalized = candidate.strip().replace("\\", "/").strip("/")
        if not normalized or normalized in seen:
            continue
        target = root / normalized
        if target.exists():
            refs.append(normalized + ("/" if target.is_dir() and not normalized.endswith("/") else ""))
            seen.add(normalized)
        if len(refs) >= limit:
            break
    return refs


def analyze_git_commits(root: Path, commits: list[dict[str, object]]) -> dict[str, object]:
    file_churn: Counter[str] = Counter()
    dir_churn: Counter[str] = Counter()
    bugfix_file_churn: Counter[str] = Counter()
    bugfix_dir_churn: Counter[str] = Counter()
    year_commit_count: Counter[str] = Counter()
    year_dirs: dict[str, Counter[str]] = defaultdict(Counter)
    year_events: dict[str, list[dict[str, object]]] = defaultdict(list)
    migration_commits: list[dict[str, object]] = []
    candidate_code_refs: list[str] = []

    for commit in commits:
        files = meaningful_git_files(commit)
        if not files:
            continue
        subject = str(commit.get("subject", ""))
        year = str(commit.get("date", "未知"))[:4] or "未知"
        is_noise = bool(GIT_NOISE_SUBJECT_RE.search(subject))
        is_migration = bool(GIT_MIGRATION_RE.search(subject))
        is_bugfix = bool(GIT_BUGFIX_RE.search(subject))
        touches_many_files = len(files) >= 12

        year_commit_count[year] += 1
        for path in files:
            file_churn[path] += 1
            directory = top_dir_for(path)
            dir_churn[directory] += 1
            year_dirs[year][directory] += 1
            if is_bugfix:
                bugfix_file_churn[path] += 1
                bugfix_dir_churn[directory] += 1

        if not is_noise and (is_migration or is_bugfix or touches_many_files):
            event = {
                "date": commit.get("date", ""),
                "hash": git_commit_short(commit),
                "subject": subject,
                "files": files[:5],
                "file_count": len(files),
            }
            if len(year_events[year]) < 12:
                year_events[year].append(event)
            if is_migration and len(migration_commits) < 40:
                migration_commits.append(event)

    top_files = file_churn.most_common(30)
    top_dirs = dir_churn.most_common(20)
    bugfix_files = bugfix_file_churn.most_common(20)
    bugfix_dirs = bugfix_dir_churn.most_common(12)
    candidate_code_refs.extend(path for path, _count in top_files)
    candidate_code_refs.extend(path for path, _count in bugfix_files)
    candidate_code_refs.extend(path for path, _count in top_dirs)
    code_refs = existing_code_refs(root, candidate_code_refs)

    return {
        "commit_count": len(commits),
        "top_files": top_files,
        "top_dirs": top_dirs,
        "bugfix_files": bugfix_files,
        "bugfix_dirs": bugfix_dirs,
        "year_commit_count": year_commit_count,
        "year_dirs": year_dirs,
        "year_events": year_events,
        "migration_commits": migration_commits,
        "code_refs": code_refs,
    }


def md_table(rows: list[list[object]], headers: list[str]) -> str:
    if not rows:
        return "_暂无候选项。_"
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(table_cell(item) for item in row) + " |")
    return "\n".join(lines)


def render_generated_article(
    *,
    title: str,
    kind: str,
    scope: str,
    confidence: str,
    tags: list[str],
    description: str,
    source_refs: list[str],
    code_refs: list[str],
    sources: str,
    raw_links: str,
    overview: str,
    body: str,
    risks: str,
    see_also: str = "",
) -> str:
    return "\n".join(
        [
            "---",
            f"type: {kind}",
            f"scope: {scope}",
            f"confidence: {confidence}",
            "status: active",
            f"verified_at: {today()}",
            "superseded_by:",
            f"tags:{yaml_list(tags)}",
            f"description: {yaml_quote(description)}",
            f"updated: {today()}",
            f"source_refs:{yaml_list(source_refs)}",
            f"code_refs:{yaml_list(code_refs)}",
            "---",
            "",
            f"# {title}",
            "",
            f"> 来源：{sources}",
            f"> 原始材料：{raw_links}",
            f"> 更新：{today()}",
            f"> 置信度：{confidence}",
            "",
            "## 结论",
            "",
            overview.strip(),
            "",
            "## 适用边界",
            "",
            "本页由 git 历史自动提炼，只能说明“提交历史呈现出的现象”，不能替代团队决策背景或代码审阅结论。",
            "",
            "## 导航与做法",
            "",
            body.strip(),
            "",
            "## 风险与反例",
            "",
            risks.strip(),
            "",
            "## 验证记录",
            "",
            f"- {today()}：由 git log 生成候选知识，置信度为 `{confidence}`。",
            "",
            "## 相关",
            "",
            see_also.strip(),
        ]
    )


def build_git_raw_doc(commits: list[dict[str, object]], limit: int, since: str | None) -> str:
    rows = []
    for commit in commits:
        files = meaningful_git_files(commit)
        rows.append(
            [
                commit.get("date", ""),
                git_commit_short(commit),
                commit.get("author", ""),
                commit.get("subject", ""),
                len(files),
                ", ".join(files[:4]),
            ]
        )
    content = "\n".join(
        [
            f"扫描范围：最近 {limit} 条提交" + (f"，自 {since} 以来" if since else ""),
            "",
            "这份 raw 资料由 `git log` 生成，用作项目考古的证据源。它不是知识库全文，wiki 页面只提炼时间线、热点和迁移候选。",
            "",
            md_table(rows, ["日期", "提交", "作者", "主题", "文件数", "代表文件"]),
        ]
    )
    return render_template(
        "raw-template.md",
        {
            "TITLE": "Git 历史扫描",
            "SOURCE": "git log",
            "COLLECTED": today(),
            "PUBLISHED": "由本地仓库生成",
            "CONTENT": content,
        },
    )


def source_ref_for(raw_path: Path, article_path: Path) -> str:
    raw_link = os.path.relpath(raw_path, article_path.parent).replace(os.sep, "/")
    return f"[{raw_path.name}]({raw_link})"


def source_refs_for(raw_paths: list[Path], article_path: Path) -> list[str]:
    return [source_ref_for(path, article_path) for path in raw_paths]


def write_candidate(path: Path, content: str, force: bool) -> str:
    existed = path.exists()
    if existed and not force:
        return "skipped"
    write_text(path, content)
    return "updated" if existed else "created"


def git_timeline_article(paths: dict[str, Path], raw_paths: list[Path], analysis: dict[str, object]) -> tuple[Path, str]:
    article_path = paths["wiki"] / "architecture" / "project-timeline.md"
    year_commit_count: Counter[str] = analysis["year_commit_count"]  # type: ignore[assignment]
    year_dirs: dict[str, Counter[str]] = analysis["year_dirs"]  # type: ignore[assignment]
    year_events: dict[str, list[dict[str, object]]] = analysis["year_events"]  # type: ignore[assignment]
    sections: list[str] = []
    for year in sorted(year_commit_count):
        top_dirs = ", ".join(f"{name}({count})" for name, count in year_dirs[year].most_common(5)) or "无"
        sections.append(f"### {year}\n")
        sections.append(f"- 扫描窗口内提交数：{year_commit_count[year]}")
        sections.append(f"- 高频目录：{top_dirs}")
        events = year_events.get(year, [])
        if events:
            sections.append("- 候选大事件：")
            for event in events[:8]:
                files = ", ".join(str(item) for item in event.get("files", [])[:3])
                sections.append(
                    f"  - {event.get('date')} `{event.get('hash')}` {event.get('subject')} "
                    f"(涉及 {event.get('file_count')} 个文件；代表文件：{files or '无'})"
                )
        else:
            sections.append("- 候选大事件：暂无明显迁移、修复热点或大范围改动信号。")
        sections.append("")

    body = "\n".join(sections).strip() or "暂无可提炼时间线。"
    source_refs = source_refs_for(raw_paths, article_path)
    content = render_generated_article(
        title="项目演化时间线",
        kind="process",
        scope="project",
        confidence="medium",
        tags=["git-history", "timeline"],
        description="从 git log 提炼的项目演化候选时间线。",
        source_refs=source_refs,
        code_refs=list(analysis.get("code_refs", []))[:8],
        sources="git log",
        raw_links="；".join(source_refs),
        overview="从提交历史看，项目演化可以先按年份和高频目录建立粗粒度地图；这些结论仍需结合代码、release note 或团队记忆校准。",
        body=body,
        risks="- commit message 可能不完整或只描述实现动作。\n- 大规模格式化、搬迁或依赖升级可能放大某些目录的 churn。\n- 缺少团队背景时，不推断“为什么这么决策”。",
        see_also="- [代码热点](code-hotspots.md)\n- [迁移候选](migration-candidates.md)",
    )
    return article_path, content


def git_hotspots_article(paths: dict[str, Path], raw_paths: list[Path], analysis: dict[str, object]) -> tuple[Path, str]:
    article_path = paths["wiki"] / "architecture" / "code-hotspots.md"
    top_files = analysis["top_files"]  # type: ignore[assignment]
    top_dirs = analysis["top_dirs"]  # type: ignore[assignment]
    bugfix_files = analysis["bugfix_files"]  # type: ignore[assignment]
    bugfix_dirs = analysis["bugfix_dirs"]  # type: ignore[assignment]
    body = "\n\n".join(
        [
            "### 高频文件\n\n" + md_table([[path, count] for path, count in top_files[:15]], ["文件", "变更次数"]),
            "### 高频目录\n\n" + md_table([[path, count] for path, count in top_dirs[:12]], ["目录", "变更次数"]),
            "### bugfix 相关热点\n\n"
            + md_table([[path, count] for path, count in bugfix_files[:12]], ["文件", "疑似 bugfix 次数"]),
            "### bugfix 相关目录\n\n"
            + md_table([[path, count] for path, count in bugfix_dirs[:8]], ["目录", "疑似 bugfix 次数"]),
            "### 使用建议\n\n- 改动高频文件前，优先查对应 wiki、测试和调用链。\n- 若热点文件长期没有测试，应把它标成重构或补测优先级候选。\n- bugfix 热点只说明历史上容易出问题，不等同于当前一定有缺陷。",
        ]
    )
    source_refs = source_refs_for(raw_paths, article_path)
    content = render_generated_article(
        title="代码热点与维护风险",
        kind="pitfall",
        scope="project",
        confidence="medium",
        tags=["git-history", "hotspots", "maintenance"],
        description="从 git churn 和 bugfix 提交主题提炼的维护热点候选。",
        source_refs=source_refs,
        code_refs=list(analysis.get("code_refs", []))[:10],
        sources="git log",
        raw_links="；".join(source_refs),
        overview="扫描窗口内高频变动和疑似 bugfix 集中的路径，是后续读代码、补测试和重构评估时应优先看的风险地图。",
        body=body,
        risks="- 高频变更可能来自功能活跃，而不是设计问题。\n- 文件已被删除或迁移时，历史热点只保留考古价值。\n- 只依据提交主题识别 bugfix，存在漏判和误判。",
        see_also="- [项目演化时间线](project-timeline.md)",
    )
    return article_path, content


def git_migrations_article(paths: dict[str, Path], raw_paths: list[Path], analysis: dict[str, object]) -> tuple[Path, str]:
    article_path = paths["wiki"] / "architecture" / "migration-candidates.md"
    migration_commits = analysis["migration_commits"]  # type: ignore[assignment]
    rows = [
        [
            event.get("date", ""),
            event.get("hash", ""),
            event.get("subject", ""),
            event.get("file_count", ""),
            ", ".join(str(item) for item in event.get("files", [])[:4]),
        ]
        for event in migration_commits[:25]
    ]
    body = "\n\n".join(
        [
            "### 候选迁移/重构提交\n\n"
            + md_table(rows, ["日期", "提交", "主题", "文件数", "代表文件"]),
            "### 审阅方式\n\n- 先看这些提交前后的目录结构和入口 API。\n- 再查 release/tag、PR 或团队文档，确认迁移动机。\n- 只能确认发生过什么，不要仅凭提交主题断言决策原因。",
        ]
    )
    source_refs = source_refs_for(raw_paths, article_path)
    content = render_generated_article(
        title="重大迁移候选",
        kind="decision",
        scope="project",
        confidence="low",
        tags=["git-history", "migration"],
        description="从提交主题和大范围变更中识别的迁移、替换、重构候选。",
        source_refs=source_refs,
        code_refs=list(analysis.get("code_refs", []))[:8],
        sources="git log",
        raw_links="；".join(source_refs),
        overview="这些条目是项目考古线索，适合继续追 PR、tag、release note 和代码结构，不直接作为最终架构决策记录。",
        body=body,
        risks="- 提交主题关键词只能提供弱信号。\n- 大范围改动可能是格式化或搬迁，不一定是架构迁移。\n- 需要人工补充动机、影响面和最终状态后，才能提升置信度。",
        see_also="- [项目演化时间线](project-timeline.md)\n- [代码热点](code-hotspots.md)",
    )
    return article_path, content


def git_candidate_paths(paths: dict[str, Path]) -> list[Path]:
    return [
        paths["wiki"] / "architecture" / "project-timeline.md",
        paths["wiki"] / "architecture" / "code-hotspots.md",
        paths["wiki"] / "architecture" / "migration-candidates.md",
    ]


def run_git_scan(paths: dict[str, Path], limit: int, since: str | None = None, force: bool = False) -> int:
    ensure_initialized(paths)
    root = paths["root"]
    if not is_git_repo(root):
        print("- Git 历史: 未检测到 git 仓库，跳过初始化数据提炼")
        return 0
    candidate_paths = git_candidate_paths(paths)
    if not force and all(path.exists() for path in candidate_paths):
        print("- Git 历史: 候选知识页已存在，跳过；需要重生成请加 --force")
        return 0

    commits = load_git_commits(root, limit=limit, since=since)
    if not commits:
        print("- Git 历史: 没有可扫描的提交")
        return 0

    raw_path = unique_path(paths["raw"] / "git-history" / f"{today()}-git-log-scan.md")
    write_text(raw_path, build_git_raw_doc(commits, limit=limit, since=since))
    analysis = analyze_git_commits(root, commits)
    raw_paths = sorted((paths["raw"] / "git-history").glob("*git-log-scan*.md"))
    candidates = [
        git_timeline_article(paths, raw_paths, analysis),
        git_hotspots_article(paths, raw_paths, analysis),
        git_migrations_article(paths, raw_paths, analysis),
    ]
    statuses: list[tuple[Path, str]] = []
    for article_path, content in candidates:
        statuses.append((article_path, write_candidate(article_path, content, force=force)))

    rebuild_index(paths, should_log=False)
    append_log(
        paths,
        "初始化",
        "git 历史考古候选知识",
        [
            f"- raw: {relative(raw_path, root)}",
            f"- commits: {len(commits)}",
            *[f"- {status}: {relative(path, root)}" for path, status in statuses],
        ],
    )
    print(f"- Git 历史: 已扫描 {len(commits)} 条提交")
    print(f"- Git raw: {relative(raw_path, root)}")
    for path, status in statuses:
        label = {"created": "已创建", "updated": "已更新", "skipped": "已存在，跳过"}[status]
        print(f"- {label}: {relative(path, root)}")
    return 0


def command_setup(args: argparse.Namespace) -> int:
    root = Path(args.root)
    paths = paths_for(root)

    for key in ("base", "raw", "wiki"):
        paths[key].mkdir(parents=True, exist_ok=True)

    config = render_template(
        "kb.config.yml",
        {
            "RAW_PATH": relative(paths["raw"], paths["root"]),
            "WIKI_PATH": relative(paths["wiki"], paths["root"]),
            "CREATED": today(),
        },
    )
    write_if_missing(paths["config"], config)
    root_agents = paths["root"] / "AGENTS.md"
    # 注入 AGENTS.md/CLAUDE.md 的内容随仓库共享：不写任何可执行命令或 skill 路径，
    # 只声明工作流并按名字引用操作，路径与执行交给各成员本机安装的 project-kb skill 解析。
    root_agents_template = load_template("root-AGENTS.md")
    root_agents_status = upsert_root_agents(root_agents, root_agents_template)
    claude_statuses = [
        (claude_path.name, upsert_root_agents(claude_path, root_agents_template))
        for claude_path in existing_claude_files(paths["root"], root_agents)
    ]
    write_if_missing(paths["raw"] / ".gitkeep", "")
    write_if_missing(paths["wiki"] / ".gitkeep", "")
    write_if_missing(paths["wiki"] / "index.md", "# 知识库索引\n")
    write_if_missing(paths["wiki"] / "log.md", "# Wiki 日志\n")

    # 固定 taxonomy：无论走哪条 init 路径，都收敛到同一棵主题骨架（空目录占位，有文章后自然填充）。
    for name in TAXONOMY_NAMES:
        (paths["wiki"] / name).mkdir(parents=True, exist_ok=True)

    print("项目知识库已初始化")
    print(f"- 固定 taxonomy 主题: {', '.join(TAXONOMY_NAMES)}")
    print(f"- 原始资料: {relative(paths['raw'], paths['root'])}")
    print(f"- wiki: {relative(paths['wiki'], paths['root'])}")
    print(agents_status_message("AGENTS.md", root_agents_status))
    for filename, status in claude_statuses:
        print(agents_status_message(filename, status))
    if getattr(args, "git_history", False):
        run_git_scan(paths, limit=args.git_limit, since=args.git_since, force=args.force_git_history)
    return 0


class TextExtractor(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "noscript"}:
            self.skip_depth += 1
        if tag in {"p", "br", "li", "h1", "h2", "h3", "div"}:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript"} and self.skip_depth:
            self.skip_depth -= 1
        if tag in {"p", "li", "h1", "h2", "h3"}:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skip_depth:
            self.parts.append(data)

    def text(self) -> str:
        content = " ".join(part.strip() for part in self.parts)
        content = re.sub(r"[ \t]+", " ", content)
        content = re.sub(r"\n\s*\n\s*", "\n\n", content)
        return content.strip()


def title_from_content(content: str, fallback: str) -> str:
    for line in content.splitlines():
        stripped = line.strip()
        if stripped.startswith("# "):
            return stripped[2:].strip()
        if stripped and not stripped.startswith(">"):
            return stripped[:100]
    return fallback


def fetch_source(args: argparse.Namespace, root: Path) -> tuple[str, str, str]:
    if args.text:
        title = args.title or title_from_content(args.text, "粘贴资料")
        return title, "粘贴文本", args.text

    if not args.source:
        raise SystemExit("请提供资料路径/URL，或使用 --text。")

    source = args.source
    if re.match(r"https?://", source):
        with urllib.request.urlopen(source, timeout=30) as response:
            raw = response.read().decode("utf-8", errors="replace")
        extractor = TextExtractor()
        extractor.feed(raw)
        content = extractor.text() or raw
        title = args.title or title_from_content(content, source.rstrip("/").split("/")[-1])
        return title, source, content

    path = Path(source)
    if not path.is_absolute():
        root_path = root / path
        if root_path.exists():
            path = root_path
    if not path.exists():
        raise SystemExit(f"资料不存在: {source}")
    content = read_text(path)
    title = args.title or title_from_content(content, path.stem.replace("-", " ").title())
    return title, relative(path, root), content


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    stem = path.stem
    suffix = path.suffix
    counter = 2
    while True:
        candidate = path.with_name(f"{stem}-{counter}{suffix}")
        if not candidate.exists():
            return candidate
        counter += 1


def command_ingest(args: argparse.Namespace) -> int:
    paths = paths_for(Path(args.root))
    ensure_initialized(paths)
    title, source, content = fetch_source(args, paths["root"])
    topic = slugify(args.topic or title, "通用")
    slug = slugify(args.slug or title)
    filename = f"{today()}-{slug}.md" if args.date_prefix else f"{slug}.md"
    raw_path = unique_path(paths["raw"] / topic / filename)

    raw_doc = render_template(
        "raw-template.md",
        {
            "TITLE": title,
            "SOURCE": source,
            "COLLECTED": today(),
            "PUBLISHED": args.published or "未知",
            "CONTENT": content.strip(),
        },
    )
    write_text(raw_path, raw_doc)

    lines = [f"- 原始材料: {relative(raw_path, paths['root'])}"]
    if args.draft:
        article_path = unique_path(paths["wiki"] / topic / f"{slug}.md")
        raw_link = os.path.relpath(raw_path, article_path.parent).replace(os.sep, "/")
        excerpt = textwrap.shorten(re.sub(r"\s+", " ", content.strip()), width=1200, placeholder="...")
        article = render_template(
            "article-template.md",
            {
                "TITLE": title,
                "TYPE": args.kind,
                "SCOPE": args.scope,
                "CONFIDENCE": args.confidence,
                "TAGS": "[]",
                "DESCRIPTION": "由已收录原始资料生成的草稿。请将这里替换为整理后的稳定知识。",
                "SOURCE_REFS": yaml_list([f"[{raw_path.name}]({raw_link})"]),
                "CODE_REFS": yaml_list([]),
                "SOURCES": source,
                "RAW_LINKS": f"[{raw_path.name}]({raw_link})",
                "UPDATED": today(),
                "OVERVIEW": "由已收录原始资料生成的草稿。请将这里替换为整理后的稳定知识。",
                "BODY": "待办: 整理这份资料，并把稳定知识合并进 wiki。\n\n### 资料摘录\n\n" + excerpt,
                "SEE_ALSO": "",
            },
        )
        write_text(article_path, article)
        lines.append(f"- 草稿: {relative(article_path, paths['root'])}")

    append_log(paths, "收录", f"原始资料: {title}", lines)
    print("原始资料已收录")
    print(f"- 标题: {title}")
    print(f"- raw: {relative(raw_path, paths['root'])}")
    if args.draft:
        print("- 已创建草稿文章")
        if topic not in canonical_topics(paths):
            print(f"- ⚠ 草稿主题 `{topic}` 不在固定 taxonomy；建议归入 {', '.join(TAXONOMY_NAMES)} 之一，否则 lint 会报告越界主题")
    else:
        print("- 收录命令只完成原始资料保存；本次任务还需编译或合并 wiki 文章，然后运行 kb.py index")
    if re.search(r"readme|claude|architecture|overview|项目说明|架构|总览|入门", f"{source} {title}", re.IGNORECASE):
        print("- 提示: 这像是总览类来源，编译时优先产出/更新 overview（项目总览/技术栈/模块地图/运行入口指针）和 architecture 地图页，别让地图骨架空着")
    return 0


def iter_articles(paths: dict[str, Path]) -> list[Path]:
    if not paths["wiki"].exists():
        return []
    files = []
    for path in paths["wiki"].rglob("*.md"):
        if path.name in ARTICLE_IGNORE or path.name.startswith("_"):
            continue
        if any(part.startswith(".") for part in path.relative_to(paths["wiki"]).parts):
            continue
        files.append(path)
    return sorted(files)


def parse_article(path: Path, wiki_root: Path) -> dict[str, object]:
    text = read_text(path)
    metadata, body = parse_frontmatter(text)
    title_match = re.search(r"^#\s+(.+)$", body, re.MULTILINE)
    title = title_match.group(1).strip() if title_match else path.stem.replace("-", " ").title()
    updated_match = re.search(r"^>\s*(?:Updated|更新)[：:]\s*(.+)$", body, re.MULTILINE)
    archived_match = re.search(r"^>\s*(?:Archived|归档)[：:]\s*(.+)$", body, re.MULTILINE)
    is_archive = metadata_text(metadata, "type") == "archive" or bool(archived_match)
    updated = (
        metadata_text(metadata, "updated")
        or metadata_text(metadata, "archived")
        or ((updated_match or archived_match).group(1).strip() if (updated_match or archived_match) else "")
        or dt.date.fromtimestamp(path.stat().st_mtime).isoformat()
    )
    summary = metadata_text(metadata, "description") or extract_overview(body)
    rel = path.relative_to(wiki_root)
    topic = rel.parts[0] if len(rel.parts) > 1 else "通用"
    code_refs = metadata_list(metadata, "code_refs") or metadata_list(metadata, "related_code")
    return {
        "path": rel.as_posix(),
        "title": title,
        "topic": topic,
        "summary": summary,
        "updated": updated,
        "kind": "archive" if is_archive else "article",
        "type": metadata_text(metadata, "type", "archive" if is_archive else ""),
        "scope": metadata_text(metadata, "scope", "project"),
        "confidence": metadata_text(metadata, "confidence"),
        "tags": metadata_list(metadata, "tags"),
        "source_refs": metadata_list(metadata, "source_refs"),
        "code_refs": code_refs,
        "related_code": code_refs,
        "status": metadata_text(metadata, "status", "snapshot" if is_archive else "active"),
        "superseded_by": metadata_text(metadata, "superseded_by"),
        "verified_at": metadata_text(metadata, "verified_at"),
        "verified_sha": metadata_text(metadata, "verified_sha"),
        "metadata": metadata,
        "text": text,
    }


def extract_overview(text: str) -> str:
    match = re.search(r"^##\s+(?:Overview|概览|结论|摘要)\s*$([\s\S]*?)(?:^##\s+|\Z)", text, re.MULTILINE)
    if not match:
        return "(无摘要)"
    lines = []
    for line in match.group(1).strip().splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith(">"):
            lines.append(stripped)
    summary = " ".join(lines).strip()
    return summary[:240] if summary else "(无摘要)"


def topic_catalog_path(paths: dict[str, Path], topic: str) -> Path:
    return paths["wiki"] / topic / "catalog.md"


def display_summary(doc: dict[str, object]) -> str:
    """catalog 与 index 共用：归档页摘要统一加 [归档] 前缀，便于一眼区分问答快照与知识页。"""
    summary = table_cell(doc.get("summary"))
    if doc.get("kind") == "archive" and not summary.startswith("[归档]"):
        summary = f"[归档] {summary}"
    return summary


def write_topic_catalog(paths: dict[str, Path], topic: str, docs: list[dict[str, object]]) -> None:
    lines = [
        f"# {topic} catalog",
        "",
        "本文件由 `kb index` 生成。先看本页摘要，再按需读取完整文章。",
        "",
        "| 文章 | 类型 | 置信度 | 作用域 | 标签 | 摘要 | 更新 |",
        "|---|---|---|---|---|---|---|",
    ]
    for doc in sorted(docs, key=lambda item: str(item["title"]).lower()):
        doc_path = Path(str(doc["path"]))
        link = doc_path.name if len(doc_path.parts) > 1 else doc_path.as_posix()
        tags = ", ".join(str(tag) for tag in doc.get("tags", []))
        lines.append(
            "| "
            + " | ".join(
                [
                    f"[{table_cell(doc['title'])}]({link})",
                    table_cell(doc.get("type")),
                    table_cell(doc.get("confidence")),
                    table_cell(doc.get("scope")),
                    table_cell(tags),
                    display_summary(doc),
                    table_cell(doc.get("updated")),
                ]
            )
            + " |"
        )
    write_text(topic_catalog_path(paths, topic), "\n".join(lines))


def rebuild_index(paths: dict[str, Path], should_log: bool = True) -> list[dict[str, object]]:
    ensure_initialized(paths)
    docs = [parse_article(path, paths["wiki"]) for path in iter_articles(paths)]
    topics: dict[str, list[dict[str, object]]] = {}
    for doc in docs:
        topics.setdefault(str(doc["topic"]), []).append(doc)

    # index.md 只到主题层（主题名 + 文章数 + catalog 入口）；文章明细只在各 catalog.md。
    # 这样 index 是恒定量级的"主题地图"，知识库增长也不会把全部文章塞进读者 context。
    sections: list[str] = []
    for topic in sorted(topics):
        write_topic_catalog(paths, topic, topics[topic])
        sections.append(f"## {topic} （{len(topics[topic])} 篇）\n")
        sections.append(f"先读 [{topic} catalog]({topic}/catalog.md) 再按需深入。\n")

    index_body = "\n".join(sections).strip() or "暂无 wiki 文章。"
    index_doc = render_template("index-template.md", {"TOPICS": index_body})
    write_text(paths["wiki"] / "index.md", index_doc)

    if should_log:
        append_log(paths, "索引", f"已索引 {len(docs)} 篇文章")
    return docs


def command_index(args: argparse.Namespace) -> int:
    paths = paths_for(Path(args.root))
    docs = rebuild_index(paths, should_log=not args.no_log)
    topics = sorted({str(doc.get("topic", "通用")) for doc in docs})
    print(f"已索引 {len(docs)} 篇文章")
    print(f"- 索引: {relative(paths['wiki'] / 'index.md', paths['root'])}")
    print(f"- 主题 catalog: {len(topics)} 个")
    return 0


def command_git_scan(args: argparse.Namespace) -> int:
    paths = paths_for(Path(args.root))
    return run_git_scan(paths, limit=args.limit, since=args.since, force=args.force)


def tokenize(text: str) -> list[str]:
    lowered = unicodedata.normalize("NFKC", text.lower())
    tokens: list[str] = []
    for chunk in re.findall(r"[a-z0-9][a-z0-9_-]*|[\u3400-\u9fff]+", lowered):
        if re.match(r"^[\u3400-\u9fff]+$", chunk):
            tokens.append(chunk)
            if len(chunk) > 1:
                tokens.extend(chunk[i : i + 2] for i in range(len(chunk) - 1))
        elif len(chunk) > 1:
            tokens.append(chunk)
    seen: set[str] = set()
    unique = []
    for token in tokens:
        if token not in seen:
            seen.add(token)
            unique.append(token)
    return unique


def build_search_docs(paths: dict[str, Path]) -> list[dict[str, object]]:
    """实时扫描 wiki 解析出检索文档（含全文，仅内存使用，不落盘）。
    知识库规模下每次重算是毫秒级，省去缓存与磁盘真实状态不一致的负担。
    """
    ensure_initialized(paths)
    wiki_rel = relative(paths["wiki"], paths["root"])
    docs = [parse_article(path, paths["wiki"]) for path in iter_articles(paths)]
    return [
        {
            "path": f"{wiki_rel}/{doc['path']}",
            "title": doc["title"],
            "topic": doc["topic"],
            "summary": doc["summary"],
            "updated": doc["updated"],
            "kind": doc["kind"],
            "type": doc.get("type", ""),
            "scope": doc.get("scope", ""),
            "confidence": doc.get("confidence", ""),
            "tags": doc.get("tags", []),
            "source_refs": doc.get("source_refs", []),
            "code_refs": doc.get("code_refs", []),
            "related_code": doc.get("related_code", []),
            "status": doc.get("status", "active"),
            "superseded_by": doc.get("superseded_by", ""),
            "verified_at": doc.get("verified_at", ""),
            "verified_sha": doc.get("verified_sha", ""),
            "catalog": f"{wiki_rel}/{doc['topic']}/catalog.md",
            "text": doc["text"],
        }
        for doc in docs
    ]


def load_search_docs(paths: dict[str, Path]) -> list[dict[str, object]]:
    return build_search_docs(paths)


def build_code_map(docs: list[dict[str, object]]) -> dict[str, list[dict[str, object]]]:
    """反向索引：code_ref 路径 -> 引用它的 wiki 页。让 Agent 改某块代码前先查相关知识。"""
    mapping: dict[str, list[dict[str, object]]] = {}
    for doc in docs:
        if doc.get("kind") == "archive":
            continue
        refs = doc.get("code_refs") or []
        if not isinstance(refs, list):
            continue
        entry = {
            "title": doc.get("title"),
            "path": doc.get("path"),
            "topic": doc.get("topic"),
            "confidence": doc.get("confidence"),
            "status": doc.get("status", "active"),
            "summary": doc.get("summary"),
        }
        for ref in refs:
            key = normalize_path_key(normalize_code_ref_target(str(ref)))
            if not key:
                continue
            bucket = mapping.setdefault(key, [])
            if not any(item.get("path") == entry["path"] for item in bucket):
                bucket.append(entry)
    return mapping


def load_code_map(paths: dict[str, Path]) -> dict[str, list[dict[str, object]]]:
    return build_code_map(build_search_docs(paths))


def code_map_lookup(code_map: dict[str, list[dict[str, object]]], query: str) -> list[dict[str, object]]:
    hits: dict[str, dict[str, object]] = {}
    matched_refs: dict[str, list[str]] = {}
    for ref_path, pages in code_map.items():
        if not path_related(query, ref_path):
            continue
        for page in pages:
            key = str(page.get("path"))
            hits.setdefault(key, page)
            matched_refs.setdefault(key, []).append(ref_path)
    results = []
    for key, page in hits.items():
        merged = dict(page)
        merged["matched_refs"] = sorted(set(matched_refs.get(key, [])))
        results.append(merged)
    results.sort(
        key=lambda item: (
            0 if str(item.get("status") or "active") == "active" else 1,
            {"high": 0, "medium": 1, "low": 2}.get(str(item.get("confidence") or ""), 3),
            str(item.get("title") or ""),
        )
    )
    return results


def snippet(text: str, tokens: list[str]) -> str:
    flattened = re.sub(r"\s+", " ", text).strip()
    lower = flattened.lower()
    pos = -1
    for token in tokens:
        pos = lower.find(token)
        if pos >= 0:
            break
    if pos < 0:
        return flattened[:260]
    start = max(0, pos - 100)
    end = min(len(flattened), pos + 180)
    prefix = "..." if start else ""
    suffix = "..." if end < len(flattened) else ""
    return prefix + flattened[start:end] + suffix


def score_doc(doc: dict[str, object], tokens: list[str]) -> int:
    haystacks = [
        (doc.get("title", ""), 8),
        (doc.get("summary", ""), 5),
        (doc.get("type", ""), 4),
        (" ".join(doc.get("tags", [])) if isinstance(doc.get("tags"), list) else doc.get("tags", ""), 4),
        (doc.get("topic", ""), 3),
        (doc.get("confidence", ""), 2),
        (doc.get("scope", ""), 2),
        (doc.get("text", ""), 1),
    ]
    score = 0
    for text, weight in haystacks:
        lower = str(text).lower()
        for token in tokens:
            score += lower.count(token) * weight
    if doc.get("kind") == "archive" and score > 0:
        score = max(1, score // 3)
    if score > 0:
        status = str(doc.get("status") or "active")
        if status in {"superseded", "deprecated"}:
            score = max(1, score // 4)
        # 置信度参与排序：强证据优先，弱证据仍可被召回但靠后。
        score += {"high": 3, "medium": 1}.get(str(doc.get("confidence") or ""), 0)
    return score


def command_query(args: argparse.Namespace) -> int:
    paths = paths_for(Path(args.root))
    ensure_initialized(paths)
    docs = load_search_docs(paths)
    tokens = tokenize(args.query)
    ranked = []
    for doc in docs:
        score = score_doc(doc, tokens)
        if score or not tokens:
            ranked.append((score, doc))
    ranked.sort(key=lambda item: (-item[0], item[1].get("title", "")))
    ranked = ranked[: args.limit]

    if args.json:
        print(json.dumps([{"score": score, **doc, "text": None} for score, doc in ranked], indent=2, ensure_ascii=False))
        return 0

    print(f"# 知识库查询结果\n\n问题: {args.query}\n")
    if not ranked:
        print("未找到匹配的 wiki 文章。")
        return 0
    for index, (score, doc) in enumerate(ranked, 1):
        print(f"{index}. [{doc['title']}]({doc['path']})")
        print(f"   - 分数: {score}")
        print(f"   - 类型: {doc.get('type') or ('归档' if doc.get('kind') == 'archive' else '文章')}")
        print(f"   - 置信度: {doc.get('confidence') or '(未知)'}")
        print(f"   - 作用域: {doc.get('scope', '(未知)')}")
        print(f"   - 主题: {doc.get('topic', '通用')}")
        if doc.get("code_refs"):
            print(f"   - 源码引用: {', '.join(str(item) for item in doc.get('code_refs', [])[:5])}")
        if doc.get("catalog"):
            print(f"   - catalog: {doc.get('catalog')}")
        print(f"   - 摘要: {doc.get('summary', '(无摘要)')}")
        print(f"   - 片段: {snippet(str(doc.get('text', '')), tokens)}")
    return 0


LINK_RE = re.compile(r"\[[^\]]+\]\(([^)]+)\)")


def markdown_links(text: str) -> list[str]:
    links = []
    for target in LINK_RE.findall(text):
        target = target.split("#", 1)[0].strip()
        if not target or re.match(r"[a-z]+:", target):
            continue
        links.append(target)
    return links


def format_issue(path: str, what: str, why: str, how: str) -> str:
    return f"{path} | WHAT: {what} | WHY: {why} | HOW: {how}"


def superseded_issue(rel: str, doc: dict[str, object]) -> str | None:
    """lint 与 stale 共用：标记 superseded 的页面必须给出替代页链接。"""
    if str(doc.get("status") or "") == "superseded" and not doc.get("superseded_by"):
        return format_issue(
            rel,
            "标记 superseded 但缺 superseded_by",
            "读者无法跳到替代页，被取代的知识仍可能被误用。",
            "补充 superseded_by 链接到替代页，或把 status 改回 active。",
        )
    return None


def wiki_rel(path: Path, wiki_root: Path) -> str | None:
    try:
        return path.resolve().relative_to(wiki_root.resolve()).as_posix()
    except ValueError:
        return None


def resolve_markdown_link(base: Path, target: str, paths: dict[str, Path]) -> Path:
    if target.startswith(("wiki/", "raw/", ".kb/")) or target == "AGENTS.md":
        return (paths["root"] / target).resolve()
    return (base / target).resolve()


def normalize_code_ref_target(value: str) -> str:
    value = value.strip()
    match = re.match(r"^\[[^\]]+\]\(([^)]+)\)$", value)
    if match:
        value = match.group(1).strip()
    value = value.split("#", 1)[0].strip()
    if re.match(r"[a-z]+:", value):
        return ""
    value = re.sub(r":\d+(?::\d+)?$", "", value)
    return value.strip()


def resolve_code_ref(value: str, root: Path) -> Path | None:
    target = normalize_code_ref_target(value)
    if not target:
        return None
    path = Path(target)
    if path.is_absolute():
        return path
    return (root / target).resolve()


def collect_lint_issues(paths: dict[str, Path]) -> list[str]:
    issues: list[str] = []

    index_path = paths["wiki"] / "index.md"
    index_links = set(markdown_links(read_text(index_path))) if index_path.exists() else set()
    article_paths = iter_articles(paths)
    articles = [(path, parse_article(path, paths["wiki"])) for path in article_paths]
    article_rels = {path.relative_to(paths["wiki"]).as_posix() for path in article_paths}

    # index.md 只到主题层：校验每个有文章的主题在 index 里有 catalog 入口；
    # 文章逐篇的可发现性由各主题 catalog 负责（见下方 catalog 校验）。
    for topic in sorted({str(doc.get("topic", "通用")) for _path, doc in articles}):
        catalog_link = f"{topic}/catalog.md"
        if catalog_link not in index_links:
            issues.append(
                format_issue(
                    "wiki/index.md",
                    f"索引缺少主题入口: {catalog_link}",
                    "全局索引是主题地图入口，缺主题会降低可发现性。",
                    "运行 kb.py index 重建索引。",
                )
            )

    for link in sorted(index_links):
        if link.endswith(".md") and not (paths["wiki"] / link).exists():
            issues.append(
                format_issue(
                    "wiki/index.md",
                    f"索引指向不存在的页面: {link}",
                    "断裂入口会让 Agent 读取失败。",
                    "运行 kb.py index；若仍存在，修正或删除对应链接。",
                )
            )

    topics: dict[str, list[tuple[Path, dict[str, object]]]] = {}
    for article, doc in articles:
        topics.setdefault(str(doc.get("topic", "通用")), []).append((article, doc))

    for topic, docs in topics.items():
        catalog_path = topic_catalog_path(paths, topic)
        catalog_rel = relative(catalog_path, paths["root"])
        if not catalog_path.exists():
            issues.append(
                format_issue(
                    catalog_rel,
                    "主题 catalog 缺失",
                    "渐进式披露依赖 catalog 先给一行摘要，避免直接读取完整文章。",
                    "运行 kb.py index 生成 catalog。",
                )
            )
            continue
        catalog_links = set(markdown_links(read_text(catalog_path)))
        for article, _doc in docs:
            expected = article.name
            if expected not in catalog_links:
                issues.append(
                    format_issue(
                        catalog_rel,
                        f"catalog 缺少文章: {expected}",
                        "主题 catalog 是查询路径的第二级入口。",
                        "运行 kb.py index 重建 catalog。",
                    )
                )

    canonical = set(canonical_topics(paths)) | {ARCHIVE_TOPIC}
    for topic in topics:
        if topic not in canonical:
            issues.append(
                format_issue(
                    f"{relative(paths['wiki'], paths['root'])}/{topic}",
                    f"主题不在固定 taxonomy: {topic}",
                    "结构一致性依赖固定 taxonomy；越界主题会让结构每次都不一样。",
                    f"并入 {', '.join(sorted(canonical))} 之一，或在 .kb/kb.config.yml 的 extra_topics 中显式声明该主题。",
                )
            )

    for article in iter_articles(paths):
        text = read_text(article)
        for link in markdown_links(text):
            target = resolve_markdown_link(article.parent, link, paths)
            if not target.exists():
                issues.append(
                    format_issue(
                        relative(article, paths["root"]),
                        f"断裂链接: {link}",
                        "知识条目的证据、相关页或 raw 反链无法追溯。",
                        "修正链接、补齐目标文件，或删除失效引用。",
                    )
                )

    title_map: dict[str, list[str]] = {}
    all_text = "\n".join(read_text(path) for path in article_paths)
    incoming: set[str] = set()
    outgoing_counts: dict[str, int] = {}

    for article, doc in articles:
        rel = article.relative_to(paths["wiki"]).as_posix()
        title_key = str(doc.get("title", "")).strip().lower()
        title_map.setdefault(title_key, []).append(rel)
        article_links = markdown_links(read_text(article))
        outgoing_counts[rel] = 0
        for link in article_links:
            target = resolve_markdown_link(article.parent, link, paths)
            target_rel = wiki_rel(target, paths["wiki"])
            if target_rel and target_rel in article_rels:
                incoming.add(target_rel)
                outgoing_counts[rel] += 1

        if doc.get("kind") != "archive":
            metadata = doc.get("metadata", {})
            if not isinstance(metadata, dict) or not metadata:
                issues.append(
                    format_issue(
                        relative(article, paths["root"]),
                        "缺少 YAML metadata",
                        "metadata 是 catalog、query 和 lint 判断知识类型与作用域的基础。",
                        "按 article-template.md 补充 type/scope/confidence/description/updated/source_refs。",
                    )
                )
            else:
                for key in REQUIRED_METADATA:
                    value = metadata.get(key)
                    if value in (None, "", []):
                        issues.append(
                            format_issue(
                                relative(article, paths["root"]),
                                f"metadata 缺少 {key}",
                                "缺少关键字段会降低查询、准入和治理质量。",
                                f"在 frontmatter 中补充 {key}。",
                            )
                        )
            doc_type = str(doc.get("type") or "")
            if doc_type and doc_type not in KNOWLEDGE_TYPES:
                issues.append(
                    format_issue(
                        relative(article, paths["root"]),
                        f"未知知识类型: {doc_type}",
                        "知识类型需要稳定，方便按 model/decision/guideline/pitfall/process 检索。",
                        f"将 type 改为 {', '.join(sorted(KNOWLEDGE_TYPES))} 之一。",
                    )
                )
            confidence = str(doc.get("confidence") or "")
            if confidence and confidence not in CONFIDENCE_VALUES:
                issues.append(
                    format_issue(
                        relative(article, paths["root"]),
                        f"未知置信度: {confidence}",
                        "置信度用于提醒 Agent 区分强证据、弱推断和待验证知识。",
                        f"将 confidence 改为 {', '.join(sorted(CONFIDENCE_VALUES))} 之一。",
                    )
                )
            status = str(doc.get("status") or "")
            if status and status not in STATUS_VALUES:
                issues.append(
                    format_issue(
                        relative(article, paths["root"]),
                        f"未知状态: {status}",
                        "status 用于区分仍生效、待复核、被取代和废弃的知识。",
                        f"将 status 改为 {', '.join(sorted(STATUS_VALUES))} 之一，或留空（默认 active）。",
                    )
                )
            superseded = superseded_issue(relative(article, paths["root"]), doc)
            if superseded:
                issues.append(superseded)
            if str(doc.get("topic")) in CODE_HEAVY_TOPICS and not doc.get("code_refs"):
                issues.append(
                    format_issue(
                        relative(article, paths["root"]),
                        "回码骨架主题缺少 code_refs",
                        "architecture 是地图回码的骨架主题，缺 code_refs 就断了回码链。",
                        "补充指向相关源码文件或目录的 code_refs；定位不到就重新评估落点。",
                    )
                )
            if not doc.get("source_refs"):
                issues.append(
                    format_issue(
                        relative(article, paths["root"]),
                        "缺少 source_refs",
                        "知识需要能追溯到 raw、代码、日志或已有 wiki 证据。",
                        "在 metadata.source_refs 中补充证据链接。",
                    )
                )
            code_refs = doc.get("code_refs", [])
            if isinstance(code_refs, list):
                for code_ref in code_refs:
                    target = resolve_code_ref(str(code_ref), paths["root"])
                    if target and not target.exists():
                        issues.append(
                            format_issue(
                                relative(article, paths["root"]),
                                f"源码引用不存在: {code_ref}",
                                "code_refs 应尽量指向项目内仍可检查的源码文件或目录，方便从知识回到证据。",
                                "修正 code_refs，或改写为 source_refs 中的 raw/wiki 证据。",
                            )
                        )

        nonempty_lines = [line for line in str(doc.get("text", "")).splitlines() if line.strip()]
        if len(nonempty_lines) > 300 or len(str(doc.get("text", ""))) > 16000:
            issues.append(
                format_issue(
                    relative(article, paths["root"]),
                    "文章过长",
                    "过长文章会破坏渐进式披露，让 Agent 读取成本过高。",
                    "拆分为更小的概念页，并在 catalog 与相关链接中串联。",
                )
            )

    for title, rels in title_map.items():
        if title and len(rels) > 1:
            issues.append(
                format_issue(
                    "wiki",
                    f"疑似重复标题: {title} -> {', '.join(rels)}",
                    "重复条目会让 Agent 难以判断可信落点。",
                    "合并同一概念，或在标题和适用边界中明确差异。",
                )
            )

    archive_rels = {
        article.relative_to(paths["wiki"]).as_posix()
        for article, doc in articles
        if doc.get("kind") == "archive"
    }
    if len(article_rels) > 3:
        for rel in sorted(article_rels):
            # 归档页是某次问答的时间点快照，连通性要求不同于知识页（已在元数据校验里特殊处理），
            # 其来源即便指向外部或纯文本也属正常，不按孤立处理。
            if rel in archive_rels:
                continue
            if rel not in incoming and outgoing_counts.get(rel, 0) == 0:
                issues.append(
                    format_issue(
                        f"{relative(paths['wiki'], paths['root'])}/{rel}",
                        "孤立页面没有入链或出链",
                        "孤立知识难以被查询发现，也缺少上下文关系。",
                        "在相关页面补充链接，或在本文 `相关` 中连接邻近概念。",
                    )
                )

    raw_files = [p for p in paths["raw"].rglob("*") if p.is_file() and p.name != ".gitkeep"]
    for raw_file in raw_files:
        rel = relative(raw_file, paths["root"])
        if rel not in all_text and raw_file.name not in all_text:
            issues.append(
                format_issue(
                    rel,
                    "raw 资料没有 wiki 反链",
                    "只收录 raw 不编译 wiki，知识不会进入查询和复用闭环。",
                    "将稳定结论编译进相关 wiki 文章，并在 source_refs 中链接该 raw。",
                )
            )
    return list(dict.fromkeys(issues))


def command_lint(args: argparse.Namespace) -> int:
    paths = paths_for(Path(args.root))
    ensure_initialized(paths)
    issues = collect_lint_issues(paths)

    if args.fix:
        rebuild_index(paths, should_log=False)
        issues = collect_lint_issues(paths)

    if issues:
        print("项目知识库检查发现问题:")
        for issue in issues:
            print(f"- {issue}")
        return 1 if args.strict else 0

    print("项目知识库检查通过")
    return 0


def command_status(args: argparse.Namespace) -> int:
    paths = paths_for(Path(args.root))
    if not paths["raw"].exists() or not paths["wiki"].exists():
        print("项目知识库尚未初始化")
        print("- 下一步: 运行 kb.py setup")
        return 0

    raw_files = [p for p in paths["raw"].rglob("*") if p.is_file() and p.name != ".gitkeep"]
    articles = iter_articles(paths)
    catalogs = list(paths["wiki"].rglob("catalog.md")) if paths["wiki"].exists() else []
    topics = sorted({p.relative_to(paths["wiki"]).parts[0] for p in articles if len(p.relative_to(paths["wiki"]).parts) > 1})
    print("项目知识库状态")
    print(f"- 原始资料数: {len(raw_files)}")
    print(f"- wiki 文章数: {len(articles)}")
    print(f"- 主题 catalog 数: {len(catalogs)}")
    print(f"- 主题: {', '.join(topics) if topics else '(无)'}")
    print(f"- wiki: {relative(paths['wiki'], paths['root'])}")
    return 0


def title_from_path(path: Path) -> str:
    """读取目标文件的 H1（先剥离 frontmatter），失败回退到文件名。"""
    _metadata, body = parse_frontmatter(read_text(path))
    return title_from_content(body, path.stem)


def render_archive_sources(sources: str, archive_path: Path, paths: dict[str, Path]) -> str:
    """把 --sources 里指向已存在 wiki 页的条目渲染成相对归档页的可点击链接，
    其余（对话答案、外部说明、定位不到的路径）保持纯文本。

    这样来源既可点击，又能被 lint 当作真实出链统计，归档页不再被误判孤立。
    """
    items = parse_inline_list(sources)
    if not items:
        return sources
    rendered: list[str] = []
    for item in items:
        if re.match(r"^\[[^\]]+\]\([^)]+\)$", item):  # 已经是 markdown 链接，原样保留
            rendered.append(item)
            continue
        target_rel = item.split("#", 1)[0].strip()
        if target_rel.endswith(".md"):
            abs_target = (paths["root"] / target_rel).resolve()
            if abs_target.exists():
                rel_link = os.path.relpath(abs_target, archive_path.parent)
                rendered.append(f"[{title_from_path(abs_target)}]({rel_link})")
                continue
        rendered.append(item)
    return "、".join(rendered)


def command_archive(args: argparse.Namespace) -> int:
    paths = paths_for(Path(args.root))
    ensure_initialized(paths)
    body = args.text if args.text is not None else sys.stdin.read()
    if not body.strip():
        raise SystemExit("请通过 --text 或 stdin 提供归档内容。")
    title = args.title
    # 归档页固定落在 taxonomy 外的专用主题，避免标题被当成越界主题触发 lint 报告。
    topic = slugify(args.topic) if args.topic else ARCHIVE_TOPIC
    slug = slugify(args.slug or title)
    archive_path = unique_path(paths["wiki"] / topic / f"{slug}.md")
    sources_display = render_archive_sources(args.sources, archive_path, paths) if args.sources else "对话答案"
    archive = render_template(
        "archive-template.md",
        {
            "TITLE": title,
            "SOURCES": sources_display,
            "ARCHIVED": today(),
            "CONFIDENCE": args.confidence,
            "OVERVIEW": args.overview or "从项目知识库查询中归档的答案。",
            "SOURCE_REFS": yaml_list(parse_inline_list(args.sources or "")) if args.sources else yaml_list([]),
            "BODY": body.strip(),
            "SEE_ALSO": "",
        },
    )
    write_text(archive_path, archive)
    rebuild_index(paths, should_log=False)
    append_log(paths, "查询", f"已归档: {title}", [f"- 页面: {relative(archive_path, paths['root'])}"])
    print(f"已归档答案: {relative(archive_path, paths['root'])}")
    return 0


def command_update(args: argparse.Namespace) -> int:
    paths = paths_for(Path(args.root))
    ensure_initialized(paths)
    body = args.text if args.text is not None else sys.stdin.read()
    if not body.strip() and not args.evidence:
        raise SystemExit("请通过 --text/stdin 或 --evidence 提供提案依据。")
    topic = slugify(args.topic or args.title, "通用")
    slug = slugify(args.slug or args.title)
    target = args.target or f"{relative(paths['wiki'], paths['root'])}/{topic}/{slug}.md"
    topics = canonical_topics(paths)
    topic_note = "" if topic in topics else f"（⚠ 不在固定 taxonomy：{', '.join(topics)}；lint 会报告越界主题）"

    # 用 code_refs 重叠度判断"合并还是新建"，而不是每次现编。
    merge_hits: list[dict[str, object]] = []
    if args.code_ref:
        code_map = load_code_map(paths)
        seen: set[str] = set()
        for ref in args.code_ref:
            for page in code_map_lookup(code_map, ref):
                key = str(page.get("path"))
                if key not in seen:
                    seen.add(key)
                    merge_hits.append(page)

    print("# 知识更新提案\n")
    print(f"- 标题: {args.title}")
    print(f"- 类型: {args.kind}")
    print(f"- 作用域: {args.scope}")
    print(f"- 置信度: {args.confidence}")
    if args.code_ref:
        print(f"- 源码引用: {', '.join(args.code_ref)}")
    print(f"- 建议落点: {target}{topic_note}")
    if merge_hits:
        print("- ⚠ 这些代码已被现有页覆盖，优先合并而非新建:")
        for page in merge_hits[:5]:
            print(f"  - [{page.get('title')}]({page.get('path')}) · {page.get('confidence') or '?'}")
    print(f"- 为什么写: {args.reason or '这条信息具备后续理解、排障、变更或协作复用价值。'}")
    print(f"- 依据什么: {args.evidence or body.strip()}")
    print(f"- 为什么不是别处: {args.not_elsewhere or '按最小作用域原则，先沉淀到当前主题；泛化后再提升到更大范围。'}")
    print("\n用户确认后，再收录 raw、编辑 wiki、运行 `kb.py index` 和 `kb.py lint`。")
    return 0


def parse_iso_date(value: str) -> dt.date | None:
    value = (value or "").strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", value):
        return None
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        return None


CODE_EXT_RE = re.compile(
    r"[\w./-]*\b[\w-]+\.(?:ts|tsx|js|jsx|mjs|cjs|py|go|java|kt|rb|rs|php|vue|svelte|scala|sql|proto|json|ya?ml|"
    r"cpp|cxx|cc|cs|c|hpp|hh|h|mm|m|swift|dart|sh)\b"
)
SLASH_PATH_RE = re.compile(r"[\w.-]+/[\w./-]+")


def extract_path_hints(text: str, code_map: dict[str, list[dict[str, object]]]) -> list[str]:
    """从需求文本里抠出疑似代码路径：显式路径 + 命中 code-map 已知文件名的词。"""
    hints: list[str] = []
    hints.extend(CODE_EXT_RE.findall(text))
    hints.extend(SLASH_PATH_RE.findall(text))
    lowered = text.lower()
    for ref in code_map:
        base = ref.rsplit("/", 1)[-1]
        if len(base) >= 4 and base.lower() in lowered:
            hints.append(ref)
    out: list[str] = []
    seen: set[str] = set()
    for hint in hints:
        norm = normalize_path_key(hint)
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def command_whoknows(args: argparse.Namespace) -> int:
    paths = paths_for(Path(args.root))
    ensure_initialized(paths)
    code_map = load_code_map(paths)
    query = normalize_path_key(args.path)
    hits = code_map_lookup(code_map, query)
    if args.json:
        print(json.dumps(hits, indent=2, ensure_ascii=False))
        return 0
    print(f"# 代码相关知识\n\n路径: {query}\n")
    if not hits:
        print("知识库里没有页面引用这个路径或它的上层目录。")
        print("- 这块代码可能还没沉淀认知；改动前先读代码，完成后用 kb.py update 捕获。")
        return 0
    for index, page in enumerate(hits, 1):
        status = str(page.get("status") or "active")
        flag = "" if status == "active" else f" [{status}]"
        print(f"{index}. [{page.get('title')}]({page.get('path')}){flag}")
        print(f"   - 置信度: {page.get('confidence') or '(未知)'} | 主题: {page.get('topic')}")
        print(f"   - 命中引用: {', '.join(page.get('matched_refs', []))}")
        print(f"   - 摘要: {page.get('summary') or '(无摘要)'}")
    return 0


def command_brief(args: argparse.Namespace) -> int:
    """检索是纯读操作：brief 只读 wiki 并输出上下文包，不写任何文件。"""
    paths = paths_for(Path(args.root))
    ensure_initialized(paths)
    docs = load_search_docs(paths)
    tokens = tokenize(args.requirement)

    map_pages = sorted(
        (
            doc
            for doc in docs
            if str(doc.get("topic")) in {"overview", "architecture"} and doc.get("kind") != "archive"
        ),
        key=lambda item: str(item.get("path")),
    )
    map_total = len(map_pages)
    map_pages = map_pages[:BRIEF_MAP_LIMIT]

    scored: list[tuple[int, dict[str, object]]] = []
    for doc in docs:
        if doc.get("kind") == "archive":
            continue
        score = score_doc(doc, tokens)
        if score > 0:
            scored.append((score, doc))
    scored.sort(key=lambda item: (-item[0], str(item[1].get("title"))))

    grouped: dict[str, list[tuple[int, dict[str, object]]]] = {}
    for score, doc in scored:
        bucket = grouped.setdefault(str(doc.get("topic")), [])
        if len(bucket) < args.per_topic:
            bucket.append((score, doc))

    code_map = load_code_map(paths)
    path_hints = extract_path_hints(args.requirement, code_map)
    code_hits: list[tuple[str, dict[str, object]]] = []
    seen_code: set[str] = set()
    for hint in path_hints:
        for page in code_map_lookup(code_map, hint):
            key = str(page.get("path"))
            if key not in seen_code:
                seen_code.add(key)
                code_hits.append((hint, page))

    all_refs: list[str] = []
    for bucket in grouped.values():
        for _score, doc in bucket:
            all_refs.extend(str(ref) for ref in (doc.get("code_refs") or []))
    all_refs = list(dict.fromkeys(all_refs))[:15]

    if args.json:
        def public(doc: dict[str, object]) -> dict[str, object]:
            return {key: value for key, value in doc.items() if key != "text"}

        payload = {
            "requirement": args.requirement,
            "map_total": map_total,
            "map_pages": [public(doc) for doc in map_pages],
            "hits": {
                topic: [{"score": score, **public(doc)} for score, doc in grouped[topic]]
                for topic in sorted(grouped)
            },
            "code_hits": [{"hint": hint, **public(page)} for hint, page in code_hits],
            "code_refs": all_refs,
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    print(f"# 任务上下文包\n\n需求: {args.requirement}\n")
    print("## 项目地图（总览 / 架构）\n")
    if map_pages:
        for doc in map_pages:
            print(f"- [{doc.get('title')}]({doc.get('path')}) — {doc.get('summary') or ''}")
        if map_total > len(map_pages):
            print(f"- …… 共 {map_total} 篇，仅列前 {len(map_pages)} 篇；完整列表见 overview/architecture 的 catalog.md")
    else:
        print("- ⚠ 还没有 overview / architecture 页面，建议先沉淀项目总览与架构地图。")

    print("\n## 命中知识\n")
    if grouped:
        for topic in sorted(grouped):
            print(f"### {topic}")
            for _score, doc in grouped[topic]:
                status = str(doc.get("status") or "active")
                flag = "" if status == "active" else f" [{status}]"
                conf = str(doc.get("confidence") or "?")
                warn = " ⚠弱证据需复核" if conf == "low" else ""
                print(f"- [{doc.get('title')}]({doc.get('path')}){flag} · {conf}{warn}")
                refs = doc.get("code_refs") or []
                if refs:
                    print(f"    code_refs: {', '.join(str(ref) for ref in refs[:6])}")
            print("")
    else:
        print("- 未命中已沉淀知识；可能是新领域，完成后记得用 kb.py update 捕获。\n")

    if code_hits:
        print("## 相关代码知识（按需求里的路径反查）\n")
        for hint, page in code_hits:
            print(f"- {hint} → [{page.get('title')}]({page.get('path')}) · {page.get('confidence') or '?'}")
        print("")

    if all_refs:
        print("## 建议直接读的代码\n")
        for ref in all_refs:
            print(f"- {ref}")
        print("")
    print("> 这是地图不是手册：以上是认知与回码指针，代码细节请打开 code_refs 现读。")
    return 0


def command_stale(args: argparse.Namespace) -> int:
    paths = paths_for(Path(args.root))
    ensure_initialized(paths)
    root = paths["root"]
    git = is_git_repo(root)
    today_date = dt.date.today()
    issues: list[str] = []

    for article in iter_articles(paths):
        doc = parse_article(article, paths["wiki"])
        if doc.get("kind") == "archive":
            continue
        rel = relative(article, root)
        code_refs = doc.get("code_refs") or []
        status = str(doc.get("status") or "active")

        missing: list[str] = []
        existing: list[str] = []
        for ref in code_refs if isinstance(code_refs, list) else []:
            target = resolve_code_ref(str(ref), root)
            if target is None:
                continue
            normalized = normalize_code_ref_target(str(ref))
            if target.exists():
                existing.append(normalized)
            else:
                missing.append(normalized)
        if missing:
            issues.append(
                format_issue(
                    rel,
                    f"引用代码已不存在: {', '.join(missing)}",
                    "代码被删除或迁移，页面很可能描述了旧实现。",
                    "重读现状并更新 code_refs，或把 status 标记为 superseded / deprecated。",
                )
            )
        if git and existing:
            since = doc.get("verified_at") or doc.get("updated")
            since_date = parse_iso_date(str(since))
            if since_date:
                log = run_git(
                    root,
                    ["log", f"--since={since_date.isoformat()}", "--pretty=format:%h", "--", *existing],
                )
                changes = [line for line in log.stdout.splitlines() if line.strip()]
                if changes:
                    issues.append(
                        format_issue(
                            rel,
                            f"引用代码自 {since_date.isoformat()} 起改动 {len(changes)} 次",
                            "知识可能落后于代码实现。",
                            "重读 code_refs 校准页面；仍成立就更新 verified_at，否则降置信度或标 stale。",
                        )
                    )
        stale_superseded = superseded_issue(rel, doc)
        if stale_superseded:
            issues.append(stale_superseded)
        confidence = str(doc.get("confidence") or "")
        if confidence == "high":
            ref_date = parse_iso_date(str(doc.get("verified_at") or "")) or parse_iso_date(
                str(doc.get("updated") or "")
            )
            if ref_date and (today_date - ref_date).days > args.max_age_days:
                issues.append(
                    format_issue(
                        rel,
                        f"高置信知识超过 {args.max_age_days} 天未复核",
                        "知识可能已落后于代码，或适用场景已消失。",
                        "重读 code_refs 校准页面；仍成立就更新 verified_at，否则降置信度或标 stale。",
                    )
                )

    issues = list(dict.fromkeys(issues))
    if not issues:
        print("过时检查通过：暂无明显需要复核的页面。")
        return 0
    print("过时复核候选（WHAT / WHY / HOW）:")
    for issue in issues:
        print(f"- {issue}")
    return 1 if args.strict else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="kb", description="项目知识库工作区工具")
    parser.add_argument("--root", dest="global_root", default=None, help="项目根目录，默认当前目录")
    subparsers = parser.add_subparsers(dest="command", required=True)

    def add_root(subparser: argparse.ArgumentParser) -> None:
        subparser.add_argument("--root", default=None, help="项目根目录，默认当前目录")

    setup = subparsers.add_parser("setup", aliases=["init"], help="初始化项目知识库")
    add_root(setup)
    setup.add_argument("--git-history", action="store_true", help="从 git log 生成项目考古候选知识页")
    setup.add_argument("--git-limit", type=int, default=1000, help="git 历史扫描提交数上限")
    setup.add_argument("--git-since", help="仅扫描该日期之后的 git 历史，例如 2023-01-01")
    setup.add_argument("--force-git-history", action="store_true", help="覆盖已存在的 git 考古候选知识页")
    setup.set_defaults(func=command_setup)

    ingest = subparsers.add_parser("ingest", help="收录原始资料到 raw/")
    add_root(ingest)
    ingest.add_argument("source", nargs="?", help="资料路径或 URL")
    ingest.add_argument("--text", help="内联资料文本")
    ingest.add_argument("--title", help="资料标题")
    ingest.add_argument("--topic", help="主题目录")
    ingest.add_argument("--slug", help="文件名 slug")
    ingest.add_argument("--published", help="发布日期")
    ingest.add_argument("--kind", choices=sorted(KNOWLEDGE_TYPES), default="guideline", help="草稿知识类型")
    ingest.add_argument("--scope", default="project", help="草稿作用域")
    ingest.add_argument("--confidence", choices=sorted(CONFIDENCE_VALUES), default="medium", help="草稿置信度")
    ingest.add_argument("--draft", action="store_true", help="创建 wiki 草稿文章")
    ingest.add_argument("--date-prefix", action=argparse.BooleanOptionalAction, default=True)
    ingest.set_defaults(func=command_ingest)

    git_scan = subparsers.add_parser("git-scan", help="从 git log 生成项目考古候选知识页")
    add_root(git_scan)
    git_scan.add_argument("--limit", type=int, default=1000, help="git 历史扫描提交数上限")
    git_scan.add_argument("--since", help="仅扫描该日期之后的 git 历史，例如 2023-01-01")
    git_scan.add_argument("--force", action="store_true", help="覆盖已存在的 git 考古候选知识页")
    git_scan.set_defaults(func=command_git_scan)

    index = subparsers.add_parser("index", help="重建 wiki/index.md 和各主题 catalog.md")
    add_root(index)
    index.add_argument("--no-log", action="store_true")
    index.set_defaults(func=command_index)

    query = subparsers.add_parser("query", help="搜索 wiki 文章")
    add_root(query)
    query.add_argument("query", help="查询问题")
    query.add_argument("--limit", type=int, default=5)
    query.add_argument("--json", action="store_true")
    query.set_defaults(func=command_query)

    brief = subparsers.add_parser("brief", help="按需求生成任务上下文包（地图 + 命中知识 + 回码指针）")
    add_root(brief)
    brief.add_argument("requirement", help="开发需求或问题")
    brief.add_argument("--per-topic", type=int, default=3, help="每个主题最多列出的命中条数")
    brief.add_argument("--json", action="store_true")
    brief.set_defaults(func=command_brief)

    whoknows = subparsers.add_parser("whoknows", help="反查：哪些 wiki 页引用了某个代码路径")
    add_root(whoknows)
    whoknows.add_argument("path", help="项目根目录相对的文件或目录路径")
    whoknows.add_argument("--json", action="store_true")
    whoknows.set_defaults(func=command_whoknows)

    stale = subparsers.add_parser("stale", help="按代码漂移与引用新鲜度生成过时复核候选")
    add_root(stale)
    stale.add_argument("--max-age-days", type=int, default=180, help="高置信知识未复核的阈值天数")
    stale.add_argument("--strict", action="store_true", help="存在复核候选时返回非零退出码")
    stale.set_defaults(func=command_stale)

    lint = subparsers.add_parser("lint", help="检查知识库健康度")
    add_root(lint)
    lint.add_argument("--fix", action="store_true", help="重建索引与 catalog（唯一的确定性修复）")
    lint.add_argument("--strict", action="store_true", help="存在问题时返回非零退出码")
    lint.set_defaults(func=command_lint)

    status = subparsers.add_parser("status", help="显示知识库状态")
    add_root(status)
    status.set_defaults(func=command_status)

    archive = subparsers.add_parser("archive", help="把答案归档到 wiki/")
    add_root(archive)
    archive.add_argument("--title", required=True, help="归档标题")
    archive.add_argument("--topic", help="主题目录")
    archive.add_argument("--slug", help="文件名 slug")
    archive.add_argument("--sources", help="来源说明或 wiki 链接")
    archive.add_argument("--overview", help="概览")
    archive.add_argument("--confidence", choices=sorted(CONFIDENCE_VALUES), default="medium", help="归档置信度")
    archive.add_argument("--text", help="归档正文")
    archive.set_defaults(func=command_archive)

    update = subparsers.add_parser("update", help="生成知识更新提案，不直接写文件")
    add_root(update)
    update.add_argument("--title", required=True, help="知识标题")
    update.add_argument("--topic", help="目标主题")
    update.add_argument("--slug", help="目标文件名 slug")
    update.add_argument("--target", help="明确的目标 wiki 路径")
    update.add_argument("--kind", choices=sorted(KNOWLEDGE_TYPES), default="guideline", help="知识类型")
    update.add_argument("--scope", default="project", help="作用域")
    update.add_argument("--confidence", choices=sorted(CONFIDENCE_VALUES), default="medium", help="建议置信度")
    update.add_argument("--code-ref", action="append", default=[], help="项目根目录相对源码文件或目录，可多次传入")
    update.add_argument("--reason", help="为什么写")
    update.add_argument("--evidence", help="依据什么")
    update.add_argument("--not-elsewhere", dest="not_elsewhere", help="为什么不是别处")
    update.add_argument("--text", help="提案依据正文")
    update.set_defaults(func=command_update)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "root", None) is None:
        args.root = args.global_root or "."
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
