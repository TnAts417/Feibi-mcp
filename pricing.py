import asyncio
import json
from amap import RoutePoint, walking_route
from datetime import datetime, timedelta, timezone
from statistics import mean
from typing import Literal
from storage import comparison_policy, list_places, get_price_history
from decimal import Decimal, InvalidOperation
from typing import Optional, Annotated
from pydantic import BaseModel, Field
from uuid import uuid4
from luckin import navigation, rows, upstream, pickup_access
from storage import save_prices, Store, database, get_favorite_coffee, get_recent_store


class Quote(BaseModel):
    label: str = Field(description="门店、饮品及规格")
    payable_cents: int = Field(ge=0, description="相同数量、同一币种的券后应付总价，单位分")


def variant(product):
    # SKU identifies the sellable item. Include returned option IDs to catch customizations.
    options = sorted((attr["attributeId"], sorted(opt["attributeId"] for opt in attr["productSubAttrs"]
                      if opt.get("selected") or len(attr["productSubAttrs"]) == 1))
                     for attr in product.get("productAttrs") or [])
    return product["productId"], product["skuCode"], options


class MatchError(ValueError):
    pass


def drink_request(prefs, coffee, overrides):
    drink = (coffee or prefs.get("coffee") or "").strip()
    if not drink:
        raise ValueError("请指定饮品或先设置默认咖啡")
    options = dict(prefs.get("options", {})) if drink == prefs.get("coffee") else {}
    options.update(overrides or {})
    return drink, options


async def match_drink(store, drink, options, target=None):
    query = " ".join([drink, *options.values()])
    products = rows(await upstream("searchProductForMcp", dict(deptId=store, query=query)))
    candidates = [p for p in products if not p.get("fallback") and drink in p.get("productName", "")]
    if not candidates:
        raise MatchError("没有找到这款饮品")
    exact = [p for p in candidates if p["productName"] == drink]
    candidates = exact or candidates
    matched = []
    missing = []
    for product in candidates:
        selected = {(a["attributeName"], v["attributeName"]) for a in product.get("productAttrs", [])
                    for v in a["productSubAttrs"] if v.get("selected") or len(a["productSubAttrs"]) == 1}
        unmatched = set(options.items()) - selected
        if unmatched:
            missing.append(unmatched)
        elif product.get("skuCode") and product.get("productId") and (target is None or variant(product) == target):
            matched.append(product)
    if len(matched) == 1:
        return matched[0]
    if len(missing) == len(candidates):
        details = " / ".join(sorted({k + "=" + v for group in missing for k, v in group}))
        raise MatchError("未匹配指定规格：" + details)
    raise MatchError("未匹配到唯一的同款 SKU")


async def update_coffee_options(options: dict[str, str]) -> dict:
    """永久修改指定口味字段，例如 {"温度":"热"}，保留门店及其他偏好。"""
    prefs = get_favorite_coffee()
    drink, merged = drink_request(prefs, None, options)
    if not prefs.get("store_id") or not options:
        raise ValueError("需要默认门店及要修改的规格")
    await match_drink(prefs["store_id"], drink, merged)
    updated = dict(prefs, options=merged, taste=" ".join(merged.values()))
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT data FROM settings WHERE id=1").fetchone()
        if not row or json.loads(row[0]) != prefs:
            raise ValueError("偏好已更新，请重试")
        db.execute("UPDATE settings SET data=? WHERE id=1", (json.dumps(updated),))
    return updated


async def preview_coffee(store_id: Optional[int] = None, coffee: Optional[str] = None,
                         temporary_options: Optional[dict[str, str]] = None) -> dict:
    """预览指定门店一杯咖啡的结算金额和优惠。默认使用收藏，临时口味只影响本次。"""
    prefs = get_favorite_coffee()
    drink, options = drink_request(prefs, coffee, temporary_options)
    store = store_id or prefs.get("store_id")
    if not store:
        raise ValueError("请提供门店 ID")
    product = await match_drink(store, drink, options)
    return await preview_sku(store, product["productName"], product["productId"], product["skuCode"])


