# /report 首次进入 3 秒空白 — 性能诊断与修复（2026-12-01）

## 0. TL;DR

**3 秒空白 = 后端等待，前端无罪。** owner 在 2026-12-01 10:17:47 进入 `/report` 时，
`order-logs` 请求在服务端滞留 **3.214s**（nginx `request_time == upstream_response_time`，
时间全部花在 uvicorn 进程内）；同一分钟内其他请求（含同为副本读的 `customers/active-names`
6ms、`deduction-logs` 23ms）都很快。路由 chunk 仅 28.8KB JS + 8.3KB CSS，nginx 静态
`request_time=0.000`——chunk 下载/解析可忽略。五端点 SQL 在主库 EXPLAIN 实测
**0.047–0.517ms**（order 表 94 行、零膨胀、缓冲命中 100%），数据库执行完全洗清。

慢的唯一来源：**只读副本（127.0.0.1:5433，Windows 服务 `postgresql-replica`）读路径上的
间歇性查询停顿**。日志窗口内 0.5–5.2s 离群值全部命中副本读端点（order-logs / stockout-logs /
stockin-logs / monthly_aggregated / unread-count / auth/me / api/health），且同一分钟内
其他副本端点照常 6–23ms → 病灶是**个别池内长寿命连接对应的副本 backend 阵发性停顿**，
不是整机、也不是副本实例整体卡死（新连接实测 100–230ms 全部正常；`pool_pre_ping` 的
`SELECT 1` 探测拦不住这种 backend——它能通过 ping，却在真实查询上停顿数秒）。现有防线
（1s probe + 3 次失败熔断 + 60s 冷却）只覆盖「检出」段，**查询级停顿不在任何保护范围内**，
这就是 3 秒空白的完整机制。

owner 执行交接清单主修复（重启副本，或禁用副本读路径）后，冷首屏 =
chunk(≈0–50ms) + order-logs(15–30ms) + 渲染，**远低于 1 秒目标**。

## 1. 症状与测量口径

- 症状：登录后**首次**进入 `/report` 空白约 3 秒；切走再回快——TanStack staleTime 30s +
  gcTime 5min + 后端 Redis 30s + L1 10s，之后全部缓存命中。
- 流量口径：报表流量全在 **443 SSL 日志**（`logs/nginx-access-ssl.log*`，用户从
  `https://192.168.0.95` 进）；3000 端口 HTTP 块只有本地探针/421/301 噪音。
- 生产库操作全部只读（SELECT / EXPLAIN），凭据经 PGPASSFILE 提供。

## 2. 时间分解表（解释 owner 的 3 秒）

owner 实际会话（SSL 日志 2026-12-01 10:17，192.168.0.149，Chrome/Win）：

| 时刻 | 事件 | 耗时 | 说明 |
|------|------|------|------|
| 10:17:47 | 点击「报表流水」，chunk `ReportView-*.js`(28.8KB)+CSS(8.3KB) 下载+解析+挂载 | ≈0–50ms | nginx 静态 `request_time=0.000`；本机局域网 |
| 10:17:47 | 页面工具条+表格骨架屏**已可见**；并发发出 `active-names`(6ms) 与 `order-logs` | — | ReportView 无 enabled 门槛，进路由即查 |
| 10:17:47→50 | `order-logs?page=1&per_page=20` 服务端滞留 | **3.214s** | **空白主体：等待后端** |
| 10:17:50 | 数据到达，表格渲染 | ≈10ms | — |
| 10:17:52 | 切「抵扣」tab：`deduction-logs` | 0.023s | 同分钟内副本端点也快 → 非整机卡 |
| 10:17:57 | 切「出货」tab：`stockout-logs` | **5.203s** | 第二次停顿，同机制 |

全量分布（SSL 日志全窗口 n=249 条报表请求）：

| 端点 | n | 中位 | 最大 | >1s 条数 |
|------|---|------|------|----------|
| order-logs | 162 | 16ms | 4838ms | 7 |
| stockout-logs | 45 | 14ms | 5203ms | 1 |
| stockin-logs | 22 | 14ms | 5257ms | 1 |
| return-logs | 8 | 16ms | 727ms | 0 |
| deduction-logs | 12 | 14ms | 206ms | 0 |

