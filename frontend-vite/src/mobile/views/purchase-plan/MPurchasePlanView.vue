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
    :class="{ 'm-pull-refreshing': refreshing }"
    :style="pullStyle"
  >
    <!-- 月份切换；无顶部导航：返回走浏览器右缘右滑 -->
    <div class="m-monthnav">
      <button type="button" class="m-month-btn" aria-label="上个月" @click="prevMonth">‹</button>
      <span class="m-month-label">{{ y }}年{{ m }}月</span>
      <button type="button" class="m-month-btn" aria-label="下个月" @click="nextMonth">›</button>
    </div>

    <!-- 工厂筛选（本地拆分，切换零延迟） -->
    <div v-if="factoryChips.length > 1" class="m-fchips" role="tablist" aria-label="工厂筛选">
      <button
        v-for="chip in factoryChips"
        :key="chip.value"
        type="button"
        class="m-chip"
        :class="{ 'm-chip-on': factory === chip.value }"
        role="tab"
        :aria-selected="factory === chip.value"
        @click="factory = chip.value"
      >{{ chip.label }}</button>
    </div>

    <!-- 降级告警：0 会被当成「真的没货 / 一件没生产」，必须显式说明 -->
    <div v-if="inventoryDegraded" class="m-degraded" role="alert">
      本次库存数据获取超时，「库存 / 缺口」数字不可信，请稍后刷新重试。
    </div>
    <div v-if="fifoDegraded" class="m-degraded" role="alert">
      本次生产进度分配失败，「已生产」显示为 0 不代表真的没生产，请稍后刷新重试。
    </div>

    <!-- 一行信息条（本月口径） -->
    <div v-if="!isLoading && rows.length" class="m-info">
      <span>本月 <b>{{ fmtNum(kpi.planQty) }}</b> 件 · {{ kpi.planDays }} 天 · {{ kpi.custN }} 客户</span>
      <span v-if="kpi.peakQty > 0">峰值 {{ kpi.peakDay }} 日 {{ fmtNum(kpi.peakQty) }} 件</span>
    </div>

    <!-- 错误横幅 -->
    <div v-if="isError" class="m-error-banner" role="alert">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <circle cx="12" cy="12" r="10" />
        <line x1="12" y1="8" x2="12" y2="12" />
        <line x1="12" y1="16" x2="12.01" y2="16" />
      </svg>
      <span class="m-error-text">采购计划加载失败</span>
      <button type="button" class="m-error-retry" @click="onRefresh">重试</button>
    </div>

    <!-- 加载骨架 -->
    <template v-if="isLoading && !rows.length">
      <div v-for="i in 4" :key="'sk-' + i" class="m-skeleton">
        <div class="m-skel-line" />
        <div class="m-skel-line short" />
      </div>
    </template>

    <!-- 空态（仅「无数据且非错误」命中；加载失败时只显示错误横幅，不与空态同屏） -->
    <div v-else-if="!isError && !rows.length" class="m-empty">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <rect x="3" y="4" width="18" height="18" rx="2" />
        <line x1="16" y1="2" x2="16" y2="6" />
        <line x1="8" y1="2" x2="8" y2="6" />
        <line x1="3" y1="10" x2="21" y2="10" />
      </svg>
      <p>{{ y }}年{{ m }}月暂无排产</p>
    </div>

    <!-- 按日期的排产列表（有数据且非错误；isError 时由上方错误横幅独显） -->
    <MPlanDayList v-else-if="!isError" :rows="rows" />
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { usePurchasePlanData } from '@/views/purchase-plan/composables/usePurchasePlanData'
import { useFactorySplit, type FactoryFilter } from '@/views/purchase-plan/composables/useFactorySplit'
import { useMobilePullRefresh } from '@/mobile/composables/useMobilePullRefresh'
import MPlanDayList from './components/MPlanDayList.vue'
import type { Row } from '@/views/purchase-plan/components/types'

/**
 * 移动端采购计划（/purchase-plan）：月度排产的密集日期列表。
 *
 * 数据层复用 PC 端 usePurchasePlanData（后端 monthly-aggregated 单次聚合，
 * 含 rows / customers / 降级标记）与 useFactorySplit（工厂本地拆分），
 * FIFO 生产口径与 PC 完全一致；展示层按移动端重排（无头部统一形态：
 * 返回走浏览器右缘右滑，刷新走下拉）：
 * 月份切换 + 工厂 chips + 一行信息条 + 日期卡片（延期/临期/完成标记走 PC 的 dayMarkFor）。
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
  isLoading, isError, refetch,
  rows: rawRows, customers: rawCustomers,
  inventoryDegraded, fifoDegraded,
} = usePurchasePlanData(y, m)

/** refetch 带 RefetchOptions 可选参，不能直接塞事件回调，包一层并透传 Promise
 *  （下拉刷新的 await 依赖它真正等网络完成，返回 void 会让指示器瞬间消失） */
async function onRefresh() {
  await refetch()
}

