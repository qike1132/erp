#!/usr/bin/env python
"""迁移链 vs 生产库的结构漂移检查（D8，2026-12-04 审核）。

为什么需要它
------------
`migrations/versions/README.md` 自承两件事：

1. 迁移链有 **4 个 root**（历史并行开发线 + 后期 merge），且「历史上从未端到端跑通」；
2. 生产库的 `alembic_version` 是 **stamp 出来的** —— 也就是说
   `alembic current` 显示「已到 head」**并不证明**库结构与迁移终态一致。

后果：某个迁移的 CREATE/ALTER 只要当年没真正执行（或执行了一半），库里缺列/缺索引，
而代码以为它在 —— 表现为运行期 `UndefinedColumnError`，或索引静默缺失导致慢查询。

本脚本做什么
------------
把「ORM 元数据（= 代码期望）」「迁移链终态（= 空库 upgrade head 的期望）」
「目标库实际结构」三者做**只读**比对，输出差异清单：

- ``--against-db``：连目标库，比对真实表/列/索引（默认读 `DATABASE_URL`）；
- 不带该参数：只比对 ORM 元数据 vs 迁移链（不需要数据库，可用于 CI 冒烟）。

退出码
------
0 = 无差异；1 = 发现差异（打印明细）；2 = 环境异常（连不上库/导入失败）。

安全
----
全程**只读**：只执行 ``information_schema`` / ``pg_indexes`` 查询，不做任何 DDL/DML。
"""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass, field

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@dataclass
class Drift:
    missing_tables: list[str] = field(default_factory=list)
    missing_columns: list[str] = field(default_factory=list)
    missing_indexes: list[str] = field(default_factory=list)
    extra_indexes: list[str] = field(default_factory=list)

    def any(self) -> bool:
        return bool(self.missing_tables or self.missing_columns or self.missing_indexes)

    def dump(self) -> str:
        lines = []
        for label, items in (
            ('缺失表', self.missing_tables),
            ('缺失列', self.missing_columns),
            ('缺失索引', self.missing_indexes),
            ('多余索引（非漂移，仅提示）', self.extra_indexes),
        ):
            if not items:
                continue
            lines.append(f'\n[{label}] {len(items)} 项')
            lines.extend(f'  - {i}' for i in sorted(items))
        return '\n'.join(lines) or '\n（无差异）'


def _orm_expectations() -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """ORM 声明的 (表 → 列集合, 表 → 索引名集合)。"""
    from fastapi_app.shared_models import Base

    columns: dict[str, set[str]] = {}
    indexes: dict[str, set[str]] = {}
    for table in Base.metadata.sorted_tables:
        columns[table.name] = {c.name for c in table.columns}
        indexes[table.name] = {i.name for i in table.indexes if i.name}
    return columns, indexes


def _migration_expectations() -> tuple[set[str], dict[str, set[str]]]:
    """迁移链里出现过的 (表集合, 表 → 列集合)。

    只做**静态**扫描（不执行迁移）：读 ``migrations/versions/*.py`` 的源码文本，
    抓 ``create_table('x'`` 与 ``add_column('x', sa.Column('y'`` 两类调用。
    这是保守估计——宁可漏报也不误报（误报会让人不再看这个脚本）。
    """
    import re
    from pathlib import Path

    versions = Path(PROJECT_ROOT) / 'migrations' / 'versions'
    tables: set[str] = set()
    columns: dict[str, set[str]] = {}

    # 迁移里普遍用包装器（create_table_if_absent / add_column_if_absent），
    # 故用 \w* 匹配任意后缀；只抓「表名/列名字面量作为首参」的写法。
    create_re = re.compile(r"create_table\w*\(\s*['\"](?P<t>\w+)['\"]")
    add_col_re = re.compile(
        r"add_column\w*\(\s*['\"](?P<t>\w+)['\"]\s*,\s*sa\.Column\(\s*['\"](?P<c>\w+)['\"]",
    )
    # 相当多迁移直接写原生 SQL（`CREATE TABLE IF NOT EXISTS x (...)`），
    # 只认 alembic 的 create_table 会把这些表误判为「迁移链缺失」。
    raw_create_re = re.compile(
        r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?\"?(?P<t>[A-Za-z_]\w*)\"?",
        re.IGNORECASE,
    )
    for path in versions.glob('*.py'):
        text = path.read_text(encoding='utf-8', errors='replace')
        for m in create_re.finditer(text):
            tables.add(m.group('t'))
        for m in add_col_re.finditer(text):
            tables.add(m.group('t'))
            columns.setdefault(m.group('t'), set()).add(m.group('c'))
        for m in raw_create_re.finditer(text):
            tables.add(m.group('t'))
    return tables, columns


