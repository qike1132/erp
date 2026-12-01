<template>
  <!-- 两行吸顶头部（设计稿 V-C，用户已确认）：月份切换 + 工厂 chips -->
  <div class="m-topbar" :class="{ 'is-stuck': isStuck }">
    <div class="m-monthnav">
      <button type="button" class="m-month-btn" aria-label="上个月" @click="emit('prev')">‹</button>
      <span class="m-month-label">{{ y }}年{{ m }}月</span>
      <button type="button" class="m-month-btn" aria-label="下个月" @click="emit('next')">›</button>
    </div>
    <!-- 工厂筛选（本地拆分，切换零延迟） -->
    <div v-if="chips.length > 1" class="m-fchips" role="tablist" aria-label="工厂筛选">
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

/** 吸顶头部：滚动超过 2px 时补底部描边（滚动容器与下拉刷新同一查找口径） */
defineProps<{
  y: number
  m: number
  chips: { value: string; label: string }[]
  factory: string
}>()

const emit = defineEmits<{
  prev: []
  next: []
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

.m-monthnav {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 16px;
}
.m-month-btn {
  width: 40px;
  height: 40px;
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
  color: var(--m-text-primary, #1d1d1f);
  font-variant-numeric: tabular-nums;
  min-width: 96px;
  text-align: center;
}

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
  .m-chip, .m-month-btn, .m-topbar { transition: none; }
}
</style>
