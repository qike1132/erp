"""B6 回归：路由路径不得出现重复前缀（2026-12-04 审核）。

背景：`dead_letter.py` 模块内路由写成 `/dead-letter`，`router.py` 挂载时又加
`prefix="/dead-letter"`，实际路径变成 `/api/v1/dead-letter/dead-letter/*`。
这个畸形路径已被固化进 `frontend-vite/openapi.json` 与测试，属于「一旦发布
就难以纠正」的契约债。

本测试扫全量路由，断言不存在「同一路径段连续重复」的情况
（如 `/x/x`、`/api/v1/y/y`）。这是通用守卫，不针对单个模块。

变异锚点：把某个模块的路由改回 `/dead-letter`，本测试必须变红。
"""
from __future__ import annotations

import itertools

from fastapi_app.main import app
from fastapi_app.tests._route_introspect import _iter_routes


def _all_route_paths() -> list[tuple[str, str]]:
    """全部 (method, 含 include 前缀的完整路径)，含 GET 等所有方法。"""
    out: list[tuple[str, str]] = []
    for route, prefix in _iter_routes(app.routes):
        path = prefix + route.path
        for method in sorted(getattr(route, 'methods', set()) or set()):
            if method in ('HEAD', 'OPTIONS'):
                continue
            out.append((method, path))
    return out


def _has_duplicated_segment(path: str) -> str | None:
    """返回第一个连续重复的路径段（如 'dead-letter'），没有则 None。"""
    segments = [s for s in path.split('/') if s]
    for prev, cur in itertools.pairwise(segments):
        if prev == cur:
            return prev
    return None


def test_no_duplicated_path_segments():
    offenders: list[str] = []
    for method, path in _all_route_paths():
        dup = _has_duplicated_segment(path)
        if dup is not None:
            offenders.append(f'{method} {path}（重复段: {dup}）')

    assert offenders == [], (
        '以下路由出现连续重复的路径段，通常是「模块内已带前缀 + include_router 又加前缀」：\n  '
        + '\n  '.join(sorted(set(offenders)))
    )


def test_dead_letter_routes_use_single_prefix():
    """B6 定点回归：死信队列的路径必须是 /api/v1/dead-letter/*（单层）。"""
    paths = {p for _m, p in _all_route_paths() if 'dead-letter' in p}
    assert paths, '死信队列路由不存在（请同步更新本测试）'

    bad = sorted(p for p in paths if '/dead-letter/dead-letter' in p)
    assert bad == [], f'死信队列仍存在双前缀路径：{bad}'

    assert '/api/v1/dead-letter' in paths, (
        f'找不到列表端点 /api/v1/dead-letter，实际路径：{sorted(paths)}'
    )
    assert '/api/v1/dead-letter/stats' in paths, (
        f'找不到统计端点 /api/v1/dead-letter/stats，实际路径：{sorted(paths)}'
    )
