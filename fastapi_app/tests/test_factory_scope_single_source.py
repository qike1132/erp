"""B9 回归：工厂范围谓词只能有一份实现（2026-12-04 审核）。

背景：`user.factory if (user.factory and not user.is_super) else ''` 这个判定
曾在 15+ 处逐字拷贝（stock.py / report.py / auxiliary.py / dashboard.py /
order.py / batch.py …），而 canonical 实现早就在
`shared/factory_scope.py::factory_scope_of`。靠注释「与 xx 同口径」人肉同步，
任何一次口径调整都会漂移——而这类漂移直接表现为「越权可见」或「该看却 403」。

本测试是**结构守卫**：全仓非测试代码里，该表达式的源码文本只允许出现在
`shared/factory_scope.py`（唯一真相源）内。

注意：这是「源码文本」守卫，不是行为测试——它的价值在于拦住「又拷了一份」，
行为正确性由各端点自己的用例保证。因此允许它略偏严格。
"""
from __future__ import annotations

import re
from pathlib import Path

_APP_ROOT = Path(__file__).resolve().parents[1]  # fastapi_app/
_CANONICAL_FILE = _APP_ROOT / 'shared' / 'factory_scope.py'

#: 逐字拷贝的判定正则：`X.factory if (X.factory and not X.is_super) else ...`
_DUP_PATTERN = re.compile(
    r'\b(\w+)\.factory\s+if\s*\(?\s*\1\.factory\s+and\s+not\s+\1\.is_super'
)


def _iter_python_sources():
    for path in _APP_ROOT.rglob('*.py'):
        if 'tests' in path.parts:
            continue
        if '__pycache__' in path.parts:
            continue
        yield path


def test_factory_scope_predicate_has_single_source_of_truth():
    offenders: list[str] = []
    for path in _iter_python_sources():
        text = path.read_text(encoding='utf-8', errors='replace')
        for lineno, line in enumerate(text.splitlines(), 1):
            if not _DUP_PATTERN.search(line):
                continue
            if path.resolve() == _CANONICAL_FILE.resolve():
                continue  # 唯一真相源，允许
            offenders.append(f'{path.relative_to(_APP_ROOT.parent)}:{lineno}: {line.strip()[:110]}')

    assert offenders == [], (
        '以下位置又拷了一份工厂范围谓词，请改为调用 '
        'shared.factory_scope.factory_scope_of：\n  ' + '\n  '.join(offenders)
    )


def test_canonical_implementation_still_exists():
    """反向守卫：真相源本身不能被删/被改名（否则上面的测试变成空转）。"""
    text = _CANONICAL_FILE.read_text(encoding='utf-8')
    assert 'def factory_scope_of(' in text, 'factory_scope_of 不见了'
    assert _DUP_PATTERN.search(text), (
        'factory_scope_of 的实现里找不到预期表达式——若确实改了实现，请同步更新本测试'
    )


def test_factory_scope_of_semantics():
    """行为锚点：厂绑定非超管 → 本厂；超管/未绑定 → 空串（不限）。"""
    from fastapi_app.shared.factory_scope import factory_scope_of

    class _U:
        def __init__(self, factory, is_super):
            self.factory = factory
            self.is_super = is_super

    assert factory_scope_of(_U('东莞', False)) == '东莞'
    assert factory_scope_of(_U('东莞', True)) == ''      # 超管不限
    assert factory_scope_of(_U(None, False)) == ''       # 未绑定厂不限
    assert factory_scope_of(_U('', False)) == ''         # 空串视同未绑定
