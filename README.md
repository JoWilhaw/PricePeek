# PricePeek-agent

面向电商比价的多智能体项目。当前开放 AgentScope 任务派发、上下文治理、偏好记忆和 Redis 控制模块。可离线运行四次模型调用的示例，无需 API Key。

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

## 上下文与长期记忆

[ContextBudget](app/application/harness/context.py) 通过 AgentScope 的 on_model_call 钩子处理请求副本。在当前 buyer 消息前注入预算和目的地，保留系统前缀。超过输入限额后先裁剪历史工具输出，再摘要历史轮次。摘要函数和包含工具 Schema 的计量函数由调用方提供。当前轮超限会明确报错，原会话仍可用于重试。接线示例见 [四次调用测试](test_agent_loop.py)。

[候选队列](app/infrastructure/candidates.py) 接收明确的长期喜好单句。调用方从已认证会话取得买家身份，将消息交给 enqueue。[Worker](app/memory_worker.py) 通过 PostgreSQL 行锁领取任务，租约为两分钟，最多领取三次。候选七天过期，用户通过 pending 查看后由 decide 确认或拒绝。同主题冲突与过期版本需要重新核对。当前模块提供 Python 接口，未包含审批页面。

[PreferenceIndex](app/infrastructure/pg_memory.py) 以 PostgreSQL 为准。调用方准备专用 Qdrant 集合和异步向量函数，确认或撤回后按买家串行调用 sync。recall 先检索向量，再验证当前事实。正向偏好按名次与 180 天半衰期排序，负向约束全部保留。

### 运行与验证

~~~sh
python -m unittest -v test_context test_memory
~~~

未设置 PRICEPEEK_TEST_DATABASE_URL 时跳过数据库集成用例。完整验证需指定支持创建临时 schema 的独立 PostgreSQL 测试库。测试使用合成向量和内存 Qdrant，结束后清理本次创建的 schema。

启动独立 Worker 时，先在专用数据库执行 [建表脚本](app/infrastructure/memory.sql)，通过环境变量 PRICEPEEK_DATABASE_URL 提供连接地址，运行 python -m app.memory_worker。不要把连接凭据写入仓库。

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
