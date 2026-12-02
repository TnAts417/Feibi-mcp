<p align="center"><img src="assets/feibi-logo.png" width="112" alt="啡比标志：两根比价柱组成咖啡杯，上方是一颗咖啡豆"></p>

<h1 align="center">啡比 Feibi</h1>

> 今天这杯，值得多走几步吗？

啡比是给瑞幸咖啡常客用的本地 MCP 助手。记下你常喝的那杯、习惯去的店，以及你愿意为多少差价换一家店。下次出门前，在 Codex 里说一句 **「啡比，比一下。」**

## 调用架构

```mermaid
flowchart TD
    C["Codex"]
    F["啡比 · feibi-mcp<br/>比价选店与步行导航"]
    M["my-coffee<br/>Codex 的瑞幸直连配置"]
    R["瑞幸官方 MCP<br/>门店、商品、结算预览与订单"]
    A["高德官方 MCP<br/>步行距离、预计用时、逐段指引"]
    D[("本地 SQLite<br/>偏好、规则、历史报价与订单记录")]

    C -->|"stdio · 比一下 / 怎么走"| F
    C -->|"调用瑞幸官方工具"| M
    M -->|"直连"| R
    F -->|"Streamable HTTP · 查店、查商品、核价"| R
    F -->|"Streamable HTTP · 提交起终点坐标"| A
    F <-->|"读写"| D
    F -.->|"可选 · 读取瑞幸鉴权配置"| M
```

说「啡比，比一下」时，啡比读取本地偏好，向瑞幸核价并推荐门店。接着问「从前海桂湾酒店店走过去要多久」，Codex 会把起点和推荐门店的坐标交给啡比的 `walking_route`。啡比用自己的高德 Web 服务 Key 请求路线，返回步行距离、预计用时、逐段指引和导航链接。比价半径使用直线距离，步行距离来自高德规划。

## 一次比价是什么样

假设你常喝冰标准美式，不另外加糖、无奶，愿意在 500 米内为 2 元差价换店。啡比会逐店核对商品和规格，再按你的规则选店。一次示例回答是：

> 原店和附近两家都是 ¥12.45。今天去原店就好。

裸调用“比一下”先查原店单杯结算预览；确认营业、未发现取餐限制且达到目标价时直接返回，并附可用的历史价格对照。否则按日常半径和换店价差比较附近同规格结算价，优先展示原店和推荐门店。推荐换店时，啡比还会直接告诉你比原店省多少钱，以及从原店步行到推荐店的实际规划距离和预计用时。例如「去 B 店，结算预览 ¥9.90，比原店省 ¥2.55。从原店步行 333 米，约 5 分钟。」这里的价格为示例。留在原店时跳过路线查询；原店缺少同款结算价时标明差价未知，高德无法规划时仍返回比价结果。显式指定条件时默认比较搜索预估价。说 **「按结算价再比一次」**，啡比会为同一规格分别请求单杯结算预览。门店缺少同款、规格或有效报价时，结果里会标明原因。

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
env_vars = ["LUCKIN_MCP_TOKEN", "AMAP_MAPS_API_KEY"]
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

定时检查使用同一搜索流程。每批有命中时 collect_target_alerts 取出当天新增的达标结果，按上海自然日和门店去重。日程在使用者自己的 Codex 中配置；查询仅执行结算预览。

问“啡比今天查过了吗？”可以按上海日期查看目标查价记录，区分手动与定时、失败与尚未完成，列出发现门店数、核价数和达标数。记录从此版本开始积累。每次目标查价同时报告全部已核价门店中的最低价和未发现取餐限制门店中的最低价；门店名称及官方标签用于判断，校区、园区等仅作为通行待确认线索。

## 找店、复查和导航

