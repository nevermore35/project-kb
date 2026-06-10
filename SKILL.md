---
name: project-kb
description: "Maintain a project-local Chinese knowledge base for software development. Use when the user mentions project-kb, 项目知识库, wiki knowledge, initializing a project knowledge base, ingesting sources, querying saved project knowledge, preparing development task context, checking code-related knowledge before edits, archiving useful answers, rebuilding indexes, linting, status checks, or stale knowledge review. Do not use for generic README writing, one-off notes, or unrelated documentation."
---

# Project KB

Maintain a Karpathy-style project knowledge base: `.kb/raw/` stores immutable sources, `.kb/wiki/` stores compiled knowledge that compounds over time. The skill itself stores workflow and tools only; each project owns its own knowledge.

Use the bundled CLI for deterministic work:

```bash
python3 <skill>/scripts/kb.py <command>
```

Resolve `<skill>` to this skill directory. Run commands from the target project root, or pass `--root <project-path>`.

## Project Routing

Prefer the current git root as the project root. If the user names a project path, use that path with `--root`. Never scan or mix unrelated projects unless the user explicitly asks for cross-project comparison.

Knowledge lives entirely under `.kb/`, so it never clutters the project root:

```text
.kb/raw/             # immutable source material
.kb/wiki/            # compiled knowledge pages
.kb/wiki/index.md    # generated global index
.kb/wiki/log.md      # append-only operation log
.kb/kb.config.yml    # project config (paths, extra_topics)
```

Search and reverse (code→page) indexes are built in memory at query time, never persisted. If a project sets custom paths in `.kb/kb.config.yml`, follow them; do not migrate user files.

## Commands

- Initialize: `python3 <skill>/scripts/kb.py setup`
- Initialize with git archaeology: `python3 <skill>/scripts/kb.py setup --git-history`
- Ingest source into raw: `python3 <skill>/scripts/kb.py ingest <source>`
- Search wiki: `python3 <skill>/scripts/kb.py query "<question>"`
- Development context brief: `python3 <skill>/scripts/kb.py brief "<request>"`
- Find pages related to code path: `python3 <skill>/scripts/kb.py whoknows <path>`
- Create update proposal: `python3 <skill>/scripts/kb.py update --title "<title>" --evidence "<evidence>"`
- Rebuild indexes: `python3 <skill>/scripts/kb.py index`
- Health check: `python3 <skill>/scripts/kb.py lint`
- Stale review: `python3 <skill>/scripts/kb.py stale`
- Status: `python3 <skill>/scripts/kb.py status`
- Archive answer: `python3 <skill>/scripts/kb.py archive --title "<title>"`

If query, brief, lint, stale, or status cannot find an initialized KB, tell the user to run setup first. Do not auto-create a KB for read-only requests.

## Development Flow

Use this flow when project knowledge can affect the code task:

1. Start with `brief "<request>"` to get the project map, relevant wiki pages, and `code_refs`.
2. Before editing a known file or directory, run `whoknows <path>` and read matching pages.
3. After implementation, if the work produced stable reusable knowledge, create an `update` proposal.
4. After confirmed wiki edits, run `index`; run `lint` when links or metadata may have changed.

`brief`, `query`, and `whoknows` never write files. Treat them as context retrieval before normal code inspection.

## Ingest And Compile

Ingest is always two steps:

1. Run `ingest <source>` to save the source under `.kb/raw/`.
2. Compile the new source into `.kb/wiki/`: merge into existing pages when it extends a concept, or create a new concept page when necessary.

Before compiling, read this skill's `assets/reference.md`, `.kb/wiki/index.md`, and only the relevant wiki pages. Prefer project KB evidence over model memory, but verify code-sensitive claims against the current code.

For what to write and what to keep out, follow the admission rules in `assets/reference.md` (the single source of truth; do not restate them elsewhere). Use `code_refs` to point back to source files instead of copying implementation detail.

After wiki edits, update `.kb/wiki/index.md`, topic catalogs, and `.kb/wiki/log.md` by running `index` and append any required operation log entry if the script did not do it.

## Query And Archive

For project knowledge questions:

1. Run `query "<question>"`.
2. Read `.kb/wiki/index.md`, matched topic catalogs, and only necessary full pages.
3. Answer in Chinese with project-root-relative wiki citations when useful.
4. If the KB is incomplete, say what is missing and then inspect code or sources as needed.

Plain queries do not write files. Only archive when the user explicitly asks to save the answer; archive pages land under `.kb/wiki/archives/`, are point-in-time snapshots, and should cite the wiki pages they used.

## Maintenance Rules

Read this skill's `assets/reference.md` for exact taxonomy, metadata, confidence, lifecycle, and stale-review rules. It is shared by all projects; per-project customization (e.g. extra topics) goes in `.kb/kb.config.yml`.

Keep `SKILL.md` lean. Do not load templates or the full CLI source unless editing the skill itself, debugging a command, or changing generated page formats.

When linting, deterministic fixes may be applied when requested; heuristic issues such as contradictions, stale claims, orphan pages, missing concepts, and questionable confidence should be reported rather than silently rewritten.
