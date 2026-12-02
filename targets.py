"""按目标结算价查找门店。一次搜索固定候选清单，分批核价。"""
import asyncio
import json
import math
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from luckin import rows, upstream, reuse_connection, pickup_access, navigation
from pricing import MatchError, drink_request, match_drink, preview_sku
from storage import comparison_policy, Store, database, get_favorite_coffee

SHANGHAI = timezone(timedelta(hours=8))
EARTH_M = 6371000
BATCH = 6


class Target(BaseModel):
    radius_m: int = Field(default=5000, gt=0, le=20000)
    target_yuan: Decimal = Field(default=Decimal("9.90"), ge=0, decimal_places=2)


def set_target_policy(radius_m: int = 5000, target_yuan: Decimal = Decimal("9.90")) -> dict:
    """独立保存「找找9.9」的半径和目标价；日常比价规则不变。"""
    policy = Target(radius_m=radius_m, target_yuan=target_yuan)
    with database() as db:
        db.execute("INSERT OR REPLACE INTO target_settings VALUES (1,?)", (policy.model_dump_json(),))
    return policy.model_dump(mode="json")


def distance(origin, lat, lon):
    a, b = map(math.radians, (origin.latitude, lat))
    h = math.sin((a-b)/2)**2 + math.cos(a)*math.cos(b)*math.sin(math.radians(lon-origin.longitude)/2)**2
    return EARTH_M * 2 * math.asin(min(1, math.sqrt(h)))


async def discover(origin, radius):
    points = [(origin.latitude, origin.longitude)]
    for fraction, count in ((0.45, 4), (0.85, 8)):
        for i in range(count):
            angle = i * math.tau / count
            delta = math.degrees(radius * fraction / EARTH_M)
            points.append((origin.latitude + delta * math.cos(angle),
                           origin.longitude + delta * math.sin(angle) / math.cos(math.radians(origin.latitude))))
    gate = asyncio.Semaphore(1)

    async def query(lat, lon):
        async with gate:
            await asyncio.sleep(0.35)
            return rows(await upstream("queryShopList", dict(latitude=lat, longitude=lon)))

    groups = await asyncio.gather(*(query(*p) for p in points), return_exceptions=True)
    shops, failed = {}, []
    for point, group in zip(points, groups):
        if isinstance(group, Exception):
            failed.append(point)
            continue
        for shop in group:
            lat, lon = shop.get("latitude"), shop.get("longitude")
            if lat is None or lon is None:
                continue
            meters = distance(origin, float(lat), float(lon))
            if meters <= radius:
                shops[int(shop["deptId"])] = dict(store_id=int(shop["deptId"]), store=shop["deptName"],
                    distance_m=round(meters), **navigation(shop), **pickup_access(shop["deptName"], shop.get("deptTags")), status=shop.get("workStatus", "未知"))
    shops.setdefault(origin.deptId, dict(store_id=origin.deptId, store=origin.deptName, distance_m=0, **navigation(origin.model_dump()), **pickup_access(origin.deptName), status="未知"))
    coverage = dict(sample_points=len(points), failed_points=failed, discovered=len(shops),
                    farthest_discovered_m=max(s["distance_m"] for s in shops.values()),
                    scope="中心与两圈抽样；结果仅覆盖返回且位于半径内的门店。")
    return sorted(shops.values(), key=lambda s: (s["distance_m"], s["store_id"])), coverage


async def find_target_coffee(radius_m: int | None = None, target_yuan: Decimal | None = None,
                             scan_id: str | None = None, offset: int = 0,
                             source: Literal["manual","scheduled"] = "manual",
                             mode: Literal["all","nearest","history"] | None = None) -> dict:
    """「找找9.9」按默认饮品规格多点查目标结算价。继续用 scan_id 和 next_offset 逐批调用，直到 next_offset 为空。"""
    run_id = scan_id or uuid4().hex
    if scan_id is None:
        with database() as db:
            db.execute("INSERT INTO check_runs(id,started,source) VALUES (?,?,?)",
                       (run_id, datetime.now(SHANGHAI).isoformat(timespec="seconds"), source))
    try:
        async with reuse_connection():
            return await search_page(radius_m, target_yuan, scan_id, offset, run_id, mode or ("history" if source=="scheduled" else "all"))
    except Exception:
        with database() as db:
            db.execute("UPDATE check_runs SET failed=1 WHERE id=?", (run_id,))
        raise