const { rows, availableFactories } = useFactorySplit({
  factory,
  rows: rawRows,
  skuSummary: computed(() => []),
  skuDateIndex: computed(() => ({})),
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

function fmtNum(n: number): string {
  return Number(n || 0).toLocaleString('zh-CN')
}

const kpi = computed(() => {
  const peak = rows.value.reduce<Row | null>((acc, r) => (!acc || r.totalQty > acc.totalQty ? r : acc), null)
  return {
    planQty: rows.value.reduce((n, r) => n + r.totalQty, 0),
    planDays: rows.value.length,
    custN: new Set(rows.value.flatMap((r) => r.customerNames)).size,
    peakDay: peak ? Number(peak.date.slice(8)) : 0,
    peakQty: peak ? peak.totalQty : 0,
  }
})

// 下拉刷新：vue-query keepPreviousData 保留旧数据，不闪骨架
const { refreshing, pullDistance, pullStyle, pullText } = useMobilePullRefresh('.m-plan', onRefresh)
</script>

<style scoped>
.m-plan {
  min-height: 100%;
  background: #f5f5f7;
  padding: calc(var(--m-safe-top, 0px) + 12px) 16px calc(var(--m-safe-bottom, 0px) + 24px);
  box-sizing: border-box;
  transition: transform 0.25s var(--m-ease-out);
  will-change: transform;
}

.m-plan.m-pull-refreshing {
  transition: transform 0.35s var(--m-ease-spring);
}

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

/* ---------- 月份切换 ---------- */
.m-monthnav {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 16px;
}
.m-month-btn {
  width: 40px;
  height: 36px;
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
.m-month-btn:active { transform: scale(0.92); }
.m-month-btn:focus-visible { outline: 2px solid var(--m-accent, #0071e3); outline-offset: 2px; }
.m-month-label {
  font-size: var(--m-font-title, 16px);
  font-weight: 700;
  color: #1d1d1f;
  font-variant-numeric: tabular-nums;
  min-width: 96px;
  text-align: center;
}

/* ---------- 工厂 chips ---------- */
.m-fchips {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 12px;
}
.m-chip {
  padding: 7px 16px;
  font-size: var(--m-font-body-sm, 13px);
  font-weight: 500;
  font-family: inherit;
  color: #3a3a3c;
  background: rgba(255, 255, 255, 0.8);
  border: none;
  border-radius: 999px;
  cursor: pointer;
  white-space: nowrap;
  -webkit-tap-highlight-color: transparent;
  transition: background 0.15s var(--m-ease-smooth), color 0.15s var(--m-ease-smooth);
}
.m-chip:active { transform: scale(0.96); }
.m-chip:focus-visible { outline: 2px solid var(--m-accent, #0071e3); outline-offset: 2px; }
.m-chip-on {
  color: #ffffff;
  background: var(--m-accent, #0071e3);
}

/* ---------- 降级告警 / 错误横幅 ---------- */
.m-degraded {
  margin-top: 12px;
  padding: 10px 14px;
  background: var(--m-warning-light, #fef3c7);
  color: var(--m-warning-dark, #92400e);
  border-radius: 12px;
  font-size: var(--m-font-body-sm, 13px);
  font-weight: 500;
}
.m-error-banner {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 12px;
  padding: 12px 14px;
  background: #fef2f2;
  border-radius: 14px;
  color: #dc2626;
}
.m-error-banner svg { width: 18px; height: 18px; flex-shrink: 0; }
.m-error-text { flex: 1; font-size: 13px; font-weight: 500; }
.m-error-retry {
  background: #dc2626;
  color: #fff;
  border: none;
  border-radius: 9px;
  padding: 6px 14px;
  font-size: var(--fs-caption, 12px);
  font-weight: 600;
  cursor: pointer;
}

/* ---------- 一行信息条 ---------- */
.m-info {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 12px;
  padding: 10px 14px;
  background: rgba(255, 255, 255, 0.9);
  border-radius: 12px;
  font-size: var(--m-font-body-sm, 13px);
  color: #3a3a3c;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.03);
}
.m-info b {
  color: var(--m-accent, #0071e3);
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}

/* ---------- 骨架 ---------- */
.m-skeleton {
  margin-top: 12px;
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

/* ---------- 日期列表（子组件根元素，顶部留白由父级给） ---------- */
.m-day-list {
  margin-top: 12px;
}

/* ---------- 空态 ---------- */
.m-empty {
  text-align: center;
  padding: 64px 0 32px;
  color: #aeaeb2;
}
.m-empty svg { width: 40px; height: 40px; opacity: 0.5; }
.m-empty p {
  margin: 10px 0 0;
  font-size: var(--m-font-body-sm, 13px);
  color: #86868b;
}

@media (prefers-reduced-motion: reduce) {
  .m-plan { transition: none; }
  .m-chip, .m-month-btn { transition: none; }
  .m-skel-line { animation: none; }
  .m-pull { transition: none; }
}
</style>
