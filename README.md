# Project KB

一个智能体维护的**项目知识库工具**。在软件开发中，一次性的调查和修复容易遗忘。本工具帮助你在项目中积累、组织和复用开发知识，建立 Karpathy 风格的项目 wiki。

## 核心理念

- **两层存储**：`.kb/raw/` 保存不可变的原始资料；`.kb/wiki/` 保存经过整理的、互相交叉引用的知识页面
- **纯地图 + 回码指针**：知识库提供认知导航和结构认知，不复制代码细节；通过 `code_refs` 指针引导读者回到源码
- **智能体友好**：专为与 Claude 等 AI 助手协作设计，支持快速上下文提取和知识更新

## 快速开始

### 初始化知识库

```bash
python3 scripts/kb.py setup
```

或者从 git 历史中提取初始知识：

```bash
python3 scripts/kb.py setup --git-history
```

### 常用命令

| 命令 | 用途 |
|------|------|
| `ingest <source>` | 导入源资料（文档、日志、讨论等） |
| `query "<question>"` | 搜索知识库 |
| `brief "<request>"` | 获取项目地图 + 相关知识的上下文包 |
| `whoknows <path>` | 查询某个代码路径相关的知识 |
| `update --title "<title>" --evidence "<evidence>"` | 创建知识更新提案 |
| `index` | 重建索引 |
| `lint` | 健康检查 |
| `stale` | 检查过时知识 |
| `status` | 显示知识库状态 |
| `archive --title "<title>"` | 归档问答快照 |

## 知识库结构

```
.kb/
├── raw/                    # 原始资料（只读）
│   └── <sources>
├── wiki/                   # 维护的知识页面
│   ├── index.md           # 全局索引（自动生成）
│   ├── overview/          # 项目总览
│   ├── architecture/       # 系统结构
│   ├── domain/            # 业务概念
│   ├── integrations/      # 外部依赖
│   ├── practices/         # 团队规约和实践经验
│   ├── archives/          # 归档的问答快照
│   └── log.md             # 操作日志
└── kb.config.yml          # 项目配置
```

## 开发工作流

### 1. 任务开始：获取项目地图

```bash
python3 scripts/kb.py brief "需要实现什么功能"
```

返回项目地图 + 相关知识 + 代码指针。

### 2. 代码检查前：查询相关知识

```bash
python3 scripts/kb.py whoknows src/api/user.py
```

了解某块代码的背景和约定。

### 3. 任务结束：提议更新知识库

```bash
python3 scripts/kb.py update --title "用户认证流程" --evidence "task context"
```

如果你在任务中发现了稳定、可复用的知识，提议保存它。

### 4. 确认后：重建索引

```bash
python3 scripts/kb.py index
```

## 知识分类

知识按两个维度分类：

### 1. 内容主题（Taxonomy）

- **overview**：项目总览、技术栈、模块地图
- **architecture**：系统结构、数据流、组件、状态机、端到端链路
- **domain**：业务概念、术语、业务规则
- **integrations**：外部依赖、第三方服务、API 契约
- **practices**：团队规约、代码约定、排障路径、踩坑经验

### 2. 知识形态（Type）

- `model`：概念模型、数据模型
- `decision`：架构决策、技术方案
- `guideline`：代码规约、最佳实践
- `pitfall`：常见踩坑、反例
- `process`：流程、工作流

## 置信度 & 来源

每篇知识文章都包含：

- **confidence**：`low`（来自 git 历史）/ `medium`（单一文档）/ `high`（代码验证）
- **source_refs**：指向原始资料或其他 wiki 页面的链接
- **code_refs**：指向源代码路径的指针
- **verified_at**：最后验证日期，用于过时检查

## 过时治理

- 不硬删除知识：用 `status: superseded` 标记被替代的页面
- `kb stale` 自动检查代码漂移和长期未验证的知识
- 低置信知识在搜索中降权，但不被隐藏

## 目录

- [`SKILL.md`](SKILL.md) — 详细的工作流与命令文档
- [`assets/reference.md`](assets/reference.md) — 完整的规则和 taxonomy 定义
- [`scripts/kb.py`](scripts/kb.py) — CLI 实现
- [`scripts/test_kb.py`](scripts/test_kb.py) — 测试

## 适用场景

- 维护项目的技术决策和架构文档
- 记录团队约定、代码规约、踩坑经验
- 快速为新成员或新任务提供上下文
- 保留问题解决的思路和可复用方案
- 追踪知识的过时和演化

## 许可

本项目为开源工具，欢迎贡献和改进。
