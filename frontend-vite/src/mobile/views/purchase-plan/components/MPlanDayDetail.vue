<template>
  <!-- V-C 选中日详情：件数 28/800 hero + 客户 + 进度条 + 已产% -->
  <div class="vc-detail">
    <div class="vc-detail-top">
      <span class="vc-detail-date">{{ month }}月{{ dayNum }}日 · 周{{ weekday }}</span>
      <span v-if="mark" class="m-mark" :class="markClass">{{ mark.lbl }}</span>
    </div>
    <div class="vc-detail-qty"><b>{{ formatNumber(row.totalQty) }}</b><i>件</i></div>
    <!-- 客户行：点击展开当日「客户 → SKU → 数量」明细（与 PC 右栏同源 dayGroups 派生） -->
    <button
      v-if="groups.length"
      type="button"
      class="vc-cust-toggle"
      :aria-expanded="expanded"
      aria-controls="vc-sku-detail"
      @click="expanded = !expanded"
    >
      <span class="vc-detail-cust">{{ custSummary }}</span>
      <svg class="vc-cust-chevron" :class="{ 'is-open': expanded }" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <polyline points="6 9 12 15 18 9" />
      </svg>
    </button>
    <p v-else class="vc-detail-cust">{{ custSummary }}</p>
    <div v-if="expanded" id="vc-sku-detail" class="vc-sku-list" role="region" aria-label="当日SKU明细">
      <div v-for="g in groups" :key="g.customer" class="vc-sku-group">
        <p class="vc-sku-cust">{{ g.customer }} · {{ g.products.length }} 项</p>
        <ul class="vc-sku-rows">
          <li v-for="p in g.products" :key="g.customer + '|' + p.product" class="vc-sku-row">
            <span class="vc-sku-name" :title="p.product">{{ p.product }}</span>
            <span class="vc-sku-qty">{{ formatNumber(p.qty) }}</span>
          </li>
        </ul>
      </div>
    </div>
    <div class="vc-detail-prog">
      <div class="m-track">
        <i class="m-fill" :class="{ 'is-done': isDone }" :style="{ width: fillWidth }" />
      </div>
      <span class="m-pct" :class="{ 'is-done': isDone }">已产 {{ row._producedPct }}%</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { dayMarkFor, startOfToday } from '@/views/purchase-plan/components/dayStatus'
import { WDS } from '@/views/purchase-plan/composables/usePurchasePlanData'
import { formatNumber } from '@/utils/format'
import type { PlanDayCustomerGroup, Row } from '@/views/purchase-plan/components/types'

/**
 * 选中日详情卡：延期/临期/完成标记与 PC 月历走同一判定函数（dayMarkFor），
 * 日期退为次要信息，件数与进度是视觉主体（设计稿 V-C）。
 * 客户行可点开当日「客户 → SKU → 数量」明细；切到别的日期时自动收起。
 */
const props = defineProps<{
  row: Row
  /** 当日客户分组的 SKU 明细（buildGroupsByDate 派生，已按工厂过滤） */
  groups: PlanDayCustomerGroup[]
}>()

const expanded = ref(false)
// 切换选中日后收起明细，避免展开状态串到另一天
watch(() => props.row.date, () => { expanded.value = false })

const custSummary = computed(
  () => `${props.row.customerCount} 家客户 · ${props.row.customerNames.join('、')}`,
)

const TODAY_MS = startOfToday()

const month = computed(() => Number(props.row.date.slice(5, 7)))
const dayNum = computed(() => Number(props.row.date.slice(8)))
const weekday = computed(
  () => props.row._weekday || WDS[new Date(props.row.date + 'T00:00:00').getDay()] || '',
)

const mark = computed(() => dayMarkFor(props.row, TODAY_MS))
/** dayMarkFor 的 cls → 设计稿胶囊配色（st-g 完成 / st-a 临期 / st-r 延期·今日） */
const markClass = computed(() => {
  const cls = mark.value?.cls
  if (cls === 'st-g') return 'm-mark--done'
  if (cls === 'st-a') return 'm-mark--due'
  if (cls === 'st-r') return 'm-mark--late'
  return ''
})

const isDone = computed(() => props.row._producedPct === 100)
/** 超产时 pct 可能 >100，进度条宽度封顶 */
const fillWidth = computed(() => `${Math.min(100, Math.max(0, props.row._producedPct))}%`)
</script>

