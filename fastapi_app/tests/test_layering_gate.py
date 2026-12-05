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
_BASELINE = _REPO_ROOT / "scripts" / "gate_baseline.json"


def _expected_baseline() -> int:
    """从 `gate_baseline.json` 读 `layering` 计数（单一真相源）。

    M-24（2026-12-05 审计）：原先硬编码 `_EXPECTED_BASELINE = 13`，与
    `gate_baseline.json` 的 `layering: 13` 是**第二真相源** —— 任一侧修改需人肉
    同步两处，漏一处就「测试红但门禁放水」或「门禁红但测试绿」。

    现改为读基线：修掉一条违规后只需 `--update-baseline`（或手改 baseline），
    测试自动跟随。
    """
    import json
    data = json.loads(_BASELINE.read_text(encoding="utf-8"))
    counts = data.get("counts") or {}
    assert "layering" in counts, (
        "scripts/gate_baseline.json 缺 counts.layering —— 门禁基线与本测试的"
        "单一真相源契约被破坏"
    )
    return int(counts["layering"])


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
    expected = _expected_baseline()
    assert len(violations) == expected, (
        f"分层违规数变化：{len(violations)}（gate_baseline.json 的 layering={expected}）。"
        "若确有修复，请跑 `python scripts/quality_gate.py --update-baseline` 收紧基线"
        "（基线只允许下调）；若是扫描器退化导致骤降，先修扫描器。"
    )


def test_services_to_core_is_not_flagged():
    """services/models → core 是既有基础设施方向，不应被计为违规。"""
    edges, _ = _layering.collect_edges(_layering.APP_ROOT)
    reasons = {v["reason"] for v in _layering.find_violations(edges)}
    assert "services → core" not in reasons
    assert "models → core" not in reasons
