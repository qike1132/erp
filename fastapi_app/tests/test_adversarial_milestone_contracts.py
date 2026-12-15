"""里程碑契约·**对抗性**补充测试（T03 作用域排序）。

本文件只保留 ``order_scopes`` 的对抗性把关（计算器口径相关测试已随物料计算器下线删除）：

1. ``order_scopes`` **输入顺序无关性**（既有用例只传 ``set``，未证明「同一集合不同
   传入顺序 → 同一结果」；且直接测 ``utils.scope_order.order_scopes`` 本体，而非
   仅经 ``purchase_order_generate._scope_order`` 间接覆盖）；
   - ``{3, 12}`` → ``[3, 12]``（**数值**序，非 ``'角色#12' < '角色#3'`` 字典序）；
   - ``{2, 10, None}`` → ``[None, 2, 10]``；
   - 去重、``None`` 至多一次、混合具名/无名。

注：原第 3 节「``role_service.ensure_global_role`` 幂等」已随「角色产品私有化」
（迁移 088/089，全局角色字典下线）一并删除。
"""
from fastapi_app.utils.scope_order import order_scopes

# ---------------------------------------------------------------------------
# 1) order_scopes：输入顺序无关 + 数值序（跨位数）
# ---------------------------------------------------------------------------

class TestOrderScopesInputOrderIndependence:
    """``order_scopes`` 是集合语义：传入顺序不得影响结果；无名时按 id 数值升序。"""

    def test_cross_digit_numeric_order_not_lexicographic(self):
        # '角色#12' < '角色#3' 是字典序陷阱；数值序必须为 [3, 12]
        assert order_scopes({3, 12}) == [3, 12]
        assert order_scopes({12, 3}) == [3, 12]

    def test_expected_shapes_from_spec(self):
        assert order_scopes({3, 12}) == [3, 12]
        assert order_scopes({2, 10, None}) == [None, 2, 10]

    def test_none_always_first(self):
        assert order_scopes({3, 12, None}) == [None, 3, 12]
        assert order_scopes({12, None, 3}) == [None, 3, 12]

    def test_input_order_independence_list_permutations(self):
        """同一集合以任意顺序（list 而非 set）传入，结果必须完全一致。"""
        import itertools

        items = [None, 3, 12, 2, 10]
        expected = order_scopes(items)
        assert expected == [None, 2, 3, 10, 12]  # 数值序，None 恒首位
        for perm in itertools.permutations(items):
            assert order_scopes(list(perm)) == expected, f'顺序 {perm} 改变了结果'

    def test_dedup_and_none_at_most_once(self):
        assert order_scopes([4, 4, None, None, 2, 2]) == [None, 2, 4]

    def test_mixed_named_and_unnamed(self):
        """name_of 只解析出部分角色时：有名按名升序，无名按 id 数值序混排且稳定。"""
        # role 2 名「乙」，role 10 无名 → 无名退化为「角色#10」的键参与排序
        names = {2: '乙'}
        result = order_scopes({2, 10, None}, name_of=lambda rid: names.get(rid))
        # 「乙」<「角色#10」？取决于 Unicode：比较结果必须**确定且可复现**——
        # 这里断言与「命名键（显示名, id）」升序一致，并断言集合完整、None 首位。
        assert result[0] is None
        assert set(result[1:]) == {2, 10}
        assert result[1:] == sorted(
            [2, 10], key=lambda rid: (('乙' if rid == 2 else f'角色#{rid}'), rid)
        )

    def test_empty_and_single(self):
        assert order_scopes([]) == []
        assert order_scopes({None}) == [None]
        assert order_scopes({7}) == [7]