<style scoped>
.vc-detail {
  margin-top: 10px;
  background: #ffffff;
  border-radius: 16px;
  border: 0.5px solid rgba(0, 0, 0, 0.04);
  box-shadow: var(--m-shadow-soft, 0 1px 2px rgba(0, 0, 0, 0.03));
  padding: 13px 16px;
}
.vc-detail-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.vc-detail-date {
  font-size: var(--m-font-label-sm, 12px);
  font-weight: 500;
  color: var(--m-text-secondary, #86868b);
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}
.vc-detail-qty {
  margin-top: 6px;
  display: flex;
  align-items: baseline;
  gap: 2px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.vc-detail-qty b {
  font-size: 28px;
  font-weight: 800;
  letter-spacing: -0.6px;
  line-height: 1.1;
  color: var(--m-text-primary, #1d1d1f);
}
.vc-detail-qty i {
  font-style: normal;
  font-size: var(--m-font-label-sm, 12px);
  font-weight: 500;
  color: var(--m-text-secondary, #86868b);
}
.vc-detail-cust {
  margin: 6px 0 0;
  font-size: var(--m-font-body-sm, 13px);
  color: var(--m-text-muted, #6e6e73);
  line-height: 1.35;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
/* ---------- 客户行（可展开当日 SKU 明细） ---------- */
.vc-cust-toggle {
  width: 100%;
  min-height: 40px;
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 0;
  padding: 0;
  border: none;
  background: transparent;
  font-family: inherit;
  text-align: left;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
}
.vc-cust-toggle:focus-visible {
  outline: 2px solid var(--m-accent, #0071e3);
  outline-offset: 2px;
  border-radius: 8px;
}
.vc-cust-toggle .vc-detail-cust { flex: 1; margin: 0; }
.vc-cust-chevron {
  width: 16px;
  height: 16px;
  flex-shrink: 0;
  color: var(--m-text-tertiary, #aeaeb2);
  transition: transform 0.2s var(--m-ease-smooth);
}
.vc-cust-chevron.is-open { transform: rotate(180deg); }

/* ---------- 当日 SKU 明细（客户分组，名称 + 数量） ---------- */
.vc-sku-list {
  margin-top: 2px;
  border-top: 0.5px solid rgba(60, 60, 67, 0.12);
  padding-top: 4px;
}
.vc-sku-group { padding: 4px 0 2px; }
.vc-sku-cust {
  margin: 0;
  font-size: var(--m-font-label-sm, 12px);
  font-weight: 600;
  color: var(--m-text-body, #3a3a3c);
}
.vc-sku-rows {
  list-style: none;
  margin: 2px 0 0;
  padding: 0;
}
.vc-sku-row {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  padding: 5px 0;
  border-bottom: 0.5px solid rgba(60, 60, 67, 0.08);
}
.vc-sku-row:last-child { border-bottom: none; }
.vc-sku-name {
  min-width: 0;
  font-size: var(--m-font-body-sm, 13px);
  color: var(--m-text-body, #3a3a3c);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.vc-sku-qty {
  flex-shrink: 0;
  font-size: var(--m-font-body-sm, 13px);
  font-weight: 600;
  color: var(--m-text-primary, #1d1d1f);
  font-variant-numeric: tabular-nums;
}
.vc-detail-prog {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 10px;
}
.m-mark {
  font-size: var(--m-font-label-sm, 12px);
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 999px;
  white-space: nowrap;
  flex-shrink: 0;
}
.m-mark--done { color: var(--m-success-dark, #15803d); background: var(--m-success-light, #dcfce7); }
.m-mark--due { color: var(--m-warning-dark, #92400e); background: var(--m-warning-light, #fef3c7); }
.m-mark--late { color: var(--m-accent-red, #ff3b30); background: rgba(255, 59, 48, 0.1); }
.m-track {
  flex: 1;
  height: 6px;
  border-radius: 999px;
  background: #e5e5ea;
  overflow: hidden;
}
.m-fill {
  display: block;
  height: 100%;
  border-radius: 999px;
  background: var(--m-accent, #0071e3);
  transition: width 0.3s var(--m-ease-out, cubic-bezier(0, 0, 0.2, 1));
}
.m-fill.is-done { background: var(--m-accent-green, #34c759); }
.m-pct {
  font-size: var(--m-font-body-sm, 13px);
  font-weight: 600;
  color: var(--m-text-body, #3a3a3c);
  font-variant-numeric: tabular-nums;
  flex-shrink: 0;
  white-space: nowrap;
}
.m-pct.is-done { color: var(--m-success-dark, #15803d); }

@media (prefers-reduced-motion: reduce) {
  .m-fill { transition: none; }
  .vc-cust-chevron { transition: none; }
}
</style>
