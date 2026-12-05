#!/usr/bin/env python3
r"""分层依赖方向检查（AST 静态判定）。

检查 `fastapi_app/` 内的跨层 import 是否违反既定方向：

    api  → services → models/shared_models
    core 是组合根，允许 import services（AGENTS.md §2，契约未禁止）
    utils / fastapi_app.utils 是通用工具层，不得反向 import services/api/models

判定口径（与 2026-12-03 第二轮盘点一致）：
1. 只解析**真实模块边**：`from a.b.c import X` 解析到最深的已存在模块，不把父包
   前缀算成边（否则 SCC 会膨胀成假象）。
2. 父包/子模块关系（`a.b` ↔ `a.b.c`）不判违规——它们是同一个包内部的结构。
3. `api` 层跨域横向依赖（`endpoints/foo` → `endpoints/bar`）单独计数；router.py
   是挂载器，豁免。
4. 测试目录（`tests/`、`fastapi_app/tests/`）不参与判定。

输出：
    python scripts/check_layering.py            # 人类可读报告
    python scripts/check_layering.py --json     # {"violations":[...],"total":N,"scan_dir":...}
    python scripts/check_layering.py --report   # 只报告，退出码恒 0
    python scripts/check_layering.py --self-test # 合成正例/反例自检

退出码：0 无违规（或 --report/--self-test 通过）；1 发现违规；2 环境异常。
"""

from __future__ import annotations

import argparse
import ast
import io
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
APP_ROOT = PROJECT_ROOT / "fastapi_app"
# M-18（2026-12-05 审计）：原 `SCAN_DIR = "fastapi_app"` 常量已删除 ——
# 它让 `--json` 输出恒报 `scan_dir: "fastapi_app"`，与实际扫描根脱钩；
# probe-dir 模式下扫的是临时目录却仍报 fastapi_app，门禁拿到「看起来正常」的
# 错误输出。现改为从 `scan_root.name` 取，随实际扫描目标变化。

# 目录名 → 层
_LAYER_PREFIXES = (
    ("fastapi_app.core", "core"),
    ("fastapi_app.api", "api"),
    ("fastapi_app.services", "services"),
    ("fastapi_app.models", "models"),
    ("fastapi_app.shared_models", "models"),
    ("fastapi_app.schemas", "schemas"),
    ("fastapi_app.utils", "utils"),
    ("fastapi_app.tasks", "tasks"),
    ("fastapi_app.middleware", "middleware"),
)

# 允许的方向：源层 → 目标层集合。未列出的组合即违规。
#
# `core` 是基础设施层（配置/异常/缓存/业务时间/安全），任何层都可以依赖它；
# AGENTS.md §2 明确 core 是组合根，允许 import services。反过来 services/models
# 依赖 core 的纯工具模块是本仓既有形态（272 条），不当作违规——否则门禁第一天
# 就是 300 条噪音，没人会看。
_ALLOWED: dict[str, set[str]] = {
    "api": {"services", "models", "schemas", "core", "utils", "tasks", "api"},
    "services": {"services", "models", "schemas", "utils", "core"},
    "models": {"models", "core"},
    "schemas": {"schemas", "utils", "core"},
    "utils": {"utils", "core"},
    "tasks": {"services", "models", "schemas", "core", "utils", "tasks"},
    "middleware": {"core", "utils", "services"},
    "core": {"core", "services", "models", "schemas", "utils", "tasks", "api", "middleware"},
}


def _module_name(rel_path: str) -> str:
    if rel_path.endswith("/__init__.py"):
        return rel_path[:-12].replace("/", ".")
    return rel_path[:-3].replace("/", ".")


def _layer(module: str, root_pkg: str = "fastapi_app") -> str:
    for prefix, layer in _LAYER_PREFIXES:
        if not prefix.startswith("fastapi_app"):
            continue
        # 把 `fastapi_app.services` 映射到 `<root_pkg>.services`
        actual = root_pkg + prefix[len("fastapi_app"):]
        if module == actual or module.startswith(actual + "."):
            return layer
    return "other"


def _iter_modules(scan_dir: Path, root: Path | None = None) -> dict[str, str]:
    """{模块名: 相对路径}；root 默认为仓库根，自检时可指向临时目录。"""
    base = root or PROJECT_ROOT
    out: dict[str, str] = {}
    for path in scan_dir.rglob("*.py"):
        if any(part in {"__pycache__", ".archive"} for part in path.parts):
            continue
        rel = path.relative_to(base).as_posix()
        out[_module_name(rel)] = rel
    return out


def _resolve(parts: list[str], known: set[str]) -> str | None:
    for i in range(len(parts), 0, -1):
        candidate = ".".join(parts[:i])
        if candidate in known:
            return candidate
    return None