同受影响面的旁证（同日志）：`/api/health` 5.04s（即 prod_runner 日志
`健康检查失败: TimeoutError` 的来源）、`unread-count` 3.27s/3.14s、
`monthly_aggregated` 2589ms（/purchase-plan）、`auth/me` 0.880s。

## 3. 候选成因裁决（先验假设逐项实测）

| 候选成因 | 实测证据 | 裁决 |
|----------|----------|------|
| 路由 chunk 下载/解析 | chunk 28.8KB；nginx 静态 rt=0.000；同日志其他 chunk 均 rt=0.000 | **排除** |
| 后端 SQL 慢/缺索引 | EXPLAIN (ANALYZE) 主库：order-logs data 0.517ms、qty 0.047ms、stockout 0.176ms；order 表 94 行、n_dead_tup≈0、heap 命中率 100% | **排除**（不需要新索引） |
| 渲染阻塞 | ReportView 挂载即渲染工具条+骨架屏（代码路径无 await 阻塞；守卫无 API 等待） | **排除** |
| 冷缓存首请求 | 冷查询当下实测 6/6 全 18–19ms；慢发值全部来自日志历史 | **部分成立**：慢的不是「冷」，是「落在坏副本连接上」 |
| 副本实例整体卡死 | replica_lag_task 全上午 `回放延迟正常: 0s`；本会话 psql 新连接 ×5 全部 100–230ms 正常 | **排除**（是池内个别连接级病灶） |
| 机器级进程创建病态 | （诊断中途一度误判）修正测量方法后主/副本新连接均 100ms 级 | **排除**（测量假象，见 §6） |

## 4. 「空白」的精确含义

**不是整页白屏。** 路由 chunk 挂载后工具条（标题/tab/筛选器）与表格加载骨架立即渲染，
「空白 3 秒」实际是**表格内容区处于加载态**（`ReportTable` 的 `加载中…` 空态 + PrimeVue
骨架）。这一点很关键：修后端等待即可，前端无骨架/缓存可调——骨架已即时出现，
数据一到即渲染。owner 复测时请留意工具条是否一直在（若整页白屏含工具条也消失，
请告知，那指向另一路径）。

## 5. 根因链（按证据强度排序）

1. **【实测】报表五端点全部走 `get_async_read_db` → 127.0.0.1:5433 只读副本**（report.py:14）。
2. **【实测】副本池内长寿命连接的 backend 阵发性停顿**：同分钟内「同一批副本端点」快慢混杂
   （10:17:46 `stock/inventory` 17ms 快 → 10:17:50 `order-logs` 3214ms 慢 → 10:17:52
   `deduction-logs` 23ms 快）；副本新连接 ×5 全部 100–230ms 正常；replica_lag_task（每次
   全新 asyncpg 连接）全上午秒级成功。→ 停顿绑定**特定池内连接**，而非实例/机器。
3. **【实测】现有防线不覆盖查询段**：熔断只数「检出失败」（probe `SELECT 1` 1s 超时），
   探测通过后真实查询停顿 3–5s 无任何计数/告警/降级——当天全部慢请求仅对应 1 条
   `只读副本连接不可用（1.0s）` 告警。
4. **【环境事实】副本 restartpoint 写盘尖峰**（sync 最长 6.2s、total 25.3s；与主库 checkpoint、
   备份等共享一块 SSD）是可疑的物理诱因，与停顿时刻不严格对齐——作为背景写入，不下断言。
5. **【实测】当前规模下副本读的收益为零**：order 94 行，主库全量读 15–30ms、EXPLAIN 0.5ms，
   副本池反而把 20 个端点模块（dashboard/stock/customer/order/purchase-plan…）暴露在这类停顿下。

## 6. 测量方法论勘误（诊断过程自纠，供后继者避坑）

