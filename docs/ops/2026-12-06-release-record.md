# 上线发布记录 —— 2026-12-06

> 5 笔提交：`e622b6fd`（32 条缺陷）→ `208047c6`（6 条 Medium）→ `6a1f0103`（OCR 评审 1 High + 7 Medium）
> → `1be6224e`（pg_dump 断言 CI 修正）→ `bb8c2a5b`（filelock 30 条 CVE）。
> 起点 `811242aa`（生产原代码），终点 `bb8c2a5b`。
> 背景：2026-12-05 上线前全项目只读审计判定 **No-Go**（2 个 Blocker），修复后部署。
> 审计报告：`logs/_audit_2026-12-05/PRELAUNCH_AUDIT.md`；证据：`~/erp-audit-2026-12-05/`。

---

## 1. 部署结论

**部署成功，零错误。** 按 AGENTS.md §6.1-10 的固定顺序执行，每步验证后进下一步。

| 步骤 | 结果 | 验证依据（不信回显） |
|---|---|---|
| 0. 前置核查 | 工作区 `main` / clean / HEAD == 远端 main；今日 08:45 全量备份 `complete: true`（70 表、加密、有 checksum）；磁盘 621G 可用 | `git status --porcelain` 空 + 备份 meta |
| 1. 备份前端 dist | `backups/frontend-dist-20261206-140848`（360 文件，入口 `app-entry-B6zKiGtS.js`，buster v24） | 文件数 + 入口 hash |
| 2. `alembic upgrade head` | `pg_standalone_125` → `pg_standalone_130`，`rc=0` | `alembic current` == `heads` |
| 3. 重启 `erp-prod` | 5002 监听者 PID 4156 → **22000** | **PID CreationDate = 12/06/2026 14:12:02** |
| 4. `npm run build:atomic` | dist 入口 `app-entry-WxboeTm3.js`、buster **v25** | `curl` nginx 首页实测 |
| 5. 关键路径 | 健康端点 200；业务端点未认证 401；`/metrics` 401 | 只读 GET |

**部署后生产日志（14:1x–14:2x）零错误**：无 `ImportError` / `处理失败` / `UndefinedColumn` / `Traceback` / 死锁。
`prod_runner.json`：`ready: true`、`frontend_ok: true`、`workers: 8`。
`/api/health/ready`：`database: true, redis: true, restore_pending: false`。

---

## 2. 迁移逐条验证（只读 SELECT）

| 迁移 | 目标 | 生产实测 |
|---|---|---|
| 126 `finished_stock_remark_manage` | 权限行 | id=263，`code='finished_stock_remark_manage'`，`is_nav=f`；**`code IS NULL` 的行 0 条** |
| 127 `review_20261204_missing_indexes` | 3 个索引 | `idx_audit_created_id` / `idx_stockreturn_status_date` / `idx_purchase_order_source_ids_gin` 全部存在 |
| 128 `inventory_log_index_review` | 建复合 + 删 2 单列 | `idx_inventory_log_product_type` 存在；`ix_inventory_log_change_type` / `ix_inventory_log_product_id` 已删 |
| 129 `dpr_product_fk` | 清孤儿 + 加 FK | 孤儿 **0 条**（id=20033 的 `product_id` 置 NULL，产量 10000 保留）；`fk_dpr_product_id` `confdeltype=n`（SET NULL） |
| 130 `fk_ondelete_explicit` | 4 个 FK 改 RESTRICT | 全部 `confdeltype=r`；旧 `purchase_order_*_fkey` 3 个已删 |

**索引健康**：`indisvalid=false` **0 条**（4 个新索引全部 `indisvalid=t`）。
**表数**：73（未变）。

### 2.1 迁移 129 的不可逆数据变更（owner 已确认）

生产实测 1 条孤儿，owner 确认是测试数据后执行：

| 字段 | 值 |
|---|---|
| id | 20033 |
| product_id | 20860（指向不存在的产品） |
| product_name | **`测试`** |
| department | packaging |
| quantity | 10000 |
| production_date | 2026-10-08 |
| created_by | admin |

迁移把它置 NULL（不删行、保产量）。**`product_id=20860` 永久丢失**——但它本来就指向不存在的产品
（报表 `LEFT JOIN` 拿不到产品名），置 NULL 后语义等价（「未匹配到产品档案」是既有合法状态）。

### 2.2 待低峰补跑：`VALIDATE CONSTRAINT`

5 个 FK 当前 `convalidated=f`（`NOT VALID` 是刻意的：不扫存量、避免长锁）。
**不影响新写入正确性**，只是 DB 层兜底对存量未生效。命令见
[docs/runbooks/service-lifecycle.md](../runbooks/service-lifecycle.md) §6：

```sql
ALTER TABLE daily_production_record VALIDATE CONSTRAINT fk_dpr_product_id;
ALTER TABLE purchase_order VALIDATE CONSTRAINT fk_purchase_order_supplier;
ALTER TABLE purchase_order VALIDATE CONSTRAINT fk_purchase_order_customer;
ALTER TABLE purchase_order VALIDATE CONSTRAINT fk_purchase_order_created_by;
ALTER TABLE order_item     VALIDATE CONSTRAINT fk_order_item_product;
```

---

## 3. 加载的代码指纹（AGENTS.md §6.1-6 的主判据）

`prod_runner.json` 的 `started_at` 会骗人，用 pyc 字段指纹判定：