def _is_ancestor(a: str, b: str) -> bool:
    return b.startswith(a + ".") or a.startswith(b + ".")


def collect_edges(scan_dir: Path, root: Path | None = None) -> tuple[list[dict], list[str]]:
    """返回 (边列表, 语法错误列表)。边 = {src, dst, line, file}。"""
    base = root or PROJECT_ROOT
    modules = _iter_modules(scan_dir, root=base)
    known = set(modules)
    edges: list[dict] = []
    errors: list[str] = []
    for module, rel in modules.items():
        if "/tests/" in "/" + rel or rel.startswith("fastapi_app/tests/"):
            continue
        try:
            tree = ast.parse((base / rel).read_text(encoding="utf-8", errors="replace"))
        except SyntaxError as exc:
            errors.append(f"{rel}:{exc.lineno}: {exc.msg}")
            continue
        is_pkg = rel.endswith("/__init__.py")
        cur_pkg = module if is_pkg else module.rsplit(".", 1)[0]
        for node in ast.walk(tree):
            targets: list[str] = []
            if isinstance(node, ast.Import):
                for alias in node.names:
                    targets.append(alias.name)
            elif isinstance(node, ast.ImportFrom):
                # 取最深的已解析模块，避免 `from pkg.services import svc` 同时产生
                # pkg.services 与 pkg.services.svc 两条边（后者不存在时前者才是模块）。
                names = [a.name for a in node.names if a.name != "*"]
                resolved: set[str] = set()
                if node.level and node.level > 0:
                    pkg_parts = cur_pkg.split(".")
                    up = node.level - 1
                    if up > 0:
                        pkg_parts = pkg_parts[:-up] if up <= len(pkg_parts) else []
                    prefix = ".".join(pkg_parts)
                    if node.module:
                        mod = f"{prefix}.{node.module}" if prefix else node.module
                        resolved.add(_resolve(mod.split("."), known) or mod)
                        for n in names:
                            deeper = _resolve((mod + "." + n).split("."), known)
                            if deeper:
                                resolved.add(deeper)
                    else:
                        for n in names:
                            resolved.add(_resolve(((prefix + "." + n) if prefix else n).split("."), known) or "")
                elif node.module:
                    resolved.add(_resolve(node.module.split("."), known) or node.module)
                    for n in names:
                        deeper = _resolve((node.module + "." + n).split("."), known)
                        if deeper:
                            resolved.add(deeper)
                for dst in sorted(x for x in resolved if x and x != module):
                    edges.append({"src": module, "dst": dst, "line": node.lineno, "file": rel})
                continue
            elif isinstance(node, ast.Call):
                func = node.func
                is_import = (isinstance(func, ast.Name) and func.id == "__import__") or (
                    isinstance(func, ast.Attribute) and func.attr == "import_module"
                )
                if is_import and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    targets.append(node.args[0].value)
            resolved = {_resolve(t.split("."), known) for t in targets}
            for dst in sorted(x for x in resolved if x and x != module):
                edges.append({"src": module, "dst": dst, "line": node.lineno, "file": rel})
    return edges, errors


def find_violations(edges: list[dict], root_pkg: str = "fastapi_app") -> list[dict]:
    out: list[dict] = []
    for edge in edges:
        src, dst = edge["src"], edge["dst"]
        if _is_ancestor(src, dst):
            continue
        src_layer, dst_layer = _layer(src, root_pkg), _layer(dst, root_pkg)
        if src_layer == "other" or dst_layer == "other":
            continue
        if dst_layer not in _ALLOWED.get(src_layer, set()):
            out.append({**edge, "kind": "layer", "reason": f"{src_layer} → {dst_layer}"})
            continue
        if src_layer == "api" and dst_layer == "api":
            src_domain = src.split("endpoints.")[-1].split(".")[0] if "endpoints." in src else src
            dst_domain = dst.split("endpoints.")[-1].split(".")[0] if "endpoints." in dst else dst
            if src_domain != dst_domain and not src.endswith(".router"):
                out.append({**edge, "kind": "api-cross", "reason": f"api 跨域 {src_domain} → {dst_domain}"})
    return out