def discount_details(checkout):
    names = []
    def read_names(value):
        if isinstance(value, dict):
            name = value.get("couponName")
            if isinstance(name,str) and name.strip() and name.strip() not in names:
                names.append(name.strip())
            for child in value.values():
                read_names(child)
        elif isinstance(value,list):
            for child in value:
                read_names(child)
    read_names(checkout)
    codes = checkout.get("couponCodeList") or []
    return dict(original_yuan=checkout.get("totalInitialPrice"), discount_yuan=checkout.get("privilegeMoney"),
                coupon_names=names, coupon_count=len(codes),
                coupon_status="已返回券名" if names else ("券名未知" if codes else "未提供券信息"))


async def preview_sku(store, name, product_id, sku):
    item = dict(amount=1, productId=product_id, skuCode=sku)
    reply = await upstream("previewOrder", dict(deptId=store, productList=[item]))
    if isinstance(reply, list):
        reply = json.loads(reply[0]["text"])
    if reply.get("code") != 0:
        raise ValueError("结算预览失败：" + str(reply.get("msg", "")))
    checkout = reply["data"]
    price = checkout.get("discountPrice")
    ref = None
    if price is not None:
        try:
            amount = Decimal(str(price))
        except InvalidOperation:
            amount = Decimal("NaN")
        if amount.is_finite() and amount >= 0:
            ref = uuid4().hex
            with database() as db:
                db.execute("INSERT INTO preview_refs VALUES (?,?,?,?,?,?,?)",
                           (ref,store,name,product_id,sku,int(round(amount*100)),datetime.now(timezone.utc).isoformat()))
                db.execute("INSERT INTO preview_discounts VALUES (?,?)",(ref,json.dumps(discount_details(checkout))))
            save_prices([dict(store_id=store, product=name, sku=sku, estimate_yuan=float(amount))], "checkout")
    return dict(preview_ref=ref,store_id=store, product=name, sku=sku, checkout=reply["data"])


def closing_soon(shop, now):
    if shop.get("workStatus") != "营业中":
        return False
    try:
        hour, minute = map(int, shop["workTimeEnd"].split(":"))
        remaining = (hour * 60 + minute - now.hour * 60 - now.minute) % 1440
        return remaining <= 30
    except (KeyError, ValueError, AttributeError):
        return False


