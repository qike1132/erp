import { get } from './request'
import type { NavSection, WithItems, PickRequired } from '@/types'
import type { MobileDeptData as GenMobileDeptData, MobileShippingData as GenMobileShippingData, MobileStockData as GenMobileStockData, MobileWarehouseData as GenMobileWarehouseData, MobileProductionData as GenMobileProductionData, MobileOrderData as GenMobileOrderData } from '@/types/api'

interface ApiEnvelope<T = unknown> {
  success: boolean
  data: T
}

export type MobileDeptData = Required<GenMobileDeptData>

export type MobileStockData = Required<GenMobileStockData>

export type MobileProductionData = WithItems<GenMobileProductionData, 'departments', MobileDeptData>

export type MobileShippingData = Required<GenMobileShippingData>

export type MobileOrderData = PickRequired<GenMobileOrderData, 'daily_qty' | 'daily_amount' | 'total_amount' | 'total_qty'>

export type MobileWarehouseData = Required<GenMobileWarehouseData>

export interface MobileDashboardData {
  stock: MobileStockData
  production: MobileProductionData
  shipping: MobileShippingData
  orders: MobileOrderData
  warehouse: MobileWarehouseData
}

export const dashboardApi = {
  stats: async () => {
    // 该请求由 Vue Query 缓存持有（useDashboardStats），生命周期属于查询而不是路由：
    // 走默认的路由级取消时，登录后紧接着的 router.push 会把它 abort，本次查询
    // 以 CanceledError 失败 → 查询进入 error/fetching 抖动，组件挂载时不会再自动
    // 取数（首次登录仪表盘无数据、刷新才恢复）。
    // 2026-12-04 审核 F2：_silenceCanceled 已是恒等函数（不再「永不 settle」），
    // 但「被 abort 的查询要额外一次重取」这点不变，故仍保持 routeCancel:false。
    const resp = await get<ApiEnvelope<Record<string, unknown>>>(
      '/dashboard/stats',
      undefined,
      { routeCancel: false },
    );
    return resp.data;
  },
  mobile: async (): Promise<MobileDashboardData> => {
    const resp = await get<ApiEnvelope<MobileDashboardData>>('/dashboard/mobile');
    return resp.data;
  },
  activities: () => get<Record<string, unknown>[]>('/dashboard/activities'),
  // 导航数据是全局认证态，不是路由数据：不能参与路由级取消。
  // 否则登录后 init(true) 发起的请求会被随后的 router.push 取消（请求以
  // CanceledError 失败），侧边栏将一直空白到整页刷新（2026-10-22 生产事故）。
  // 2026-12-04 审核 F2：_silenceCanceled 已是恒等函数（取消不再「永不 settle」），
  // 但「被取消 = 这次导航拿不到数据」的后果不变，故 routeCancel:false 必须保留。
  navSections: () => get<NavSection[] | Record<string, { name: string; items: Array<{ name: string; url: string; icon?: string; code: string; permission_codes: string[] }> }>>(
    '/dashboard/nav-sections',
    undefined,
    { routeCancel: false },
  ),
}