def main(argv: list[str] | None = None) -> int:
    # 控制台编码在入口处强制 UTF-8，不放在模块顶层：本模块会被 pytest 直接 import
    # （test_layering_gate.py），顶层替换 sys.stdout 会破坏 pytest 的捕获流。
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8")

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="机器可读输出")
    parser.add_argument("--report", action="store_true", help="只报告，退出码恒 0")
    parser.add_argument("--self-test", action="store_true", help="合成正例/反例自检")
    parser.add_argument("--root", default=None, help="扫描根目录（默认 fastapi_app；门禁自检用）")
    # M-18（2026-12-05 审计）：接受可选**位置参数**作为扫描根。
    # `quality_gate.Gate.argv()` 在 `accepts_paths=True` 时把 probe 目录当位置参数
    # 追加（quality_gate.py:130），而本脚本原先只认 `--root` → 位置参数被 argparse
    # 忽略 → 扫的是真实 `fastapi_app`、输出 `scan_dir: "fastapi_app"`，且 `total`
    # 字段名与 `count_key="total"` 恰好对得上，不会暴露；实测直接报
    # `ERROR 子脚本 --json 输出里没有可用的 int 字段 'total'`。
    # 结果：`accepts_paths=True` 是一个**声明了但不可用**的能力；CI 的 `--self-test`
    # 走另一条专用分支（直调 `--root`），所以 CI 绿掩盖了这个洞。
    parser.add_argument("path", nargs="?", default=None,
                        help="扫描根目录（位置参数形式，等价 --root；quality_gate 的 probe-dir 用）")
    args = parser.parse_args(argv)

    if args.self_test:
        return _self_test()

    # `--root` 优先，其次位置参数（两者都未给时用默认 APP_ROOT）
    root_arg = args.root if args.root is not None else args.path
    scan_root = Path(root_arg).resolve() if root_arg else APP_ROOT
    if not scan_root.is_dir():
        print(f"[layering] 扫描目录不存在：{scan_root}", file=sys.stderr)
        return 2

    edges, errors = collect_edges(scan_root, root=scan_root.parent)
    # M-18：`root_pkg` 与 `scan_dir` 都必须跟随实际扫描根，不能看 `args.root`
    # （位置参数形式不经过它）或模块级常量 `SCAN_DIR`（恒为 "fastapi_app"）。
    # 原实现这两处都写死，导致 probe-dir 模式下扫的是真实 fastapi_app 却仍报
    # `scan_dir: "fastapi_app"`，`total` 字段名又恰好对得上 → 门禁拿到「看起来正常」
    # 的输出，实际是错的扫描目标。
    root_pkg = scan_root.name
    scan_dir_label = scan_root.name
    violations = find_violations(edges, root_pkg=root_pkg)

    if args.json:
        print(json.dumps({
            "violations": violations,
            "total": len(violations),
            "scan_dir": scan_dir_label,
            "edges": len(edges),
            "errors": errors,
        }, ensure_ascii=False))
    else:
        print(f"扫描 {scan_dir_label}：{len(edges)} 条模块边，{len(violations)} 条分层违规")
        for v in violations:
            print(f"  {v['file']}:{v['line']}  {v['src']} → {v['dst']}  [{v['reason']}]")
        for err in errors:
            print(f"  [WARN] 无法解析：{err}", file=sys.stderr)

    if errors:
        return 2
    return 0 if args.report or not violations else 1


def _self_test() -> int:
    """在临时目录构造最小包，断言违规会被判出、合规方向不会。"""
    import tempfile

    cases = [
        # (源文件相对路径, 源码, 期望是否违规)
        ("pkg/api/endpoint.py", "from pkg.services import thing\n", False),
        ("pkg/api/endpoint.py", "from pkg.models import thing\n", False),
        ("pkg/services/svc.py", "from pkg.api import endpoint\n", True),
        ("pkg/models/m.py", "from pkg.services import svc\n", True),
        ("pkg/utils/u.py", "from pkg.models import m\n", True),
        ("pkg/core/c.py", "from pkg.services import svc\n", False),
        ("pkg/api/endpoints/a.py", "from pkg.api.endpoints.b import x\n", True),
    ]
    failures = 0
    for rel, source, expected_violation in cases:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for layer in ("api/endpoints", "services", "models", "utils", "core"):
                (root / "pkg" / layer).mkdir(parents=True, exist_ok=True)
                (root / "pkg" / layer / "__init__.py").write_text("", encoding="utf-8")
            (root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
            for mod in ("pkg/api/endpoints/a.py", "pkg/api/endpoints/b.py",
                        "pkg/services/svc.py", "pkg/models/m.py", "pkg/utils/u.py",
                        "pkg/core/c.py", "pkg/api/endpoint.py"):
                (root / mod).write_text("", encoding="utf-8")
            (root / rel).write_text(source, encoding="utf-8")
            edges, errors = collect_edges(root / "pkg", root=root)
            if errors:
                failures += 1
                print(f"[FAIL] {rel} 解析错误：{errors}", file=sys.stderr)
                continue
            got = len(find_violations(edges, root_pkg="pkg")) > 0
            if got != expected_violation:
                failures += 1
                print(f"[FAIL] {rel} {source.strip()} 期望违规={expected_violation}，实得={got}", file=sys.stderr)
    if failures:
        print(f"[self-test] {failures} 个用例失败", file=sys.stderr)
        return 1
    print(f"[self-test] {len(cases)} 个用例通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
