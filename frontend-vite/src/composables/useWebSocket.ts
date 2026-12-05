import { onMounted, onUnmounted } from 'vue'
import type { Ref } from 'vue'
import { websocketApi } from '@/api/auth'

interface WebSocketMessage {
  type: string
  [key: string]: unknown
}

interface UseWebSocketOptions {
  onMessage: (data: WebSocketMessage) => void
  isActive: Ref<boolean>
  maxReconnectAttempts?: number
  reconnectBaseDelay?: number
}

const HEARTBEAT_INTERVAL_MS = 30_000
/** ticket 请求的硬等待上限：任何「永不 settle」的 Promise 都不能把连接卡死。 */
const TICKET_TIMEOUT_MS = 10_000

export function useWebSocket(options: UseWebSocketOptions) {
  const { onMessage, isActive, maxReconnectAttempts = 20, reconnectBaseDelay = 3000 } = options

  let ws: WebSocket | null = null
  let reconnectTimer: ReturnType<typeof setTimeout> | null = null
  let heartbeatTimer: ReturnType<typeof setInterval> | null = null
  let reconnectAttempts = 0
  let manuallyClosed = false
  let connecting = false

  /**
   * 取 WebSocket 一次性票据，带硬超时。
   *
   * M9（2026-10-26）：路由取消会让这次 ticket 请求以 CanceledError 失败
   * （2026-12-04 审核 F2：`_silenceCanceled` 已是恒等函数，取消不再「永不
   * settle」）。只把它改成 `routeCancel:false` 是一层修补；这里再加一层硬上限，
   * 保证将来任何调用方误用 tracked 请求（或网关挂住不响应）也不会把
   * `connecting` 永久钉在 true（那会让整个实例再也不可能重连）。
   */
  async function fetchTicketWithTimeout(): Promise<string> {
    let timer: ReturnType<typeof setTimeout> | null = null
    try {
      return await Promise.race([
        websocketApi.ticket().then((r) => r.ticket),
        new Promise<never>((_, reject) => {
          timer = setTimeout(() => reject(new Error('ws ticket timeout')), TICKET_TIMEOUT_MS)
        }),
      ])
    } finally {
      if (timer) clearTimeout(timer)
    }
  }

  function stopHeartbeat() {
    if (heartbeatTimer) {
      clearInterval(heartbeatTimer)
      heartbeatTimer = null
    }
  }

  function sendPing() {
    if (ws?.readyState === WebSocket.OPEN) ws.send('ping')
  }

  async function connect() {
    if (manuallyClosed || connecting || reconnectAttempts >= maxReconnectAttempts) return
    connecting = true

    try {
      const ticket = await fetchTicketWithTimeout()

      if (manuallyClosed) return

      // Web 环境使用一次性票据握手；Cookie 仍由后端兼容支持。
      const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
      const wsUrl = `${protocol}//${window.location.host}/ws/notifications`
      const socket = new WebSocket(wsUrl)
      ws = socket

      socket.onopen = () => {
        if (ws !== socket) return
        reconnectAttempts = 0
        if (socket.readyState === WebSocket.OPEN) {
          socket.send(JSON.stringify({ type: 'auth', token: ticket }))
        }
        stopHeartbeat()
        heartbeatTimer = setInterval(sendPing, HEARTBEAT_INTERVAL_MS)
      }

      socket.onmessage = (event) => {
        if (ws !== socket || !isActive.value) return
        if (event.data === 'pong') return
        try {
          const data: WebSocketMessage = JSON.parse(event.data)
          onMessage(data)
        } catch {
          /* ignore non-JSON messages */
        }
      }

      socket.onclose = () => {
        if (ws !== socket) return
        stopHeartbeat()
        ws = null
        if (manuallyClosed) return
        reconnectAttempts++
        if (reconnectAttempts < maxReconnectAttempts) {
          const delay = Math.min(reconnectBaseDelay * reconnectAttempts, 30000)
          reconnectTimer = setTimeout(connect, delay)
        }
      }

      socket.onerror = () => {
        socket.close()
      }
    } catch {
      if (manuallyClosed) return
      reconnectAttempts++
      if (reconnectAttempts < maxReconnectAttempts) {
        const delay = Math.min(reconnectBaseDelay * reconnectAttempts, 30000)
        reconnectTimer = setTimeout(connect, delay)
      }
    } finally {
      connecting = false
    }
  }

  function cleanup() {
    manuallyClosed = true
    if (reconnectTimer) clearTimeout(reconnectTimer)
    stopHeartbeat()
    if (ws) {
      ws.onclose = null
      ws.onerror = null
      ws.close()
      ws = null
    }
  }

  onMounted(() => {
    connect()
  })

  onUnmounted(() => {
    cleanup()
  })

  return { cleanup }
}
