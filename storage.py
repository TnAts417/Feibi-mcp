import json
import os
import sqlite3
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from pydantic import BaseModel, Field
from luckin import upstream


@contextmanager
def database():
    folder = Path(os.getenv("COFFEE_DATA_DIR") or Path(__file__).resolve().parent / "data")
    folder.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(folder / "coffee.db")) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY, data TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS orders (ref TEXT PRIMARY KEY, day TEXT, cents INTEGER)")
        db.execute('CREATE TABLE IF NOT EXISTS imported_orders (ref TEXT PRIMARY KEY, ordered REAL NOT NULL, shop TEXT NOT NULL)')
        db.execute("""CREATE TABLE IF NOT EXISTS price_history (
            observed TEXT NOT NULL, store_id INTEGER NOT NULL, store TEXT, product TEXT NOT NULL,
            sku TEXT NOT NULL, kind TEXT NOT NULL, cents INTEGER NOT NULL CHECK(cents >= 0))""")
        db.execute("CREATE INDEX IF NOT EXISTS prices_by_time ON price_history(observed)")
        db.execute("CREATE TABLE IF NOT EXISTS places (name TEXT PRIMARY KEY, shop TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS comparison_policy (id INTEGER PRIMARY KEY, radius INTEGER, saving REAL)")
        db.execute("CREATE TABLE IF NOT EXISTS target_settings (id INTEGER PRIMARY KEY, policy TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS target_scans (id TEXT PRIMARY KEY, created INTEGER, state TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS target_hits (scan_id TEXT, store_id INTEGER, quote TEXT, PRIMARY KEY(scan_id,store_id))")
        db.execute("CREATE TABLE IF NOT EXISTS target_alerts (day TEXT,store_id INTEGER,PRIMARY KEY(day,store_id))")
        db.execute("""CREATE TABLE IF NOT EXISTS check_runs (
            id TEXT PRIMARY KEY, started TEXT, source TEXT, discovered INTEGER, failed INTEGER DEFAULT 0)""")
        db.execute("""CREATE TABLE IF NOT EXISTS check_results (
            run TEXT, store_id INTEGER, result TEXT, PRIMARY KEY(run,store_id))""")
        db.execute("""CREATE TABLE IF NOT EXISTS preview_refs (
            ref TEXT PRIMARY KEY, store INTEGER, name TEXT, product_id INTEGER, sku TEXT, cents INTEGER, observed TEXT)""")
        db.execute("CREATE TABLE IF NOT EXISTS quick_stops (id TEXT PRIMARY KEY)")
        db.execute("CREATE TABLE IF NOT EXISTS preview_discounts (ref TEXT PRIMARY KEY, details TEXT NOT NULL)")
        yield db


class Store(BaseModel):
    deptId: int = Field(gt=0)
    deptName: str
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)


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


def get_favorite_coffee() -> dict:
    """读取个人默认饮品、门店和口味。"""
    with database() as db:
        row = db.execute("SELECT data FROM settings WHERE id=1").fetchone()
    return json.loads(row[0]) if row else {}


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


def get_recent_store() -> dict:
    """按下单时间读取最近一次已导入订单的门店。"""
    with database() as db:
        row = db.execute("SELECT shop FROM imported_orders ORDER BY ordered DESC, ref DESC LIMIT 1").fetchone()
    if not row:
        raise ValueError("请先提供订单号导入订单，或传入基准门店 base_store")
    return json.loads(row[0])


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


def get_monthly_expense(month: str = Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")) -> dict:
    """按 YYYY-MM 查询本地登记的订单数量和实付总额。"""
    with database() as db:
        count, total = db.execute("SELECT COUNT(*), COALESCE(SUM(cents),0) FROM orders WHERE substr(day,1,7)=?", (month,)).fetchone()
    return dict(month=month, orders=count, total_cents=total, currency="CNY")


def save_prices(entries, kind):
    observed = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="microseconds")
    with database() as db:
        db.executemany("INSERT INTO price_history VALUES (?,?,?,?,?,?,?)",
                       [(observed, row["store_id"], row.get("store"), row["product"], row["sku"],
                         kind, round(row["estimate_yuan"] * 100)) for row in entries])


def get_price_history(start: Optional[date] = None, end: Optional[date] = None,
                      store_id: Optional[int] = None, sku: Optional[str] = None,
                      product: Optional[str] = None) -> dict:
    """查询本地历史报价。默认本周（上海时间），含首尾日。按门店、SKU 和报价类型分别返回最低价及样本数。"""
    today = datetime.now(timezone(timedelta(hours=8))).date()
    end = end or today
    start = start or end - timedelta(days=end.weekday())
    if start > end:
        raise ValueError("开始日期须早于或等于结束日期")
    filters = ["observed >= ?", "observed < ?"]
    params = [start.isoformat(), (end + timedelta(days=1)).isoformat()]
    for field, value in (("store_id", store_id), ("sku", sku), ("product", product)):
        if value is not None:
            filters.append(field + " = ?")
            params.append(value)
    with database() as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("SELECT observed, store_id, store, product, sku, kind, cents FROM price_history WHERE "
                          + " AND ".join(filters) + " ORDER BY observed", params).fetchall()
    points, groups = [], {}
    for row in rows:
        entry = dict(row)
        entry["yuan"] = entry.pop("cents") / 100
        points.append(entry)
        key = (entry["store_id"], entry["sku"], entry["kind"])
        group = groups.setdefault(key, dict(store_id=key[0], sku=key[1], kind=key[2],
                                            minimum_yuan=entry["yuan"], samples=0))
        group["samples"] += 1
        group["minimum_yuan"] = min(group["minimum_yuan"], entry["yuan"])
    return dict(start=start.isoformat(), end=end.isoformat(), summaries=list(groups.values()), observations=points)

    
def save_place(name: str, store: Store) -> dict:
    """保存或更新命名地点的基准门店，例如公司、家。"""
    name = name.strip()
    if not name:
        raise ValueError("请输入地点名称")
    with database() as db:
        db.execute("INSERT OR REPLACE INTO places VALUES (?,?)", (name, store.model_dump_json()))
    return dict(name=name, store=store.model_dump())


def list_places() -> dict:
    """查看已保存的地点及其基准门店。"""
    with database() as db:
        return {name: json.loads(shop) for name, shop in db.execute("SELECT name,shop FROM places ORDER BY name")}


def set_comparison_policy(radius_m: Optional[int] = None, min_saving_yuan: float = 0) -> dict:
    """保存默认换店规则，完整替换距离与价差门槛；省略距离表示不限。"""
    import math
    if (radius_m is not None and radius_m < 0) or not math.isfinite(min_saving_yuan) or min_saving_yuan < 0:
        raise ValueError("距离和价差必须为非负有限值")
    with database() as db:
        db.execute("INSERT OR REPLACE INTO comparison_policy VALUES (1,?,?)", (radius_m, min_saving_yuan))
    return dict(radius_m=radius_m, min_saving_yuan=min_saving_yuan)


def comparison_policy():
    with database() as db:
        return db.execute("SELECT radius,saving FROM comparison_policy WHERE id=1").fetchone() or (None, 0)
