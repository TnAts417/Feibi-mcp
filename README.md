# 啡比 · feibi-mcp

本地服务使用 MCP stdio 接收工具调用，通过 Streamable HTTP 调用瑞幸的门店和商品查询。个人偏好和手工登记的消费存在项目目录的 data/coffee.db。设置 COFFEE_DATA_DIR 可指定数据目录。

## 接入 Codex

当前工作区已创建 Python 虚拟环境。将以下配置加入 Codex 的 config.toml，重新加载 MCP 服务。门店和商品查询优先使用环境变量 LUCKIN_MCP_TOKEN，缺省时从 Codex 配置中的 my-coffee 读取同一瑞幸地址的 Authorization 请求头。本地收藏、比价和记账可直接使用。

```toml
[mcp_servers.feibi-mcp]
command = 'D:\feibi-mcp\.venv\Scripts\python.exe'
args = ['D:\feibi-mcp\server.py']
env_vars = ["LUCKIN_MCP_TOKEN"]
```

其他支持 stdio 的客户端使用相同的 command 和 args。迁移项目后请更新绝对路径，在项目目录运行以下 PowerShell 命令重建环境。

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
```

## 试用

- 「啡比，比一下。」按默认饮品、门店和换店规则查询实时预估价。

- “把默认咖啡设为生椰拿铁，口味少冰。”使用 set_preferences。可以再用 compare_nearby_stores 查询坐标附近的门店，把选中的真实门店 ID 连同饮品和口味一起保存。
- “我收藏的咖啡是什么？”使用 get_favorite_coffee。
- “帮我准备今天的咖啡。”使用 prepare_daily_coffee 补全参数并搜索商品，返回候选。该步骤止于选品。
- “两家门店同规格拿铁券后分别是 9.90 元和 10.50 元，哪家便宜？”使用 find_cheapest_coffee，以分传入已知实付报价。客户端也可以把其他工具查到的报价传进来。
- “把订单 A123 记在 2026-12-01，实付 9.90 元。”使用 record_expense。get_monthly_expense 按付款月份统计已登记订单。

## 开发自己的工具

在 server.py 中添加带类型注解的函数并用 @app.tool() 注册。函数文档字符串会显示给客户端。封装新的远程查询时，先核对上游 tools/list 返回的名称和参数，再使用 upstream() 调用。例如，prepare_daily_coffee 将本地 store_id 转为上游 deptId。

上游地址参考 [luckin-mcp-proxy 项目说明](https://github.com/wyhAcc/luckin-mcp-proxy)。更新 my-coffee 的令牌后，下一次代理查询会读取新值。




## 最低价预览与价格历史

“看看最便宜那家结算多少”调用 preview_cheapest_coffee，重新查询附近门店，并使用最低报价对应的门店和 SKU 做一杯的结算预览。同价优先原店。返回搜索预估价、结算预览价及官方优惠数据。

每次实时比价的有效报价以 estimate 保存，单杯结算预览价以 checkout 保存。get_price_history 默认查询上海时间本周，可传日期范围、门店 ID、商品名或 SKU。各门店、规格及价格类型分别统计。数据从启用该功能后开始积累。

## 开发与测试

server.py 注册 MCP 工具；luckin.py 处理瑞幸鉴权和 MCP 通信；pricing.py 处理商品匹配、比价和预览；storage.py 管理 SQLite。原有 stdio 启动命令继续使用。

在项目根目录运行离线回归测试：

```powershell
.\.venv\Scripts\python -m unittest discover -s tests -v
```

## 选店与历史比较

- “只看营业中的店”使用 open_only；营业状态来自瑞幸，距当日或次日打烊不超过 30 分钟标记 closing_soon。默认排除明确非营业门店，严格筛选也排除状态未知门店。
- “500 米内，省 2 元才换店”可临时传 radius_m 和 min_saving_yuan；要长期保存使用 set_comparison_policy。距离为门店间直线距离，门槛作用于原店有有效报价的情况。
- “按结算价比一次”使用 find_cheapest_coffee 的 price_type=checkout。对各门店匹配到的同规格单杯逐一调用预览，按有效结算金额排序，并保留估价及失败原因。
- “今天比平时贵吗”使用 compare_price_history，比较同店、同 SKU、同价格类型的过去 30 个自然日。每个有记录的日期权重相同，缺少记录时只报当前价格和样本天数。
- save_place 保存具名地点及基准门店，list_places 查看清单。比价时传 place 即可临时切换，不改默认门店。
