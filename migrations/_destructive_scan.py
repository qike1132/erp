"""迁移文件「破坏性 DDL」静态扫描器。

用途
----
`test_migration_autogenerate_safety.py` 依赖本模块，对 `migrations/versions/`
下每个迁移文件做 AST 扫描，提取其中的破坏性 DDL 调用（DROP TABLE/INDEX/COLUMN/
CONSTRAINT 等），与 `migrations/destructive_ddl_baseline.json` 基线比对：
**新增的破坏性语句即判失败**（棘轮 ratchet，允许清理减少、不允许悄悄新增）。

为什么需要它
------------
`alembic revision --autogenerate` 若误连生产库，会依据生产库的历史堆积生成
一批 `DROP INDEX` / `DROP TABLE` / `DROP COLUMN`（都是「库有、模型无」的对象）。
这些语句一旦提交就会在别处重放成破坏性 DDL。本扫描在**提交前**把它们拦下：
新出现的破坏性语句必须先人工审阅，再显式更新基线。

基线更新
--------
    python -m migrations._destructive_scan --update-baseline

仅在**确已人工审阅**这些破坏性语句后执行；更新基线的提交须说明理由。

已知局限
--------
扫描 AST 字面量与 f-string（`JoinedStr`，插值渲染为 `{表达式}`），支持
`op.execute(...)` / `op.execute(text(...))` 及其 f-string 形式。

2026-12-03（C1）起，下面这些「先存进变量再传入」的写法也能追溯到：

- 模块级变量绑定：`STMT = 'DROP ...'` 后 `op.execute(STMT)`；
- 列表/元组字面量：`run_concurrently(['DROP ...', 'CREATE ...'])` 逐条展开；
- 本地函数返回的语句列表：`for stmt in _statements(): op.execute(stmt)`；
- 包装函数实参里的 `op.drop_*`：`_helper()` 体内直接调破坏性 API，上层调用也登记。

仍不追踪（需人工审阅）：`%`/`+` 字符串拼接、`str.format()`、从参数传入的变量
（如 `def upgrade(stmt)`）、跨模块常量。这些不是 autogenerate 的产物形态。
"""

from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
VERSIONS_DIR = REPO_ROOT / "migrations" / "versions"
BASELINE_PATH = REPO_ROOT / "migrations" / "destructive_ddl_baseline.json"

# 直接调用（op.<name> 或裸名）即构成破坏性 DDL 的函数名
_DESTRUCTIVE_CALLS = frozenset({
    "drop_table",
    "drop_index",
    "drop_column",
    "drop_constraint",
    # migrations/_legacy_base_guard.py 提供的带守卫包装，语义同样是删除
    "drop_table_if_exists",
    "drop_table_if_empty",
    "drop_index_if_exists",
    "drop_column_if_absent",
    "drop_column_if_exists",
    "drop_constraint_if_exists",
})

# 裸 SQL（op.execute("DROP ...")）的识别关键字。
# 必须带 DDL 宾语，避免把 'DROP is not destructive in prose' 这类普通字符串误判成 SQL。
# `DROP NOT NULL` / `DROP DEFAULT` 是列约束变更，同样属于破坏性 DDL。
_DROP_SQL_RE = re.compile(
    r"\bDROP\s+(?:INDEX|TABLE|COLUMN|CONSTRAINT|TYPE|SCHEMA|VIEW|SEQUENCE|TRIGGER|"
    r"FUNCTION|EXTENSION|MATERIALIZED|DATABASE|POLICY|NOT\s+NULL|DEFAULT)\b",
    re.IGNORECASE,
)

# 直接调用（op.<name> 或裸名）即构成破坏性 DDL 的函数名
_RAW_SQL_CALLS = frozenset({"execute"})

# 已知的「执行一批 DDL」包装函数：只有这些函数的实参才按 SQL 展开。
# 不对任意函数实参展开——那会把异常文案（如 001 的「DROP SCHEMA ... 请用备份恢复」）
# 误判成可执行 SQL。新增包装函数时把名字加到这里。
_DDL_WRAPPER_CALLS = frozenset({
    "run_concurrently",
    "execute_if_columns_exist",
    "exec_concurrently",
    "run_ddl",
    "execute_ddl",
    "apply_statements",
})