async def find_cheapest_coffee(
    quotes: Optional[list[Quote]] = None,
    coffee: Optional[str] = None,
    latitude: Annotated[Optional[float], Field(ge=-90, le=90)] = None,
    longitude: Annotated[Optional[float], Field(ge=-180, le=180)] = None,
    base_store: Optional[Store] = None,
    temporary_options: Optional[dict[str, str]] = None,
    place: Optional[str] = None,
    open_only: bool = False,
    radius_m: Annotated[Optional[int], Field(ge=0)] = None,
    min_saving_yuan: Annotated[Optional[float], Field(ge=0, allow_inf_nan=False)] = None,
    price_type: Optional[Literal["estimate", "checkout"]] = None,
    limit: Annotated[Optional[int], Field(ge=1, le=8)] = None,
) -> list[dict]:
    """传饮品名、经纬度，比较最近 limit 家门店同一商品规格的实时预估价（人民币元）。裸调用“比一下”优先预览原店，达到目标价即返回。用户明确问有没有更便宜时传 price_type=checkout 比较多店：省略坐标优先使用已保存坐标的默认门店，其次使用最近订单门店，可用 base_store 指定原店；省略饮品取收藏。也可只传 quotes。open_only 仅选已确认营业门店；radius_m 为直线距离；min_saving_yuan 为换店门槛；place 选命名地点；price_type=checkout 逐店预览并按结算金额排序。"""
    daily = not open_only and all(value is None for value in (
        quotes, coffee, latitude, longitude, base_store, temporary_options, place,
        radius_m, min_saving_yuan, price_type, limit))
    price_type = price_type or ("checkout" if daily else "estimate")
    limit = limit or 3
    target_yuan = None
    if daily:
        with database() as db:
            policy = db.execute("SELECT policy FROM target_settings WHERE id=1").fetchone()
        target_yuan = Decimal(str(json.loads(policy[0])["target_yuan"])) if policy else Decimal("9.90")
        open_only = True
    if place is not None:
        saved = list_places().get(place.strip())
        if not saved or base_store:
            raise ValueError("请指定一个已保存地点或基准门店")
        base_store = Store.model_validate(saved)
    if quotes is not None:
        if not quotes or open_only or price_type != "estimate" or radius_m is not None or min_saving_yuan is not None or any(v is not None for v in (coffee, latitude, longitude, base_store, temporary_options)):
            raise ValueError("请单独提供非空 quotes，或提供饮品名及经纬度")
        return [q.model_dump() for q in sorted(quotes, key=lambda q: q.payable_cents)]
    if (latitude is None) != (longitude is None) or (base_store and latitude is not None):
        raise ValueError("请提供一对经纬度，或指定基准门店")
    if latitude is None:
        base_store = base_store or Store.model_validate(get_favorite_coffee().get("default_store") or get_recent_store())
        latitude, longitude = base_store.latitude, base_store.longitude
    prefs = get_favorite_coffee()
    coffee, options = drink_request(prefs, coffee, temporary_options)
    shops = sorted(rows(await upstream("queryShopList", dict(latitude=latitude, longitude=longitude))),
                   key=lambda item: float(item["distance"]))
    if base_store:
        official = next((s for s in shops if int(s["deptId"]) == base_store.deptId), {})
        shops.insert(0, {**base_store.model_dump(), **official, "distance": 0})
    default_radius, default_saving = comparison_policy()
    radius_m = default_radius if radius_m is None else radius_m
    min_saving_yuan = default_saving if min_saving_yuan is None else min_saving_yuan
    now = datetime.now(timezone(timedelta(hours=8)))
    attempted = 0
    ranked, skipped, seen = [], [], set()
    target = None
    for shop in shops:
        store = int(shop["deptId"])
        if store in seen:
            continue
        status = shop.get("workStatus") or "未知"
        original = bool(base_store and store == base_store.deptId)
        if radius_m is not None and float(shop["distance"]) * 1000 > radius_m:
            continue
        if status != "营业中" and (open_only or status != "未知"):
            if original:
                skipped.append(dict(store_id=store, store=shop["deptName"], distance_km=0,
                                    work_status=status, reason="原店营业状态：" + status))
                seen.add(store)
            continue
        seen.add(store)
        attempted += 1
        entry = dict(**navigation(shop), **pickup_access(shop["deptName"], shop.get("deptTags")), store_id=store, store=shop["deptName"], distance_km=shop["distance"],
                     work_status=status, closes_at=shop.get("workTimeEnd"), closing_soon=closing_soon(shop, now))
        if daily and entry["pickup_access"] != "未发现取餐限制":
            skipped.append(dict(**entry, reason=entry["pickup_access"]))
            attempted -= 1
            continue
        try:
            product = await match_drink(store, coffee, options, target)
            entry.update(product_id=product["productId"], product=product["productName"], sku=product["skuCode"])
            try:
                price = Decimal(str(product.get("estimatePrice")))
                if price.is_finite() and price >= 0:
                    entry["estimate_yuan"] = float(price)
            except InvalidOperation:
                pass
            if "estimate_yuan" not in entry and price_type == "estimate":
                raise MatchError("缺少有效预估价")
            target = variant(product)
            if price_type == "checkout":
                try:
                    preview = await preview_sku(store, entry["product"], entry["product_id"], entry["sku"])
                    amount = Decimal(str(preview["checkout"].get("discountPrice")))
                    if not amount.is_finite() or amount < 0:
                        raise ValueError()
                    entry.update(checkout_yuan=float(amount), preview_ref=preview.get("preview_ref"))
                except Exception:
                    raise MatchError("未取得有效结算预览价")
            ranked.append(entry)
            if daily and original and amount <= target_yuan:
                entry["decision"] = "原店已达目标价"
                break
        except MatchError as exc:
            skipped.append(dict(**entry, reason=str(exc)))
        except InvalidOperation:
            skipped.append(dict(**entry, reason="缺少有效预估价"))
        except Exception:
            skipped.append(dict(**entry, reason="门店商品查询失败"))
        if attempted == limit:
            break
    save_prices([r for r in ranked if "estimate_yuan" in r], "estimate")
    key = "estimate_yuan"
    if price_type == "checkout":
        key = "checkout_yuan"
    if base_store:
        baseline = next((x[key] for x in ranked if x["store_id"] == base_store.deptId), None)
        for entry in ranked + skipped:
            entry["is_base_store"] = entry["store_id"] == base_store.deptId
            entry["difference_yuan"] = (round(entry[key] - baseline, 2)
                                        if baseline is not None and key in entry else None)
    for entry in ranked + skipped:
        entry.update(quoted_stores=len(ranked), checked_stores=len(seen))
    ranked.sort(key=lambda row: (row[key], not row.get("is_base_store"), row["distance_km"]))
    if ranked:
        best = ranked[0]
        original_quote = next((r for r in ranked if r.get("is_base_store")), None)
        if original_quote and round(original_quote[key] - best[key], 2) < min_saving_yuan:
            best = original_quote
        best.update(recommended=True, min_saving_yuan=min_saving_yuan, radius_m=radius_m)
    if daily and ranked:
        chosen = next(r for r in ranked if r.get("recommended"))
        chosen.setdefault("decision", "留在原店" if chosen.get("is_base_store") else "推荐附近门店")
        if not chosen.get("is_base_store"):
            difference = chosen["difference_yuan"]
            chosen["saving_yuan"] = -difference if difference is not None else None
            try:
                origin = RoutePoint.model_validate(navigation(base_store.model_dump())["route_point"])
                destination = RoutePoint.model_validate(chosen.get("route_point"))
            except (KeyError, ValueError):
                route = {"route_status": "门店坐标不完整，无法规划步行路线"}
            else:
                try:
                    route = await asyncio.wait_for(walking_route(origin, destination), timeout=30)
                except (TimeoutError, asyncio.TimeoutError):
                    route = {"route_status": "步行路线查询超时"}
            chosen["walking_route"] = route
        chosen["target_yuan"] = float(target_yuan)
        if chosen.get("preview_ref"):
            chosen["discount_comparison"] = await explain_discount(after_ref=chosen["preview_ref"])
        original = next((r for r in ranked + skipped if r.get("is_base_store")), None)
        return [chosen, original] if original and original is not chosen else [chosen]
    return ranked + skipped

    