async def search_page(radius_m, target_yuan, scan_id, offset, run_id=None, mode="all"):
    if scan_id is None:
        if offset:
            raise ValueError("续查需要 scan_id")
        prefs = get_favorite_coffee()
        origin = Store.model_validate(prefs.get("default_store"))
        drink, options = drink_request(prefs, None, None)
        with database() as db:
            saved = db.execute("SELECT policy FROM target_settings WHERE id=1").fetchone()
        policy = Target.model_validate_json(saved[0]) if saved else Target()
        policy = Target(radius_m=radius_m if radius_m is not None else policy.radius_m,
                        target_yuan=target_yuan if target_yuan is not None else policy.target_yuan)
        shops, coverage = await discover(origin, policy.radius_m)
        # 锁定默认饮品的商品和 SKU，确保跨批次匹配同一规格。
        anchor = None
        for candidate in shops:
            if candidate["status"] not in ("营业中", "未知"):
                continue
            try:
                anchor = await match_drink(candidate["store_id"], drink, options)
                break
            except MatchError:
                continue
        if mode == "history" and anchor:
            since = (datetime.now(SHANGHAI)-timedelta(days=30)).isoformat()
            with database() as db:
                history = {sid: (cents, stamp) for sid, cents, stamp in db.execute("""
                    SELECT store_id, cents, observed FROM (
                        SELECT store_id,cents,observed,ROW_NUMBER() OVER (
                            PARTITION BY store_id ORDER BY cents, observed DESC) AS rn
                        FROM price_history WHERE sku=? AND kind='checkout' AND observed>=?
                    ) WHERE rn=1""", (anchor["skuCode"],since))}
            for shop in shops:
                if shop["store_id"] in history:
                    cents, stamp = history[shop["store_id"]]
                    shop.update(historical_low_yuan=cents/100, historical_low_at=stamp)
            shops.sort(key=lambda shop: (shop.get("pickup_access")!="未发现取餐限制",
                                         shop.get("historical_low_yuan",math.inf),shop["distance_m"]))
        state = dict(origin_id=origin.deptId,mode=mode,shops=shops, coverage=coverage, drink=drink, options=options,
                     product_id=anchor["productId"] if anchor else None, sku=anchor["skuCode"] if anchor else None, policy=policy.model_dump(mode="json"))
        scan_id = run_id or uuid4().hex
        with database() as db:
            db.execute("DELETE FROM target_hits WHERE scan_id IN (SELECT id FROM target_scans WHERE created < unixepoch()-86400)")
            db.execute("DELETE FROM target_scans WHERE created < unixepoch()-86400")
            db.execute("INSERT INTO target_scans VALUES (?,unixepoch(),?)", (scan_id,json.dumps(state)))
    else:
        if radius_m is not None or target_yuan is not None:
            raise ValueError("续查沿用本次搜索条件")
        with database() as db:
            row = db.execute("SELECT state FROM target_scans WHERE id=? AND created>=unixepoch()-86400",(scan_id,)).fetchone()
        if not row:
            raise ValueError("搜索已过期，请重新开始")
        state = json.loads(row[0])
    if offset < 0 or offset >= len(state["shops"]):
        raise ValueError("无效的分页位置")
    gate = asyncio.Semaphore(1)

    async def quote(shop):
        async with gate:
            try:
                if state.get("mode")=="nearest" and shop.get("pickup_access")!="未发现取餐限制":
                    raise MatchError("快查跳过：" + shop.get("pickup_access","通行待确认"))
                if shop["status"] not in ("营业中","未知"):
                    raise MatchError("门店状态：" + shop["status"])
                if state["sku"] is None:
                    raise MatchError("未找到可核对的目标规格")
                p = await match_drink(shop["store_id"], state["drink"], state["options"])
                if (p["productId"],p["skuCode"]) != (state["product_id"],state["sku"]):
                    raise MatchError("不同款规格")
                preview = await preview_sku(shop["store_id"],p["productName"],p["productId"],p["skuCode"])
                price = Decimal(str(preview["checkout"]["discountPrice"]))
                if not price.is_finite() or price < 0:
                    raise ValueError()
                return dict(**shop, preview_ref=preview.get("preview_ref"), checkout_yuan=float(price), meets_target=price<=Decimal(state["policy"]["target_yuan"]),
                            checked_at=datetime.now(SHANGHAI).isoformat(timespec="seconds"))
            except MatchError as exc:
                return dict(**shop, reason=str(exc))
            except Exception:
                return dict(**shop, reason="未取得有效结算预览")
    shops = state["shops"][offset:offset+BATCH]
    # Replaying a completed page must not consume another retry or change a recorded quote.
    with database() as db:
        cached = {sid: json.loads(raw) for sid,raw in db.execute(
            "SELECT store_id,result FROM check_results WHERE run=?", (scan_id,))}
    batch = []
    retry_queue = []
    for shop in shops:
        sid = shop["store_id"]
        if sid in cached:
            batch.append(cached[sid])
            continue
        result = await quote(shop)
        if ("reason" in result and shop.get("pickup_access") == "未发现取餐限制"
                and shop.get("status") == "营业中" and state.get("sku")):
            retry_queue.append((len(batch), shop, result["reason"]))
        batch.append(result)
    for index, shop, initial_reason in retry_queue:
        result = await quote(shop)
        result["retry"] = dict(initial_reason=initial_reason,
                               outcome="补查成功" if "checkout_yuan" in result else "仍未核价",
                               at=datetime.now(SHANGHAI).isoformat(timespec="seconds"))
        batch[index] = result
    valid = [s for s in batch if "checkout_yuan" in s]
    hits = [s for s in valid if s["meets_target"]]
    # 只允许根据本次真实核价结果生成提醒。
    with database() as db:
        db.execute("INSERT OR IGNORE INTO check_runs(id,started,source) VALUES (?,?,?)",
                   (scan_id,datetime.now(SHANGHAI).isoformat(timespec="seconds"),"manual"))
        db.execute("UPDATE check_runs SET discovered=?, failed=0 WHERE id=?", (len(state["shops"]),scan_id))
        db.executemany("INSERT OR REPLACE INTO check_results VALUES (?,?,?)",
                       [(scan_id,r["store_id"],json.dumps(r)) for r in batch])
        db.executemany("DELETE FROM target_hits WHERE scan_id=? AND store_id=?",
                       [(scan_id, result["store_id"]) for result in batch])
        for hit in hits:
            db.execute("INSERT OR REPLACE INTO target_hits VALUES (?,?,?)",
                       (scan_id,hit["store_id"],json.dumps(hit)))
    end = offset + len(batch)
    quick_hit = state.get("mode") == "nearest" and bool(hits)
    if quick_hit:
        with database() as db:
            db.execute("INSERT OR IGNORE INTO quick_stops VALUES (?)",(scan_id,))
    summary = run_summary(scan_id)
    with database() as db:
        results = [json.loads(r[0]) for r in db.execute("SELECT result FROM check_results WHERE run=?", (scan_id,))]
    advice = switch_advice(results, state.get("origin_id"))
    nearest = min(hits,key=lambda r:r["distance_m"]) if quick_hit else None
    closer_unverified = sum(r["distance_m"] <= nearest["distance_m"] and "checkout_yuan" not in r
                            and r.get("pickup_access")=="未发现取餐限制" for r in results) if nearest else 0
    return dict(scan_id=scan_id,next_offset=end if not quick_hit and end<len(state["shops"]) else None,
                nearest_verified_hit=nearest, closer_unverified=closer_unverified, switch_advice=advice,
                summary=summary,policy=state["policy"],coverage=state["coverage"],stores=batch,matched=hits,
                batch_quoted=len(valid),batch_unverified=len(batch)-len(valid),
                batch_lowest_yuan=min((s["checkout_yuan"] for s in valid),default=None))


