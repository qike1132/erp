<template>
  <div class="sp-sku-wrap">
    <table class="sp-sku-table">
      <colgroup>
        <col class="c-cust" /><col class="c-factory" /><col class="c-prod" /><col class="c-code" />
        <col class="c-num" /><col class="c-num" /><col class="c-num" /><col class="c-prog" />
      </colgroup>
      <thead>
        <tr class="sp-th-group">
          <th class="th-cust" rowspan="2">客户名称</th>
          <th class="th-factory" rowspan="2">工厂</th>
          <th class="th-prod" rowspan="2">产品名称</th>
          <th class="th-code" rowspan="2">商品条码</th>
          <th class="th-group-qty" colspan="3">数量（件）</th>
          <th class="th-prog" rowspan="2">进度</th>
        </tr>
        <tr>
          <!-- 2026-12-04 审核 F3：排序入口必须是真 button（th 上的 @click 键盘不可达），
               aria-sort 仍留在 th 上（这是 ARIA 规范要求的位置）。 -->
          <th
            v-for="col in SORT_COLS"
            :key="col.key"
            class="th-num th-sortable"
            :aria-sort="sortField === col.key ? (sortDir === 'asc' ? 'ascending' : 'descending') : 'none'"
          >
            <button type="button" class="th-sort-btn" @click="emit('toggle-sort', col.key)">
              {{ col.label }}
              <FontAwesomeIcon
                v-if="sortField === col.key"
                :icon="sortDir === 'asc' ? 'sort-up' : 'sort-down'"
                aria-hidden="true"
              />
              <FontAwesomeIcon v-else icon="sort" class="th-sort-muted" aria-hidden="true" />
            </button>
          </th>
        </tr>
      </thead>
      <tbody>
        <!-- 行本身可聚焦 + Enter/Space 打开详情（F3：原先只有 @click，键盘用户无法展开） -->
        <tr
          v-for="s in rows"
          :key="`${s.customer_name}|${s.product_name}`"
          class="sp-row-clickable"
          tabindex="0"
          @click="emit('open-detail', { barcode: s.barcode, name: s.product_name, customer: s.customer_name })"
          @keydown.enter="emit('open-detail', { barcode: s.barcode, name: s.product_name, customer: s.customer_name })"
          @keydown.space.prevent="emit('open-detail', { barcode: s.barcode, name: s.product_name, customer: s.customer_name })"
        >
          <td class="td-cust">{{ s.customer_name }}</td>
          <td class="td-factory"><span class="sp-fb" :class="`fb-${factoryTone(s.factory)}`">{{ s.factory || '未标注' }}</span></td>
          <td class="td-prod"><span class="sp-prod">{{ s.product_name }}</span></td>
          <td class="td-code"><span class="sp-code">{{ s.barcode }}</span></td>
          <td class="td-num num">{{ fmt(s.plan_qty) }}</td>
          <td class="td-num num" :class="producedCls(s)">{{ fmt(s.produced_qty) }}</td>
          <td class="td-num num" :class="s.remain_qty > 0 ? 'td-remain' : ''">{{ fmt(s.remain_qty) }}</td>
          <td class="td-prog">
            <div class="sp-prog">
              <div class="sp-prog-meter"><i :class="progCls(s._pct)" :style="{ width: s._pct + '%' }" /></div>
              <span class="sp-prog-v num">{{ s._pct }}%</span>
            </div>
          </td>
        </tr>
      </tbody>
    </table>

    <UiPagination
      v-if="totalPages > 1"
      :current-page="page"
      :total-pages="totalPages"
      :total-items="totalItems"
      @update:current-page="emit('update:page', $event)"
    />
  </div>
</template>

<script setup lang="ts">
// SKU 月度统计表 —— 从 PurchasePlanMonthlySummary 抽出（原文件加 chips 与分布面板后会破 400 行门禁）。
// 排序/分页/筛选仍由 useSkuSummary 掌管，这里只负责渲染与事件上传。
import UiPagination from '@/components/ui/UiPagination.vue'
import { factoryTone } from './factoryMeta'
import type { SkuRow } from './types'
import { formatNumber as fmt } from '@/utils/format' // L-15（2026-11-21 审计）：删除 8 处各自为政的本地 fmt，统一千分位口径

defineProps<{
  rows: SkuRow[]
  sortField: string
  sortDir: 'asc' | 'desc'
  page: number
  totalPages: number
  totalItems: number
}>()

const emit = defineEmits<{
  'toggle-sort': [field: string]
  'open-detail': [payload: { barcode: string; name: string; customer: string }]
  'update:page': [value: number]
}>()

/** 可排序的三个数字列；字段名与 useSkuSummary 的 fieldMap 对齐 */
const SORT_COLS = [
  { key: 'plan', label: '计划数量' },
  { key: 'produced', label: '已生产' },
  { key: 'remain', label: '待生产' },
] as const


/** 一件未生产点红、产完点绿、产了部分点琥珀 —— 只判「是否为 0」会把「只产了一点点」也显示成完成 */
function producedCls(s: SkuRow): string {
  if (Number(s.produced_qty || 0) <= 0) return 'td-zero'
  if (Number(s.produced_qty || 0) >= Number(s.plan_qty || 0)) return 'td-done'
  return 'td-part'
}

