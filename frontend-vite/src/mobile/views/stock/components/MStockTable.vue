<template>
  <!-- 密集表格：一行 = PC 表格一行（客户 × 产品），列头给定列名、行内不重复标签 -->
  <div class="m-table">
    <div class="m-thead" role="row">
      <span class="c-prod c-head">产品</span>
      <span class="c-num c-head">订单</span>
      <span class="c-num c-head">备货</span>
      <span class="c-num c-head">总订单</span>
      <span class="c-num c-head c-strong">库存</span>
    </div>
    <div v-for="item in rows" :key="rowKey(item)" class="m-tr" role="row">
      <div class="c-prod">
        <span class="p-name">{{ item.product_name }}</span>
      </div>
      <span class="c-num">{{ fmtQty(item.order_quantity) }}</span>
      <span class="c-num">{{ fmtQty(item.stockin_quantity) }}</span>
      <span class="c-num c-strong">{{ fmtQty(item.total_stock) }}</span>
      <span class="c-num c-strong" :class="{ 'c-low': isZeroBalance(item) }">{{ fmtBalance(item.inventory_balance) }}</span>
    </div>
  </div>

  <!-- 分页：仅超过一页时出现 -->
  <div v-if="totalPages > 1" class="m-pager">
    <button type="button" class="m-pager-btn" :disabled="page <= 1" aria-label="上一页" @click="emit('go-page', page - 1)">‹</button>
    <span class="m-pager-text">第 {{ page }} / {{ totalPages }} 页</span>
    <button type="button" class="m-pager-btn" :disabled="page >= totalPages" aria-label="下一页" @click="emit('go-page', page + 1)">›</button>
  </div>
</template>

<script setup lang="ts">
import { formatQtyBlank as fmtQty } from '@/utils/formatQty'
import { formatNumber } from '@/utils/format'
import type { InventoryItem } from '@/types'

/**
 * 库存密集表格（移动形态）：业务口径与 PC InventoryTab 逐列对齐（CTE 一一对应）。
 * 数字格式：订单/备货/总订单 0 与空值留白（formatQtyBlank）；结余 0 与负数必须显示。
 */
defineProps<{
  rows: InventoryItem[]
  page: number
  totalPages: number
}>()

const emit = defineEmits<{ (e: 'go-page', p: number): void }>()

/** 行键与 PC 同款：product_id 才唯一，同名产品会撞键；CTE 按 (product_id, customer) 分组 */
function rowKey(item: InventoryItem): string {
  return `${item.customer}-${item.product_id}`
}

/** 结余：0 与负数都要显示（不是「空值」）；非数值留白 */
function fmtBalance(v: unknown): string {
  const n = Number(v)
  return Number.isFinite(n) ? formatNumber(n) : ''
}

function isZeroBalance(item: InventoryItem): boolean {
  return (item.inventory_balance ?? 0) <= 0
}
</script>

<style scoped>
/* 五列网格：产品列吃掉余量（名称完整换行不截断），四个数字列定宽右对齐 */
.m-table {
  background: #ffffff;
  border-radius: 14px;
  border: 0.5px solid rgba(0, 0, 0, 0.04);
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.03);
  /* 不可 overflow:hidden——它会把吸顶列头的 sticky 上下文吃掉（祖先有滚动盒时 sticky 只相对它定位） */
}
.m-thead,
.m-tr {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 48px 48px 56px 56px;
  gap: 6px;
  align-items: center;
  padding: 0 12px;
}
.m-thead {
  position: sticky;
  top: 0;
  z-index: 5;
  background: #f2f2f7;
  height: 34px;
  /* 容器不带 overflow:hidden，圆角由列头自己收（首行压在列头下方） */
  border-radius: 14px 14px 0 0;
}
.c-head {
  font-size: var(--m-font-label-xs, 11px);
  font-weight: 600;
  color: #86868b;
  white-space: nowrap;
}
.m-tr {
  border-top: 0.5px solid rgba(60, 60, 67, 0.18);
}
.c-prod {
  display: flex;
  flex-direction: column;
  justify-content: center;
  min-width: 0;
  padding: 8px 0;
}
.p-name {
  /* 完整显示：允许自然换行，不截断（2026-12-01 owner 反馈名称显示不完全） */
  font-size: var(--m-font-body-sm, 13px);
  font-weight: 600;
  color: #1d1d1f;
  line-height: 1.35;
  overflow-wrap: anywhere;
}
.c-num {
  font-size: var(--m-font-label-sm, 12px);
  font-weight: 500;
  color: #3a3a3c;
  text-align: right;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.c-num.c-strong {
  font-weight: 700;
  color: #1d1d1f;
}
/* 结余 0/负：红色提示（库存列 0 必须显示，但一眼可辨） */
.c-num.c-low { color: var(--m-accent-red, #ff3b30); }

/* ---------- 分页 ---------- */
.m-pager {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 14px;
  margin-top: 16px;
}
.m-pager-btn {
  width: 40px;
  height: 40px;
  display: flex;
  align-items: center;
  justify-content: center;
  border: none;
  border-radius: 12px;
  background: rgba(255, 255, 255, 0.9);
  color: var(--m-accent, #0071e3);
  font-size: 22px;
  line-height: 1;
  cursor: pointer;
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.06);
  -webkit-tap-highlight-color: transparent;
}
.m-pager-btn:active:not(:disabled) { transform: scale(0.92); }
.m-pager-btn:disabled { opacity: 0.35; cursor: default; }
.m-pager-btn:focus-visible { outline: 2px solid var(--m-accent, #0071e3); outline-offset: 2px; }
.m-pager-text {
  font-size: var(--m-font-body-sm, 13px);
  font-weight: 500;
  color: #86868b;
  font-variant-numeric: tabular-nums;
}
</style>
