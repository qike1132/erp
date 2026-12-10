<template>
  <div class="rp-filter-bar">
    <!-- 宽度必须走内联 style：UiSelect 根经 PopperRoot（reka-ui 里声明了 inheritAttrs: false
         且只 renderSlot 转发），class 能一路 attrs fallthrough 落到根 div，但 Vue 的 data-v
         下发链在这一层断开 —— `.rp-select[data-v-xxx]` 永远匹配不上，写在 scoped 里的
         .rp-select{width:180px} 一条都不生效（实测 2026-12-10）。
         **判据**：给子组件根加类再写 scoped 规则前，先确认该类能否与 [data-v] 同元素；
         不行就从本组件根用 :deep()，或像这里改内联 style（/product 同款做法）。 -->
    <UiSelect
      v-model="filters.customer"
      label="客户筛选"
      placeholder="全部客户"
      style="width: 180px; flex-shrink: 0"
      :options="customerOptions"
    />

    <div class="rp-field">
      <!-- 可访问名由 UiSearchInput 的 :aria-label="placeholder" 提供（该组件暂无 label prop）。
           placeholder 是字段值举例而非控件名，比 UiInput 的显式 label 弱一档；
           若后续 UiSearchInput 补上 label prop，这里应切过去。 -->
      <UiSearchInput
        v-model="filters.product"
        placeholder="产品名 / SKU / 订单号"
        @search="emit('search')"
      />
    </div>

    <button class="rp-btn rp-btn-primary" aria-label="查询" @click="emit('search')">查询</button>
    <button class="rp-btn" aria-label="重置" @click="emit('reset')">重置</button>
    <button class="rp-btn rp-btn-export" aria-label="导出" @click="emit('export')">
      <FontAwesomeIcon icon="file-excel" aria-hidden="true" />导出 Excel
    </button>
  </div>
</template>

<script setup lang="ts">
/**
 * ReportFilterBar.vue — 报表筛选与动作（嵌在单行工具条里）
 *
 * 控件一律用系统组件（UiSelect / UiSearchInput），按钮用工具条规格的自绘类。
 * 2026-12-09 修正（三项视觉问题）：
 *   1. 关键词框由 UiInput 换成 UiSearchInput —— 列表页搜索框的统一口径
 *      （/stock、/product、/purchase-plan、/production、/case、/finished-stock 共 8 处），
 *      带右侧搜索图标与一键清空。
 *   2. 三个按钮不再用 UiButton（primary/success 自带渐变 + 阴影 + 14px 圆角，
 *      是表单/弹窗体系），改用工具条规格：32px / 12px 字 / 9px 圆角 / 无阴影，
 *      与 /purchase 的 .pc-btn、/stock 的 .sk-export-btn 同一密度。
 *   3. 导出按钮跟随系统既有样式（白底 + success-200 描边 + file-excel 图标），
 *      与 /stock、/material、/finished-stock 三处导出按钮完全一致。
 *
 * 布局注意：**不要**给本容器加 flex:1、也不要给「查询」加 margin-left:auto。
 * 二者组合会让 auto 外边距吃掉剩余空间、把按钮挤到下一行（1440 屏实测两行）；
 * 右侧定位交给 .rp-toolbar 的 justify-content: space-between。
 */
import UiSelect from '@/components/ui/UiSelect.vue'
import UiSearchInput from '@/components/ui/UiSearchInput.vue'

defineProps<{
  customerOptions: { value: string; label: string }[]
}>()

// 显式双向绑定：父组件 v-model:filters 传入，筛选条件就地编辑
const filters = defineModel<{ customer: string; product: string }>('filters', { required: true })

const emit = defineEmits<{
  'search': []
  'reset': []
  'export': []
}>()
</script>

<style scoped>
.rp-filter-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  flex-wrap: wrap;
}

/* UiSearchInput 根节点是 w-full（表单里占满一行的写法），放进工具条需给定宽度。
   220px 与原先 UiInput 的 220px 一致；1440 屏下与 tab 组同行刚好放得下。 */
.rp-field {
  width: 220px;
  flex-shrink: 0;
}

/* UiSelect 默认 16px 字 + 10px 上下内边距，实际渲染 48px；与 44px 的搜索框并排会参差。
   按 /product 的既有做法显式定高 + line-height:1 对齐（ProductTable.vue:219）。
   字号/底色仍对齐系统输入控件的共同口径（14px / slate-50），不回归 16px/白底。
   ⚠️ 必须从 .rp-filter-bar（本组件根，带 data-v）出发用 :deep() 穿透到 UiSelect 内部；
   不能把起点换成 UiSelect 根上的类 —— 该根的 data-v 已被 PopperRoot 断掉（见模板注释）。 */
.rp-filter-bar :deep(.ui-select-input) {
  height: 44px;
  min-height: 44px;
  padding: 0 2.5rem 0 1rem;
  font-size: var(--fs-body-sm);
  line-height: 1;
  background: var(--color-slate-50);
}

/* 工具条按钮：32px / 12px 字 / 9px 圆角 / 无阴影。
   显式 height + line-height:1 —— 主按钮与导出按钮的描边宽度不同（2px / 1.5px），
   靠 padding 撑高会差 1~2px；显式定高是 /product 对齐控件的既有做法。 */
.rp-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  flex-shrink: 0;
  height: 32px;
  padding: 0 14px;
  border: 2px solid var(--color-border);
  border-radius: 9px;
  background: var(--color-surface-card);
  font-family: inherit;
  font-size: var(--fs-caption);
  font-weight: 600;
  line-height: 1;
  color: var(--color-text-secondary);
  white-space: nowrap;
  cursor: pointer;
  box-sizing: border-box;
  transition: background 0.2s ease, border-color 0.2s ease, color 0.2s ease;
}
.rp-btn:hover {
  background: var(--color-primary-50);
  border-color: var(--color-primary-300);
  color: var(--color-primary-600);
}

/* 主按钮：渐变主色（沿用系统 --gradient-primary），无阴影、不上浮 */
.rp-btn-primary {
  background: var(--gradient-primary);
  border-color: transparent;
  color: white;
}
.rp-btn-primary:hover {
  background: linear-gradient(135deg, var(--color-primary-600), var(--color-primary-700));
  border-color: transparent;
  color: white;
}

/* 导出按钮：跟随系统既有样式（/stock .sk-export-btn、/material .mr-export-btn、
   /finished-stock .fs-export-btn 三处一致）：白底 + success-200 描边 + success-600 文字 */
.rp-btn-export {
  border-width: 1.5px;
  border-color: var(--color-success-200);
  color: var(--color-success-600);
}
.rp-btn-export:hover {
  background: var(--color-success-50);
  border-color: var(--color-success-500);
  color: var(--color-success-600);
}
</style>
