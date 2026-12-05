<template>
  <!-- 备注行内编辑：默认显示文本（空则虚位），点击变输入框，回车/保存按钮提交，Esc 取消 -->
  <div class="fr-cell">
    <template v-if="editing">
      <input
        ref="inputRef"
        v-model="draft"
        class="fr-input"
        placeholder="点击填写备注"
        autocomplete="off"
        @keydown.enter="onEnter"
        @keydown.esc="onEsc"
      />
      <span v-if="saving" class="fr-saving">保存中…</span>
      <template v-else>
        <button class="fr-ok" @click="emit('save', draft)">保存</button>
        <button class="fr-cancel" @click="cancel">取消</button>
      </template>
    </template>
    <!-- 2026-12-04 审核 B1：无写权限时只读展示，不渲染可点入口
         （否则点了必定 403）。权限判断放在本组件内，父组件无需感知。 -->
    <span v-else-if="!canEdit" class="fr-readonly">{{ remark || '—' }}</span>
    <button v-else class="fr-view" @click="startEdit">{{ remark || '点击填写' }}</button>
  </div>
</template>

<script setup lang="ts">
/**
 * FinishedStockRemarkCell.vue — 成品库存页「备注」单元格（行内可编辑）。
 *
 * 从 FinishedStockView 抽出：编辑态/草稿/保存中都在本组件内维护，父级只关心
 * save 事件（拿到最终文本）。父级按 row-key 控制哪一行在编辑（editing）。
 */
import { computed, nextTick, ref, watch } from 'vue'
import { useAuthStore } from '@/stores/auth'

const props = defineProps<{
  /** 当前行备注（已保存值） */
  remark: string
  /** 本行是否处于编辑态（父级按 row-key 控制，保证同时只有一行在编辑） */
  editing: boolean
  /** 保存中（禁用重复提交） */
  saving: boolean
}>()

const emit = defineEmits<{
  /** 开始编辑（父级据此把 editingKey 指向本行） */
  'start': []
  /** 取消编辑（父级清 editingKey） */
  'cancel': []
  /** 保存：参数为最终文本 */
  'save': [text: string]
}>()

const draft = ref(props.remark || '')
const inputRef = ref<HTMLInputElement | null>(null)

/**
 * B1（2026-12-04 审核）：备注写权限。
 *
 * 后端 `PUT /finished-stock/remark` 已改用 `stockin_manage` 或独立的
 * `finished_stock_remark_manage`；只读导航码（stock_view / finished_stock_view）
 * 不再有权写入。这里与之保持一致：无写权限时渲染只读文本，不给出「点了必 403」的假入口。
 *
 * 为什么用 try 兜底为 true：本组件是叶子组件，也被单测/独立场景直接 mount，
 * 那时没有活跃的 Pinia 实例，`useAuthStore()` 会抛错。此处只决定「渲染不渲染入口」，
 * **真正的权限由后端强制**（无权限调用 upsert_remark 必 403），所以退化为「渲染入口」
 * 不构成越权，只是回到改造前的观感。
 */
const canEdit = computed(() => {
  try {
    return useAuthStore().hasAnyPermission(['stockin_manage', 'finished_stock_remark_manage'])
  } catch {
    return true
  }
})

// 进入编辑态时用最新已存值重置草稿；退出时丢弃（取消语义）。
watch(() => props.editing, (on) => {
  if (on) {
    draft.value = props.remark || ''
    // 自动聚焦：原按钮被移除后焦点会落回文档，不聚焦的话用户得再点一次输入框
    nextTick(() => inputRef.value?.focus())
  }
})

function startEdit() {
  emit('start')
}

function cancel() {
  emit('cancel')
}

/**
 * 2026-10-17 审计 AUD-17：中文输入法选词回车会触发 keyup.enter ——
 * Vue 的按键修饰符不过滤 IME 组合态，导致备注被存成半截拼音串。
 * keydown 在组合期 isComposing=true（部分浏览器 keyCode=229），此时必须忽略。
 */
function onEnter(e: KeyboardEvent) {
  if (e.isComposing || e.keyCode === 229) return
  emit('save', draft.value)
}

function onEsc(e: KeyboardEvent) {
  if (e.isComposing || e.keyCode === 229) return
  cancel()
}
</script>

<style scoped>
.fr-cell { display: flex; align-items: center; gap: 6px; min-width: 0; }
.fr-readonly { flex: 1; min-width: 0; padding: 4px 8px; font-size: var(--fs-caption); color: var(--color-text-secondary); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fr-view {
  flex: 1; min-width: 0; text-align: left; padding: 4px 8px; border: 1px solid transparent;
  border-radius: 8px; background: transparent; font-family: inherit; font-size: var(--fs-caption);
  color: var(--color-text); cursor: text; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.fr-view:hover { border-color: var(--color-border); background: var(--color-surface); }
.fr-input {
  flex: 1; min-width: 0; padding: 4px 8px; border: 1.5px solid var(--color-primary-500);
  border-radius: 8px; font-family: inherit; font-size: var(--fs-caption); color: var(--color-text);
  background: var(--color-surface-card); outline: none;
}
.fr-input::placeholder { color: var(--color-text-placeholder); }
.fr-ok, .fr-cancel {
  flex-shrink: 0; padding: 4px 10px; border-radius: 8px; font-size: var(--fs-caption); font-weight: 600;
  font-family: inherit; cursor: pointer; white-space: nowrap;
}
.fr-ok { border: 1.5px solid var(--color-primary-600); background: var(--color-primary-600); color: var(--color-text-inverse); }
.fr-cancel { border: 1.5px solid var(--color-border); background: var(--color-surface-card); color: var(--color-text-secondary); }
.fr-saving { flex-shrink: 0; font-size: var(--fs-caption); color: var(--color-text-muted); white-space: nowrap; }
</style>
