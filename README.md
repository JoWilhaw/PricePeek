# PricePeek-agent

面向电商比价的多智能体项目。当前开放 AgentScope 任务派发、执行约束和 Redis 控制模块。可离线运行四次模型调用的示例，无需 API Key。

## 快速运行

在仓库根目录使用 Python 3.11 或 3.12 的独立虚拟环境。

~~~sh
python -m pip install -r requirements.txt
python -m unittest -v test_agent_loop test_agents
~~~

[四次调用示例](test_agent_loop.py) 使用真实 AgentScope Agent、FunctionTool 和消息回填机制。模型回复由脚本生成，商品为合成数据，测试不访问商城和模型网关。

| 顺序 | 执行角色 | 输入与输出 |
|---|---|---|
| 1 | 主 Agent | 接收“查 P1001-S1”，发出 task_dispatch |
| 2 | 检索专家 | 接收任务说明，发出 product_search_tool |
| 3 | 检索专家 | 读取工具返回的 SKU 和证据，生成结论 |
| 4 | 主 Agent | 读取结构化交付，返回“P1001-S1 在售” |

## Multi-Agent 编排与 Harness

- [任务派发](app/application/tools/task_dispatch_tool.py) 将专家封装为可并发执行的工具。由调用方提供模型、提示词和可信工具，专家每次派发单独实例化。工具适配器通过 record_result 提交证据，模型文本不能自行新增证据。编号核验仅覆盖示例目录的商品和 SKU 格式，不保证价格等所有事实都正确。
- [专家隔离](app/application/agents/isolated.py) 将任务状态与父会话隔离。开启 fork 时检索专家额外接收预算和目的地的只读快照。调用方仍需过滤任务说明中的个人信息。
- [状态与权限](app/application/harness/p0.py) 保存槽位来源、修订及冲突，检查计划依赖，以 Task、Attempt、Result 记录派发、重试和交付。调用方按会话绑定状态，负责持久化及最终审核。独立版仅开放只读检索和订单查询，无下单及取消权限。
- [循环检测](app/application/harness/loop_detector.py) 在单次专家执行内保留最近六次调用的指纹。同参数、同业务结果出现三次时返回提示，调用方可将提示附加到工具响应。检索元数据变化不影响业务指纹，价格和库存变化仍会被识别。
- [编排测试](test_agents.py) 覆盖并发证据隔离、只读约束、失败重试、依赖阻塞、取消清理和订单查询。

本仓库未包含完整 Web 服务、真实商品数据、审批服务和模型凭据。

## Redis 控制模块

| 模块 | 行为 |
| --- | --- |
| [DailyBudget](app/infrastructure/p1_quota.py) | 按 Redis 服务器 UTC 日期预留、按用量结算，重复结算不重复扣费。 |
| [AtomicBreaker](app/infrastructure/atomic_breaker.py) | 用 Lua 原子控制熔断状态，用租约和探测凭据拒绝过期结果。 |
| [集成测试](test_controls.py) | 使用本机 Redis 验证并发竞争、重复结算、租约失效和恢复。 |

需要 Python 3.11+ 与监听 127.0.0.1:6379 的测试 Redis 7.x，测试使用随机键并在结束后清理自己的键。可通过 PRICEPEEK_TEST_PORT 指定端口。需要认证时由本地环境传入 PRICEPEEK_TEST_PASSWORD。

~~~sh
python -m unittest -v test_controls
~~~

预算约束的是预约时的估算值，实际用量超过预约仍会据实结算。调用方要保存预约票据。熔断器的准入和结果回报应在同一个异步任务中执行，示例适配器见测试文件。
