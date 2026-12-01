<template>
  <!-- 下拉刷新指示器：fixed 于视口顶部、不占内容流（无头部统一形态） -->
  <div class="m-pull" :class="{ 'm-pull-show': pullDistance > 0 || refreshing }">
    <div
      class="m-pull-spinner"
      :class="{ 'm-pull-spinning': refreshing }"
      :style="{ transform: refreshing ? undefined : `rotate(${pullDistance * 3.2}deg)` }"
    />
    <span class="m-pull-text">{{ pullText }}</span>
  </div>

  <div
    class="m-plan"
    :class="{ 'm-pull-refreshing': refreshing, 'm-plan--no-topbar': factoryChips.length <= 1 }"
    :style="pullStyle"
  >
    <!-- 工厂筛选吸顶条（月份选择已融合进月历卡头）；无顶部导航，返回走浏览器右缘右滑 -->
    <MPlanTopbar
      :chips="factoryChips"
      :factory="factory"
      @update:factory="factory = $event"
    />

    <!-- 降级告警：0 会被当成「真的没货 / 一件没生产」，必须显式说明。
         占位窗口期（切月后新数据未到）不展示旧月的降级标记，避免误导 -->
    <div v-if="!isPlaceholderData && inventoryDegraded" class="m-degraded" role="alert">
      本次库存数据获取超时，「库存 / 缺口」数字不可信，请稍后刷新重试。
    </div>
    <div v-if="!isPlaceholderData && fifoDegraded" class="m-degraded" role="alert">
      本次生产进度分配失败，「已生产」显示为 0 不代表真的没生产，请稍后刷新重试。
    </div>

    <!-- 错误横幅（isError 时只显示横幅 + 月份卡，不与空态/月历同屏） -->
    <div v-if="isError" class="m-error-banner" role="alert">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <circle cx="12" cy="12" r="10" />
        <line x1="12" y1="8" x2="12" y2="12" />
        <line x1="12" y1="16" x2="12.01" y2="16" />
      </svg>
      <span class="m-error-text">回货计划加载失败</span>
      <button type="button" class="m-error-retry" @click="onRefresh">重试</button>
    </div>
    <!-- 错误态也保留月份切换：不让用户困在出错的月份里 -->
    <div v-if="isError" class="m-state-card">
      <div class="m-state-head"><MPlanMonthNav :y="y" :m="m" @prev="prevMonth" @next="nextMonth" /></div>
    </div>

    <!-- 加载骨架（含 keepPreviousData 窗口期：切月后旧月数据不顶着新月份头渲染） -->
    <template v-if="showSkeleton">
      <div class="m-state-card">
        <div class="m-state-head"><MPlanMonthNav :y="y" :m="m" @prev="prevMonth" @next="nextMonth" /></div>
      </div>
      <div v-for="i in 4" :key="'sk-' + i" class="m-skeleton">
        <div class="m-skel-line" />
        <div class="m-skel-line short" />
      </div>
    </template>

    <!-- 空态（仅「无数据且非错误」命中；月份切换保留，空月不是死路） -->
    <div v-else-if="!isError && !rows.length" class="m-state-card">
      <div class="m-state-head"><MPlanMonthNav :y="y" :m="m" @prev="prevMonth" @next="nextMonth" /></div>
      <div class="m-empty">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <rect x="3" y="4" width="18" height="18" rx="2" />
          <line x1="16" y1="2" x2="16" y2="6" />
          <line x1="8" y1="2" x2="8" y2="6" />
          <line x1="3" y1="10" x2="21" y2="10" />
        </svg>
        <p>{{ y }}年{{ m }}月暂无排产</p>
      </div>
    </div>

    <!-- V-C：紧凑 KPI 条 + 月历 + 选中日详情（有数据且非错误） -->
    <template v-else-if="!isError">
      <MPlanKpiSlim :plan-qty="kpi.planQty" :month-pct="kpi.monthPct" :meta="kpiMeta" />

      <MPlanCalendar
        :y="y"
        :m="m"
        :rows="rows"
        :selected="selectedDate"
        @select="selectedDate = $event"
        @prev="prevMonth"
        @next="nextMonth"
      />

      <MPlanDayDetail v-if="selectedRow" :row="selectedRow" :groups="selectedGroups" />
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { usePurchasePlanData } from '@/views/purchase-plan/composables/usePurchasePlanData'
import { useFactorySplit, type FactoryFilter } from '@/views/purchase-plan/composables/useFactorySplit'
import { daysFromToday, startOfToday, todayIso } from '@/views/purchase-plan/components/dayStatus'
import { buildGroupsByDate } from '@/views/purchase-plan/components/dayGroups'
import { formatNumber } from '@/utils/format'
import { useMobilePullRefresh } from '@/mobile/composables/useMobilePullRefresh'
import MPlanTopbar from './components/MPlanTopbar.vue'
import MPlanKpiSlim from './components/MPlanKpiSlim.vue'
import MPlanMonthNav from './components/MPlanMonthNav.vue'
import MPlanCalendar from './components/MPlanCalendar.vue'
import MPlanDayDetail from './components/MPlanDayDetail.vue'
import type { Row } from '@/views/purchase-plan/components/types'

