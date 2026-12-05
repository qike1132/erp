"""B12 回归：本地撤销 LRU 的容量与逐出可观测性（2026-12-04 审核）。

背景：`_LOCAL_REVOKED_JTIS` 是 Redis 故障期**唯一**的撤销依据
（`is_token_revoked(fail_closed=True)` 查它）。容量若被批量登出打满，
被逐出的最早 jti 在 Redis 仍不可用时会被判为「未撤销」—— 已登出的 token
重新生效。原容量 1000 偏小，且逐出完全无信号。

本测试锁三件事：
1. 容量 >= 10000（按并发会话量级，不能再退回 1000）；
2. 逐出会累加 `evictions`（可观测）；
3. 未超容量时不逐出。
"""
from __future__ import annotations

from fastapi_app.core.auth import blacklist


def test_local_revocation_lru_is_large_enough():
    assert blacklist._LOCAL_REVOKED_JTIS._maxsize >= 10000, (
        '本地撤销缓存容量被改小：Redis 故障期批量登出会丢撤销记录'
    )


def test_eviction_counter_tracks_loss():
    lru = blacklist._LRUSet(maxsize=3)
    for i in range(3):
        lru.add(f'jti-{i}')
    assert lru.evictions == 0, '未超容量不得逐出'

    lru.add('jti-overflow')
    assert lru.evictions == 1, '逐出必须被计数（逐出 = 撤销信息丢失）'
    assert lru.contains('jti-0') is False, '最早写入的条目应被逐出'
    assert lru.contains('jti-overflow') is True


def test_contains_refreshes_recency():
    """contains 命中要 move_to_end，否则「正在被反复校验的 token」会被优先逐出。"""
    lru = blacklist._LRUSet(maxsize=2)
    lru.add('a')
    lru.add('b')
    assert lru.contains('a') is True   # 刷新 a 的活跃度
    lru.add('c')                        # 应逐出 b 而非 a
    assert lru.contains('a') is True
    assert lru.contains('b') is False
