from urllib.parse import urlencode
from contextlib import asynccontextmanager
from contextvars import ContextVar
import os
import json
from pathlib import Path
import tomli
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

URL = "https://gwmcp.lkcoffee.com/order/user/mcp"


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


_session = ContextVar("luckin_session", default=None)


@asynccontextmanager
async def reuse_connection():
    async with streamablehttp_client(URL, headers={"Authorization": authorization()}) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            token = _session.set(session)
            try:
                yield
            finally:
                _session.reset(token)


async def upstream(name, arguments):
    session = _session.get()
    if session is None:
        async with reuse_connection():
            return await upstream(name, arguments)
    result = await session.call_tool(name, arguments)
    if result.isError:
        raise ValueError(f"瑞幸工具 {name} 查询失败")
    return result.structuredContent or [item.model_dump(mode="json") for item in result.content]


def rows(payload):
    if isinstance(payload, list) and len(payload) == 1 and payload[0].get("type") == "text":
        payload = json.loads(payload[0]["text"])
    if not isinstance(payload, dict) or payload.get("code") != 0 or not isinstance(payload.get("data"), list):
        raise ValueError("瑞幸未返回有效查询列表")
    return payload["data"]


def pickup_access(name, tags=()):
    """从官方标签及门店名称提取取餐线索，未发现限制不代表保证可进入。"""
    evidence = []
    if isinstance(tags, str):
        tags = [tags]
    for source, value in [("官方标签", str(t)) for t in tags or []] + [("门店名", name)]:
        if any(term in value for term in ("内部店", "仅供内部", "仅限内部", "仅限员工", "内部专享")):
            return dict(pickup_access="明确限制", pickup_evidence=source + "：" + value)
        if any(term in value for term in ("校区", "园区", "校园", "大学", "安检区")):
            evidence.append(source + "：" + value)
    return dict(pickup_access="通行待确认" if evidence else "未发现取餐限制",
                pickup_evidence="；".join(evidence) or "门店名及已返回标签未提示限制")


def navigation(shop):
    lat, lon = shop.get("latitude"), shop.get("longitude")
    if lat is None or lon is None:
        return {}
    name = shop["deptName"]
    query = urlencode({"position": f"{lon},{lat}", "name": name, "src": "feibi-mcp"})
    return dict(route_point=dict(name=name, longitude=lon, latitude=lat), address=shop.get("address"), map_url="https://uri.amap.com/marker?" + query)
