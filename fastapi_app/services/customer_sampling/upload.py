"""产品图片上传：内容校验（魔数/解码/大小）、存储保存、URL 批量解析与旧图清理。

对应需求规格：.codeartsdoer/specs/customer_sampling/spec.md
"""
from __future__ import annotations

import logging

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from fastapi_app.core.domain_events import schedule_post_commit_callback
from fastapi_app.core.exceptions import BusinessError, ConflictError, NotFoundError
from fastapi_app.shared_models import (
    CustomerSamplingProject,
    FileRecord,
)

logger = logging.getLogger(__name__)

from .common import CUSTOMER_SAMPLING_IMAGE_PREFIX, _get_user_name, _write_change_log

# 产品图片大小上限（与 storage_service 安全策略一致）
_IMAGE_MAX_SIZE = 10 * 1024 * 1024

# 允许的图片格式（PIL format 名称 → 声明 content-type 映射）
_IMAGE_FORMATS = {'JPEG', 'PNG', 'WEBP'}

# 解压炸弹防护阈值：受信用户上传，放行大尺寸扫描件（与 storage_service 数值一致）。
# PIL 该配置为进程级全局，模块加载时设置一次，避免每次校验改写全局状态
try:
    from PIL import Image as _PILImage
    _PILImage.MAX_IMAGE_PIXELS = 200_000_000
except ImportError:  # Pillow 可缺省（storage_service 同样容错）
    pass


def validate_project_image(content: bytes, content_type: str | None = None) -> None:
    """产品图片内容校验（魔数 + 解码 + 大小），在进入事务前快速失败。

    仅校验 Content-Type 可被伪造绕过（curl 自定义 header 即可上传任意内容，
    借 image/* content-type 被浏览器内联执行），因此必须用 PIL 实际解码验证：
    - Image.open 依据文件头魔数识别真实格式（JPEG/PNG/WebP）
    - verify() 完整性校验，拦截截断/损坏文件
    """
    from io import BytesIO

    if not content:
        raise BusinessError('图片内容为空')

    if content_type and content_type not in {'image/jpeg', 'image/png', 'image/webp'}:
        raise BusinessError('图片格式不支持，仅支持 JPEG/PNG/WebP')

    if len(content) > _IMAGE_MAX_SIZE:
        raise BusinessError('图片大小不能超过 10MB')

    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(BytesIO(content)) as im:
            fmt = (im.format or '').upper()
            if fmt not in _IMAGE_FORMATS:
                raise BusinessError('图片格式不支持，仅支持 JPEG/PNG/WebP')
            im.verify()
    except UnidentifiedImageError:
        raise BusinessError('文件内容不是有效的图片') from None
    except BusinessError:
        raise
    except Exception as e:  # broad-except: verify() 对损坏文件抛出的各类 PIL 异常统一转为业务错误
        raise BusinessError(f'图片校验失败: {e}') from e


async def _register_project_image_cleanup(db: AsyncSession, file_id: int | None) -> None:
    """注册产品图片清理（配合 db_transaction 的 post-commit 回调机制）

    - 引用检查：FileRecord 仍被其他打样项目引用时跳过（产品图片理论上单项目独占，
      防御同一 file_id 被多处引用的极端情况）
    - FileRecord 行在当前事务内删除（事务回滚时一并回滚）
    - 存储对象（原图 + 缩略图 + 模糊占位图）在 commit 成功后异步删除，
      避免事务持有期间执行网络 IO，也避免回滚后存储对象被误删
    """
    if file_id is None:
        return

    result = await db.execute(
        select(FileRecord.storage_key).where(FileRecord.id == file_id)
    )
    storage_key = result.scalar_one_or_none()
    if storage_key is None:
        return
    # 第二道防线（2026-12-02 审计 F-02）：只清理板房自己上传前缀的文件，
    # 即使历史数据/异常写入把别的模块 file_id 挂到了项目上，也不跨模块删除。
    if not storage_key.startswith(CUSTOMER_SAMPLING_IMAGE_PREFIX):
        logger.warning(
            '拒绝清理非板房前缀的 FileRecord: id=%s storage_key=%s',
            file_id, storage_key,
        )
        return

    refs = await db.execute(
        select(func.count()).select_from(CustomerSamplingProject).where(
            CustomerSamplingProject.product_image_file_id == file_id,
        )
    )
    if refs.scalar_one() > 0:
        return

    record = await db.get(FileRecord, file_id)
    if record is not None:
        await db.delete(record)
        await db.flush()

    async def _delete_storage_objects() -> None:
        from fastapi_app.services.storage_service import (
            get_blur_key,
            get_storage,
            get_thumbnail_key,
        )
        storage = get_storage()
        for key in (storage_key, get_thumbnail_key(storage_key), get_blur_key(storage_key)):
            try:
                await storage.delete(key)
            except Exception as e:  # broad-except: 清理失败仅记录，不影响主流程
                logger.warning('清理产品图片存储对象失败: key=%s, error=%s', key, e)

    # TODO(P3): 此处使用项目约定的 db.info['post_commit_callbacks'] 回调机制，
    # 在 core/exceptions.py 的 db_transaction commit 成功后统一执行。
    # 迁移到 SQLAlchemy event.listen(session, 'after_commit', ...) 需同步改造
    # purchase_plan_common.py 等所有调用方，且 AsyncSession 的 after_commit
    # 事件回调为同步执行，无法直接处理 async 回调，暂保留现有机制。
    # N-3（2026-11-21 审计）：内联挂载收编到 canonical（schedule_post_commit_callback）
    schedule_post_commit_callback(db, _delete_storage_objects)


