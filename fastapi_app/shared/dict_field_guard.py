"""服务层「裸 dict 入参」的字段守卫（B7，2026-12-04 审核）。

背景
----
若干端点在收到 Pydantic 模型后做了 `data.model_dump()`，再把它交给服务层，
服务层用 ``if 'x' in data: entity.x = data['x']`` 逐字段赋值。Pydantic 的校验
只覆盖**模型声明过的**字段；一旦某个服务层函数被别的入口复用（批量导入、
内部调用、新增端点忘了声明），脏值会原样落库：

- 字符串字段写进 ``String(100)`` 超长 → 运行期 500（而不是 400）；
- 数量字段传 ``'abc'`` / ``None`` / 负数 → 静默写入或 TypeError；
- ``int(data['quantity'])`` 会把 ``12.9`` 截成 12（截断而非报错）。

本模块只做**最小必要的类型与长度**校验，语义是「服务层不信调用方」，
不重复业务规则（业务规则在各自 service 里）。异常用 ``ValueError``：
端点的 ``db_transaction`` 已把它映射为 HTTP 400，与既有错误口径一致。
"""
from __future__ import annotations

from typing import Any

#: 与 shared_models 里最常见的 String(100) 列宽对齐；调用方可显式覆盖
DEFAULT_MAX_TEXT = 100


def optional_text(
    data: dict[str, Any],
    key: str,
    *,
    max_length: int = DEFAULT_MAX_TEXT,
    strip: bool = True,
    reject_blank: bool = False,
    field_label: str = '',
) -> str | None:
    """取一个可选文本字段。

    - 键不存在 → ``None``（调用方据此「不修改」）
    - 显式 ``None`` / 空串 → ``None``；**``reject_blank=True`` 时改为 ``ValueError``**
    - 非 ``str`` → ``ValueError``（400，而不是落库时的 500）
    - 超长 → ``ValueError``（提前拦，不等 DB 报 22001）

    M-23（2026-12-05 审计）：原 docstring 写「显式 None / 空串 → None（**清空语义，
    交给业务决定要不要写 NULL**）」，但调用方（``staging/_generic.py:210-216``）把
    ``None`` 一律当「**不修改**」—— 语义与实现不符，且 `customer` / `product_name`
    是 ``nullable=False`` 列、本就**不能**清空。用户把客户名删空后提交：
    旧行为写入 ``''``（DB 拒 NOT NULL → 500），新行为**静默不修改**（200，字段还是
    旧值）—— 后者更隐蔽（用户以为改成功了）。

    ``reject_blank=True`` 让「键存在但值为空」变成可行动的 400 报错，同时**保留**
    「键缺省 = 不修改」的语义（更新时本就不必传所有字段）。
    """
    if key not in data:
        return None
    raw = data[key]
    if raw is None or (isinstance(raw, str) and not (raw.strip() if strip else raw)):
        if reject_blank:
            raise ValueError(f'{field_label or key}不能为空')
        return None
    if not isinstance(raw, str):
        raise ValueError(f'字段 {key} 必须是文本，收到 {type(raw).__name__}')
    # C-3（OCR 评审，2026-12-06）：原先这里还有一段 `if not value: ...` ——
    # **永不执行**（上面的 :55 已拦下空串与纯空白，非 str 也已拦），是死代码。
    # 它还是同一语义的重复实现（两处 `raise ValueError(f'{field_label or key}不能为空')`），
    # 后续改文案/改判定只改一处会静默不一致。已删除。
    value = raw.strip() if strip else raw
    if len(value) > max_length:
        raise ValueError(f'字段 {key} 超长（{len(value)} > {max_length}）')
    return value


def required_text(
    data: dict[str, Any],
    key: str,
    *,
    max_length: int = DEFAULT_MAX_TEXT,
    field_label: str = '',
) -> str:
    """取一个必填文本字段（不存在/空/非文本/超长都抛 ValueError）。"""
    value = optional_text(data, key, max_length=max_length)
    if value is None:
        raise ValueError(f'{field_label or key}不能为空')
    return value


def optional_int(
    data: dict[str, Any],
    key: str,
    *,
    minimum: int | None = 1,
    maximum: int | None = None,
    reject_none: bool = False,
    field_label: str = '',
) -> int | None:
    """取一个可选整数。

    严格拒绝：``bool``（Python 里 ``True`` 是 int 子类）、浮点、字符串数字。
    宽松的 ``int(data[key])`` 会把 ``12.9`` 静默截成 12 —— 数量字段截断是数据事故，
    不是便利。

    ``reject_none``（C-4，OCR 评审 2026-12-06）：与 ``optional_text`` 的
    ``reject_blank`` 同构。键缺省仍返回 ``None``（不修改）；键**存在但值为 None**
    时默认也返回 ``None``（不修改），``reject_none=True`` 则抛 ``ValueError``。

    为什么需要：`_generic` 与 `extra_updates` 曾对**同一输入**给相反结论 ——
    `optional_int` 说「不修改」、`_order_extra_updates` 的守卫说「报错」。
    靠调用顺序侥幸正确；统一到一处即消除该分裂。
    """
    if key not in data:
        return None
    raw = data[key]
    if raw is None:
        if reject_none:
            raise ValueError(f'{field_label or key}不能为空')
        return None
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError(f'字段 {key} 必须是整数，收到 {type(raw).__name__}')
    if minimum is not None and raw < minimum:
        raise ValueError(f'字段 {key} 不得小于 {minimum}（收到 {raw}）')
    if maximum is not None and raw > maximum:
        raise ValueError(f'字段 {key} 不得大于 {maximum}（收到 {raw}）')
    return raw
