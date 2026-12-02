"""高德官方 MCP 步行路线。坐标使用高德经纬度（GCJ-02）。"""
import json
import logging
import os
from math import ceil
from urllib.parse import urlencode

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from pydantic import BaseModel, Field


class RoutePoint(BaseModel):
    name: str = Field(min_length=1)
    longitude: float = Field(ge=-180, le=180)
    latitude: float = Field(ge=-90, le=90)

    def coords(self):
        return f"{self.longitude:.6f},{self.latitude:.6f}"


def route_details(payload):
    if not isinstance(payload, dict):
        raise ValueError("高德未返回可识别的路线")
    route = payload.get("route", payload)
    paths = route.get("paths", []) if isinstance(route, dict) else []
    for path in paths:
        try:
            meters = int(path["distance"])
            seconds = int(path.get("duration", path.get("cost", {}).get("duration")))
            if meters < 0 or seconds < 0:
                continue
            steps = [step["instruction"] for step in path.get("steps", []) if step.get("instruction")]
            return dict(walking_m=meters, minutes=ceil(seconds / 60), steps=steps)
        except (KeyError, TypeError, ValueError):
            continue
    raise ValueError("高德未返回有效步行路线")


async def walking_route(origin: RoutePoint, destination: RoutePoint) -> dict:
    """从用户指定起点步行到推荐门店。使用 GCJ-02 经纬度，返回实际规划距离、预计分钟和逐段指引。"""
    url = "https://uri.amap.com/navigation?" + urlencode({
        "from": origin.coords()+","+origin.name, "to": destination.coords()+","+destination.name,
        "mode":"walk", "coordinate":"gaode", "src":"feibi-mcp"})
    result = dict(origin=origin.name, destination=destination.name, navigation_url=url)
    if origin.coords() == destination.coords():
        return dict(**result, walking_m=0, minutes=0, steps=["起终点坐标相同"])
    key = os.getenv("AMAP_MAPS_API_KEY")
    if not key:
        return dict(**result, route_status="请配置 AMAP_MAPS_API_KEY，或打开步行导航链接查看路线")
    # HTTP client request logging includes the provider's key-bearing URL.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        endpoint = "https://mcp.amap.com/mcp?" + urlencode({"key":key})
        async with streamablehttp_client(endpoint) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                listed = await session.list_tools()
                tool = next((t for t in listed.tools if "walking" in t.name and
                             "address" not in t.name and {"origin","destination"} <=
                             t.inputSchema.get("properties", {}).keys()), None)
                if not tool:
                    raise ValueError("缺少步行工具")
                reply = await session.call_tool(tool.name, {"origin":origin.coords(),"destination":destination.coords()})
                if reply.isError:
                    raise ValueError("路线查询失败")
                payload = reply.structuredContent or json.loads(reply.content[0].text)
                return dict(**result, **route_details(payload))
    except Exception:
        return dict(**result, route_status="高德步行查询未成功，请检查 Key 权限或打开导航链接")