| 文件 | 指纹 | 结论 |
|---|---|---|
| `fastapi_app/services/backup/__pycache__/dump.cpython-313.pyc` | 含 `--exclude-extension` | B-01 修复已加载 |
| `utils/__pycache__/log_rotation.cpython-313.pyc` | 含 `LOG_PROTECT_PREFIXES` | M-16 修复已加载 |

**pyc mtime 的正确解读**（§6.1-6）：它给的是「这份代码被编译的时刻」，不是「本次进程的导入时刻」。
本次两个 pyc 的 mtime 分别是 12-05 16:18 与 12-06 01:57（我改代码的时间），早于重启时刻 14:12 ——
这**不能**证明进程加载了它们（CPython 只在源码比 pyc 新时才重编译）。真正的判据是**字段指纹存在**。

---

## 4. 本次修的缺陷（43 条中修 30 条）

| 级别 | 数量 | 编号 |
|---|---|---|
| Blocker | 2 | B-01 备份可还原性、B-02 破坏性 DDL 门禁可被下划线绕过 |
| High | 4 | H-01 加密开关口径、H-02 迁移 130 幂等、H-03 `silent403`、H-04 恒真假测试 |
| Medium | 24 | M-01/02/03/05/06/07/08/09/10/11/12/13/14/15/16/17/18/19/20/22/23/24/25 + OCR 的 A-1/A-2/A-3/B-1/B-2/B-3/B-4/C-1/C-2/C-3/C-4/C-5 |

**未修 9 条**（owner 裁决或需运维操作）：M-04（生产实测推翻原判断，pending 1 张 / BOM 0 行，
加 LIMIT 收益为零而分批会改计数语义 → 只把判断依据与重评触发条件写进注释）、
M-21（Redis 凭据在 NSSM 参数、`nssm get` 非提权可读，需重启服务故交 owner，
步骤见 `logs/_audit_2026-12-05/M21_REDIS_CREDENTIAL_STEPS.md`）、
其余 7 条涉及业务口径裁决或删端点。

### 4.1 修复过程中我自己引入又修掉的 2 处（都比原缺陷更严重）

| 项 | 引入 | 发现 | 后果 |
|---|---|---|---|
| M-16 体积闸门扣掉受保护文件体积 | `e622b6fd` | OCR 批次 A（实跑复现） | 目录超上限 **44%**、未保护文件全部存活 |
| M-03 两步取锁破坏锁序 | `208047c6` | 自查（推演 AB-BA） | **AB-BA 死锁**（比原缺陷的孤儿更严重） |

两条都说明 **OCR 评审这一步是必要的**——AGENTS.md 铁律 4「新眼睛评审」确实拦住了东西。

---

## 5. CI 与依赖

| 项 | 结果 |
|---|---|
| CI run `47612347414`（`bb8c2a5b`） | **5 job 全 success**（lint / test / frontend / windows-verification / build） |
| 后端全量 pytest | 6798 passed / 59 skipped |
| 前端 vitest | 302 files / 2261 tests |
| pip-audit | 183 包 **0 漏洞** |
| `check_requirements_lock` | 7 个 tier 全通过 |

### 5.1 filelock 30 条 CVE（上游新披露，与本次代码改动无关）

12-05 审计时 pip-audit 是 183 包 0 漏洞；12-06 上游披露 30 条 CVE 全在 `filelock`：

| 版本 | 漏洞数 |
|---|---|
| 4.2.4（本机 venv 原值） | 30 |
| 4.2.9（`dev.lock` 原值） | 30（也修不了） |
| **4.3.0** | **0** |

**不需要 uv 重生 lock**：`check_requirements_lock` 的判据（2026-10-26 重写）只判
「`.txt` 声明的直接依赖是否被锁满足」，第 4 条明写「锁里多出的包（传递依赖）→ 默认不判定」。
`filelock` 是 `python-discovery` / `virtualenv` 的传递依赖、不在 `dev.txt` 声明。
hash 取自 PyPI 官方 JSON API，wheel 已实算校验一致。

生产代码**不直接 import filelock**（`grep` 零命中），运行时无影响。

---

## 6. 回滚锚点

| 层 | 回滚方式 | 备注 |
|---|---|---|
| 前端 | `cp -r backups/frontend-dist-20261206-140848/. frontend-vite/dist/` | `swap-dist.mjs` 不留副本，这是唯一锚点 |
| 后端 | `git checkout 811242aa` + `nssm restart erp-prod` | 必须先确认工作区 clean |
| 迁移 | `alembic downgrade` | ⚠️ **129 的 `product_id=NULL` 不可逆** |

---

## 7. 待办

1. **低峰补跑 5 条 `VALIDATE CONSTRAINT`**（§2.2）
2. **M-21 Redis 凭据**：步骤见 `M21_REDIS_CREDENTIAL_STEPS.md`
3. **M-04 重评触发条件**：pending 单超过 ~100 或 BOM 同步日志出现
   `BOM 同步影响采购单较多` warning 时，再按审计建议加 LIMIT + 分批
4. **`resolve_pg_tool` 在 Linux 选错 pg_dump**（见 pitfalls.md §21）—— 影响 CI 里
   真跑 dump/restore 的用例，属独立待办

---

## 8. 取证方式

全程记录命令与输出，证据在 `~/erp-audit-2026-12-05/evidence/`：
`alembic_upgrade.txt` / `alembic_preview.txt` / `post_migrate_verify.txt` /
`invalid_idx_check.txt` / `pre_deploy_check.txt` / `pip_audit_final.json` /
`ci_run6.json` / `pytest_filelock.*.log`；提权脚本在 `notes/_*.ps1`（可复现，含每条 SQL）。