| 想做什么 | 可以这样说 | 啡比怎么做 |
|---|---|---|
| 就近快查 | “最近哪家能到 9.9？跳过内部店。” | `find_target_coffee` 首次传 `{"mode":"nearest"}`，按距离分批，跳过明确限制与通行待确认的店。命中后返回该批最近的有效结果及 `closer_unverified`，结束续查。结果仅代表已发现、已核价的门店。 |
| 判断换店 | “找不到 9.9，就看看值不值得换店。” | 读每页累计的 `switch_advice`。比较原店与已核价、在日常半径内且未发现通行限制的最低价候选，返回金额、直线距离、节省金额与门槛。缺少原店报价时会说明。 |
| 优先复核好价 | “先看看以前便宜过的店。” | 首次传 `{"mode":"history"}`。在本次发现的店中，优先复查未发现通行限制、近 30 天同 SKU 结算低价靠前的店，随后查其余候选。历史金额及时间与本次核价分别返回。每天 10:00 任务使用此顺序。 |
| 领券前后对照 | “我刚领了券，再算一下刚才那杯。” | 取上一次结算的 `preview_ref` 调用 `recheck_coupon`，锁定门店、商品及 SKU。仅在官方返回可识别券名时展示券名。 |
| 到店导航 | “带我去推荐的那家。” | 打开门店结果的 `map_url`（高德地图）。显示官方店名及上游提供的地址；步行路线以地图为准。 |

续查沿用首次选择的模式。要完整扫描，首次使用 `mode="all"`。优惠比较需要升级后生成的结算引用，预估价无法充当领券前结算基准。

## 自动补查与检查记录

说“啡比，找最近能取的 9.9，再看看剩下的店是什么情况”。在每批目标查价结束前，啡比会把**营业中、未发现取餐限制、首次未取得同款结算价**的门店重查一次。补查沿用同一饮品、口味、商品 ID 和 SKU；同名但不同 SKU 的价格不会计入。原店规格无法确定时，不会用其他规格代替。

- `find_target_coffee` 和 `get_check_history` 的累计摘要都包含 `store_groups`：取餐受限、通行待确认、已打烊或暂停营业、其余未核价。分类优先看通行限制，再看营业状态。完整扫描可能给受限门店核价，价格仍带取餐标记。
- `retries` 列出实际补查过的门店，保留首次原因、补查时间和最终结果。成功的门店计入报价、最低价及目标命中；仍缺价的门店保留最终原因。同一门店只计一次，重读已完成的分页沿用记录。
- 问“啡比今天哪些店补查成功了？”可读取当天的检查记录。旧扫描沿用原始结果，只有升级后执行的补查才有补查明细。

## MCP 工具参考

以下 JSON 可直接作为 MCP 客户端调用对应工具时的 `arguments`。门店对象需包含 `deptId`、`deptName`、`latitude`、`longitude`。日期按上海时间理解；金额默认单位为元，带 `cents` 的字段单位为分。示例订单号、扫描 ID 请替换为自己的实际值。

### 偏好与常用地点

#### `set_preferences`

替换默认饮品、门店和口味。省略门店或口味会清空对应偏好。

完整替换本地偏好，返回保存后的对象。taste 用于商品搜索，options 的键和值对应官方规格。只传 store_id 能按店选品；按默认门店扩圈需要带坐标的 default_store。两种门店参数同时传入时 ID 必须一致。

参数：`coffee`（必填）、`store_id`（可省略）、`taste`（默认 ""）、`default_store`（可省略）、`options`（可省略）

```json
{
  "coffee": "标准美式",
  "taste": "冰 不另外加糖 无奶",
  "default_store": {
    "deptId": 602825,
    "deptName": "上海迪美购物中心店",
    "latitude": 31.227806,
    "longitude": 121.473382
  },
  "options": {
    "温度": "冰",
    "糖": "不另外加糖",
    "奶": "无奶"
  }
}
```

#### `get_favorite_coffee`

读取个人默认饮品、门店和口味。

返回当前饮品、口味及已保存的门店和规格。首次使用时返回空对象。

参数：无。

```json
{}
```

#### `update_coffee_options`

永久修改指定口味字段，例如 {"温度":"热"}，保留门店及其他偏好。

先在默认门店验证合并后的规格，再保存并返回完整偏好。会保留未指定的口味；只想临时换口味时用比价工具的 temporary_options。

参数：`options`（必填）

```json
{
  "options": {
    "温度": "热"
  }
}
```