async def preview_cheapest_coffee(
    coffee: Optional[str] = None, base_store: Optional[Store] = None,
    temporary_options: Optional[dict[str, str]] = None,
    limit: Annotated[int, Field(ge=1, le=8)] = 3,
) -> dict:
    """实时比价后直接预览最低报价门店的一杯咖啡。同价优先原店，返回预估价和结算价。"""
    results = await find_cheapest_coffee(coffee=coffee, base_store=base_store,
                                         temporary_options=temporary_options, limit=limit)
    valid = [row for row in results if "estimate_yuan" in row]
    if not valid:
        return dict(comparison=results, preview=None)
    best = min(valid, key=lambda row: (row["estimate_yuan"], not row.get("is_base_store")))
    preview = await preview_sku(best["store_id"], best["product"], best["product_id"], best["sku"])
    return dict(comparison=results, selected_store=best["store"], estimate_yuan=best["estimate_yuan"],
                checkout_yuan=preview["checkout"].get("discountPrice"), preview=preview)

    
async def compare_price_history(price_type: Literal["estimate", "checkout"] = "estimate",
                                place: Optional[str] = None, coffee: Optional[str] = None) -> dict:
    """查询当前基准门店同 SKU 价格，对比过去 30 个上海自然日（不含今天）的每日均价。"""
    prefs = get_favorite_coffee()
    store = list_places().get(place.strip()) if place else prefs.get("default_store")
    if not store:
        raise ValueError("未找到指定地点或默认门店")
    drink, options = drink_request(prefs, coffee, None)
    product = await match_drink(store["deptId"], drink, options)
    sku = product["skuCode"]
    if price_type == "checkout":
        preview = await preview_sku(store["deptId"], product["productName"], product["productId"], sku)
        raw = preview["checkout"].get("discountPrice")
    else:
        raw = product.get("estimatePrice")
    amount = Decimal(str(raw))
    if not amount.is_finite() or amount < 0:
        raise ValueError("缺少有效当前价格")
    today = datetime.now(timezone(timedelta(hours=8))).date()
    history = get_price_history(today - timedelta(days=30), today - timedelta(days=1), store["deptId"], sku)
    days = {}
    for point in history["observations"]:
        if point["kind"] == price_type:
            days.setdefault(point["observed"][:10], []).append(point["yuan"])
    average = mean(mean(values) for values in days.values()) if days else None
    return dict(store=store["deptName"], sku=sku, price_type=price_type, current_yuan=float(amount),
                observed_days=len(days), prior_daily_average_yuan=round(average, 2) if days else None,
                difference_yuan=round(float(amount)-average, 2) if days else None)


