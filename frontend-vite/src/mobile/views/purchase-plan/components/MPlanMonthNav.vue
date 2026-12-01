<template>
  <!-- 月份切换（‹ 2026年12月 ›）：月历卡头 / 空态 / 错误态 / 骨架态共用，
       保证任何状态下都能切月（空月不再成为死路） -->
  <div class="vc-monthnav">
    <button type="button" class="vc-month-btn" aria-label="上个月" @click="emit('prev')">‹</button>
    <span class="m-month-label">{{ y }}年{{ m }}月</span>
    <button type="button" class="vc-month-btn" aria-label="下个月" @click="emit('next')">›</button>
  </div>
</template>

<script setup lang="ts">
defineProps<{
  y: number
  m: number
}>()

const emit = defineEmits<{
  prev: []
  next: []
}>()
</script>

<style scoped>
.vc-monthnav {
  display: flex;
  align-items: center;
  gap: 4px;
}
.vc-month-btn {
  width: 40px;
  height: 40px;
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  border: none;
  border-radius: 10px;
  background: transparent;
  color: var(--m-accent, #0071e3);
  font-size: 22px;
  line-height: 1;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
}
.vc-month-btn:active { transform: scale(0.92); }
.vc-month-btn:focus-visible { outline: 2px solid var(--m-accent, #0071e3); outline-offset: 2px; }
.m-month-label {
  font-size: var(--m-font-title, 16px);
  font-weight: 700;
  color: var(--m-text-primary, #1d1d1f);
  font-variant-numeric: tabular-nums;
  min-width: 96px;
  text-align: center;
}
</style>
