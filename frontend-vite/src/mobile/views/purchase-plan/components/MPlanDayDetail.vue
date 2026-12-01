<template>
  <!-- V-C 选中日详情：件数 28/800 hero + 客户 + 进度条 + 已产% -->
  <div class="vc-detail">
    <div class="vc-detail-top">
      <span class="vc-detail-date">{{ month }}月{{ dayNum }}日 · 周{{ weekday }}</span>
      <span v-if="mark" class="m-mark" :class="markClass">{{ mark.lbl }}</span>
    </div>
    <div class="vc-detail-qty"><b>{{ formatNumber(row.totalQty) }}</b><i>件</i></div>
    <p class="vc-detail-cust">{{ row.customerNames.join('、') }}</p>
    <div class="vc-detail-prog">
      <div class="m-track">
        <i class="m-fill" :class="{ 'is-done': isDone }" :style="{ width: fillWidth }" />
      </div>
      <span class="m-pct" :class="{ 'is-done': isDone }">已产 {{ row._producedPct }}%</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { dayMarkFor, startOfToday } from '@/views/purchase-plan/components/dayStatus'
import { WDS } from '@/views/purchase-plan/composables/usePurchasePlanData'
import { formatNumber } from '@/utils/format'
import type { Row } from '@/views/purchase-plan/components/types'

/**
 * 选中日详情卡：延期/临期/完成标记与 PC 月历走同一判定函数（dayMarkFor），
 * 日期退为次要信息，件数与进度是视觉主体（设计稿 V-C）。
 */
const props = defineProps<{ row: Row }>()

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
}
</style>