#### `save_place`

保存或更新命名地点的基准门店，例如公司、家。

将完整门店对象绑定到名称，返回 name 和 store。再次保存同名地点会更新它；之后可在比价时传 place。

参数：`name`（必填）、`store`（必填）

```json
{
  "name": "公司",
  "store": {
    "deptId": 602825,
    "deptName": "上海迪美购物中心店",
    "latitude": 31.227806,
    "longitude": 121.473382
  }
}
```

#### `list_places`

查看已保存的地点及其基准门店。

返回以地点名称为键的对象，值为完整门店对象。没有地点时返回空对象。

参数：无。

```json
{}
```

### 门店、选品与比价

#### `compare_nearby_stores`

按坐标查询附近门店，保留瑞幸返回的字段和排序供比较。

实时查询指定坐标附近的门店，保留官方响应、顺序及营业字段。从结果取 deptId、deptName、latitude 和 longitude 可构造基准门店。

参数：`latitude`（必填）、`longitude`（必填）

```json
{
  "latitude": 31.2304,
  "longitude": 121.4737
}
```

#### `prepare_daily_coffee`

按偏好补全门店和口味，向瑞幸查询匹配商品供用户选择。

饮品和门店可分别覆盖默认值。返回 request（发往上游的查询参数）及 products（候选商品）。适合先核对当地菜单上的商品名称。

参数：`coffee`（可省略）、`store_id`（可省略）

```json
{
  "coffee": "标准美式",
  "store_id": 602825
}
```

#### `set_comparison_policy`

保存默认换店规则，完整替换距离与价差门槛；省略距离表示不限。

完整保存日常换店规则，返回半径和门槛。距离按直线米数，价差按人民币元。只在原店有报价时比较换店节省额。空参数会恢复不限距离、价差为零。

参数：`radius_m`（可省略）、`min_saving_yuan`（默认 0）

```json
{
  "radius_m": 500,
  "min_saving_yuan": 2
}
```

#### `find_cheapest_coffee`

日常取餐建议传 `{}`；“有没有更便宜的”传 `{"price_type":"checkout"}` 强制比较多店，即使原店已达到目标价。只有明确说“找找 9.9”才使用独立的 5 公里扫描工具。

传饮品名、经纬度，比较最近 limit 家门店同一商品规格的实时预估价（人民币元）。“比一下”可无参数调用：省略坐标优先使用已保存坐标的默认门店，其次使用最近订单门店，可用 base_store 指定原店；省略饮品取收藏。也可只传 quotes。open_only 仅选已确认营业门店；radius_m 为直线距离；min_saving_yuan 为换店门槛；place 选命名地点；price_type=checkout 逐店预览并按结算金额排序。

日常比价。位置可用命名地点 place、完整基准门店 base_store 或成对经纬度，三种方式择一；省略则用默认门店或最近导入订单的门店。limit 为 1–8。open_only 只查确认营业的门店；temporary_options 临时覆盖规格；radius_m、min_saving_yuan 临时覆盖换店规则。estimate 按搜索预估价排序，checkout 逐店预览。结果含门店、距离、有效报价数、推荐标记或失败原因。另可单独传非空 quotes 数组，例如 [{"label":"A 店","payable_cents":990}]，仅对已有报价按分排序。

参数：`quotes`（可省略）、`coffee`（可省略）、`latitude`（可省略）、`longitude`（可省略）、`base_store`（可省略）、`temporary_options`（可省略）、`place`（可省略）、`open_only`（默认 false）、`radius_m`（可省略）、`min_saving_yuan`（可省略）、`price_type`（默认 "estimate"）、`limit`（默认 3）

```json
{
  "place": "公司",
  "open_only": true,
  "price_type": "checkout",
  "limit": 3
}
```

#### `preview_coffee`

预览指定门店一杯咖啡的结算金额和优惠。默认使用收藏，临时口味只影响本次。

按门店与饮品查一杯的结算预览，缺省读取收藏。返回 store_id、product、sku、checkout；checkout.discountPrice 为接口返回的预览金额。口味覆盖只作用于本次调用。

