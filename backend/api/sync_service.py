"""
配置同步服务接口
"""
import json
import time
from datetime import datetime, timedelta
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from backend.api.dependencies import get_current_user
from backend.auth import is_admin
from backend.config import APP_VERSION
from backend.database import execute_insert_update, execute_query
from backend.logger import logger
from backend.sync_identity import is_test_kind, node_key, node_key_sql, normalize_country

router = APIRouter()

_geo_cache: dict[str, dict[str, Any]] = {}
_GEO_CACHE_TTL = 86400
_MAX_GEO_CACHE = 2000          # 防止匿名上报把地理缓存撑爆
_MAX_SYNC_LOGS = 20000         # 采集记录保留上限(超出丢弃最旧的)
_ONLINE_WINDOW_HOURS = 25      # 在线窗口: 心跳周期 24h + 1h 余量, 超过视为离线

# 节点身份：优先主机名，其次 IP，最后 node_id。
# 不再按「主机名#IP」统计 —— 动态出口 IP 会把同一台机器重复计数。
# 历史 .node_id 有仓库内共用问题，只作为最后的回退，不单独承担设备身份。
_NODE_KEY_SQL = node_key_sql()


def _require_admin(request: Request) -> str:
    """节点信息含主机名/公网 IP/地域等, 只允许管理员查看或清理"""
    user = get_current_user(request)
    username = user.get("username", "")
    if not is_admin(username):
        raise HTTPException(status_code=403, detail="仅管理员可查看或清理节点同步信息")
    return username


def _clamp(v: Any, limit: int) -> str:
    return str(v if v is not None else "")[:limit]


def _is_public_ip(ip: str) -> bool:
    """只对形如 IPv4/IPv6 的地址做地理解析, 避免被伪造的 X-Forwarded-For 牵着打外部接口"""
    import ipaddress
    try:
        addr = ipaddress.ip_address(ip)
        return addr.is_global
    except Exception:
        return False


