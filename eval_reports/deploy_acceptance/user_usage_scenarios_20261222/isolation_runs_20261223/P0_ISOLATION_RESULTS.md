# 本地 Ollama + Xinference 闭环 P0 隔离场景实测结果

> 日期：2026-12-23
> 环境：隔离实例 8016/8017/8018/8019/8020，独立临时 SQLite 状态库；Ollama 11434（qwen3:8b/qwen3:4b）、Xinference 9997（bge-m3 CPU）、DeepSeek Flash API。
> 范围：S01–S16 中当前本地可执行的 P0 场景；**双 vLLM + Xinference 纵向对比不在本轮**。
> 注意：测试状态库 `state_*.sqlite*` 为运行态文件，不进入 Git。

## 结果总表

| 场景 | 实测方式 | 实测结果 | 判定 / 上线决策 |
|---|---|---|---|
| S01 冷启动（部分） | 重启 8016 观察 boot→startup/health | API 进程 boot→startup 约 0.18s；Ollama 模型保持 warm，**模型冷加载未单独测** | 无法把 API 冷启动等同于模型冷启动；服务器阶段需测首次模型加载 |
| S02 单用户基线 | 8016 隔离实例，SQL + RAG 各 1 条 | 2/2 done；SQL e2e **61.108s**，RAG e2e **98.916s**；multi_agent 2/2 | 单用户可用但等待长；SQL/RAG/多 Agent 必须分任务定 SLA |
| S03 并发 5 | 8016，5 并发 SQL，深 300s | **5/5 done**；e2e P50 **126.394s** / P95 **195.671s**；queue_wait P50 83.219s | 5 并发可完成但 P95 接近 196s，只适合低并发演示 |
| S03 并发 20 | 8016，20 并发 SQL，深 300s | **7/20 done，13 timeout**；成功率 **35%**；e2e(done) P50 170.902s/P95 284.639s；queue_wait P50 148.544s | 本地 Ollama 闭环 **20 并发不可靠**；不拒绝请求、只能排队/超时 |
| S05 队列打满 | 8017，`CHATBI_MAX_QUEUE=1`，4 并发提交 | 4/4 返回 **HTTP 200**，queue_position 0/1/2；未出现 429/503 | SQLite 模式下没有在 API 层执行 max_queue 拒绝；上线前需要真正的队列上限/拒单策略或 MySQL 调度 |
| S06 持续压测 | 20 并发 SQL 300s 窗口（非长时浸泡） | 7/20 done、13 timeout；未采样完整显存/内存/温度趋势 | 仅算 300s 挤压窗口；正式持续浸泡压测与资源趋势采样未完成 |
| S07 长输入 | 8016，POST 2250 字问题 | **HTTP 400**：`问题过长（最多 2000 字），请精简后重试` | 输入长度护栏生效 |
| S08 LLM 挂 | 8018 指向不可达 `OLLAMA_URL` | health `degraded` / `llm: down`；任务 done 但 `source=SQL-FAIL`，回答“模型未返回 SQL，请稍后重试”；约 6.6s 返回 | 服务不崩溃、明确失败；不是自动降级到答案，需上线显示 degraded/重试 |
| S09 Embedding 挂 | 8019 指向不可达 `EMBED_BASE_URL` | health `degraded` / `embedding: down`；RAG 走 BM25 fallback 仍返回 4 条来源（约 13.7s）；SQL 仍返回 **2402.49**（约 13.1s） | SQL 独立可用，RAG 有词法降级但仍需明确告知降级；不能声称向量检索正常 |
| S10 DeepSeek 挂 | 8020 指向不可达 OpenAI/DeepSeek 端点，multi-agent=1 | health 仍 `ok`；SQL 任务提交后 **running 超过 60s 未结束** | **高风险**：health 不探测 DeepSeek，job 无界等待/重试；上线前必须补超时、熔断、失败降级 |
| S11 崩溃重启 | 停掉 8016 后同状态库重启 | 启动日志 `interrupted_jobs=7`；重启后状态：done 25 / error 7；health ok，queue_len 0；无卡 running/queued | 重启不会丢库，但中断任务直接标 error、不自动重放；需要明确重试/补偿策略 |
| S12 审核积压 | 8016 在 S02/S03 后检查 review_queue | pending **24** 条、review_events 24；无自动批准；health 仍 ok | 审审核不会自动放行；积压会增长，上线需监控/限流/人工排班 |
| S13 安全未鉴权 | 8016 本地直接访问 `/review.html` 与 `/api/review` | 未带令牌均 **HTTP 200** | 本地演示级：未开 RBAC/TLS/限流；生产必须 Nginx 鉴权/访问控制，不能直接暴露 |
| S14 配置/索引不一致 | 当前索引副本 + `EMBED_PROVIDER=ollama` dry-run | `mode=full`，`added=118`，未混用增量 | provider 不一致会触发全量重建（当前索引）检测有效；不建议生产手动绕开 |
| S15 临时回滚 | 复制索引到临时目录执行 `--rollback latest` | 返回 `status=rolled_back`，backup=`20261222_231053_qdrant`；生产索引未改动 | 临时副本回滚可用；生产原地回滚仍未演练，需单独批准 |
| 双 vLLM + Xinference 对比 | — | 未执行 | 明确排除，留待服务器阶段 |

## 关键结论

1. **当前本地 Ollama 闭环的能力边界**：单用户 SQL 约 61s、RAG 约 99s；5 并发 SQL 5/5 完成但 P95 约 196s；20 并发仅 7/20 完成、35% 成功率；因此当前版本适合低并发演示/验收，不适合 20+ 并发生产服务。
2. **故障边界**：LLM 挂了会优雅返回 SQL-FAIL；Embedding 挂了 health 明确 down，RAG 降级 BM25、SQL 独立可用；**DeepSeek 挂了 health 误报 ok 且任务长时间 running**，这是上线前必须修的风险。
3. **安全与队列**：本地 SQLite 模式未实现有效 max_queue 拒单，审核页/API 未鉴权；这些是本地演示边界，生产前必须补 Nginx 鉴权、限流和队列调度策略。
4. **重启/回滚**：重启不卡死，但中断任务直接 error，不回放；临时索引回滚可用，生产原地回滚未演练。
5. **与未来 vLLM 对比的方法学**：未来服务器版要用同一套 S01–S15 场景重跑，并记录硬件从 12GB/15GB 到 24GB/32GB 的差异；最好加同硬件 Ollama 对照，避免把硬件升级误归因给 vLLM。

## 本轮证据文件

- `s02_single_user.json`
- `s03_concurrency_5_sql.json`
- `s03_concurrency_20_sql.json`
- `s05_queue_full.json`
- `s07_s12_probe.json`
- `s08_dead_llm.json`
- `s09_dead_embedding_rag.json`
- `s09_dead_embedding_sql.json`
- `s10_deepseek_dead.json`
- 重启恢复日志：`8016` 启动日志（interrupted_jobs=7，重启后 done 25 / error 7）
- 临时回滚/配置检查：命令行输出见本报告 S14/S15
