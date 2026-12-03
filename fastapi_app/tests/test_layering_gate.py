"""分层依赖门禁（scripts/check_layering.py）的回归锁。

2026-12-03 第二轮治理 C2：新增分层依赖方向检查，接入 quality_gate 的 `layering`
门禁。本文件直接调用扫描器函数（不起子进程，避免给 bandit 增加 B404/B603
发现），锁两件事：

1. 自检能通过（合成正例/反例）；
2. 真实仓库的违规集合不被悄悄改变——扫描器退化（例如变量遮蔽导致边丢失）
   会让违规数骤降，那种"变绿"必须被测试看见，而不是被当成修好了。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO_ROOT / "scripts" / "check_layering.py"

# 2026-12-03 实测：13 条存量（schemas→services 8、utils→models 1、api 跨域 4）。
_EXPECTED_BASELINE = 13


def _load_module():
    spec = importlib.util.spec_from_file_location("check_layering_under_test", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


_layering = _load_module()


def test_self_test_passes():
    assert _layering._self_test() == 0


def test_real_violation_count_matches_baseline():
    edges, errors = _layering.collect_edges(_layering.APP_ROOT)
    assert errors == []
    violations = _layering.find_violations(edges)
    assert len(violations) == _EXPECTED_BASELINE, (
        f"分层违规数变化：{len(violations)}（期望 {_EXPECTED_BASELINE}）。"
        "若确有修复，请同步更新 scripts/gate_baseline.json 的 layering 与本测试；"
        "若是扫描器退化导致骤降，先修扫描器。"
    )


def test_services_to_core_is_not_flagged():
    """services/models → core 是既有基础设施方向，不应被计为违规。"""
    edges, _ = _layering.collect_edges(_layering.APP_ROOT)
    reasons = {v["reason"] for v in _layering.find_violations(edges)}
    assert "services → core" not in reasons
    assert "models → core" not in reasons
