"""
采购中心 Pydantic 请求/响应模型
"""

from typing import Any

from pydantic import BaseModel, Field, field_validator

# ============================================================
# 产品/BOM 相关
# ============================================================

class ProductBomInfo(BaseModel):
    filling_count: int = 0
    fabric_count: int = 0
    accessory_count: int = 0
    packaging_count: int = 0


class ProductListItem(BaseModel):
    id: int
    name: str
    barcode: str | None = None
    has_bom: bool = False
    bom_info: ProductBomInfo | None = None
    current_stock: int = 0


class ProductListResponse(BaseModel):
    success: bool = True
    products: list[ProductListItem] = []
    total: int = 0
    pages: int = 0
    current_page: int = 1


class ProductBomResponse(BaseModel):
    success: bool = True
    product: dict | None = None
    materials: list[dict] = []


class ProductStatisticsResponse(BaseModel):
    success: bool = True
    statistics: dict | None = None


class SearchSuggestionItem(BaseModel):
    id: int
    name: str
    barcode: str | None = None
    has_bom: bool | None = None


class SearchSuggestionResponse(BaseModel):
    success: bool = True
    suggestions: list[SearchSuggestionItem] = []


# ------------------------------------------------------------
# BOM 保存（强类型 DTO，canonical 位置）
# 由 api/v1/endpoints/purchase_center/schemas.py re-export，保持既有导入路径可用。
# ------------------------------------------------------------

def _normalize_part_name(value):
    """产品部位：字符串 trim 后存；空串/纯空白归一为 NULL。"""
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


class _BomMaterialItem(BaseModel):
    """BOM 物料明细公共字段（产品部位为自由文本，非角色字典带值）。"""

    model_config = {'extra': 'allow'}
    part_name: str | None = Field(None, max_length=100, description='产品部位（自由文本）')

    @field_validator('part_name', mode='before')
    @classmethod
    def _trim_part_name(cls, value):
        return _normalize_part_name(value)


class FillingItem(_BomMaterialItem):
    """BOM 填充物明细（ProductMaterial）。允许额外字段以兼容前端扩展字段。"""
    id: int | None = None
    role_id: int | None = None
    role_key: str | None = None
    cotton_usage: float = 0
    supplier_id: int | None = None
    supplier_name: str = ''
    specification: str = ''
    unit: str = ''
    remark: str = ''


class FabricItem(_BomMaterialItem):
    """BOM 面料明细（ProductFabric）。允许额外字段以兼容前端扩展字段。"""
    id: int | None = None
    role_id: int | None = None
    role_key: str | None = None
    fabric_name: str = ''
    specification: str = ''
    unit: str = ''
    quantity: float = 0
    supplier_id: int | None = None
    supplier_name: str = ''
    remark: str = ''


class AccessoryItem(_BomMaterialItem):
    """BOM 辅料明细（ProductAccessory）。允许额外字段以兼容前端扩展字段。"""
    id: int | None = None
    role_id: int | None = None
    role_key: str | None = None
    accessory_name: str = ''
    specification: str = ''
    unit: str = ''
    quantity: float = 0
    supplier_id: int | None = None
    supplier_name: str = ''
    remark: str = ''


class PackagingItem(BaseModel):
    """BOM 包装明细（预留字段，允许额外字段）。"""
    model_config = {'extra': 'allow'}


class RoleItem(BaseModel):
    """BOM 角色明细（ProductRole，**产品私有**）。

    支持两种入参：``role_key``（新建角色，客户端临时键）/ ``id``（既有产品角色行）；
    仅带名称时后端按 ``lower(trim(name))`` 在本产品内同名复用。允许额外字段以兼容前端扩展字段。
    """
    model_config = {'extra': 'allow'}
    id: int | None = None
    role_key: str | None = None
    role_name: str = ''
    name: str | None = None
    # 隐藏款标记：每个 SKU 至多一个 True（前端右键指定，重复指定时后端保留最后一个）。
    # 三态：None = 客户端**未提交**该字段（旧客户端/脚本只发 {id, role_name}）→
    # 保留库中原标记；True/False = 显式指定/取消。
    # 不能用 bool 默认 False：Pydantic v2 的 model_dump() 会把默认值一并输出，
    # 端点序列化后每个角色都带 is_hidden=False，等于让「未提交」永远无法表达，
    # 旧客户端一保存 BOM 就会静默清掉已指定的隐藏款（OCR 评审 H1）。
    is_hidden: bool | None = None


