"""备份记录与状态。"""
from __future__ import annotations

import asyncio
import contextlib
import io
import json
import logging
import shutil
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from ._constants import (
    _MAX_PRE_RESTORE_BACKUPS,
    BACKUP_DIR,
    BACKUP_NAME_PREFIXES,
    BACKUP_RECORD_SUFFIXES,
    PRE_RESTORE_DIR,
    ROWS_SOURCE_EXACT_COUNT_FALLBACK,
)
from .cache_restore import REDIS_RESTORE_MESSAGE
from .crypto import (
    get_backup_encryption_password,
    is_encryption_enabled,
    sha256_bytes,
    sha256_file,
)
from .exceptions import BackupFileError

logger = logging.getLogger(__name__)

# 模块级记录写入失败计数器（P1+P2）：每累计 3 次失败发送一次告警，避免告警风暴
_record_write_fail_count: int = 0

# 后台告警任务强引用集合：asyncio 对 Task 仅持弱引用，不保存引用会被 GC 中途回收（官方文档警告）
_background_tasks: set[asyncio.Task] = set()

# 正式备份文件命名约定：m5_fix_verify_*/erp_m3drill_* 等演练/测试件不计入统计与列表
# （前缀/后缀单源见 _constants，L-1）
_BACKUP_NAME_PREFIXES = BACKUP_NAME_PREFIXES
_BACKUP_FILE_SUFFIXES = BACKUP_RECORD_SUFFIXES

# 文件名时间戳格式：'YYYYMMDD_HHMMSS'（解析见 verify/query_service._parse_timestamp_from_filename）


def _is_backup_file(f: Path) -> bool:  # log-context: internal helper 无请求上下文
    """是否为正式备份文件(按命名约定排除演练/测试临时件)"""
    return (
        f.is_file()
        and f.name.startswith(_BACKUP_NAME_PREFIXES)
        and f.name.endswith(_BACKUP_FILE_SUFFIXES)
    )


def ensure_backup_dir():  # log-context: internal helper 无请求上下文
    """确保备份目录存在"""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)


def ensure_pre_restore_dir():  # log-context: internal helper 无请求上下文
    """确保恢复前安全备份目录存在"""
    PRE_RESTORE_DIR.mkdir(parents=True, exist_ok=True)


def write_backup_meta_file(filepath, manifest: dict, *, record_type: str = 'full'):  # log-context: internal helper 无请求上下文
    """为备份文件写入 .meta sidecar（P0-4 落地）。

    - created_at 与 _backup_created_time 的读取约定对齐（'%Y-%m-%d %H:%M:%S'），
      文件被复制/移动后保留策略不再依赖不可靠的 mtime；
    - 加密备份（.zip.enc）无法直接读 manifest，列表/状态展示依赖本 sidecar；
    - 写入失败仅告警，不阻塞备份主流程。
    """
    try:
        from fastapi_app.core.backup_encryption import create_meta_file
        fp = Path(filepath)
        meta = {
            # 本地 naive：_read_backup_timestamp 用 strptime 解析并与本地保留期比较，
            # 改 UTC 会让存量 sidecar 解析失败/保留期偏移；刻意保持。
            # L-33/N-55（2026-11-21 审计）：本字段是备份域「三种时间口径」之一，
            # **刻意不**并入 isoformat_business 统一——'%Y-%m-%d %H:%M:%S' 是与
            # _backup_created_time 的 strptime 读写契约，改格式 = 存量 sidecar
            # 全部解析失败回退 mtime，反而丢掉权威时间。机器可读对外口径的统一
            # 在 validation.py / restore.py 响应层完成（见 core/business_time.isoformat_business）。
            'created_at': manifest.get('exported_at') or datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            # 增量基准（snapshot 一致性起点）随 sidecar 落盘：加密包读不到 manifest，
            # _read_backup_timestamp 对 .enc 只能查这里。缺了它加密路径回退 created_at，
            # baseline 缺口修复对生产默认的加密备份无效。
            'baseline_at': manifest.get('baseline_at'),
            'filename': fp.name,
            'size': fp.stat().st_size,
            'type': manifest.get('type', record_type),
            'encrypted': bool(manifest.get('encrypted', False)),
            'format_version': manifest.get('version'),
            'table_count': manifest.get('table_count'),
            'total_rows': manifest.get('total_rows'),
            # S4：完整性自述随 sidecar 落盘。加密备份读不到 manifest，
            # 列表/补录/判状态只能靠这里，缺了它加密备份永远判 success。
            # dump_format 必须一并落盘，否则 JSON 降级包在补录侧仍判 success。
            'dump_format': manifest.get('dump_format'),
            'failed_tables': manifest.get('failed_tables') or [],
            'coverage': manifest.get('coverage'),
            'exported_by': manifest.get('exported_by'),
            'remark': manifest.get('remark', ''),
            'checksum': sha256_file(fp),
        }
        meta_path = fp.parent / (fp.name + '.meta')
        meta_path.write_bytes(create_meta_file(meta))
        return meta_path
    except (OSError, ValueError, AttributeError, TypeError) as e:
        logger.warning(f'写入备份 .meta 失败（不阻塞主流程）: {e}')
        return None


def _read_backup_meta(f: Path) -> dict | None:  # log-context: internal helper 无请求上下文
    """读取备份文件的 .meta sidecar，不存在或损坏时返回 None。"""
    meta_path = f.parent / (f.name + '.meta')
    if not meta_path.exists():
        return None
    try:
        return json.loads(meta_path.read_text(encoding='utf-8'))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None


