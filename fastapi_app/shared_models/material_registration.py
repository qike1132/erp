"""来料登记模型"""
from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import Date, DateTime, ForeignKey, Index, Integer, Numeric, String, Text, desc
from sqlalchemy.orm import Mapped, mapped_column, relationship

from fastapi_app.core.business_time import business_today, fmt_business
from fastapi_app.core.float_utils import round_qty
from fastapi_app.shared_models import Base

if TYPE_CHECKING:
    from fastapi_app.shared_models.purchase_order import PurchaseOrder


class MaterialRegistration(Base):
    """来料登记主表"""
    __tablename__ = 'material_registration'

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    purchase_order_id: Mapped[int] = mapped_column(Integer, ForeignKey('purchase_order.id'), nullable=False)
    purchase_order_no: Mapped[str] = mapped_column(String(30), nullable=False)
    supplier_id: Mapped[int | None] = mapped_column(Integer, ForeignKey('supplier.id'))
    supplier_name: Mapped[str | None] = mapped_column(String(100))
    registration_date: Mapped[date | None] = mapped_column(Date, nullable=False, default=business_today)
    remark: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default='pending')
    create_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    update_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC), onupdate=lambda: datetime.now(UTC))
    created_by: Mapped[int | None] = mapped_column(Integer, ForeignKey('user.id'))

    items: Mapped[list[MaterialRegistrationItem]] = relationship(
        "MaterialRegistrationItem", back_populates="registration",
        cascade="all, delete-orphan"
    )
    purchase_order: Mapped[PurchaseOrder] = relationship("PurchaseOrder", backref="registrations")

    __table_args__ = (
        Index('idx_material_reg_purchase_order', 'purchase_order_id'),
        Index('idx_material_reg_supplier', 'supplier_id'),
        Index('idx_material_reg_date', 'registration_date'),
        Index('idx_material_reg_status_date', 'status', 'registration_date'),
        Index('idx_material_registration_created_by', 'created_by'),
        Index('idx_material_reg_create_time', desc('create_time')),
        Index('idx_material_reg_supplier_name', 'supplier_name'),
        Index('idx_material_reg_order_no', 'purchase_order_no'),
    )

    def _calc_items_stats(self):
        """计算物料项汇总统计（内部方法，供 computed_status/progress/to_dict 复用）

        2026-12-04 审核 D4：聚合改用 Decimal。列类型是 Numeric(12,2)，SQLAlchemy
        返回 Decimal；此前 `sum(float(...))` 先降到二进制浮点再相加，1.1+2.2 这类
        组合会带表示噪声（注释里提到的 99.999999997 就是这么来的），只能靠
        float_compare 事后打补丁。Decimal 直接精确相加，比较也不再需要容差。
        float 只出现在出口（progress 百分比 / to_dict 的展示字段）。
        """
        items_list = list(self.items) if self.items else []
        total_ordered = sum((item.ordered_quantity or Decimal(0)) for item in items_list)
        total_received = sum((item.received_quantity or Decimal(0)) for item in items_list)
        all_complete = all(
            (item.received_quantity or Decimal(0)) >= (item.ordered_quantity or Decimal(0))
            for item in items_list if (item.ordered_quantity or Decimal(0)) > 0
        )
        return items_list, total_ordered, total_received, all_complete

    @property
    def computed_status(self) -> str:
        """计算状态 - 必须每个物料项 individually 完成才算 completed"""
        items_list, _total_ordered, total_received, all_complete = self._calc_items_stats()
        if not items_list:
            return 'pending'
        if all_complete:
            return 'completed'
        elif total_received > 0:
            return 'partial'
        return 'pending'

    @property
    def progress(self) -> float:
        """完成进度百分比，未全部完成时上限99.9%（Decimal 运算，出口转 float）"""
        _items_list, total_ordered, total_received, all_complete = self._calc_items_stats()
        if not total_ordered:
            return 0.0
        if all_complete:
            return 100.0
        # Decimal → float 只在此处（展示层）；百分比按 1 位小数四舍五入
        pct = total_received / total_ordered * Decimal(100)
        return min(round_qty(float(pct), precision_digits=1), 99.9)

    def update_status(self):
        """根据明细更新状态"""
        self.status = self.computed_status

    def to_dict(self):
        items_list, total_ordered, total_received, _ = self._calc_items_stats()
        return {
            'id': self.id,
            'purchase_order_id': self.purchase_order_id,
            'purchase_order_no': self.purchase_order_no,
            'supplier_id': self.supplier_id,
            'supplier_name': self.supplier_name,
            'registration_date': self.registration_date.strftime('%Y-%m-%d') if self.registration_date else '',
            'remark': self.remark or '',
            'status': self.computed_status,
            'progress': self.progress,
            'create_time': fmt_business(self.create_time, '%Y-%m-%d %H:%M:%S') if self.create_time else '',
            'update_time': fmt_business(self.update_time, '%Y-%m-%d %H:%M:%S') if self.update_time else '',
            'items': [item.to_dict() for item in items_list],
            'customer_name': self.purchase_order.customer_name if self.purchase_order else None,
            'product_name': self.purchase_order.product_name if self.purchase_order else None,
            'product_quantity': float(self.purchase_order.product_quantity) if self.purchase_order and self.purchase_order.product_quantity else None,
            'po_status': self.purchase_order.status if self.purchase_order else None,
            'po_create_time': fmt_business(self.purchase_order.create_time, '%Y-%m-%d %H:%M') if self.purchase_order and self.purchase_order.create_time else '',
            'item_count': len(items_list),
            # 展示层出口：Decimal 必须转 float，否则 msgspec/json 无法编码
            # （Decimal 不是 JSON 原生类型）。精度损失只发生在这一步，
            # 上游的累加/比较已全部在 Decimal 上完成（审核 D4）。
            'total_ordered': float(total_ordered),
            'total_received': float(total_received),
            'total_remaining': float(total_ordered - total_received),
        }


