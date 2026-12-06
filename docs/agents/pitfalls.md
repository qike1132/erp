# 分析方法与历史踩坑（按需阅读）

> 本文是 `AGENTS.md` §6 的外置细节：**动手分析本仓代码前读它**。
> 根文件只留"每次都要看见的"（红线、拓扑、门禁、运维护栏），分析方法的坑放这里。

## 1. 解析 Python 结构必须用 `ast`

导入关系、迁移依赖图、`__init__.py` 聚合等结构信息，**必须用 `ast` 解析**，不要用正则或 shell 文本匹配。

代价实例：曾因此得出「15 个迁移 head」「48 个端点模块未接线」两个**纯解析伪影**——真相是**单 head、零孤儿**。当时若据此动手"修"，会删掉正在用的模块。

## 2. 判断死代码要按全仓导入

不能只看是否被 `fastapi_app/api/v1/router.py` 直接引用——`backup/`、`purchase_center/` 等是通过 `__init__.py` 聚合接入的，直接引用看不到。判"没被引用"就删，等于删掉生产在用的端点。

## 3. 文档与报告的结论可能已过期

`deliverables/`、`*.md` 报告里的结论是**写作当时的快照**，可能早已失效（实例：某报告称 `utils.redis_cache` 不存在，实际它一直在被 `fastapi_app/main.py` 使用）。**以代码为准**，文档只作为线索。

## 4. 终端默认用 PowerShell 7（`pwsh`），不要用 5.1（`powershell.exe`）

2026-10-15 起本机已装 **PowerShell 7**（`C:\Program Files\PowerShell\7\pwsh.exe`，机器 PATH 已含；**新会话**可直接 `pwsh`，旧会话 PATH 未刷新需用绝对路径）。**默认一律用 `pwsh`**，除非明确指定、或目标脚本只兼容 5.1。

5.1 的坑（仅在被迫用 `powershell.exe` 时才需提防）：

- `-Encoding utf8` 会写 BOM；
- 没有 `Get-Content -AsByteStream`；
- 把内联 `if(){...}else{...}` 塞进字符串插值会触发 `MissingEndParenthesisInExpression`，并让**整段脚本一行都不执行**（静默！）——分步写、先赋值再输出；
- 无 BOM 的 UTF-8 中文脚本在**解析阶段**就 `ParserError`（见 §9 反面样本）。

## 5. git-bash 里 `python` 常常不在 PATH

`C:\Program Files\Git\bin\bash.exe` 环境下 `python` 通常不可见，钩子靠**绝对路径**兜底。写脚本给 agent 或钩子用时，别假设 PATH 里有 python。

## 6. `scripts/` 下一次性运维脚本的超长函数不是技术债

`scripts/check_function_length.py` 的默认扫描面是 `fastapi_app` + `server_manager` + 仓库根顶层 `.py`，**不含 `scripts/`**——故 `scripts/` 里的 >80 行函数不进质量门禁。这些多为一次性运维/诊断脚本（跑一次即弃），拆它们没有收益，反而增加改动面与回归风险。

- 2026-10-11 复核（`REVIEW-VERIFICATION.md` §2.7 ⑦）的处置：`scripts/prod_audit/**` 是**维护中的门禁框架**，11 条超长函数已全部拆到 ≤80 行；其余 17 条一次性脚本**按原样保留**（进 `check_function_length.py scripts` 的统计，但非门禁增量）。
- 别因为「看到超长函数」就去拆 `scripts/` 下的一次性脚本；要拆只拆 `prod_audit` 这类被持续维护的框架代码。
- 复核命令：`command .venv/Scripts/python.exe scripts/check_function_length.py scripts`。

## 7. 两种 pytest 假红形态（本机实测）

- **并发互撞**：`tests/conftest.py` 收尾 `DROP SCHEMA public CASCADE`，两进程共用同一测试库 `erp_system_test`。相隔 ~70s 重叠跑两次全量 → `8 failed / 7 errors`，报错 `asyncpg UniqueViolationError` 违反 `stock_out_stockout_no_key`、冲突值 `(stockout_no)=(SO-PERF-0000)`（来源 `tests/test_stock_routes.py` 硬编码 `f"SO-PERF-{i:04d}"`）。独占单跑即全绿。**全量 pytest 必须独占单实例**。
- **`--basetemp` 越界**：`fastapi_app/tasks/batch_tasks.py` 的 `ALLOWED_UPLOAD_DIRS = [tempfile.gettempdir(), <repo>/static/uploads]` + `realpath+commonpath` 守卫；把 `--basetemp` 指到 `%TEMP%` 之外 → `test_batch_tasks_semantics.py` 4 条必假红（默认 basetemp 下 5 passed）。
- 判别法：报错涉及**别的测试文件**的固定夹具值、或临时目录白名单守卫时，先怀疑跑法（并发 / 临时目录），而不是代码回归。

