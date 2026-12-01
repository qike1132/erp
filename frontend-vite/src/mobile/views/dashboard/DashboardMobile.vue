<template>
  <div class="m-hub">
    <!-- 顶部环境光（与 MLoginView 同系 Apple 轻氛围） -->
    <div class="m-hub-ambient" aria-hidden="true" />

    <!-- 顶部：产品名 Large Title + 当前登录用户 -->
    <header class="m-hub-header">
      <div class="m-hub-heading">
        <h1 class="m-hub-title">{{ APP_NAME }}</h1>
        <p class="m-hub-meta">
          <span>{{ todayLabel }}</span>
          <span class="m-hub-sep" aria-hidden="true">·</span>
          <span>{{ userDisplayName }}</span>
        </p>
      </div>
      <button
        ref="avatarBtnRef"
        type="button"
        class="m-hub-avatar-btn"
        aria-haspopup="dialog"
        :aria-expanded="sheetOpen ? 'true' : 'false'"
        aria-label="账户菜单"
        @click="toggleSheet"
      >
        <span class="m-hub-avatar" :aria-hidden="true">{{ userInitial }}</span>
      </button>
    </header>

    <!-- 通栏功能入口（后续新模块在此追加同款入口卡即可，不放占位假图标） -->
    <section class="m-hub-section" aria-label="功能入口">
      <div class="m-hub-entries" data-testid="mobile-hub-entries">
        <button
          v-for="entry in visibleEntries"
          :key="entry.key"
          type="button"
          class="m-hub-entry"
          :data-hub-key="entry.key"
          :aria-label="entry.ariaLabel"
          @click="handleEntryClick(entry.key)"
        >
          <span :class="['m-hub-entry-icon', `m-hub-entry-icon--${entry.tone}`]" aria-hidden="true">
            <!-- 概览：四宫格仪表盘 -->
            <svg
              v-if="entry.key === 'overview'"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="2"
              stroke-linecap="round"
              stroke-linejoin="round"
            >
              <rect x="3" y="3" width="7" height="7" rx="1.5" />
              <rect x="14" y="3" width="7" height="7" rx="1.5" />
              <rect x="3" y="14" width="7" height="7" rx="1.5" />
              <rect x="14" y="14" width="7" height="7" rx="1.5" />
            </svg>
            <!-- 库存：储物箱 -->
            <svg
              v-else-if="entry.key === 'stock'"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="2"
              stroke-linecap="round"
              stroke-linejoin="round"
            >
              <polyline points="21 8 21 21 3 21 3 8" />
              <rect x="1" y="3" width="22" height="5" rx="1" />
              <line x1="10" y1="12" x2="14" y2="12" />
            </svg>
            <!-- 采购计划：日历 -->
            <svg
              v-else-if="entry.key === 'plan'"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="2"
              stroke-linecap="round"
              stroke-linejoin="round"
            >
              <rect x="3" y="4" width="18" height="18" rx="2" />
              <line x1="16" y1="2" x2="16" y2="6" />
              <line x1="8" y1="2" x2="8" y2="6" />
              <line x1="3" y1="10" x2="21" y2="10" />
            </svg>
          </span>
          <span class="m-hub-entry-body">
            <span class="m-hub-entry-title">{{ entry.label }}</span>
            <span class="m-hub-entry-sub">{{ entry.subtitle }}</span>
          </span>
          <svg class="m-hub-entry-chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <polyline points="9 18 15 12 9 6" />
          </svg>
        </button>
      </div>
    </section>

    <footer class="m-hub-footer">
      <span>{{ APP_NAME }} {{ APP_VERSION }}</span>
    </footer>

    <!-- 账户操作表（点击头像呼出）：注销入口收在这里，与功能入口拉开破坏性操作的权重 -->
    <div
      class="m-sheet-backdrop"
      :class="{ 'm-sheet-open': sheetOpen }"
      aria-hidden="true"
      @click="closeSheet"
    />
    <div
      class="m-sheet"
      :class="{ 'm-sheet-open': sheetOpen }"
      role="dialog"
      aria-modal="true"
      aria-label="账户操作"
      :inert="!sheetOpen"
      @keydown.esc="closeSheet"
    >
      <div class="m-sheet-group">
        <div class="m-sheet-user">
          <span class="m-sheet-avatar" aria-hidden="true">{{ userInitial }}</span>
          <span class="m-sheet-name">{{ userDisplayName }}</span>
          <span class="m-sheet-role">{{ userRoleLabel }}</span>
        </div>
        <button
          type="button"
          class="m-sheet-item m-sheet-item--danger"
          data-hub-key="logout"
          :disabled="loggingOut"
          @click="onLogout"
        >
          {{ loggingOut ? '退出中…' : '退出登录' }}
        </button>
      </div>
      <div class="m-sheet-group">
        <button
          ref="cancelBtnRef"
          type="button"
          class="m-sheet-item m-sheet-item--bold"
          @click="closeSheet"
        >
          取消
        </button>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { useRouter } from 'vue-router'
