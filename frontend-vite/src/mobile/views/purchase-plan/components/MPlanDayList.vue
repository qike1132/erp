<template>
  <!-- 按日期的排产列表：延期/临期/完成标记与 PC 月历走同一判定函数（dayMarkFor） -->
  <div class="m-day-list">
    <article v-for="vr in viewRows" :key="vr.date" class="m-day" :class="{ 'm-day-today': vr.isToday }">
      <div class="m-day-date">
        <span class="m-day-num">{{ vr.dayNum }}</span>
        <span class="m-day-wk">周{{ vr.weekday }}</span>
      </div>
      <div class="m-day-body">
        <div class="m-day-top">
          <span class="m-day-qty">{{ fmtNum(vr.totalQty) }} <i>件</i></span>
          <span v-if="vr.mark" :class="['m-day-mark', `m-day-mark--${vr.mark.cls}`]">{{ vr.mark.lbl }}</span>
        </div>
        <p class="m-day-cust">{{ vr.custText }}</p>
        <div class="m-day-prog">
          <div class="m-day-prog-track">
            <i class="m-day-prog-fill" :class="{ 'm-day-prog-done': vr.row._producedPct === 100 }" :style="{ width: vr.row._producedPct + '%' }" />
          </div>
          <span class="m-day-pct">已产 {{ vr.row._producedPct }}%</span>
        </div>
      </div>
    </article>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { dayMarkFor } from '@/views/purchase-plan/components/dayStatus'
import { WDS } from '@/views/purchase-plan/composables/usePurchasePlanData'
import type { Row } from '@/views/purchase-plan/components/types'

/** 日期行展示视图：排序 + 今日标记 + 客户文案收敛 + 日状态标记 */
interface PlanViewRow {
  row: Row
  date: string
  dayNum: number
  weekday: string
  totalQty: number
  isToday: boolean
  custText: string
  mark: ReturnType<typeof dayMarkFor>
}

const props = defineProps<{ rows: Row[] }>()

const t = new Date()
const TODAY_MS = (() => {
  const d = new Date(t)
  d.setHours(0, 0, 0, 0)
  return d.getTime()
})()

const p = (n: number) => String(n).padStart(2, '0')
const todayIsoLocal = `${t.getFullYear()}-${p(t.getMonth() + 1)}-${p(t.getDate())}`

function fmtNum(n: number): string {
  return Number(n || 0).toLocaleString('zh-CN')
}

const viewRows = computed<PlanViewRow[]>(() => {
  return [...props.rows]
    .sort((a, b) => a.date.localeCompare(b.date))
    .map((r) => {
      const names = r.customerNames
      return {
        row: r,
        date: r.date,
        dayNum: Number(r.date.slice(8)),
        weekday: r._weekday || (WDS[new Date(r.date + 'T00:00:00').getDay()] ?? ''),
        totalQty: r.totalQty,
        isToday: r.date === todayIsoLocal,
        custText: names.length > 3
          ? `${names.slice(0, 3).join('、')} 等${names.length}家`
          : names.join('、'),
        mark: dayMarkFor(r, TODAY_MS),
      }
    })
})
</script>

<style scoped>
.m-day-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.m-day {
  display: flex;
  gap: 14px;
  background: #ffffff;
  border-radius: 16px;
  padding: 14px 16px;
  border: 0.5px solid rgba(0, 0, 0, 0.04);
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.03);
}
.m-day-today {
  border: 1.5px solid var(--m-accent, #0071e3);
}
.m-day-date {
  display: flex;
  flex-direction: column;
  align-items: center;
  flex-shrink: 0;
  min-width: 44px;
}
.m-day-num {
  font-size: 26px;
  font-weight: 800;
  color: #1d1d1f;
  line-height: 1.1;
  letter-spacing: -0.5px;
  font-variant-numeric: tabular-nums;
}
.m-day-wk {
  font-size: var(--m-font-label-sm, 12px);
  color: #86868b;
  margin-top: 2px;
}
.m-day-body {
  flex: 1;
  min-width: 0;
}
.m-day-top {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
}
.m-day-qty {
  font-size: 18px;
  font-weight: 700;
  color: #1d1d1f;
  letter-spacing: -0.3px;
  font-variant-numeric: tabular-nums;
}
.m-day-qty i {
  font-style: normal;
  font-size: var(--m-font-label-xs, 11px);
  font-weight: 500;
  color: #86868b;
  margin-left: 1px;
}
.m-day-mark {
  font-size: var(--m-font-label-sm, 12px);
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 999px;
  white-space: nowrap;
}
.m-day-mark--st-r { color: var(--m-accent-red, #ff3b30); background: rgba(255, 59, 48, 0.1); }
.m-day-mark--st-a { color: var(--m-warning-dark, #92400e); background: var(--m-warning-light, #fef3c7); }
.m-day-mark--st-g { color: var(--m-success-dark, #15803d); background: var(--m-success-light, #dcfce7); }
.m-day-cust {
  margin: 4px 0 0;
  font-size: var(--m-font-body-sm, 13px);
  color: #6e6e73;
  line-height: 1.35;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.m-day-prog {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 8px;
}
.m-day-prog-track {
  flex: 1;
  height: 5px;
  border-radius: 999px;
  background: #e5e5ea;
  overflow: hidden;
}
.m-day-prog-fill {
  display: block;
  height: 100%;
  border-radius: 999px;
  background: var(--m-accent, #0071e3);
  transition: width 0.3s var(--m-ease-out);
}
.m-day-prog-fill.m-day-prog-done { background: var(--m-accent-green, #34c759); }
.m-day-pct {
  font-size: var(--m-font-label-xs, 11px);
  font-weight: 500;
  color: #86868b;
  font-variant-numeric: tabular-nums;
  flex-shrink: 0;
}

@media (prefers-reduced-motion: reduce) {
  .m-day-prog-fill { transition: none; }
}
</style>