def switch_advice(results, origin_id):
    original = next((r for r in results if r["store_id"]==origin_id), None)
    radius, threshold = comparison_policy()
    eligible = [r for r in results if r["store_id"]!=origin_id and "checkout_yuan" in r
                and r.get("pickup_access")=="未发现取餐限制" and (radius is None or r["distance_m"]<=radius)]
    candidate = min(eligible,key=lambda r:(r["checkout_yuan"],r["distance_m"]),default=None)
    advice = dict(original=original, candidate=candidate, radius_m=radius, min_saving_yuan=threshold)
    if not original or "checkout_yuan" not in original:
        return dict(**advice,decision="原店缺少结算价")
    if original.get("pickup_access")!="未发现取餐限制":
        return dict(**advice,decision="请先确认原店通行条件")
    if not candidate:
        return dict(**advice,decision="已核价门店中没有符合距离和通行条件的替代门店")
    gap = round(original["checkout_yuan"]-candidate["checkout_yuan"],2)
    return dict(**advice,saved_yuan=gap,decision="可换店" if gap>0 and gap>=threshold else "留在原店")


def collect_target_alerts(scan_id: str) -> list[dict]:
    """定时任务在每个有命中的批次取出新增达标提醒；同一门店在上海时间同一天最多返回一次。"""
    today = datetime.now(SHANGHAI).date().isoformat()
    result = []
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        for sid, raw in db.execute("SELECT store_id,quote FROM target_hits WHERE scan_id=?", (scan_id,)):
            quote = json.loads(raw)
            if quote["checked_at"][:10] == today and db.execute(
                "INSERT OR IGNORE INTO target_alerts VALUES (?,?)",(today,sid)).rowcount:
                result.append(quote)
    return result


