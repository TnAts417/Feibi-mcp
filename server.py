from typing import Optional
from pydantic import Field
from mcp.server.fastmcp import FastMCP
from amap import walking_route
from targets import get_check_history, collect_target_alerts, find_target_coffee, set_target_policy
from luckin import upstream
from pricing import explain_discount, recheck_coupon, compare_price_history, preview_cheapest_coffee, find_cheapest_coffee, preview_coffee, update_coffee_options
from storage import (list_places, save_place, set_comparison_policy, get_price_history, get_favorite_coffee, get_monthly_expense, get_recent_store,
                     import_order, record_expense, set_preferences)

app = FastMCP("feibi-mcp", instructions="你叫啡比。用户说「啡比，比一下」时，调用 find_cheapest_coffee，使用已保存的偏好和换店规则。日常比价推荐换店时，直接报告 saving_yuan 和 walking_route 中从原店出发的步行距离与用时；缺少原店报价就说明差价未知，路线不可用就说明原因。单独问怎么走或走多远时，把推荐门店的 route_point 作为终点调用 walking_route；起点用用户提供的位置或明确指定的已保存地点，缺少时询问起点。")


async def prepare_daily_coffee(coffee: Optional[str] = None, store_id: Optional[int] = None) -> dict:
    """按偏好补全门店和口味，向瑞幸查询匹配商品供用户选择。"""
    prefs = get_favorite_coffee()
    drink = coffee or prefs.get("coffee")
    store = store_id or prefs.get("store_id")
    if not drink or not store:
        raise ValueError("请提供饮品和门店 ID，或先设置偏好")
    args = dict(deptId=store, query=" ".join(filter(None, [drink, prefs.get("taste")])))
    return dict(request=args, products=await upstream("searchProductForMcp", args))


async def compare_nearby_stores(latitude: float = Field(ge=-90, le=90), longitude: float = Field(ge=-180, le=180)):
    """按坐标查询附近门店，保留瑞幸返回的字段和排序供比较。"""
    return await upstream("queryShopList", dict(latitude=latitude, longitude=longitude))


for tool in (walking_route, explain_discount, recheck_coupon, get_check_history, collect_target_alerts, find_target_coffee, set_target_policy, list_places, save_place, set_comparison_policy, compare_price_history, get_price_history, set_preferences, get_favorite_coffee, prepare_daily_coffee, compare_nearby_stores,
             import_order, get_recent_store, update_coffee_options, preview_coffee,
             preview_cheapest_coffee, find_cheapest_coffee, record_expense, get_monthly_expense):
    app.tool()(tool)


if __name__ == "__main__":
    app.run(transport="stdio")

