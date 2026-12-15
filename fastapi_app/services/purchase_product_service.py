"""
采购中心 - 产品/BOM 管理服务

BOM 领域逻辑已聚合到 bom_service.py，此处保留向后兼容的 re-export
（purchase_bom_copy_service、purchase_center_service 等仍从此处导入）。
"""
# BOM 领域逻辑已聚合到 bom_service.py，此处重新导出以保持向后兼容
# （purchase_bom_copy_service、purchase_center_service 等仍从此处导入）
from fastapi_app.services.bom_service import get_bom as get_product_bom  # noqa: F401
from fastapi_app.services.bom_service import has_bom as product_has_bom  # noqa: F401
from fastapi_app.services.bom_service import save_bom as save_product_bom  # noqa: F401