---

## 8. 路由表不是平的：`app.routes` 只有 13 条，业务路由在 `_IncludedRouter` 里

2026-10-12 实测。想「遍历 app 的路由表做点全局检查」时会踩：

```python
len(app.routes)                 # 13   ← 只有健康检查 / 静态挂载 / ws / 根
len(app.openapi()['paths'])     # 341  ← 真正的业务路由
```

业务路由被包在 **`_IncludedRouter`** 懒加载壳里（`vars()` 里有 `original_router` /
`include_context`）。壳本身**没有 `.path` / `.dependant` / `.routes`**，所以：

- 只扫 `app.routes` 顶层 → 得到空集合。**若据此写断言，测试会恒真**（这正是它危险的地方）。
- 正确遍历要同时展开 `.routes` 与 `_IncludedRouter.original_router.routes`。
- **展开后 `route.path` 不带 include 前缀**（前缀在匹配期拼），所以**不能靠路径识别端点**
  ——要么按尾段 `endswith` 比，要么只断言与路径无关的属性。

判别法：任何「扫全路由」的脚本，先打印 `len(app.routes)` 与 `len(app.openapi()['paths'])`
对一下；差一个数量级就是踩到了。同理，任何据此得出的「某端点不存在」结论都不可信。

---

## 9. 本机无法验证的改动（CI-only）必须先证实前提，别凭推断

2026-10-12。给 CI 的 test job 加了一步 `sudo apt-get install -y postgresql-client-18`
（理由：service 是 `postgres:18-alpine`，而 runner 自带的 `pg_dump` 是 16，大版本不匹配时
pg_dump 直接 abort）。**本机是 Windows，这一步没有任何本地验证手段**，我凭「PGDG 的包名
就叫 `postgresql-client-18`」推断它在 Ubuntu 24.04 的默认源里——实际不在：

```
E: Unable to locate package postgresql-client-18
```

runner 镜像**预装**了 16 的 PGDG 包（`pg_dump --version` 报 `16.15-1.pgdg24.04+2`），但
**没有留 PGDG 仓库配置**——「镜像里有这个二进制」不等于「apt 源里有这个包」。正解是先加
PGDG 源再装（`.github/workflows/ci-cd.yml` 该步注释 + 提交 `7ae03d14`）。

**判别法**：改动落在本机跑不了的地方（CI job、远端构建、容器内步骤）时，先问「这个前提我
能证实吗」——

- **能证实** → 去证实：先加一步只做探测（`apt-cache policy <pkg>` / `apt-cache search`，
  把结果打进日志），或先在分支上单跑一次该 workflow，确认前提成立再写安装步骤。
- **不能证实** → 在注释里写明「这是未经本地验证的推断」，并**预期第一次会红**、盯结果。

**同源的反面样本**（同一次会话更早）：重写 `logs/_run_pytest_elevated.ps1` 时把注释写成
中文，PS 5.1 解不了无 BOM 的 UTF-8 中文 → 脚本在**解析阶段**就 `ParserError` 退出；而我把
`Start-Process` 返回 0（「发起成功」）当成了「跑起来了」，白等好几轮才想到去验证脚本本身。
**「命令没报错」不等于「事情做了」。** 改工具脚本后，先用最小参数把它跑一遍再交给它干活。

---

## 10. 发布后浏览器仍跑旧代码 = Workbox SW 预缓存了 `index.html`

2026-10-14 实测。现象：`build:atomic` 已换 dist、nginx 确认在服务新入口、把那个 chunk 拉下来反编译也确认是新代码，**浏览器打开还是旧界面，且无痕也一样**。

**根因**：`vite.config.ts` 的 VitePWA 里 `globPatterns` 含 `html`，而 generateSW 的 `navigateFallback` 默认就是 `'index.html'`（`vite-plugin-pwa/dist/index.js`）⇒ 生成的 `sw.js` 里同时有 `precacheAndRoute([{url:"index.html",…}])` 和 `new NavigationRoute(createHandlerBoundToURL("index.html"))` ⇒ **SW 用预缓存的旧 index.html 应答所有导航**（含 `/report`），里面引用的还是旧入口 chunk ⇒ 整套旧代码。

