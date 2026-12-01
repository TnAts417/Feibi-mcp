# ☕ 啡比 Feibi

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
