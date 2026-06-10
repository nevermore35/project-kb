## Project Knowledge

本项目的知识库就是仓库里 `.kb/wiki/` 下的纯 Markdown（纯地图 + 回码指针）：只放业务/架构/链路认知，代码细节靠页内 `code_refs` 一跳回代码现读。它已随仓库提交，**任何成员/agent 都能直接读，不依赖任何脚本或工具**。把这里当地图，不把详细知识塞进本文件。

## 直接读知识库（零依赖，主路径）

- **入口**：先读 `.kb/wiki/index.md` 总览 → 命中主题进 `.kb/wiki/<主题>/`（有 `catalog.md` 先读它）→ 按需读完整页面。
- **改码前**：要动某文件/目录前，在知识库里搜该路径（如 `grep -rl "<路径>" .kb/wiki`），读命中页里的决策、坑与链路；页内 `code_refs` 指回源码。
- **wiki 不足时**：再查代码、日志、配置或数据，并说明知识缺口。

## 沉淀知识

- 开发完成、形成稳定可复用认知时（此刻刚被代码验证，置信度最高），把它写进对应 taxonomy 主题页：标 `confidence`，能定位源码时补 `code_refs`。
- 与现有页 code_refs 重叠时，优先合并进现有页，不新建重复页。
- 只沉淀 AI 难以从代码中稳定发现的信息；不抄命令清单与配置值。收录 README/架构总览类资料时，优先补全 `overview` 和 `architecture`——它们是阅读入口，别长期空着。

## 固定 taxonomy

五个顶层主题钉死，文章按概念自由命名：`overview`、`architecture`、`domain`、`integrations`、`practices`。知识"是什么形态"由 frontmatter 的 `type`（model/decision/guideline/pitfall/process）表达，不为形态另设目录。原始资料放 `.kb/raw/`，不可改写。

## 可选加速器：project-kb skill

> 装了 `project-kb` skill 的成员，可用它的 `brief` / `whoknows` / `update` / `stale` / `index` / `lint` 做语义检索、代码→页反查、提案与体检。**它的脚本在 skill 里、不在本仓库**，是便利层而非必需品——没装或找不到脚本时，直接按上面「直接读知识库」操作即可，不要因缺这个工具而停住。
