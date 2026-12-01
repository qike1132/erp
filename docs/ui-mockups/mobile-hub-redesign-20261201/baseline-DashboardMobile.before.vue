<template>
  <div class="m-hub">
    <!-- 顶部环境光（与 MLoginView 同系 Apple 轻氛围） -->
    <div class="m-hub-ambient" aria-hidden="true" />

    <!-- 顶部品牌与当前登录用户 -->
    <header class="m-hub-header">
      <div class="m-hub-heading">
        <h1 class="m-hub-title">{{ APP_NAME }}</h1>
        <p class="m-hub-meta">
          <span>{{ todayLabel }}</span>
          <span class="m-hub-sep" aria-hidden="true">·</span>
          <span>{{ userDisplayName }}</span>
        </p>
      </div>
      <div class="m-hub-avatar" :aria-label="userRoleLabel" :title="userRoleLabel">
        {{ userInitial }}
      </div>
    </header>

    <!-- 图标选择网格（后续新模块直接向 hubEntries 追加即可，不放占位假图标） -->
    <section class="m-hub-section" aria-label="功能入口">
      <h2 class="m-hub-section-title">工作台</h2>
      <div class="m-hub-grid" data-testid="mobile-hub-grid">
        <button
          v-for="entry in hubEntries"
          :key="entry.key"
          type="button"
          class="m-hub-tile"
          :data-hub-key="entry.key"
          :aria-label="entry.ariaLabel"
          :disabled="entry.key === 'logout' && loggingOut"
          @click="handleEntryClick(entry.key)"
        >
          <span :class="['m-hub-icon', `m-hub-icon--${entry.tone}`]" aria-hidden="true">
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
            <!-- 注销：退出登录 -->
            <svg
              v-else-if="entry.key === 'logout'"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="2"
              stroke-linecap="round"
              stroke-linejoin="round"
            >
              <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" />
              <polyline points="16 17 21 12 16 7" />
              <line x1="21" y1="12" x2="9" y2="12" />
            </svg>
          </span>
          <span class="m-hub-label">
            {{ entry.key === 'logout' && loggingOut ? '退出中…' : entry.label }}
          </span>
        </button>
      </div>
    </section>

    <footer class="m-hub-footer">
      <span>{{ APP_NAME }} {{ APP_VERSION }}</span>
    </footer>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { APP_NAME, APP_VERSION } from '@/constants/brand'
import { authApi } from '@/api'
import { useAuthStore } from '@/stores/auth'

type HubEntryKey = 'overview' | 'logout'
type HubIconTone = 'blue' | 'rose'

interface HubEntry {
  key: HubEntryKey
  label: string
  tone: HubIconTone
  ariaLabel: string
}

const router = useRouter()
const authStore = useAuthStore()

// 仅收录真实可达的功能入口；后续扩展移动端业务模块时在此追加并配对路由即可。
const hubEntries: readonly HubEntry[] = [
  { key: 'overview', label: '概览', tone: 'blue', ariaLabel: '进入概览' },
  { key: 'logout', label: '注销', tone: 'rose', ariaLabel: '退出登录' },
]

const userDisplayName = computed(() => authStore.user?.username || '用户')
const userInitial = computed(() => userDisplayName.value.charAt(0).toUpperCase())
const userRoleLabel = computed(() => (authStore.user?.is_super ? '超级管理员' : '普通用户'))

const todayLabel = computed(() => {
  const now = new Date()
  const week = ['日', '一', '二', '三', '四', '五', '六'][now.getDay()]
  return `${now.getMonth() + 1}月${now.getDate()}日 星期${week}`
})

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
  if (key === 'logout') {
    void onLogout()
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
  padding: 4px 2px 24px;
}

.m-hub-heading {
  min-width: 0;
}

.m-hub-title {
  margin: 0;
  font-size: 30px;
  font-weight: 800;
  letter-spacing: -0.6px;
  line-height: 1.15;
  color: var(--m-text-primary, #1d1d1f);
}

.m-hub-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin: 6px 0 0;
  font-size: 13px;
  font-weight: 500;
  color: var(--m-text-secondary, #86868b);
}

.m-hub-sep {
  opacity: 0.55;
}

.m-hub-avatar {
  width: 44px;
  height: 44px;
  border-radius: 14px;
  background: linear-gradient(135deg, #0071e3 0%, #2997ff 100%);
  box-shadow: 0 4px 12px rgba(0, 113, 227, 0.22);
  color: #ffffff;
  font-size: 18px;
  font-weight: 700;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  user-select: none;
}

/* ---------- 图标网格区 ---------- */
.m-hub-section {
  position: relative;
  flex: 1;
}

.m-hub-section-title {
  margin: 0 0 12px 4px;
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.3px;
  color: var(--m-text-secondary, #86868b);
}

.m-hub-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 14px;
}

@media (max-width: 340px) {
  .m-hub-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

.m-hub-tile {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  min-height: 112px;
  padding: 18px 10px 14px;
  border-radius: 20px;
  border: 0.5px solid rgba(0, 0, 0, 0.05);
  background: var(--m-bg-card, #ffffff);
  box-shadow: var(--m-shadow-card, 0 1px 2px rgba(0, 0, 0, 0.02), 0 4px 16px rgba(0, 0, 0, 0.04));
  cursor: pointer;
  font-family: inherit;
  -webkit-tap-highlight-color: transparent;
  transition: transform 0.2s var(--m-ease-spring), box-shadow 0.2s var(--m-ease-smooth), opacity 0.2s var(--m-ease-smooth);
}

.m-hub-tile:active:not(:disabled) {
  transform: scale(0.95);
  box-shadow: var(--m-shadow-soft, 0 1px 2px rgba(0, 0, 0, 0.04));
}

.m-hub-tile:focus-visible {
  outline: 2px solid var(--m-accent, #0071e3);
  outline-offset: 2px;
}

.m-hub-tile:disabled {
  opacity: 0.6;
  cursor: default;
}

.m-hub-icon {
  width: 54px;
  height: 54px;
  border-radius: 16px;
  display: flex;
  align-items: center;
  justify-content: center;
  color: #ffffff;
}

.m-hub-icon svg {
  width: 26px;
  height: 26px;
}

.m-hub-icon--blue {
  background: linear-gradient(135deg, #0071e3 0%, #2997ff 100%);
  box-shadow: 0 6px 16px rgba(0, 113, 227, 0.28);
}

.m-hub-icon--rose {
  background: linear-gradient(135deg, #ff3b30 0%, #ff2d55 100%);
  box-shadow: 0 6px 16px rgba(255, 45, 85, 0.26);
}

.m-hub-label {
  font-size: 14px;
  font-weight: 600;
  line-height: 1.2;
  color: var(--m-text-primary, #1d1d1f);
  letter-spacing: -0.1px;
}

/* ---------- 底部信息 ---------- */
.m-hub-footer {
  position: relative;
  text-align: center;
  padding-top: 28px;
  font-size: 12px;
  color: var(--m-text-tertiary, #aeaeb2);
}

@media (prefers-reduced-motion: reduce) {
  .m-hub-tile {
    transition: none;
  }
}
</style>