def check_orm_vs_migrations() -> Drift:
    """ORM vs 迁移链：迁移里从没出现过 ORM 声明的表 → 很可能是「stamp 出来的假状态」。"""
    drift = Drift()
    orm_columns, _ = _orm_expectations()
    migration_tables, _ = _migration_expectations()

    # 只对「迁移里一条 create_table 都没有」的表报警；列级不做（迁移里的
    # 复合写法太多，静态抓取误报率高）。
    for table in sorted(orm_columns):
        if table not in migration_tables:
            drift.missing_tables.append(f'{table}（迁移链无 create_table，ORM 有声明）')
    return drift


def check_against_db() -> Drift:
    """连库比对真实结构（只读）。"""
    import psycopg

    # 只认 DATABASE_URL（.env.example 里已声明）；不要再引入第二个环境变量名，
    # 否则 env-drift 门禁会记一条「代码读取但模板未声明」。
    url = os.getenv('DATABASE_URL') or ''
    if not url:
        raise RuntimeError('未设置 DATABASE_URL，无法连库比对（或用 --orm-only）')
    url = url.replace('postgresql+psycopg://', 'postgresql://')

    orm_columns, orm_indexes = _orm_expectations()
    drift = Drift()

    with psycopg.connect(url, connect_timeout=10) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT table_name, column_name FROM information_schema.columns "
                "WHERE table_schema = 'public'",
            )
            db_columns: dict[str, set[str]] = {}
            for table, column in cur.fetchall():
                db_columns.setdefault(table, set()).add(column)

            cur.execute("SELECT tablename, indexname FROM pg_indexes WHERE schemaname = 'public'")
            db_indexes: dict[str, set[str]] = {}
            for table, index in cur.fetchall():
                db_indexes.setdefault(table, set()).add(index)

    for table, expected_cols in sorted(orm_columns.items()):
        if table not in db_columns:
            drift.missing_tables.append(f'{table}（ORM 有声明，库中不存在）')
            continue
        for col in sorted(expected_cols - db_columns[table]):
            drift.missing_columns.append(f'{table}.{col}')

        expected_idx = orm_indexes.get(table, set())
        actual_idx = db_indexes.get(table, set())
        for idx in sorted(expected_idx - actual_idx):
            drift.missing_indexes.append(f'{table}.{idx}')
        for idx in sorted(actual_idx - expected_idx):
            # 主键/唯一约束会自动生成索引，属正常；只提示非约束型多余索引
            if idx.startswith(('pk_', 'sqlite_')):
                continue
            drift.extra_indexes.append(f'{table}.{idx}')

    return drift


def main() -> int:
    parser = argparse.ArgumentParser(description='迁移链 / ORM / 生产库 结构漂移检查（只读）')
    parser.add_argument('--against-db', action='store_true', help='连目标库比对真实结构')
    parser.add_argument('--orm-only', action='store_true', help='只做 ORM vs 迁移链（不需要库）')
    args = parser.parse_args()

    sys.path.insert(0, PROJECT_ROOT)
    try:
        if args.against_db:
            drift = check_against_db()
        else:
            drift = check_orm_vs_migrations()
    except Exception as exc:  # noqa: BLE001 - 环境异常统一 exit 2，便于 CI 与人工区分
        print(f'[ERROR] 检查失败（环境异常）: {type(exc).__name__}: {exc}', file=sys.stderr)
        return 2

    mode = 'ORM vs 库' if args.against_db else 'ORM vs 迁移链'
    print(f'=== 结构漂移检查（{mode}）===')
    print(drift.dump())
    if drift.any():
        print('\n[FAIL] 存在结构漂移：按上面清单核对迁移是否真的执行过（可能是 stamp 出来的状态）')
        return 1
    if args.against_db:
        print('\n[PASS] 未发现结构漂移（ORM vs 实际库，含表/列/索引存在性）')
    else:
        # M-17（2026-12-05 审计）：--orm-only 的 PASS 必须说清覆盖边界。
        # 原文案「未发现结构漂移」会让人误以为「库结构与迁移终态一致」，而本模式
        # 只查「ORM 有表、迁移链无 create_table」一个方向，**列级与索引级完全不比**
        # （见 check_orm_vs_migrations 的 :123-124 注释「列级不做，静态抓取误报率高」）。
        # 而 stamp 漂移最典型的形态恰恰是**缺列/缺索引** —— 正是本模式不查的那部分。
        # 真正能查缺列的是 --against-db（需 DATABASE_URL，且未接入任何门禁）。
        print('\n[PASS] 未发现结构漂移（**仅表级粗查**）')
        print('       ⚠ 本模式不比对列与索引 —— stamp 漂移最典型的「缺列/缺索引」查不出来。')
        print('       要核「库结构与迁移终态是否一致」请用 --against-db（需 DATABASE_URL）。')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
