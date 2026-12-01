<template>
  <!-- 紧凑 KPI 条（设计稿 V-C）：主数字 24/800，峰值在月历与 meta 文案中标记 -->
  <div class="m-kpi-slim">
    <div class="ks-main">
      <span class="ks-label">本月计划</span>
      <span class="ks-hero"><b>{{ formatNumber(planQty) }}</b><i>件</i></span>
      <span class="ks-right"><span class="ks-label">已产</span><b>{{ monthPct }}%</b></span>
    </div>
    <div class="ks-meta">{{ meta }}</div>
  </div>
</template>

<script setup lang="ts">
import { formatNumber } from '@/utils/format'

defineProps<{
  /** 本月计划总件数 */
  planQty: number
  /** 按件数加权的月度已产百分比 */
  monthPct: number
  /** 一行 meta：N 个排产日 · M 客户 · 峰值 X日 Y 件 */
  meta: string
}>()
</script>

<style scoped>
.m-kpi-slim {
  margin-top: 10px;
  background: #ffffff;
  border-radius: 16px;
  border: 0.5px solid rgba(0, 0, 0, 0.04);
  box-shadow: var(--m-shadow-soft, 0 1px 2px rgba(0, 0, 0, 0.03));
  padding: 12px 16px 10px;
}
.ks-main { display: flex; align-items: baseline; gap: 8px; }
.ks-label {
  font-size: var(--m-font-label-xs, 11px);
  font-weight: 500;
  color: var(--m-text-secondary, #86868b);
  white-space: nowrap;
}
.ks-hero {
  display: flex;
  align-items: baseline;
  gap: 2px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.ks-hero b {
  font-size: 24px;
  font-weight: 800;
  letter-spacing: -0.5px;
  line-height: 1.15;
  color: var(--m-text-primary, #1d1d1f);
}
.ks-hero i {
  font-style: normal;
  font-size: var(--m-font-label-xs, 11px);
  font-weight: 500;
  color: var(--m-text-secondary, #86868b);
}
.ks-right {
  margin-left: auto;
  display: flex;
  align-items: baseline;
  gap: 4px;
  white-space: nowrap;
}
.ks-right b {
  font-size: 15px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  color: var(--m-text-primary, #1d1d1f);
}
.ks-meta {
  margin-top: 4px;
  font-size: var(--m-font-label-xs, 11px);
  color: var(--m-text-secondary, #86868b);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
</style>
