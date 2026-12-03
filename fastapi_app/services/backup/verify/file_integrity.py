"""备份文件完整性检查（纯函数，供端点层调用）。

2026-12-03 第二轮治理 C7：`api/v1/endpoints/backup/validation.py` 的
`validate_backup_integrity` 原本把「遍历备份目录 → 读文件 → ZIP/JSON 校验 →
汇总计数」全部写在端点里（188 行）。端点层只应做鉴权、缓存与响应组装；
文件 IO 与格式校验属于服务层职责，抽到本模块后：

- 端点不再 import zipfile / json / io 做校验；
- 校验逻辑可被单测直接覆盖（不需要构造 HTTP 请求）；
- 行为与拆分前逐字一致（状态取值、消息文案、计数口径均未改）。

注意：本模块**不做**缓存，缓存键与命中判定仍由端点层负责——那属于请求级
决策，不是文件校验的一部分。
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

from fastapi_app.services.backup import MAX_BACKUP_FILE_SIZE
from fastapi_app.services.backup import records as backup_service


def _is_encrypted_data(data: bytes) -> bool:
    """数据是否已加密（与端点层 `_deps._is_encrypted_data` 同一委托目标）。

    service 层不能反向 import api 层，故这里直接调用 core 的统一探测。
    """
    try:
        from fastapi_app.core.backup_encryption import is_encrypted_backup

        return is_encrypted_backup(data)
    except ImportError:
        return False

# 单文件深度验证上限由调用方注入（默认取包级常量，测试可 monkeypatch 本模块属性）。
_DEFAULT_MAX_BACKUP_FILE_SIZE = MAX_BACKUP_FILE_SIZE

STATUS_VALID = 'valid'
STATUS_INVALID = 'invalid'
STATUS_CORRUPTED = 'corrupted'
STATUS_MISSING = 'missing'
STATUS_ENCRYPTED = 'encrypted'
STATUS_UNVERIFIED = 'unverified'
STATUS_SKIPPED = 'skipped'
STATUS_ERROR = 'error'

# 计入「有效」与「未验证」的状态（口径与拆分前一致，勿改）。
VALID_STATUSES = frozenset({STATUS_VALID})
UNVERIFIED_STATUSES = frozenset({STATUS_ENCRYPTED, STATUS_UNVERIFIED})
INVALID_STATUSES = frozenset({STATUS_INVALID, STATUS_CORRUPTED, STATUS_MISSING, STATUS_ERROR})


def _validate_zip(content: bytes) -> tuple[bool, str]:
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as zip_file:
            broken = zip_file.testzip()
            if broken is not None:
                return False, f'ZIP文件损坏: {broken}'
    except zipfile.BadZipFile as exc:
        return False, f'ZIP文件格式错误: {exc!s}'
    return True, '验证通过'


def _validate_json(content: bytes) -> tuple[bool, str]:
    try:
        json.loads(content.decode('utf-8'))
    except json.JSONDecodeError as exc:
        return False, f'JSON格式错误: {exc!s}'
    except UnicodeDecodeError as exc:
        # 原端点外层 `except Exception` 会把非 UTF-8 的 .json 记为 corrupted 并继续
        # 整批；拆分后必须保持同一语义，否则单个坏文件会让整个巡检端点 500。
        return False, f'JSON编码错误: {exc!s}'
    return True, '验证通过'


def _validate_one(filename: str, filepath: Path) -> dict:
    """校验单个备份文件，返回 detail 条目（不抛异常）。"""
    if not filepath.exists():
        return {'filename': filename, 'status': STATUS_MISSING, 'message': '文件不存在'}

    try:
        file_size = filepath.stat().st_size
    except OSError as exc:  # defensive: stat 失败按「检查错误」记录，不中断整批
        return {
            'filename': filename,
            'status': STATUS_ERROR,
            'message': f'检查过程中发生错误: {exc!s}',
            'error': str(exc),
        }

    if file_size == 0:
        return {
            'filename': filename,
            'status': STATUS_CORRUPTED,
            'message': '文件大小为0',
            'size': file_size,
        }

    if file_size > _DEFAULT_MAX_BACKUP_FILE_SIZE:
        return {
            'filename': filepath.name,
            'status': STATUS_SKIPPED,
            'message': (
                f'文件超过单文件上限（{_DEFAULT_MAX_BACKUP_FILE_SIZE // (1024 * 1024)}MB），跳过深度验证'
            ),
        }

    try:
        content = filepath.read_bytes()
    except OSError as exc:  # defensive: 读取失败按损坏记录
        return {
            'filename': filename,
            'status': STATUS_CORRUPTED,
            'message': f'读取失败: {exc!s}',
            'size': file_size,
            'error': str(exc),
        }

    encrypted = _is_encrypted_data(content)
    if encrypted:
        return {
            'filename': filename,
            'status': STATUS_ENCRYPTED,
            'message': '文件已加密，跳过深度验证',
            'size': file_size,
            'encrypted': True,
        }

    if filename.endswith('.zip'):
        valid, message = _validate_zip(content)
        status = STATUS_VALID if valid else STATUS_CORRUPTED
    elif filename.endswith('.json'):
        valid, message = _validate_json(content)
        status = STATUS_VALID if valid else STATUS_INVALID
    elif filename.endswith('.enc'):
        # legacy 裸信封：内容头探测不出加密，不能按「验证通过」放行。
        valid, message, status = False, '加密格式未识别（legacy 裸信封？），未验证，需人工确认', STATUS_UNVERIFIED
    else:
        valid, message, status = True, '验证通过', STATUS_VALID

    return {
        'filename': filename,
        'status': status,
        'message': message,
        'size': file_size,
        'encrypted': encrypted,
        'valid': valid,
    }


def check_backup_files(backup_files: list[dict]) -> dict:
    """对 `list_backup_files()` 的结果做完整性检查并汇总。

    返回 `{details, corrupted_files, missing_files, valid_files, invalid_files,
    unverified_files}`；缓存与响应组装由调用方负责。
    """
    details: list[dict] = []
    corrupted_files: list[str] = []
    missing_files: list[str] = []

    for file_info in backup_files:
        filename = file_info.get('filename', '')
        try:
            detail = _validate_one(filename, backup_service.BACKUP_DIR / filename)
        except Exception as exc:  # defensive: 单个文件的意外异常不得中断整批巡检
            detail = {
                'filename': filename,
                'status': STATUS_ERROR,
                'message': f'检查过程中发生错误: {exc!s}',
                'error': str(exc),
            }
        if detail['status'] == STATUS_MISSING:
            missing_files.append(filename)
        elif detail['status'] == STATUS_CORRUPTED:
            corrupted_files.append(filename)
        details.append(detail)

    return {
        'details': details,
        'corrupted_files': corrupted_files,
        'missing_files': missing_files,
        'valid_files': sum(1 for d in details if d.get('status') in VALID_STATUSES),
        'invalid_files': sum(1 for d in details if d.get('status') in INVALID_STATUSES),
        'unverified_files': sum(1 for d in details if d.get('status') in UNVERIFIED_STATUSES),
    }
