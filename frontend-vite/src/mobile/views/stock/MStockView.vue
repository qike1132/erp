<template>
  <!-- 下拉刷新指示器：fixed 于视口顶部、不占内容流（无头部形态下占流会留死空隙） -->
  <div class="m-pull" :class="{ 'm-pull-show': pullDistance > 0 || refreshing }">
    <div
      class="m-pull-spinner"
      :class="{ 'm-pull-spinning': refreshing }"
      :style="{ transform: refreshing ? undefined : `rotate(${pullDistance * 3.2}deg)` }"
    />
    <span class="m-pull-text">{{ pullText }}</span>
  </div>

  <div
    class="m-stock"
    :class="{ 'm-pull-refreshing': refreshing }"
    :style="pullStyle"
  >
    <!-- 三格汇总（PC InventoryStatRow 同口径）：订单数量/备货数量/总订单 -->
    <MStockStats :total-order-qty="totalOrderQty" :total-stockin-qty="totalStockinQty" />

    <!-- 搜索（300ms 防抖，PC 同口径）；无顶部导航：返回走浏览器右缘右滑 -->
    <div class="m-search">
      <svg class="m-search-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <circle cx="11" cy="11" r="7" />
        <path d="m21 21-4.3-4.3" />
      </svg>
      <input
        v-model.trim="searchInput"
        type="search"
        class="m-search-input"
        placeholder="搜索产品名称"
        aria-label="搜索产品"
      />
      <button
        v-if="searchInput"
        type="button"
        class="m-search-clear"
        aria-label="清空搜索"
        @click="clearSearch"
      >×</button>
    </div>

    <!-- 客户筛选（服务端 customer 参数，PC CustomerChipBar 同口径） -->
    <div v-if="customers.length" class="m-custchips" role="tablist" aria-label="客户筛选">
      <button
        v-for="c in customerChips"
        :key="c"
        type="button"
        class="m-chip"
        :class="{ 'm-chip-on': customer === c }"
        role="tab"
        :aria-selected="customer === c"
        @click="customer = c"
      >{{ c }}</button>
    </div>

    <!-- 错误横幅：403 不给重试（重试只会再吃一次 403） -->
    <div v-if="error" class="m-error-banner" role="alert">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <circle cx="12" cy="12" r="10" />
        <line x1="12" y1="8" x2="12" y2="12" />
        <line x1="12" y1="16" x2="12.01" y2="16" />
      </svg>
      <span class="m-error-text">{{ error }}</span>
      <button v-if="errorRetryable" type="button" class="m-error-retry" @click="loadStock()">重试</button>
    </div>

    <!-- 加载骨架 -->
    <template v-if="loading && !rows.length">
      <div v-for="i in 6" :key="'sk-' + i" class="m-skeleton">
        <div class="m-skel-line" />
        <div class="m-skel-line short" />
      </div>
    </template>

    <!-- 密集表格（一行 = PC 表格一行）+ 分页 -->
    <MStockTable
      v-else-if="rows.length"
      :rows="rows"
      :page="page"
      :total-pages="totalPages"
      @go-page="goPage"
    />

    <!-- 空态（有错误时只显示错误横幅，不与空态同屏） -->
    <div v-else-if="!error" class="m-empty">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <polyline points="21 8 21 21 3 21 3 8" />
        <rect x="1" y="3" width="22" height="5" rx="1" />
        <line x1="10" y1="12" x2="14" y2="12" />
      </svg>
      <p>{{ searchInput || (customer !== '全部') ? '未找到匹配库存' : '暂无库存数据' }}</p>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { stockApi } from '@/api'
import { showToast } from '@/composables/useToast'
import { getErrorStatus } from '@/types/errors'
import { isCanceledError } from '@/api/request'
import { useDebouncedRef } from '@/composables/useDebouncedRef'
import { useMobilePullRefresh } from '@/mobile/composables/useMobilePullRefresh'
import MStockStats from './components/MStockStats.vue'
import MStockTable from './components/MStockTable.vue'
import type { InventoryItem } from '@/types'

/**
 * 移动端库存汇总（/stock）：客户 × 产品库存明细，PC 式密集表格（MStockTable）。
 * 业务口径（订单数量/备货数量/总订单/库存结余的定义、0 留白规则）详见
 * MStockTable 头注释与 docs/ops/2026-12-01-mobile-hub-stock-plan-launch.md。
 * 交互要点：客户 chips 服务端筛选、300ms 防抖搜索、每页 20 条对齐后端
 * inventory 预热键；无头部（返回走浏览器右缘右滑），刷新走下拉。
 */
/** 与 PC InventoryTab 的 perPage=20 及后端启动预热键对齐 */
const PAGE_SIZE = 20

const rows = ref<InventoryItem[]>([])
const loading = ref(true)
/** 加载失败文案：与「暂无库存数据」区分，避免后端 500 被当成业务事实 */
const error = ref('')
/** 当前错误是否值得重试：403 重试只会再吃一次 403 */
const errorRetryable = ref(true)
const searchInput = ref('')
/** 300ms 防抖后才发请求（PC useDebouncedRef 同款，避免每次按键全量查询） */
const debouncedProduct = useDebouncedRef(computed(() => searchInput.value), 300)
const customer = ref('全部')
const page = ref(1)
const totalItems = ref(0)
const totalOrderQty = ref(0)
const totalStockinQty = ref(0)
const customers = ref<string[]>([])
// 请求序号：切筛选 / 搜索 / 翻页都会发新请求，旧响应后到不得覆盖新列表
let loadSeq = 0

const customerChips = computed(() => (customers.value.length ? ['全部', ...customers.value] : []))

const totalPages = computed(() => Math.max(1, Math.ceil(totalItems.value / PAGE_SIZE)))

