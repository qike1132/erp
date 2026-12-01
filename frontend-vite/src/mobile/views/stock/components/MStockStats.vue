<template>
  <!-- 三格汇总：口径与 PC InventoryStatRow 一致（订单数量/备货数量/总订单） -->
  <div class="m-statrow">
    <div class="m-stat">
      <span class="m-stat-top"><i class="m-dot" aria-hidden="true" /><span class="m-stat-label">订单数量</span></span>
      <b class="m-stat-val">{{ formatNumber(totalOrderQty) }}</b>
    </div>
    <div class="m-stat">
      <span class="m-stat-top"><i class="m-dot m-dot-green" aria-hidden="true" /><span class="m-stat-label">备货数量</span></span>
      <b class="m-stat-val">{{ formatNumber(totalStockinQty) }}</b>
    </div>
    <div class="m-stat">
      <span class="m-stat-top"><i class="m-dot m-dot-info" aria-hidden="true" /><span class="m-stat-label">总订单</span></span>
      <b class="m-stat-val">{{ formatNumber(totalOrderQty + totalStockinQty) }}</b>
    </div>
  </div>
</template>

<script setup lang="ts">
import { formatNumber } from '@/utils/format'

/** 库存页头部三格汇总（PC InventoryStatRow 的移动形态，圆点色 primary/success/info 同款） */
defineProps<{
  totalOrderQty: number
  totalStockinQty: number
}>()
</script>

<style scoped>
.m-statrow {
  display: flex;
  align-items: stretch;
  padding: 10px 4px;
  background: rgba(255, 255, 255, 0.9);
  border-radius: 12px;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.03);
}
.m-stat {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 0 12px;
  min-width: 0;
}
.m-stat + .m-stat {
  border-left: 0.5px solid rgba(60, 60, 67, 0.18);
}
.m-stat-top {
  display: flex;
  align-items: center;
  gap: 5px;
}
.m-dot {
  width: 6px;
  height: 6px;
  border-radius: 2px;
  flex-shrink: 0;
  background: var(--color-primary-500, #3b82f6);
}
.m-dot-green { background: var(--color-success-500, #22c55e); }
.m-dot-info { background: var(--color-info-500, #0ea5e9); }
.m-stat-label {
  font-size: var(--m-font-label-xs, 11px);
  font-weight: 500;
  color: #86868b;
  white-space: nowrap;
}
.m-stat-val {
  font-size: 17px;
  font-weight: 700;
  color: #1d1d1f;
  line-height: 1.2;
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}
</style>