**无痕为什么也不灵**：无痕 profile 的 SW 活到**该窗口组全部关闭**为止。只要那个无痕窗口在构建之前访问过本站，它就一直拿旧预缓存——刷新多少次都没用，这也是最容易把人带偏的地方（"无痕都旧，那肯定是服务器旧"）。

**判别顺序**（别再从"我的改动没生效"查起）：

1. **服务端先自证**：`curl -sk https://<host>/ | grep -oE 'assets/index-[A-Za-z0-9_-]+\.js'` 与 `frontend-vite/dist/index.html` 里的入口比对；再把该 chunk 拉下来 `grep` 新代码的指纹（如 `_g_date`）。服务器是新的 ⇒ 到此为止，**问题在浏览器**，别再翻构建配置。
2. **看浏览器实际加载了哪个 chunk**（Console）：`performance.getEntriesByType('resource').filter(r=>/ReportView-/.test(r.name)).map(r=>r.name.split('/').pop())` —— 输出旧 hash 即 SW/缓存供旧文件。
3. **清法**：关掉所有无痕窗口再开新的（最干净）／DevTools → Application → Service Workers → Unregister + Clear site data／`Ctrl+Shift+R`。

注：`index.html` 的响应头本就是 `Cache-Control: no-store`，**HTTP 缓存不背这个锅**；`/api/` 是 NetworkOnly，业务数据也不受影响——只有 HTML 这一层被 SW 拦了。

**已修**（2026-10-14，提交 `acaa11d7`）：`navigateFallback: null` + `globIgnores: ['**/index.html']`。**两个必须成对**，缺一即坏（只删预缓存 → NavigationRoute 绑到不存在的 URL，`createHandlerBoundToURL` 抛 `non-precached-url`；只关 navigateFallback → workbox 预缓存的 `directoryIndex` 默认 `index.html`，从根路径进站仍中招），理由见 `vite.config.ts` 该处注释。

⚠️ **但这条修复只对"下一个版本"生效**：已装旧 SW 的客户端仍要等浏览器自己去取新 `sw.js`，而 Chrome 对同一 SW 的字节级更新检查**最长 24h 节流**。所以**发布后短期内仍可能看到旧界面，别据此判定发布失败**——按上面三步先分清是服务端旧还是浏览器旧。

---

## 11. 并发会话提交时，工作区会短暂「看起来被回退」——那是 pre-commit 的 stash 窗口

2026-10-14 实测。本机常常多个会话同时改同一个工作区。当**另一个**会话执行 `git commit` 时，
它的 pre-commit 框架会打印 `[WARNING] Unstaged files detected`，把**所有未暂存改动**
（包括你这个会话正在写的文件）`git stash` 走，跑完门禁再 `Restore` 回来。

于是你会在几分钟内反复看到：刚写完的文件 `git status` 干净、内容退回 HEAD 版本，过一会儿又全回来。
**这不是别人回退你的活，是提交钩子的正常时序。** 本次会话因此在 stock-return / components/ui 上
误判过一次，重写了两遍文件。

判别与对策：

- 提交输出里出现 `Stashing unstaged files to …patch*` / `Restored changes from …`，或 `git stash list` 临时多一条又消失，即为该窗口。
- **窗口内不要下结论、不要重写文件、更别用 `git checkout`/`git stash` 去"救"**——等它 pop 回来再核对。
- 这与 `AGENTS.md` §6.1-5「看到陌生改动先问，别 stash/回退」同源：**并发工作区里，git 命令本身也是并发写者。**

---

## 12. 清理「死代码」时，前缀 grep 会命中夹在中间的**活**名字

2026-10-16 实测（server_manager v5.40）：删 `app.py` 里「零引用 Redis 转发」时，
用 `grep -E "_start_redis_via_service|_start_redis_process"` 挑名字。这两个确实是死转发，
但**夹在它们中间、同样以 `_start_redis` 开头的 `_start_redis()` 是活转发** ——
它在 `_start_services_flow`（启动生产服务）里有真实调用点，被一并删掉。
后果：点「启动服务」必崩 `AttributeError: '_start_redis'`（生产启动流程 100% 失效）。

正解：**逐个名字**统计调用点，且用词边界锚定，别用一串 `|` 前缀模式一把梭：

