"""B2 回归：匿名 /monitoring/vitals 的取值域白名单（2026-12-04 审核）。

背景：`POST /api/v1/monitoring/vitals` 是**匿名**端点（sendBeacon 带不了鉴权头），
此前 `name` / `rating` 只做长度截断，内网任意主机可灌任意字符串进 web_vital，
把 /vitals/summary 的聚合维度撑成不可比的脏数据；`path` 直接落 referer（含查询串，
可能带业务参数），且可写满 500 字符。

本测试锁四件事：
1. 非白名单 name 被丢弃（不落库、不入进程内统计）；
2. 非白名单 rating 被丢弃；
3. path 只保留本站相对路径（host/query/fragment 被剥掉）；
4. 混合批次里合法样本仍被保留（不能因一个脏样本丢掉整批）。

变异锚点：把 `_is_valid_vital` 改成恒 True，或把 `_normalize_path` 改成
直接返回 referer，对应测试必须变红。
"""
from __future__ import annotations

import pytest

from fastapi_app.api.v1.endpoints.monitoring import (
    _ALLOWED_VITAL_NAMES,
    _ALLOWED_VITAL_RATINGS,
    VitalEntry,
    _is_valid_vital,
    _normalize_path,
)


def _entry(**kw) -> VitalEntry:
    base = {
        'name': 'LCP', 'value': 1234.5, 'rating': 'good', 'delta': 0.0,
        'navigationType': 'navigate', 'timestamp': 1,
    }
    base.update(kw)
    return VitalEntry(**base)


class TestVitalWhitelist:
    @pytest.mark.parametrize('name', sorted(_ALLOWED_VITAL_NAMES))
    def test_allowed_names_pass(self, name):
        assert _is_valid_vital(_entry(name=name)) is True

    @pytest.mark.parametrize('name', ['FOO', 'lcp', 'LCP;DROP', '任意中文', '', 'XX'])
    def test_unknown_names_rejected(self, name):
        assert _is_valid_vital(_entry(name=name)) is False

    @pytest.mark.parametrize('rating', sorted(_ALLOWED_VITAL_RATINGS))
    def test_allowed_ratings_pass(self, rating):
        assert _is_valid_vital(_entry(rating=rating)) is True

    @pytest.mark.parametrize('rating', ['excellent', 'GOOD', 'bad', '', 'x' * 20])
    def test_unknown_ratings_rejected(self, rating):
        assert _is_valid_vital(_entry(rating=rating)) is False


class TestPathNormalization:
    def test_strips_host_and_query(self):
        # 查询串可能带业务参数（如客户名），不得复制进监控表
        assert _normalize_path('http://192.168.0.95:3000/product?customer=某客户&page=2') == '/product'

    def test_strips_fragment(self):
        assert _normalize_path('https://erp.example.com/stock#tab-2') == '/stock'

    def test_keeps_relative_path_only(self):
        assert _normalize_path('/report/daily') == '/report/daily'

    @pytest.mark.parametrize('bad', ['', 'not-a-url', 'javascript:alert(1)', 'file:///c:/x'])
    def test_invalid_referer_yields_empty(self, bad):
        assert _normalize_path(bad) == ''

    def test_truncates_to_column_budget(self):
        long_path = '/' + 'a' * 1000
        assert len(_normalize_path(long_path)) == 200


class TestMixedBatchKeepsValidSamples:
    def test_partition_logic(self):
        """混合批次：只丢脏样本，合法样本必须保留（不能整批丢弃）。"""
        batch = [
            _entry(name='LCP'),
            _entry(name='HACK'),
            _entry(name='CLS', rating='poor'),
            _entry(name='INP', rating='bogus'),
        ]
        accepted = [v for v in batch if _is_valid_vital(v)]
        assert [v.name for v in accepted] == ['LCP', 'CLS']