# ---------------------------------------------------------------------------
# 备份完整性判据（S4）
#
# 背景：历史上 backup_record.status 只反映「进程有没有抛异常」——
# 增量备份里某张表查询失败被吞掉、全量备份的 table_count 只是「数到的表数」，
# 于是缺表的备份照样记 success，事后无法区分「完整」与「当时没人报错」。
# 这里把「产物自述的覆盖情况」收敛成单一判据，所有写记录的地方都必须用它。
# ---------------------------------------------------------------------------
STATUS_SUCCESS = 'success'
STATUS_PARTIAL = 'partial'
STATUS_UNKNOWN = 'unknown'
STATUS_RUNNING = 'running'
STATUS_FAILED = 'failed'

# remark 里最多列出多少张问题表，避免异常时 remark 被表名刷爆
_MAX_REPORTED_TABLES = 10


def _collect_problem_tables(info: dict | None) -> list[str]:
    """收集产物自述的「缺失/失败」表名，去重并保持出现顺序。"""
    if not isinstance(info, dict):
        return []
    problems: list[str] = []

    def _extend(value) -> None:
        if not value:
            return
        if isinstance(value, str):
            items: list = [value]
        elif isinstance(value, dict):
            items = list(value.keys())
        elif isinstance(value, (list, tuple, set, frozenset)):
            items = list(value)
        else:
            return
        for item in items:
            name = str(item).strip()
            if name and name not in problems:
                problems.append(name)

    for key in ('failed_tables', 'missing_tables', 'error_tables'):
        _extend(info.get(key))
    coverage = info.get('coverage')
    if isinstance(coverage, dict):
        for key in ('failed_tables', 'missing_tables', 'count_failed_tables'):
            _extend(coverage.get(key))
    # 行级/批次级错误（如 json_backup 的 batch_errors）的键就是表名
    batch_errors = info.get('batch_errors')
    if isinstance(batch_errors, dict):
        _extend(list(batch_errors.keys()))
    return problems


def _is_table_scoped_backup(info: dict) -> bool:
    """判断产物是不是「表级备份」（用户显式指定 tables / exclude_tables）。

    两个自述键都要认，否则重新同步补齐的记录会退回「表级备份恒 partial」：

    - manifest 与 .meta sidecar：``type``（'partial' if partial else 'full'，
      见 orchestration/core.py::_build_manifest）；
    - ``list_backup_files`` 的明文 zip 条目：manifest.type 被放在 ``format``
      （历史契约，见该函数），加密包与 sidecar 则走 ``type``。
    """
    return info.get('type') == 'partial' or info.get('format') == 'partial'


def evaluate_backup_completeness(info: dict | None) -> tuple[str, str]:
    """由备份产物描述推导 (status, 问题说明) 二元组。

    - 产物自述有缺失/失败表，或 coverage.complete 为 False → ('partial', 说明)
    - dump_format 为 json 且**不是**表级备份（pg_dump 不可用的降级产物）
      → ('partial', 说明)。AUD-03（2026-10-24 审计）：JSON 降级包不含 schema、
      无法在空库/新机恢复，若仍判 success，灾难恢复能力会静默失效且 7 天保留期
      后可用的 pg_dump 包被清理光。旧产物无 dump_format 字段不回溯改判（保持其
      历史状态）。表级备份恰好相反：它固定走 JSON 产物（见 _export_database），
      dump_format=json 是设计行为而非降级，按降级判则每次表级备份恒 partial 并
      误写「pg_dump 不可用」，真缺口被噪声掩掉（审计 P1-12）。
    - rows_source 为 exact_count_fallback（产物不可解析、行数回退实时 COUNT）
      → ('partial', 说明)。回退只发生在读产物失败时，等同于「这份产物没被成功
      读过」，不能记成功，否则坏产物会占住保留位、挤掉可用的旧备份。
    - 没有完整性自述（None/空 dict/非 dict/只有文件元数据）→ ('unknown', 说明)。
      不能把「没人自述有问题」当成「已验证完整」；旧记录状态不回溯，但重新同步
      或新产物缺 sidecar 时必须让运维看到 unknown。
    - 有完整性自述且无问题 → ('success', '')

    本函数只做「产物自述」判定；自述缺失统一返回 unknown，不凭文件存在推断完整。
    历史 BackupsRecord 的既有 status 不会被回溯改写，但重新同步时会按本口径更新。
    """
    completeness_keys = {
        'coverage', 'failed_tables', 'missing_tables', 'error_tables',
        'batch_errors', 'dump_format', 'rows_source',
    }
    if not isinstance(info, dict) or not any(
        key in info and info[key] is not None for key in completeness_keys
    ):
        return (
            STATUS_UNKNOWN,
            '完整性自述缺失：产物未提供覆盖度/失败表/降级格式，不能视为已验证完整',
        )
    problems = _collect_problem_tables(info)
    # 表级备份固定走 JSON 产物：还原按表 upsert，psql 的整库重建与表级语义冲突
    # （见 orchestration/core.py::_export_database），故 dump_format 恒为 json。
    # 这是设计行为、不是 pg_dump 降级；按降级判会让每一次表级备份恒 partial 且
    # remark 误写「pg_dump 不可用」，把真正的 failed_tables/覆盖度缺口淹掉（P1-12）。
    table_scoped = _is_table_scoped_backup(info)
    degraded_json = info.get('dump_format') == 'json' and not table_scoped
    # 行数回退 = 读产物失败（_collect_table_row_counts 只在解析异常时回退），
    # 说明这份产物没被成功读过，不能算「已验证完整」。
    rows_fallback = info.get('rows_source') == ROWS_SOURCE_EXACT_COUNT_FALLBACK
    incomplete = bool(problems) or degraded_json or rows_fallback
    coverage = info.get('coverage') if isinstance(info, dict) else None
    if isinstance(coverage, dict) and coverage.get('complete') is False:
        incomplete = True
    if not incomplete:
        return STATUS_SUCCESS, ''
    if degraded_json:
        detail = 'pg_dump 不可用，本次为 JSON 降级备份（不含 schema，无法在空库恢复）'
        if problems:
            shown = problems[:_MAX_REPORTED_TABLES]
            detail += f'；缺失/失败表: {", ".join(shown)}'
        return STATUS_PARTIAL, detail
    if rows_fallback:
        detail = '备份产物不可解析，行数回退为实时 COUNT(*)（与导出非同一快照，不能视为已验证完整）'
        if problems:
            shown = problems[:_MAX_REPORTED_TABLES]
            detail += f'；缺失/失败表: {", ".join(shown)}'
        return STATUS_PARTIAL, detail
    if problems:
        shown = problems[:_MAX_REPORTED_TABLES]
        detail = f'缺失/失败表: {", ".join(shown)}'
        if len(problems) > len(shown):
            detail += f' 等 {len(problems)} 张'
    else:
        detail = '覆盖度自检未通过（详见 manifest.coverage）'
    return STATUS_PARTIAL, detail