诊断中途一度得出「副本查询黑洞 90s+」「主库新连接挂 15–120s」「机器级 backend spawn 病态」
的**错误结论**，根因是测量方法缺陷：PGPASSFILE 只配了 `localhost:5432` 条目，后续改用
`-h 127.0.0.1` / `-p 5433` 连接时 pgpass 不匹配 → **libpq 进入交互式密码提示 → 无终端
环境下表现为「永远挂住」**。修正 pgpass（补 5433 条目）并统一 `-h localhost` 后重测：
主库 ×3 与副本 ×5 新连接全部 100–230ms 正常，错误结论全部撤回。
**教训已回写 `docs/agents/pitfalls.md`。**「psql 挂住 ≠ 服务器挂」——连接类「悬挂」必须先
排除客户端侧交互提示/超时口径，再下服务器故障结论。

## 7. 修复方案（按确诊根因，不预设）

### F1【主修复·owner 操作】副本路径二选一

| 选项 | 操作 | 适用 |
|------|------|------|
| A. 禁用副本读路径（**推荐**） | `.env` 中 `ASYNC_DATABASE_REPLICA_URL=` 置空 → 重启 erp-prod。零代码、即时生效、可随时回滚 | 接受「读全走主库」——当前规模主库 15–30ms 全量扛得住（EXPLAIN 0.5ms 实测） |
| B. 重启副本 | `nssm restart postgresql-replica`（需提权）→ 清掉池外坏 backend 源头；保留读写分离 | 想保留副本架构；接受阵发停顿可能复发（副本 10-01 旧案+本次，属复发性问题） |

两案均无需迁移、无数据风险；回滚 = 还原 env / 再次 restart。

### F2【代码·本任务】副本探测超时 1.0s → 0.3s

`fastapi_app/core/database.py` `_READ_REPLICA_CHECKOUT_TIMEOUT`。
实测依据：健康副本往返 ms 级（app 路径冷查询 18ms、psql 100–230ms 含 TLS/认证），
`CACHE_TIMEOUT=0.3` 对 Redis ms 级操作的同款取值先例；副本亚健康时每发检出失败请求
从 1.0s 降到 0.3s，熔断也 3 倍速打开。守护测试断言预算值 0.3。

### F3【代码·本任务】副本查询健康度纳入告警链

`replica_lag_task` 现有链路只盯 WAL 回放延迟（本例全程 `回放延迟正常: 0s`，对用户可见的
查询停顿完全盲）。本次给它的副本探测加**查询耗时测量与告警**（阈值常量，超阈值 warning），
让「副本查询亚健康」第一次有日志信号。

### 明确不做（附不做理由）

- **不新增索引**：EXPLAIN 0.047–0.517ms，94 行表加索引纯开销。
- **不改前端**：chunk/骨架屏/守卫全部被测量洗清；3 秒 100% 是后端等待。
- **不加 statement_timeout 强杀副本查询**：会把「慢几秒但成功」变成「2s 后 500 报错」，
  UX 净退化，未经 owner 拍板不做。

## 8. 修复前后对比口径（复测方法）

```bash
# 1) 冷查询（unique product 参数绕过 Redis/L1/TanStack 缓存）
for i in 1 2 3 4 5 6; do curl -sk -w "%{time_total}s\n" -o /dev/null \
  -H "Authorization: Bearer <诊断token>" \
  "https://127.0.0.1/api/v1/reports/order-logs?page=1&per_page=20&product=probe$RANDOM"; done
# 修复前基线（健康窗口）：18-19ms ×6 —— 停顿是阵发的，修复前后对比请多轮重复
# 2) SSL 日志增量对比：grep order-logs，看新增条目的 request_time 分布与 >1s 条数
```

修复后验收标准：连续多轮冷查询 p95 < 300ms 且无 >1s 样本；owner 真机冷首屏 < 1s
（本次测量方法学的浏览器级分段在验收时用 DevTools 实测记录）。

## 9. 回滚路径

- F1-A：恢复 `.env` 的 `ASYNC_DATABASE_REPLICA_URL` 原值 → 重启 erp-prod。
- F1-B：副本已重启即已回滚完成（restart 本身无状态变更）。
- F2/F3：`git revert` 单提交即回滚（各自独立提交）。

