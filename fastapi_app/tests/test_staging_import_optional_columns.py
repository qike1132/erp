"""H-02（2026-12-15 审计）：暂存区 Excel 导入不得丢弃模板的非必填列。

`_generic_import_staging_from_excel` 原先只把 `required_fields` 列写进
`field_values`，而各实体 builder 还会读非必填列（订单：抵扣备货/备注；
备货：时间/备注；出货：客户名称/时间/备注）→ 这些列被静默丢弃：
- 订单导入后 `deduct_stock=False`、`note=''`；
- 备货导入时间全变导入时刻、备注为空；
- 出货导入 `customer` 恒空 → 确认时一律报「必须选择客户」。

本测试不依赖真实 Excel 与数据库：Excel 解析 / 产品映射被替身替换，
db 为只记录 add/flush 的 AsyncMock。
"""
from unittest.mock import AsyncMock, MagicMock

from fastapi_app.services.staging import _generic as staging_generic
from fastapi_app.services.staging import order as staging_order
from fastapi_app.services.staging import stockin as staging_stockin
from fastapi_app.services.staging import stockout as staging_stockout

SESSION_ID = "janitor-optional-columns"
XLSX_MAGIC = b"PK\x03\x04stub"


def _fake_db():
    db = AsyncMock()
    db.flush = AsyncMock()
    db.add = MagicMock()
    result = MagicMock()
    result.scalars.return_value.all.return_value = []
    db.execute = AsyncMock(return_value=result)
    return db


def _patch_excel(monkeypatch, rows, sheet):
    monkeypatch.setattr(
        staging_generic, "read_excel_sheets_async", AsyncMock(return_value=(True, [sheet], "")),
    )
    monkeypatch.setattr(
        staging_generic, "parse_excel_file_async", AsyncMock(return_value=(True, rows, "")),
    )
    monkeypatch.setattr(staging_generic, "_build_product_map", AsyncMock(return_value={}))


async def _noop_clear(_db, _session_id):
    return 0


class TestOrderImportOptionalColumns:
    async def test_deduct_flag_and_note_survive_import(self, monkeypatch):
        rows = [{
            "客户名称": "客户甲", "产品名称": "产品A", "订单数量": 5,
            "抵扣备货": "是", "备注": "加急",
        }]
        _patch_excel(monkeypatch, rows, "订单管理")
        monkeypatch.setattr(
            staging_order, "clear_staging_orders_by_session", AsyncMock(return_value=0),
        )
        db = _fake_db()

        imported, _msg, errors = await staging_order.import_staging_orders_from_excel(
            db, XLSX_MAGIC, SESSION_ID,
        )

        assert errors == []
        assert imported == 1
        entity = db.add.call_args[0][0]
        assert entity.deduct_stock is True
        assert entity.deduct_quantity == 5
        assert entity.note == "加急"

    async def test_missing_required_field_still_rejected(self, monkeypatch):
        rows = [{"产品名称": "产品A", "订单数量": 5, "备注": "无客户"}]
        _patch_excel(monkeypatch, rows, "订单管理")
        monkeypatch.setattr(
            staging_order, "clear_staging_orders_by_session", AsyncMock(return_value=0),
        )
        db = _fake_db()

        imported, _msg, errors = await staging_order.import_staging_orders_from_excel(
            db, XLSX_MAGIC, SESSION_ID,
        )

        assert imported == 0
        assert any("缺少必填字段" in e for e in errors)
        db.add.assert_not_called()


class TestStockinImportOptionalColumns:
    async def test_date_and_note_survive_import(self, monkeypatch):
        rows = [{
            "客户名称": "客户甲", "产品名称": "产品A", "备货数量": 3,
            "时间": "2026-01-05", "备注": "备货备注",
        }]
        _patch_excel(monkeypatch, rows, "备货管理")
        monkeypatch.setattr(
            staging_stockin, "clear_staging_stockins_by_session", AsyncMock(return_value=0),
        )
        db = _fake_db()

        imported, _msg, errors = await staging_stockin.import_staging_stockins_from_excel(
            db, XLSX_MAGIC, SESSION_ID,
        )

        assert errors == []
        assert imported == 1
        entity = db.add.call_args[0][0]
        assert entity.stockin_date.date().isoformat() == "2026-01-05"
        assert entity.note == "备货备注"


class TestStockoutImportOptionalColumns:
    async def test_customer_and_note_survive_import(self, monkeypatch):
        rows = [{
            "客户名称": "客户甲", "国家": "", "产品名称": "产品A", "出货数量": 2,
            "备注": "出货备注",
        }]
        _patch_excel(monkeypatch, rows, "出货管理")
        monkeypatch.setattr(
            staging_stockout, "clear_staging_stockouts_by_session", AsyncMock(return_value=0),
        )
        db = _fake_db()

        imported, _msg, errors = await staging_stockout.import_staging_stockouts_from_excel(
            db, XLSX_MAGIC, SESSION_ID,
        )

        assert errors == []
        assert imported == 1
        entity = db.add.call_args[0][0]
        assert entity.customer == "客户甲"
        assert entity.note == "出货备注"

    async def test_empty_or_missing_customer_is_empty_string_not_none(self, monkeypatch):
        """H-02 复审：customer 非必填，空单元格 / 缺列不得被写成字符串 'None'。"""
        rows = [
            {"客户名称": None, "国家": "", "产品名称": "产品A", "出货数量": 2},
            {"产品名称": "产品B", "出货数量": 1},
        ]
        _patch_excel(monkeypatch, rows, "出货管理")
        monkeypatch.setattr(
            staging_stockout, "clear_staging_stockouts_by_session", AsyncMock(return_value=0),
        )
        db = _fake_db()

        imported, _msg, errors = await staging_stockout.import_staging_stockouts_from_excel(
            db, XLSX_MAGIC, SESSION_ID,
        )

        assert errors == []
        assert imported == 2
        entities = [call.args[0] for call in db.add.call_args_list]
        assert [entity.customer for entity in entities] == ["", ""]


class TestGenericFieldValues:
    async def test_all_mapped_columns_are_passed_to_builder(self, monkeypatch):
        """通用层：column_names 声明的全部列都必须进入 field_values（不只看 required）。"""
        rows = [{"客户名称": "客户甲", "产品名称": "产品A", "订单数量": 5,
                 "抵扣备货": "是", "备注": "加急"}]
        _patch_excel(monkeypatch, rows, "订单管理")
        captured: dict = {}

        def _builder(fields, *_args):
            captured.update(fields)
            return object()

        db = _fake_db()
        await staging_generic._generic_import_staging_from_excel(
            db, XLSX_MAGIC, SESSION_ID,
            staging_model=staging_order.StagingOrder,
            clear_func=_noop_clear,
            sheet_keyword="订单管理",
            entity_label="订单",
            build_entity=_builder,
            column_names={
                "customer": "客户名称", "product_name": "产品名称", "quantity": "订单数量",
                "deduct_stock": "抵扣备货", "note": "备注",
            },
            required_fields=["customer", "product_name", "quantity"],
        )

        assert captured["deduct_stock"] == "是"
        assert captured["note"] == "加急"