import { APP_NAME, APP_VERSION } from '@/constants/brand'
import { authApi } from '@/api'
import { useAuthStore } from '@/stores/auth'
import { isNavPathAllowed } from '@/router/navAccess'

type HubEntryKey = 'overview' | 'stock' | 'plan'
type HubIconTone = 'blue' | 'teal' | 'violet'

interface HubEntry {
  key: HubEntryKey
  label: string
  subtitle: string
  tone: HubIconTone
  ariaLabel: string
  /** 导航白名单路径：非超管用户仅在后端导航数据包含该路径时可见（超管全可见） */
  requiredPath?: string
}

const router = useRouter()
const authStore = useAuthStore()

// 仅收录真实可达的功能入口；后续扩展移动端业务模块时在此追加并配对路由即可。
const hubEntries: readonly HubEntry[] = [
  { key: 'overview', label: '概览', subtitle: '今日订单、生产与仓储实时数据', tone: 'blue', ariaLabel: '进入概览' },
  { key: 'stock', label: '库存', subtitle: '客户×产品库存与订单备货汇总', tone: 'teal', ariaLabel: '进入库存', requiredPath: '/stock' },
  { key: 'plan', label: '采购计划', subtitle: '月度排产、生产进度与延期预警', tone: 'violet', ariaLabel: '进入采购计划', requiredPath: '/purchase-plan' },
]

// 与路由守卫同口径（复用 navAccess.isNavPathAllowed 的完整路径匹配）：
// 非超管仅展示后端导航白名单里存在的入口，避免点击后吃 403
const visibleEntries = computed<readonly HubEntry[]>(() => {
  if (authStore.user?.is_super) return hubEntries
  const allowed = authStore.filteredNavSections.flatMap((section) => section.items.map((item) => item.path))
  return hubEntries.filter((entry) => !entry.requiredPath || isNavPathAllowed(entry.requiredPath, allowed))
})

const userDisplayName = computed(() => authStore.user?.username || '用户')
const userInitial = computed(() => userDisplayName.value.charAt(0).toUpperCase())
const userRoleLabel = computed(() => (authStore.user?.is_super ? '超级管理员' : '普通用户'))

const todayLabel = computed(() => {
  const now = new Date()
  const week = ['日', '一', '二', '三', '四', '五', '六'][now.getDay()]
  return `${now.getMonth() + 1}月${now.getDate()}日 星期${week}`
})

/* ---------- 账户操作表（点击头像呼出） ---------- */
const sheetOpen = ref(false)
const avatarBtnRef = ref<HTMLButtonElement | null>(null)
const cancelBtnRef = ref<HTMLButtonElement | null>(null)

async function openSheet() {
  sheetOpen.value = true
  // 焦点移入操作表：键盘/读屏用户打开后第一步就落在「取消」上（Escape 也可关闭）
  await nextTick()
  cancelBtnRef.value?.focus()
}

async function closeSheet() {
  if (!sheetOpen.value) return
  sheetOpen.value = false
  await nextTick()
  avatarBtnRef.value?.focus()
}

function toggleSheet() {
  if (sheetOpen.value) {
    void closeSheet()
  } else {
    void openSheet()
  }
}

// N-30（2026-11-21 审计，原移动端注销守卫迁入）：
// 防重入——连点两次不得并发两个 /auth/logout 且重复 router.replace；
// 与桌面端 DashboardView.handleLogout 同款：接口失败也照样清本地态并跳登录页。
const loggingOut = ref(false)
async function onLogout() {
  if (loggingOut.value) return
  loggingOut.value = true
  try {
    await authApi.logout()
  } catch {
    // 接口失败也要清本地态并跳登录页；这里显式吞掉，避免 unhandledrejection
    // 冒到全局监控（本地会话已在 finally 清干净）。
  } finally {
    authStore.logout()
    router.replace('/login')
    loggingOut.value = false
  }
}

