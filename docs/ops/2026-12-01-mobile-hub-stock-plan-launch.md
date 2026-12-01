# 移动端首页重构 + 库存/采购计划移动版上线记录（2026-12-01）

## 概要

移动端 `/dashboard` 由「概览页 + 底部 TabBar」重构为**图标选择式首页**（通栏入口卡：概览 / 库存 / 采购计划；注销收进头像呼出的 iOS Action Sheet），原概览整体迁至 `/overview`，新增 `/stock`、`/purchase-plan` 两个移动版页面。纯前端改动，未动后端与任何 API。**owner 说「先上线」，build 即上线已执行。**

## 改动清单

### 新增
- `frontend-vite/src/mobile/views/overview/`：`OverviewMobile.vue` + 4 概览卡片 + `useDashboardMobileData.ts`（原 `views/dashboard/` 概览内容整体搬迁，行为零变化；下拉刷新/骨架/错误横幅保留）
- `frontend-vite/src/mobile/views/stock/MStockView.vue`：库存移动版——**PC InventoryTab 业务口径逐列对齐**（一行=客户×产品，订单数量/备货数量/总订单 0 留白 `formatQtyBlank`、结余 0 红色必显；头部三格汇总；客户 chips 服务端筛选；300ms 防抖搜索；**per_page=20 与 PC 及后端 inventory 预热键对齐**）；形态=owner 拍板的 **PC 式密集表格**（单容器+发丝线+吸顶列头，非每 SKU 一卡）
- `frontend-vite/src/mobile/views/purchase-plan/MPurchasePlanView.vue`：采购计划移动版——**复用 PC composables**（`usePurchasePlanData` / `useFactorySplit` / `dayStatus.dayMarkFor`，同一聚合接口同一 FIFO 口径零分叉）；月份切换 + 工厂 chips + 一行信息条 + 日期卡片（延期红/临期琥珀/完成绿）
- `frontend-vite/src/test/mobileDashboardHub.test.ts`：首页守卫 10 用例（入口卡白名单过滤/跳转/Action Sheet 开合/Escape/登出/N-30 防重入/失败兜底/概览页渲染）
- `docs/ui-mockups/mobile-hub-redesign-20261201/`：iOS 风格原型与改版前快照

### 删除
- `mobile/views/profile/MProfileView.vue` + `profile` 路由（**移动端唯一注销入口先迁入新首页并测试通过后才删**，N-30 防重入守卫保留）
- `MobileTabBar.vue`、`MobileNavBar.vue`、`MList.vue`、`MListItem.vue`（删后全仓 grep 零使用者，零孤儿口径）
- `views/dashboard/` 下旧概览 4 卡片 + composable（已搬迁）
- `mobileTabBarActive.test.ts`（被测组件已删）

### 修改
- `router/index.ts`：移动端路由收敛为 login/dashboard/overview + stock/purchase-plan；stock/purchase-plan **不设 navExempt**（有权限语义，非超管由导航白名单守卫把关，与 PC 同口径）
- `DashboardMobile.vue`：图标选择式首页（通栏入口卡 + 头像 Action Sheet 注销 + 白名单权限过滤显示入口）
- `MobileLayout.vue`：移除 TabBar 渲染
- 三页（库存/概览/采购计划）**统一无头部形态**：返回走浏览器右缘右滑；下拉刷新指示器 **fixed 视口顶部不占内容流**
- 测试同步：`mobileRouteSurface`（5 路由断言）、`dashboardMobileTimers`（改指 overview composable）、`mobileKeyboardReachability`（改测新首页原生 button）、`auditFollowupGuard`（改指 OverviewMobile.vue）、`styleHygiene`（基线 213→211 / 58→57）
- 门禁同步：`check-api-alignment.mjs` `MIN_MOBILE_FILES` 10→7

## 页面形态（owner 多轮拍板定稿）

1. 首页：通栏入口卡（弃 4 列图标网格——单入口撑不起来）+ 标题「滨发协同」+ 头像点击呼出 Action Sheet（账户信息 + 红色退出登录 + 取消；Escape/遮罩/取消可关，焦点移入还原）
2. 无头部：无返回按钮/大标题/副标题；下拉刷新橡皮筋（指示器 fixed 视口顶部，静默刷新不清列表）
3. 库存：密集表格不截断产品名（overflow-wrap:anywhere）；行内不显示客户名（客户筛选 chips 保留）
4. 权限：stock/purchase-plan 路由不设 navExempt；首页入口按 `filteredNavSections` 白名单过滤（超管全可见）

## 验证（上线前）

- 全量前端 vitest **288 文件 / 2189 用例全绿**；`type-check` / `lint` 0 错误
- `check:api` / `check:api:pc` / `check:routes`（跨端配对 4 对一致）/ `check:dto` / `check:types` 全绿
- 变异检查口径：注销防重入、白名单过滤、路由面断言均有专属用例

## 上线核验（2026-12-01）

- `npm run build:atomic`（32.53s，PWA 13 entries，CSS legacy 检查过，原子换 dist 成功）
- 3000 端口为 **nginx（PID 33720）**，无 dev 会话抢占
- 线上哈希核验（Host=192.168.0.95，`localhost`/`127.0.0.1` 触发已知遗留 421 不影响真实用户）：`index.html` 与磁盘一致；引用的 7 个 assets 逐一 SHA256 比对 **0 差异**；SPA 回退 `/dashboard`、`/overview` 均 200；`erp-web` Running
- 纯前端改动，**未重启任何 NSSM 服务、未 reload nginx**（换目录即生效）

## 回滚路径

- **前端产物**：`swap-dist` 发布前有有序备份（`frontend-vite/dist-backup-*`），恢复备份目录即回滚；或 `git revert` 对应提交后重跑 `build:atomic`
- **代码**：`git revert` 本次提交（未合并他人改动，纯本任务文件）

## 遗留

- 桌面 `allow_5174_firewall.bat`（真机直连 dev 预览用）未执行——上线后仅调试用途，可删
- 已知遗留不属本次：3000 双 nginx 421（`localhost`/`127.0.0.1` Host 被拒）、`/overview` 独有路由仅提示不阻断
- 移动端浏览器首次访问需**强刷**（PWA service worker 预缓存更新在二次访问生效）