class BomSaveRequest(BaseModel):
    """保存BOM请求（强类型版，canonical）。"""
    filling: FillingItem | None = None
    fabrics: list[FabricItem] = []
    accessories: list[AccessoryItem] = []
    packagings: list[PackagingItem] = []
    roles: list[RoleItem] = []
    fillings: list[FillingItem] = []
    default_bom_label: str | None = None


class MaterialCalcRow(BaseModel):
    """单条物料计算结果行（与扁平字段中的行同形，供 ``groups`` 复用）。"""
    name: str = ''
    material_name: str = ''
    material_code: str = ''
    specification: str = ''
    total_quantity: float = 0
    unit: str = ''
    supplier_name: str = ''


class MaterialCalcScopeGroup(BaseModel):
    """按「产品 × 作用域(角色)」分块的物料计算结果。

    ``role_id is None`` 表示产品级默认 BOM，**恒为首块**；``role_name`` 取本产品角色名，
    缺失退化为 ``角色#<id>``（REQ-P0-05）。
    """
    product_id: int
    product_name: str = ''
    role_id: int | None = None
    role_name: str = ''
    quantity: float = 0
    filling: list[MaterialCalcRow] = []
    fabric: list[MaterialCalcRow] = []
    accessory: list[MaterialCalcRow] = []
    packaging: list[MaterialCalcRow] = []


class MaterialCalculateResponse(BaseModel):
    success: bool = True
    # 扁平字段：全作用域合并口径，保留原值以兼容旧客户端（只追加不替换，§7#8）
    filling: list = []
    fabric: list = []
    accessory: list = []
    packaging: list = []
    # 追加：按「产品 × 作用域(角色)」分块（默认 BOM 恒首块，§7#2）
    groups: list[MaterialCalcScopeGroup] = []
    total_categories: dict | None = None
    message: str | None = None


# ============================================================
# 供应商相关
# ============================================================

class SupplierCreate(BaseModel):
    name: str
    contact_person: str | None = ''
    phone: str | None = ''
    address: str | None = ''
    remark: str | None = ''


class SupplierResponse(BaseModel):
    id: int
    name: str
    contact_person: str | None = None
    phone: str | None = None
    address: str | None = None


# ============================================================
# 客户相关
# ============================================================

class CustomerSyncRequest(BaseModel):
    customer_ids: list[int] | None = None
    force: bool = False


class CustomerBatchRequest(BaseModel):
    ids: list[int]


class CustomerStatisticsResponse(BaseModel):
    success: bool = True
    statistics: dict | None = None


# ============================================================
# 采购订单相关
# ============================================================

class PurchaseOrderCreate(BaseModel):
    materials: list[dict]
    customer_id: int | None = None
    customer_name: str | None = ''
    customer_code: str | None = ''
    remark: str | None = ''
    unprocessed_order_id: int | None = None


class PurchaseOrderUpdate(BaseModel):
    status: str | None = None
    remark: str | None = None
    supplier_name: str | None = None
    customer_name: str | None = None
    modify_reason: str | None = ''


class PurchaseOrderComplete(BaseModel):
    order_id: int


class PurchaseOrderBatchComplete(BaseModel):
    ids: list[int]


class PurchaseOrderListResponse(BaseModel):
    success: bool = True
    orders: list[dict] = []
    total: int = 0
    pages: int = 0
    current_page: int = 1


class PurchaseOrderDetailResponse(BaseModel):
    success: bool = True
    order: dict | None = None


class MissingBomProduct(BaseModel):
    product_id: int
    product_name: str


class PurchaseOrderActionResponse(BaseModel):
    success: bool = True
    message: str | None = None
    code: str | None = None
    orders: list[dict] | None = None
    order: dict | None = None
    # 当前 HTTP 调用真实新增数；任意幂等返回恒为 0
    created_count: int | None = None
    idempotent: bool | None = None
    missing_bom: list[MissingBomProduct] | None = None