def run_summary(scan_id):
    with database() as db:
        stopped=db.execute("SELECT 1 FROM quick_stops WHERE id=?", (scan_id,)).fetchone()
        started,source,total,failed = db.execute(
            "SELECT started,source,discovered,failed FROM check_runs WHERE id=?", (scan_id,)).fetchone()
        results = [json.loads(r[0]) for r in db.execute("SELECT result FROM check_results WHERE run=?", (scan_id,))]
    quotes = sorted((r for r in results if "checkout_yuan" in r),key=lambda r:(r["checkout_yuan"],r["distance_m"]))
    unrestricted = [r for r in quotes if r.get("pickup_access") == "未发现取餐限制"]
    groups = {"取餐受限": [], "通行待确认": [], "已打烊或暂停营业": [], "其余未核价": []}
    retries = []
    for row in sorted(results, key=lambda item: item["distance_m"]):
        access = row.get("pickup_access")
        if access == "明确限制":
            groups["取餐受限"].append(row)
        elif access == "通行待确认":
            groups["通行待确认"].append(row)
        elif row.get("status", "未知") not in ("营业中", "未知"):
            groups["已打烊或暂停营业"].append(row)
        elif "checkout_yuan" not in row:
            groups["其余未核价"].append(row)
        if row.get("retry"):
            retries.append(row)
    return dict(scan_id=scan_id, started=started, source=source, store_groups=groups, retries=retries,
                status="快查命中" if stopped else "完成" if total is not None and total==len(results) else ("失败" if failed else "尚未完成"),
                discovered=total, checked=len(results), quoted=len(quotes), hits=sum(r["meets_target"] for r in quotes),
                lowest=next(iter(quotes),None), lowest_without_known_restriction=next(iter(unrestricted),None))


def get_check_history(day: str | None = None) -> list[dict]:
    """啡比今天查过了吗？返回上海日期内目标查价的手动和定时记录、进度、达标数及两类最低价。"""
    day = day or datetime.now(SHANGHAI).date().isoformat()
    datetime.strptime(day,"%Y-%m-%d")
    with database() as db:
        ids = db.execute("SELECT id FROM check_runs WHERE substr(started,1,10)=? ORDER BY started DESC", (day,)).fetchall()
    return [run_summary(row[0]) for row in ids]