async function loadStock() {
  const seq = ++loadSeq
  loading.value = true
  // 每次请求开始先清错误态：否则一次失败后，后续成功且结果为空时仍显示失败文案
  error.value = ''
  try {
    const res = await stockApi.inventory({
      page: page.value,
      per_page: PAGE_SIZE,
      customer: customer.value === '全部' ? undefined : customer.value || undefined,
      product: debouncedProduct.value || undefined,
    })
    if (seq !== loadSeq) return // 丢弃过期响应
    rows.value = res.data ?? []
    totalItems.value = res.total_items ?? 0
    totalOrderQty.value = res.total_order_quantity ?? 0
    totalStockinQty.value = res.total_stockin_quantity ?? 0
    customers.value = (res.all_customers ?? []) as string[]
  } catch (e: unknown) {
    if (seq !== loadSeq) return
    // 切路由会 abort 在途 GET：这不是失败，不能把失败态带到新页面
    if (isCanceledError(e)) return
    console.warn('[MStockView] load failed:', e)
    // 清空行但保留 totalItems——旧筛选的行不能顶着新 chips 展示，分页器不消失、可重试
    rows.value = []
    const status = getErrorStatus(e)
    errorRetryable.value = status !== 403
    error.value = status === 403 ? '无查看权限，请联系管理员' : '库存加载失败，请检查网络后重试'
    // 403 已由全局拦截器提示，不重复弹「请重试」自相矛盾
    if (status !== 403) showToast('库存加载失败，请重试', 'error')
  } finally {
    // 过期请求的 finally 不能关掉新请求的 loading
    if (seq === loadSeq) loading.value = false
  }
}

function clearSearch() {
  if (!searchInput.value) return
  searchInput.value = ''
}

function goPage(p: number) {
  if (p < 1 || p > totalPages.value || p === page.value) return
  page.value = p
  void loadStock()
  // 实际滚动容器是 .m-layout-content（100dvh + overflow-y:auto），scroll window 无效
  ;(document.querySelector('.m-layout-content') as HTMLElement | null)?.scrollTo({ top: 0 })
}

// 与 PC 同口径：任一筛选变化 → 回到第 1 页（防抖搜索在 debouncedProduct 上触发）
watch([customer, debouncedProduct], () => {
  page.value = 1
  void loadStock()
})

// 首屏加载（评审 High 回归：拆分时曾丢失本调用导致进页永久卡骨架屏）
onMounted(() => {
  void loadStock()
})

// 下拉刷新：静默更新（不清空现有行、不重置筛选，拉完即刷）
const { refreshing, pullDistance, pullStyle, pullText } = useMobilePullRefresh('.m-stock', async () => {
  error.value = ''
  await loadStock()
})
</script>

<style scoped>
.m-stock {
  min-height: 100%;
  background: #f5f5f7;
  padding: calc(var(--m-safe-top, 0px) + 12px) 12px calc(var(--m-safe-bottom, 0px) + 24px);
  box-sizing: border-box;
  transition: transform 0.25s var(--m-ease-out);
  will-change: transform;
}

.m-stock.m-pull-refreshing {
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

/* ---------- 搜索与筛选 ---------- */
.m-search {
  position: relative;
  display: flex;
  align-items: center;
  margin-top: 10px;
}
.m-search-icon {
  position: absolute;
  left: 12px;
  width: 16px;
  height: 16px;
  color: #86868b;
  pointer-events: none;
}
.m-search-input {
  width: 100%;
  height: 40px;
  padding: 0 36px;
  font-size: var(--m-font-body, 14px);
  font-family: inherit;
  color: #1d1d1f;
  background: #ffffff;
  border: 1px solid rgba(0, 0, 0, 0.06);
  border-radius: 12px;
  outline: none;
  box-sizing: border-box;
  -webkit-appearance: none;
}
.m-search-input::placeholder { color: #aeaeb2; }
.m-search-input:focus {
  border-color: var(--m-accent, #0071e3);
  box-shadow: 0 0 0 3px rgba(0, 113, 227, 0.12);
}
.m-search-clear {
  position: absolute;
  right: 8px;
  width: 24px;
  height: 24px;
  display: flex;
  align-items: center;
  justify-content: center;
  border: none;
  border-radius: 50%;
  background: #e5e5ea;
  color: #86868b;
  font-size: 16px;
  line-height: 1;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
}
/* 客户 chips：横向滑动，不换行（客户多时不挤爆版面） */
.m-custchips {
  display: flex;
  gap: 8px;
  margin-top: 10px;
  overflow-x: auto;
  padding-bottom: 2px;
  -webkit-overflow-scrolling: touch;
  scrollbar-width: none;
}
.m-custchips::-webkit-scrollbar { display: none; }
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
  flex-shrink: 0;
  -webkit-tap-highlight-color: transparent;
  transition: background 0.15s var(--m-ease-smooth), color 0.15s var(--m-ease-smooth);
}
.m-chip:active { transform: scale(0.96); }
.m-chip:focus-visible { outline: 2px solid var(--m-accent, #0071e3); outline-offset: 2px; }
.m-chip-on {
  color: #ffffff;
  background: var(--m-accent, #0071e3);
}

/* ---------- 错误横幅 ---------- */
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
  color: #aeaeb2;
}
.m-empty svg { width: 40px; height: 40px; opacity: 0.5; }
.m-empty p {
  margin: 10px 0 0;
  font-size: var(--m-font-body-sm, 13px);
  color: #86868b;
}

@media (prefers-reduced-motion: reduce) {
  .m-stock { transition: none; }
  .m-chip { transition: none; }
  .m-skel-line { animation: none; }
  .m-pull { transition: none; }
}
</style>
