<template>
  <!-- V-C 月历：排产日显示件数（万）并可点选，今天主色环、峰值「峰」标 -->
  <div class="vc-card">
    <div class="vc-head">
      <MPlanMonthNav :y="y" :m="m" @prev="emit('prev')" @next="emit('next')" />
      <span class="legend">单位：万件 · 峰 = 峰值</span>
    </div>
    <div class="vc-weekdays" aria-hidden="true">
      <span v-for="w in WDS_MON_FIRST" :key="w">{{ w }}</span>
    </div>
    <div class="vc-grid">
      <template v-for="c in cells" :key="c.key">
        <button
          v-if="c.row"
          type="button"
          class="vc-cell is-plan"
          :class="{ 'is-selected': c.date === selected, 'is-today': c.isToday, 'is-peak': c.isPeak }"
          :aria-label="aria(c)"
          :aria-pressed="c.date === selected"
          @click="emit('select', c.date as string)"
        >
          <span v-if="c.isPeak" class="vc-peak">峰</span>
          <span class="vc-day">{{ c.day }}</span>
          <span class="vc-qty">{{ wan(c.row.totalQty) }}</span>
        </button>
        <div v-else class="vc-cell" :class="{ 'is-today': c.isToday }">
          <span v-if="c.day" class="vc-day">{{ c.day }}</span>
        </div>
      </template>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { buildMonthCells, dayMarkFor, startOfToday, todayIso } from '@/views/purchase-plan/components/dayStatus'
import { formatNumber } from '@/utils/format'
import MPlanMonthNav from './MPlanMonthNav.vue'
import type { Row } from '@/views/purchase-plan/components/types'

/**
 * 移动端月历（V-C）：铺格与「今天」判定复用 PC 同源纯函数（buildMonthCells /
 * dayMarkFor），空格子代表当月没有排产的日子。排产日是可点击 button，
 * 点选后由父级切换当日详情卡。
 */
const props = defineProps<{
  y: number
  m: number
  rows: Row[]
  /** 当前选中日期（ISO），用于高亮 */
  selected: string
}>()

const emit = defineEmits<{
  select: [date: string]
  prev: []
  next: []
}>()

/** 周一开头；与 PC PlanMonthGrid 表头同序 */
const WDS_MON_FIRST = ['一', '二', '三', '四', '五', '六', '日']

const TODAY = todayIso()
const TODAY_MS = startOfToday()

/** 峰值日取当前行（工厂过滤后）的最大件数日；不用后端 _isPeak，避免切工厂后标记失真 */
const peakDate = computed(() =>
  props.rows.reduce<Row | null>((acc, r) => (!acc || r.totalQty > acc.totalQty ? r : acc), null)?.date ?? '',
)

const cells = computed(() =>
  buildMonthCells(props.y, props.m, props.rows).map(c => ({
    ...c,
    isToday: c.date === TODAY,
    isPeak: c.date !== null && c.date === peakDate.value,
    mark: c.row ? dayMarkFor(c.row, TODAY_MS) : null,
  })),
)

/** 件数简写（设计稿口径：万位取一位小数、四舍五入；不足千件显示精确原值避免「0.0万」被读成无排产） */
function wan(qty: number): string {
  if (qty < 1000) return `${qty}件`
  const v = Math.round(Number(qty || 0) / 1000) / 10
  return `${v.toFixed(1)}万`
}

function weekdayOf(date: string): string {
  return WDS_MON_FIRST[(new Date(date + 'T00:00:00').getDay() + 6) % 7] ?? ''
}

/** 整格是操作，需要一句话说明日期 / 件数 / 进度（有状态与峰值时一并带上） */
function aria(c: (typeof cells.value)[number]): string {
  const r = c.row
  if (!r) return ''
  const parts = [`${props.m}月${c.day}日 周${weekdayOf(r.date)}`, `${formatNumber(r.totalQty)}件`, `已产${r._producedPct}%`]
  if (c.mark) parts.push(c.mark.lbl)
  if (c.isPeak) parts.push('本月峰值')
  return parts.join('，')
}
</script>

<style scoped>
.vc-card {
  margin-top: 10px;
  background: #ffffff;
  border-radius: 16px;
  border: 0.5px solid rgba(0, 0, 0, 0.04);
  box-shadow: var(--m-shadow-soft, 0 1px 2px rgba(0, 0, 0, 0.03));
  padding: 12px 10px 10px;
}
.vc-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 0 4px;
}
/* 窄屏时压缩图例而不是月份按钮（触控目标保 40px） */
.vc-head .legend {
  font-size: 10px;
  color: var(--m-text-tertiary, #aeaeb2);
  white-space: nowrap;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
}
.vc-weekdays,
.vc-grid {
  display: grid;
  /* minmax(0,1fr)：列可收缩，窄屏下不产生横向滚动 */
  grid-template-columns: repeat(7, minmax(0, 1fr));
  gap: 2px;
}
.vc-weekdays {
  margin-top: 8px;
  font-size: 9px;
  font-weight: 500;
  color: var(--m-text-tertiary, #aeaeb2);
  text-align: center;
}
.vc-weekdays span { line-height: 14px; }
.vc-grid { margin-top: 2px; }
.vc-cell {
  position: relative;
  height: 44px;
  min-width: 0;
  overflow: hidden;
  border: 0;
  background: transparent;
  border-radius: 8px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 1px;
  padding: 0;
  font-family: inherit;
}
.vc-cell.is-plan {
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
}
.vc-cell.is-plan:active { transform: scale(0.96); }
.vc-cell.is-plan:focus-visible {
  outline: 2px solid var(--m-accent, #0071e3);
  outline-offset: 1px;
}
.vc-day {
  font-size: 13px;
  font-weight: 500;
  color: var(--m-text-body, #3a3a3c);
  line-height: 1.1;
  font-variant-numeric: tabular-nums;
}
.vc-cell.is-plan .vc-day {
  font-weight: 700;
  color: var(--m-text-primary, #1d1d1f);
}
.vc-qty {
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 9px;
  font-weight: 600;
  color: var(--m-accent, #0071e3);
  line-height: 1;
  font-variant-numeric: tabular-nums;
}
.vc-cell.is-selected { background: var(--m-bg-selected, #eff6ff); }
.vc-cell.is-selected .vc-day { color: var(--m-accent, #0071e3); }
.vc-cell.is-today { box-shadow: inset 0 0 0 1px var(--m-accent, #0071e3); }
.vc-cell.is-today .vc-day {
  color: var(--m-accent, #0071e3);
  font-weight: 700;
}
.vc-peak {
  position: absolute;
  top: 2px;
  right: 3px;
  font-size: 8px;
  font-weight: 600;
  color: var(--m-text-secondary, #86868b);
  line-height: 1;
}

@media (prefers-reduced-motion: reduce) {
  .vc-cell.is-plan { transition: none; }
}
</style>
