# Changelog

## v3.5 — 2026-12-30

- 116 模型能力错误专项评测封盘：200 题独立留出集、199 有效；Base 83.9%、审核召回 80.65%、误报 7.19%、R1 最终 88.94%（+5.0pp）；选择性门漏错 16.13% 未达 5%，`MULTI_AGENT_RERUN` 保持关闭。
- 多 Agent 旁路复核：Planner / Supervisor（DeepSeek Flash）+ 本地 qwen3:8b/4b Executors + 确定性检查；只审核不自答、不改原答案。
- README 重写：项目数字看板、工程能力地图、架构、评测、失败题、安全边界与复现命令。
- 安全加固：`start-tunnel.ps1` fail-closed（认证开启 + 强随机 token + token 不进 URL + `StrictHostKeyChecking=accept-new`）。
- 仓库版本清理：旧 `eval_reports`、`reports/archive` 与 `AGENTS.md` 移回本地，不再随当前版本发布；当前评测证据保留在 `eval_reports/modelcap/20261228/`。

## 历史版本

- v2.1 — 2026-12-24：第三方审计整改版（历史报告保留在本地归档，不在当前版本树）。
- v2.0 — 2026-12：多 Agent 旁路复核、多租户/IDOR、出网门禁、容器最小权限、索引原子写与发布门禁。