参数：`store_id`（可省略）、`coffee`（可省略）、`temporary_options`（可省略）

```json
{
  "temporary_options": {
    "温度": "热"
  }
}
```

#### `preview_cheapest_coffee`

实时比价后直接预览最低报价门店的一杯咖啡。同价优先原店，返回预估价和结算价。

先比搜索预估价，选中最低报价的门店和 SKU，再对这一杯请求结算预览，同价优先原店。返回 comparison、选中门店、预估价和结算预览；没有有效报价时 preview 为 null。要比较每家结算金额，请用 find_cheapest_coffee 的 checkout 模式。

参数：`coffee`（可省略）、`base_store`（可省略）、`temporary_options`（可省略）、`limit`（默认 3）

```json
{
  "limit": 3
}
```

### 目标查价与提醒

#### `set_target_policy`

独立保存「找找9.9」的半径和目标价；日常比价规则不变。

保存独立的目标价规则。半径支持 1–20000 米，金额非负，最多两位小数。返回保存后的规则；日常换店门槛由 set_comparison_policy 管理。

参数：`radius_m`（默认 5000）、`target_yuan`（默认 "9.90"）

```json
{
  "radius_m": 5000,
  "target_yuan": 9.9
}
```

#### `find_target_coffee`

「找找9.9」按默认饮品规格多点查目标结算价。继续用 scan_id 和 next_offset 逐批调用，直到 next_offset 为空。

从默认门店及常喝规格开始，对 13 个采样点返回的门店按 ID 去重，并按距原店的直线距离过滤。每页最多核价 6 家；等于目标价也算达标。首次可临时传 radius_m、target_yuan；定时任务用 source=scheduled。返回 stores、matched、coverage、累计 summary 和 next_offset。续查只需传同一次的 scan_id 与返回的 next_offset；为 null 时结束。扫描游标有效期约 24 小时。

参数：`radius_m`（可省略）、`target_yuan`（可省略）、`scan_id`（可省略）、`offset`（默认 0）、`source`（默认 "manual"）、`mode`（可省略，手动默认 all，定时默认 history）

```json
{}
```

#### `get_check_history`

啡比今天查过了吗？返回上海日期内目标查价的手动和定时记录、进度、达标数及两类最低价。

按上海日期查询从此功能启用后开始记录的检查。返回每次的来源、开始时间、完成状态、发现数、已核价数、达标数和两种最低报价（全部门店、未发现取餐限制的门店）。仅看到校区或园区字样时会标记通行待确认。

参数：`day`（可省略）

```json
{
  "day": "2026-12-01"
}
```

#### `collect_target_alerts`

定时任务在每个有命中的批次取出新增达标提醒；同一门店在上海时间同一天最多返回一次。

可在有命中的分页后调用。取出当天新增的达标门店及核价时间，同时写入提醒去重记录，同一门店在上海时间同一天最多返回一次。空数组表示没有新的达标提醒；调试查看命中时可直接读搜索页的 matched。

参数：`scan_id`（必填）

```json
{
  "scan_id": "替换成此次搜索返回的 scan_id"
}
```

### 订单、记账与价格历史

#### `import_order`

按瑞幸订单号导入下单时间和门店；详情缺少坐标时可传查询到的同 ID 门店。

查询官方订单详情，按订单号保存下单时间和门店。缺少坐标时可用 store 补充同 ID 门店。返回 store、ordered_at；重复导入更新该记录。实付记账另用 record_expense。

参数：`order_id`（必填）、`store`（可省略）

```json
{
  "order_id": "替换成真实订单号"
}
```

#### `get_recent_store`

按下单时间读取最近一次已导入订单的门店。

按实际下单时间返回最近一笔已导入订单的完整门店对象。还没有导入记录时返回错误提示。

参数：无。

```json
{}
```

#### `record_expense`

手动登记实付人民币金额，以订单号去重。

手工记录付款日期和实付金额，单位为分，必须非负。相同订单号、日期及金额可重复调用；同号金额或日期冲突时报错。返回订单号和实付分数。

