"""OCR / staging 循环依赖的回归锁（2026-12-03 第二轮治理 C3）。

盘点的 import 图里有一个 3 元环：

    services.ocr._import  →  services.staging.stockout   （函数内延迟 import）
    services.staging.stockout  →  services.ocr_service    （函数内延迟 import）
    services.ocr_service  →  services.ocr._import         （门面 re-export）

运行时因为都是延迟 import 不会死锁，但 `staging.stockout` 里那个
「从 OCR 文件导入」的包装本身就是 OCR 的职责，放在 staging 里制造了反向边。
本测试锁住：拆掉这条边后，含 ocr 的强连通分量必须为空。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO_ROOT / "scripts" / "check_layering.py"


def _load_layering():
    spec = importlib.util.spec_from_file_location("check_layering_c3", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _strongly_connected(adjacency: dict[str, set[str]]) -> list[list[str]]:
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    result: list[list[str]] = []
    counter = [0]
    sys.setrecursionlimit(20000)

    def visit(node: str) -> None:
        index[node] = low[node] = counter[0]
        counter[0] += 1
        stack.append(node)
        on_stack.add(node)
        for nxt in adjacency.get(node, ()):
            if nxt not in index:
                visit(nxt)
                low[node] = min(low[node], low[nxt])
            elif nxt in on_stack:
                low[node] = min(low[node], index[nxt])
        if low[node] == index[node]:
            component = []
            while True:
                member = stack.pop()
                on_stack.discard(member)
                component.append(member)
                if member == node:
                    break
            if len(component) > 1:
                result.append(sorted(component))

    for node in sorted(adjacency):
        if node not in index:
            visit(node)
    return result


def test_ocr_staging_cycle_is_broken():
    layering = _load_layering()
    edges, errors = layering.collect_edges(layering.APP_ROOT)
    assert errors == []
    adjacency: dict[str, set[str]] = {}
    for edge in edges:
        adjacency.setdefault(edge["src"], set()).add(edge["dst"])
    cycles = _strongly_connected(adjacency)
    ocr_cycles = [c for c in cycles if any("services.ocr" in m for m in c)]
    assert ocr_cycles == [], f"仍有含 OCR 的循环依赖：{ocr_cycles}"


def test_ocr_file_import_lives_in_ocr_service_not_staging():
    """OCR 文件导入入口应属于 OCR 门面，不应由 staging 反向包装。"""
    source = (_REPO_ROOT / "fastapi_app" / "services" / "staging" / "stockout.py").read_text(
        encoding="utf-8"
    )
    assert "ocr_service" not in source, (
        "staging/stockout.py 不应再引用 ocr_service（会重新引入反向边）"
    )
    facade = (_REPO_ROOT / "fastapi_app" / "services" / "ocr_service.py").read_text(
        encoding="utf-8"
    )
    assert "import_staging_stockouts_from_file" in facade, (
        "ocr_service 应再导出 OCR 文件导入入口"
    )
    # 真正实现只应有一份，在 ocr/_import.py
    assert "async def import_staging_stockouts_from_file(" not in facade, (
        "ocr_service 是门面，不应重复定义实现（会触发 mypy no-redef）"
    )
