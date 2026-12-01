<p align="center"><img src="assets/feibi-logo.png" width="112" alt="啡比标志：两根比价柱组成咖啡杯，上方是一颗咖啡豆"></p>

<h1 align="center">啡比 Feibi</h1>

> 今天这杯，值得多走几步吗？

啡比是给瑞幸咖啡常客用的本地 MCP 助手。记下你常喝的那杯、习惯去的店，以及你愿意为多少差价换一家店。下次出门前，在 Codex 里说一句 **「啡比，比一下。」**

## 一次比价是什么样

假设你常喝冰标准美式，不另外加糖、无奶，愿意在 500 米内为 2 元差价换店。啡比会逐店核对商品和规格，再按你的规则选店。一次示例回答是：

> 原店和附近两家都是 ¥12.45。今天去原店就好。

默认比较搜索预估价。说 **「按结算价再比一次」**，啡比会为同一规格分别请求单杯结算预览。门店缺少同款、规格或有效报价时，结果里会标明原因。

| 想做什么 | 可以这样说 |
|---|---|
| 设好日常偏好 | “把这家店设成默认门店，常喝冰标准美式，不另外加糖、无奶。” |
| 存下换店规则 | “以后只看原店 500 米内，至少便宜 2 元才换店。” |
| 今天换个口味 | “今天喝热的，只看营业中的店。” |
| 换个地方取咖啡 | “把这家店存为公司，按公司附近比一下。” |
| 看看最近的价格 | “这杯在原店比平时贵吗？” |
| 记一笔咖啡钱 | “把订单 A123 记在 12 月 1 日，实付 9.90 元。” |

距离按直线计算。历史比较使用同店、同 SKU、同价格类型过去 30 天的记录，并显示有数据的天数。月度消费统计来自手动登记的实付金额。

## 调用架构

```mermaid
flowchart TD
    C["Codex"]
    F["啡比 · feibi-mcp<br/>匹配饮品规格、比价、选店"]
    M["my-coffee<br/>Codex 官方直连配置"]
    R["瑞幸官方 MCP<br/>门店、商品、结算预览"]
    D[("本地 SQLite<br/>偏好、地点、订单、历史报价")]

    C -->|"stdio · 调用自定义工具"| F
    F -->|"Streamable HTTP · 查询与预览"| R
    F <-->|"读写"| D
    C -->|"选择官方工具"| M
    M -->|"HTTPS · 直连"| R
    F -.->|"可选：读取已配置的鉴权头"| M
```

说「啡比，比一下」时，Codex 调用啡比。啡比从 SQLite 读取门店和口味，直接向瑞幸查询同规格报价，再把选店结果返回给 Codex。图中虚线表示令牌的可选来源。

## 接入 Codex

下面以 Windows 和 PowerShell 为例。在准备存放项目的目录运行：

```powershell
git clone https://github.com/TnAts417/Feibi-mcp.git feibi-mcp
cd feibi-mcp
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
```

把下面这段加入 Codex 的 `config.toml`，将两个路径替换成实际安装路径，然后重新加载 MCP 服务。

```toml
[mcp_servers.feibi-mcp]
command = 'D:\feibi-mcp\.venv\Scripts\python.exe'
args = ['D:\feibi-mcp\server.py']
env_vars = ["LUCKIN_MCP_TOKEN"]
```

实时查询需要瑞幸令牌。啡比优先读取环境变量 `LUCKIN_MCP_TOKEN`，也支持复用 Codex 中指向同一瑞幸服务地址的 `my-coffee` 配置里的 Authorization 请求头。首次使用时，告诉啡比常去的门店和饮品，随后就能直接说“比一下”。

## 本地数据与开发

Codex 通过 stdio 调用啡比，啡比通过 Streamable HTTP 查询瑞幸。偏好、地点、历史报价和消费记录保存在本地 SQLite 文件 `data/coffee.db`；可通过 `COFFEE_DATA_DIR` 指定位置。

| 文件 | 职责 |
|---|---|
| `server.py` | 注册 MCP 工具，启动本地服务 |
| `luckin.py` | 读取鉴权配置，调用瑞幸 MCP |
| `pricing.py` | 匹配规格、比较报价和查询结算预览 |
| `storage.py` | 管理偏好、订单和价格历史 |

在项目根目录运行离线测试：

```powershell
.\.venv\Scripts\python -m unittest discover -s tests -v
```

瑞幸远程 MCP 接入地址参考 [luckin-mcp-proxy 项目说明](https://github.com/wyhAcc/luckin-mcp-proxy)。

## 找找 9.9

“比一下”沿用日常换店规则。“找找 9.9”使用单独的目标价规则，初始值为 5 公里、单杯结算预览价 ≤ ¥9.90。用 set_target_policy 保存长期调整，或传入一次性半径和目标价。

find_target_coffee 在原店及两圈共 13 个坐标查询附近门店，按门店 ID 去重、按距原店直线距离筛选。搜索固定候选列表和 SKU，每页最多核价 6 家，继续传 scan_id 和 next_offset 直到查完。按页汇总达标门店、已核价数、未核价数及最低价。返回抽样点失败情况与最远发现距离；两圈之间仍可能有未被上游返回的门店。

定时检查使用同一搜索流程。完成后 collect_target_alerts 取出当天新增的达标结果，按上海自然日和门店去重。日程在使用者自己的 Codex 中配置；查询仅执行结算预览。

问“啡比今天查过了吗？”可以按上海日期查看目标查价记录，区分手动与定时、失败与尚未完成，列出发现门店数、核价数和达标数。记录从此版本开始积累。每次目标查价同时报告全部已核价门店中的最低价和未发现取餐限制门店中的最低价；门店名称及官方标签用于判断，校区、园区等仅作为通行待确认线索。
