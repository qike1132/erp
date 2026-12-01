<template>
  <div class="m-layout">
    <div class="m-layout-content">
      <router-view />
    </div>
  </div>
</template>

<script setup lang="ts">
// 2026-12-01：底部 TabBar 与「我的」页已移除，移动端由 /dashboard 图标网格直达各子页。
</script>

<style scoped>
.m-layout {
  display: flex;
  flex-direction: column;
  height: 100vh;
  height: 100dvh;
  overflow: hidden;
  background: var(--m-bg-deep);
}

.m-layout-content {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  -webkit-overflow-scrolling: touch;
}
</style>