def compose_remark(base: str | None, detail: str) -> str:
    """把问题说明追加到 remark 上（空说明则原样返回）。"""
    text_base = (base or '').strip()
    if not detail:
        return text_base
    return f'{text_base}；{detail}' if text_base else detail


async def write_backup_record(
    db: AsyncSession,
    *,
    record_type: str,
    trigger_type: str = 'manual',
    filename: str | None = None,
    size: int | None = None,
    table_count: int | None = None,
    total_rows: int | None = None,
    operator: str | None = None,
    remark: str | None = None,
    # status 必填（S4）：默认 'success' 会让「忘了传」与「真的完整」无法区分
    status: str,
    error_message: str | None = None,
    duration_seconds: float | None = None,
    ip_address: str | None = None,
    user_agent: str | None = None,
    parent_record_id: int | None = None,
    manifest_summary: dict | None = None,
    schedule_id: int | None = None,
    encrypted: bool | None = None,
) -> None:
    """写入备份操作记录到 BackupRecord 表。

    status 为必填（S4）：不允许「不传就成功」。取值见 STATUS_* 常量，
    由 evaluate_backup_completeness() 从备份产物（manifest / .meta /
    incremental 返回值）推导；失败路径显式传 STATUS_FAILED。
    """
    try:
        from fastapi_app.shared_models.backup_record import BackupRecord
        record = BackupRecord(
            type=record_type, trigger_type=trigger_type, filename=filename,
            size=size, table_count=table_count, total_rows=total_rows,
            operator=operator, remark=remark, status=status,
            error_message=error_message, duration_seconds=duration_seconds,
            ip_address=ip_address, user_agent=user_agent,
            parent_record_id=parent_record_id,
            manifest_summary=manifest_summary,
            schedule_id=schedule_id,
            encrypted=encrypted,
        )
        db.add(record)
        await db.flush()
    except (SQLAlchemyError, OSError) as e:
        global _record_write_fail_count
        _record_write_fail_count += 1
        logger.warning(f'写入备份记录失败（不阻塞主流程）: {e}')
        # 每累计3次失败发送一次告警，避免告警风暴
        if _record_write_fail_count % 3 == 0:
            # 告警失败不影响主流程
            with contextlib.suppress(Exception):
                from fastapi_app.services.backup.metrics.alert_service import alert_service
                # 尝试获取事件循环，有则发送告警，无则跳过（同步上下文无法 await）
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    loop = None
                if loop:
                    # 保留强引用，避免告警任务被 GC 中途回收（asyncio 仅持弱引用）
                    # M4：外发只给类型名与失败次数，异常原文留内部日志
                    _task = loop.create_task(alert_service.send_alert(
                        task_name='backup_record_write',
                        error=(f'备份记录写入已连续失败 {_record_write_fail_count} 次: '
                               f'{type(e).__name__}（详见内部日志）'),
                        task_type='backup',
                        severity='error',
                    ))
                    _background_tasks.add(_task)
                    _task.add_done_callback(_background_tasks.discard)


def _apply_completeness_keys(entry: dict, source: dict) -> None:
    """把完整性自述按「源数据真有键」透传，并清掉值为 None 的 dump_format。

    无条件注入空值会把「旧产物无自述」洗成「自述为干净」，unknown 分支永远不可达
    （2026-10-30 审计 B-M3）。
    """
    if 'failed_tables' in source:
        entry['failed_tables'] = source['failed_tables']
    if 'coverage' in source:
        entry['coverage'] = source['coverage']
    if entry.get('dump_format') is None:
        entry.pop('dump_format', None)