async def upload_project_image(
    db: AsyncSession,
    project_id: int,
    *,
    content: bytes,
    original_filename: str,
    content_type: str | None = None,
    user_id: int | None = None,
    version: int | None = None,
) -> dict:
    """上传产品图片

    - 复用 storage_service.save_upload
    - 更新 project.product_image_file_id
    - 前置条件：content/type/大小已由 validate_project_image 校验通过
      （endpoint 在进入事务前调用，本函数不再重复校验）

    **乐观锁（与 projects.update_project 同口径）**：上传会改写图片字段，因此也要
    校验并递增 project.version。
    - 传了 version 且与库中不一致 → ConflictError(409)；
    - version 缺省（老客户端）跳过校验，但**仍然自增**：
      旧版表单打开时拿的是上传前的 version，上传后 version 变了，它再提交就是 409，
      而不是拿旧表单的图片字段静默覆盖新图并把新图登记为待删除。
    """
    from fastapi_app.services.storage_service import save_upload

    # 行锁 + 版本校验都在保存文件之前：过期的上传不该先把文件写进存储再回滚
    result = await db.execute(
        select(CustomerSamplingProject)
        .where(CustomerSamplingProject.id == project_id)
        .with_for_update()
    )
    project = result.scalar_one_or_none()
    if project is None:
        raise NotFoundError('打样项目不存在')

    if version is not None and project.version != version:
        raise ConflictError('该打样项目已被他人更新，请刷新后重试')

    # 复用 storage_service 保存文件（同步生成 400px WebP 缩略图供列表使用）
    upload_result = await save_upload(
        content=content,
        original_filename=original_filename,
        db=db,
        uploader_id=user_id,
        prefix=CUSTOMER_SAMPLING_IMAGE_PREFIX,
        generate_thumbnail=True,
    )

    # 更新项目的 product_image_file_id 并递增乐观锁版本
    old_image_file_id = project.product_image_file_id
    project.product_image_file_id = upload_result['id']
    project.version += 1
    await db.flush()

    # 旧图片不再被引用时清理（FileRecord 行事务内删除，存储对象 commit 后删除）
    if old_image_file_id is not None and old_image_file_id != upload_result['id']:
        await _register_project_image_cleanup(db, old_image_file_id)

    # 写审计日志
    operator_name = await _get_user_name(db, user_id)
    await _write_change_log(
        db, project_id, 'upload_image', user_id, operator_name,
    )

    logger.info(
        '上传产品图片: project_id=%s, file_id=%s, url=%s, version=%s',
        project_id, upload_result['id'], upload_result['url'], project.version,
    )
    return {
        'file_id': upload_result['id'],
        'url': upload_result['url'],
        'thumbnail_url': upload_result.get('thumbnail_url'),
        # 回传新版本号：前端局部回写，避免上传后的下一次编辑仍带旧 version 吃 409
        'version': project.version,
    }


# ==================== T06b: 角色 CRUD ====================



async def _batch_get_image_urls(db: AsyncSession, file_ids: list[int]) -> dict[int, dict]:
    """批量获取文件存储 URL（单次 IN 查询，替代逐个查询，消除列表页 N+1）

    Args:
        db: 数据库会话。
        file_ids: FileRecord ID 列表（可含重复，内部去重）。

    Returns:
        {file_id: {"url": ..., "thumbnail_url": ..., "blur_url": ...}} 映射；存储后端异常或单条失败时对应条目缺失。
        thumbnail_url / blur_url 通过 storage_key 派生固定后缀，前端加载失败时回退到 url（兼容历史无变体文件）。
    """
    if not file_ids:
        return {}
    from fastapi_app.services.storage_service import get_blur_key, get_storage, get_thumbnail_key
    result = await db.execute(
        select(FileRecord.id, FileRecord.storage_key).where(FileRecord.id.in_(set(file_ids)))
    )
    rows = result.all()
    if not rows:
        return {}
    try:
        storage = get_storage()
    except Exception as e:  # broad-except: 服务层容错，记录异常并返回安全默认值
        logger.warning('获取存储后端失败: %s', e)
        return {}
    url_map: dict[int, dict] = {}
    for fid, storage_key in rows:
        if not storage_key:
            continue
        try:
            url_map[fid] = {
                'url': storage.get_url(storage_key),
                'thumbnail_url': storage.get_url(get_thumbnail_key(storage_key)),
                'blur_url': storage.get_url(get_blur_key(storage_key)),
            }
        except Exception as e:  # broad-except: 服务层容错，记录异常并返回安全默认值
            logger.warning('获取产品图片 URL 失败: file_id=%s, error=%s', fid, e)
    return url_map



async def _get_product_image_urls(db: AsyncSession, file_id: int | None) -> dict | None:
    """通过 FileRecord.storage_key 拼接产品图片访问 URL（单条场景，复用批量实现）

    返回 {"url": ..., "thumbnail_url": ..., "blur_url": ...} 或 None
    """
    if file_id is None:
        return None
    url_map = await _batch_get_image_urls(db, [file_id])
    return url_map.get(file_id)
