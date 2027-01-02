# 显式隔离 DSH 工厂

isolated_dsh_factory.create_worker(runtime) 可由已有 ProjectWorker 的可信启动文件调用。导入不创建引擎、不查找凭据、不注册插件、不选择模型。当前会话和许可仍由既有 createDshProjectHost、私有 worker 管道和 SDK 提供。

启动方明确传入 root、gateway_home、manifest、engine_factory 和 engine_options。前四项使用绝对路径。root 与 gateway 目录由启动方为本次隔离实例准备，引擎工厂为启动方选定的 Python 文件，导出异步 create_engine(engine_options) 并返回已初始化的实际引擎。引擎工厂自己负责初始化失败时清理已获得资源。父请求或模型不能更换这些启动绑定。

最小启动文件如下，项目根目录由启动方原有导入环境提供。

~~~python
async def create_worker(runtime):
    from memory_guard.isolated_dsh_factory import create_worker as compose
    return await compose(runtime)
~~~

## 宿主审核清单

manifest 的 format 固定为 trusted-dsh-source-manifest-v1，binding 精确包含 worker 的 client、project、bank 和 scope_identity。mappings 是宿主审核的有序列表，每项包含 event_id、original、revision、claim、value、fact_text、action 和 expected。claim 使用现有 Claim 字段，action 使用 fact、correct 或 change，expected 为该事件预期账本修订。

例如原文为 driver / version = 6，宿主审核的实际提取全文为 The driver version is 6. 时，二者分别填入 original 和 fact_text。value 仍来自原件意图。工厂不会根据提取结果猜 claim、value、原件版本或许可。不同原件恰好全文相同也不能自动归并为一个来源。

工厂只从本实例 OriginalOutbox 已确认 stored 的受保护原件建立映射。原文和版本须与清单相同，文档标识须匹配该 outbox 的真实 turn-<ref>，实际 fact 位于这一固定文档。每次通过现有 HindsightSources.resolve 核对原文、完整提取、作用域、版本、唯一性和失效状态。账本事件携带真实 turn_ref，禁记和派生排除规则继续生效。银行内其他同文档、未确认或被排除的原件不会获得事实绑定。

静态提取全文可直接核验，空 fact_text 可显式启用下文自动审核。有限样例清单和当前测试不能证明一般模型质量。

## 读取与关闭

DshHostReads 新增可选 prepare_context。默认 None 保留既有行为。提供时，它接收仅含同步 recheck 函数的关键字参数，须返回 awaitable，正常完成值严格为 None。False、未知对象、同步结果、异常和取消均拒绝。既有权限、绑定、问题格式及 busy 检查先执行，await 完成后再次执行既有检查，再创建本次同步 reader。context 与 revision 的在途配对行为保持原规则。

工厂在 observe 确认 stored 后及每次获准的新 context 前重验已归属来源。reader_factory 每次提供最新的 SourceSpec 快照。manifest、引擎启动文件、许可或原件发生变化时，旧配对不能继续交付。关闭沿所属 worker 生命周期取消或结束自有请求，再关闭引擎。关闭诊断只保存作用域、摘要、修订和不透明来源标识，不复制原文、提取全文、值或完整引擎配置。

factory-binding.json 记录固定绑定、manifest 摘要、引擎启动文件摘要和 engine_options 摘要，原始 engine_options 不落盘。使用同一隔离目录重启时绑定须相同，现有事件幂等重验，新工厂不恢复旧许可。修改配置或审核清单时可由启动方准备新隔离实例，正式配置和历史数据库不被自动迁移。

## 本地验证

~~~powershell
python -B -X utf8 -m unittest tests_guard.test_isolated_dsh_factory tests_guard.test_isolated_dsh_auto_review tests_guard.test_dsh_reads tests_guard.test_dsh_read_channels
python -B -X utf8 -m tests_guard.pg_dsh_isolated_factory --pg-bin $pg --package $package --dsh-sdk-root $sdk
~~~

第二条命令使用新临时 PostgreSQL、真实 DSH SDK 和私有 worker。测试的原件消费、提取写入、来源重验和读取流程真实执行，生成、提取、向量与许可依赖为脚本。它验证初始6、更正后同会话与新会话7、删除当前原件后待核验、撤权无新项目 RPC 和关闭资源。它没有运行远程模型，没有安装正式客户端，也未验证一般语义准确率或独立未见题。

## 可选自动提取映射

启动选项可额外成对提供 source_review_factory 和 source_review_options。前者为可信绝对 Python 启动文件，导出异步 create_reviewer(sources,options,*,is_authorized)，返回绑定同一 HindsightSources 的 SourceMappingReviewer。启动方提供已有模型回调和凭据路径，工厂不选择提供商，不新增授权服务。回调必须保留本轮实际请求、回复、结束与完整用量，失败也计入，缺失用量不能当作零。工厂计数 attempts 表示调用审核器次数，无法独立证明服务商请求次数或计费。

manifest 的 fact_text 为空串时，启用自动模式。original、claim、value、revision、action、expected 仍由可信宿主固定，工厂仅向审核器提交这个已归属原件同一真实文档内的完整提取候选。unknown、contradicted、无效字段、来源变化或多个受支持候选不会登记映射。静态 fact_text 路径保持原行为，即便配置了 reviewer 也不发模型请求。

进程内缓存只保存审核通过的精确 SourceSpec，键包含完整实际文档、metadata、fact及其状态、固定spec、审核器与规则版本。命中前后复读完整文档和fact并经 sources.resolve，持续检查 reviewer对象绑定、其独立授权回调、当前请求许可及原件禁记状态。文档在等待另一个资源前即复制，防止共享可变回复别名污染比较。内容变更不沿用旧批准，重启不加载审核缓存，审批规则变更后由启动方创建新实例和当前映射。

自动 SDK 集成测试与静态清单分别为两个方法，共享原有实际worker/SDK链。自动测试使用脚本语义判断，两次调用审核器及后续真实来源复读缓存，仍未证明真实模型准确率。另有15项自动组合单测覆盖unknown附加主张、多候选、等待时禁记、缓存后撤销独立审核许可、内容变化及重启重审。正式部署、自然语言自动理解用户事实意图和独立未见题仍未完成。

## 配对交付与候选清单稳定性

read_current 为读取链提供独立的同步复核，检查当前启动绑定、审核器自身固定对象与版本、审核器独立授权回调，再复查启动绑定。它接入 DshHostReads 既有授权检查，因此覆盖 context、revision 以及发送锁取得后的 check_delivery。审核器默认授权仍指向基础 current，二者不递归。原件存储沿原有父许可和隐私规则执行，审核器许可不被当作原件存储授权。

每个已归属文档的完整候选清单在返回后立即深复制，校验分页完整性、文档归属和唯一规范 UUID。所有候选与模型等待结束后，提交当前映射事件前重新读取本轮所有扫描文档，完整清单有变化就拒绝本轮映射，并比较已 stored 的受保护原件集合。这个检查捕获可观察的等待期间新增、删除、改变或调序，仍不能提供引擎与本地账本之间的跨服务原子提交保证。