async def recheck_coupon(preview_ref: str) -> dict:
    """领券后复查。使用领券前结算结果的 preview_ref 锁定同门店、同商品及同 SKU。"""
    with database() as db:
        row = db.execute("SELECT store,name,product_id,sku,cents,observed FROM preview_refs WHERE ref=?",
                         (preview_ref,)).fetchone()
    if not row:
        raise ValueError("请先预览一杯并使用该次返回的 preview_ref")
    store,name,pid,sku,cents,observed = row
    result = await preview_sku(store,name,pid,sku)
    if not result["preview_ref"]:
        raise ValueError("未取得有效结算价")
    current = Decimal(str(result["checkout"]["discountPrice"]))
    before = Decimal(cents)/100
    comparison = await explain_discount(preview_ref,result["preview_ref"])
    return dict(discount_comparison=comparison, store_id=store, product=name, sku=sku, before_at=observed, before_yuan=float(before),
                now_yuan=float(current), saved_yuan=float(before-current), meets_9_9=current<=Decimal("9.90"),
                coupon_name=result["checkout"].get("couponName"), preview_ref=result["preview_ref"])

    
def read_discount_snapshot(db, ref):
    row = db.execute("""SELECT p.store,p.sku,p.cents,p.observed,d.details FROM preview_refs p
                        LEFT JOIN preview_discounts d ON p.ref=d.ref WHERE p.ref=?""",(ref,)).fetchone()
    if not row:
        raise ValueError("无效的预览引用")
    store,sku,cents,observed,details = row
    info = json.loads(details) if details else dict(original_yuan=None,discount_yuan=None,
                    coupon_names=[],coupon_count=None,coupon_status="历史预览未记录券信息")
    return dict(store_id=store,sku=sku,checkout_yuan=cents/100,observed=observed,**info)


async def explain_discount(before_ref: Optional[str] = None, after_ref: Optional[str] = None) -> dict:
    """今天为什么便宜了？默认预览常喝饮品并比较同店同 SKU 最近一个更早上海日期的预览，也可指定两次预览引用。"""
    if not after_ref:
        after_ref = (await preview_coffee()).get("preview_ref")
    with database() as db:
        after = read_discount_snapshot(db, after_ref)
        if before_ref is None:
            row = db.execute("""SELECT ref FROM preview_refs WHERE store=? AND sku=?
                AND date(observed,'+8 hours') < date(?,'+8 hours') ORDER BY observed DESC LIMIT 1""",
                (after["store_id"],after["sku"],after["observed"])).fetchone()
            if not row:
                return dict(after=after,before=None,reason="尚无同店同款更早日期的预览")
            before_ref = row[0]
        before = read_discount_snapshot(db,before_ref)
    if (before["store_id"],before["sku"]) != (after["store_id"],after["sku"]):
        raise ValueError("两次预览必须来自同一门店、同一 SKU")
    if before_ref == after_ref or before["observed"] > after["observed"]:
        raise ValueError("请按先后顺序提供两次不同的预览")
    changes = {}
    for key in ("original_yuan","discount_yuan","checkout_yuan"):
        a,b = before[key],after[key]
        changes[key] = float(Decimal(str(b))-Decimal(str(a))) if a is not None and b is not None else None
    return dict(before=before,after=after,change_yuan=changes)
