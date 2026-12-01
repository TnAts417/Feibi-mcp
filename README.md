# 个人咖啡 MCP Proxy

本地服务使用 MCP stdio 接收工具调用，通过 Streamable HTTP 调用瑞幸的门店和商品查询。个人偏好和手工登记的消费存在项目目录的 data/coffee.db。设置 COFFEE_DATA_DIR 可指定数据目录。

## 接入 Codex

当前工作区已创建 Python 虚拟环境。将以下配置加入 Codex 的 config.toml，重新加载 MCP 服务。门店和商品查询优先使用环境变量 LUCKIN_MCP_TOKEN，缺省时从 Codex 配置中的 my-coffee 读取同一瑞幸地址的 Authorization 请求头。本地收藏、比价和记账可直接使用。

```toml
[mcp_servers.personal_coffee]
command = 'D:\Personal-coffee-MCP\.venv\Scripts\python.exe'
args = ['D:\Personal-coffee-MCP\server.py']
env_vars = ["LUCKIN_MCP_TOKEN"]
```

其他支持 stdio 的客户端使用相同的 command 和 args。迁移项目后请更新绝对路径，在项目目录运行以下 PowerShell 命令重建环境。

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
```

## 试用

- “把默认咖啡设为生椰拿铁，口味少冰。”使用 set_preferences。可以再用 compare_nearby_stores 查询坐标附近的门店，把选中的真实门店 ID 连同饮品和口味一起保存。
- “我收藏的咖啡是什么？”使用 get_favorite_coffee。
- “帮我准备今天的咖啡。”使用 prepare_daily_coffee 补全参数并搜索商品，返回候选。该步骤止于选品。
- “两家门店同规格拿铁券后分别是 9.90 元和 10.50 元，哪家便宜？”使用 find_cheapest_coffee，以分传入已知实付报价。客户端也可以把其他工具查到的报价传进来。
- “把订单 A123 记在 2026-12-01，实付 9.90 元。”使用 record_expense。get_monthly_expense 按付款月份统计已登记订单。

## 开发自己的工具

在 server.py 中添加带类型注解的函数并用 @app.tool() 注册。函数文档字符串会显示给客户端。封装新的远程查询时，先核对上游 tools/list 返回的名称和参数，再使用 upstream() 调用。例如，prepare_daily_coffee 将本地 store_id 转为上游 deptId。

上游地址参考 [luckin-mcp-proxy 项目说明](https://github.com/wyhAcc/luckin-mcp-proxy)。更新 my-coffee 的令牌后，下一次代理查询会读取新值。



