<template>
  <div class="sp-detail">
    <div class="sp-detail-head">
      <div class="sp-detail-title">{{ title }}</div>
      <div class="sp-detail-meta">
        <span>合计 <b class="num">{{ fmt(totalQty) }}</b> 件</span>
        <i aria-hidden="true" />
        <span><b>{{ customerCount }}</b> 家客户</span>
        <i aria-hidden="true" />
        <span><b>{{ productCount }}</b> 个产品</span>
      </div>
    </div>

    <div class="sp-detail-groups">
      <div v-for="g in groups" :key="g.customer" class="sp-group">
        <div class="sp-group-head">
          <i class="sp-group-dot" :style="{ background: custColor(g.customer) }" aria-hidden="true" />
          <span class="sp-group-name" :title="g.customer">{{ g.customer }}</span>
          <span class="sp-group-qty num">{{ fmt(g.qty) }}</span>
        </div>
        <!-- 客户当日占比条：与月历格子的占比条同一套配色 -->
        <div class="sp-group-bar" aria-hidden="true">
          <i :style="{ width: barPct(g) + '%', background: custColor(g.customer) }" />
        </div>
        <ul class="sp-prod-list">
          <li
            v-for="p in g.products"
            :key="p.detail_id ?? p.product"
            class="sp-prod-row"
            :class="{ 'sp-row-locked': isLocked(p) }"
          >
            <span class="sp-prod-name" :title="p.product">{{ p.product }}</span>
            <!-- 降级时不能说「已出清」：该行可能根本没出货，只是判据查不到 -->
            <span v-if="isLocked(p)" class="sp-lock-tag" :title="lockTip(p)">{{
              shippedDegraded ? '暂不可操作' : '已出清·只读'
            }}</span>
            <span class="sp-prod-dots" aria-hidden="true" />
            <span class="sp-prod-qty num">{{ fmt(p.qty) }}</span>
            <span class="sp-prod-st" :class="statusOf(p.status).cls">{{ statusOf(p.status).lbl }}</span>
            <!-- 操作列：缺 detail_id 的老数据不给入口（点不动的按钮比没有更糟） -->
            <span v-if="showActions(p)" class="sp-row-acts">
              <button
                type="button"
                class="sp-row-act"
                :disabled="isLocked(p)"
                :title="isLocked(p) ? lockTip(p) : '编辑日期与数量'"
                @click="emit('edit', p)"
              >编辑</button>
              <button
                type="button"
                class="sp-row-act sp-row-act-danger"
                :disabled="isLocked(p)"
                :title="isLocked(p) ? lockTip(p) : '删除这条计划'"
                @click="emit('delete', p)"
              >删除</button>
            </span>
          </li>
        </ul>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
// 右栏的当日明细 —— 客户分组（色点 + 当日占比条）+ 全部产品，不截断，超出滚动。
// 条目按产品行展示的是「该客户该产品当日」的出货状态，与后端 getShipmentStatus 同口径。
import type { PlanDayCustomerGroup } from './types'
import { formatNumber as fmt } from '@/utils/format' // L-15（2026-11-21 审计）：删除 8 处各自为政的本地 fmt，统一千分位口径

const props = defineProps<{
  title: string
  groups: PlanDayCustomerGroup[]
  totalQty: number
  customerCount: number
  productCount: number
  /** 客户 → 展示色（父级按月度计划量排序分配，与月历格子占比条同源） */
  custColors?: Record<string, string>
  /** 是否有 production_plan_manage 权限；无权限时操作列整列不渲染 */
  canManage?: boolean
  /** 出货量查询降级：判据不可信，全部操作禁用（不能把「查询挂了」当成「没出货」） */
  shippedDegraded?: boolean
}>()

const emit = defineEmits<{
  edit: [row: PlanDayCustomerGroup['products'][number]]
  delete: [row: PlanDayCustomerGroup['products'][number]]
}>()

type ProductRow = PlanDayCustomerGroup['products'][number]

// 出货口径（getShipmentStatus 比对的是出货量，2026-11-28 方案B 落地时由「已生产」更正）
const PENDING = { cls: 'st-wait', lbl: '未出' }

const STATUS: Record<string, { cls: string; lbl: string }> = {
  completed: { cls: 'st-ok', lbl: '已出清' },
  partial: { cls: 'st-part', lbl: '部分出' },
  pending: PENDING,
}

function statusOf(s: string): { cls: string; lbl: string } {
  return STATUS[s] ?? PENDING
}

/** 该行是否已出清（不可改删）。判据是**出货量**，不是 status（那是生产量口径）。 */
function isLocked(p: ProductRow): boolean {
  if (props.shippedDegraded) return true
  return (p.shipped_qty ?? 0) >= p.qty
}

function lockTip(p: ProductRow): string {
  if (props.shippedDegraded) return '出货数据获取失败，暂不可操作，请稍后重试'
  return `该行已出货 ${p.shipped_qty ?? 0} 件，已出清，不能修改或删除`
}