def list_backup_files() -> list[dict]:  # log-context: internal helper 无请求上下文
    """列出服务器上的所有备份文件。

    返回条目同时携带 ``filename`` 与 ``mtime`` 两个字段：

    - ``filename`` 是对外序列化契约键 —— ``GET /backup/list`` 原样透传该条目，
      ``sync_backup_records`` 与 ``verify.query_service`` 也按此键消费，不可更名；
    - ``mtime`` 供校验/统计侧判定"最近备份时间"使用，语义与
      ``cleanup_old_backups`` 内部扫描保持同名同义。

    历史上漏发 ``mtime``（且校验侧按不存在的 ``name`` 取值）会让健康检查
    把"最近备份时间"算成 1970-01-01，凭空报出"超过24小时"告警。
    """
    backups = []
    if BACKUP_DIR.exists():
        for f in sorted(BACKUP_DIR.iterdir(), reverse=True):
            if not _is_backup_file(f):
                continue
            try:
                stat = f.stat()
            except OSError as e:
                # 保留策略可能在扫描期间删除文件，属良性竞态：跳过而非让整个列表失败
                logger.warning(f'跳过无法读取元信息的备份文件 {f.name}: {e}')
                continue
            entry: dict = {'filename': f.name, 'mtime': stat.st_mtime, 'size': stat.st_size}
            if f.name.endswith('.zip'):
                try:
                    with zipfile.ZipFile(f, 'r') as zf:
                        if 'manifest.json' in zf.namelist():
                            manifest = json.loads(zf.read('manifest.json'))
                            entry.update({
                                'format': manifest.get('type', 'zip'),
                                'exported_at': manifest.get('exported_at', ''),
                                'exported_by': manifest.get('exported_by', ''),
                                'remark': manifest.get('remark', ''),
                                'table_count': manifest.get('table_count', 0),
                                'total_rows': manifest.get('total_rows', 0),
                                'includes': manifest.get('includes', {}),
                                'base_timestamp': manifest.get('base_timestamp', ''),
                                'encrypted': manifest.get('encrypted', False),
                                # S4：完整性自述透传，供 sync 补录时判定真实状态。
                                # 只在源数据真有键时透传：无条件注入空值会把「旧产物无自述」
                                # 洗成「自述为干净」，unknown 分支永远不可达（审计 B-M3）。
                                'dump_format': manifest.get('dump_format'),
                            })
                            _apply_completeness_keys(entry, manifest)
                except (OSError, zipfile.BadZipFile, ValueError) as e:
                    logger.warning(f'读取 ZIP 备份 {f.name} 失败: {e}')
                    entry['error'] = str(e)
            elif f.name.endswith('.zip.enc'):
                # 加密备份无法直接读 manifest，展示信息来自 .meta sidecar（P0-4）
                entry.update({'format': 'zip', 'encrypted': True})
                if meta := _read_backup_meta(f):
                    entry.update({
                        'type': meta.get('type', 'full'),
                        'exported_at': meta.get('created_at', ''),
                        'exported_by': meta.get('exported_by', ''),
                        'remark': meta.get('remark', ''),
                        'table_count': meta.get('table_count', 0),
                        'total_rows': meta.get('total_rows', 0),
                        'dump_format': meta.get('dump_format'),
                    })
                    _apply_completeness_keys(entry, meta)
            elif f.name.endswith('.json'):
                try:
                    data = json.loads(f.read_text(encoding='utf-8'))
                    entry.update({
                        'format': 'json',
                        'exported_at': data.get('exported_at', ''),
                        'exported_by': data.get('exported_by', ''),
                        'remark': data.get('remark', ''),
                        'table_count': len(data.get('tables', {})),
                        'total_rows': sum(t.get('count', len(t.get('rows', []))) for t in data.get('tables', {}).values()),
                        'dump_format': 'json',
                    })
                    _apply_completeness_keys(entry, data)
                except (OSError, json.JSONDecodeError, ValueError) as e:
                    logger.warning(f'读取 JSON 备份 {f.name} 失败: {e}')
                    entry['error'] = str(e)
            backups.append(entry)
    return backups


