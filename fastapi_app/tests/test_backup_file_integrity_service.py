"""备份文件完整性检查（service 层）回归测试。

2026-12-03 C7：把端点里的「遍历 + 读文件 + ZIP/JSON 校验 + 汇总」抽到
`services/backup/verify/file_integrity.py`。本文件锁定拆分前后的行为一致：
状态取值、计数口径、损坏/缺失分类都必须与端点原实现相同。
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest

from fastapi_app.services.backup.verify import file_integrity


def _zip_bytes(payload: bytes = b'{}') -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        zf.writestr('dump.json', payload)
    return buf.getvalue()


@pytest.fixture()
def backup_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(file_integrity.backup_service, 'BACKUP_DIR', tmp_path)
    return tmp_path


def test_valid_zip_and_json(backup_dir: Path) -> None:
    (backup_dir / 'a.zip').write_bytes(_zip_bytes())
    (backup_dir / 'b.json').write_bytes(json.dumps({'ok': True}).encode())
    result = file_integrity.check_backup_files(
        [{'filename': 'a.zip'}, {'filename': 'b.json'}]
    )
    assert result['valid_files'] == 2
    assert result['invalid_files'] == 0
    assert [d['status'] for d in result['details']] == ['valid', 'valid']


def test_missing_and_empty_files(backup_dir: Path) -> None:
    (backup_dir / 'empty.zip').write_bytes(b'')
    result = file_integrity.check_backup_files(
        [{'filename': 'gone.zip'}, {'filename': 'empty.zip'}]
    )
    assert result['missing_files'] == ['gone.zip']
    assert result['corrupted_files'] == ['empty.zip']
    assert result['invalid_files'] == 2


def test_corrupted_zip_is_reported(backup_dir: Path) -> None:
    (backup_dir / 'bad.zip').write_bytes(b'PK\x03\x04 not really a zip')
    result = file_integrity.check_backup_files([{'filename': 'bad.zip'}])
    assert result['corrupted_files'] == ['bad.zip']
    assert result['details'][0]['status'] == 'corrupted'


def test_invalid_json_is_reported(backup_dir: Path) -> None:
    (backup_dir / 'bad.json').write_bytes(b'{not json')
    result = file_integrity.check_backup_files([{'filename': 'bad.json'}])
    assert result['details'][0]['status'] == 'invalid'
    assert result['invalid_files'] == 1


def test_non_utf8_json_does_not_abort_batch(backup_dir: Path) -> None:
    """非 UTF-8 的 .json 必须记为 invalid，而不是让整个巡检抛异常。

    原端点外层 `except Exception` 会兜住 UnicodeDecodeError；拆分后若只捕
    JSONDecodeError，单个坏文件会让端点 500、整批检查中断。
    """
    (backup_dir / 'bad_encoding.json').write_bytes(b'\xff\xfe\x00')
    (backup_dir / 'ok.json').write_bytes(b'{"ok": true}')
    result = file_integrity.check_backup_files(
        [{'filename': 'bad_encoding.json'}, {'filename': 'ok.json'}]
    )
    assert result['details'][0]['status'] == 'invalid'
    assert result['details'][1]['status'] == 'valid'
    assert result['valid_files'] == 1
    assert result['invalid_files'] == 1


def test_unexpected_error_is_isolated(backup_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """单个文件的意外异常不得中断整批。"""
    (backup_dir / 'a.zip').write_bytes(_zip_bytes())
    (backup_dir / 'b.zip').write_bytes(_zip_bytes())
    original = file_integrity._validate_one
    calls = {'n': 0}

    def flaky(filename: str, filepath: Path) -> dict:
        calls['n'] += 1
        if calls['n'] == 1:
            raise RuntimeError('boom')
        return original(filename, filepath)

    monkeypatch.setattr(file_integrity, '_validate_one', flaky)
    result = file_integrity.check_backup_files([{'filename': 'a.zip'}, {'filename': 'b.zip'}])
    assert result['details'][0]['status'] == 'error'
    assert result['details'][1]['status'] == 'valid'


def test_legacy_enc_extension_is_unverified(backup_dir: Path) -> None:
    (backup_dir / 'legacy.enc').write_bytes(b'plain legacy envelope')
    result = file_integrity.check_backup_files([{'filename': 'legacy.enc'}])
    assert result['details'][0]['status'] == 'unverified'
    assert result['unverified_files'] == 1
    assert result['valid_files'] == 0


def test_oversized_file_is_skipped(backup_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(file_integrity, '_DEFAULT_MAX_BACKUP_FILE_SIZE', 4)
    (backup_dir / 'big.zip').write_bytes(b'0123456789')
    result = file_integrity.check_backup_files([{'filename': 'big.zip'}])
    assert result['details'][0]['status'] == 'skipped'
    assert result['valid_files'] == 0
    assert result['invalid_files'] == 0
