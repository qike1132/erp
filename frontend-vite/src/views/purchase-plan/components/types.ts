export interface Plan {
  detail_id: number;
  plan_id: number;
  customer_name: string;
  product_name: string;
  barcode: string;
  quantity: number;
  produced_qty: number;
  remaining_qty: number;
  plan_date: string;
  /** 产品所属工厂（东莞/湖北/未标注） */
  factory?: string;
}

/** 某工厂在某日的聚合（后端 rows[].factories 的值） */
export interface FactoryDayAgg {
  /** 该厂当日计划量 */
  qty: number;
  /** 该厂当日已生产量 */
  produced: number;
  /** 该厂当日完成率（0-100） */
  pct: number;
  /** 该厂当日客户数（去重） */
  custN: number;
  /** 该厂当日产品数（去重） */
  prodN: number;
  /** 该厂当日明细行数（与日级 planCount 同口径） */
  rowN: number;
  /** 该厂当日已完成行数（与日级 _producedCount 同口径） */
  completedN: number;
  /** 该厂当日未完成行数（与日级 _pendingCount 同口径） */
  pendingN: number;
  /** 该厂当日客户名列表（供筛选后重算导出/风险清单展示） */
  custNames: string[];
}

/** 客户级按工厂拆分（后端 customers[].factories 的值） */
export interface FactoryCustAgg {
  plan_qty: number;
  inventory_qty: number;
  produced_qty: number;
  remaining_qty: number;
  warning_count: number;
}

export interface Row {
  date: string;
  _dayNum: number;
  _weekday: string;
  customerCount: number;
  planCount: number;
  totalQty: number;
  _isPeak: boolean;
  _producedCount: number;
  _pendingCount: number;
  _producedPct: number;
  customerNames: string[];
  plans?: Plan[];
  _byCustomer?: Record<string, Plan[]>;
  _fullDate: string;
  /** 按工厂拆分的当日聚合，键为工厂名（东莞/湖北/未标注） */
  factories?: Record<string, FactoryDayAgg>;
}

export interface CustSumItem {
  customer_id: number;
  customer_name: string;
  plan_qty: number;
  inventory_qty: number;
  produced_qty: number;
  remaining_qty: number;
  warning_count: number;
  /** 该客户按工厂拆分，键为工厂名 */
  factories?: Record<string, FactoryCustAgg>;
}

export interface SkuRow {
  barcode: string;
  product_name: string;
  plan_qty: number;
  produced_qty: number;
  remain_qty: number;
  customer_name: string;
  /** 产品所属工厂（东莞/湖北/未标注） */
  factory?: string;
  _pct: number;
  _odd: boolean;
}

export interface SkuDateItem {
  /**
   * 明细行 ID（purchase_plan_details.id）—— 行内编辑/删除的唯一标识。
   * 可选：后端未下发或历史数据缺失时，前端不给编辑/删除入口（点不动的按钮比没有更糟）。
   */
  detail_id?: number;
  date: string;
  day: number;
  weekday: string;
  qty: number;
  customer: string;
  status: string;
  /** 产品所属工厂 */
  factory?: string;
  /** 生产量（DailyProductionRecord 口径）—— 既有「已出清」标签用 */
  produced_qty?: number;
  /** 出货量（StockOut 口径）—— 状态守卫判据，按钮置灰看这个而非 status */
  shipped_qty?: number;
  /** 该明细行的备注（编辑弹窗预填 / 保存时原样回传，避免清空溯源备注） */
  remark?: string;
}

/** 当日明细里的单个客户分组：客户名 + 当日该客户合计 + 其下全部产品（不截断） */
export interface PlanDayCustomerGroup {
  customer: string;
  /** 该客户当日计划总量 */
  qty: number;
  /**
   * status 取值与后端 getShipmentStatus 一致：completed / partial / pending
   * 注意：status 是**生产量**口径；能否编辑/删除看 shipped_qty（**出货量**口径）。
   */
  products: {
    product: string;
    qty: number;
    status: string;
    factory?: string;
    /** 明细行 ID —— 编辑/删除凭它定位唯一一行 */
    detail_id?: number;
    /** 该明细行的计划日期（编辑弹窗预填用） */
    plan_date?: string;
    /** 所属客户名（编辑/删除弹窗标题展示用；分组已有，这里冗余便于行级取用） */
    customer?: string;
    produced_qty?: number;
    shipped_qty?: number;
    /** 该明细行的备注（编辑弹窗打开时预填，保存时不改则原样回传） */
    remark?: string;
  }[];
}

/** 风险条目：某日延期或临期（≤3 天）且尚未出完 */
export interface RiskItem {
  date: string;
  qty: number;
  cust: string;
  kind: 'overdue' | 'due';
  lbl: string;
}

/** 月历格子的当日元信息：客户数量分布（按数量降序）+ 当日去重 SKU 数 */
export interface DayCellMeta {
  custs: { name: string; qty: number }[];
  skuN: number;
}