def get_backup_status() -> dict:  # log-context: internal helper 无请求上下文
    """获取备份系统状态概览"""
    from .verify import get_checksum_tables
    last_full: dict | None = None
    total_backups = 0
    total_size = 0
    if BACKUP_DIR.exists():
        # 按 mtime 取最近：文件名字典序会把 erp_auto_* 排到 erp_backup_* 之前，
        # 导致"上次备份"选中错误文件；同时只统计正式备份件，演练件不计入
        backup_files = sorted(
            (f for f in BACKUP_DIR.iterdir() if _is_backup_file(f)),
            key=lambda f: f.stat().st_mtime,
            reverse=True,
        )
        for f in backup_files:
            total_backups += 1
            total_size += f.stat().st_size
            if last_full:
                continue
            try:
                if f.name.endswith('.zip.enc'):
                    # 加密备份从 .meta sidecar 取类型与时间（P0-4）
                    meta = _read_backup_meta(f) or {}
                    if meta.get('type') == 'full' or (not meta and f.name.startswith('erp_backup_')):
                        last_full = {
                            'filename': f.name, 'size': f.stat().st_size,
                            'created_at': meta.get('created_at', ''),
                            'exported_at': meta.get('created_at', ''),
                            'exported_by': meta.get('exported_by', ''),
                            'remark': meta.get('remark', ''), 'type': 'full',
                            'table_count': meta.get('table_count', 0),
                            'total_rows': meta.get('total_rows', 0),
                            'encrypted': True,
                        }
                elif f.name.endswith('.zip'):
                    with zipfile.ZipFile(f, 'r') as zf:
                        if 'manifest.json' in zf.namelist():
                            mf = json.loads(zf.read('manifest.json'))
                            if mf.get('type') == 'full':
                                last_full = {
                                    'filename': f.name, 'size': f.stat().st_size,
                                    'created_at': datetime.fromtimestamp(
                                        f.stat().st_mtime).strftime('%Y-%m-%d %H:%M:%S'),
                                    'exported_at': mf.get('exported_at', ''),
                                    'exported_by': mf.get('exported_by', ''),
                                    'remark': mf.get('remark', ''), 'type': 'full',
                                    'table_count': mf.get('table_count', 0),
                                    'total_rows': mf.get('total_rows', 0),
                                }
            except (json.JSONDecodeError, OSError, ValueError) as e:
                logger.warning(f'解析备份清单失败: {e}')
                continue
    try:
        du = shutil.disk_usage(str(BACKUP_DIR))
        disk_usage_percent = round(du.used / du.total * 100, 1)
    except OSError:
        disk_usage_percent = None
    return {
        'success': True, 'backup_dir': str(BACKUP_DIR),
        'total_backups': total_backups, 'total_size_bytes': total_size,
        'last_full_backup': last_full,
        'disk_usage_percent': disk_usage_percent,
        'checksum_tables': sorted(get_checksum_tables()),

        # P1-20（2026-11-17 审计）：加密状态必须可见。前端手动备份硬编码 encrypt=true，
        # 总开关关闭时后端会**静默**忽略它、产出明文包；不把开关状态报出来，运维只能
        # 靠「文件名是不是 .zip.enc」去猜，页面上的密码框还会诱导他配一个无效密码。
        'encryption_enabled': is_encryption_enabled(),
        # 仅当「开关开 且 有可用密码」时为 True —— 否则 encrypt=true 的请求会被
        # fail-closed 拒绝或降级，两种结局都必须让前端先说清楚。
        'encryption_password_configured': bool(get_backup_encryption_password()),
        # 状态 payload 只供展示/接口消费，用 aware UTC ISO（不参与解析/保留期比较）
        'timestamp': datetime.now(UTC).isoformat(),
    }


def table_row_count(table_data: dict) -> int:
    """单表行数：优先 ``count``（int 且非负），缺失才数 ``rows`` 的长度。

    2026-11-19 评审：这个口径必须只有一份实现 —— 校验预览（端点
    `backup/validation._extract_backup_metadata`）与本函数此前各写一套，`count` 为
    ``None``/``0.0`` 时两边结果不同（一边回退数 rows，一边 sum(None) 抛 TypeError）。
    """
    count = table_data.get('count')
    if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
        return count
    rows = table_data.get('rows')
    return len(rows) if isinstance(rows, list) else 0


def validate_backup_file(content: bytes, filename: str) -> dict:  # log-context: internal helper 无请求上下文
    """验证备份文件，不执行恢复，仅返回摘要信息"""
    is_zip = filename.endswith('.zip') or content[:4] == b'PK\x03\x04'
    if is_zip:
        try:
            zf = zipfile.ZipFile(io.BytesIO(content))
        except zipfile.BadZipFile:
            raise BackupFileError('无效的 ZIP 文件') from None
        if 'manifest.json' not in zf.namelist():
            raise BackupFileError('ZIP 备份缺少 manifest.json')
        manifest = json.loads(zf.read('manifest.json'))
        names = zf.namelist()
        checksums_ok = True
        checksum_errors = []
        stored_checksums = manifest.get('checksums', {})
        for db_file in ['database/dump.sql.gz', 'database/dump.json']:
            if stored_checksums.get(db_file):
                actual = sha256_bytes(zf.read(db_file))  # REV-14
                if actual != stored_checksums[db_file]:
                    checksums_ok = False
                    checksum_errors.append(f'{db_file} 校验和不匹配')
        return {
            'format': 'zip', 'version': manifest.get('version'),
            'exported_at': manifest.get('exported_at'),
            'exported_by': manifest.get('exported_by'),
            'remark': manifest.get('remark', ''),
            'table_count': manifest.get('table_count'),
            'total_rows': manifest.get('total_rows'),
            'includes': manifest.get('includes', {}),
            'checksums_ok': checksums_ok, 'checksum_errors': checksum_errors,
            'zip_contents': {
                'has_database': 'database/dump.sql.gz' in names or 'database/dump.json' in names,
                'db_format': 'sql' if 'database/dump.sql.gz' in names else 'json' if 'database/dump.json' in names else 'none',
                'has_filestore': any(n.startswith('filestore/') for n in names),
                'has_config': any(n.startswith('config/') for n in names),
                'has_redis': 'redis/dump.rdb' in names,
                # P1-11（2026-11-17 审计，口径 A）：本仓不做 Redis 恢复，新包也不再打 RDB。
                # 文案按「包里到底有没有 RDB」分流 —— 老包 has_redis=True 时若仍说
                # 「不再包含 Redis 快照」，两句话会互相打脸（推送前评审）。
                'redis_restore': (
                    f'{REDIS_RESTORE_MESSAGE}；本包内仍带 redis/dump.rdb（老格式），已跳过'
                    if 'redis/dump.rdb' in names else REDIS_RESTORE_MESSAGE
                ),
                'has_meilisearch': any(n.startswith('meilisearch/') for n in names),
                'filestore_count': sum(1 for n in names if n.startswith('filestore/') and not n.endswith('/')),
                'config_files': [n for n in names if n.startswith('config/') and not n.endswith('/')],
            },
        }
    # JSON format
    try:
        backup_data = json.loads(content)
    except json.JSONDecodeError:
        raise BackupFileError('备份文件格式无效（非 ZIP 亦非有效 JSON）') from None
    if 'tables' not in backup_data:
        raise BackupFileError('JSON 备份文件缺少 tables 字段')
    from fastapi_app.shared_models import Base
    existing_tables = {str(t.name) for t in Base.metadata.sorted_tables}
    summary = {
        'format': 'json', 'version': backup_data.get('version'),
        'exported_at': backup_data.get('exported_at'),
        'exported_by': backup_data.get('exported_by'),
        'remark': backup_data.get('remark', ''),
        'table_count': len(backup_data['tables']),
        'total_rows': sum(
            table_row_count(t) for t in backup_data['tables'].values() if isinstance(t, dict)
        ),
        'checksums_ok': None, 'tables': [],
    }
    for table_name, table_data in backup_data['tables'].items():
        row_count = table_row_count(table_data)
        summary['tables'].append({
            'name': table_name, 'rows': row_count,
            'exists': table_name in existing_tables,
            'has_error': 'error' in table_data,
        })
    return summary


