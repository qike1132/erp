"""出货计划明细行编辑/删除的前置数据契约（2026-12-07）。

背景：/purchase-plan 的「当日明细」全部由 `sku_date_index` 派生
（dayGroups.ts::buildGroupsByDate），而该索引原先按「客户|产品 → 日期」聚合，
**既丢 detail_id、又把同一天同一产品的多条明细合并成一行**。
行内编辑/删除必须拿到 detail_id 才能定位到唯一一条 purchase_plan_details，
所以本文件钉住三件事：

1. 索引必须**逐条**列出明细（不再按日期合并），否则编辑会指错行；
2. 每条必须带 `detail_id` 与**出货量** `shipped_qty`（状态守卫判据，owner 2026-12-07 裁定）；
3. 既有聚合口径（日期行 / SKU 汇总 / 客户汇总）**不受影响** —— 只改索引的粒度。

出货量口径说明：页面「已出清」标签历史上用**生产量**（DailyProductionRecord，
产品级、不分客户、回看 1 个月），而改/删明细时的 FIFO 重分配用的是**出货量**
（StockOut，按客户+产品、回看 12 个月）。守卫按出货量判（与重分配风险同源），
因此索引需同时下发 shipped_qty 供前端置灰按钮，避免「标签说已出清但按钮可点」。
"""
from datetime import date
from types import SimpleNamespace

from fastapi_app.services.purchase_plan_queries import (
    _aggregate_monthly_rows,
    _build_monthly_rows_list,
)


def _row(detail_id, customer_id, customer_name, product_name, plan_date, quantity, factory='东莞', remark=''):
    return SimpleNamespace(
        detail_id=detail_id, plan_id=1, customer_id=customer_id,
        customer_name=customer_name, product_name=product_name, barcode='6901',
        plan_date=plan_date, quantity=quantity, factory=factory, remark=remark,
    )


def _idx(rows, produced=None, shipped=None):
    """跑聚合并取出 sku_date_index（未排序的原始 dict）。

    返回值是 {sku_key: {detail_id: entry}} —— 逐条列出，不再按日期合并。
    """
    _by_date, _by_key, prod_cust_date_map, _ps = _aggregate_monthly_rows(
        rows, produced or {}, {}, shipped or {},
    )
    return prod_cust_date_map


class TestSkuDateIndexCarriesDetailId:
    def test_each_detail_is_a_separate_entry(self):
        """同客户同产品同日的两条明细必须各占一条，不能合并。

        这是编辑正确性的前提：合并后 detail_id 无从还原，点「编辑」会改错行。
        """
        rows = [
            _row(11, 1, '客户甲', '产品A', date(2026, 4, 15), 100),
            _row(12, 1, '客户甲', '产品A', date(2026, 4, 15), 50),
        ]
        bucket = _idx(rows)['客户甲|产品A']

        assert len(bucket) == 2, '同一天同产品的两条明细被合并了，编辑会指错行'
        assert set(bucket) == {11, 12}

    def test_entry_carries_detail_id_and_quantities(self):
        """每条必须带 detail_id / quantity / shipped_qty / produced_qty。

        shipped_qty 是状态守卫的判据（owner 裁定按出货量），
        produced_qty 供既有「已出清」标签继续用，两个口径都要下发。
        """
        rows = [_row(21, 1, '客户甲', '产品A', date(2026, 4, 15), 100)]
        entry = _idx(rows, produced={21: 100}, shipped={21: 60})['客户甲|产品A'][21]

        assert entry['detail_id'] == 21
        assert entry['qty'] == 100
        assert entry['shipped_qty'] == 60
        assert entry['produced_qty'] == 100

    def test_shipped_qty_defaults_to_zero_when_absent(self):
        """出货映射缺该行时按 0 计，不能是 None —— 前端要拿它做 >= 比较。"""
        rows = [_row(31, 1, '客户甲', '产品A', date(2026, 4, 15), 100)]
        entry = _idx(rows, shipped={})['客户甲|产品A'][31]

        assert entry['shipped_qty'] == 0

    def test_same_detail_id_never_duplicated(self):
        """同一条明细只出现一次（防止重复下发导致前端渲染两行）。"""
        rows = [_row(41, 1, '客户甲', '产品A', date(2026, 4, 15), 100)]
        bucket = _idx(rows)['客户甲|产品A']

        assert list(bucket) == [41]

    def test_different_dates_stay_separate(self):
        """不同日期的明细各占一条（原有按日期分组的行为不能退化）。"""
        rows = [
            _row(51, 1, '客户甲', '产品A', date(2026, 4, 15), 100),
            _row(52, 1, '客户甲', '产品A', date(2026, 4, 16), 80),
        ]
        bucket = _idx(rows)['客户甲|产品A']

        assert set(bucket) == {51, 52}
        assert bucket[51]['date'] == '2026-04-15'
        assert bucket[52]['date'] == '2026-04-16'