/**
 * 移动端采购计划（/purchase-plan）：设计稿 V-C「月历总览 + 当日详情」。
 *
 * 数据层复用 PC 端 usePurchasePlanData（后端 monthly-aggregated 单次聚合，
 * 含 rows / customers / 降级标记）与 useFactorySplit（工厂本地拆分），
 * FIFO 生产口径与 PC 完全一致；展示层按移动端重排：
 * 吸顶工厂 chips + 紧凑 KPI 条 + 月历（卡头月份选择 / 今天环 / 峰标 / 件数万简写）
 * + 选中日详情卡（件数 hero + 客户 + 进度）。状态语义：loading 无数据→骨架、
 * isError→仅错误横幅、无数据→空态、有数据→KPI+月历+详情。
 */
const t = new Date()
const y = ref(t.getFullYear())
const m = ref(t.getMonth() + 1)
const factory = ref<FactoryFilter>('all')

function prevMonth() {
  m.value = m.value === 1 ? 12 : m.value - 1
  if (m.value === 12) y.value--
}
function nextMonth() {
  m.value = m.value === 12 ? 1 : m.value + 1
  if (m.value === 1) y.value++
}

const {
  isLoading, isError, isPlaceholderData, refetch,
  rows: rawRows, customers: rawCustomers,
  skuSummary: rawSkuSummary, skuDateIndex: rawSkuDateIndex,
  inventoryDegraded, fifoDegraded,
} = usePurchasePlanData(y, m)

/** refetch 带 RefetchOptions 可选参，不能直接塞事件回调，包一层并透传 Promise
 *  （下拉刷新的 await 依赖它真正等网络完成，返回 void 会让指示器瞬间消失） */
async function onRefresh() {
  await refetch()
}

const {
  rows, availableFactories,
  skuDateIndex: filteredSkuDateIndex,
} = useFactorySplit({
  factory,
  rows: rawRows,
  skuSummary: rawSkuSummary,
  skuDateIndex: rawSkuDateIndex,
  customers: rawCustomers,
})

const factoryChips = computed(() => [
  { value: 'all', label: '全部' },
  ...availableFactories.value.map((f) => ({ value: f, label: f })),
])

// 切月后原工厂可能在新月份不存在，回落到「全部」
watch(availableFactories, (list) => {
  if (factory.value !== 'all' && !list.includes(factory.value)) factory.value = 'all'
})

/** keepPreviousData 窗口期也走骨架：切月后旧月数据仍挂着时，不让它顶着新月份头渲染/闪假空态 */
const showSkeleton = computed(() =>
  !isError.value && (isPlaceholderData.value || (isLoading.value && !rows.value.length)),
)

const kpi = computed(() => {
  const list = rows.value
  const planQty = list.reduce((n, r) => n + r.totalQty, 0)
  // 月度已产 = 按件数加权的日进度（与设计稿 60% 口径一致）
  const producedQty = list.reduce((n, r) => n + r.totalQty * (r._producedPct / 100), 0)
  const peak = list.reduce<Row | null>((acc, r) => (!acc || r.totalQty > acc.totalQty ? r : acc), null)
  return {
    planQty,
    planDays: list.length,
    custN: new Set(list.flatMap((r) => r.customerNames)).size,
    monthPct: planQty > 0 ? Math.round((producedQty / planQty) * 100) : 0,
    peakDay: peak ? Number(peak.date.slice(8)) : 0,
    peakQty: peak ? peak.totalQty : 0,
  }
})

const kpiMeta = computed(() => {
  const parts = [`${kpi.value.planDays} 个排产日`, `${kpi.value.custN} 客户`]
  if (kpi.value.peakQty > 0) parts.push(`峰值 ${kpi.value.peakDay}日 ${formatNumber(kpi.value.peakQty)} 件`)
  return parts.join(' · ')
})

/** 默认选中：今天（若本月今天有排产），否则距今天最近的排产日（同距取较早者） */
function defaultDate(list: Row[]): string {
  if (!list.length) return ''
  const today = todayIso()
  if (list.some((r) => r.date === today)) return today
  const todayMs = startOfToday()
  let best = ''
  let bestDiff = Number.POSITIVE_INFINITY
  for (const r of list) {
    const diff = Math.abs(daysFromToday(r.date, todayMs))
    if (diff < bestDiff || (diff === bestDiff && r.date < best)) {
      bestDiff = diff
      best = r.date
    }
  }
  return best
}

const selectedDate = ref('')
const selectedRow = computed<Row | null>(
  () => rows.value.find((r) => r.date === selectedDate.value) ?? null,
)

/** 当日「客户 → SKU → 数量」明细（与 PC 共用 dayGroups 派生；工厂过滤已作用于索引） */
const groupsByDate = computed(() => buildGroupsByDate(filteredSkuDateIndex.value))
const selectedGroups = computed(() => groupsByDate.value.get(selectedDate.value) ?? [])