/** 有权限且有 detail_id 才给入口 */
function showActions(p: ProductRow): boolean {
  return !!props.canManage && typeof p.detail_id === 'number'
}

function custColor(name: string): string {
  return props.custColors?.[name] ?? 'var(--color-slate-400, #94a3b8)'
}

function barPct(g: PlanDayCustomerGroup): number {
  return props.totalQty > 0 ? Math.max(3, Math.round(g.qty / props.totalQty * 100)) : 0
}

</script>

<style scoped lang="scss">
.sp-detail {
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.sp-detail-head {
  padding: 12px 16px;
  border-bottom: 1px solid var(--color-border-light, #e2e8f0);
}

.sp-detail-title {
  font-size: var(--fs-body-sm);
  font-weight: 800;
  color: var(--color-heading);
}

.sp-detail-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 4px;
  font-size: var(--fs-caption);
  color: var(--color-text-muted, #8c96ad);
}

.sp-detail-meta i {
  width: 3px;
  height: 3px;
  border-radius: 50%;
  background: currentColor;
  opacity: 0.5;
}

.sp-detail-meta b {
  font-weight: 800;
  color: var(--color-text-secondary, #5a6b8c);
}

.sp-detail-groups {
  max-height: 520px;
  overflow-y: auto;
}

.sp-group {
  padding: 10px 16px 12px;
  border-bottom: 1px solid var(--color-border-light, #e2e8f0);
}

.sp-group:last-child {
  border-bottom: none;
}

.sp-group-head {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin-bottom: 6px;
}

.sp-group-dot {
  align-self: center;
  width: 9px;
  height: 9px;
  border-radius: 50%;
  flex-shrink: 0;
}

.sp-group-name {
  flex: 1;
  min-width: 0;
  font-size: var(--fs-caption);
  font-weight: 800;
  color: var(--color-primary-700);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.sp-group-qty {
  flex-shrink: 0;
  font-size: var(--fs-caption);
  font-weight: 800;
  color: var(--color-text-secondary, #5a6b8c);
}

.sp-group-bar {
  height: 4px;
  margin-bottom: 7px;
  background: var(--color-slate-100, #f1f5f9);
  overflow: hidden;
}

.sp-group-bar i {
  display: block;
  height: 100%;
}

.sp-prod-list {
  list-style: none;
  margin: 0;
  padding: 0;
}

/* 名称 … 数量：点线引导视线对齐两侧，避免长名单读错行 */
.sp-prod-row {
  display: flex;
  align-items: baseline;
  gap: 6px;
  padding: 2px 0;
  font-size: var(--fs-caption);
}

.sp-prod-name {
  flex: 0 1 auto;
  min-width: 0;
  color: var(--color-text-secondary, #475569);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.sp-prod-dots {
  flex: 1 1 auto;
  min-width: 8px;
  align-self: center;
  border-bottom: 1px dotted var(--color-border, #e4e7ed);
}

.sp-prod-qty {
  flex-shrink: 0;
  font-weight: 700;
  color: var(--color-heading);
}

.sp-prod-st {
  flex-shrink: 0;
  width: 30px;
  text-align: right;
  font-size: var(--fs-caption);
  font-weight: 600;
}

.st-ok { color: var(--color-success-600); }
.st-part { color: var(--color-warning-600); }
.st-wait { color: var(--color-warning-600); }

/* ---- 行内操作（2026-12-07）---- */
.sp-row-locked {
  background: linear-gradient(90deg, transparent, var(--color-slate-100, #f1f5f9) 60%);
  border-radius: 4px;
  padding-left: 4px;
  padding-right: 4px;
}

.sp-lock-tag {
  flex-shrink: 0;
  font-size: 10px;
  font-weight: 800;
  color: var(--color-text-muted, #8c96ad);
  border: 1px solid var(--color-border, #d0d5dd);
  border-radius: 4px;
  padding: 0 4px;
}

.sp-row-acts {
  flex-shrink: 0;
  display: inline-flex;
  gap: 2px;
  margin-left: 4px;
}

.sp-row-act {
  padding: 2px 7px;
  border: 1px solid var(--color-border, #d0d5dd);
  border-radius: 6px;
  background: #fff;
  font-size: 11px;
  font-weight: 700;
  line-height: 1.5;
  color: var(--color-text-secondary, #5a6b8c);
  cursor: pointer;
  font-family: inherit;
}
.sp-row-act:hover:not([disabled]) {
  background: var(--color-primary-50);
  color: var(--color-primary-600);
  border-color: var(--color-primary-600);
}
.sp-row-act-danger:hover:not([disabled]) {
  background: var(--color-danger-50, #fef2f2);
  color: var(--color-danger-600, #dc2626);
  border-color: var(--color-danger-600, #dc2626);
}
.sp-row-act[disabled] {
  opacity: 0.38;
  cursor: not-allowed;
}
</style>