class MaterialRegistrationItem(Base):
    """来料登记明细"""
    __tablename__ = 'material_registration_item'

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    registration_id: Mapped[int] = mapped_column(Integer, ForeignKey('material_registration.id'), nullable=False)
    order_item_id: Mapped[int | None] = mapped_column(Integer, ForeignKey('purchase_order_item.id'))
    material_code: Mapped[str | None] = mapped_column(String(50))
    material_name: Mapped[str] = mapped_column(String(100), nullable=False)
    specification: Mapped[str | None] = mapped_column(String(100))
    unit: Mapped[str | None] = mapped_column(String(20))
    # 注解必须是 Decimal：列类型 Numeric(12,2) 由 SQLAlchemy 返回 Decimal，
    # 写成 float 会让调用方以为可以安全做 float 运算（2026-12-04 审核 D4：
    # 下游 material_registration.py:54-55 就因此写了 sum(float(...)) 聚合）。
    ordered_quantity: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=0)
    received_quantity: Mapped[Decimal] = mapped_column(Numeric(12, 2), default=0)
    material_category: Mapped[str | None] = mapped_column(String(20))
    supplier_name: Mapped[str | None] = mapped_column(String(100), comment='供应商名称(明细级)')
    remark: Mapped[str | None] = mapped_column(Text)
    create_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))

    registration: Mapped[MaterialRegistration] = relationship(
        "MaterialRegistration", back_populates="items"
    )

    __table_args__ = (
        Index('idx_material_reg_item_name', 'material_name'),
        Index('idx_material_reg_item_registration', 'registration_id'),
        Index('idx_material_reg_item_order_item', 'order_item_id'),
    )

    def to_dict(self):
        ordered = float(self.ordered_quantity or 0)
        received = float(self.received_quantity or 0)
        remaining = ordered - received
        item_progress = min(round_qty(received / ordered * 100, precision_digits=1), 99.9) if ordered > 0 and received < ordered else (100.0 if received >= ordered and ordered > 0 else 0)
        return {
            'id': self.id,
            'registration_id': self.registration_id,
            'order_item_id': self.order_item_id,
            'material_code': self.material_code or '',
            'material_name': self.material_name,
            'specification': self.specification or '',
            'unit': self.unit or '',
            'ordered_quantity': ordered,
            'received_quantity': received,
            'remaining_quantity': remaining,
            'progress': item_progress,
            'material_category': self.material_category or '',
            'supplier_name': self.supplier_name or '',
            'remark': self.remark or '',
            'create_time': fmt_business(self.create_time, '%Y-%m-%d %H:%M:%S') if self.create_time else '',
        }
