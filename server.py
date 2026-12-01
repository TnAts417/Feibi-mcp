import json
import os
import sqlite3
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Optional
from decimal import Decimal, InvalidOperation

import tomli

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, Field

app = FastMCP("personal-coffee")
URL = "https://gwmcp.lkcoffee.com/order/user/mcp"


@contextmanager
def database():
    folder = Path(os.getenv("COFFEE_DATA_DIR") or Path(__file__).resolve().parent / "data")
    folder.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(folder / "coffee.db")) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY, data TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS orders (ref TEXT PRIMARY KEY, day TEXT, cents INTEGER)")
        db.execute('CREATE TABLE IF NOT EXISTS imported_orders (ref TEXT PRIMARY KEY, ordered REAL NOT NULL, shop TEXT NOT NULL)')
        yield db


class Store(BaseModel):
    deptId: int = Field(gt=0)
    deptName: str
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)


@app.tool()
def set_preferences(coffee: str, store_id: Optional[int] = None, taste: str = "", default_store: Optional[Store] = None,
                    options: Optional[dict[str, str]] = None) -> dict:
    """替换默认饮品、门店和口味。省略门店或口味会清空对应偏好。"""
    if not coffee.strip():
        raise ValueError("请输入饮品名")
    prefs = dict(coffee=coffee.strip(), store_id=store_id, taste=taste.strip())
    if options:
        prefs["options"] = options
    if default_store:
        if store_id is not None and store_id != default_store.deptId:
            raise ValueError("门店 ID 不一致")
        prefs.update(store_id=default_store.deptId, default_store=default_store.model_dump())
    with database() as db:
        db.execute("INSERT OR REPLACE INTO settings VALUES (1, ?)", (json.dumps(prefs),))
    return prefs


@app.tool()
def get_favorite_coffee() -> dict:
    """读取个人默认饮品、门店和口味。"""
    with database() as db:
        row = db.execute("SELECT data FROM settings WHERE id=1").fetchone()
    return json.loads(row[0]) if row else {}


def authorization():
    token = os.getenv("LUCKIN_MCP_TOKEN")
    if token:
        return f"Bearer {token}"
    config = Path(os.getenv("CODEX_HOME") or Path.home() / ".codex") / "config.toml"
    if config.is_file():
        with config.open("rb") as source:
            settings = tomli.load(source).get("mcp_servers", {}).get("my-coffee", {})
        if settings.get("url") == URL:
            header = settings.get("http_headers", {}).get("Authorization", "")
            if header.lower().startswith("bearer ") and header[7:].strip():
                return header
    raise ValueError("请配置 my-coffee 的瑞幸鉴权或 LUCKIN_MCP_TOKEN")


async def upstream(name, arguments):
    async with streamablehttp_client(URL, headers={"Authorization": authorization()}) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(name, arguments)
            if result.isError:
                raise ValueError(f"瑞幸工具 {name} 返回错误：{result.content}")
            return result.structuredContent or [item.model_dump(mode="json") for item in result.content]


@app.tool()
async def prepare_daily_coffee(coffee: Optional[str] = None, store_id: Optional[int] = None) -> dict:
    """按偏好补全门店和口味，向瑞幸查询匹配商品供用户选择。"""
    prefs = get_favorite_coffee()
    drink = coffee or prefs.get("coffee")
    store = store_id or prefs.get("store_id")
    if not drink or not store:
        raise ValueError("请提供饮品和门店 ID，或先设置偏好")
    args = dict(deptId=store, query=" ".join(filter(None, [drink, prefs.get("taste")])))
    return dict(request=args, products=await upstream("searchProductForMcp", args))


@app.tool()
async def compare_nearby_stores(latitude: float = Field(ge=-90, le=90), longitude: float = Field(ge=-180, le=180)):
    """按坐标查询附近门店，保留瑞幸返回的字段和排序供比较。"""
    return await upstream("queryShopList", dict(latitude=latitude, longitude=longitude))


class Quote(BaseModel):
    label: str = Field(description="门店、饮品及规格")
    payable_cents: int = Field(ge=0, description="相同数量、同一币种的券后应付总价，单位分")


def rows(payload):
    if isinstance(payload, list) and len(payload) == 1 and payload[0].get("type") == "text":
        payload = json.loads(payload[0]["text"])
    if not isinstance(payload, dict) or payload.get("code") != 0 or not isinstance(payload.get("data"), list):
        raise ValueError("瑞幸未返回有效查询列表")
    return payload["data"]


def variant(product):
    # SKU identifies the sellable item. Include returned option IDs to catch customizations.
    options = sorted((attr["attributeId"], sorted(opt["attributeId"] for opt in attr["productSubAttrs"]
                      if opt.get("selected") or len(attr["productSubAttrs"]) == 1))
                     for attr in product.get("productAttrs") or [])
    return product["productId"], product["skuCode"], options


