r"""统一代码质量门禁 runner（基线棘轮 / ratchet）。

为什么需要它
------------
`scripts/check_*.py` 这批 AST 门禁脚本已经写好，但此前只有 `file_size_gate.py`
接进了 CI，其余 5 个既不在 pre-commit 也不在 CI —— 等于门禁不存在。
直接把它们接进去又会立刻报红（存量违规：超长函数 11、宽泛 except 14、
service 层 commit 9、N+1 8、巨型组件 6），红着的门禁最终一定会被人关掉。

所以本 runner 采用**基线棘轮**语义：
  - 存量违规记录在 `scripts/gate_baseline.json`，不阻断；
  - 违规数**超过基线**即失败（有人新增了问题）；
  - 违规数**少于基线**则提示可以收紧基线（自动提示 `--update-baseline`）；
  - 门禁只可能变严，不会变松。

P0-11（2026-10-01）加固：违规数只来自机器可读来源
--------------------------------------------------
1. **不再解析子脚本的人类可读 stdout**。原先的正则
   `COUNT_RE = r"\[FAIL\][^\d]*(\d+)\s*(?:处|个)"` 已删除，违规数只有三种来源：
     * 子脚本 `--json` 输出的 JSON 字段（语义解析，允许 JSON 之后跟人类可读尾巴）；
     * 进程退出码（`mode="exit"`，只对基线为 0 的门禁有意义）；
     * `ruff --output-format json` 的诊断数组长度。
   任何门禁拿不到机器可读计数 → 按「环境/解析异常」保守失败（退出码 2），
   绝不静默记 0（这正是改输出就能把门禁变绿的那个洞）。
2. `--self-test`：**恒失败自检**。在临时目录里制造真实违规，断言本 runner 的
   退出码非 0；再移除违规，断言退出码回到 0。全程用 `--only` 隔离单门禁，
   不依赖其它门禁（尤其不依赖 env_drift）的状态；输出行一律 `[SELFTEST]` 前缀，
   且不含 `[FAIL]` 字面量。
3. `ruff` 门禁：把 `scripts/`、`server_manager/` 纳入棘轮基线。命令行**不追加**
   `--select`/`--ignore`，直接用 `ruff.toml` 已评审的口径（CLI 覆盖会绕过仓库
   ignore 清单）；要豁免只能在 `ruff.toml` 的 `[tool.ruff.lint.per-file-ignores]`
   里写具体规则 + 理由。
4. `pip_audit` 门禁：`[[tool.code-quality.pip-audit-ignores]]` 策略校验 ——
   id/reason/expires(ISO) 必填、过期即失败、有效期 >180 天失败、重复 id 失败、
   **僵尸条目**（当前漏洞库里匹配不到该 id）失败；并打印豁免条数与 ≤30 天内
   即将到期的条目。僵尸判定需要漏洞库数据：CI 用 `--audit-report` 传入现场
   `pip-audit --format json` 的结果，本地没有数据时如实 WARN 并跳过该项。
   本地现场审计的目标是**生产运行时** `.venv/Lib/site-packages`（pip_audit
   `--path` 模式）；无 `.venv` 时回退审计门禁自身解释器环境。

用法
----
    python scripts/quality_gate.py                    # 判定：新增违规即退出码 1
    python scripts/quality_gate.py --report           # 只报告，永不失败（人工巡检用）
    python scripts/quality_gate.py --update-baseline  # 重建基线（收紧时用）
    python scripts/quality_gate.py --verbose          # 打印失败门禁的机器可读输出
    python scripts/quality_gate.py --only n_plus_one  # 只跑某个门禁
    python scripts/quality_gate.py --baseline-check   # 只判基线「只降不升」（不扫描）
    python scripts/quality_gate.py --self-test        # 恒失败自检（全部门禁）
    python scripts/quality_gate.py --self-test --only bare_except
    python scripts/quality_gate.py --only pip_audit --audit-report dependency-audit.json

阈值来自 `pyproject.toml` 的 `[tool.code-quality]`，缺省时回落到内置默认值。

退出码：0 = 无新增；1 = 有新增违规；2 = 环境/解析异常（保守失败）。
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BASELINE_PATH = PROJECT_ROOT / "scripts" / "gate_baseline.json"
PYPROJECT = PROJECT_ROOT / "pyproject.toml"

DEFAULTS = {
    "max_function_length": 80,
    "max_vue_component_length": 400,
    "max_ts_module_length": 600,
    "pip_audit_max_days": 180,
}

# 违规数的机器可读来源
MODE_JSON = "json"          # 子脚本 --json，stdout 起始处是 JSON 对象
MODE_EXIT = "exit"          # 只用退出码（0 = 0 违规；非 0 = 有违规，计数未知）
MODE_RUFF = "ruff"          # ruff --output-format json，计数 = 诊断数组长度
MODE_PIP_AUDIT = "pip-audit"  # 进程内校验 pyproject.toml 的豁免策略
MODE_BANDIT = "bandit"  # 解析 bandit JSON 报告（CI 产出 / 本地现场跑）

SELFTEST_PREFIX = "[SELFTEST]"
RUFF_TARGETS = ("scripts", "server_manager")
# 复杂度 / 循环遮蔽门禁的扫描面：后端 + 脚本 + 桌面壳（第一方 Python）。
# 与 RUFF_TARGETS 不同——这两条规则的存量主要在 fastapi_app。
COMPLEXITY_TARGETS = ("fastapi_app", "scripts", "server_manager")


@dataclass(frozen=True)
class Gate:
    key: str
    title: str
    mode: str
    fix_hint: str
    script: str = ""
    extra_args: tuple[str, ...] = ()
    count_key: str = "total"
    accepts_paths: bool = False
    # 仅 MODE_RUFF 用：select 非空时命令行追加 `--select <select>`（供 C901/PLW2901
    # 这类**不进全局 select** 的规则单独设门禁——进全局会打红 CI 的 ruff 步骤）；
    # targets 非空时覆盖默认扫描面（默认 RUFF_TARGETS = scripts + server_manager）。
    select: str = ""
    targets: tuple[str, ...] = ()

    def argv(self, thresholds: dict[str, int], probe_dir: Path | None = None) -> list[str]:
        """构造调用命令（阈值来自 pyproject，按门禁类型注入）。"""
        if self.mode == MODE_RUFF:
            if probe_dir is not None:
                return [ruff_bin(), "check", str(probe_dir), "--select", self.select or "F401",
                        "--output-format", "json", "--no-cache"]
            cmd = [ruff_bin(), "check", *(self.targets or RUFF_TARGETS)]
            if self.select:
                cmd += ["--select", self.select]
            return [*cmd, "--output-format", "json", "--no-cache"]
        base = [sys.executable, str(PROJECT_ROOT / self.script), *self.extra_args]
        if self.key == "function_length":
            base += ["--max-length", str(thresholds["max_function_length"])]
        elif self.key == "vue_component_length":
            base += ["--max-length", str(thresholds["max_vue_component_length"])]
        elif self.key == "ts_module_length":
            base += ["--max-length", str(thresholds["max_ts_module_length"])]
        if probe_dir is not None and self.accepts_paths:
            base += [str(probe_dir)]
        return base


GATES: tuple[Gate, ...] = (
    Gate(
        key="n_plus_one",
        title="N+1 查询（循环内 execute/scalar/scalars）",
        mode=MODE_JSON,
        script="scripts/check_n_plus_one.py",
        extra_args=("--json",),
        fix_hint="改 selectinload/joinedload 一次性加载，或收集外键 IN 批量查 + defaultdict 内存分组",
        accepts_paths=True,
    ),
    Gate(
        key="bare_except",
        title="裸 except / 宽泛 except Exception",
        mode=MODE_JSON,
        script="scripts/check_bare_except.py",
        extra_args=("--json",),
        fix_hint="收窄到具体异常类型；确需兜底请加 `# defensive: <理由>` 标注或登记白名单",
        accepts_paths=True,
    ),
    Gate(
        key="test_db_isolation",
        title="测试树不得使用应用自身库引擎（会连生产库）",
        mode=MODE_JSON,
        script="scripts/check_test_db_isolation.py",
        extra_args=("--json",),
        fix_hint="改用 fastapi_app.tests._test_db_guard.resolve_test_db_url() 拿测试库 URL，"
                 "再用 NullPool 自建引擎；不要用 get_sync_engine()/SyncSession",
        accepts_paths=True,
    ),
    Gate(
        key="function_length",
        title="后端超长函数",
        mode=MODE_JSON,
        script="scripts/check_function_length.py",
        extra_args=("--json",),
        fix_hint="按职责拆分为私有辅助函数（单函数 ≤ 阈值行）",
        accepts_paths=True,
    ),
    Gate(
        key="vue_component_length",
        title="前端巨型 Vue 组件",
        mode=MODE_JSON,
        script="scripts/check_vue_component_length.py",
        extra_args=("--json",),
        fix_hint="拆子组件或把逻辑抽到 composable（单 SFC ≤ 阈值行）",
        accepts_paths=True,
    ),
    Gate(
        key="ts_module_length",
        title="前端超长 TS 模块 / composable",
        mode=MODE_JSON,
        script="scripts/check_ts_module_length.py",
        extra_args=("--json",),
        fix_hint="按职责拆 composable，或把纯计算下沉成无状态函数（单 .ts ≤ 阈值行）；"
        "把逻辑从 .vue 挪进 .ts 不算拆分，这里同样量",
        accepts_paths=True,
    ),
    Gate(
        key="service_commit",
        title="service 层手动 commit()",
        mode=MODE_JSON,
        script="scripts/check_service_commit.py",
        extra_args=("--json",),
        fix_hint="改 flush-only，提交交给 get_async_db / db_transaction；"
        "确需独立事务时按 docs/TRANSACTION_BOUNDARY_GUIDE.md §2.2 走评审——"
        "注意 `# manual-tx: <理由>` 只是评审说明，**不减免本项计数**（例外须持续可见）",
        accepts_paths=True,
    ),
    Gate(
        key="bom",
        title="以 UTF-8 BOM 开头的 .py（AST 工具会静默跳过）",
        mode=MODE_EXIT,
        script="scripts/check_bom.py",
        fix_hint="跑 `python scripts/fix_bom.py` 剥离 BOM；编辑器保存为「UTF-8 无 BOM」",
        accepts_paths=True,
    ),
    Gate(
        key="alembic_heads",
        title="Alembic 迁移图形状（单 head / root 数不增）",
        mode=MODE_EXIT,
        script="scripts/check_alembic_heads.py",
        fix_hint="合并分支用 `alembic merge -m \"merge heads\" <rev1> <rev2>`；"
        "新增 root 需评审后上调 EXPECTED_MAX_BASES",
    ),
    Gate(
        key="env_drift",
        title="环境变量漂移（代码引用 与 .env.example 模板）",
        mode=MODE_JSON,
        script="scripts/ops/check_env_drift.py",
        extra_args=("--json", "--ci"),
        count_key="fail_count",
        fix_hint="把缺失键补进 .env.example（占位值）或删掉失效键；"
        "带 .env.production 的全量检查请手动跑 `python scripts/ops/check_env_drift.py`",
    ),
    Gate(
        key="ruff",
        title="ruff 违规（scripts/ + server_manager/，ruff.toml 口径）",
        mode=MODE_RUFF,
        fix_hint="修掉 ruff 报出的问题；确需豁免只能在 ruff.toml 的 "
        "[tool.ruff.lint.per-file-ignores] 里写具体规则 + 理由"
        "（不允许新增裸 ignore，也不允许命令行 --select/--ignore 覆盖）",
        accepts_paths=True,
    ),
    # C901 / PLW2901 刻意**不进** ruff.toml 的全局 select（进全局会把 CI 的
    # `ruff check fastapi_app tests ...` 步骤打红）。这里用独立门禁 + 棘轮基线
    # 只拦新增；阈值 max-complexity=25 配在 ruff.toml 的 [lint.mccabe]。
    Gate(
        key="complexity",
        title="圈复杂度 C901（ruff --select C901，阈值见 ruff.toml [lint.mccabe]）",
        mode=MODE_RUFF,
        select="C901",
        targets=COMPLEXITY_TARGETS,
        fix_hint="按职责拆函数降低分支数（早返回 / 提取子函数）；"
        "确需保留大函数请评审后上调 ruff.toml 的 max-complexity 并说明理由",
        accepts_paths=True,
    ),
    Gate(
        key="loop_shadow",
        title="循环变量遮蔽（ruff --select PLW2901）",
        mode=MODE_RUFF,
        select="PLW2901",
        targets=COMPLEXITY_TARGETS,
        fix_hint="重命名内层循环变量，别复用外层循环名（PLW2901）",
        accepts_paths=True,
    ),
    Gate(
        key="pip_audit",
        title="pip-audit 豁免策略（[[tool.code-quality.pip-audit-ignores]]）",
        mode=MODE_PIP_AUDIT,
        fix_hint="每条豁免必须 id + reason + expires(ISO)，单条 ≤180 天；"
        "过期/僵尸(匹配不到现存漏洞)/重复 id 一律失败 —— "
        "修复方式是升级依赖后删掉豁免，而不是续期",
    ),
    # 2026-10-20 审计 P1-32：检查器造了却从未接线；git 跟踪口径实测 83，
    # 预算先重置为实测值（先还债再棘轮），新增压制即被本地钩子/CI 拦下。
    Gate(
        key="nosec_budget",
        title="nosec 压制预算（git 跟踪口径，先还债再棘轮）",
        mode=MODE_JSON,
        script="scripts/check_nosec_budget.py",
        extra_args=("--json",),
        count_key="total",
        fix_hint="每个 nosec 压制都是人工核验过的例外：不得新增；确需新增须先核验"
        "并在 scripts/check_nosec_budget.py 调增 DEFAULT_BUDGET（附理由），长期压回 70",
    ),
    # 2026-10-17 审计 F3-2：bandit 此前只产出报告（-ii --exit-zero），**没有任何判定
    # 步骤**——注释里承诺的「判定」从未落地，扫描与判定之间是断的。这里补上门禁：
    # 报告里的发现数进入基线棘轮，新增发现即失败（ruff 的 S 规则只兜一部分）。
    Gate(
        key="bandit",
        title="bandit 安全发现（fastapi_app/ + utils/，同 CI 扫描口径）",
        mode=MODE_BANDIT,
        fix_hint="修掉新增的安全发现（SQL 拼接 / 子进程 / 弱哈希 / 随机数等）；"
        "确属误报请在该行加 nosec 抑制注解（规则号 + 理由），受 nosec 预算门禁约束",
    ),
    # 语义门禁：形态门禁查不出「接口漏授权」「加锁顺序反了」「建单不幂等」这三类
    # 必须读懂代码意图才能发现的问题（2026-11-15 专项评审实测：下单零幂等、
    # stock_in_service 先锁 StockIn 后锁 Product）。存量按基线棘轮记账，新增即红。
    Gate(
        key="semantic_guards",
        title="语义门禁（写接口授权 / 加锁顺序 / 建单幂等）",
        mode=MODE_JSON,
        script="scripts/check_semantic_guards.py",
        extra_args=("--json",),
        fix_hint="写接口补 require_* 依赖；加锁统一 Product→StockIn；"
        "建单/导入接口接收 Idempotency-Key。确属设计如此请在 "
        "scripts/allowed_semantic_guards.yaml 登记 file + reason",
        accepts_paths=True,
    ),
    # GAP-1（ENGINEERING_QUALITY_REVIEW_PLAN §8.4）：分层依赖方向此前 100% 依赖人工。
    # 存量 13 条（schemas→services 8、utils→models 1、api 跨域 4）按基线棘轮记账；
    # services/models→core 是既有基础设施方向，不计违规。
    Gate(
        key="layering",
        title="分层依赖方向（api→services→models；core 为组合根）",
        mode=MODE_JSON,
        script="scripts/check_layering.py",
        extra_args=("--json",),
        fix_hint="按 api→services→models 方向调用；schemas/utils 不得 import services；"
        "api 端点间横向依赖应抽到 services 或公共模块",
        accepts_paths=True,
    ),
)


@dataclass
class GateOutcome:
    """单个门禁的执行结果。count is None 表示拿不到机器可读计数。"""

    rc: int | None
    count: int | None
    output: str = ""
    error: str | None = None
    unknown_violation: bool = False
    notes: tuple[str, ...] = ()


@dataclass
class Judgement:
    status: str
    line: str
    base: int | None = None
    count: int | None = None


def ruff_bin() -> str:
    """定位 ruff：优先 venv 内，其次 PATH。"""
    sibling = Path(sys.executable).parent / ("ruff.exe" if sys.platform == "win32" else "ruff")
    if sibling.exists():
        return str(sibling)
    return shutil.which("ruff") or "ruff"


def load_thresholds() -> dict[str, int]:
    """从 pyproject.toml 读取阈值，缺失或不可解析时回落默认值。"""
    thresholds = dict(DEFAULTS)
    if not PYPROJECT.exists():
        return thresholds
    try:
        import tomllib

        with PYPROJECT.open("rb") as fh:
            data = tomllib.load(fh)
        section = (data.get("tool") or {}).get("code-quality") or {}
        for key in DEFAULTS:
            value = section.get(key)
            if isinstance(value, int) and value > 0:
                thresholds[key] = value
    except Exception as exc:  # broad-except: 配置解析失败不应阻断门禁
        print(f"[WARN] 读取 pyproject.toml 失败，使用默认阈值：{exc}", file=sys.stderr)
    return thresholds


def _first_json_object(text: str) -> dict | None:
    """取出文本**起始处**的 JSON 对象（子脚本可能在 JSON 后追加人类可读尾巴）。"""
    stripped = text.lstrip()
    if not stripped.startswith("{"):
        return None
    try:
        payload, _end = json.JSONDecoder().raw_decode(stripped)
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def _json_count(gate: Gate, text: str) -> int | None:
    payload = _first_json_object(text)
    if payload is None:
        return None
    value = payload.get(gate.count_key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _json_notes(gate: Gate, text: str) -> tuple[str, ...]:
    """从子脚本的 --json 载荷里提取「计数之外」的明细。

    为什么需要：部分门禁的 count 是**扣除豁免后**的口径，单独看会误导。
    典型：bare_except 的 0 处表示「没有未申报的宽泛 except」，而仓库里实测
    295 处宽泛 except 全都带了理由；只报 0 会让读者以为本仓没有宽泛异常。
    这里把扫描面、原始命中、豁免量一并带进 notes。
    """
    payload = _first_json_object(text)
    if payload is None:
        return ()

    def as_int(name: str) -> int | None:
        """计数既可能是 int，也可能是明细数组（分桶式输出取长度）。"""
        value = payload.get(name)
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return value
        if isinstance(value, list):
            return len(value)
        return None

    if gate.key == "bare_except":
        scanned, raw, exempted = as_int("scanned"), as_int("raw_total"), as_int("exempted")
        if scanned is None or raw is None or exempted is None:
            return ()
        return (
            f"扫描 {scanned} 个文件：裸/宽泛 except 共 {raw} 处，"
            f"{exempted} 处已按规范标注理由，{raw - exempted} 处未申报",
        )

    if gate.key == "semantic_guards":
        labels = (
            ("authz_missing", "写接口缺少授权"),
            ("lock_order", "加锁顺序违反 Product→StockIn"),
            ("idempotency_missing", "建单/导入缺少幂等键"),
        )
        parts = [f"{label} {as_int(key)} 处" for key, label in labels if as_int(key) is not None]
        scanned = as_int("scanned")
        if scanned is not None:
            parts.append(f"扫描 {scanned} 个文件")
        return ("；".join(parts),) if parts else ()

    if gate.key == "layering":
        edges = as_int("edges")
        parts = []
        if edges is not None:
            parts.append(f"扫描 {edges} 条模块边")
        violations = payload.get("violations") if isinstance(payload, dict) else None
        if isinstance(violations, list):
            from collections import Counter

            kinds = Counter(v.get("reason", "?") for v in violations)
            parts.append("、".join(f"{k} {n} 条" for k, n in kinds.most_common()) or "无违规")
        return ("；".join(parts),) if parts else ()

    return ()


def _ruff_count(text: str) -> int | None:
    stripped = text.strip()
    if not stripped.startswith("["):
        return None
    try:
        payload = json.loads(stripped)
    except ValueError:
        return None
    return len(payload) if isinstance(payload, list) else None


def _collect_vuln_ids(payload: object) -> set[str]:
    """从 pip-audit JSON（新版列表 / 旧版 {dependencies:[...]}）里收集漏洞 id。"""
    ids: set[str] = set()
    stack: list[object] = [payload]
    while stack:
        node = stack.pop()
        if isinstance(node, list):
            stack.extend(node)
        elif isinstance(node, dict):
            vulns = node.get("vulns")
            if isinstance(vulns, list):
                for vuln in vulns:
                    if isinstance(vuln, dict) and isinstance(vuln.get("id"), str):
                        ids.add(vuln["id"])
            for key, value in node.items():
                if key in ("vulns", "dependencies"):
                    continue
                if isinstance(value, (list, dict)):
                    stack.append(value)
            deps = node.get("dependencies")
            if isinstance(deps, list):
                stack.extend(deps)
    return ids


def load_vuln_ids(audit_report: str | None) -> tuple[set[str] | None, str, str | None]:
    """返回 (漏洞 id 集合 | None, 数据来源说明, 硬错误)。None 表示无数据可用。"""
    if audit_report:
        path = Path(audit_report)
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        if not path.exists():
            return None, str(path), f"--audit-report 指定的漏洞报告不存在：{path}"
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return None, str(path), f"--audit-report 无法解析为 JSON：{exc}"
        return _collect_vuln_ids(payload), str(path), None

    if importlib.util.find_spec("pip_audit") is None:
        return None, "pip-audit 未安装", None
    venv_site_packages = PROJECT_ROOT / ".venv" / "Lib" / "site-packages"
    if venv_site_packages.is_dir():
        # 生产运行时是 .venv（NSSM erp-prod/erp-arq 的解释器）；必须审计它的
        # site-packages，而不是门禁自身解释器（全局工具链）环境——后者会拿
        # litellm/tornado 等开发依赖的漏洞淹没生产信号。
        audit_argv = [
            sys.executable,
            "-m",
            "pip_audit",
            "--format",
            "json",
            "--path",
            str(venv_site_packages),
        ]
        source = f"现场 pip_audit --path 审计生产 venv（{venv_site_packages.relative_to(PROJECT_ROOT)}）"
    else:
        audit_argv = [sys.executable, "-m", "pip_audit", "--format", "json"]
        source = "现场 `python -m pip_audit --format json`（无 .venv，审计门禁解释器环境）"
    try:
        proc = subprocess.run(
            audit_argv,
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        return None, f"pip-audit 执行失败（{exc}）", None
    try:
        payload = json.loads(proc.stdout or "")
    except ValueError as exc:
        return None, f"pip-audit 输出不可解析（{exc}）", None
    return _collect_vuln_ids(payload), source, None


def audit_ignores(
    entries: object,
    max_days: int,
    today: date,
    vuln_ids: set[str] | None,
) -> tuple[list[str], list[str], int]:
    """校验豁免条目。返回 (问题列表, ≤30 天内到期条目, 条目总数)。

    vuln_ids 为当前漏洞库里的 id 集合（None = 无数据，跳过僵尸/未豁免判定）：
      - 豁免条目对应的 id 不在库里 → 僵尸条目（漏洞已消失，豁免该删）；
      - 库里存在但没有任何**有效**豁免覆盖的 id → 未豁免漏洞（CI 的 pip-audit 会红）。
    """
    problems: list[str] = []
    expiring: list[str] = []
    active_ids: set[str] = set()
    if entries is None:
        entries = []
    if not isinstance(entries, list):
        return ["[[tool.code-quality.pip-audit-ignores]] 必须是数组表（[[...]]）"], [], 0

    seen: set[str] = set()
    for index, entry in enumerate(entries, start=1):
        label = f"第 {index} 条豁免"
        entry_problems: list[str] = []
        if not isinstance(entry, dict):
            problems.append(f"{label}：不是 TOML 表（缺 id/reason/expires）")
            continue
        vuln_id = entry.get("id")
        reason = entry.get("reason")
        expires_raw = entry.get("expires")
        if not isinstance(vuln_id, str) or not vuln_id.strip():
            entry_problems.append(f"{label}：缺 id")
            vuln_id = None
        if not isinstance(reason, str) or not reason.strip():
            entry_problems.append(f"{label}（id={vuln_id}）：缺 reason（必须写清为什么豁免）")
        if not isinstance(expires_raw, str) or not expires_raw.strip():
            entry_problems.append(f"{label}（id={vuln_id}）：缺 expires（ISO 日期，如 2026-12-31）")
            problems.extend(entry_problems)
            continue
        try:
            expires = date.fromisoformat(expires_raw.strip())
        except ValueError:
            entry_problems.append(f"{label}（id={vuln_id}）：expires={expires_raw!r} 不是 ISO 日期")
            problems.extend(entry_problems)
            continue
        if vuln_id is not None:
            if vuln_id in seen:
                entry_problems.append(f"{label}（id={vuln_id}）：id 重复")
            seen.add(vuln_id)
        if expires < today:
            entry_problems.append(
                f"{label}（id={vuln_id}）：已于 {expires.isoformat()} 过期，必须处理"
            )
        remaining = (expires - today).days
        if remaining > max_days:
            entry_problems.append(
                f"{label}（id={vuln_id}）：有效期 {remaining} 天 > 上限 {max_days} 天"
                "（不允许变相永久豁免）"
            )
        if 0 <= remaining <= 30:
            expiring.append(f"{vuln_id}（{expires.isoformat()}，剩 {remaining} 天）")
        if vuln_ids is not None and vuln_id is not None and vuln_id not in vuln_ids:
            entry_problems.append(
                f"{label}（id={vuln_id}）：僵尸条目 —— 当前漏洞库里没有该 id，"
                "说明漏洞已消失/依赖已升级，请删除该豁免"
            )
        problems.extend(entry_problems)
        if not entry_problems and vuln_id is not None:
            active_ids.add(vuln_id)

    if vuln_ids is not None:
        for unhandled in sorted(vuln_ids - active_ids):
            problems.append(
                f"未豁免漏洞 {unhandled}：pip-audit 会因此失败，"
                "请升级依赖，或按流程登记豁免（id + reason + expires）"
            )
    return problems, expiring, len(entries)


def run_pip_audit_gate(thresholds: dict[str, int], audit_report: str | None) -> GateOutcome:
    """校验 pyproject.toml 里的 pip-audit 豁免策略（进程内，无子进程）。"""
    try:
        import tomllib

        data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return GateOutcome(None, None, "", f"pyproject.toml 不可读/不可解析：{exc}")

    section = (data.get("tool") or {}).get("code-quality") or {}
    raw_entries = section.get("pip-audit-ignores", [])
    max_days = thresholds["pip_audit_max_days"]

    vuln_ids, source, hard_error = load_vuln_ids(audit_report)
    if hard_error is not None:
        return GateOutcome(None, None, "", hard_error)

    problems, expiring, total = audit_ignores(raw_entries, max_days, date.today(), vuln_ids)

    notes = [f"豁免条目 {total} 条；上限 {max_days} 天；漏洞数据来源：{source}"]
    if vuln_ids is not None:
        notes.append(f"漏洞库共 {len(vuln_ids)} 条已知漏洞（未豁免的会被本门禁拦下）")
    if expiring:
        notes.append("≤30 天内到期：" + "、".join(expiring))
    if vuln_ids is None:
        notes.append(
            "[SKIPPED] 漏洞扫描未执行（未提供 --audit-report 且现场 pip-audit 不可用）："
            "本次仅校验豁免策略，不能据「0 条」推断「0 漏洞」"
            "（CI 请传 --audit-report 或在 lint job 安装 pip-audit）"
        )
    output = "\n".join(problems) if problems else "[PASS] pip-audit 豁免策略合规"
    return GateOutcome(
        rc=0 if not problems else 1,
        count=len(problems),
        output=output,
        notes=tuple(notes),
    )


def _bandit_payload(text: str) -> dict | None:
    """从 bandit 输出里取出 JSON 对象。

    bandit 会在 JSON **之前**打印进度行（"Working... 100%"），所以不能沿用
    「JSON 必须在起始处」的解析器；这里从第一个 "{" 起解。
    """
    index = text.find("{")
    if index < 0:
        return None
    try:
        payload, _end = json.JSONDecoder().raw_decode(text[index:])
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def _bandit_summary(payload: object) -> tuple[int | None, str | None, list[str]]:
    """解析 bandit JSON 报告。返回 (发现数 | None, 硬错误 | None, 明细行列表)。

    「有扫描错误」按硬错误处理：bandit 没能扫到的文件等于**没被检查**，
    把它当 0 处发现会静默放过风险（与「拿不到计数即保守失败」同一口径）。
    """
    if not isinstance(payload, dict):
        return None, "bandit 报告顶层不是 JSON object", []
    errors = payload.get("errors") or []
    if not isinstance(errors, list):
        return None, "bandit 报告的 errors 字段不是数组", []
    if errors:
        return None, f"bandit 报告含 {len(errors)} 条扫描错误（部分文件未被扫描）", []
    results = payload.get("results")
    if not isinstance(results, list):
        return None, "bandit 报告缺 results 数组", []
    details: list[str] = []
    for item in results:
        if not isinstance(item, dict):
            return None, "bandit 报告 results 里出现非 object 条目", []
        details.append(
            f"{item.get('filename', '?')}:{item.get('line_number', '?')} "
            f"{item.get('test_id', '?')} {item.get('issue_text', '')}".rstrip()
        )
    return len(results), None, details


def run_bandit_gate(thresholds: dict[str, int], security_report: str | None) -> GateOutcome:
    """判定 bandit 安全发现数（CI 传 --security-report，本地现场跑 bandit）。

    2026-10-17 审计 F3-2：此前 bandit 只 `-ii --exit-zero` 产出报告，没有任何判定
    步骤，扫描与判定断层。本门禁把发现数接进基线棘轮——新增发现即失败。
    """
    if security_report:
        path = Path(security_report)
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        if not path.exists():
            return GateOutcome(None, None, "", f"--security-report 指定的 bandit 报告不存在：{path}")
        try:
            payload = _bandit_payload(path.read_text(encoding="utf-8"))
        except OSError as exc:
            return GateOutcome(None, None, "", f"--security-report 无法读取：{exc}")
        if payload is None:
            return GateOutcome(None, None, "", "--security-report 里没有可解析的 JSON 对象")
        source = str(path)
    else:
        argv = [
            sys.executable, "-m", "bandit", "-c", "bandit.yaml",
            "-r", "fastapi_app", "utils", "-f", "json", "-ii", "-q",
        ]
        try:
            proc = subprocess.run(
                argv,
                cwd=PROJECT_ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=600,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            return GateOutcome(None, None, "", f"bandit 执行失败（{exc}）")
        payload = _bandit_payload(proc.stdout or "")
        if payload is None:
            return GateOutcome(None, None, "", "bandit 输出里没有可解析的 JSON 对象")
        source = "现场 `python -m bandit -c bandit.yaml -r fastapi_app utils -f json -ii`"

    count, hard_error, details = _bandit_summary(payload)
    if hard_error is not None:
        return GateOutcome(None, None, "", hard_error)

    by_rule: dict[str, int] = {}
    for line in details:
        parts = line.split()
        rule = parts[1] if len(parts) > 1 else "?"
        by_rule[rule] = by_rule.get(rule, 0) + 1
    breakdown = "、".join(f"{rule}×{n}" for rule, n in sorted(by_rule.items())) or "无"
    notes = (f"数据来源：{source}", f"发现 {count} 处；按规则：{breakdown}")
    output = "\n".join(details) if details else "[PASS] bandit 未发现安全问题"
    return GateOutcome(rc=0, count=count, output=output, notes=notes)


def run_gate(
    gate: Gate,
    thresholds: dict[str, int],
    probe_dir: Path | None = None,
    audit_report: str | None = None,
    security_report: str | None = None,
) -> GateOutcome:
    """执行单个门禁，返回机器可读结果。"""
    if gate.mode == MODE_PIP_AUDIT:
        return run_pip_audit_gate(thresholds, audit_report)

    if gate.mode == MODE_BANDIT:
        return run_bandit_gate(thresholds, security_report)

    if gate.mode == MODE_RUFF and shutil.which(ruff_bin()) is None and not Path(ruff_bin()).exists():
        return GateOutcome(None, None, "", "找不到 ruff 可执行文件（pip install ruff）")

    if gate.script and not (PROJECT_ROOT / gate.script).exists():
        return GateOutcome(None, None, f"[SKIP] 未找到 {gate.script}", f"未找到子脚本 {gate.script}")

    try:
        proc = subprocess.run(
            gate.argv(thresholds, probe_dir),
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
        )
    except subprocess.TimeoutExpired:
        return GateOutcome(None, None, "", "超时（>300s）")
    except OSError as exc:
        return GateOutcome(None, None, "", f"无法执行：{exc}")

    output = ((proc.stdout or "") + (proc.stderr or "")).strip()

    if gate.mode == MODE_EXIT:
        if proc.returncode == 0:
            return GateOutcome(0, 0, output)
        return GateOutcome(proc.returncode, None, output, unknown_violation=True)

    if gate.mode == MODE_RUFF:
        count = _ruff_count(proc.stdout or "")
        if count is None:
            return GateOutcome(proc.returncode, None, output,
                               "ruff --output-format json 的输出不是 JSON 数组")
        # 与 MODE_JSON 分支对齐：ruff 以非 0/1 退出（配置错误等）时不能采信 stdout 的数组，
        # 否则空数组会被当成 count=0 而判成 TIGHTEN，掩盖真实故障。
        if proc.returncode not in (0, 1):
            return GateOutcome(proc.returncode, None, output,
                               f"ruff 以退出码 {proc.returncode} 结束（环境/配置异常）")
        return GateOutcome(proc.returncode, count, output)

    count = _json_count(gate, proc.stdout or "")
    if count is None:
        return GateOutcome(proc.returncode, None, output,
                           f"子脚本 --json 输出里没有可用的 int 字段 {gate.count_key!r}")
    if proc.returncode not in (0, 1):
        return GateOutcome(proc.returncode, count, output,
                           f"子脚本以退出码 {proc.returncode} 结束（环境/解析异常）")
    return GateOutcome(proc.returncode, count, output, notes=_json_notes(gate, proc.stdout or ""))


def evaluate(gate: Gate, outcome: GateOutcome, base: int | None) -> Judgement:
    """把一次执行结果判成 OK/TIGHTEN/REGRESS/NEW/ERROR。"""
    if outcome.error is not None:
        return Judgement("ERROR", f"  {'ERROR':>8}  {gate.title}  （{outcome.error}）")
    if outcome.count is None:
        if outcome.unknown_violation:
            detail = (
                "退出码非 0，违规数未知（该门禁基线为 0）"
                if not base
                else f"退出码非 0，违规数未知（基线 {base}）"
            )
            return Judgement("REGRESS", f"  {'REGRESS':>8}  {gate.title}: {detail}")
        return Judgement(
            "ERROR",
            f"  {'ERROR':>8}  {gate.title}  （拿不到机器可读计数，保守判定为失败）",
        )

    count = outcome.count
    if base is None:
        # P1（2026-10-24）：无基线不再等于「本次建立」放行。只有 --probe-dir 模式
        # 会显式传 base=0（见调用方），其余情况出现 None 意味着基线缺键/缺失，
        # 保守判 ERROR（失败），避免「删掉基线键」成为关闭单条门禁的开关。
        return Judgement(
            "ERROR",
            f"  {'ERROR':>8}  {gate.title}: {count} 处（基线缺少该键，拒绝按 NEW 放行）",
        )
    if count > base:
        return Judgement(
            "REGRESS",
            f"  {'REGRESS':>8}  {gate.title}: {count} 处（基线 {base}）→ 新增 {count - base} 处",
            base=base,
            count=count,
        )
    if count < base:
        return Judgement(
            "TIGHTEN",
            f"  {'TIGHTEN':>8}  {gate.title}: {count} 处（基线 {base}）→ 已减少 {base - count} 处",
            base=base,
            count=count,
        )
    return Judgement("OK", f"  {'OK':>8}  {gate.title}: {count} 处（与基线一致）",
                     base=base, count=count)


def load_baseline() -> dict[str, int] | None:
    """读取基线；文件缺失或解析失败一律返回 None（调用方必须失败退出）。

    2026-10-17 审计 AUD-24：此前解析失败静默返回 {} → 所有门禁判 NEW（不失败）
    → 门禁静默全绿。基线损坏必须保守失败。
    2026-10-24（P1）：文件缺失同样返回 None。此前缺失返回 {} —— 删文件比改坏文件
    更容易，反而更宽松：`git rm scripts/gate_baseline.json` 就让 14 项棘轮全部判 NEW
    并退出 0，本地第 3 层与 CI lint job 同时放行。
    """
    if not BASELINE_PATH.exists():
        return None
    try:
        with BASELINE_PATH.open(encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            raise ValueError('基线顶层必须是 JSON object')
        counts = data.get("counts")
        if counts is None:
            # 有文件但无 counts（形状损坏）：不能当空基线放行，否则全部门禁判 NEW 静默绿
            raise ValueError('基线缺少 counts 字段')
        if not isinstance(counts, dict):
            raise ValueError('counts 必须是 object')
        return {k: int(v) for k, v in counts.items()}
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        print(f"[ERROR] 基线文件损坏，拒绝按空基线放行：{exc}", file=sys.stderr)
        return None


# --------------------------------------------------------------------------
# 基线棘轮「只降不升」守卫（2026-10-17 审计 F3-7）
# --------------------------------------------------------------------------
# 缺口：gate_baseline.json 可以被手工上调。上调后门禁拿新基线判定 → 新增违规
# 被「洗」进基线，CI 恒绿；且纯基线提交不含 .py/.vue，连本地降级门禁都不触发。
#
# 守卫语义：**基线只允许下调**。每个键的上限取各参考基线中**最严**的那个：
#   · push 之前的提交（CI 的 `github.event.before`）—— 直推 main 时唯一有效的参考；
#   · 分叉点 —— base 分支与本分支头的 merge-base：判定「本分支是否放松了门禁」；
#   · 上次提交（HEAD）—— 判定「本次提交/工作区是否上调」。
# 只与「参考侧也存在」的键比较：分叉之后新增的门禁键没有可比基线，不据此判违规。
#
# 显式放行口（都要求在提交信息里写明理由）：
#   · `--allow-baseline-raise` / `GATE_ALLOW_BASELINE_RAISE=1`：本次运行放行；
#   · `--update-baseline --force`：用实测计数重建基线时放行。

BASELINE_REF_ENV = "GATE_BASELINE_REF"
ALLOW_BASELINE_RAISE_ENV = "GATE_ALLOW_BASELINE_RAISE"
#: CI 注入的「本次推送之前的提交」SHA（`${{ github.event.before }}`）。
#: 直推 main 时只有它是真正的上一提交，见 `_push_before_ref`（2026-11-17 审计 P1-23）。
PUSH_BEFORE_ENV = "GITHUB_EVENT_BEFORE"


def _git(*args: str) -> str | None:
    """执行 git 命令；失败返回 None（不抛——门禁不能因 git 异常整体崩）。

    ⚠️ 必须显式 `encoding="utf-8"`：本机 locale 是 GBK，而基线 JSON 的注释是中文，
    用 locale 解码会在 subprocess 的读取线程里抛 UnicodeDecodeError → 输出变空串
    → 参考基线被误判成「不可用」→ 只降不升检查整条静默跳过（2026-10-20 实测）。
    """
    try:
        proc = subprocess.run(
            ["git", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
            cwd=str(PROJECT_ROOT),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout


def load_baseline_at_ref(ref: str) -> dict[str, int] | None:
    """读取参考基线计数。

    `ref` 可以是 git ref（`git show <ref>:scripts/gate_baseline.json`），也可以是
    基线 JSON 文件的路径（测试与离线排查用）。取不到 / 形状损坏一律返回 None
    （调用方据此跳过检查，不因缺信息误杀）。
    """
    path = Path(ref)
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
    else:
        raw = _git("show", f"{ref}:scripts/gate_baseline.json")
        if raw is None:
            return None
        try:
            data = json.loads(raw)
        except ValueError:
            return None
    counts = data.get("counts") if isinstance(data, dict) else None
    if not isinstance(counts, dict):
        return None
    try:
        return {k: int(v) for k, v in counts.items()}
    except (TypeError, ValueError):
        return None


def _head_for_merge_base() -> str:
    """取「本分支头」——CI 的 PR checkout 是 merge commit，其第二父才是 PR 头。"""
    if os.environ.get("CI"):
        parents = (_git("rev-list", "--parents", "-n", "1", "HEAD") or "").split()
        if len(parents) >= 3:
            return parents[2]
    return "HEAD"


def _fork_point() -> str | None:
    """本分支相对 base 分支的分叉点（merge-base）；不可用时返回 None。"""
    bases = ["origin/main"] if os.environ.get("CI") else ["origin/main", "main"]
    head = _head_for_merge_base()
    for base in bases:
        if _git("rev-parse", "--verify", base) is None:
            continue
        merged = _git("merge-base", base, head)
        if merged:
            return merged.strip()
    return None


def _push_before_ref() -> str | None:
    """CI push 事件的「本次推送之前的那个提交」（`github.event.before`）。

    为什么需要它（2026-11-17 上线前审计 P1-23）：**直推 main** 时 `origin/main` 与
    `HEAD` 都指向本次推送的提交，于是 merge-base(origin/main, HEAD) == HEAD ——
    「分叉点」和「上次提交」两条参考都等于被推的这份基线，14 项棘轮全部自比自、
    恒绿。只有事件里的 `before` SHA 是真正的上一提交。
    删除分支 / 新建分支时该值是全零串，视为不可用。
    """
    raw = (os.environ.get(PUSH_BEFORE_ENV) or "").strip()
    if not raw or set(raw) == {"0"}:
        return None
    return raw


def resolve_baseline_refs() -> list[tuple[str, dict[str, int]]]:
    """列出参考基线：(说明, 计数)。

    - `GATE_BASELINE_REF` 显式指定时**只**用它（可为 git ref 或基线文件路径）；
      本地 pre-commit 用 HEAD = 本次提交的父提交 → 逐次提交把关；
    - CI push 事件（有 `github.event.before`）时**只**用该 SHA：直推 main 时其余两条
      参考都等于被推提交本身（见 :func:`_push_before_ref`），留着反而把上限抬到新值；
    - 否则用「分叉点」+「上次提交 HEAD」。

    取不到的参考一律略过，但调用方必须把「参考不可用」当**失败**（P1-23）：放行等于
    给了「让参考取不到即可关掉全部棘轮」的开关。
    """
    override = os.environ.get(BASELINE_REF_ENV)
    if override:
        counts = load_baseline_at_ref(override)
        return [(override, counts)] if counts is not None else []

    before = _push_before_ref()
    if before:
        counts = load_baseline_at_ref(before)
        if counts is None:
            # 取不到 = 浅克隆（fetch-depth<2）或 SHA 不在本地：**不能**退回自比自的
            # 分叉点/HEAD，否则又回到 P1-23 描述的那种"恒绿"。
            print(
                f"[BASELINE] 取不到 push 前提交 {before[:12]} 的基线"
                "（浅克隆？CI 需 actions/checkout fetch-depth: 0）。"
            )
            return []
        return [(f"push 前提交 {before[:8]}", counts)]

    refs: list[tuple[str, dict[str, int]]] = []
    fork = _fork_point()
    if fork:
        counts = load_baseline_at_ref(fork)
        if counts is not None:
            refs.append((f"分叉点 {fork[:8]}", counts))
    counts = load_baseline_at_ref("HEAD")
    if counts is not None:
        refs.append(("上次提交 HEAD", counts))
    return refs


def detect_baseline_raises(
    working: dict[str, int],
    references: list[tuple[str, dict[str, int]]],
) -> list[tuple[str, int, int, str]]:
    """列出被上调的基线项，返回 (键, 上限, 工作区值, 约束来源)。

    上限逐键取各参考基线中**最严**的那个（min）——基线不得高于本分支分叉点与
    上次提交中的任一取值，否则收紧会在下一次提交里被悄悄放松。
    参考侧没有的键（该门禁是分叉之后新增的）没有可比基线，不据此判违规。
    """
    violations: list[tuple[str, int, int, str]] = []
    for key in sorted(working):
        limits = [(label, counts[key]) for label, counts in references if key in counts]
        if not limits:
            continue
        label, ceiling = min(limits, key=lambda item: item[1])
        if working[key] > ceiling:
            violations.append((key, ceiling, working[key], label))
    # 反向（2026-10-24 P1）：参考侧有、工作区没有 = 有人删掉了基线键。
    # 只遍历工作区侧键时，删掉的键永远不会被判为「上调」，等于给了单条门禁的关闭开关。
    for label, counts in references:
        for key in sorted(counts):
            if key not in working:
                violations.append((key, counts[key], -1, f'{label}（基线键被删除）'))
    return violations


def check_baseline_ratchet(args, working: dict[str, int]) -> int:
    """基线「只降不升」守卫。返回 0 = 放行；1 = 基线被上调（应拒绝提交）。"""
    refs = resolve_baseline_refs()
    if not refs:
        # 2026-11-17 上线前审计 P1-23：参考不可用从「放行」改「失败」。
        # 放行等于把棘轮的总开关交给「让参考取不到」这件事本身 —— 浅克隆、缺
        # origin/main、基线文件缺失/形状损坏都会静默命中，14 项棘轮一起失效。
        # 逃生口与「上调」同款（显式、需在提交信息写明理由）。
        if (
            getattr(args, "allow_baseline_raise", False)
            or os.environ.get(ALLOW_BASELINE_RAISE_ENV) == "1"
            or (getattr(args, "update_baseline", False) and getattr(args, "force", False))
        ):
            print("[BASELINE] 参考基线不可用，已按显式放行继续。")
            return 0
        if getattr(args, "report", False):
            print("[BASELINE] 参考基线不可用（REPORT 模式不判定失败）。")
            return 0
        print("[FAIL] 参考基线不可用：无法证明基线没有被上调。")
        print("       2026-11-17 起「取不到参考」即失败（放行等于关掉全部棘轮）。")
        print("       CI：actions/checkout 需 fetch-depth: 0 并注入 GITHUB_EVENT_BEFORE；")
        print("       本地：GATE_BASELINE_REF=HEAD；确无参考的场景（如首次提交）用")
        print("             GATE_ALLOW_BASELINE_RAISE=1 显式放行并在提交信息写明理由。")
        return 1
    violations = detect_baseline_raises(working, refs)
    if not violations:
        return 0

    print("[BASELINE] 参考基线：")
    for label, _counts in refs:
        print(f"  · {label}")
    for key, ceiling, new, label in violations:
        if new < 0:
            print(f"  {key}: 基线键被删除（上限来自 {label}）")
        else:
            print(f"  {key}: {ceiling} → {new}（上限来自 {label}，基线被上调）")

    if (
        getattr(args, "allow_baseline_raise", False)
        or os.environ.get(ALLOW_BASELINE_RAISE_ENV) == "1"
        or (getattr(args, "update_baseline", False) and getattr(args, "force", False))
    ):
        print("[FORCE] 基线上调已显式放行。")
        return 0
    if getattr(args, "report", False):
        print("[BASELINE] 基线被上调（REPORT 模式不判定失败）。")
        return 0

    print("[FAIL] 门禁基线只允许下调（棘轮）。")
    print("       上调会把新增违规洗进基线，门禁随之恒绿。")
    print("       处置：先修掉新增违规；确需上调用 `--update-baseline --force`"
          " 并在提交信息写明理由，")
    print("             或本次提交临时设 GATE_ALLOW_BASELINE_RAISE=1。")
    return 1


def save_baseline(counts: dict[str, int]) -> None:
    payload = {
        "_comment": (
            "门禁基线（棘轮）。这些是当前存量违规数，不阻断；"
            "新增违规会被 scripts/quality_gate.py 拦下。数字只允许下调"
            "（P0-7 的 service_commit 9→12 是唯一一次例外，理由见 "
            "docs/TRANSACTION_BOUNDARY_GUIDE.md §4：2026-10-02 复核确认这 12 处 "
            "db.commit() 全部是既有代码，其中 3 处的 diff 只改了注释 —— 把旧的 "
            "'# independent-transaction' 旁路标记换成 '# manual-tx'，commit() 调用"
            "本身未变；旧正则正是靠那个标记静默豁免它们，改 AST 后才可见）。"
        ),
        "counts": counts,
    }
    BASELINE_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


# --------------------------------------------------------------------------
# 恒失败自检（--self-test）：人为违规 → 退出码非 0；移除违规 → 退出码 0
# --------------------------------------------------------------------------

_LONG_FUNC_BAD = (
    "def too_long():\n"
    + "".join(f"    value_{i} = {i}\n" for i in range(95))
    + "    return value_0\n"
)
_VUE_BAD = ("<template>\n" + "<div>cell</div>\n" * 420 + "</template>\n").encode()
_VUE_CLEAN = b"<template>\n<div>cell</div>\n</template>\n"
_TS_BAD = ("export const value = 1\n" * 620).encode()
_TS_CLEAN = b"export const value = 1\n"
# 30 个 if 分支 → 圈复杂度 31 > ruff.toml [lint.mccabe] max-complexity(25) → C901 命中
_COMPLEX_BAD = ("def f(x):\n" + "".join(f"    if x == {i}:\n        return {i}\n" for i in range(30))
                + "    return -1\n").encode()
_COMPLEX_CLEAN = b"def f(x):\n    return x\n"

# key -> ((违规文件名, 内容), (干净文件名, 内容))
SELFTEST_FIXTURES: dict[str, tuple[tuple[str, bytes], tuple[str, bytes]]] = {
    # layering 的探针目录会被当作 `--root`：直接放两个包（pkg_api / pkg_services）
    # 构造跨层边——services 包反向 import api 包即违规；干净用例只 import 同层模块。
    "layering": (
        ("pkg_api/__init__.py", b"def thing():\n    return 1\n"),
        ("pkg_services/__init__.py", b"def thing():\n    return 1\n"),
    ),
    "test_db_isolation": (
        ("probe.py", b"from fastapi_app.core.database import get_sync_engine\n"
                     b"engine = get_sync_engine()\n"),
        ("probe.py", b"from fastapi_app.tests._test_db_guard import resolve_test_db_url\n"
                     b"url = resolve_test_db_url()\n"),
    ),
    "bare_except": (
        ("probe.py", b"try:\n    pass\nexcept:\n    pass\n"),
        ("probe.py", b"try:\n    pass\nexcept ValueError:\n    pass\n"),
    ),
    "function_length": (
        ("probe.py", _LONG_FUNC_BAD.encode()),
        ("probe.py", b"def ok():\n    return 1\n"),
    ),
    "vue_component_length": (
        ("probe.vue", _VUE_BAD),
        ("probe.vue", _VUE_CLEAN),
    ),
    "ts_module_length": (
        ("probe.ts", _TS_BAD),
        ("probe.ts", _TS_CLEAN),
    ),
    "service_commit": (
        ("probe.py", b"async def probe(db):\n    await db.commit()\n"),
        ("probe.py", b"async def probe(db):\n    await db.flush()\n"),
    ),
    "bom": (
        ("probe.py", b"\xef\xbb\xbfvalue = 1\n"),
        ("probe.py", b"value = 1\n"),
    ),
    "complexity": (
        ("probe.py", _COMPLEX_BAD),
        ("probe.py", _COMPLEX_CLEAN),
    ),
    "loop_shadow": (
        ("probe.py", b"for x in []:\n    for x in []:\n        pass\n"),
        ("probe.py", b"for x in []:\n    for y in []:\n        pass\n"),
    ),
    # 探针必须**同时**缺授权与缺幂等：只缺一项时若检查器退化成只看另一项，
    # 自检仍然会绿，等于没验证到。
    "semantic_guards": (
        (
            "probe_endpoints.py",
            b"from fastapi import APIRouter\n\n"
            b"router = APIRouter(prefix=\'/orders\')\n\n\n"
            b"@router.post(\'/create\')\n"
            b"async def create_order(payload: dict):\n"
            b"    return payload\n",
        ),
        (
            "probe_endpoints.py",
            b"from fastapi import APIRouter, Depends, Header\n\n"
            b"router = APIRouter(prefix=\'/orders\')\n\n\n"
            b"@router.post(\'/create\')\n"
            b"async def create_order(\n"
            b"    payload: dict,\n"
            b"    idempotency_key: str = Header(alias=\'Idempotency-Key\'),\n"
            b"    _user=Depends(require_permission(\'order_create\')),\n"
            b"):\n"
            b"    return payload\n",
        ),
    ),
}
SELFTEST_RUFF_PROBE = (("probe.py", b"import os\n"), ("probe.py", b"import sys\n\nprint(sys.path)\n"))


def _selftest_probe_run(gate_key: str, probe_dir: Path) -> tuple[int, str]:
    proc = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--only", gate_key,
         "--probe-dir", str(probe_dir)],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
    )
    return proc.returncode, ((proc.stdout or "") + (proc.stderr or ""))


def _run_script(argv: list[str]) -> tuple[int, str]:
    """直接跑子脚本（用于不接受 --probe-dir 的门禁做端到端自检）。"""
    proc = subprocess.run(
        argv,
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
    )
    return proc.returncode, ((proc.stdout or "") + (proc.stderr or ""))


def _pip_audit_fixtures(max_days: int, today: date) -> list[tuple[str, bool, str]]:
    """返回 [(说明, 期望有无问题, TOML 文本)]，用于策略层合成自检。"""
    header = "[[tool.code-quality.pip-audit-ignores]]\n"
    return [
        ("过期条目", True,
         header + 'id = "PYSEC-2026-0001"\nreason = "自检用"\nexpires = "2020-01-01"\n'),
        ("僵尸条目", True,
         header + 'id = "PYSEC-1999-9999"\nreason = "自检用"\nexpires = "2099-01-01"\n'),
        ("超上限", True,
         header + f'id = "PYSEC-2026-0001"\nreason = "自检用"\nexpires = "{today.year + 5}-01-01"\n'),
        ("缺 reason", True,
         header + 'id = "PYSEC-2026-0001"\nexpires = "2099-01-01"\n'),
        ("合规条目", False,
         header + f'id = "PYSEC-2026-0001"\nreason = "等待上游修复"\n'
                  f'expires = "{(today + timedelta(days=90)).isoformat()}"\n'),
    ]



def _bandit_fixtures() -> list[tuple[str, bool, object]]:
    """返回 [(说明, 期望判为硬错误, bandit JSON 载荷)]，用于报告解析层合成自检。"""
    finding = {
        "filename": "fastapi_app/probe.py", "line_number": 7, "test_id": "B608",
        "issue_text": "hardcoded_sql_expressions", "issue_severity": "MEDIUM",
    }
    return [
        ("干净报告", False, {"errors": [], "results": []}),
        ("有发现（不是硬错误，交给棘轮判）", False, {"errors": [], "results": [finding, finding]}),
        ("含扫描错误", True, {"errors": ["syntax error in probe.py"], "results": []}),
        ("缺 results 数组", True, {"errors": []}),
        ("顶层不是 object", True, ["not", "a", "dict"]),
    ]



def run_selftest(gates: tuple[Gate, ...], thresholds: dict[str, int], audit_report: str | None) -> int:
    """恒失败自检：人为违规 → 退出码非 0；移除违规 → 退出码 0。"""
    import tomllib

    lines: list[str] = []
    failures: list[str] = []
    today = date.today()
    max_days = thresholds["pip_audit_max_days"]
    # 探针目录必须**位于仓库内**：多个子脚本用 file.relative_to(PROJECT_ROOT) 生成相对路径，
    # 仓库外的临时目录会让它们抛 ValueError（表现为门禁 ERROR 而非 REGRESS）。
    # 故在仓库根下开临时目录，并在 finally 里无条件清理。
    tmp_root = Path(tempfile.mkdtemp(prefix="_qgate_selftest_", dir=PROJECT_ROOT))

    def report(ok: bool, message: str) -> None:
        lines.append(f"{SELFTEST_PREFIX} {'PASS' if ok else 'FAIL'} {message}")
        if not ok:
            failures.append(message)

    try:
        for gate in gates:
            lines.append(f"{SELFTEST_PREFIX} >> 门禁 {gate.key}（mode={gate.mode}）")

            # 决策层：合成载荷 —— 计数高于基线必须判 REGRESS，拿不到计数必须保守失败
            if gate.mode == MODE_JSON:
                report(
                    _json_count(gate, '{"' + gate.count_key + '": 3}') == 3
                    and _json_count(gate, "这不是 JSON") is None,
                    f"{gate.key}: JSON 计数语义解析（3 → 3；非 JSON → None）",
                )
                report(
                    evaluate(gate, GateOutcome(1, 2, ""), 1).status == "REGRESS",
                    f"{gate.key}: 合成载荷 2 处 > 基线 1 → REGRESS",
                )
                report(
                    evaluate(gate, GateOutcome(1, None, "", "输出不可解析"), 0).status == "ERROR",
                    f"{gate.key}: 拿不到机器可读计数 → 保守 ERROR（绝不静默记 0）",
                )
            elif gate.mode == MODE_EXIT:
                report(
                    evaluate(gate, GateOutcome(1, None, "", unknown_violation=True), 0).status
                    == "REGRESS",
                    f"{gate.key}: 退出码非 0 → REGRESS",
                )
                report(
                    evaluate(gate, GateOutcome(0, 0, ""), 0).status == "OK",
                    f"{gate.key}: 退出码 0 → OK",
                )
            elif gate.mode == MODE_RUFF:
                report(
                    _ruff_count('[{"code": "F401", "filename": "x.py"}]') == 1
                    and _ruff_count("not-json") is None,
                    "ruff: --output-format json 诊断数语义解析（1 → 1；非 JSON → None）",
                )
                report(
                    evaluate(gate, GateOutcome(1, 1, ""), 0).status == "REGRESS",
                    "ruff: 1 条诊断 > 基线 0 → REGRESS",
                )
            elif gate.mode == MODE_PIP_AUDIT:
                for label, expect_problem, toml_text in _pip_audit_fixtures(max_days, today):
                    entries = tomllib.loads(toml_text)["tool"]["code-quality"]["pip-audit-ignores"]
                    problems, _expiring, _total = audit_ignores(
                        entries, max_days, today, {"PYSEC-2026-0001"}
                    )
                    report(
                        bool(problems) is expect_problem,
                        f"pip-audit: {label} → 判定有问题={bool(problems)}（期望 {expect_problem}）",
                    )
                report(
                    evaluate(gate, GateOutcome(1, 1, ""), 0).status == "REGRESS",
                    "pip-audit: 1 个策略问题 > 基线 0 → REGRESS",
                )
            elif gate.mode == MODE_BANDIT:
                for label, expect_problem, payload in _bandit_fixtures():
                    _count, hard_error, _details = _bandit_summary(payload)
                    report(
                        (hard_error is not None) is expect_problem,
                        f"bandit: {label} → 硬错误={hard_error is not None}"
                        f"（期望 {expect_problem}）",
                    )
                report(
                    evaluate(gate, GateOutcome(0, 1, ""), 0).status == "REGRESS",
                    "bandit: 1 处发现 > 基线 0 → REGRESS",
                )

            # 端到端：真子脚本 + 真 runner（--probe-dir），双向验证退出码
            fixture = None
            if gate.key in SELFTEST_FIXTURES:
                fixture = SELFTEST_FIXTURES[gate.key]
            elif gate.mode == MODE_RUFF:
                fixture = SELFTEST_RUFF_PROBE
            if fixture is None:
                lines.append(
                    f"{SELFTEST_PREFIX} SKIP {gate.key}: 该门禁不接受路径覆盖，"
                    "端到端方向由上面的决策层断言覆盖"
                )
                continue

            probe_dir = tmp_root / gate.key
            probe_dir.mkdir(parents=True, exist_ok=True)
            bad_name, bad_bytes = fixture[0]
            clean_name, clean_bytes = fixture[1]
            if gate.key == "layering":
                # 端到端直接调子脚本：探针根下建单一包 probe，services 反向 import api。
                probe_root = probe_dir / "probe"
                (probe_root / "api").mkdir(parents=True, exist_ok=True)
                (probe_root / "services").mkdir(parents=True, exist_ok=True)
                (probe_root / "api" / "__init__.py").write_bytes(b"def thing():\n    return 1\n")
                bad = probe_root / "services" / "__init__.py"
                bad.write_bytes(b"from probe.api import thing\n")
                rc_bad, out_bad = _run_script(
                    [sys.executable, str(PROJECT_ROOT / "scripts" / "check_layering.py"),
                     "--root", str(probe_root)]
                )
                report(rc_bad != 0, f"{gate.key}: 人为违规 → 子脚本退出码 {rc_bad}（要求非 0）")
                report("services → api" in out_bad, f"{gate.key}: 人为违规 → 报告指出 services → api")
                bad.write_bytes(b"def thing():\n    return 1\n")
                rc_good, _ = _run_script(
                    [sys.executable, str(PROJECT_ROOT / "scripts" / "check_layering.py"),
                     "--root", str(probe_root)]
                )
                report(rc_good == 0, f"{gate.key}: 移除违规 → 子脚本退出码 {rc_good}（要求 0）")
                continue
            (probe_dir / bad_name).write_bytes(bad_bytes)
            rc_bad, out_bad = _selftest_probe_run(gate.key, probe_dir)
            report(rc_bad != 0, f"{gate.key}: 人为违规 → runner 退出码 {rc_bad}（要求非 0）")
            report("REGRESS" in out_bad, f"{gate.key}: 人为违规 → 报告里出现 REGRESS")
            (probe_dir / bad_name).unlink()
            (probe_dir / clean_name).write_bytes(clean_bytes)
            rc_good, _ = _selftest_probe_run(gate.key, probe_dir)
            report(rc_good == 0, f"{gate.key}: 移除违规 → runner 退出码 {rc_good}（要求 0）")
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)

    for line in lines:
        print(line)
    if any("[FAIL]" in line for line in lines):
        failures.append("自检输出里出现了 [FAIL] 字面量")
    print()
    if failures:
        print(f"{SELFTEST_PREFIX} 失败 {len(failures)} 项：")
        for item in failures:
            print(f"{SELFTEST_PREFIX}   - {item}")
        return 1
    passed = sum(1 for line in lines if " PASS " in line)
    print(f"{SELFTEST_PREFIX} 全部通过：{passed} 项断言")
    return 0


def apply_update_baseline(args, hard_failure: bool, regressions, counts_now) -> int:
    """处理 --update-baseline（2026-10-17 审计 AUD-24）。

    棘轮的放松方向必须有机器拦截：存在新增违规（REGRESS）时拒绝写入新基线，
    否则一条命令就能把「新增 N 处违规」洗成新基线。确需上调时必须显式 --force，
    并打印逐门禁 old → new 供评审留痕。
    """
    if hard_failure:
        print("[ERROR] 有门禁拿不到机器可读计数，拒绝重建基线（避免把异常写成基线）。")
        return 2
    if getattr(args, 'only', None) or getattr(args, 'probe_dir', None):
        # 2026-10-18 OCR 评审：--only/--probe-dir 只跑部分门禁，counts_now 缺键，
        # 写回会删掉其余门禁基线 → 它们永远判 NEW，棘轮被静默拆除。
        print("[ERROR] --update-baseline 不能与 --only / --probe-dir 同时使用（会丢失其他门禁基线）。")
        return 2
    if regressions and not args.force:
        print(
            "[ERROR] 存在新增违规，拒绝重建基线（这会让棘轮放松）。"
            "确需上调请显式加 --force。"
        )
        return 2
    if regressions and args.force:
        print("[FORCE] 基线将上调：")
        for gate, _outcome, judgement in regressions:
            print(f"  {gate.key}: {judgement.base} → {judgement.count}")
    save_baseline(counts_now)
    print(f"[OK] 基线已更新：{BASELINE_PATH.relative_to(PROJECT_ROOT)}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="统一代码质量门禁（基线棘轮）")
    parser.add_argument("--report", action="store_true", help="只报告，不判定失败")
    parser.add_argument("--update-baseline", action="store_true", help="用当前结果重建基线")
    parser.add_argument(
        "--force",
        action="store_true",
        help="配合 --update-baseline：允许在存在新增违规时上调基线（会打印 old→new）",
    )
    parser.add_argument(
        "--allow-baseline-raise",
        action="store_true",
        help="允许基线相对参考基线被上调（棘轮只降不升；显式放行需说明理由）",
    )
    parser.add_argument(
        "--baseline-check",
        action="store_true",
        help="只做基线「只降不升」检查（不跑全仓扫描），供 pre-commit 快速校验",
    )
    parser.add_argument("--verbose", action="store_true", help="打印失败门禁的机器可读输出")
    parser.add_argument("--only", help="只运行指定门禁（key）")
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="恒失败自检：制造违规断言退出码非 0，移除违规断言退出码 0",
    )
    parser.add_argument(
        "--probe-dir",
        help="[仅自检/调试] 把扫描范围覆盖为临时目录，并按基线 0 判定",
    )
    parser.add_argument(
        "--audit-report", help="pip-audit --format json 的输出文件（僵尸豁免判定用）"
    )
    parser.add_argument(
        "--security-report",
        help="bandit -f json 的输出文件（CI 的 security-report.json）；不给则现场跑 bandit",
    )
    args = parser.parse_args()

    thresholds = load_thresholds()
    baseline = load_baseline()
    if baseline is None:
        print(
            "[ERROR] 基线文件缺失或损坏，拒绝继续（保守失败，避免静默全绿）。"
            f"期望路径：{BASELINE_PATH}"
        )
        return 2

    selected = tuple(g for g in GATES if not args.only or g.key == args.only)
    if not selected:
        print(f"[ERROR] 未知门禁：{args.only}；可选：{', '.join(g.key for g in GATES)}")
        return 2

    if args.self_test:
        return run_selftest(selected, thresholds, args.audit_report)

    if args.baseline_check:
        # 纯基线提交用：不跑全仓扫描，只判「只降不升」。
        return check_baseline_ratchet(args, baseline)

    probe_dir: Path | None = None
    if args.probe_dir:
        probe_dir = Path(args.probe_dir).resolve()
        if not probe_dir.is_dir():
            print(f"[ERROR] --probe-dir 不是目录：{probe_dir}")
            return 2
        if len(selected) != 1:
            print("[ERROR] --probe-dir 必须与 --only <单个门禁> 一起使用")
            return 2
        if not selected[0].accepts_paths:
            print(f"[ERROR] 门禁 {selected[0].key} 不接受路径覆盖，无法用 --probe-dir")
            return 2

    if probe_dir is None and not args.update_baseline:
        # 先判基线（快速失败）：基线被上调时不必再跑全仓扫描。
        if check_baseline_ratchet(args, baseline) != 0:
            return 1

    results: list[tuple[Gate, GateOutcome, Judgement]] = []
    for gate in selected:
        outcome = run_gate(gate, thresholds, probe_dir, args.audit_report, args.security_report)
        base: int | None = 0 if probe_dir is not None else baseline.get(gate.key)
        results.append((gate, outcome, evaluate(gate, outcome, base)))

    print("=" * 78)
    print("代码质量门禁报告（基线棘轮）")
    print("=" * 78)
    print(
        f"阈值：函数 ≤{thresholds['max_function_length']} 行 / "
        f"Vue 组件 ≤{thresholds['max_vue_component_length']} 行 / "
        f"TS 模块 ≤{thresholds['max_ts_module_length']} 行 / "
        f"pip-audit 豁免单条 ≤{thresholds['pip_audit_max_days']} 天"
    )
    if probe_dir is not None:
        print(f"[PROBE] 扫描范围被 --probe-dir 覆盖为：{probe_dir}")
        print("[PROBE] 该模式下基线按 0 判定，仅用于 --self-test / 本地调试。")
    print()

    hard_failure = False
    counts_now: dict[str, int] = {}
    regressions: list[tuple[Gate, GateOutcome, Judgement]] = []
    improvements: list[Judgement] = []

    for gate, outcome, judgement in results:
        print(judgement.line)
        for note in outcome.notes:
            print(f"  {'':>8}  · {note}")
        if judgement.status == "ERROR":
            hard_failure = True
            continue
        if judgement.count is not None:
            counts_now[gate.key] = judgement.count
        elif gate.key in baseline:
            # 计数未知（MODE_EXIT 门禁失败时 count=None 但判为 REGRESS 而非 ERROR，
            # 不会触发 hard_failure）——沿用旧基线值。否则 --update-baseline 会把
            # bom / alembic_heads 这类键整条丢掉，等于悄悄取消了它们的棘轮。
            counts_now[gate.key] = baseline[gate.key]
        if judgement.status == "REGRESS":
            regressions.append((gate, outcome, judgement))
        elif judgement.status == "TIGHTEN":
            improvements.append(judgement)

    if regressions:
        print()
        print("-" * 78)
        print("必须修复（新增违规）")
        print("-" * 78)
        for gate, outcome, judgement in regressions:
            now = judgement.count if judgement.count is not None else "未知"
            print(f"\n● {gate.title}：{judgement.base} → {now}")
            print(f"  通过标准：{gate.fix_hint}")
            if args.verbose and outcome.output:
                print("  --- 机器可读输出 ---")
                for line in outcome.output.splitlines():
                    print(f"  {line}")

    if improvements:
        print()
        print("可以收紧基线（建议稍后执行 `--update-baseline`）")
        for judgement in improvements:
            print(f"  ● {judgement.line.strip()}")

    print()
    if args.report:
        print("[REPORT 模式] 不判定失败。")
        return 0
    if args.update_baseline:
        # 重建基线时比的是**实测计数**（即将写入的新基线），不是旧基线。
        if check_baseline_ratchet(args, counts_now) != 0:
            print("[ERROR] 新基线高于参考基线，拒绝写回（棘轮只降不升）。")
            return 2
        return apply_update_baseline(args, hard_failure, regressions, counts_now)
    if hard_failure or regressions:
        print("[FAIL] 存在新增质量问题，请修复后重试。")
        return 1
    print("[PASS] 无新增质量问题。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