## 10. owner 核验清单（按序执行）

> **执行记录（2026-12-01 13:11 更新）**：owner 已拍板 **F1-A**；`.env` 的
> `ASYNC_DATABASE_REPLICA_URL` 已置空（字节级定点替换，缩小 91 字节=恰为该行 URL 长度；
> 改前备份 `_ops/credentials/env_snapshots/.env.20261201_131134_pre_replica_disable.bak`，
> 回滚=用备份覆盖回 `.env` 再重启 erp-prod）。
> F2 已提交 `51991cb2`；F3 代码（replica_lag_task.py + 测试）随并行会话的
> `aa1aeb39 feat(mobile)` 入库（共享暂存区被其提交卷走，内容已验证、归属记于此说明，
> 不重写并行提交）；本报告+pitfalls 为 `09135c39`。
>
> **重启与复测（2026-12-01 13:20 起，全部实测）**：erp-prod 与 erp-arq 均已全新启动
> （13:20:10，5002 监听 PID 35316，prod_runner `ready:true`/`frontend_ok:true`）。
> 核验全绿：8 worker 各自打出「未配置只读副本，读取操作将使用主库」、
> 「只读副本引擎初始化成功」0 条、`处理失败/ImportError` 0 条、5433 ESTABLISHED=0。
> 新 arq 日志中的 `跳过延迟巡检` 确认巡检已按空 URL 跳过（启动交错期两条
> `QueryCanceledError` 来自旧进程关停窗口，非持续现象）。
>
> 复测（§8 口径，token 实测经 nginx 443）：
>
> | 场景 | 修复前（副本路径） | 修复后（主库路径） |
> |---|---|---|
> | 冷查询（缓存 miss）×8 | 阵发 0.5–5.2s，健康窗口 18–19ms | **27–48ms，确定性** |
> | stockout 冷查询 ×3 | 最大 5203ms（当日实测） | 24–30ms |
> | 热（缓存/池热） | 15–21ms | 17–21ms |
> | 多 worker 采样（每请求新连接）×8 | 未测（当时未做多 worker 采样） | 17–26ms，8/8 |
>
> 已知一次性残留：重启后**每个 worker 的首个请求**承担主库连接池冷启动
> （实测第一发 2.9s，属 pool init，之后确定性 ≤50ms；稳态运行期不出现）。
> 成功标准达成：冷缓存首次进入 = chunk(≈0–50ms) + API(≈30ms) + 渲染 ≈ 0.1s ≪ 1s。

1. ~~拍板 F1~~：已定 A。
2. **重启 erp-prod 使生效**（唯一剩余动作；提权）：
   - 前置护栏（§6.1-9/10）：`git status --porcelain` 干净、当前在 main
     （`git rev-parse --abbrev-ref HEAD`）；
   - 重启：桌面 ASCII 自提权 bat（`nssm restart erp-prod`）；
   - 重启后核验：`grep "未配置只读副本" logs/fastapi_*.log` 应出现、
     `grep "只读副本引擎初始化成功" logs/fastapi_*.log` 不应再有新条目；
     `grep "处理失败\|ImportError" logs/fastapi_*.log` 应无新增。
3. **复测**：§8 口径冷查询 ×6 + 真机冷首屏（预期 p95<300ms、真机 <1s）。
4. **门禁/评审**：F2/F3 聚焦 pytest(14 passed)+变异检查+ruff+mypy 全绿；推送前走
   `/open-code-review` 评审（等 owner 说「推送」）。
5. 无迁移、无前端 build。

## 11. 遗留与后续建议

- `logs/prod_runner.json` 健康判定与 `/api/health` 5s 慢记录：副本亚健康时 health 端点
  也走副本路径被拖慢，prod_runner 的健康检查会误报——F1 落地后观察是否消失。
- 副本本机的 421/双 nginx 问题与本次无关，未动。
- 若 owner 选 B 且停顿复发：下一档措施是给副本引擎加 `statement_timeout`（有 UX 代价，
  见 §7 明确不做清单）或干脆回退 A 案。
