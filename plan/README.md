# 开发计划归档

主工程中的开发计划、任务拆解、执行顺序和计划修订统一保存在本目录。计划不再只留在对话、截图或外部页面；范围或顺序发生变化时，先更新对应计划文档，再按新版本执行。

架构设计仍以 [`docs/architecture`](../docs/architecture/README.md) 为准。本目录保存执行计划及其验收任务，不复制架构文档。

## 当前计划

- [面向 ThinkReality VRX 硬件定制的 Quest 系统开发计划](2026-12-21-quest-system-development/README.md)
  - 2026-12-21 已批准。
  - 9 个阶段，62 项开发任务。
  - P0–P8 总览、任务依赖、阶段通过条件和整机验收标准。
  - 详细任务按 [P0–P2](2026-12-21-quest-system-development/p0-p2.md)、[P3–P6](2026-12-21-quest-system-development/p3-p6.md)、[P7–P8](2026-12-21-quest-system-development/p7-p8.md) 拆分。

## 目录约定

- 每份独立计划使用一个子目录，名称为 `YYYY-MM-DD-topic`。
- 子目录的 `README.md` 保存计划总览、状态、范围和验收顺序。
- 长计划按阶段拆成独立 Markdown 文档，并在总览中建立索引。
- 原批准内容保留；后续变化写明日期、原因和替代关系，避免覆盖历史决策。