def _looks_like_drop_sql(text: str) -> bool:
    return _DROP_SQL_RE.search(text) is not None



def _callee_name(node: ast.Call) -> str | None:
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def _norm_call_name(name: str | None) -> str | None:
    """去掉调用名的前导下划线，让私有 helper 与公开名等价。

    B-02（2026-12-05 审计）：`_DDL_WRAPPER_CALLS` 只收无下划线的 `run_concurrently`，
    而迁移 127/128 实际用的全是 `_run_concurrently` —— 白名单不命中，
    走 `elif name in _RAW_SQL_CALLS` 落空 → **5 条 `DROP INDEX CONCURRENTLY`
    全部 0 命中**，破坏性 DDL 棘轮门禁对这两个迁移恒绿。

    私有 helper（`_` 前缀）是同一语义的实现细节，不该让门禁失效。
    只剥前导下划线，不改其余部分：`run_concurrently` / `_run_concurrently` 等价，
    `_x` 与 `x` 等价，但 `run_concurrently_v2` 不会误配 `run_concurrently`。
    """
    if name is None:
        return None
    return name.lstrip('_') or name


def _render_str_node(node: ast.AST) -> str | None:
    """把字符串表达式渲染成可判定的文本。

    除字面量外还支持 f-string（``ast.JoinedStr``）：常量片段原样保留，插值
    位置记为 ``{…}``。迁移里常见 ``op.execute(sa.text(f'DROP INDEX ... {name}'))``，
    只认 ``ast.Constant`` 会整类漏扫（P1-07）。
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for value in node.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parts.append(value.value)
            elif isinstance(value, ast.FormattedValue):
                # 保留变量名/表达式，避免同一迁移里「同模板不同对象」的两条 DROP 折叠
                parts.append('{' + ast.unparse(value.value) + '}')
            else:
                parts.append('{…}')
        return ''.join(parts)
    return None


def _string_args(node: ast.Call, limit: int = 2) -> list[str]:
    """提取调用的字符串实参；对 `text("...")` / `sa.text("...")` 包裹的再解一层。

    裸 SQL 常写作 `op.execute(text("DROP ..."))` —— 字符串在 `text(...)` 调用里，
    不是 `execute` 的直接实参，故需下钻一层，否则会漏掉这类破坏性 DDL。
    f-string 同样支持（见 :func:`_render_str_node`）。
    """
    out: list[str] = []
    for arg in node.args:
        value = _render_str_node(arg)
        if value is None and isinstance(arg, ast.Call) and _callee_name(arg) == "text":
            for inner in arg.args:
                value = _render_str_node(inner)
                if value is not None:
                    break
        if value is not None:
            out.append(" ".join(value.split()))
        if len(out) >= limit:
            break
    return out


def scan_source(source: str) -> list[str]:
    """返回一段迁移源码里的破坏性 DDL 签名列表（已排序去重）。"""
    tree = ast.parse(source)
    assignments, functions = _collect_scopes(tree)
    _register_return_values(assignments, functions)
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        raw_name = _callee_name(node)
        if raw_name is None:
            continue
        # B-02：私有 helper（`_` 前缀）与公开名等价，否则 `_run_concurrently`
        # 会绕过白名单让门禁恒绿。
        name = _norm_call_name(raw_name)
        if name is None:
            continue
        if name in _DESTRUCTIVE_CALLS:
            found.add(_destructive_signature(name, node, assignments))
        elif name in _RAW_SQL_CALLS:
            for sql in _resolve_strings(node, assignments, limit=1):
                if _looks_like_drop_sql(sql):
                    found.add(f"execute:{sql[:80]}")
        elif name in _DDL_WRAPPER_CALLS:
            # C1：包装函数（如 run_concurrently）的实参里可能藏着语句列表/元组
            found.update(_expand_container_args(node, assignments))
    return sorted(found)


def _register_return_values(
    assignments: dict[str, list[ast.AST]],
    functions: dict[str, list[ast.AST]],
) -> None:
    """把 `def _helper(): ... return X` 的返回值登记到 X 名下，供调用点展开。

    只登记 `return <表达式>`；`return out` 里的 `out` 本身已在 assignments 里，
    递归解析会自然展开。
    """
    for name, nodes in functions.items():
        for fn in nodes:
            for stmt in ast.walk(fn):
                if isinstance(stmt, ast.Return) and stmt.value is not None:
                    assignments.setdefault(name, []).append(stmt.value)


# ---------------------------------------------------------------------------
# C1（2026-12-03）：变量 / 列表 / 本地函数追溯
#
# 旧实现只取调用点的直接字符串实参，因此 `op.execute(stmt)`、`run_concurrently([...])`
# 与 `for x in _helper(): op.execute(x)` 全部 0 命中（pg_standalone_116/122 实测）。
# 下面三个辅助函数把「实参」解析到字面量/容器元素/本地函数体内，仍只做静态 AST。
# ---------------------------------------------------------------------------

_MAX_DEPTH = 4


def _collect_scopes(tree: ast.AST) -> tuple[dict[str, list[ast.AST]], dict[str, list[ast.AST]]]:
    """收集模块级赋值与本地函数定义：{名字: [值节点]}、{函数名: [函数节点]}。"""
    assignments: dict[str, list[ast.AST]] = {}
    functions: dict[str, list[ast.AST]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    assignments.setdefault(target.id, []).append(node.value)
                elif isinstance(target, (ast.Tuple, ast.List)):
                    for elt in target.elts:
                        if isinstance(elt, ast.Name):
                            assignments.setdefault(elt.id, []).append(node.value)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value:
            assignments.setdefault(node.target.id, []).append(node.value)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("extend", "append") and node.args:
            # out = []; out.extend([...]) / out.append(x)：把追加内容登记到目标名下
            target = node.func.value
            if isinstance(target, ast.Name):
                assignments.setdefault(target.id, []).append(node.args[0])
        elif isinstance(node, (ast.For, ast.AsyncFor)) and isinstance(node.target, ast.Name):
            # 循环变量：for stmt in _statements():  →  stmt 的可能值就是迭代源的元素
            assignments.setdefault(node.target.id, []).append(node.iter)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions.setdefault(node.name, []).append(node)
    return assignments, functions


def _container_values(node: ast.AST) -> list[ast.AST]:
    """列表/元组/集合字面量的元素；`out.extend([...])` / `out.append(x)` 也展开。"""
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return list(node.elts)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        if node.func.attr in ("extend", "append") and node.args:
            return _container_values(node.args[0]) if node.func.attr == "extend" else [node.args[0]]
    return [node]


def _resolve_values(
    node: ast.AST,
    assignments: dict[str, list[ast.AST]],
    depth: int = 0,
) -> list[ast.AST]:
    """把表达式解析成可能的叶子值：变量→赋值右值，容器→元素，本地函数→return 值。"""
    if depth > _MAX_DEPTH:
        return [node]
    if isinstance(node, ast.Name) and node.id in assignments:
        out: list[ast.AST] = []
        for value in assignments[node.id]:
            # `out = []` 的空容器本身不产出内容，跳过以免干扰 extend/append 的登记
            if isinstance(value, (ast.List, ast.Tuple, ast.Set)) and not value.elts:
                continue
            out.extend(_resolve_values(value, assignments, depth + 1))
        return out
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        out = []
        for elt in node.elts:
            out.extend(_resolve_values(elt, assignments, depth + 1))
        return out
    if isinstance(node, ast.Call):
        # 列表推导 / extend([...]) / append(x) 的产出
        if isinstance(node.func, ast.Attribute) and node.func.attr in ("extend", "append") and node.args:
            inner = node.args[0]
            return _resolve_values(inner, assignments, depth + 1) if node.func.attr == "extend" else [inner]
        if isinstance(node.func, ast.Name) and node.func.id in assignments:
            # 本地函数调用：返回值已由 _register_return_values 登记在函数名下
            out = []
            for value in assignments[node.func.id]:
                out.extend(_resolve_values(value, assignments, depth + 1))
            return out
    return [node]


def _resolve_strings(
    node: ast.Call,
    assignments: dict[str, list[ast.AST]],
    limit: int = 2,
) -> list[str]:
    """提取调用的字符串实参；变量/列表展开后再取，`text(...)` 再解一层。

    ``limit`` 限制的是**实参个数**，不是展开后的叶子数：一个列表变量可能展开出
    多条 DROP（如 116 的 `_swap_index_predicates()` 同时返回 `_old` 与 `_v2`）。
    """
    out: list[str] = []
    for arg in node.args[:limit]:
        for leaf in _resolve_values(arg, assignments):
            value = _render_str_node(leaf)
            if value is None and isinstance(leaf, ast.Call) and _callee_name(leaf) == "text":
                for inner in leaf.args:
                    value = _render_str_node(inner)
                    if value is not None:
                        break
            if value is not None:
                out.append(" ".join(value.split()))
    return out


def _destructive_signature(
    name: str,
    node: ast.Call,
    assignments: dict[str, list[ast.AST]],
) -> str:
    args = _resolve_strings(node, assignments)
    if not args:
        # 参数是变量/循环变量但解析不出字面量（如 `op.drop_index(name)`）时，
        # 至少记录「这里有一次破坏性调用」——调用本身必须被看见。
        return f"{name}:<dynamic>"
    return f"{name}:{'|'.join(args)}"


def _expand_container_args(
    node: ast.Call,
    assignments: dict[str, list[ast.AST]],
) -> set[str]:
    """包装函数实参里的语句：字符串按裸 SQL 判 DROP，嵌套调用交给 ast.walk。"""
    out: set[str] = set()
    for arg in node.args:
        for leaf in _resolve_values(arg, assignments):
            value = _render_str_node(leaf)
            if value is not None:
                if _looks_like_drop_sql(value):
                    out.add(f"execute:{' '.join(value.split())[:80]}")
    return out


def scan_versions_dir(versions_dir: Path | None = None) -> dict[str, list[str]]:
    """扫描 `migrations/versions/*.py`，返回 {相对路径: [破坏性签名...]}（仅含非空项）。"""
    versions_dir = versions_dir or VERSIONS_DIR
    result: dict[str, list[str]] = {}
    for path in sorted(versions_dir.glob("*.py")):
        if path.name == "__init__.py":
            continue
        sigs = scan_source(path.read_text(encoding="utf-8"))
        if sigs:
            rel = path.relative_to(REPO_ROOT).as_posix()
            result[rel] = sigs
    return result


def load_baseline(path: Path | None = None) -> dict[str, list[str]]:
    path = path or BASELINE_PATH
    data = json.loads(path.read_text(encoding="utf-8"))
    return data.get("files", {})


def find_new_destructive_ops(
    current: dict[str, list[str]], baseline: dict[str, list[str]]
) -> dict[str, list[str]]:
    """返回「相对基线新增」的破坏性语句（按文件）。基线里多出的（已清理）不算问题。"""
    new: dict[str, list[str]] = {}
    for file, sigs in current.items():
        allowed = set(baseline.get(file, []))
        extra = [s for s in sigs if s not in allowed]
        if extra:
            new[file] = extra
    return new


def write_baseline(current: dict[str, list[str]], path: Path | None = None) -> None:
    path = path or BASELINE_PATH
    payload = {
        "_comment": (
            "迁移破坏性 DDL 棘轮基线：由 python -m migrations._destructive_scan "
            "--update-baseline 生成。只在人工审阅后更新；更新需在提交信息里说明理由。"
        ),
        "files": {k: sorted(v) for k, v in sorted(current.items())},
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _main(argv: list[str]) -> int:
    current = scan_versions_dir()
    if "--update-baseline" in argv:
        write_baseline(current)
        print(f"已写入基线 {BASELINE_PATH}（{len(current)} 个文件）")
        return 0
    new = find_new_destructive_ops(current, load_baseline())
    if new:
        print("发现新增的破坏性 DDL（未在基线中）：")
        for f, sigs in new.items():
            print(f"  {f}")
            for s in sigs:
                print(f"     - {s}")
        print("\n如确为人工审阅后有意为之，请执行：")
        print("  python -m migrations._destructive_scan --update-baseline")
        return 1
    print("OK：无新增破坏性 DDL")
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
