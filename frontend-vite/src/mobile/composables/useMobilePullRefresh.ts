import { computed, onMounted, onUnmounted, ref } from 'vue'

/**
 * 移动端下拉刷新（iOS 橡皮筋）——库存/概览/采购计划三页共用。
 *
 * 用法：组件根元素绑 :style="pullStyle" 与 m-pull-refreshing class，
 * 指示器（.m-pull，fixed 于视口顶部）绑 pullDistance/pullText/refreshing；
 * onRefresh 由调用方提供（静默刷新语义由各自回调保证，如不清列表/不闪骨架）。
 */
export function useMobilePullRefresh(
  rootSelector: string,
  onRefresh: () => Promise<void> | void,
) {
  const refreshing = ref(false)
  const PULL_THRESHOLD = 62
  const pullDistance = ref(0)
  let startY = 0
  let tracking = false
  let containerEl: HTMLElement | null = null
  const reduceMotion = typeof window !== 'undefined'
    && typeof window.matchMedia === 'function'
    && window.matchMedia('(prefers-reduced-motion: reduce)').matches

  function findScrollContainer(): HTMLElement | null {
    let el: HTMLElement | null = document.querySelector('.m-layout-content')
    if (!el) {
      el = document.querySelector(rootSelector)?.parentElement ?? null
    }
    return el
  }

  function onTouchStart(e: TouchEvent) {
    if (refreshing.value) return
    const el = containerEl
    if (!el) return
    if (el.scrollTop <= 0) {
      tracking = true
      startY = e.touches[0]!.clientY
    }
  }

  function onTouchMove(e: TouchEvent) {
    if (!tracking || refreshing.value) return
    const delta = e.touches[0]!.clientY - startY
    if (delta <= 0) {
      pullDistance.value = 0
      return
    }
    // 橡皮筋：下拉距离越远阻力越大
    const resisted = Math.round(delta * 0.5)
    pullDistance.value = Math.min(resisted, 90)
    if (pullDistance.value > 0 && containerEl && containerEl.scrollTop <= 0) {
      e.preventDefault()
    }
  }

  async function onTouchEnd() {
    if (!tracking) return
    tracking = false
    if (pullDistance.value >= PULL_THRESHOLD) {
      refreshing.value = true
      try {
        await onRefresh()
      } finally {
        refreshing.value = false
      }
    }
    pullDistance.value = 0
  }

  /** iOS 手势被系统打断（来电/通知中心等）：只复位，不触发刷新 */
  function onTouchCancel() {
    tracking = false
    pullDistance.value = 0
  }

  const pullStyle = computed(() => {
    if (reduceMotion) return {}
    return { transform: `translateY(${pullDistance.value}px)` }
  })

  const pullText = computed(() => {
    if (refreshing.value) return '刷新中…'
    return pullDistance.value >= PULL_THRESHOLD ? '松开刷新' : '下拉刷新'
  })

  onMounted(() => {
    containerEl = findScrollContainer()
    if (containerEl) {
      containerEl.addEventListener('touchstart', onTouchStart, { passive: true })
      containerEl.addEventListener('touchmove', onTouchMove, { passive: false })
      containerEl.addEventListener('touchend', onTouchEnd, { passive: true })
      containerEl.addEventListener('touchcancel', onTouchCancel, { passive: true })
    }
  })

  onUnmounted(() => {
    if (containerEl) {
      containerEl.removeEventListener('touchstart', onTouchStart)
      containerEl.removeEventListener('touchmove', onTouchMove)
      containerEl.removeEventListener('touchend', onTouchEnd)
      containerEl.removeEventListener('touchcancel', onTouchCancel)
    }
  })

  return { refreshing, pullDistance, pullStyle, pullText, PULL_THRESHOLD }
}
