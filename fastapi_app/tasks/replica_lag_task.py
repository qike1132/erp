"""只读副本延迟巡检（ARQ cron，OPT-16 收编项）。

背景：主机上有同机热备副本（postgresql-replica，5433，应用读流量已接入
ASYNC_DATABASE_REPLICA_URL）。副本若悄悄断流，报表/列表的读流量会一直读到
越来越旧的数据而无任何告警——本任务周期采集 ``now() - pg_last_xact_replay_timestamp()``
并按阈值打日志（warning 级别，接入既有日志维护/告警链路）。

行为约定：
- 主库空闲时段副本按 restartpoint 节奏回放，lag 出现分钟级波动属正常
  （实测空闲库 30-60s）；超 5 分钟才告警。
- 主库完全无写入时 ``pg_last_xact_replay_timestamp()`` 可能返回 NULL
  （从未回放过事务），视作正常跳过，不误报。
- 连接失败（副本进程挂掉）按 ERROR 记录——这是比 lag 超阈更严重的信号，
  但 ARQ 任务本身不抛错退出（下一轮 cron 继续探测，避免 max_tries 耗尽
  后任务被丢弃而监控静默失效）。
- 巡检同时测量**查询探针耗时**（本任务的探测查询段总耗时）并按阈值告警：
  回放延迟为 0 不代表查询不卡——2026-12-01 /report 3s 停顿期间本任务全程
  报「回放延迟正常: 0s」，查询亚健康此前完全无信号（该次诊断见
  docs/2026-12-01-report-first-load-perf-diagnosis.md）。

复制槽（primary_slot_name）未配置的原因与主库侧操作步骤见
docs/analysis/09_postgresql_replica_investigation_2026-10-01.md §3.1。
"""
import logging
import time

from fastapi_app.core.config import settings

logger = logging.getLogger(__name__)

#: 延迟告警阈值（秒）
REPLICA_LAG_WARN_SECONDS = 300

#: 查询探针告警阈值（秒）：健康副本探测段为毫秒级（2026-12-01 实测），超阈即视为
#: 副本查询亚健康——读流量可能在个别坏连接上停顿数秒
REPLICA_QUERY_PROBE_WARN_SECONDS = 1.0


async def replica_lag_task(ctx: dict) -> dict:
    """采集只读副本回放延迟，超阈值告警。返回供 ARQ 健康统计的结果摘要。"""
    from urllib.parse import unquote, urlparse

    import asyncpg

    url = settings.ASYNC_DATABASE_REPLICA_URL
    if not url:
        logger.info("未配置只读副本（ASYNC_DATABASE_REPLICA_URL 为空），跳过延迟巡检")
        return {'skipped': 'no-replica-url'}

    # 复用重定向后的副本 URL：把 asyncpg 驱动 URL 解析为连接参数
    parsed = urlparse(url.replace('postgresql+asyncpg://', 'postgresql://'))
    dbname = parsed.path.lstrip('/')
    try:
        conn = await asyncpg.connect(
            host=parsed.hostname or '127.0.0.1',
            port=parsed.port or 5433,
            user=parsed.username,
            password=unquote(parsed.password or ''),
            database=dbname,
            timeout=8,
            statement_cache_size=0,
        )
    # asyncpg 异常族不继承内置 OSError/ConnectionError（见下方查询段注释），
    # connect 段同样必须兜住——否则副本断流会让 ARQ 判定任务失败并静默丢弃 cron。
    except Exception as e:  # defensive: 监控任务，任何连接失败都应上报而非让 ARQ 判失败
        logger.error("只读副本无法连接（复制可能已断流）: %s", e)
        return {'ok': False, 'error': 'connect-failed'}

    # 连接成功之后的查询同样要兜住：副本回放卡住会触发 8s statement_timeout
    # （asyncpg 的 QueryCanceledError），链路中断抛 InterfaceError —— asyncpg 异常
    # 不继承内置 OSError/ConnectionError，此前只包 connect 的写法会让它们逃逸，
    # ARQ 判定任务失败并按 max_tries 重放，耗尽后 cron 被丢弃、监控静默失效，
    # 正是 docstring 声称要避免的情形。
    try:
        await conn.execute("SET statement_timeout='8s'")
        in_recovery = await conn.fetchval('SELECT pg_is_in_recovery()')
        if not in_recovery:
            # 连上的不是副本（URL 配错指向主库）——配置错误，不报 lag
            logger.warning("ASYNC_DATABASE_REPLICA_URL 指向的不是热备实例，请检查配置")
            return {'ok': False, 'error': 'not-in-recovery'}
        probe_started = time.perf_counter()
        lag = await conn.fetchval('SELECT now() - pg_last_xact_replay_timestamp()')
        probe_elapsed = time.perf_counter() - probe_started
    except Exception as e:  # defensive: 见上方说明，这里必须兜住 asyncpg 自己的异常族
        logger.error("只读副本延迟查询失败（副本可能卡住或链路中断）: %s", e)
        return {'ok': False, 'error': 'query-failed'}
    finally:
        try:
            await conn.close()
        except Exception as e:  # defensive: 关连接失败不应让任务失败，连接随进程回收
            logger.debug("只读副本连接关闭失败: %s", e)

    if probe_elapsed > REPLICA_QUERY_PROBE_WARN_SECONDS:
        logger.warning(
            "只读副本查询探针耗时 %.2fs（阈值 %.1fs）——副本查询亚健康，读流量可能在坏连接上停顿数秒",
            probe_elapsed, REPLICA_QUERY_PROBE_WARN_SECONDS,
        )

    if lag is None:
        # 主库从未产生可回放事务（新库）——正常
        return {'ok': True, 'lag_seconds': None, 'probe_seconds': round(probe_elapsed, 3)}

    lag_seconds = lag.total_seconds()
    if lag_seconds > REPLICA_LAG_WARN_SECONDS:
        logger.warning(
            "只读副本回放延迟超阈值: %.0fs（阈值 %ds）——读流量可能读到过期数据，请检查主库 WAL 与复制状态",
            lag_seconds, REPLICA_LAG_WARN_SECONDS,
        )
    else:
        logger.info("只读副本回放延迟正常: %.0fs", lag_seconds)
    return {'ok': True, 'lag_seconds': round(lag_seconds, 1),
            'probe_seconds': round(probe_elapsed, 3)}