class OneClickGenerateRequest(BaseModel):
    order_ids: list[int]


class CompletedOrdersExportRequest(BaseModel):
    order_no: str | None = ''
    customer_name: str | None = ''
    product_name: str | None = ''
    start_date: str | None = ''
    end_date: str | None = ''


class BatchPrintRequest(BaseModel):
    ids: list[int]


# ============================================================
# 工厂内部采购订单
# ============================================================

class FactorySummaryRequest(BaseModel):
    ids: list[int]


class FactorySummarySaveRequest(BaseModel):
    edits: list[dict]


class GenerateFactoryOrderRequest(BaseModel):
    ids: list[int]


class GenerateSupplierOrderRequest(BaseModel):
    supplier_id: int


# ============================================================
# 供应商汇总
# ============================================================

class SupplierSummaryItem(BaseModel):
    material_name: str
    specification: str | None = ""
    unit: str | None = ""
    quantity: float
    material_category: str | None = ""
    order_count: int


class SupplierSummary(BaseModel):
    supplier_name: str
    supplier_id: int | None = None
    items: list[SupplierSummaryItem]
    orders: list[str]
    order_count: int


class SupplierSummaryRequest(BaseModel):
    ids: list[int]
    format: str | None = "print"


class SupplierSummaryResponse(BaseModel):
    success: bool = True
    suppliers: list[SupplierSummary] | None = None
    supplier_count: int | None = None
    order_count: int | None = None
    html: str | None = None
    message: str | None = None


class SupplierSummaryExportRequest(BaseModel):
    ids: list[int]


class SupplierOrderSummaryRequest(BaseModel):
    ids: list[int]


class SupplierOrderSummaryResponse(BaseModel):
    success: bool = True
    materials: list[dict] | None = None
    order_count: int | None = None
    material_count: int | None = None
    message: str | None = None


# ============================================================
# 汇总打印
# ============================================================

class SummaryPrintRequest(BaseModel):
    ids: list[int]
    format: str | None = "print"


# ============================================================
# 修改历史
# ============================================================

class ModificationLogResponse(BaseModel):
    success: bool = True
    logs: list[dict] = []
    total: int = 0


# ============================================================
# 保存查询
# ============================================================

class SavedQueryCreate(BaseModel):
    name: str
    query_type: str | None = 'purchase_order'
    conditions: Any


class SavedQueryResponse(BaseModel):
    success: bool = True
    queries: list[dict] = []
    query: dict | None = None


# ============================================================
# 状态日志
# ============================================================

class StatusLogResponse(BaseModel):
    success: bool = True
    logs: list[dict] = []
    total: int = 0


# ============================================================
# 未处理订单
# ============================================================

class UnprocessedOrdersResponse(BaseModel):
    success: bool = True
    orders: list[dict] = []
    total: int = 0
    pages: int = 0
    current_page: int = 1
    latest_sync_time: str | None = None


# ============================================================
# 智能联想 & 快捷筛选
# ============================================================

class SuggestionResponse(BaseModel):
    success: bool = True
    suggestions: list[dict] = []


class QuickFilterResponse(BaseModel):
    success: bool = True
    quick_filters: dict[str, int] = {}


# ============================================================
# 通用操作响应
# ============================================================

class ActionResponse(BaseModel):
    success: bool = True
    message: str | None = None
    copied_count: int | None = None
    deleted_count: int | None = None

    model_config = {'extra': 'allow'}


class PurchaseOrderBatchCompleteResponse(BaseModel):
    """采购订单批量完成响应。

    与 `/order-batch/batch/complete` 的 ``BatchCompleteResponse`` 区分命名，
    避免 OpenAPI components 重名导致生成类型大范围重命名。
    """
    success: bool = True
    completed: int = 0
    failed_ids: list[int] = []
    errors: list[str] = []


class CacheClearResponse(BaseModel):
    success: bool = True
    message: str = ''


class CategoriesResponse(BaseModel):
    success: bool = True
    categories: dict = {}
