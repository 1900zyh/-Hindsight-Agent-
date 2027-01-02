# 可选隔离 DSH 用户意图工厂

isolated_dsh_intent_factory.create_worker(runtime) 从可信启动文件组合现有 DshHostStorage、CorrectionIntentReviewer、DshHostReads、VerifiedHostReader 与私有 worker。模块导入不读写文件，不启动引擎或服务，不选择模型或凭据。产品不创建初始事实，不接收逐条消息的 value、action、expected 或原文映射表。

## 启动契约

runtime.binding 沿用既有 client、project、bank、scope_identity，client 为 dsh。现有 runtime.permissions 提供 active、admission_current 与 read_current。宿主保持实际已验证的会话、所有者和项目绑定。

runtime.options 精确提供下列字段。

| 字段 | 用途 |
| --- | --- |
| root | 本次 worker 已存在的绝对目录 |
| gateway_home | 已存在的绝对读取目录 |
| engine_factory | 可信绝对 Python 文件 |
| engine_options | 仅传给选定引擎工厂 |
| intent_factory | 可信绝对 Python 文件 |
| intent_options | 仅传给选定意图工厂 |
| claim | 一个启动方固定的普通用户事实 Claim |
| reviewer_version | 显式审核器版本 |
| rules_version | 显式规则版本 |
| branch | 与固定 Claim.branch 相同的读取分支 |

engine_factory 导出 async create_engine(options)，返回已初始化引擎。引擎工厂负责自身初始化失败时清理资源。intent_factory 导出 async create_reviewer(ledger,claim,options,*,reviewer_version,rules_version,is_authorized)，返回精确类型 CorrectionIntentReviewer，保留同一 ledger、Claim 对象及版本。回调工厂负责接入既有模型与完整请求、回复及失败用量记录，产品不发现或挑选提供商。

同 root 重启核对项目银行、root、gateway_home、Claim、branch、版本、两个工厂路径与内容摘要以及各自 options 摘要。原始 options 不写入固定文件。没有持久授权或模型批准缓存。启动时核对父许可及 reviewer 绑定，当前 read 许可只在实际读取请求内核对，不要求宿主先伪造读取操作。

## 存储、意图与读取

普通原件准备和存储沿用当前基础父许可与 admission。单独的读取许可或 reviewer 不可用不扩大成普通原件禁存要求。消费后的 qualify 通过已有异步意图审核，范围未知、值引用不唯一、字段错误、撤权、禁记、回调或绑定变化继续拒绝资格确认。

模型仅在固定 Claim 和作用域内判定原文语义及唯一原文值引用。宿主映射 assertion、correction、change 到既有 fact、correct、change 动作，并取得当前预期修订。它不能选择许可、事件ID或任意 Claim。部署、验收等特殊证据类别仍禁止作为普通用户事实。

读取是本地 user-turn 事件的当前投影，不将它冒充远程 hs 事实映射。每次读取核对当前父读取许可、固定启动文件及捕获的 reviewer 检查方法与对象绑定，context/revision 配对和最终交付沿现有实现。原文被隐私规则撤回后不会回落到旧值。关闭先撤销实例，再用捕获的关闭方法关闭 reviewer 与引擎，reviewer 清理异常也会尝试关闭引擎。关闭回执仅含绑定、摘要、修订和安装标识。

## 本地可执行验证

~~~powershell
python -B -X utf8 -m unittest tests_guard.test_isolated_dsh_intent_factory
python -B -X utf8 -m tests_guard.pg_dsh_intent_factory --package $package --dsh-sdk-root $sdk --pg-bin $pg
~~~

第一条为 18 项脚本 unit。第二条创建临时 PostgreSQL、实际 SDK profile、现有 loader 与私有 worker，从空账本启动。首条实际用户输入消费前为待核验，消费后才有第一个 user 事件。测试核对6、更正后同会话和另一会话7、恢复/并发/卸载/重新加载、撤回更正后待核验及撤权无新RPC。隐私撤回由可信测试宿主直接写入既有 PrivacyStore，不提供新的产品命令或授权服务。

引擎、原文存储、SDK 消费、配对与SQL读回为实际执行。模型审核、生成、提取、8维向量及所有者许可为明确脚本依赖，测试不发外部模型请求。工厂依赖现有意图实现，其已知60题诊断仅56项符合预期，仍有动作分类、Unicode原文引用及引用历史语境的限制。不能据此声称语义可靠、正式桌面加载完成或独立盲测达标。

不新增服务器、GUI、定时器、授权服务或正式配置。固定单 Claim 的显式装配减少手写测试 bootstrap，通用主题发现、一般 hs 映射、正式客户端部署和总体 PDF 验收仍有缺口。
