r"""C-5 / A-2 回归：补齐 OCR 评审指出的零覆盖（2026-12-06）。

背景
----
OCR 评审发现两处「改了行为但零测试覆盖」：

**C-5**：M-22（staging 显式 None → 400）与 M-23（`reject_blank`）**没有任何回归测试**。
`git diff 811242aa..HEAD --stat -- fastapi_app/tests/test_dict_field_guard.py
fastapi_app/tests/test_staging.py` 输出为空；`grep -rn "reject_blank\|数量不能为空"`
只命中三个源文件自身、零测试引用。后果：把 `reject_blank=True` 改回 `False`，
**全量 pytest 不会变红**。

**A-2**：`LOG_PROTECT_PREFIXES` / `protect_prefixes` 在 `tests/` 与 `fastapi_app/tests/`
下**零引用**。后果：把 `LOG_PROTECT_PREFIXES` 清空不会有测试变红；A-1（体积闸门
扣掉受保护文件体积 → 目录超上限 44%）也因此没被拦住。

本文件锁什么
------------
1. `optional_text(reject_blank=True)` / `optional_int(reject_none=True)` 的正反行为；
2. `_generic` 按 `model_class` 实际可空性决定 `reject_blank`（C-1 修正）；
3. `prune_log_files` 的受保护语义 + **A-1 回归**（受保护文件最旧时体积闸门仍生效）。

变异锚点
--------
- 把 `_generic.py` 的 `reject_blank=_customer_not_nullable` 改成 `True`（C-1 回归）
  → `test_staging_stock_out_customer_blank_is_allowed` 必须变红。
- 把 `log_rotation.py` 受保护分支里的 `total -= ...` 加回去（A-1 回归）
  → `test_protected_oldest_does_not_starve_volume_gate` 必须变红。
- 把 `LOG_PROTECT_PREFIXES` 清空 → `test_protected_file_survives_keep_days` 必须变红。
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from fastapi_app.shared.dict_field_guard import optional_int, optional_text

# ============================================================================
# optional_text 的 reject_blank
# ============================================================================

class TestOptionalTextRejectBlank:
    def test_missing_key_still_returns_none(self):
        """键缺省 = 不修改（`reject_blank` 不得改变这条语义）。"""
        assert optional_text({}, 'customer', reject_blank=True) is None
        assert optional_text({}, 'customer', reject_blank=True, field_label='客户') is None

    @pytest.mark.parametrize('raw', [None, '', '   ', '\t\n'])
    def test_blank_raises_when_reject(self, raw):
        """键存在但值为空 → ValueError。"""
        with pytest.raises(ValueError, match='客户不能为空'):
            optional_text({'customer': raw}, 'customer',
                          reject_blank=True, field_label='客户')

    @pytest.mark.parametrize('raw', [None, '', '   '])
    def test_blank_returns_none_by_default(self, raw):
        """默认（`reject_blank=False`）仍返回 None —— 既有调用方行为不变。"""
        assert optional_text({'customer': raw}, 'customer') is None

    def test_non_blank_passes(self):
        assert optional_text({'customer': ' 网易 '}, 'customer',
                            reject_blank=True, field_label='客户') == '网易'

    def test_field_label_falls_back_to_key(self):
        """未传 field_label 时回退到 key。"""
        with pytest.raises(ValueError, match='customer不能为空'):
            optional_text({'customer': ''}, 'customer', reject_blank=True)

    def test_non_str_still_raises_type_error(self):
        """非 str 不被 reject_blank 误吞（走类型错误分支）。"""
        with pytest.raises(ValueError, match='必须是文本'):
            optional_text({'k': 0}, 'k', reject_blank=True)
        with pytest.raises(ValueError, match='必须是文本'):
            optional_text({'k': False}, 'k', reject_blank=True)

    def test_no_dead_branch_after_c3(self):
        """C-3：删掉死代码后，同一语义只应有一处 raise。"""
        src = (REPO / 'fastapi_app' / 'shared' / 'dict_field_guard.py').read_text(encoding='utf-8')
        body = src[src.index('def optional_text('):src.index('def required_text(')]
        # 排除注释行 —— C-3 的说明注释里会引用这句 raise 的原文
        code_lines = [
            ln for ln in body.splitlines()
            if not ln.strip().startswith('#')
        ]
        n = sum(1 for ln in code_lines if "raise ValueError(f'{field_label or key}不能为空')" in ln)
        assert n == 1, (
            f'「不能为空」的 raise 必须只有一处（C-3 删掉了重复实现），实际 {n} 处。'
            '两处会让「改文案只改一处」静默不一致'
        )
        # 且不得复活 `if not value:` 死分支
        assert 'if not value:' not in '\n'.join(code_lines), (
            '`if not value:` 是永不执行的死分支（:55 已拦空串与纯空白），不得复活'
        )


# ============================================================================
# optional_int 的 reject_none（C-4）
# ============================================================================

class TestOptionalIntRejectNone:
    def test_missing_key_returns_none(self):
        assert optional_int({}, 'quantity', reject_none=True) is None

    def test_explicit_none_raises_when_reject(self):
        with pytest.raises(ValueError, match='数量不能为空'):
            optional_int({'quantity': None}, 'quantity',
                         reject_none=True, field_label='数量')

    def test_explicit_none_returns_none_by_default(self):
        assert optional_int({'quantity': None}, 'quantity') is None

    def test_valid_int_passes(self):
        assert optional_int({'quantity': 5}, 'quantity', reject_none=True) == 5

    def test_bounds_still_enforced(self):
        with pytest.raises(ValueError, match='不得小于'):
            optional_int({'quantity': 0}, 'quantity', reject_none=True)
        with pytest.raises(ValueError, match='不得大于'):
            optional_int({'quantity': 10_000_000}, 'quantity',
                         reject_none=True, maximum=9_999_999)

    def test_bool_and_float_still_rejected(self):
        with pytest.raises(ValueError, match='必须是整数'):
            optional_int({'quantity': True}, 'quantity', reject_none=True)
        with pytest.raises(ValueError, match='必须是整数'):
            optional_int({'quantity': 12.9}, 'quantity', reject_none=True)


# ============================================================================
# C-1：reject_blank 按 model_class 实际可空性决定
# ============================================================================

class TestCustomerNullabilityDrivesRejectBlank:
    """`StagingStockOut.customer` 是 nullable=True，不该被 reject_blank 硬拒。"""

    def test_stock_out_customer_is_nullable(self):
        from fastapi_app.shared_models.staging_stock_out import StagingStockOut
        col = StagingStockOut.__table__.columns['customer']
        assert col.nullable is True, '前提：出货暂存的 customer 可空'

    @pytest.mark.parametrize('module,cls', [
        ('staging_order', 'StagingOrder'),
        ('staging_stock_in', 'StagingStockIn'),
    ])
    def test_order_and_stockin_customer_not_nullable(self, module, cls):
        mod = __import__(f'fastapi_app.shared_models.{module}', fromlist=[cls])
        col = getattr(mod, cls).__table__.columns['customer']
        assert col.nullable is False, f'{cls}.customer 应为 nullable=False'

    def test_generic_reads_nullability_from_model(self):
        """`_generic` 必须从 `model_class` 读可空性，不能写死 True。"""
        src = (REPO / 'fastapi_app' / 'services' / 'staging' / '_generic.py').read_text(encoding='utf-8')
        assert '_customer_not_nullable' in src, (
            'reject_blank 必须按 model_class 的实际可空性决定（C-1）'
        )
        assert 'reject_blank=_customer_not_nullable' in src
        # 不得写死
        assert "optional_text(data, 'customer', max_length=100,\n                             reject_blank=True" not in src, (
            'customer 的 reject_blank 不得写死 True —— StagingStockOut.customer 可空'
        )

    def test_product_name_stays_unconditional(self):
        """`product_name` 三个实体都 nullable=False，无条件 reject_blank。"""
        src = (REPO / 'fastapi_app' / 'services' / 'staging' / '_generic.py').read_text(encoding='utf-8')
        assert "reject_blank=True, field_label='产品名称'" in src


# ============================================================================
# C-4：quantity 的 None 判定只有一处
# ============================================================================

class TestQuantityNoneSingleSource:
    def test_generic_uses_reject_none(self):
        src = (REPO / 'fastapi_app' / 'services' / 'staging' / '_generic.py').read_text(encoding='utf-8')
        assert 'reject_none=True' in src, (
            'quantity 的 None 判定必须统一到 _generic 的 optional_int(reject_none=True)'
        )

    def test_order_extra_updates_no_duplicate_guard(self):
        """`order.py` 不得再有 quantity 的重复 None 守卫（C-4）。"""
        src = (REPO / 'fastapi_app' / 'services' / 'staging' / 'order.py').read_text(encoding='utf-8')
        body = src[src.index('def _order_extra_updates('):]
        body = body[:body.index('\ndef ', 1)] if '\ndef ' in body[1:] else body
        assert "if data['quantity'] is None:" not in body, (
            'quantity 的 None 守卫已统一到 _generic，此处不得重复（两处会给相反结论）'
        )
        # deduct_quantity 只在 extra_updates 出现，守卫必须保留
        assert "if data['deduct_quantity'] is None:" in body, (
            'deduct_quantity 的守卫必须保留（_generic 不处理它）'
        )


# ============================================================================
# A-2 / A-1：日志保留的受保护语义
# ============================================================================

def _make_log(d: Path, name: str, size: int, days_ago: float) -> Path:
    p = d / name
    p.write_bytes(b'x' * size)
    t = time.time() - days_ago * 86400
    os.utime(p, (t, t))
    return p


class TestLogProtectPrefixes:
    def test_protect_prefixes_not_empty(self):
        """`LOG_PROTECT_PREFIXES` 不得被清空（清空 = 事故取证窗口退回 7 天）。"""
        from utils.log_rotation import LOG_PROTECT_PREFIXES
        assert LOG_PROTECT_PREFIXES, '保护前缀不得为空'
        for prefix in ('erp-arq-', 'erp-prod-', 'nginx-access'):
            assert prefix in LOG_PROTECT_PREFIXES, f'缺 {prefix}'

    def test_protected_file_survives_keep_days(self, tmp_path):
        """受保护文件 mtime 超 keep_days 仍不被删。"""
        from utils.log_rotation import prune_log_files
        _make_log(tmp_path, 'erp-arq-20261201T051958.979.log', 1000, days_ago=30)
        _make_log(tmp_path, 'app.log', 1000, days_ago=30)
        r = prune_log_files(tmp_path, keep_days=7, max_total_bytes=10**9, min_age_seconds=0)
        names = {p.name for p in tmp_path.iterdir()}
        assert 'erp-arq-20261201T051958.979.log' in names, '受保护文件不得被删'
        assert 'app.log' not in names, '未保护的超期文件应被删'
        assert len(r.deleted) == 1

    def test_protected_oldest_does_not_starve_volume_gate(self, tmp_path):
        """A-1 回归：受保护文件最旧时，体积闸门仍须删掉未保护文件。

        缺陷形态（修复前）：受保护文件走 `if _protected(oldest)` 分支时
        `total -= size` 把它从统计里扣掉，但它仍在盘上 → `total` 低估真实占用
        → 闸门提前认为「已达标」而停止删除。实测 cap=9MB / 三文件共 13MB：
        扣减版 `deleted=[]`（两个未保护文件全部存活）、`on_disk=13MB`；
        不扣减版 `deleted=['app1.log','app2.log']`、`on_disk=11MB`。

        ⚠️ 断言**不能**写 `on_disk <= cap`：受保护文件本身 11MB > cap 9MB 且
        不可删，物理占用必然超上限 —— 那是正确行为。真正的缺陷信号是
        **未保护文件没被删**。
        """
        from utils.log_rotation import prune_log_files
        # 受保护文件明确最旧（2 天前），未保护的 1 天前；全部在 keep_days 内
        # → 只有体积闸门能决策
        _make_log(tmp_path, 'erp-arq-old.log', 11_000_000, days_ago=2)
        _make_log(tmp_path, 'app1.log', 1_000_000, days_ago=1)
        _make_log(tmp_path, 'app2.log', 1_000_000, days_ago=1)

        cap = 9_000_000
        r = prune_log_files(tmp_path, keep_days=14, max_total_bytes=cap, min_age_seconds=0)

        deleted = {p.name for p in r.deleted}
        survivors = {p.name for p in tmp_path.iterdir()}
        assert deleted == {'app1.log', 'app2.log'}, (
            f'必须删掉两个未保护文件（A-1 回归）；实际 deleted={deleted}、'
            f'survivors={survivors}。若 deleted 为空，说明受保护文件的体积被从 total '
            '里扣掉 → 闸门提前认为已达标 → 未保护文件被饿死'
        )
        assert survivors == {'erp-arq-old.log'}, (
            f'受保护文件必须保留且是唯一存活者；实际 {survivors}'
        )
        on_disk = sum(p.stat().st_size for p in tmp_path.iterdir())
        assert on_disk == 11_000_000, (
            f'删完未保护文件后应只剩受保护的 11MB；实际 {on_disk:,}'
        )

    def test_all_protected_terminates_without_loop(self, tmp_path):
        """全是受保护文件时必须终止（不得死循环）。"""
        from utils.log_rotation import prune_log_files
        for i in range(3):
            _make_log(tmp_path, f'erp-arq-{i}.log', 5_000_000, days_ago=1)
        t0 = time.time()
        r = prune_log_files(tmp_path, keep_days=14, max_total_bytes=1_000_000, min_age_seconds=0)
        assert time.time() - t0 < 5, '疑似死循环'
        assert len(r.deleted) == 0, '受保护文件一个都不能删'
        assert len(list(tmp_path.iterdir())) == 3

    def test_protected_still_counted_in_total(self, tmp_path):
        """受保护文件必须仍计入体积统计（否则面板与实际清理口径分叉）。

        判据：cap 恰好等于「受保护 + 未保护」总量时不该删任何东西；
        cap 略小于受保护文件体积时，必须删掉未保护的（证明受保护文件计入了 total）。
        """
        from utils.log_rotation import prune_log_files
        _make_log(tmp_path, 'erp-arq-x.log', 8_000_000, days_ago=1)
        _make_log(tmp_path, 'app.log', 1_000_000, days_ago=1)
        # cap 恰好等于总量 → 不删
        r = prune_log_files(tmp_path, keep_days=14, max_total_bytes=9_000_000, min_age_seconds=0)
        assert len(r.deleted) == 0, f'总量未超上限时不应删任何文件，实际 {[p.name for p in r.deleted]}'
        # cap 小于受保护文件体积 → 未保护的必须被删（受保护文件已计入 total）
        r2 = prune_log_files(tmp_path, keep_days=14, max_total_bytes=8_500_000, min_age_seconds=0)
        assert {p.name for p in r2.deleted} == {'app.log'}, (
            f'受保护文件计入 total 时，cap 降到其体积以下必须删掉未保护文件；'
            f'实际 deleted={[p.name for p in r2.deleted]}'
        )