@app.tool()
async def import_order(order_id: str, store: Optional[Store] = None) -> dict:
    """按瑞幸订单号导入下单时间和门店；详情缺少坐标时可传查询到的同 ID 门店。"""
    ref = order_id.strip()
    if not ref:
        raise ValueError("请输入订单号")
    result = await upstream("queryOrderDetailInfo", {"orderId": ref})
    if isinstance(result, list) and result:
        result = json.loads(result[0]["text"])
    if not isinstance(result, dict) or result.get("code") != 0:
        raise ValueError("订单详情查询失败，请核对订单号")
    data = result.get("data")
    if not isinstance(data, dict):
        raise ValueError("订单详情缺少订单字段")
    order = data.get("orderInfo") or data
    shop = order.get("deptInfo") or data.get("deptInfo") or order.get("shopInfo") or order
    dept = shop.get("deptId") or order.get("deptId")
    if store and str(store.deptId) != str(dept):
        raise ValueError("补充门店与订单门店 ID 不符")
    if store is None:
        try:
            store = Store.model_validate(shop)
        except ValueError:
            raise ValueError(f"请补充订单门店 {dept} 的名称和经纬度") from None
    raw = order.get("orderTime") or order.get("createTime") or order.get("orderCreateTime")
    try:
        if str(raw).isdigit():
            ts = int(raw)
            moment = datetime.fromtimestamp(ts / 1000 if ts >= 10**12 else ts, timezone.utc)
        else:
            moment = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone(timedelta(hours=8)))
    except (ValueError, OSError, OverflowError):
        raise ValueError("订单详情缺少可识别的下单时间") from None
    with database() as db:
        db.execute("INSERT OR REPLACE INTO imported_orders VALUES (?,?,?)",
                   (ref, moment.timestamp(), store.model_dump_json()))
    return dict(store=store.model_dump(), ordered_at=moment.isoformat())


@app.tool()
def get_recent_store() -> dict:
    """按下单时间读取最近一次已导入订单的门店。"""
    with database() as db:
        row = db.execute("SELECT shop FROM imported_orders ORDER BY ordered DESC, ref DESC LIMIT 1").fetchone()
    if not row:
        raise ValueError("请先提供订单号导入订单，或传入基准门店 base_store")
    return json.loads(row[0])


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


@app.tool()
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


@app.tool()
async def preview_coffee(store_id: Optional[int] = None, coffee: Optional[str] = None,
                         temporary_options: Optional[dict[str, str]] = None) -> dict:
    """预览指定门店一杯咖啡的结算金额和优惠。默认使用收藏，临时口味只影响本次。"""
    prefs = get_favorite_coffee()
    drink, options = drink_request(prefs, coffee, temporary_options)
    store = store_id or prefs.get("store_id")
    if not store:
        raise ValueError("请提供门店 ID")
    product = await match_drink(store, drink, options)
    item = dict(amount=1, productId=product["productId"], skuCode=product["skuCode"])
    reply = await upstream("previewOrder", dict(deptId=store, productList=[item]))
    if isinstance(reply, list):
        reply = json.loads(reply[0]["text"])
    if reply.get("code") != 0:
        raise ValueError("结算预览失败：" + str(reply.get("msg", "")))
    return dict(store_id=store, product=product["productName"], sku=item["skuCode"], checkout=reply["data"])


@app.tool()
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
            ranked.append(dict(**entry, product=product["productName"], sku=product["skuCode"],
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
    return sorted(ranked, key=lambda entry: entry["estimate_yuan"]) + skipped


@app.tool()
def record_expense(order_id: str, paid_on: date, paid_cents: int = Field(ge=0)) -> dict:
    """手动登记实付人民币金额，以订单号去重。"""
    ref = order_id.strip()
    if not ref:
        raise ValueError("订单号不能为空")
    values = (ref, paid_on.isoformat(), paid_cents)
    with database() as db:
        db.execute("INSERT OR IGNORE INTO orders VALUES (?, ?, ?)", values)
        if db.execute("SELECT * FROM orders WHERE ref=?", (ref,)).fetchone() != values:
            raise ValueError("同一订单号已有不同记录")
    return dict(order_id=ref, paid_cents=paid_cents)


@app.tool()
def get_monthly_expense(month: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")) -> dict:
    """按 YYYY-MM 查询本地登记的订单数量和实付总额。"""
    with database() as db:
        count, total = db.execute("SELECT COUNT(*), COALESCE(SUM(cents),0) FROM orders WHERE substr(day,1,7)=?", (month,)).fetchone()
    return dict(month=month, orders=count, total_cents=total, currency="CNY")


if __name__ == "__main__":
    app.run(transport="stdio")


