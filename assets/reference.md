# 项目知识库 · 详细规则

本项目使用智能体维护型知识库。`.kb/raw/` 保存不可变原始资料，`.kb/wiki/` 保存经过整理、合并和交叉引用的知识页面。定位是**纯地图 + 回码指针**：wiki 不存代码细节，靠 `code_refs` 把读者一跳送回代码。

> 本文件是 skill 自带的共享规则，所有项目通用，按需阅读，不要逐项目复制。项目级定制（如新增顶层主题）写在该项目的 `.kb/kb.config.yml`。

## 常驻习惯

- Knowledge Wiki First：遇到术语、边界、链路、排障路径不清时，先查 `.kb/wiki/index.md` 和主题 `catalog.md`，再查代码。
- Knowledge Capture & Update：分析中形成稳定、可复用的知识时，先提出更新提案；用户确认后再写回。
- Map, not Manual：知识库提供认知、导航和稳定经验，不搬运代码实现全文；代码细节打开 `code_refs` 现读。

## 布局

- `.kb/raw/`：由 `kb ingest` 收录的原始资料，只读不改。
- `.kb/wiki/`：智能体维护的知识文章。
- `.kb/wiki/index.md`：生成的全局索引。
- `.kb/wiki/<主题>/catalog.md`：生成的主题索引，每条知识一行摘要。
- `.kb/wiki/archives/`：归档的问答快照专用区，在固定 taxonomy 之外，lint 对其豁免。
- `.kb/wiki/log.md`：追加式操作日志，只记录写操作（收录、归档、索引）；查询和检查类命令不写日志。
- 检索索引与反向索引（code_ref → 引用它的 wiki 页）在 `query`/`brief`/`whoknows` 运行时**实时构建、不落盘**，永远反映磁盘真实状态。

## 两个分类维度（第一性）

知识有两个正交属性，分别用不同机制表达，不要混淆：

- **讲什么内容** → 由**目录主题**表达（固定 taxonomy，见下）。
- **是什么形态** → 由 frontmatter 的 `type` 表达：`model`/`decision`/`guideline`/`pitfall`/`process`。

所以"架构决策"是 `architecture` 主题下 `type: decision` 的文章，"踩坑"是相关主题下 `type: pitfall` 的文章——目录不再为形态单设 decisions/pitfalls。

## 固定 taxonomy（结构一致性）

- 顶层主题钉死，文章（叶子）仍按概念自由命名；保持一层目录。
- 五个标准主题：
  - `overview`：项目总览、技术栈、模块地图、运行入口指针（认知与指针，不抄命令清单与配置值）。
  - `architecture`：系统结构与数据/控制流——分层、模块边界、组件、数据模型与实体、状态机、端到端链路、跨模块调用、异步暗线；也容纳项目演化与代码热点等结构性认知。
  - `domain`：业务领域概念、术语表、业务规则。
  - `integrations`：外部依赖、第三方、API 契约。
  - `practices`：团队规约、代码约定、排障路径、踩坑与反例等可复用实践经验。
- 新知识只能落在上述主题里；确需新增顶层主题时，在 `.kb/kb.config.yml` 的 `extra_topics` 中声明，再使用。
- `architecture` 是回码骨架主题，文章应带 `code_refs`，否则 lint 报告。
- 地图骨架优先：`overview` 与 `architecture` 是 `brief` 每次加载的地图入口；收录 README/CLAUDE.md/架构总览类来源时优先产出或更新这两页，不要让骨架长期空着。

## 开发工作流命令

- `kb brief "<需求>"`：任务起步一键上下文包——项目地图（overview/architecture）+ 按主题分组的命中知识 + 按需求里路径反查的相关代码知识 + 建议直接读的 code_refs。`brief`/`query`/`whoknows` 是纯读操作，不写任何文件。
- `kb whoknows <路径>`：改某块代码前，反查哪些 wiki 页讲过它或它的上层目录。
- `kb stale`：按代码漂移（code_refs 失效 / git 改动）与引用新鲜度生成过时复核候选。

## 文章规则

- 只沉淀 AI 从代码、日志、配置或数据里难以稳定发现的信息。
- 允许沉淀五类知识（`type`）：`model`、`decision`、`guideline`、`pitfall`、`process`。
- 不沉淀纯实现细节、逐行代码说明、SQL 细节、配置值清单、一次性排查、临时讨论、证据不足的猜测。
- 优先把同一核心概念的新资料合并进已有文章；新资料引入独立概念时再创建新文章。
- 文件名按概念命名，不按资料标题机械命名。
- 每篇文章必须有 YAML metadata：`type`、`scope`、`confidence`、`description`、`updated`、`source_refs`。
- 生命周期字段（可选，缺省 `active`）：`status`（`active`/`stale`/`superseded`/`deprecated`）、`superseded_by`（替代页链接）、`verified_at`（最近一次对照代码验证的日期）、`verified_sha`（可选）。
- `source_refs` 保留指向 raw 文件或可信 wiki 页的相对链接。
- 能定位源码时，在 `code_refs` 写项目根目录相对路径，这是漂移检测与反向索引的基础。
- 新旧资料冲突时，在正文中标注分歧、来源和适用边界；相关概念之间维护 `相关` 链接。
- 修改 wiki 页面后运行 `kb index`。

## 置信度与入库渠道

- `confidence` 表证据强度（`low`/`medium`/`high`），不表重要性；参与检索排序，低置信仍可被召回但靠后并被标注"需复核"。
- 按来源渠道设默认置信度：git 考古 → `low`；外部单一文档 → `medium`；任务收尾捕获（刚被代码验证）→ `medium`~`high`；代码 + 测试 + 多来源交叉核对 → `high`。
- 提升置信度必须有更强证据；引用的代码被大改时应质疑并复核置信度。

## 过时治理

- 不硬删：知识被取代时把旧页 `status` 标 `superseded` 并补 `superseded_by`，保留历史；`superseded`/`deprecated` 在检索中降权。
- 代码漂移是首要过时信号：`code_refs` 失效、或自 `verified_at` 起被改动，都应触发复核（`kb stale`）。
- 高置信（`high`）知识长期未复核（`verified_at`/`updated` 久远）时列为复核候选；久未复核 ≠ 错，只复核不自动删。

## 主题与查询规则

- 一个资料可以更新多篇文章；更新会影响其他页面时要做级联更新。
- 落点遵循最小作用域原则：能写小范围就不写大范围。
- 归档页统一落在 `wiki/archives/`，是问答快照，不参与级联更新。
- 回答前先搜索 wiki，再阅读相关页面；优先使用知识库证据，不用模型记忆替代；证据不足时明确说明。
- 只有用户明确要求保存时才归档答案。

## 更新提案

用户没有明确授权写入时，先输出提案。每条提案必须说明：

- 为什么写：这条知识解决什么复用问题。
- 写到哪里：固定 taxonomy 里的目标主题（+ `type`）和文章。
- 依据什么：raw、wiki、代码、日志或对话证据。
- 为什么不是别处：排除其他落点的理由；若 code_refs 与现有页重叠，优先合并。