def _counts_as_restorable(entry: dict) -> bool:
    """该条目是否算「还有一份可还原的备份」。

    「最后一份」保护若只数文件个数，一个 0 字节或读不出的包就能把保护骗过去 ——
    管理员删掉唯一能用的那份，剩下的坏包并不能还原任何东西。
    """
    name = str(entry.get('filename') or '')
    if not name or entry.get('error'):
        return False
    if int(entry.get('size') or 0) <= 0:
        return False
    # 加密包的信息来自 .meta sidecar；没有 sidecar 的 .zip.enc 视为「不可还原」
    return not name.endswith('.zip.enc') or (BACKUP_DIR / (name + '.meta')).is_file()


def _list_restorable_backups() -> list[dict]:
    """扫描备份目录并只留可还原条目；扫描本身失败时 fail-closed。

    `list_backup_files` 逐个文件自吞 `BadZipFile`，但第三方压缩算法会抛
    `NotImplementedError`（不在它的 except 元组里）—— 那会让「删除备份」从成功变 500，
    或者更糟：在无法判定剩余份数时仍然往下删。这里一律转成拒绝删除。
    """
    try:
        return [f for f in list_backup_files() if _counts_as_restorable(f)]
    except (OSError, ValueError, RuntimeError, NotImplementedError) as e:
        raise BackupFileError(f'无法判定剩余备份数量，拒绝删除：{e}') from e


def delete_backup_file(filename: str, *, force: bool = False) -> str:  # log-context: internal helper 无请求上下文
    """删除服务器上的指定备份文件。

    P2-2（2026-10-17 审计）：清理链（`smart_cleanup` / `_apply_retention_policy`）都保底
    「至少留一份可还原备份」，而**手动删除**没有这道保底 —— 一条 DELETE 就能把灾备清成
    零，且与清理链口径相反（同一件事两条规则）。这里前置探测（删除后无法回滚，只能先问）：
    删掉本文件后若一份都不剩，则拒绝；确需清空必须显式 ``force=True``。
    """
    safe_name = Path(filename).name
    if safe_name != filename:
        raise BackupFileError('无效的文件名')
    filepath = BACKUP_DIR / safe_name
    if not filepath.exists():
        raise BackupFileError('备份文件不存在')
    if not force:
        # 只把「存在且看起来可用」的备份算作剩余：0 字节 / 读不出的包 / 没有 .meta 的加密包
        # 不能充当「还有一份」，否则删掉唯一可还原的那份之后才发现剩下的是坏包（评审 Medium）。
        remaining = [f for f in _list_restorable_backups() if f.get('filename') != safe_name]
        if not remaining:
            raise BackupFileError(
                '不允许删除最后一份备份：这是当前唯一可还原的全量备份。'
                '请先创建新备份后再删除'
            )
    try:
        filepath.unlink()
    except (OSError, ValueError) as e:
        raise BackupFileError(f'删除备份文件失败: {e}') from e
    # 同步清理伴随文件（.meta + .record）。2026-10-17 审计 P2-16：此前只删 .meta，
    # 单文件删除会留下 .record 永久残留；复用批量清理路径的同一实现。
    _delete_backup_sidecars(filepath)
    return safe_name


def cleanup_pre_restore_backups():  # log-context: internal helper 无请求上下文
    """清理旧的恢复前安全备份（保留最近 5 个）"""
    if not PRE_RESTORE_DIR.exists():
        return
    backups = sorted(
        # 兼容两种命名：明文 .zip 与加密 .zip.enc（create_pre_restore_backup 会跟随
        # 加密总开关，加密时用 .zip.enc 命名）
        [f for f in PRE_RESTORE_DIR.iterdir()
         if f.is_file() and f.name.startswith('pre_restore_')
         and (f.name.endswith('.zip') or f.name.endswith('.zip.enc'))],
        key=lambda f: f.name, reverse=True
    )
    for old_backup in backups[_MAX_PRE_RESTORE_BACKUPS:]:
        try:
            old_backup.unlink()
            logger.info(f'已清理旧安全备份: {old_backup.name}')
        except OSError as e:
            logger.warning(f'清理旧安全备份失败: {old_backup.name}: {e}')