function progCls(pct: number): string {
  if (pct <= 0) return 'prog-r'
  if (pct < 100) return 'prog-a'
  return 'prog-g'
}
</script>

<style scoped lang="scss">
.sp-sku-wrap {
  border-top: 1px solid var(--color-border-light, #e2e8f0);
}

.sp-sku-table {
  width: 100%;
  border-collapse: collapse;
}

.sp-sku-table thead {
  position: sticky;
  top: 0;
  z-index: 2;
  background: var(--color-slate-50, #f8fafc);
}

.sp-sku-table th {
  padding: 10px 14px;
  font-size: var(--fs-caption);
  font-weight: 600;
  letter-spacing: 0.04em;
  color: var(--color-text-secondary, #475569);
  border-bottom: 2px solid var(--color-border-light, #e2e8f0);
  text-align: left;
  white-space: nowrap;
}

.sp-sku-table td {
  padding: 9px 14px;
  font-size: var(--fs-body-sm);
  color: var(--color-text);
  border-bottom: 1px solid var(--color-border-light, #e2e8f0);
  transition: background 0.2s ease;
}

.sp-sku-table tbody tr {
  cursor: pointer;
}

/* 斑马纹：偶数行淡底。必须写在 hover 之前——两条选择器同权重（0,3,3），
   靠声明顺序决出胜负，hover 在后才能盖过斑马纹。 */
.sp-sku-table tbody tr:nth-child(even) td {
  background: var(--color-slate-50, #f8fafc);
}

.sp-sku-table tbody tr:hover td {
  background: var(--color-primary-50);
}

/* 列分组层：「数量（件）」跨三列居中，底色比表头略深以示分组。
   权重 (0,3,0) > 上方 `.sp-sku-table th` (0,2,1)，可覆盖其 text-align: left。 */
.sp-th-group .th-group-qty {
  text-align: center;
  background: var(--color-slate-100, #f1f5f9);
}

/* 数字列右对齐：左对齐时位数不同的数量无法纵向比大小。
   必须带 .sp-sku-table 前缀：否则 `.th-num`（0,2,0）会被上方
   `.sp-sku-table th { text-align: left }`（0,2,1）覆盖，
   导致数字列表头左对齐、与右对齐的数字内容错位。 */
.sp-sku-table .th-num,
.sp-sku-table .td-num {
  text-align: right;
}

.td-zero { color: var(--color-danger-600); font-weight: 700; }
.td-part { color: var(--color-warning-600); font-weight: 700; }
.td-done { color: var(--color-success-600); font-weight: 700; }
.td-remain { color: var(--color-warning-600); font-weight: 700; }

/* 工厂徽章：东莞主色 / 湖北紫 / 其余中性 */
.sp-fb {
  display: inline-block;
  padding: 1px 8px;
  border-radius: 10px;
  font-size: var(--fs-caption);
  font-weight: 700;
  white-space: nowrap;
}

.fb-dg { background: var(--color-primary-50, #eff5ff); color: var(--color-primary-700, #2d5ab8); }
.fb-hb { background: var(--color-purple-50, #f5f3ff); color: var(--color-purple-700, #6d28d9); }
.fb-other { background: var(--color-slate-100, #f1f5f9); color: var(--color-text-muted, #64748b); }

.th-sortable {
  cursor: pointer;
  user-select: none;
}

.th-sortable:hover {
  color: var(--color-primary-500);
}

/* F3：排序按钮铺满单元格，视觉与原「整格可点」一致，但键盘可聚焦、可激活 */
.th-sort-btn {
  display: inline-flex;
  align-items: center;
  justify-content: flex-end;
  gap: 4px;
  width: 100%;
  padding: 0;
  border: 0;
  background: transparent;
  font: inherit;
  color: inherit;
  cursor: pointer;
}

.th-sort-btn:focus-visible,
.sp-row-clickable:focus-visible {
  outline: 2px solid var(--color-primary-500);
  outline-offset: -2px;
}

.sp-row-clickable {
  cursor: pointer;
}


.th-sort-muted {
  opacity: 0.25;
}

.th-cust, .td-cust { width: 17%; }
.th-prod, .td-prod { width: 24%; }
.th-code, .td-code { width: 15%; }
.th-prog, .td-prog { width: 16%; }

.td-cust {
  font-weight: 600;
}

.sp-prod {
  font-weight: 600;
  color: var(--color-text);
}

.sp-code {
  font-family: var(--font-mono);
  font-size: var(--fs-caption);
  color: var(--color-text-muted, #94a3b8);
  letter-spacing: 0.03em;
}

.sp-prog {
  display: flex;
  align-items: center;
  gap: 10px;
}

.sp-prog-meter {
  flex: 1;
  min-width: 0;
  max-width: 120px;
  height: 6px;
  border-radius: 3px;
  background: #edf0f6;
  overflow: hidden;
}

.sp-prog-meter > i {
  display: block;
  height: 100%;
  border-radius: 3px;
}

.prog-r { background: var(--color-danger-500, #ea5455); }
.prog-a { background: var(--color-warning-500, #ff9f43); }
.prog-g { background: var(--color-success-500, #28c76f); }

.sp-prog-v {
  font-size: var(--fs-caption);
  font-weight: 700;
  color: var(--color-text-muted, #8c96ad);
  min-width: 32px;
}
</style>