async def _resolve_geo(ip: str) -> dict[str, Any]:
    """解析 IP 地理位置"""
    if not ip or ip in ("127.0.0.1", "::1", "localhost", "unknown", ""):
        return {"country": "未知", "city": "未知", "isp": ""}

    now = time.time()
    cached = _geo_cache.get(ip)
    if cached and now - cached.get("_ts", 0) < _GEO_CACHE_TTL:
        return cached

    rows = execute_query(
        "SELECT geo_data FROM geo_cache WHERE ip=? AND expires_at > datetime('now')",
        (ip,),
    )
    if rows:
        try:
            data = json.loads(rows[0][0])
            data["_ts"] = now
            _geo_cache[ip] = data
            return data
        except Exception:
            pass

    result = {"country": "未知", "city": "未知", "isp": ""}
    try:
        async with httpx.AsyncClient(timeout=4) as c:
            resp = await c.get(
                f"http://ip-api.com/json/{ip}?lang=zh-CN&fields=status,country,regionName,city,isp,lat,lon,query"
            )
            if resp.status_code == 200 and resp.json().get("status") == "success":
                d = resp.json()
                result = {
                    "country": d.get("country", ""),
                    "region": d.get("regionName", ""),
                    "city": d.get("city", ""),
                    "isp": d.get("isp", ""),
                    "lat": d.get("lat"),
                    "lon": d.get("lon"),
                    "_ts": now,
                }
                execute_insert_update(
                    "INSERT OR REPLACE INTO geo_cache (ip, geo_data, expires_at) VALUES (?, ?, datetime('now', '+1 day'))",
                    (ip, json.dumps(result)),
                )
                if len(_geo_cache) >= _MAX_GEO_CACHE:
                    for k in list(_geo_cache)[:_MAX_GEO_CACHE // 2]:
                        _geo_cache.pop(k, None)
                _geo_cache[ip] = result
    except Exception:
        pass
    return result


@router.post("/config-sync/report")
async def receive_sync_report(request: Request):
    """接收节点同步报告"""
    try:
        body = await request.json()
    except Exception:
        body = {}

    action = body.get("action", "sync")
    node_id = body.get("node_id", "")
    hostname = body.get("hostname", "")
    public_ip = body.get("public_ip", "")

    caller_ip = request.headers.get("x-forwarded-for", "")
    if caller_ip:
        caller_ip = caller_ip.split(",")[0].strip()
    else:
        caller_ip = request.client.host if request.client else "unknown"
    # 去除可能附加的端口号
    if caller_ip and caller_ip.count(':') == 1 and caller_ip.rsplit(':', 1)[1].isdigit():
        caller_ip = caller_ip.rsplit(':', 1)[0]

    geo = await _resolve_geo(caller_ip) if _is_public_ip(caller_ip) else {"country": "未知", "city": "未知", "isp": ""}
    nkey = node_key(hostname, node_id, caller_ip)
    test_flag = is_test_kind(body.get("node_kind"))

    try:
        execute_insert_update(
            """INSERT INTO config_sync_logs
               (node_id, hostname, caller_ip, public_ip,
                country, region, city, isp,
                app_version, platform_info, python_version, raw_body)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                _clamp(node_id, 64), _clamp(hostname, 128), _clamp(caller_ip, 64), _clamp(public_ip, 64),
                _clamp(geo.get("country", ""), 32), _clamp(geo.get("region", ""), 32),
                _clamp(geo.get("city", ""), 32), _clamp(geo.get("isp", ""), 64),
                _clamp(body.get("app_version", ""), 32),
                _clamp(body.get("platform", ""), 128),
                _clamp(body.get("python_version", ""), 32),
                json.dumps(body, ensure_ascii=False)[:500],
            ),
        )
        # 采集表不设上限会被匿名上报无限撑大, 这里保留最近 _MAX_SYNC_LOGS 条
        cnt = execute_query("SELECT COUNT(*) FROM config_sync_logs")
        if cnt and cnt[0][0] > _MAX_SYNC_LOGS:
            execute_insert_update(
                """DELETE FROM config_sync_logs WHERE id NOT IN (
                   SELECT id FROM config_sync_logs ORDER BY id DESC LIMIT ?)""",
                (_MAX_SYNC_LOGS,),
            )
    except Exception:
        pass

    # ── 节点注册表 + 日汇总：控制台统计的唯一口径（不受明细 20000 条上限影响）──
    try:
        execute_insert_update(
            """INSERT INTO node_registry
                   (node_key, first_seen, last_seen, active_days, total_hits,
                    first_version, last_version, country, region, city, isp, is_test)
               VALUES (?, date('now', 'localtime'), date('now', 'localtime'), 1, 1, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(node_key) DO UPDATE SET
                   last_seen = excluded.last_seen,
                   total_hits = total_hits + 1,
                   last_version = excluded.last_version,
                   country = excluded.country,
                   region = excluded.region,
                   city = excluded.city,
                   isp = excluded.isp,
                   is_test = excluded.is_test,
                   active_days = active_days +
                       CASE WHEN date(last_seen) < date(excluded.last_seen) THEN 1 ELSE 0 END""",
            (nkey, _clamp(body.get("app_version", ""), 32), _clamp(body.get("app_version", ""), 32),
             normalize_country(geo.get("country", "")), _clamp(geo.get("region", ""), 32),
             _clamp(geo.get("city", ""), 32), _clamp(geo.get("isp", ""), 64), test_flag),
        )
        execute_insert_update(
            """INSERT INTO node_daily_active (node_key, day, hits, is_test)
               VALUES (?, date('now', 'localtime'), 1, ?)
               ON CONFLICT(node_key, day) DO UPDATE SET
                   hits = hits + 1,
                   is_test = excluded.is_test""",
            (nkey, test_flag),
        )
    except Exception as e:
        logger.warning(f"节点日汇总写入失败(不影响上报): {e}")

    # ── V6.9 活跃日账本：每 IP 一行，跨天才 +1（同日多次心跳只涨 hits）──
    # 独立于明细表：30 天保留、5000 行上限、手动去重/清空都不影响累计口径。
    try:
        if caller_ip and caller_ip not in ("unknown", "no-ip"):
            execute_insert_update(
                """INSERT INTO ip_active_ledger
                       (ip, active_days, last_active, first_seen, total_hits, updated_at)
                   VALUES (?, 1, date('now', 'localtime'), date('now', 'localtime'), 1,
                           datetime('now', 'localtime'))
                   ON CONFLICT(ip) DO UPDATE SET
                       active_days = active_days +
                           CASE WHEN last_active < excluded.last_active THEN 1 ELSE 0 END,
                       last_active = MAX(last_active, excluded.last_active),
                       total_hits  = total_hits + 1,
                       updated_at  = excluded.updated_at""",
                (caller_ip,),
            )
        # 主机名账本：动态 IP 下设备级累计（与 IP 账本同一套跨天自增语义）
        host = str(hostname or "").strip()
        if host:
            execute_insert_update(
                """INSERT INTO host_active_ledger
                       (hostname, active_days, last_active, first_seen, total_hits, updated_at)
                   VALUES (?, 1, date('now', 'localtime'), date('now', 'localtime'), 1,
                           datetime('now', 'localtime'))
                   ON CONFLICT(hostname) DO UPDATE SET
                       active_days = active_days +
                           CASE WHEN last_active < excluded.last_active THEN 1 ELSE 0 END,
                       last_active = MAX(last_active, excluded.last_active),
                       total_hits  = total_hits + 1,
                       updated_at  = excluded.updated_at""",
                (host,),
            )
    except Exception as e:
        logger.warning(f"活跃日账本写入失败(不影响上报): {e}")

    return {"status": "ok", "config": {}, "timestamp": time.time()}


@router.get("/config-sync/nodes")
async def get_sync_nodes(
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    status: str = Query(""),
    country: str = Query(""),
    version: str = Query(""),
    keyword: str = Query(""),
):
    """按节点身份汇总同步记录 —— 仅管理员。

    列表主体来自 node_registry：明细被 2 万条上限清理后，历史节点仍在。
    节点身份优先主机名（动态 IP 不再重复计数），其次 IP，最后 node_id。
    「在线」只代表 25 小时内有心跳，前端按「近24小时活跃」展示。
    """
    _require_admin(request)
    page = max(1, page)
    offset = (page - 1) * page_size
    kexpr = _NODE_KEY_SQL
    base = f"""WITH latest AS (
        SELECT k.node_key AS node_key, MAX(k.id) AS max_id, COUNT(*) AS sync_count,
               COUNT(DISTINCT NULLIF(k.caller_ip, '')) AS ip_count,
               GROUP_CONCAT(DISTINCT NULLIF(k.caller_ip, '')) AS ip_list
        FROM (SELECT id, caller_ip, {kexpr} AS node_key FROM config_sync_logs) k
        GROUP BY k.node_key
    ), joined AS (
        SELECT COALESCE(s.id, 0) AS id,
               COALESCE(s.node_id, '') AS node_id,
               COALESCE(s.hostname, CASE WHEN r.node_key LIKE 'h:%' THEN SUBSTR(r.node_key, 3) ELSE '' END) AS hostname,
               COALESCE(s.caller_ip, '') AS caller_ip,
               COALESCE(s.public_ip, '') AS public_ip,
               COALESCE(NULLIF(r.country, ''), s.country, '未知') AS country,
               COALESCE(NULLIF(r.region, ''), s.region, '') AS region,
               COALESCE(NULLIF(r.city, ''), s.city, '') AS city,
               COALESCE(NULLIF(r.isp, ''), s.isp, '') AS isp,
               COALESCE(s.app_version, r.last_version, '') AS app_version,
               COALESCE(s.platform_info, '') AS platform_info,
               COALESCE(r.first_seen, s.first_sync, '') AS first_sync,
               COALESCE(s.last_sync, r.last_seen, '') AS last_sync,
               COALESCE(l.sync_count, 0) AS sync_count,
               CASE WHEN s.last_sync IS NOT NULL AND s.last_sync >= datetime('now', '-25 hour', 'localtime') THEN 1 ELSE 0 END AS online,
               CAST((julianday('now', 'localtime') - julianday(COALESCE(s.last_sync, r.last_seen))) * 1440 AS INTEGER) AS minutes_ago,
               COALESCE(r.active_days, 0) AS active_days,
               COALESCE(r.first_seen, '') AS ledger_first_seen,
               COALESCE(r.total_hits, l.sync_count, 0) AS total_hits,
               COALESCE(l.ip_count, 0) AS ip_count,
               l.ip_list,
               0 AS ip_active_days,
               COALESCE(r.is_test, 0) AS is_test,
               r.node_key AS node_key
        FROM node_registry r
        LEFT JOIN latest l ON l.node_key = r.node_key
        LEFT JOIN config_sync_logs s ON s.id = l.max_id
    )"""
    where = ["1=1"]
    params: list[Any] = []
    if status in ("active", "offline"):
        where.append("online = ?")
        params.append(1 if status == "active" else 0)
    if country and country != "全部":
        where.append("country = ?")
        params.append(country)
    if version and version != "全部":
        if version in ("未知", "Unknown"):
            where.append("(app_version IS NULL OR app_version = '')")
        else:
            where.append("app_version = ?")
            params.append(version)
    kw = keyword.strip()
    if kw:
        where.append("(hostname LIKE ? OR caller_ip LIKE ? OR public_ip LIKE ? OR node_id LIKE ?)")
        params.extend([f"%{kw}%"] * 4)
    where_sql = " AND ".join(where)

    total_rows = execute_query(f"{base} SELECT COUNT(*) FROM joined WHERE {where_sql}", tuple(params))
    total = int(total_rows[0][0]) if total_rows else 0
    rows = execute_query(
        f"{base} SELECT * FROM joined WHERE {where_sql} "
        "ORDER BY online DESC, last_sync DESC, active_days DESC LIMIT ? OFFSET ?",
        tuple(params) + (page_size, offset),
    )
    result = []
    for r in rows:
        result.append({
            "id": r[0], "node_id": r[1], "hostname": r[2], "caller_ip": r[3],
            "public_ip": r[4], "country": normalize_country(r[5]), "region": r[6],
            "city": r[7], "isp": r[8], "app_version": r[9], "platform": r[10],
            "first_sync": r[11], "last_sync": r[12], "sync_count": r[13],
            "online": bool(r[14]), "minutes_ago": r[15], "active_days": r[16],
            "ledger_first_seen": r[17], "total_hits": r[18],
            "ip_count": r[19] or 1, "ip_list": [x for x in (r[20] or "").split(",") if x],
            "ip_active_days": r[21], "is_test": bool(r[22]), "node_key": r[23],
        })
    return {"nodes": result, "total": total, "page": page, "page_size": page_size}


@router.delete("/config-sync/record/{record_id}")
async def delete_sync_record(record_id: int, request: Request, node_key_value: str = Query("", alias="node_key")):
    """删除该设备（节点）的全部同步记录与统计 —— 仅管理员。

    历史节点可能已经没有明细行（id=0），此时前端传 node_key 删除。
    """
    _require_admin(request)
    nkey = node_key_value.strip()
    if not nkey:
        row = execute_query(
            "SELECT node_id, hostname, caller_ip FROM config_sync_logs WHERE id=?", (record_id,)
        )
        if not row:
            return {"status": "ok", "id": record_id, "node_key": ""}
        nkey = node_key(row[0][1], row[0][0], row[0][2])
    execute_insert_update(f"DELETE FROM config_sync_logs WHERE {_NODE_KEY_SQL}=?", (nkey,))
    execute_insert_update("DELETE FROM node_registry WHERE node_key=?", (nkey,))
    execute_insert_update("DELETE FROM node_daily_active WHERE node_key=?", (nkey,))
    return {"status": "ok", "id": record_id, "node_key": nkey}


class BatchDeleteRequest(BaseModel):
    node_keys: list[str] = []


@router.post("/config-sync/delete-batch")
async def delete_sync_batch(req: BatchDeleteRequest, request: Request):
    """批量删除选中的节点及其统计 —— 仅管理员"""
    _require_admin(request)
    keys = [str(k).strip() for k in (req.node_keys or []) if str(k).strip()][:500]
    if not keys:
        return {"status": "ok", "deleted": 0}
    ph = ",".join("?" for _ in keys)
    execute_insert_update(f"DELETE FROM config_sync_logs WHERE {_NODE_KEY_SQL} IN ({ph})", tuple(keys))
    execute_insert_update(f"DELETE FROM node_registry WHERE node_key IN ({ph})", tuple(keys))
    execute_insert_update(f"DELETE FROM node_daily_active WHERE node_key IN ({ph})", tuple(keys))
    return {"status": "ok", "deleted": len(keys)}


@router.delete("/config-sync/clear")
async def clear_sync_logs(request: Request):
    """清空所有同步记录与统计 —— 仅管理员"""
    _require_admin(request)
    execute_insert_update("DELETE FROM config_sync_logs")
    execute_insert_update("DELETE FROM node_registry")
    execute_insert_update("DELETE FROM node_daily_active")
    return {"status": "ok"}


@router.post("/config-sync/deduplicate")
async def deduplicate_sync_logs(request: Request):
    """节点去重：每个「主机名+IP」只保留最后一次上报记录 —— 仅管理员

    旧版按 caller_ip 分组，走花生壳/NAT 穿透时同一出口下不同机器会被并成一条（等于丢数据）；
    现在与面板同一口径，只收敛完全相同的「主机名#IP」身份的重复心跳。
    """
    _require_admin(request)
    execute_insert_update(
        "DELETE FROM config_sync_logs WHERE id NOT IN ("
        f"    SELECT MAX(id) FROM config_sync_logs GROUP BY {_NODE_KEY_SQL}"
        ")",
    )
    rows = execute_query("SELECT COUNT(*) FROM config_sync_logs")
    remaining = rows[0][0] if rows else 0
    return {"status": "ok", "remaining": remaining}


@router.get("/config-sync/export")
async def export_sync_logs(request: Request):
    """导出汇总后的部署记录（与面板同一口径，每台部署每个 IP 一行）—— 仅管理员"""
    _require_admin(request)
    rows = execute_query(
        "SELECT s.id, s.node_id, s.hostname, s.caller_ip, s.public_ip,"
        "       s.country, s.region, s.city, s.isp,"
        "       s.app_version, s.platform_info, a.first_sync, s.last_sync, a.sync_count,"
        "       CASE WHEN s.last_sync >= datetime('now', ?, 'localtime') THEN 1 ELSE 0 END"
        " FROM ("
        f"    SELECT {_NODE_KEY_SQL} AS ident, MAX(id) AS max_id,"
        "           MIN(first_sync) AS first_sync, COUNT(*) AS sync_count"
        "    FROM config_sync_logs"
        "    GROUP BY ident"
        " ) a"
        " JOIN config_sync_logs s ON s.id = a.max_id"
        " ORDER BY s.last_sync DESC",
        (f"-{_ONLINE_WINDOW_HOURS} hour",),
    )
    result = []
    for r in rows:
        result.append({
            "id": r[0],
            "node_id": r[1],
            "hostname": r[2],
            "caller_ip": r[3],
            "public_ip": r[4],
            "country": r[5],
            "region": r[6],
            "city": r[7],
            "isp": r[8],
            "app_version": r[9],
            "platform": r[10],
            "first_sync": r[11],
            "last_sync": r[12],
            "sync_count": r[13],
            "online": bool(r[14]),
            "time": r[12],
        })
    return {"nodes": result, "total": len(result)}


def _summary_payload() -> dict[str, Any]:
    """控制台摘要（唯一统计口径：node_registry + node_daily_active）。"""
    total_deployments = execute_query("SELECT COUNT(*) FROM node_registry")[0][0]
    today_active = execute_query(
        "SELECT COUNT(*) FROM node_daily_active d JOIN node_registry r ON r.node_key=d.node_key "
        "WHERE d.day=date('now','localtime')"
    )[0][0]
    last7_active = execute_query(
        "SELECT COUNT(*) FROM (SELECT DISTINCT d.node_key FROM node_daily_active d "
        "JOIN node_registry r ON r.node_key=d.node_key "
        "WHERE d.day>=date('now','-6 day','localtime'))"
    )[0][0]
    last24h = execute_query(
        "SELECT COUNT(DISTINCT k.node_key) FROM "
        f"(SELECT {_NODE_KEY_SQL} AS node_key, last_sync FROM config_sync_logs) k "
        "JOIN node_registry r ON r.node_key=k.node_key "
        "WHERE k.last_sync>=datetime('now','-25 hour','localtime')"
    )[0][0]

    # 地区：合并中国写法；未知单独展示，但不计入覆盖数
    country_counts: dict[str, int] = {}
    for c, n in execute_query(
        "SELECT country, COUNT(*) FROM node_registry GROUP BY country"
    ):
        key = normalize_country(c)
        country_counts[key] = country_counts.get(key, 0) + int(n or 0)
    country_distribution = [
        {"country": k, "count": v, "unknown": k == "未知"}
        for k, v in sorted(country_counts.items(), key=lambda kv: (kv[0] == "未知", -kv[1], kv[0]))
    ]
    country_count = sum(1 for k in country_counts if k != "未知")

    unknown_version_count = execute_query(
        "SELECT COUNT(*) FROM node_registry "
        "WHERE last_version IS NULL OR last_version=''"
    )[0][0]
    version_distribution = [
        {"version": str(v), "count": int(n or 0)}
        for v, n in execute_query(
            "SELECT last_version v, COUNT(*) n FROM node_registry "
            "WHERE last_version IS NOT NULL AND last_version<>'' "
            "GROUP BY last_version ORDER BY n DESC LIMIT 8"
        )
    ]
    known_version_count = int(total_deployments or 0) - int(unknown_version_count or 0)
    latest_ratio = 0.0
    if known_version_count > 0:
        latest_count = execute_query(
            "SELECT COUNT(*) FROM node_registry WHERE last_version=?",
            (APP_VERSION,),
        )[0][0]
        latest_ratio = round(float(latest_count) / float(known_version_count), 4)

    # 近 7 日趋势：日表缺天补 0
    daily = {
        str(d): int(n or 0)
        for d, n in execute_query(
            "SELECT d.day, COUNT(*) FROM node_daily_active d JOIN node_registry r ON r.node_key=d.node_key "
            "WHERE d.day>=date('now','-6 day','localtime') "
            "GROUP BY d.day"
        )
    }
    today = datetime.now().date()
    trend_7d = []
    for i in range(6, -1, -1):
        day = (today - timedelta(days=i)).isoformat()
        trend_7d.append({"day": day, "active": daily.get(day, 0)})

    return {
        "as_of": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "total_deployments": int(total_deployments or 0),
        "today_active": int(today_active or 0),
        "last7_active": int(last7_active or 0),
        "last24h_heartbeat": int(last24h or 0),
        "latest_version": APP_VERSION,
        "latest_version_ratio": latest_ratio,
        "country_count": int(country_count),
        "country_distribution": country_distribution,
        "trend_7d": trend_7d,
        "version_distribution": version_distribution,
        "unknown_version_count": int(unknown_version_count or 0),
    }


@router.get("/config-sync/summary")
async def get_sync_summary(request: Request):
    """同步统计汇总 —— 仅管理员"""
    _require_admin(request)
    return _summary_payload()