def _backup_created_time(f: Path) -> datetime:  # log-context: internal helper 无请求上下文
    """获取备份文件的真实创建时间。

    优先读取伴随的 ``.meta`` 文件中的 ``created_at``（加密备份的 mtime 可能被刷新，
    导致按文件系统 mtime 判定保留期不准）；无 meta 时回退到文件系统 mtime。

    ``created_at`` 的来源是 manifest 的 ``exported_at``（见本模块 :83），两种备份口径不同：

      · **全量** —— ``orchestration/core.py`` 的 ``datetime.now()``，**本地 naive**；
      · **历史增量** —— 增量模块已删除，不再产出；历史增量包曾用 ``datetime.now(UTC)``。
        现行备份只有全量口径，下面的 UTC 偏差说明仅用于解释存量文件。

    本函数按 naive 本地时间解析，于是：

      · 全量包两侧同为本地时间，**无偏差**（旧注释称"全量也差 8 小时"不成立）；
      · 增量包把 UTC 墙面时刻当本地解析，本机 UTC+8 下算出的「年龄」**多算 8 小时**，
        即比真实时间**提前约 8 小时**删除 —— 方向是提前删，**不是**旧注释写的
        「更晚删（fail-safe）」。范围也有限（8 小时 vs 30 天窗口），但方向必须说对。
    要根治应统一时区：写入一律 UTC，读取也按 UTC 解析后再比。
    """
    meta_path = f.parent / (f.name + '.meta')
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding='utf-8'))
            created_at = meta.get('created_at')
            if created_at:
                return datetime.strptime(created_at, '%Y-%m-%d %H:%M:%S')
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            pass  # defensive: 异常静默处理,不影响主流程
    return datetime.fromtimestamp(f.stat().st_mtime)


def _delete_backup_sidecars(filepath: Path, errors: list[str] | None = None) -> list[str]:
    """删除备份文件的伴随文件（.meta 元数据与 .record 记录）。

    历史实现只删 .meta（且只在主文件删除成功后顺序执行），导致「删了 .enc 但
    .zip.enc.meta / .record 永久残留」。这里统一两个伴随后缀，且对每个后缀单独
    容错 —— 一个伴随文件删除失败不影响另一个，也不影响主文件已删除的事实。

    F-05（P1-residual）：删除失败不再只是 warning —— 以 ERROR 记日志，并在调用方
    传入 errors 聚合器时把失败项写进清理结果（cleanup_old_backups() 的 errors），
    使此前「伴随文件残留只留在日志里」的静默部分失败变成可观测结果。
    errors 缺省 None 时返回值语义与旧版完全一致（成功删除名列表），既有调用方
    不传聚合器即维持原行为。

    Args:
        filepath: 主备份文件路径；伴随文件名为 filepath.name + '.meta' / '.record'。
        errors: 可选失败聚合列表；传入时以
            '伴随文件清理失败 <伴随文件名>: <异常>' 追加失败项。

    Returns: 成功删除的伴随文件名列表
    """
    removed = []
    for suffix in ('.meta', '.record'):
        sidecar = filepath.parent / (filepath.name + suffix)
        try:
            if sidecar.exists():
                sidecar.unlink()
                removed.append(sidecar.name)
        except OSError as e:
            logger.error(f'清理备份伴随文件失败: {sidecar.name}: {e}')
            if errors is not None:
                errors.append(f'伴随文件清理失败 {sidecar.name}: {e}')
    return removed