function handleEntryClick(key: HubEntryKey) {
  if (key === 'overview') {
    router.push('/overview')
    return
  }
  if (key === 'stock') {
    router.push('/stock')
    return
  }
  if (key === 'plan') {
    router.push('/purchase-plan')
  }
}
</script>

<style scoped>
.m-hub {
  position: relative;
  display: flex;
  flex-direction: column;
  min-height: 100%;
  padding: calc(var(--m-safe-top, 0px) + 20px) 20px calc(var(--m-safe-bottom, 0px) + 24px);
  background: var(--m-bg-deep, #f5f5f7);
  box-sizing: border-box;
  overflow: hidden;
}

.m-hub-ambient {
  position: absolute;
  top: -180px;
  left: 50%;
  transform: translateX(-50%);
  width: 480px;
  height: 360px;
  background: radial-gradient(
    closest-side,
    rgba(0, 113, 227, 0.09),
    rgba(41, 151, 255, 0.04) 55%,
    transparent 100%
  );
  pointer-events: none;
}

/* ---------- 顶部标题与用户 ---------- */
.m-hub-header {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 4px 0 0;
}

.m-hub-heading {
  min-width: 0;
}

.m-hub-title {
  margin: 0;
  font-size: 34px;
  font-weight: 700;
  letter-spacing: 0.2px;
  line-height: 1.2;
  color: var(--m-text-primary, #1d1d1f);
}

.m-hub-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin: 4px 0 0;
  font-size: 13px;
  font-weight: 400;
  color: #6e6e73;
}

.m-hub-sep {
  color: var(--m-text-tertiary, #aeaeb2);
}

.m-hub-avatar-btn {
  padding: 0;
  border: 0;
  background: none;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
  border-radius: 22px;
  flex-shrink: 0;
}

.m-hub-avatar-btn:focus-visible {
  outline: 2px solid var(--m-accent, #0071e3);
  outline-offset: 3px;
}

.m-hub-avatar-btn:active .m-hub-avatar {
  transform: scale(0.92);
}

.m-hub-avatar {
  width: 44px;
  height: 44px;
  border-radius: 22px;
  background: linear-gradient(145deg, #2a9dff 0%, #0071e3 100%);
  color: #ffffff;
  font-size: 17px;
  font-weight: 600;
  display: flex;
  align-items: center;
  justify-content: center;
  user-select: none;
  letter-spacing: 0;
  transition: transform 120ms var(--m-ease-out, cubic-bezier(0.2, 0, 0, 1));
}

/* ---------- 通栏入口卡 ---------- */
.m-hub-section {
  position: relative;
  flex: 1;
}

.m-hub-entries {
  margin-top: 18px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.m-hub-entry {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 14px 16px;
  border: 0;
  border-radius: var(--m-radius-card-md, 16px);
  background: var(--m-bg-card, #ffffff);
  box-shadow: var(--m-shadow-soft, 0 1px 2px rgba(0, 0, 0, 0.04));
  font: inherit;
  color: var(--m-text-primary, #1d1d1f);
  cursor: pointer;
  text-align: left;
  -webkit-tap-highlight-color: transparent;
  transition: transform 120ms var(--m-ease-out, cubic-bezier(0.2, 0, 0, 1)), background 120ms var(--m-ease-out, cubic-bezier(0.2, 0, 0, 1));
}

.m-hub-entry:active {
  transform: scale(0.98);
  background: #f7f7f9;
}

.m-hub-entry:focus-visible {
  outline: 2px solid var(--m-accent, #0071e3);
  outline-offset: 2px;
}

.m-hub-entry-icon {
  width: 46px;
  height: 46px;
  border-radius: 10px;
  display: flex;
  align-items: center;
  justify-content: center;
  color: #ffffff;
  flex-shrink: 0;
}

.m-hub-entry-icon svg {
  width: 24px;
  height: 24px;
}

.m-hub-entry-icon--blue {
  background:
    linear-gradient(180deg, rgba(255, 255, 255, 0.2) 0%, rgba(255, 255, 255, 0) 55%),
    linear-gradient(160deg, #2a9dff 0%, #0071e3 100%);
}

.m-hub-entry-icon--teal {
  background:
    linear-gradient(180deg, rgba(255, 255, 255, 0.2) 0%, rgba(255, 255, 255, 0) 55%),
    linear-gradient(160deg, #5ac8fa 0%, #0a84ff 100%);
}

.m-hub-entry-icon--violet {
  background:
    linear-gradient(180deg, rgba(255, 255, 255, 0.2) 0%, rgba(255, 255, 255, 0) 55%),
    linear-gradient(160deg, #c06be8 0%, #8944d6 100%);
}

.m-hub-entry-body {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
}

.m-hub-entry-title {
  font-size: var(--m-font-body-lg, 15px);
  font-weight: 600;
  line-height: 1.3;
}

.m-hub-entry-sub {
  margin-top: 2px;
  font-size: var(--m-font-body-sm, 13px);
  font-weight: 400;
  color: #6e6e73;
  line-height: 1.3;
}

.m-hub-entry-chevron {
  width: 18px;
  height: 18px;
  color: var(--m-text-tertiary, #aeaeb2);
  flex-shrink: 0;
}

/* ---------- 底部信息 ---------- */
.m-hub-footer {
  position: relative;
  text-align: center;
  padding-top: 28px;
  font-size: 12px;
  color: var(--m-text-tertiary, #aeaeb2);
}

/* ---------- 账户操作表（Action Sheet） ---------- */
.m-sheet-backdrop {
  position: fixed;
  inset: 0;
  z-index: 10;
  background: rgba(0, 0, 0, 0.4);
  opacity: 0;
  pointer-events: none;
  transition: opacity 200ms var(--m-ease-out, cubic-bezier(0.2, 0, 0, 1));
}

.m-sheet-backdrop.m-sheet-open {
  opacity: 1;
  pointer-events: auto;
}

.m-sheet {
  position: fixed;
  left: 10px;
  right: 10px;
  bottom: calc(var(--m-safe-bottom, 0px) + 12px);
  z-index: 11;
  display: flex;
  flex-direction: column;
  gap: 8px;
  transform: translateY(calc(100% + 24px));
  transition: transform 260ms var(--m-ease-out, cubic-bezier(0.2, 0, 0, 1));
}

.m-sheet.m-sheet-open {
  transform: translateY(0);
}

.m-sheet-group {
  background: rgba(255, 255, 255, 0.96);
  backdrop-filter: blur(20px);
  -webkit-backdrop-filter: blur(20px);
  border-radius: 14px;
  overflow: hidden;
}

.m-sheet-user {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  padding: 18px 16px 14px;
  border-bottom: 0.5px solid rgba(60, 60, 67, 0.29);
}

.m-sheet-avatar {
  width: 44px;
  height: 44px;
  border-radius: 22px;
  background: linear-gradient(145deg, #2a9dff 0%, #0071e3 100%);
  color: #ffffff;
  font-size: 17px;
  font-weight: 600;
  display: flex;
  align-items: center;
  justify-content: center;
  user-select: none;
}

.m-sheet-name {
  font-size: var(--m-font-body-lg, 15px);
  font-weight: 600;
  color: var(--m-text-primary, #1d1d1f);
}

.m-sheet-role {
  font-size: var(--m-font-label-xs, 11px);
  color: #6e6e73;
}

.m-sheet-item {
  width: 100%;
  min-height: 52px;
  border: 0;
  background: none;
  font: inherit;
  font-size: 19px;
  color: var(--m-accent, #0071e3);
  text-align: center;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
}

.m-sheet-item:active {
  background: rgba(0, 0, 0, 0.06);
}

.m-sheet-item:focus-visible {
  outline: 2px solid var(--m-accent, #0071e3);
  outline-offset: -2px;
}

.m-sheet-item:disabled {
  opacity: 0.5;
  cursor: default;
}

.m-sheet-item--danger {
  color: var(--m-accent-red, #ff3b30);
}

.m-sheet-item--bold {
  font-weight: 600;
}

@media (prefers-reduced-motion: reduce) {
  .m-hub-avatar,
  .m-hub-entry,
  .m-sheet,
  .m-sheet-backdrop {
    transition: none;
  }
  .m-hub-avatar-btn:active .m-hub-avatar,
  .m-hub-entry:active {
    transform: none;
  }
  .m-sheet {
    transform: none;
    display: none;
  }
  .m-sheet.m-sheet-open {
    display: flex;
  }
  .m-sheet-backdrop {
    display: none;
  }
  .m-sheet-backdrop.m-sheet-open {
    display: block;
    opacity: 0.4;
  }
}
</style>
