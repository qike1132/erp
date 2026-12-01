<template>
  <!-- 工厂筛选吸顶条（月份选择已融合进月历卡头）：本地拆分，切换零延迟；
       当月无工厂数据（rows 为空，chips 仅「全部」）时整条不渲染，由页面根节点补安全区顶距 -->
  <div v-if="chips.length > 1" class="m-topbar" :class="{ 'is-stuck': isStuck }">
    <div class="m-fchips" role="tablist" aria-label="工厂筛选">
      <button
        v-for="chip in chips"
        :key="chip.value"
        type="button"
        class="m-chip"
        :class="{ 'm-chip-on': factory === chip.value }"
        role="tab"
        :aria-selected="factory === chip.value"
        @click="emit('update:factory', chip.value)"
      >{{ chip.label }}</button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'

/** 工厂筛选吸顶条：滚动超过 2px 时补底部描边（滚动容器与下拉刷新同一查找口径） */
defineProps<{
  chips: { value: string; label: string }[]
  factory: string
}>()

const emit = defineEmits<{
  'update:factory': [value: string]
}>()

const isStuck = ref(false)
let scrollEl: HTMLElement | null = null
function onScroll() {
  isStuck.value = (scrollEl?.scrollTop ?? 0) > 2
}
onMounted(() => {
  scrollEl = document.querySelector('.m-layout-content')
  if (scrollEl) scrollEl.addEventListener('scroll', onScroll, { passive: true })
})
onUnmounted(() => {
  if (scrollEl) scrollEl.removeEventListener('scroll', onScroll)
})
</script>

<style scoped>
.m-topbar {
  position: sticky;
  top: 0;
  z-index: 10;
  margin: 0 -16px;
  padding: calc(var(--m-safe-top, 0px) + 8px) 16px 8px;
  background: rgba(245, 245, 247, 0.86);
  -webkit-backdrop-filter: blur(20px) saturate(180%);
  backdrop-filter: blur(20px) saturate(180%);
  border-bottom: 0.5px solid transparent;
  transition: border-color 0.2s ease;
}
.m-topbar.is-stuck { border-bottom-color: rgba(60, 60, 67, 0.18); }

.m-fchips {
  display: flex;
  flex-wrap: nowrap;
  gap: 8px;
  margin-top: 6px;
  overflow-x: auto;
  padding-bottom: 2px;
  scrollbar-width: none;
  -webkit-overflow-scrolling: touch;
}
.m-fchips::-webkit-scrollbar { display: none; }
.m-chip {
  min-height: 40px;
  display: inline-flex;
  align-items: center;
  padding: 0 16px;
  font-size: var(--m-font-body-sm, 13px);
  font-weight: 500;
  font-family: inherit;
  color: var(--m-text-body, #3a3a3c);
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

@media (prefers-reduced-motion: reduce) {
  .m-chip, .m-topbar { transition: none; }
}
</style>