async def sync_backup_records() -> dict:
    """启动时同步文件系统与数据库备份记录（双向）。

    - 补录：文件存在但 DB 无记录 → 根据 manifest/.meta 补写 BackupRecord
    - 清理孤立：DB 有记录但文件不存在 → 删除记录
    - 修正僵尸：status='running' 但文件已存在且进程已结束 → 更新为 'unknown'
      （文件存在不等于内容完整；S4 起不再把中断的备份洗成 success）

    幂等保证：多次运行结果一致（已存在的记录跳过，已删除的孤立不再出现，
    已修正的僵尸状态不再为 running）。

    Returns:
        dict: {'backfilled': N, 'orphaned': N, 'zombie_fixed': N, 'errors': [...],
               'unrecognized': [...]}
        ``unrecognized``（M-08/A-3）：文件在盘上但不在 ``list_backup_files()`` 结果里
        ——疑似命名白名单漏识别，其 DB 记录**已保留**（未按孤立清理）。
    """
    # 延迟导入避免循环依赖
    from sqlalchemy import delete as sa_delete
    from sqlalchemy import select

    from fastapi_app.core.database import get_async_db_context
    from fastapi_app.services.backup.verify.query_service import (
        _infer_trigger_type_from_filename,
        _infer_type_from_filename,
        _parse_exported_at,
        _parse_timestamp_from_filename,
    )
    from fastapi_app.shared_models.backup_record import BackupRecord

    result: dict = {'backfilled': 0, 'orphaned': 0, 'zombie_fixed': 0, 'errors': []}

    # 1. 扫描文件系统所有备份文件
    try:
        fs_files = list_backup_files()
    except Exception as e:  # defensive: 文件系统扫描失败不阻塞同步
        result['errors'].append(f'list_backup_files 失败: {e}')
        return result

    fs_filenames = {f['filename'] for f in fs_files if f.get('filename')}

    # 2. 自建数据库会话执行双向同步
    try:
        async with get_async_db_context() as db:
            # 查询所有 BackupRecord，构建 filename → record 映射
            try:
                rows = (await db.execute(select(BackupRecord))).scalars().all()
            except Exception as e:  # defensive: 启动同步容错，失败不得阻断应用启动
                logger.error('备份记录同步：查询 BackupRecord 失败: %s', e, exc_info=True)
                result['errors'].append(f'查询 BackupRecord 失败: {e}')
                return result

            record_by_filename: dict[str, object] = {}
            for r in rows:
                if r.filename:
                    record_by_filename[r.filename] = r

            # 2a. 补录：文件存在但 DB 无记录
            for fs_entry in fs_files:
                fname = fs_entry.get('filename')
                if not fname or fname in record_by_filename:
                    continue
                try:
                    # 推断备份类型：优先用 .meta 中的 type，其次文件名推断
                    record_type = fs_entry.get('type') or _infer_type_from_filename(fname)
                    trigger_type = _infer_trigger_type_from_filename(fname)
                    # 解析创建时间：优先 exported_at，其次文件名时间戳
                    created_at = _parse_exported_at(fs_entry.get('exported_at'))
                    if created_at is None:
                        created_at = _parse_timestamp_from_filename(fname)
                    # S4：不再无条件记 success。产物自述缺失表/覆盖度不足 → partial，
                    # 并把缺失表名写进 remark，避免「文件在就算成功」。
                    sync_status, sync_detail = evaluate_backup_completeness(fs_entry)
                    record = BackupRecord(
                        type=record_type,
                        trigger_type=trigger_type,
                        filename=fname,
                        size=fs_entry.get('size'),
                        table_count=fs_entry.get('table_count'),
                        total_rows=fs_entry.get('total_rows'),
                        operator=fs_entry.get('exported_by') or 'system_sync',
                        remark=compose_remark(fs_entry.get('remark', ''), sync_detail),
                        status=sync_status,
                        encrypted=fs_entry.get('encrypted', False),
                        created_at=created_at,
                    )
                    db.add(record)
                    await db.flush()
                    await db.commit()  # 每条补录成功后立即提交，避免后续失败回滚已成功记录
                    result['backfilled'] += 1
                except Exception as e:  # defensive: 单条失败不阻塞后续同步
                    logger.warning('备份记录同步：补录 %s 失败: %s', fname, e)
                    result['errors'].append(f'补录 {fname} 失败: {e}')
                    with contextlib.suppress(Exception):  # defensive: rollback 失败不阻塞后续同步
                        await db.rollback()

            # 2b. 清理孤立：DB 有记录但文件不存在
            for r in rows:
                if r.filename and r.filename not in fs_filenames:
                    # M-08（2026-12-05 审计）：删除前独立复核文件是否真不在盘上。
                    # `fs_filenames` 的唯一来源是 `list_backup_files()`，而它由
                    # `_is_backup_file` 的「前缀 + 后缀」白名单决定 —— 任何让白名单
                    # 拒掉真实备份的**格式变更**都会让这里把该备份的 DB 记录当孤儿
                    # 静默删掉（历史事故：毫秒后缀击穿解析 → 新全量被当孤儿连带删增量）。
                    # 加 `Path.exists()` 复核后，「白名单漏识别」与「文件真不存在」
                    # 被区分开：前者保留记录 + warning，后者照旧清理。
                    if (BACKUP_DIR / r.filename).exists():
                        logger.warning(
                            '备份记录同步：%s 不在 list_backup_files() 结果里但文件存在，'
                            '疑似命名白名单漏识别 —— 保留该记录（未按孤立清理）',
                            r.filename,
                        )
                        result.setdefault('unrecognized', []).append(r.filename)
                        continue
                    try:
                        await db.execute(sa_delete(BackupRecord).where(BackupRecord.id == r.id))
                        await db.commit()  # 每条删除成功后立即提交，避免后续失败回滚已成功记录
                        result['orphaned'] += 1
                    except Exception as e:  # defensive: 单条失败不阻塞后续同步
                        logger.warning('备份记录同步：清理孤立记录 %s 失败: %s', r.filename, e)
                        result['errors'].append(f'清理孤立记录 {r.filename} 失败: {e}')
                        with contextlib.suppress(Exception):  # defensive: rollback 失败不阻塞后续同步
                            await db.rollback()

            # 2c. 修正僵尸：status='running' 且对应文件存在 → 更新为 'unknown'
            #     文件存在只证明「进程写下过这个文件」，不证明内容完整（可能半截）。
            #     旧实现直接判 success，等于把「中断的备份」洗成「成功」，
            #     故改记 unknown 并在 remark 标注推断来源，待人工/校验流程确认。
            for r in rows:
                if r.status == 'running' and r.filename and r.filename in fs_filenames:
                    try:
                        r.status = STATUS_UNKNOWN
                        r.remark = compose_remark(
                            r.remark, '文件存在但内容完整性未经校验（启动同步推断）'
                        )
                        await db.flush()
                        await db.commit()  # 每条修正成功后立即提交，避免后续失败回滚已成功记录
                        result['zombie_fixed'] += 1
                    except Exception as e:  # defensive: 单条失败不阻塞后续同步
                        logger.warning('备份记录同步：修正僵尸记录 %s 失败: %s', r.filename, e)
                        result['errors'].append(f'修正僵尸记录 {r.filename} 失败: {e}')
                        with contextlib.suppress(Exception):  # defensive: rollback 失败不阻塞后续同步
                            await db.rollback()
    except Exception as e:  # defensive: 启动同步容错，失败不得阻断应用启动
        logger.error('备份记录同步：同步过程异常: %s', e, exc_info=True)
        result['errors'].append(f'同步过程异常: {e}')

    return result
