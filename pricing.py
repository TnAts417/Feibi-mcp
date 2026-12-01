import json
from decimal import Decimal, InvalidOperation
from typing import Optional, Annotated
from pydantic import BaseModel, Field
from luckin import rows, upstream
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


async def preview_sku(store, name, product_id, sku):
    item = dict(amount=1, productId=product_id, skuCode=sku)
    reply = await upstream("previewOrder", dict(deptId=store, productList=[item]))
    if isinstance(reply, list):
        reply = json.loads(reply[0]["text"])
    if reply.get("code") != 0:
        raise ValueError("结算预览失败：" + str(reply.get("msg", "")))
    checkout = reply["data"]
    price = checkout.get("discountPrice")
    if price is not None:
        try:
            amount = Decimal(str(price))
        except InvalidOperation:
            amount = Decimal("NaN")
        if amount.is_finite() and amount >= 0:
            save_prices([dict(store_id=store, product=name, sku=sku, estimate_yuan=float(amount))], "checkout")
    return dict(store_id=store, product=name, sku=sku, checkout=reply["data"])


async def find_cheapest_coffee(
    quotes: Optional[list[Quote]] = None,
    coffee: Optional[str] = None,
    latitude: Annotated[Optional[float], Field(ge=-90, le=90)] = None,
    longitude: Annotated[Optional[float], Field(ge=-180, le=180)] = None,
    base_store: Optional[Store] = None,
    temporary_options: Optional[dict[str, str]] = None,
    limit: Annotated[int, Field(ge=1, le=8)] = 3,
) -> list[dict]:
    """传饮品名、经纬度，比较最近 limit 家门店同一商品规格的实时预估价（人民币元）。“比一下”可无参数调用：省略坐标优先使用已保存坐标的默认门店，其次使用最近订单门店，可用 base_store 指定原店；省略饮品取收藏。也可只传 quotes。"""
    if quotes is not None:
        if not quotes or any(v is not None for v in (coffee, latitude, longitude, base_store, temporary_options)):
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
        shops.insert(0, dict(**base_store.model_dump(), distance=0))
    ranked, skipped, seen = [], [], set()
    target = None
    for shop in shops:
        store = int(shop["deptId"])
        if store in seen:
            continue
        seen.add(store)
        entry = dict(store_id=store, store=shop["deptName"], distance_km=shop["distance"])
        try:
            product = await match_drink(store, coffee, options, target)
            price = Decimal(str(product.get("estimatePrice")))
            if not price.is_finite() or price < 0:
                raise MatchError("缺少有效预估价")
            target = variant(product)
            ranked.append(dict(**entry, product_id=product["productId"], product=product["productName"], sku=product["skuCode"],
                               estimate_yuan=float(price)))
        except MatchError as exc:
            skipped.append(dict(**entry, reason=str(exc)))
        except InvalidOperation:
            skipped.append(dict(**entry, reason="缺少有效预估价"))
        except Exception:
            skipped.append(dict(**entry, reason="门店商品查询失败"))
        if len(seen) == limit:
            break
    if base_store:
        baseline = next((x["estimate_yuan"] for x in ranked if x["store_id"] == base_store.deptId), None)
        for entry in ranked + skipped:
            entry["is_base_store"] = entry["store_id"] == base_store.deptId
            entry["difference_yuan"] = (round(entry["estimate_yuan"] - baseline, 2)
                                        if baseline is not None and "estimate_yuan" in entry else None)
    for entry in ranked + skipped:
        entry.update(quoted_stores=len(ranked), checked_stores=len(seen))
    save_prices(ranked, "estimate")
    return sorted(ranked, key=lambda entry: entry["estimate_yuan"]) + skipped

    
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