参数：`order_id`（必填）、`paid_on`（必填）、`paid_cents`（必填）

```json
{
  "order_id": "示例订单-A123",
  "paid_on": "2026-12-01",
  "paid_cents": 990
}
```

#### `get_monthly_expense`

按 YYYY-MM 查询本地登记的订单数量和实付总额。

汇总本地已登记的付款记录，返回 month、orders、total_cents、currency。月份格式 YYYY-MM；没有记录时数量和金额均为零。

参数：`month`（必填）

```json
{
  "month": "2026-12"
}
```

#### `get_price_history`

查询本地历史报价。默认本周（上海时间），含首尾日。按门店、SKU 和报价类型分别返回最低价及样本数。

按上海日期查询本地报价，含起止日。默认结束日为今天，起始日为结束日所在周的周一。可按门店、SKU 或完整商品名过滤。observations 是逐笔样本，summaries 按门店、SKU 和价格类型列出最低价与样本数。

参数：`start`（可省略）、`end`（可省略）、`store_id`（可省略）、`sku`（可省略）、`product`（可省略）

```json
{
  "start": "2026-12-01",
  "end": "2026-12-07",
  "store_id": 602825
}
```

#### `compare_price_history`

查询当前基准门店同 SKU 价格，对比过去 30 个上海自然日（不含今天）的每日均价。

实时查询当前默认门店或命名地点的饮品价格，再和过去 30 个自然日的同店、同 SKU、同价格类型记录比较。返回当前金额、有样本的天数、历史日均价及价差；没有历史时均价和价差为 null。

参数：`price_type`（默认 "estimate"）、`place`（可省略）、`coffee`（可省略）

```json
{
  "price_type": "estimate"
}
```

#### `recheck_coupon`

传入领券前 `preview_coffee` 或逐店结算结果的 `preview_ref`，重新预览相同门店、相同 SKU 的一杯。返回原价快照 `before_yuan`、本次结算价 `now_yuan`、价差 `saved_yuan`、是否达到 ¥9.90 和新的引用。原快照保留，可再次对照。差价本身不足以判断是哪项优惠生效。

```json
{"preview_ref":"替换为上次结算返回的引用"}
```

#### `explain_discount`

问“今天为什么便宜了？”时传 `{}`。啡比预览默认门店和饮品，在本地选择同店同 SKU 最近一个更早日期（上海时间）的最后一次预览。结果显示两次的记录时间、原价、优惠总额、结算价和券信息。`change_yuan` 为本次减上次，例如优惠增加 2.55 元、结算价下降 2.55 元。数据不足时显示未知；未记录历史明细的日期只能比较结算价。

也可直接传两次已保存的引用，比较同一天领券前后的变化：

```json
{"before_ref":"领券前的预览引用","after_ref":"领券后的预览引用"}
```

有官方券名时列出名称；只有券码时显示“券名未知”及数量。历史明细只保存券名与数量，不保存券码。价格到 ¥9.90 本身不能证明使用了某一张特定券。`recheck_coupon` 的返回也包含同样的 `discount_comparison`。

#### `walking_route` · 步行去取咖啡

“从公司走到推荐的瑞幸，要多久、怎么走？”起点和终点各传一个包含 name、longitude、latitude 的高德坐标对象。比价结果的 route_point 可以直接作终点。起点需由用户提供，或使用用户明确指定的已保存地点。返回高德规划步行距离（米）、预计分钟、逐段指引和步行导航链接；换店筛选仍按直线距离。

```json
{"origin":{"name":"前海桂湾酒店店","longitude":113.898512,"latitude":22.527789},"destination":{"name":"卓越前海INTOWN店","longitude":113.898336,"latitude":22.529249}}
```

按[高德官方 MCP 接入说明](https://lbs.amap.com/api/mcp-server/gettingstarted)申请有调用权限的 Key，通过客户端环境变量 AMAP_MAPS_API_KEY 提供，并在 Codex 的 env_vars 中允许传递。重新加载服务后生效。缺少 Key 或上游未返回路线时，仅提供带起终点的高德步行导航链接，不估算步数或距离。