```bash
for n in _start_redis _get_env_value _redis_ping; do
  grep -rn "self\.$n\b" --include="*.py" server_manager/ tests/ | grep -v "def $n"
done
```

`_start_redis\b` 的词边界让 `_start_redis_via_service` 不再误配；逐个跑才能看出谁活谁死。
（本次同批 9 个转发里只有这 1 个是活的——**前缀越接近，越容易漏**。）

## 13. 换 API 前先确认被调用对象的**类型**有没有那方法

同次事故的第二半：为绕开系统代理，把探测从裸 `urllib.request.urlopen` 换成
`_HTTP_DIRECT.urlopen(...)`。`_HTTP_DIRECT` 是 `build_opener(ProxyHandler({}))` 的产物，
类型 `OpenerDirector`——它**只有 `.open`，没有 `.urlopen`**（native urlopen 与 opener 实例
的 API 不同名）。探测每次必抛 `AttributeError`，又被外层 `except Exception` 吞掉，
表现成「30 次探测全失败 → 杀掉已 startup complete 的健康后端」。

正解：调用前先证方法存在，或直接用 `.open`（同仓 `hosting_view.py:87` 用的正是 `.open，
照抄即可）。**被 `except` 吞掉的异常不会消失，只会变成更贵的行为缺陷。**

## 14. 「停止被依赖方」必须查 SCM 运行态依赖，不只看声明表顺序

2026-10-16 实机：点「重启」后 `erp-redis-broker` 停机报 1051「停止控制被发送到其他
正在运行的服务所依赖的服务」、20s 超时仍 RUNNING，随后启动阶段照常执行，arq 重连
6380 把 broker 永久钉死（自锁）。

根因是 v5.35 那次「修复」留下的 `_SVC_REVERSE = reversed(_SVC_ALL)`：`_SVC_ALL` 是
**启动序**（被依赖者最后起），字面逆序后被依赖的 broker 变成**第一个停**，而此刻
`erp-arq` 仍在 RUNNING 且持有到 6380 的 ESTABLISHED 连接（`sc enumdepend
erp-redis-broker` 的唯一依赖方就是它）。SCM 拒停合法，代码却不看停机终态继续启动。

两条通用规则：

- 停机序必须按依赖图**逆拓扑**推导（`_SVC_DEPENDS` → 依赖方在前），不能用字面逆序顶替——字面逆序只在「数组本身就是拓扑序」时恰好正确，混入解耦服务即失效。
- **停机阶段失败必须中止后续启动**。「仍继续启动」把可恢复的单次失败变成自锁循环：启动让依赖方重新连上被依赖者，下一次停机同样被拒。停机原语（`_stop_service_sync`）已如实返回终态，消费方必须判 `'STOPPED' not in state` 并 `break`。

判定手法：`sc enumdepend <服务>` 看**真实**依赖方，`psutil` 查谁持着连向该服务端口的 ESTABLISHED —— 两者都指向 arq，才敢下结论。

## 15. 父进程按 UTF-8 解码子进程 stderr，中文比对串恒不命中（自检因此「恒红」）

2026-10-21 实测。现象很迷惑：`python scripts/_selftest_gate.py` 在**干净树**上 exit 1，红的只有
两条「对语法错误文件发出 WARN」，其余全绿——看起来像"个别用例过时了"，实际是解码前提整个坏了。

**根因**：`run()` 传 `encoding="utf-8"`，但子脚本只包装了自己的 **stdout**（`sys.stdout = io.TextIOWrapper(...)`），
**stderr 仍是默认码页**（本机 cp936）。断言写的是 `"解析失败" in err` → UTF-8 解码 cp936 字节得乱码 → 恒 False。
单独跑子进程用肉眼看，WARN 明明在，于是人开始怀疑 checker 坏了，方向全偏。

**通用形态**：跨进程比对的字符串里有中文（或任何非 ASCII），而两端编码口径不一致。比对纯 ASCII 的
断言（`"WARN"` / `"REGRESS"` / `"[FAIL]"`）不受影响——这正是"只有部分用例在红"的由来，也是最容易被
误判成"个别用例过时"的信号：**同一批断言里，凡是中文的都在红，就先怀疑编码，别怀疑被测代码。**

**修法**（二选一，别混用）：
1. 调用方给子进程 `env={**os.environ, "PYTHONIOENCODING": "utf-8"}`（本仓采用，改调用方不动被测方）；
2. 被测脚本自己把 stderr 也包成 UTF-8——影响面大，多个门禁共享解释器行为，不选。

**为什么值得锁**：这个自检是"改门禁后必跑"的那道防线，它自己恒红 = **没有防线**（红项会被习惯性忽略，
比缺门禁更坏）。已加 pytest 回归锁 `tests/test_selftest_gate_stderr_encoding.py`（去掉 env 参数即 2 条变红，
失败信息里能直接看到 `\ufffd` 乱码），自检内也加了一条"编码前提"自证用例。

⚠️ 该自检目前**未接入 CI/quality_gate**（只有 `docs/bom-multi-role/02-架构设计与任务分解.md` 里"改门禁后必跑"
的人防规则）；它会跑两遍完整 quality_gate，接入前先评估 CI 时长。

## 16. site-packages 被成批删文件时，首条报错只是冰山一角

2026-10-22 实测：`erp-prod` 起不来，`logs/后端(uvicorn).out.log` 唯一可见的错是
`ModuleNotFoundError: No module named 'annotated_doc'`（8 个 worker 全崩 → 5002 不监听 →
健康检查 `WinError 10061` → prod_runner 判失败）。

**只看首条报错会漏掉真正的范围。** `pip check` 报 7 处，逐个 import 探针查出 **12 个模块不可用**，
且是三种不同形态：

| 形态 | 涉及 | 为什么容易漏 |
|---|---|---|
| 整包消失（连 `dist-info`） | `annotated-doc`、`annotated-types`、`anyio`、`asgiref`、`alembic`、`arq`、`argon2-cffi` | 首条报错只露 `annotated_doc` 一个 |
| 部分删除 | `asyncpg` 36/48 个文件（含 `connection.py`） | **`dist-info` 还在 → pip 认为"已安装" → 普通 `pip install` 根本不碰它** |
| 锁定依赖连带 | `pydantic-settings`、`pydantic-extra-types` | 自身没坏，只因缺 `annotated-types` 而不可导入 |

最贵的一处：`argon2` 被删，而 `fastapi_app/core/security.py:11` 直接 import 它——**密码哈希**。
即使用某种办法让后端起来了，登录也是死的。**单看"服务起没起来"判断修复完成，会漏掉这条。**

三条可复用手法：

1. **判定范围用 import 探针，不用首条报错也不用 `pip check`。** 把运行时真正 import 的模块列成表逐个试，
   `pip check` 只覆盖有 dist-info 的包，对"整包消失"和"部分删除"都会漏。
2. **部分删除的包必须 `--reinstall-package <pkg>` 强制重装**；`dist-info` 在位时 pip/uv 都认为无需动作。
   核对手法：读 `*.dist-info/RECORD` 逐行 `[ -e "$p" ]`，缺几个文件一目了然。
3. **`uv pip sync <lock>` 在这种 venv 上是错工具。** 本仓 venv 是 `base.lock` + `ocr.lock` 叠加装成的
   （`ocr.txt` 有 `-r base.txt`），并非任何单一 lock 的镜像——对 `base.lock` 做 dry-run 显示会**卸载 93 个包**
   （pytest / rapidocr / ruff / selenium 全没）。正解：先从 `*.dist-info` 反推实际安装集，确认没有野包后
   **只补缺失、不动已有的**。

**反向的坑**：不是所有缺失都要补。`email-validator`、`passlib`、`pydantic-extra-types` 也不在，
但全仓零 import（历史传递依赖，lock 未显式声明）——补回来只是制造新的无主依赖。补之前先 grep 调用方。

**根因已查明（2026-12-01）：真凶是 `git worktree remove` 穿透 `.venv` 目录联接。**
worktree 里的 `.venv` 是指向主仓 `D:\erp_system\.venv` 的 junction（`mklink /J`）。`git worktree remove`
递归删除 worktree 时**穿透 junction 删进真实 venv**：按 NTFS 字母序从 `aiohappyeyeballs` 一路删到
`asyncpg`，撞上运行中后端锁定的 `asyncpg/protocol/*.pyd` 才中止（字母序在 `asyncpg` 之后的包和排最后的
下划线目录都幸存），命令报 `failed to delete '...': Invalid argument` 只是表象——**若没有锁定文件，git
会返回 rc=0「成功」并清空目标目录**（2026-12-01 受控复现证实）。三次事件与三条 `git worktree remove`
命令逐秒吻合：10-22 19:11:26 `remove D:/erp_pilot_flake` ↔ mtime 19:11:27；11-27 08:36:46 remove
（同秒 Invalid argument）；12-01 14:59:47.28 命令 ↔ site-packages mtime 14:59:47.87。此前"已排除杀软"
的结论本身没错——不是杀软，当时也从未怀疑过 worktree 操作。
**预防**：删任何 worktree 前先 `cmd /c rmdir <worktree>\.venv`（rmdir 不跟随目标，安全）；删后核实主仓
`.venv/pyvenv.cfg` 与 `Scripts\python.exe` 仍在。**发现手段**：venv 损坏后运行中进程靠内存模块继续跑、
健康检查全绿，只有重启或惰性导入（如登录的 `argon2`）才暴露——建议给 watchdog 加关键模块 import 自检。

**为什么这不是"重启一下就好"**：同机曾有形态相近但根因不同的事故（中断的 pip 把
`websockets`/`asyncpg` 留半成品，见 `venv-websockets-corruption-breaks-uvicorn` 的结论）——
那次是**文件损坏**，这次是**文件消失**。修法因此不同：损坏可试着重装单个包，成批消失必须
先摸清范围再动手，否则会反复"修好一个又崩一个"。

## 17. 本机跑 `mypy` 必须先设 `PYTHONUTF8=1`，否则读 `mypy.ini` 直接崩

`mypy.ini`（25KB）是 UTF-8，而 Windows 上 Python 的 `configparser` 按**系统 locale** 打开它。
非 UTF-8 locale 下 `python -m mypy --config-file mypy.ini --no-native-parser` 报：

```
UnicodeDecodeError: 'gbk' codec can't decode byte 0x88 in position 450: illegal multibyte sequence
```

这是**环境问题，不是类型错误** —— 但它出现在 mypy 的 traceback 里，很容易被当成「本次改动
引入的问题」去查代码。正路：

```powershell
$env:PYTHONUTF8='1'
python -m mypy --config-file mypy.ini --no-native-parser   # 2026-11-16 实测 381 files 通过
```

`--no-native-parser` 是 G-01 的既有要求（本机 ast_serialize 是需手工构建的 Rust 扩展）；
`PYTHONUTF8=1` 是另一条独立前提，两者都要。

## 18. Agent 环境跑提权 pytest：必须同一次调用内 `-Wait`，否则进程被收掉

`logs/run_full_tests.sh` 是 bash 版正路，在只有 PowerShell 的 Agent 会话里不可用（git-bash 无 python）。
照抄它用 `Start-Process -Verb RunAs` 发起提权 pytest 会**静默失败**：

- 症状：日志只留脚本头部 317 字节，没有 pytest 输出、没有 `EXITCODE=`，进程秒退。
- 看起来像 UAC 被拒或 pytest 崩了，其实 UAC 是放行的（本机 `EnableLUA=1` +
  `ConsentPromptBehaviorAdmin=0` = 不提示直接提升，probe 能写文件证实）。
- **真因**：提权子进程挂在 Agent 主机的 job object 下，**父调用一返回就被一起收掉**。
  分成「发起」和「轮询」两次调用，等于每次都杀掉自己的测试。

正路（一次调用内等到结束，实测 5940 passed / 58 skipped / 10m22s）：

```powershell
$cmd = "& '$repo\logs\_run_pytest_elevated.ps1' -ArgsFile '$argsFile' -OutFile '$log'"
Start-Process -FilePath 'C:\Program Files\PowerShell\7\pwsh.exe' `
  -ArgumentList "-NoProfile -ExecutionPolicy Bypass -Command `"$cmd`"" `
  -Verb RunAs -PassThru -Wait          # ← -Wait 不能省；超时给足 90 分钟
```

两个引号坑一起记：
- `-ArgumentList '-File','D:\...ps1'` 这种数组/字符串混传会让 `-File` 的路径引号被吞 → 脚本根本找不到；
  用 `-Command "& 'script' -ArgsFile '...' -OutFile '...'"`（内层全用单引号）最稳。
- 参数/日志文件名要按次唯一（`_pytest_args.<yyyyMMddHHmmss>.txt`），否则并发会话会把「全量」
  跑成对方的子集（2026-10-12 踩过，见 `run_full_tests.sh` 注释）。

## 19. psql「挂住」≠ 服务器挂：先排除 PGPASSFILE 交互密码提示

2026-12-01 事故（/report 性能诊断）：PGPASSFILE 只配了 `localhost:5432` 一条，后续改用
`-h 127.0.0.1` / `-h ::1` / `-p 5433` 连接时 **pgpass 的 host/port 字段不匹配 → libpq 回退
交互式密码提示 → 无终端环境下表现为「永久挂住」，被误判成服务器查询黑洞/进程创建病态**，
差点写进诊断报告。修正 pgpass（补 5433 条目）并统一 `-h localhost` 后重测：主/副本新连接
全部 100–230ms 正常。

判据与做法：
1. pgpass 匹配是**逐字段全等**：host 字段必须与 `-h` 后的字符串逐字一致（`localhost` ≠
   `127.0.0.1` ≠ `::1`），port 不匹配同样不命中。
2. 「连接/查询悬挂」类测量，先做一次**带已知匹配参数的对照连接**（`-h localhost -p <同pgpass>`
   能秒连），再下服务器故障结论；`PGPASSWORD` 环境变量可作快速旁证。
3. 无终端环境下 libpq 密码提示表现为无限等待而非报错——「挂住」要区分「在等输入」和
   「在等服务器」，`psql -w`（--no-password）会让前者立刻显形为「no password supplied」失败。

## 20. 表名按业务语义猜会翻车：先查 information_schema

同日同任务：想查用户表直接 `FROM users` 报「关系不存在」——本仓表名是**单数** `user`。
（本表 `SELECT ... FROM information_schema.tables WHERE table_schema='public'` 一查便知，
不要按 ORM 惯例猜复数。）

## 清理临时文件：宽 glob 会连「别人的常驻脚本」一起删掉

2026-11-16 事故：收尾清理 `logs/` 时用了
`Get-ChildItem logs -File -Filter '*.ps1' | Remove-Item`，把 `logs/_run_pytest_elevated.ps1`
（**AGENTS §4 / 多份文档引用的提权跑测唯一正路**）和几份历史一次性运维脚本一起删了。
`logs/` 被 `.gitignore` 覆盖 = **不入库 = 删了没有 git 可回滚**，`Remove-Item -Force`
也不进回收站。

判据与做法：
1. **只删自己这一轮新建的文件**：用一个显式的文件名清单，或按 `LastWriteTime -gt <本次会话开始时刻>` 过滤；
   永远不要用「目录 + 扩展名」当删除条件。
2. 删除前先 `git ls-files <path>` 看一眼：不在版本控制里的东西，删掉就是永久丢失。
3. `logs/` 下的 `*.ps1`、`*.md`、`*.json` 是**常驻工具/证据**，不是临时文件；
   临时产物请用 `_` 前缀 + 时间戳，并在收尾时逐个列名删除。
4. 该脚本已按原契约重建（`-ArgsFile` 逐行参数 / `-OutFile` 落盘 / 自带 `--basetemp`
   / 输出中文不乱码），重建后实测 6 passed、EXITCODE=0。**重建不是无损恢复**：
   原脚本里若还有别的兼容分支，已随删除丢失。

## 21. `alembic upgrade --sql` 预览会把 `sa.text()` 的绑定参数渲染成 `NULL`

2026-12-06 部署前预览迁移 126（`pg_standalone_126_finished_stock_remark_manage`），
`--sql` 输出：

```sql
INSERT INTO permission (code, name, ...) SELECT NULL, NULL, NULL, 'core', ...
WHERE NOT EXISTS (SELECT 1 FROM permission WHERE code = NULL);
```

看着像「每次都插一行 `code=NULL` 的垃圾权限行」（`code = NULL` 恒不成立 ⇒ `NOT EXISTS` 恒真
⇒ 无条件插入）。**实际是预览失真**：源码用的是绑定参数
（`_INSERT_SQL` 的 `:code_ins` / `:code_where`，值为 `_CODE` 常量），而 `--sql` 离线模式
无法解析 `sa.text()` 的绑定参数，一律渲染成 `NULL`。

真跑后实测：`permission` 表 `code IS NULL` 的行 **0 条**，
`code='finished_stock_remark_manage'` 正常落库（id=263）。

**判据与做法**：
1. `--sql` 只用来确认**语句形状**（`DROP INDEX CONCURRENTLY` / `CREATE INDEX CONCURRENTLY`
   / 有无意外的 `DROP TABLE`），**不要**据此判断绑定参数的值或 `WHERE` 的真值。
2. 预览与真实执行不一致的三个已知来源：① `sa.text()` 绑定参数 → `NULL`；
   ② `op.get_bind().execute()` 的运行时分支（如迁移 129 的孤儿计数 SELECT）；
   ③ 与 §「include_object 白名单」同类的**重复打印**。
3. **真正的验证是执行后的只读 SELECT**，不是预览。本次部署的验证清单见
   [docs/ops/2026-12-06-release-record.md](../ops/2026-12-06-release-record.md) §2。

## 22. pip-audit 的 `fix_versions` 要看「升级后」的，不是「当前版本」的

2026-12-06 修 `filelock` 的 30 条新披露 CVE：先看 `pip-audit` 报的
`fix_versions` 含 `4.2.12`，于是升到 4.2.12 —— **装上后 pip-audit 仍报 30 条**。

根因：那个 `4.2.12` 是**当前版本（4.2.4）自身**的 fix 列表，被 4.2.12 自己的 30 条覆盖了。
4.2.12 的 `fix_versions` 只有 `['4.3.0']`。升到 4.3.0 才归零。

**判据与做法**：
1. **升级后必须复扫**（`pip_audit --path .venv/Lib/site-packages`），
   不要凭 `fix_versions` 挑版本就认为修好了 —— `fix_versions` 是「从**这个**版本看，
   哪些版本能修**它已知的**漏洞」，不是「目标版本还有没有漏洞」。
2. 同一漏洞编号在不同版本的 `fix_versions` 可能不同，逐版本看会得出错误结论。
3. 上游披露是**时间敏感**的（记忆 `ci-requirements-lock-time-sensitive`）：
   12-05 本机 pip-audit 是 183 包 0 漏洞，12-06 就变 30 条 —— **没碰 `requirements/*`
   也会红**。别往上一次通过的记录上找原因。
4. 传依赖升级不需要 `uv` 重生 lock：`check_requirements_lock` 的判据（2026-10-26 重写）
   只判「`.txt` 声明的直接依赖是否被锁满足」，第 4 条明写「锁里多出的包（传递依赖）→
   默认不判定」。hash 取自 PyPI 官方 JSON API（`https://pypi.org/pypi/<pkg>/<ver>/json`
   的 `urls[].digests.sha256`）即可。

## 23. `resolve_pg_tool` 在 Linux 上会选到 `/usr/bin/pg_dump`（PG 16），而 CI 已装 PG 18

2026-12-06 CI run `47553089871` 的 `test` job 红在
`test_backup_dump_exclude_extension.py::test_exclude_option_is_supported_by_installed_pg_dump`：
`resolve_pg_tool('pg_dump')` 在 Linux 上解析到 `/usr/bin/pg_dump`（runner 预装的 **PG 16**），
不支持 `--exclude-extension`（PG 17+ 才有）。

而 CI 的 `test` job **已装 PG 18 client**（`.github/workflows/ci-cd.yml:119`，
注释写明「pg_dump 必须与服务端同一个大版本」）——
`resolve_pg_tool` 的 `_PG_BIN_CANDIDATE_GLOBS` 只覆盖 **Windows 绝对路径**
（`C:\Program Files\PostgreSQL\*\bin` / `D:\PostgreSQL\bin` / `C:\PostgreSQL\bin`）
加 `shutil.which()`，在 Linux 上落到 `/usr/bin/pg_dump`。

**生产机不受影响**：`D:\PostgreSQL\bin\pg_dump.exe` = PostgreSQL 18.3（Windows 绝对路径命中）。

**判据与做法**：
1. 「本机/本环境工具能力」的断言要区分**生产路径**与**CI 路径**。本次把两者拆成两条：
   环境探测（版本不足则 skip 并打出 `--version`）+ 生产硬断言（只在 Windows 跑）。
2. 这不是孤例：任何「用 `resolve_pg_tool` 拿到的工具做能力断言」的测试在 Linux CI 上
   都可能因 runner 预装版本而假红。**受影响的不只 pg_dump** ——
   `test_restore_real_roundtrip` 这类真跑 dump/restore 的用例同样受版本影响
   （2026-10-12 已因此让 CI 必红过一次，见 `ci-cd.yml:107-118` 的注释）。
3. 根治要在 `_PG_BIN_CANDIDATE_GLOBS` 补 Linux 路径
   （`/usr/lib/postgresql/*/bin`），属独立待办。

## 关联

- 运维护栏（红线之外的第二道人防）在 `AGENTS.md` §6.1——**常驻**，动手前必看。
- 本文的坑若再犯，按 `AGENTS.md` §8 把新根因追加到这里，而不是塞回根文件。