// 切月 / 切工厂后按设计口径重选默认日
watch([y, m, factory], () => { selectedDate.value = defaultDate(rows.value) })
// 数据到达或刷新：仅当选中日已不存在时重选（下拉刷新不重置用户点选）
watch(rows, (list) => {
  if (!list.some((r) => r.date === selectedDate.value)) selectedDate.value = defaultDate(list)
}, { immediate: true })

// 下拉刷新：vue-query keepPreviousData 保留旧数据，不闪骨架
const { refreshing, pullDistance, pullStyle, pullText } = useMobilePullRefresh('.m-plan', onRefresh)
</script>

<style scoped>
.m-plan {
  min-height: 100%;
  background: var(--m-bg-deep, #f5f5f7);
  padding: 0 16px calc(var(--m-safe-bottom, 0px) + 24px);
  box-sizing: border-box;
  transition: transform 0.25s var(--m-ease-out);
  will-change: transform;
}

.m-plan.m-pull-refreshing {
  transition: transform 0.35s var(--m-ease-spring);
}

/* 当月无工厂数据（rows 为空，chips 仅「全部」）时吸顶条不渲染，由根节点补安全区顶距 */
.m-plan.m-plan--no-topbar {
  padding-top: calc(var(--m-safe-top, 0px) + 8px);
}

/* ---------- 状态卡（骨架 / 空态 / 错误态的月份切换容器） ---------- */
.m-state-card {
  margin-top: 10px;
  background: #ffffff;
  border-radius: 16px;
  border: 0.5px solid rgba(0, 0, 0, 0.04);
  box-shadow: var(--m-shadow-soft, 0 1px 2px rgba(0, 0, 0, 0.03));
  padding: 12px 10px 10px;
}
.m-state-head {
  display: flex;
  align-items: center;
  padding: 0 4px;
}
.m-state-card .m-empty { padding: 24px 0 16px; }

/* ---------- 下拉刷新指示器（fixed 于视口顶部，不占内容流） ---------- */
.m-pull {
  position: fixed;
  top: 0;
  left: 0;
  right: 0;
  z-index: 6;
  pointer-events: none;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  height: 36px;
  opacity: 0;
  transform: translateY(-12px);
  transition: opacity 0.2s var(--m-ease-smooth), transform 0.2s var(--m-ease-smooth);
}
.m-pull-show { opacity: 1; transform: translateY(0); }
.m-pull-spinner {
  width: 18px;
  height: 18px;
  border: 2px solid rgba(0, 113, 227, 0.2);
  border-top-color: #0071e3;
  border-radius: 50%;
}
.m-pull-spinning { animation: m-pull-spin 0.7s linear infinite; }
.m-pull-text { font-size: var(--fs-caption, 12px); font-weight: 500; color: #86868b; }
@keyframes m-pull-spin {
  to { transform: rotate(360deg); }
}

/* ---------- 降级告警 / 错误横幅 ---------- */
.m-degraded {
  margin-top: 10px;
  padding: 10px 14px;
  background: var(--m-warning-light, #fef3c7);
  color: var(--m-warning-dark, #92400e);
  border-radius: 12px;
  font-size: var(--m-font-body-sm, 13px);
  font-weight: 500;
  line-height: 1.45;
}
.m-error-banner {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 10px;
  padding: 10px 14px;
  background: #fef2f2;
  border-radius: 14px;
  color: #dc2626;
}
.m-error-banner svg { width: 18px; height: 18px; flex-shrink: 0; }
.m-error-text {
  flex: 1;
  font-size: 13px;
  font-weight: 500;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.m-error-retry {
  min-height: 40px;
  display: inline-flex;
  align-items: center;
  padding: 0 14px;
  background: #dc2626;
  color: #fff;
  border: none;
  border-radius: 9px;
  font-size: var(--fs-caption, 12px);
  font-weight: 600;
  cursor: pointer;
  flex-shrink: 0;
}

/* ---------- 骨架 ---------- */
.m-skeleton {
  margin-top: 10px;
  background: #ffffff;
  border-radius: 16px;
  padding: 16px;
  border: 0.5px solid rgba(0, 0, 0, 0.04);
}
.m-skel-line {
  height: 14px;
  border-radius: 7px;
  margin-bottom: 8px;
  background: linear-gradient(90deg, #e2e8f0, #cbd5e1, #e2e8f0);
  background-size: 200% 100%;
  animation: m-shimmer 1.6s ease-in-out infinite;
}
.m-skel-line.short { width: 55%; margin-bottom: 0; }

/* ---------- 空态 ---------- */
.m-empty {
  text-align: center;
  padding: 64px 0 32px;
  color: var(--m-text-tertiary, #aeaeb2);
}
.m-empty svg { width: 40px; height: 40px; opacity: 0.5; }
.m-empty p {
  margin: 10px 0 0;
  font-size: var(--m-font-body-sm, 13px);
  color: var(--m-text-secondary, #86868b);
}

@media (prefers-reduced-motion: reduce) {
  .m-plan { transition: none; }
  .m-skel-line { animation: none; }
  .m-pull { transition: none; }
}
</style>
