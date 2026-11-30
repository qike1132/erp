"""订正历史数据里「客户已改名、冗余列还是旧名」的行（默认 dry-run，--apply 才写库）。

背景：客户名称在订单/备货/出货/生产等表里是冗余字符串列。2026-11-30 之前
``update_customer`` 不会级联改写这些列，于是改过名的客户在 ``/stock`` 客户列、
报表筛选、采购单里仍显示旧名。代码侧已修（``services/customer_rename.py``），
但**已改名的历史行必须靠本脚本订正**——代码修复只对以后的新改名生效。

用法：
    python scripts/fix_customer_name_refs.py --old "深圳市束光文化科技有限公司" --new "哈小浪"
    python scripts/fix_customer_name_refs.py --old "旧名" --new "新名" --apply

列清单与 API 侧共用 ``CUSTOMER_NAME_REF_COLUMNS``，写库直接复用
``rename_customer_references``，不在这里另抄一份。
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import func, select

from fastapi_app.core.database import ensure_engine_for_current_loop, require_async_session_local
from fastapi_app.services.customer_rename import (
    CUSTOMER_NAME_REF_COLUMNS,
    rename_customer_references,
)
from fastapi_app.shared_models import Customer


async def _count(session, model, column_name: str, value: str) -> int:
    result = await session.execute(
        select(func.count()).select_from(model).filter(getattr(model, column_name) == value)
    )
    return result.scalar() or 0


async def _check_customer(session, old_name: str, new_name: str) -> bool:
    """校验改名关系，返回是否可继续。"""
    new_customer = (await session.execute(select(Customer).where(Customer.name == new_name))).scalar_one_or_none()
    old_customer = (await session.execute(select(Customer).where(Customer.name == old_name))).scalar_one_or_none()
    if new_customer is None:
        print(f"[错误] customer 表里没有「{new_name}」，请先确认新名称（或先在页面改好名）。")
        return False
    if old_customer is not None:
        print(f"[错误] customer 表里仍存在「{old_name}」——新旧两名并存，级联会混淆两个客户。")
        return False
    print(f"[OK] customer 表：{new_name} (id={new_customer.id})")
    return True


async def _invalidate_caches() -> None:
    """删掉库存/客户派生缓存；Redis 不可用只告警，不影响数据订正结果。"""
    try:
        from fastapi_app.core.cache_invalidation import cache_mgr
        from fastapi_app.core.redis_wrapper import safe_delete

        await cache_mgr.invalidate_stock_and_order()
        await safe_delete('active_customer_names', context='客户改名订正')
        print('已失效库存/订单/客户派生缓存。')
    except Exception as exc:  # noqa: BLE001 - 脚本降级：缓存清不掉也不能让订正失败
        print(f'[警告] 缓存失效失败（{exc}），请在页面做一次任意写操作或等待 120 秒。')


async def _main(old_name: str, new_name: str, apply: bool) -> int:
    from _prod_write_guard import describe_target_db

    # 无论 dry-run 还是 --apply 都先把目标库打出来：写错库比写错行更难发现。
    print(f'目标库：{describe_target_db()}')

    await ensure_engine_for_current_loop()
    async with require_async_session_local()() as session:
        if not await _check_customer(session, old_name, new_name):
            return 1

        plan: list[tuple[str, int]] = []
        for model, column_name in CUSTOMER_NAME_REF_COLUMNS:
            cnt = await _count(session, model, column_name, old_name)
            if cnt:
                plan.append((f'{model.__tablename__}.{column_name}', cnt))

        if not plan:
            print(f"\n没有残留旧名「{old_name}」的行，无需订正。")
            # 只在真正写库后清缓存：dry-run 必须零副作用（否则「先跑一遍看看」
            # 会清掉生产库存/订单/报表缓存，造成首屏回源风暴）。
            if apply:
                await _invalidate_caches()
            return 0

        total = sum(cnt for _, cnt in plan)
        print(f'\n待订正 {total} 行：')
        for label, cnt in plan:
            print(f'  - {label}: {cnt}')

        if not apply:
            print(f'\n[DRY RUN] 未写库。确认清单后加 --apply 执行（{old_name} → {new_name}）。')
            return 0

        from _prod_write_guard import require_prod_write_consent

        require_prod_write_consent(
            f'将 {total} 行冗余客户名从「{old_name}」改为「{new_name}」',
            hint='只改客户名字符串，不动数量/状态；先确认已备份，且 customer 表已是新名。',
        )

        updated = await rename_customer_references(session, old_name, new_name)
        # 计账对帐：plan 是写前 COUNT，updated 是实际 rowcount。并发改名/新写入
        # 造成的偏差必须暴露出来，不能被一句「已写库」盖掉。
        expected = dict(plan)
        if updated != expected:
            await session.rollback()
            print('\n[失败] 实际更新行数与写前统计不一致，已回滚（未提交）：')
            for label in sorted(set(expected) | set(updated)):
                print(f'  - {label}: plan={expected.get(label, 0)} actual={updated.get(label, 0)}')
            return 1

        await session.commit()
        print(f'\n已写库：{updated}')
        await _invalidate_caches()
        print('回滚命令（如订正有误）：')
        print(f'  python scripts/fix_customer_name_refs.py --old "{new_name}" --new "{old_name}" --apply')
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(description='订正客户改名后残留的旧客户名')
    parser.add_argument('--old', required=True, help='改名前客户名称')
    parser.add_argument('--new', required=True, help='改名后客户名称')
    parser.add_argument('--apply', action='store_true', help='真正写库（默认只预览）')
    args = parser.parse_args()

    old_name, new_name = args.old.strip(), args.new.strip()
    if not old_name or not new_name or old_name == new_name:
        print('[错误] --old / --new 不能为空且不能相同。')
        return 2

    return asyncio.run(_main(old_name, new_name, args.apply))


if __name__ == '__main__':
    sys.exit(main())