class TestExistingAggregatesUnaffected:
    def test_date_row_totals_unchanged_by_index_granularity(self):
        """索引改逐条后，日期行的合计/条目数口径不变（回归护栏）。

        日期行是「按天聚合」的虚拟行，编辑明细后它必须仍然等于各明细之和。
        """
        rows = [
            _row(61, 1, '客户甲', '产品A', date(2026, 4, 15), 100),
            _row(62, 1, '客户甲', '产品A', date(2026, 4, 15), 50),
            _row(63, 2, '客户乙', '产品B', date(2026, 4, 15), 30),
        ]
        by_date, _by_key, _idx_map, _ps = _aggregate_monthly_rows(rows, {}, {})
        rows_list = _build_monthly_rows_list(by_date, 4)
        d15 = next(r for r in rows_list if r['date'] == '2026-04-15')

        assert d15['totalQty'] == 180, '日期行合计必须仍等于 3 条明细之和'
        assert d15['planCount'] == 3, '日期行条目数必须仍等于明细行数'


class TestSkuDateIndexCarriesRemark:
    """H-01（2026-12-15 审计）：编辑弹窗必须能拿到该行原备注。

    索引不带 remark 时，前端只能以空串回写 → `update_detail` 把
    `来源订单:PO-xxx` 等溯源备注清空，后续删单/改量按 remark 匹配清理计划明细
    全部失配。故索引条目必须原样下发 remark。
    """

    def test_entry_carries_remark(self):
        rows = [_row(71, 1, '客户甲', '产品A', date(2026, 4, 15), 100,
                     remark='来源订单:PO-001；加急')]
        entry = _idx(rows)['客户甲|产品A'][71]

        assert entry['remark'] == '来源订单:PO-001；加急'

    def test_remark_defaults_to_empty_when_attribute_missing(self):
        """旧调用方的行对象没有 remark 属性 → 按空串下发，不能抛 AttributeError。"""
        legacy = SimpleNamespace(
            detail_id=72, plan_id=1, customer_id=1, customer_name='客户甲',
            product_name='产品A', barcode='6901', plan_date=date(2026, 4, 15),
            quantity=100, factory='东莞',
        )
        entry = _idx([legacy])['客户甲|产品A'][72]

        assert entry['remark'] == ''

    def test_monthly_rows_sql_selects_remark(self):
        """月度聚合 SQL 必须把 d.remark 选出来，否则聚合层永远拿不到原备注。"""
        import asyncio

        from fastapi_app.services.purchase_plan_queries import _fetch_monthly_plan_rows

        captured: dict[str, str] = {}

        class _Result:
            def all(self):
                return []

        class _DB:
            async def execute(self, stmt, params=None):
                captured['sql'] = str(stmt)
                return _Result()

        asyncio.run(_fetch_monthly_plan_rows(_DB(), '2026-04', 0))
        assert 'd.remark' in captured['sql']
