# 项目记忆校验与隔离验收

本目录提供给可信宿主调用的 Python 模块和[接入副本及隔离宿主](bridge/README.md)。直接运行下面的示例只会创建临时账本。项目不会自动安装插件、改变 Hindsight 设置、启动调度器或把既有对话导入账本。显式启动的 DSH 隔离宿主可以自动发现并核验此前准备的原件，相关范围见[启动与恢复说明](bridge/README.md#可运行的-dsh-隔离宿主)。

已有 DSH 项目工作进程可显式使用[隔离工厂](ISOLATED_DSH_FACTORY.md)组合实际引擎、受保护原件队列、来源清单和配对读取。异步来源改写审核见[来源映射审核](SOURCE_REVIEW.md)。工厂只处理本实例已确认交付且当前允许使用的原件，账本保留其真实轮次归属。模型判定不能建立用户身份、原件所有权或操作授权，正式客户端不会因导入这些模块自动启用。

无预置值的[用户意图隔离工厂](ISOLATED_DSH_INTENT_FACTORY.md)可从空账本接入获准用户原话。启动方固定单个事项和当前权限，意图模型判定原话并提出逐字值引用。现有语义诊断为56/60，动作误判与误拒仍需保留，正式环境不会自动启用。

固定事项可启用[最新更正进度](LATEST_CORRECTION_PROGRESS.md)，通过既有中文只读命令查询，无需预先提供事件编号。最新来源失效时不回退到旧更正，查询不调用模型或启动维护。

已有[可选任务工厂](ISOLATED_DSH_TASK_FACTORY.md)可将同项目的 TaskWorkerBindings 接入该隔离宿主，沿用多任务选择、当前卡片确认和运行中任务跟踪。默认任务通道继续关闭，任务内容不能指定命令或授予操作权限。

已有宿主可显式登记[任务只读投影](DSH_TASK_PROJECTION.md)，将当前任务选择或运行状态放入实际 SDK 的模型输入。默认关闭，仅接受有限的继续或恢复短句。两次复读会拒绝已发现的状态变化，跨进程原子性尚未建立。隔离工程验证使用脚本语言提供方和临时 PostgreSQL，API 调用为零，独立盲测仍待完成。

## 实际操作结果与任务检查点

`TaskExecutionHost` 连接已有 `TaskStore.execute_once` 与启动方持有的真实操作句柄。启动方显式提供固定 `TaskRunBinding`、同步 submit、只读 observe 及当前环境查询。描述在执行前持久登记，包含原操作、授权版本、构建、尝试、阶段、下一步和完成含义。重建宿主须匹配同一描述，不能给旧操作换环境或更换结果解释。登记描述不构成新授权，提交时继续在 TaskStore 的最终事务内检查当前授权、租约及实际环境。

`continue_task` 只观察原操作，不会调用 submit。运行中更新进度，成功或失败都要求与 operation、build、attempt 相符的独立回执。提交回执丢失时保留 unknown，从已有句柄或持久结果核对，禁止盲目重试。冲突检查点保留双方证据，重复或并发回读冲突事件仍返回 verify。只有已实际应用的结果检查点才报告 read_result，之后的新进度也不会被旧结果覆盖。

`task_execution_sdk` 用真实 SDK 工具事件调用这个接口，再运行拥有的临时子进程。成功与失败各自验证只启动一次，后续模型输入包含更新后的进度、阶段及下一步。`TaskSelectionHost` 另把已有任务选择、版本化提案和当前回复确认接到此接口，说明见[固定任务的 SDK 工具注册](bridge/README.md#固定任务的-sdk-工具注册)。执行与观察可以接收同步 recheck，回调关闭会话或撤权后停止后续检查点更新与交付。测试授权和语言回应明确为合成依赖，正式客户端的真实来源、回复对应及授权收集仍待验收，宿主整体重启后的任意操作句柄恢复也尚未建立。

## 服务端候选校验与独立回读

`ServiceCandidateValidator` 经 Hindsight 的 operation_validator 构造参数装入实际引擎，保留全候选标题与正文矛盾检查及最多一次重写。`GuardedPageService` 使用独立读引擎核验同库原件、来源版本和写后同版正文。固定登记的状态页使用 Pages 的规范 claim/value 投影，该入口继续拒绝自由摘要。需要审核固定页面的改写正文时，可显式接入下节的独立语义模式。

refresh 显式刷新登记页，step 处理已到期登记页。并发 step 在锁内复查任务，避免重复刷新。关闭或观察到撤权后拒绝继续生成或交付。原件可能在候选通过后失效，页面写入也可能已经完成，之后独立回读会拒绝使用并保留 pending。校验钩子无法提供跨服务原子提交。

该入口不会隐式启动调度器。AsyncMaintenance 与显式启动的 AsyncMaintenanceLoop 可在自有异步任务中处理到期页面，复用原有预算预留、跨请求 SQLite 排他锁、活跃任务更正优先排序和 jobs 合并。锁在 await 期间保留，账本写事务保持短小。每次请求复查当前许可，缺少用量或超预算时暂停，旧稿因更正失效时保持最新任务待办。

启动方在专用写引擎构造前，通过官方 HINDSIGHT_API_MODEL_CALL_EXTENSION 加载 memory_guard.maintenance_usage:MaintenanceUsageExtension。已有扩展应转交给同一数值收集器，避免重复 ModelCallRecorder。GuardedPageService.publish_for_maintenance 使用真实引擎刷新，再独立回读同版正文和原件 lineage，仅返回写入与回读快照。AsyncMaintenance 持自身 ticket 执行唯一一次本地 Pages.verify，来源清单与页面名称仍由可信启动方固定。

用量记录包括失败尝试、重写及向量请求，核对实际 operation 树、调用数量、bank 与数值收据。缓存输入属于 input 子集。这里统计引擎报告的 token，不等于服务商精确账单。per_refresh 是整次预留和事后核算门槛，页面 max_tokens 仅限制单次生成输出，无法保证包含输入与重试的总费用从不超限。迟到的继承任务报告用量时会重新保留预留、标为未知、暂停并隔离页面，但无法收回已经交付的内容。停止事件循环前需停止并等待其自有任务，loop.close 依赖发布方配合取消。

可信启动方可给 AsyncMaintenance 提供 page_names 字典，固定每个登记页的名称。构造时复制清单，循环只处理清单内页面，逐页完成核验后继续处理下一个到期待办。失败、预算不足或权限失效仍按原规则等待或暂停。未提供清单时沿用单一 name 参数。pg_async_maintenance 另用两个不同名称的实际页面验证连续刷新、独立读回与预算结算。

正式服务安装、通用自由摘要的真实语义效果、真实成本对照、长期公平性及整个服务进程崩溃恢复仍需验证。上述真实初始化引擎、官方扩展加载和临时数据库测试中的生成、向量及用量数值均为明确合成依赖。

## 固定页面的语义审核与上下文交付

[`semantic_pages.py`](semantic_pages.py) 提供显式的独立语义模式。可信启动方用 `SemanticPage` 固定页面标识、名称、分支和 `SourceSpec` 原件清单。当前支持立项、部署、撤回及验收四类状态，各自要求 registration、runtime、user、test 原件。部署保留环境，验收保留构建和尝试编号，同一事实可以有多个独立原件。原有 `Pages.verify`、`ServiceCandidateValidator` 及结构化页面标准保持原行为。

启动方在实际写引擎构造时提供 `SemanticCandidateValidator`，再用同一 validator 创建 `SemanticPageHost`。host 绑定同作用域账本、独立读引擎上的 `HindsightSources`、页面清单、当前授权查询和异步 `reviewer`。审核器由可信宿主提供，并显式设置 `reviewer_version` 和 `rules_version`。本模块不会选择模型、下载模型或调用外部提供商，现有测试也无需新增模型。

官方 before-write 校验钩子审核完整标题与最终正文，保留已有的显式状态矛盾筛查。审核请求包含当前原件、版本、候选全文、分支、事实及当前状态摘要。审核回复必须覆盖全文的连续片段，并逐段回显精确原件引用、版本、类别和原文位置。缺段、unknown、contradicted、伪造引用、错版本或额外批准字段都会拒绝。原件和候选正文始终作为待核验数据处理，不能据此生成权限。

审核回执以摘要形式保存在原账本中。`current()` 独立读取实际页面、当前原件和来源链，重新匹配完整审核绑定，并在异步来源检查之后再次读取实际页面。授权、分支、正文、原件版本或审核规则变化时，旧回执不能继续交付。账本、来源对象和页面账本的原始对象身份均固定，回调不能通过替换同作用域对象混用证据。未核验结果返回空上下文。远端调用与本地账本之间仍有并发变化窗口，调用方须保留自身的授权及快照协议。

接入已有读取链时，启动方给 `VerifiedHostReader` 提供同步的 `semantic_lookup` 选择回调，按固定查询返回 `SemanticPageRequest` 或 `None`。该请求须绑定同一账本、Sources、库、作用域及登记分支，用户或模型正文不能选择任意 host 或页面。`context` 和 `revision` 成对读取会再次复核当前页面，交付的 JSON 明确标注 `允许执行=false`。语义上下文可由宿主现有模型继续处理。`send_answer` 在该分支返回 `False` 且不发送派生短答，真实最终回答仍需单独验证。

可在仓库根目录运行独立协议测试，依赖 Hindsight API 运行环境、临时 PostgreSQL、Node.js、coding-agents 包和实际 DSH SDK。三个路径参数均由启动方显式提供。

~~~powershell
python -B -X utf8 -m unittest tests_guard.test_semantic_pages
python -B -X utf8 -m tests_guard.pg_semantic_pages --package $pkg --dsh-sdk-root $sdk --pg-bin $pg
~~~

临时真实引擎测试覆盖四类改写、候选拒绝、撤权、原件失效、重启回读、分支隔离、同事实多原件、回调对象替换和实际 SDK 输入交付。测试中的审核器、生成器及向量均为脚本夹具，真实模型调用次数为零。完整覆盖及精确引用只能证明协议检查完成，审核器仍可能错误判定语义支持。通用语义准确率、自然语言授权、正式双端部署和独立未见题验收仍保留缺口。

### 可选精简语义审核回复

[CompactSemanticReviewer](COMPACT_REVIEWER.md) 可由可信启动方显式接入同一 SemanticPageHost。宿主保留完整标题、正文与原件并固定分段，模型返回逐段判断和原件索引，再由宿主展开成既有完整审核 JSON。适配器不内置模型或提供商，不发网络请求，不修补模型回复，也不改变现有严格 schema、权限和独立原件再读。用量由既有可信回调报告，缺失用量继续保持未知。隔离测试采用脚本审核、生成和向量，不能据此确认真实语义准确率、成本改善或正式部署完成。

### 将语义页面交给已有后台维护器

可信启动方可用 `AsyncMaintenance(..., semantic_host=host)` 显式选择已登记的语义页面。维护器从 host 复制固定页面名称，复用原有单库预算预留、跨请求排他锁、当前许可及 `AsyncMaintenanceLoop`。发布回调使用 `host.publish_for_maintenance`，并固定实际写引擎、request_context 和当前许可查询。不得把该回调的返回值直接当作可交付上下文。

取得预算票据时，同一账本写事务即创建 pending 语义维护记录，绑定页面、revision、day 和 ticket。生成、审核及独立回读结束后，维护器先完成共享用量结算，再调用 `finalize_maintenance` 复查实际页面、原件、当前许可及同 day/ticket 的 settled 记录。成功将任务标为 `semantic_verified`，原有 canonical Pages 和 `pages_verified` 保持原有判断。循环识别此结果后继续处理到期待办。每轮只复核本 host 已登记的完成页，来源变化时重新排队。

审核器若使用模型，启动方还须提供同步 `reviewer_usage(request)`。返回值须精确包含 `input_binding`、布尔 `no_calls` 和数值 `calls` 清单。清单中每项包含 `call_id`、`bank`、`input_tokens`、`output_tokens`、`thoughts_tokens`、`cached_tokens`，计入同一 UsageCapture。审核确实未发生模型调用时，由可信适配器显式返回 `no_calls=True` 及空清单。缺少回调、异常、异步返回、错误绑定或无效数值都会保留预留并暂停维护，程序不会默认猜测零用量。失败审核尝试也须报告用量。

pending 维护记录会阻止公开 `current()` 和 `reaudit=True` 返回上下文，重建 host 继续读取这一持久状态。缺失用量、超预算、撤权或发布失败保留待办。已完成维护也在每次读取时检查同 day/ticket 的 settled 状态。迟到用量先立即停用当前 host 的交付，再排入账本处理以恢复预留、暂停并重新排队。跨进程状态传递和排队落盘仍有窗口，未建立远端调用的原子取消或硬性总费用上限。

可单独运行下面的报告组。

~~~powershell
python -B -X utf8 -m unittest tests_guard.test_semantic_maintenance
python -B -X utf8 -m tests_guard.pg_semantic_maintenance --package $pkg --dsh-sdk-root $sdk --pg-bin $pg
~~~

`pg_semantic_maintenance` 使用真实临时引擎及数据库，审核、生成、向量和用量仍为合成依赖。它验证共享维护与交付检查，未验证真实审核准确率、服务商账单、长期公平性或正式服务安装。

### 显式全新技术子任务范围

可信完整 Responses 宿主可用 `TechnicalSubtask` 登记精确技术提示词与有限 JSON 结果，用 `TechnicalStartup` 提供构造前独立批准的启动消息 type、role、content 摘要及固定模型。`CodexSubtaskScope` 在 provider 的完整 spawn 输出进入原生 CLI 前校验，当前通道只允许登记提示词与 fork_context=false。继承父历史、额外字段或未批准任务整体拒绝，不改写原始历史或自动替换 spawn 参数。

实际 child hook 与 HTTP session、thread、turn、root、parent 必须一致且 history_initialization=new。请求只允许完整已批准启动消息及唯一技术用户提示词。未知顶层 instructions 与额外消息拒绝。转发由宿主重建消息编号及固定无工具请求，源 tools 描述、client metadata、cache key 和其他未转发字段不进入下游。

返回前先缓冲完整响应，限制完整 JSON 为8192字节、结果文本为4096字节，只接受封闭字段和预登记的精确有限 JSON 数据，再生成宿主编号及规范 JSON。源响应和消息编号不会转发。多余个人字段、未批准结果及工具调用在发送任何 SSE 字节前拒绝，原生 wait 只得到固定的宿主错误。wait 的真实 child ID 与完成内容继续复核，许可异常、异步策略或非 True 会锁定该对象拒绝。

pg_codex_subtask_scope 的三个实际 CLI 场景使用显式 --startup-manifest，分别验证允许的 fresh 技术任务、执行前拒绝继承 fork、返回前拒绝个人字段。测试启动清单由隔离宿主预先批准并保存在运行目录之外，含真实平台启动正文，仅作为外部冻结依赖，不进源码。测试生成及准入策略均为合成，不能证明真实模型准确率或通用自然语言隐私分类。该有限结果模式要求可信宿主核实启动清单、任务及技术结果的真实性，不证明所有平台、第三方启动内容和其他数据通道都只包含必要信息。未显式安装此完整传输边界的客户端保持原行为。
## 可选的本地词法候选

可信启动方可创建固定的 `LocalLexicalIndex(scope, bank, entries)`，并通过 `lexical_index` 传给 `RecallGate` 或 `VerifiedHostReader`。每项 `LexicalEntry` 包含原始事实编号、类型和用于本地排名的文本。索引固定于单一作用域和库，最多 10,000 项，每项 65,536 字符，总计 16,777,216 字符。宿主读取入口还须显式提供原有 `allow_mixed_recall` 策略，默认配置保持原样。

本地 BM25 采用 Unicode 单词切分，未提供中文分词或词干处理。每次已有引擎检索成功后，本地最多补充五个候选，以固定等权 RRF60 合并，平分时依次按词法排名和引擎排名排序。合并保留原引擎候选至既有总量上限。索引文本仅参与排名，返回的编号仍须通过原有来源解析、更正覆盖、隐私和文档数量检查。原件删除或变更后，旧索引不能作为可交付证据。

回执分别记录 `raw_top5_ids`、`lexical_candidate_ids`、`fused_top5_ids` 和 `ranking_mode`。检索失败时沿用受限本地读取和待核验提示，不能单凭词法候选报告检索成功。本地排名在线程中等待，原有超时覆盖等待过程，超时不会强行终止已经运行的线程。公开历史数据上的离线对照只供诊断，实际候选准确率、中文检索效果及 PDF 的准确率目标仍需单独验收。

~~~powershell
python -B -X utf8 -m unittest tests_guard.test_lexical_candidates
python -B -X utf8 -m tests_guard.pg_lexical_candidates --pg-bin $pg
~~~

## 先验证更正和恢复

外部题源的本地准备与检索对照见[外部评测数据说明](BENCHMARKS.md)。该入口不安装插件、不调用模型，也不把公开数据自动记为独立盲测。

宿主使用现有 API 采集最终回答时，可按[模型回答与联合回执协议](../tests_guard/JOINT_PROTOCOL.md)预先冻结完整问题、当前候选源码、提供方标识和参数。联合运行由实际隔离引擎在模型边界调用 `JointCapture.invoke`，逐阶段先保存请求与检索、注入清单，再保存原始回答及实际消费结果。缺失阶段、超时和失败保留在原分母，旧版本诊断不能补记为新版本通过。协议不选择提供方、不读取凭据，也不主动调用网络。

通用 `ANSWER_RULES` 优先遵循当前问题明确要求的格式。精确单值回答不附加解释，普通状态回答保留影响结论的范围，任务进度保留仍生效的限制。未指定精确未知用语时仍解释证据不足的原因。提示文本和格式检查不能证明模型准确率，须另外保留真实回答及其失败。

需要比较刷新策略的真实服务用量时，可使用[显式提供方成本诊断](../tests_guard/PROVIDER_COST.md)。该入口单独记录 AB、BA 四库中的实际调用、维护结算、独立回读和失败，原有脚本令牌基线保持原样。缺失用量保留预留，超预算记录实际数值并阻止写入。虚拟排队、模型往返与数据库步骤分列，未取得单价和账单时不计算货币费用。

实际提取将原件改写为不同措辞时，可信宿主可按[原文与提取事实精确绑定](REVIEWED_FACT_TEXT.md)显式提供 `SourceSpec.fact_text`。原始文档片段和提取全文分别逐字核对，映射的对象、值及语义关系由宿主核验，程序不会根据模型改写推断授权或自动登记事实。默认空字段保留原来源身份及试点计划摘要，不同的显式提取全文纳入来源和试点绑定。

全量隔离报告的可选 SDK、真实引擎和 CLI 组使用最多三个并行工作线程。每组使用独立环境副本及既有临时目录，报告保留原组顺序。任一组失败会继续保留失败，等待已运行任务结束并取消尚未开始的任务。三个计时对照组先按原顺序单独运行，界面检查在全部可选任务结束后执行。单次并行运行耗时不能直接换算生产性能或相对串行的提速比例。

`pg_codex_simultaneous` 在同一临时引擎中运行两个实际 CLI 主进程，使用不同项目库和独立只读 SQL 连接。两边分别更正、派生子任务及移除来源，以屏障确认请求确有重叠。报告保留经过字段筛选的原生身份、消息摘要、调用关联、回读及进程时间，完整平台正文和本机路径不进入诊断。生成、提取、向量与准入策略仍是脚本依赖，该测试不证明独立生产服务或真实用户认证已完成。

在仓库根目录用 PowerShell 7 和 Python 3.11 运行。示例使用标准库、可创建硬链接的本地临时目录和合成记录。两次投递同一更正后，修订号应保持 2。程序读取新值时，相关页面还在等待后台复核。最后从更正前的备份创建离线副本，用独立保留的当前账本和隐私限制重放修订。

~~~powershell
@'
from pathlib import Path
from tempfile import TemporaryDirectory
from memory_guard import Ledger, Scope
from memory_guard.__main__ import dispatch
from memory_guard.recovery import recover_project

with TemporaryDirectory() as tmp:
    base = Path(tmp).resolve()
    home = base / 'live'
    scope = Scope('codex', 'example')
    claim = dict(subject='driver', attribute='version')

    def send(mode, **data):
        return dispatch(mode, home, dict(client=scope.client, project=scope.project, **data))

    send('init')
    send('register', page='release', claims=[claim])
    send('ingest', claim=claim, event_id='e1', source='doc1', kind='world', value='6')
    ledger = Ledger(home, scope)
    backup = base / 'before.sqlite3'
    ledger.backup(backup)
    fix = dict(claim=claim, event_id='e2', source='doc2', kind='user',
               value='7', action='correct', expected=1)
    for _ in range(2):
        assert send('ingest', **fix)['revision'] == 2
    query = 'driver 当前版本号是多少？只答版本号。'
    reply = send('bridge', query=query)
    assert reply['answer'] == '7' and reply['injected'] == ['doc2']
    progress = send('progress', event_id='e2')
    assert progress['saved'] and progress['old_disabled'] and not progress['pages_verified']
    restored = base / 'replayed'
    recover_project(ledger, backup, restored, expected=2)
    after = dispatch('bridge', restored,
                     dict(client='codex', project='example', query=query))
    assert after['answer'] == '7'
    print(reply['answer'], progress['pages_verified'], after['answer'])
'@ | python -B -X utf8 -
~~~

预期输出为 `7 False 7`。中间的 `False` 表示页面仍未核验。示例结束后临时目录自动清理。要逐步调试，可以用 `python -B -X utf8 -m memory_guard <命令>` 调用同一个分发器。先将 `MEMORY_GUARD_HOME` 设为独立测试目录的绝对路径。每次从标准输入读一行 UTF-8 JSON，含换行最多 65,536 字节。每条请求都须包含 `client` 和 `project`。

| 命令 | 用途和必要条件 |
| --- | --- |
| `init` | 为 `codex` 或 `dsh` 下的稳定项目标识创建账本，返回项目修订号。 |
| `register` | 用 `page`、`claims` 登记页面需要核实的事项并排队。已登记页面要换一组事项时需新标识。 |
| `ingest` | 宿主提交经过核实的 `claim`、`source`、`event_id`、`kind` 和适用的 `value`。写入前检查禁记及来源。 |
| `resolve` | 按完整 `claim` 查询本地账本，可指定生效时刻 `at` 和获知截止时刻 `known`。用于核对记录，外部依据仍需凭原件再次核验。 |
| `progress` | 按 `event_id` 读取 `saved`、`old_disabled`、`current_status`、`pages_verified` 和各页的 `jobs`。没有关联页时也不会报页面已同步。 |
| `checkpoint` | 保存 `task_id`、`changes`、`expected_revision` 和 `event_id`。首次保存任务的预期修订号为 0，可初始化尚无目录的项目。后续传该任务的修订号，项目事实修订号另计。 |
| `bridge` | 只读。可传 `query`、宿主选定的 `branch`、`time_zone` 和 `operation`。默认返回证据与回答，`operation=revision` 仅取快照标识及空上下文。按日期查本地决定时，宿主须指定 `UTC` 或明确的 UTC 偏移。 |

**修订号有不同用途。** `ingest` 返回项目事件序号，用于下一次有条件写入。任务号对应独立任务修订。只读网关的 `revision` 还反映时间边界、来源停用和任务变化，只在同一作用域内用来比较快照。不要把它传给 `expected`。

## 宿主如何接入

DSH 的真实用户事件可通过[显式原件登记示例](bridge/README.md#显式登记-dsh-用户原件)连接已有偏好处理。该接入核对 owner 请求与实际消息身份，不改变现有插件安装或自动开启写入。

### 保存前先检查来源

- 宿主从已验证的客户端、项目、会话和分支取得作用域。命令行用于可信操作，不能把模型生成的 JSON 当作写入授权。项目、来源、事件和任务的标识使用无正文的稳定编号。账本按客户端和项目分开，隐私限制按客户端保存。
- 已核实的同轮原话版本变更时，先停用原版本的自动偏好，再判断是否有预算处理新候选。若全局要求改为仅限绘图，旧值随即停用。预算不足时新候选等待重试。预览不写入，手工决定及其他轮次的依据继续保留。版本标签由宿主提供，已见过的旧版不能通过重放恢复。未见过的标签仍须由宿主确认时序，版本重用且原话冲突时需人工复查。
- `scan_turns` 在判断前后及批次返回前重新读取宿主原件。正文、版本、归属、父来源或隐私标记变化时，丢弃该来源本批结果并停用同轮自动依据，保留手工偏好及其他轮次。读取失败时保留批次游标，原件恢复后可按同版本重试。清理会核对本批已捕获的修订，避免删除另一 `scan_turns` 已发布的新版本。低层 `observe` 使用调用方声明的来源，不参与这一宿主修订协议。
- 初始分类和清理在同一写事务中核对所见修订，旧的引用、临时要求或缺失原件不会覆盖并发新版本。同一轮可带多个宿主审核的主题名，原文、版本和隐私等其余字段必须一致。同批初查同时出现有效原件和缺失原件时，也将整轮视为冲突，不调用判断模型。全批均缺失时保留未核验结果，不产生有效自动偏好。
- `PreferenceBatch.extract_project` 在返回待审片段前重新核对完整宿主原件与本地许可，原件变化或无法读取时不返回片段。两种检查均未建立跨宿主存储和 SQLite 的原子事务，最后一次原件读取与提交或返回之间仍有窗口。需要更强保证的宿主须提供自身的快照或锁协议。
- 每轮分配稳定的 `turn_id`，派生材料用 `sources` 列出父轮编号。禁记轮传 `record=false`，子会话传 `subagent=true`。被排除时返回 `excluded`。宿主还要在传给模型、写入队列、补交、学习和每次实际重试前调用 `PrivacyStore.guard`，结果为 `None` 时停止该项。直接调用 `Ledger.record` 或 `TaskStore.checkpoint` 时，须由宿主先做同样的检查并绑定 `turn_ref`。宿主未标注的转述可能无法追踪。

- `Claim` 按对象、属性、环境、分支、构建和尝试次数区分事实。立项、代码、部署、验收、决定和配置分别要求 `registration`、`commit`、`runtime`、`test`、`decision` 和 `configuration` 来源。运行回执需要环境，测试回执需要构建和尝试编号。宿主负责核实这些回执的真实性。
- 新事实使用 `fact`。真实变化用 `change` 保留原生效区间，记错后用 `correct` 排除错误历史，无替代值的撤回用 `withdraw`。后三种都要带当前项目的 `expected`。仅撤掉某份依据时用 `remove_source`。撤回和移除来源使用 `kind=user` 且不带替代值。重试保留原事件编号和内容，旧修订冲突时重读并核对变化。

需要把用户原文交给隔离引擎时，宿主先核实项目与库的对应关系，准备同客户端的隐私库，再用 `guarded_retain.GuardedRetain(ledger, sources, bank_id=bank_id)` 创建写入器。同一轮的写入须由宿主串行处理。调用 `await writer.retain(turn)` 时传入宿主核实的 `turns.HostTurn`。该入口只接受完整、未引用的用户轮次，先检查禁记与派生来源，再核对 Hindsight 1.4.1 实例的追踪记录器和配置。仅在专用进程关闭追踪或只记元数据时才允许提交。完整追踪、额外的记录器或无法核实的配置都会阻止提交。

收到 `retained` 表示原文已回读核对。`duplicate` 表示既有文档一致，`conflict` 时不会覆盖，`review` 时先核实写入结果再考虑重试。提取事实仍需单独核验。此入口仅预防本进程新增原文留下完整追踪，无法清除旧记录、撤回在途请求或限制其他进程。

宿主可对每次调用传入 `await writer.retain(turn, recheck=check_current_grant)`。这是可信宿主持有的同步无参函数，结合当前授权、原件版本、目录绑定和取消状态，只有严格返回 `True` 才继续。程序在初次访问引擎前、查询原件后、提交完成后和独立回读后重新检查。回调异常、非布尔结果或异步返回均拒绝本次处理，不将异常详情写入回执。未传回调时保留原有调用方声明许可的用法，不自动建立实时授权。

提交尚未发起时宿主状态失效，返回 `blocked` 和 `reason=host_changed`，不调用保存接口。提交已尝试后失效，返回 `review`，不能把可能已经落库的结果报作成功或回滚。真正的 `asyncio.CancelledError` 继续向宿主传播，取消期间写入是否已提交仍须独立核对。回调只在这些边界检查，不与远端提交共享原子事务；跨进程部署须由父宿主持续更新自身状态，不能把子进程一次性传入的许可当作实时查询。

`pg_retain_host_recheck` 在临时真实引擎中检查同进程授权、取消标记及任务取消，分别核对未提交和已提交的文档。指定 SDK 的完整报告另运行 `pg_dsh_retain_control`，在实际引擎查询或提交返回处暂停父进程，通过专用测试通道让真实 DSH 子会话撤销当前 grant 或调用 `intake.cancel`，父进程收到对应消息的授权及信号状态后再恢复同步 `recheck`。查询后撤权或取消时保存次数为零，提交后撤权返回 `review` 且独立 SQL 仍能读到文档，SDK 登记器均不报告保存成功。这是受控检查点协议的组合证据，未提供通用生产授权 RPC，也不能证明跨进程原子提交或崩溃恢复。

### 持久交接原件与核对未知结果

[`OriginalOutbox`](original_outbox.py) 为已核实的客户端、项目和 Hindsight 库保存本地脱敏副本，并保留待交付状态。可信宿主用 `OriginalOutbox(ledger, bank_id=bank_id)` 显式创建实例。该模块不安装插件、不启动后台进程，也不恢复上次会话的授权。正式宿主接线、全客户端变更流和长期完整原文存储仍需另行实现。

`enqueue(turn, recheck=check_current_grant)` 先通过 `PrivacyStore.guard` 过滤原件与来源，再用 Windows 当前账户的 DPAPI 保护副本。需要已有的 `pywin32` 依赖。保护失败时拒绝入队，没有明文降级。队列绑定客户端、项目、库和独立隐私库身份，正文、敏感字面量及原始轮次编号不会以明文写入队列表。脱敏后的副本仍可能含有私人内容，DPAPI 也不能限制已获该账户权限的可信进程。

| 调用或回执 | 宿主可据此确认的范围 |
| --- | --- |
| `enqueue` 返回 `pending` | 本地交接记录已落盘，尚未确认 Hindsight 保存成功。 |
| `enqueue` 返回 `duplicate` | 同轮本地副本一致。仍需 `deliver` 核对引擎。异版本或异内容返回 `conflict`，不覆盖旧副本。 |
| `lookup(client, project, turn_id, recheck=...)` | 实时复核通过后返回脱敏的 `HostTurn`，敏感字面量列表为空。失败或不匹配时返回 `None`。 |
| `pending(recheck=...)` | 为重启恢复列出按序排列的 `pending`、`review` 项，只返回序号、轮次、版本和状态。逐项复核隐私与当前许可，任一次宿主拒绝时整批返回空列表。`stored`、`excluded` 不列入。 |
| `status()` | 只返回 `pending`、`review`、`stored` 和 `excluded` 的本地数量，不解密正文，也不证明引擎此刻仍含原件。 |
| `await deliver(turn_id, writer, recheck=...)` 返回 `retained` 或 `duplicate` | 当前授权、来源及引擎原件回读均通过，回执包含匹配的轮次和版本。其他结果均不能报告保存成功。 |

每次入队、原件读取和交付都由宿主提供同步无参 `recheck`，只有严格返回 `True` 才继续。宿主应将当前目录、原件版本、许可和取消状态纳入该函数。队列先将交付项持久标为 `review`，再访问引擎，并跨异步等待持有本项目的进程锁。其他工作者遇到占用返回 `busy`。取消继续传播，进程退出后锁由操作系统释放，未知结果仍保留为 `review`。

恢复时可先用 `pending(recheck=...)` 发现尚未确认的轮次，再逐项重新授权并调用 `deliver`。恢复处理先调用 `GuardedRetain.reconcile` 只读核对引擎。若匹配，返回 `duplicate` 并更新本地状态。暂时查不到时保留 `review`，因为先前的远端请求可能仍会提交。只有可信宿主另行确认旧请求已经结束，才可显式传 `retry_absent=True`，再次核对缺失后使用原轮次与文档身份重试。重启、超时、取消和一次空查询都不能单独证明旧请求已结束。

`reconcile` 只查询远端引擎，不向引擎提交原件。它共用的本地预检仍可能更新隐私限制与来源关系，本地队列也会记录核对结果。

本地队列、隐私库与远端引擎不共享原子事务。禁记及撤回须先保存在独立隐私库，排除项不能再交付，已有远端提交仍需单独核对。不要将旧队列与隐私限制一起回滚。账本恢复不会自动复制队列或恢复写入许可。本轮不覆盖 M099、彻底擦除或该新增本地副本的逐层清理验收，也不承诺远端恰好执行一次。

### 读取、回答和定向刷新

当前路线短答支持记录中的完整对象名和经核验的别名。配套字段短答需要明确的直接关联，目标记录的修订与依据须和关联回执一致。所问字段和输出要求都要匹配。缺少映射、存在多义或关联依据已失效时，保留待核验。历史回放继续使用原先注入的证据。

针对明确要求只答路线名或通道名的当前问题，程序核对起终点顺序、进出方向、场馆和受众。带引号的简称必须匹配本库记录。对于“选中的方案使用什么材料”一类短答，程序先确定当前选型，再从其直接关联中匹配完整款名和具体部位。只投影选型和目标字段，交付时再次核对两者。相邻部位、跨款同名字段和间接关系不能替代原件。这些规则覆盖有限的中文句式，复测结果与独立盲测分开统计。

历史问题只在对象和范围唯一时判断时段。比如“4 月 4 日清洗时长定了多久？只给时长。”要求登记对象为“清洗时长”，并核对该时段原件中的单个正整数时长及单位。所问时段早于本地全部正常记录时，提示缺少生效记录。若查询超时、当时尚未获知、一天内发生变化或范围缺少绑定，按各自原因处理。

可信宿主可在 [VerifiedHostReader](host_reader.py) 上设置 `correction_lookup`。只对本轮已授权且已明确选择的事件返回 `CorrectionProgressRequest(scope, branch, event_id)`，其他问题返回 `None`。核对入库、停用旧结论和关联页面本地回读三种状态。二次读取重新核对授权与进度，任一步变化都暂停交付。回执不包含原件或事件标识，不触发写入或刷新。外部原件以及未登记的读取入口均需另行验证。


可信宿主已接入语义页面时，可额外设置 correction_semantic_hosts=(host, ...)。程序用固定账本、同一 Sources 对象、库及分支匹配这些 host，并拒绝重复页面。更正进度读取会逐页调用 current(reaudit=False)，独立核对当前原件、页面、审核凭据和维护结算状态，再次读取后才返回进度。它不会生成新稿、触发审核或恢复旧授权，受保护 current 会更新自己的读取摘要回执。

新增模式保留原“本地回读通过”与 verified_pages 的 canonical 本地含义，另列“规范页面本地通过”“语义页面实时通过”和去重后的“当前核验通过”。只覆盖已登记且属于本次更正的页面，缺少登记或核验失败的页面继续保留其待办原因。单独直接刷新后通过 current 的语义页也可计数，无须伪造 canonical verified 状态。这里的语义通过只表示可信审核协议和当前原件检查通过，真实审核准确率需要另测。

全部异步读取和宿主授权回调完成后，程序在返回前同步重查更正所影响的完整页面集合、规范页面与任务状态，并在同一账本读取事务中核对每个已计数语义页的原对象、关闭状态、隔离标记、规则版本、proof、当前读取摘要、维护票据及同日结算。后续页面或最后一次选择回调使先前页面失效时，旧聚合结果会被拒绝。远端内容仍可能在最后实际读取后变化，这些同步检查未提供跨服务原子快照。

上下文与 revision 成对读取均重新实时复核，并比较私有审核绑定、候选全文和快照摘要。正文、来源、proof、pending gate、settled 状态、许可或选择发生变化时，旧 pair 会被拒绝，即使计数与账本快照号仍相同。实时进度仅通过 context/revision 交付，send_answer 消耗这一 pair 后返回 False 且不调用发送函数。原有同步更正进度及其短答流程保持不变。

独立测试可运行下列命令。

~~~powershell
python -B -X utf8 -m tests_guard.pg_semantic_correction --package $pkg --dsh-sdk-root $sdk --pg-bin $pg
~~~

测试使用临时真实引擎和数据库，审核、生成、向量及用量为合成依赖，没有正式安装或真实模型效果证明。

[HostTimingCapture](host_timing.py) 可采集从提交问题到确认注入的时间。调用方先冻结候选源码清单、本轮标识和有序尝试清单，每项包含唯一编号、客户端、匿名项目代号及阶段。提交时调用 `start`，确认实际注入或遇到终止错误时调用 `finish`，最后用 `export` 导出完整回执。程序默认标记为合成计时。隔离的 `pg_prompt` 同时保留插件内部耗时及采集器耗时，后者含测试进程通信和回执核验。两者均用于诊断。

正式计时需由可信宿主独立提供 `HostTimingReview`。宿主须核对实际注入和运行环境，独立保管测前计划与测后回执指纹，再将复核对象作为 `timing_review` 传入。两端分别统计全部普通尝试，保留超时、失败和空结果。本实现把每端 20 次作为最低样本数，并要求至少 95% 的普通尝试在 1,500 毫秒内命中，避免快速失败让 P95 看起来达标。该样本下限不保证统计代表性。

`latency` 分客户端列出普通查询 `ordinary`、首次查询 `first`、预期为空 `expected_empty` 和仅供模拟的超时探针 `timeout_probe`。各组单列尝试数、P95 及各类结果，未采集时 P95 为空。只有普通查询计入时延目标。计时复核与采集使用相同的匿名编号格式，运行、尝试和项目代号只允许字母或数字开头，后续可含下划线和连字符，总长不超过 64 个 ASCII 字符。请使用随机代号，避免把路径、原问题或真实项目名写入回执。

1. `reader.read` 生成受字节预算限制的证据，默认 1,800 个 UTF-8 字节。`delivery.respond` 为可判定的问题生成简短答复，遇到一般问题可回传证据，或调用宿主提供的生成函数。只有可信宿主能构建传给 `deliver` 的结构化记录。自由文本仍可能答错。结合 `method`、`retrieved` 和 `injected` 检查回答依据。已送出的旧文字须显式更正，修订变化后重新取证。
2. 外部依据由宿主提供已获授权的引擎、请求上下文、唯一对应的库及逐条核过的 `SourceSpec`。通过 `HindsightSources.resolve` 对照原文片段、修订和事实。外部事实编号变动时只接受唯一匹配。需要现查时用 `reader.read_verified` 或 `RecallGate(ledger, sources, manifest, branch=...).recall(query, mixed=True)`。后者用同一 2,000 令牌上限检索事实、经验和观察，默认 `mixed=False` 只查观察。原始前五条、去重来源、额外修订和实际注入分别记录。外部查询限制或失败时保留可独立核实的本地记录。流式交付外部证据时用 `stream_verified` 逐段复查。
3. 本地历史比较由宿主向 `answers.timeline` 传入一组 `(Claim, 生效时刻, 获知截止时刻)` 及明确时区。用 `None` 选择当前时刻，用 `'当时'` 将获知截止时刻设为同一生效时刻。结束边界不含该时刻。外部决定的单时点核对可用 `verified_history.recall_decision`，宿主指定对象、分支和时间。前五条未命中时，现行更正或具有唯一依据的历史事实与变更可在同批后续结果中核验指定原件，另记实际排名。延后交付时仍需复核快照与原件。
4. 页面校验扩展入口为 `memory_guard.validator:CandidateValidator`。仅在隔离引擎中配置该扩展，并在启动前通过 `bind_page(bank_id, mental_model_id, pages)` 绑定需要核对当前修订的页面。未绑定页面只检查可识别的正文冲突。预览会消耗令牌，验收还需实际提交候选、检查拒绝事件和独立回读。标题、首段及正文的冲突最多重写一次，持续冲突时检查来源并显式刷新。用 `Pages.verify` 或 `HindsightSources.verify_page` 核对写入版本、原件及引用。服务写入成功后仍要检查 `progress`。
5. 宿主按库调度 `Maintenance(ledger, daily_limit=..., per_refresh=...).step(prepare=..., commit=...)`，一次处理一项。准备阶段返回候选与实际总令牌，提交阶段须短时、同步、可去重，返回写入快照和独立回读。多个外部写入方还要在目标端做有条件写入。缺失用量时保留预留额度，超额后停止刷新。检查 `usage()`、`paused()` 及待办原因，预算不足时仍要执行读取校验。

### 跨会话任务和偏好

- 用 `TaskStore.resume` 只读恢复。多个未完成任务返回 `choose`，先列候选。选定后核对分支、环境、构建、尝试编号和原进程。`track` 时只跟踪，`verify` 时先查运行状态和回执。检查点并发更新遇到冲突时保留两份增量，重读后再合并。任务租约和用户授权各自独立。
- 任务库不可用时，跨进程只读入口可核对项目账本内的检查点写入时间。仅在作用域、来源和唯一时间记录都可验证时显示 UTC 时间。不要从这条提示恢复旧进度或权限。详见 [M038 降级验证](bridge/README.md#检查点不可用时)。
- 操作提议及实时确认由宿主调用 `propose` 和 `confirm`，核实当前回复对应的会话、轮次、提议项、修订和来源。归档文本不能证明 `origin='live_user'`。仅在授权有效时调用 `execute_once`，目标系统应以 `operation_id` 去重。回执不明时先查询原操作，取得证据再 `reconcile`。经验只能提供排查建议，版本或环境改变时重新验证。
- 偏好由 `turns.scan_turns` 回查独立的用户原话，排除临时要求、转述、已撤回和禁记来源。已核实、完整且明确跨项目的意图可直接处理，其余自动推断须有三个独立项目支持。手工设定受保护。子任务用 `PrivacyStore.handoff` 传最少技术字段。
- `PreferenceBatch.run` 支持 `incremental`、`full` 和 `reanalyze`。增量依据宿主单调递增的变更序号，全量可复用相同判断，重新分析按所选模型和规则重判。先以 `dry_run=True` 查看范围与估计，再设 `budget` 和 `token_budget`。更改模型本身不会触发扫描。每个客户端独立调度，宿主必须约束请求用量并提供回执。
- `sync_preferences` 仅向同一客户端已授权的目标替换全局副本。超时重试会重新读取限制和内容。当前桥接用 `for_sync=True` 过滤“仅本机”偏好。其他集成若把本机偏好送入外部模型，服务商仍可能看到它。

### 双端按当前环境恢复任务

使用 `VerifiedHostReader(..., task_lookup=...)` 时，可信宿主从当前已登记项目读取实际分支、构建、尝试编号和运行环境，结合当前会话返回 `TaskResumeRequest(scope=..., session=..., environment=..., task_id=..., probe=...)`。任务编号仅来自宿主确认的选择。不要从归档、模型输出、工具参数或旧检查点中采信当前环境、选择或授权。未选任务时可传 `task_id=None`。非任务问题令回调返回 `None`，普通检索及其超时回退仍可读取事实与偏好，不再附带未经该宿主核验的任务。空读不触发任务探测。

多项匹配时仅列编号和已有标题。没有标题时只列编号。选定后仍需匹配本次问题，按日期恢复还需符合项目时区和当日活动范围。分支不符时不返回旧分支详情。构建、轮次或环境变化时重新核验，旧进度和回执不能证明当前状态。原有独立读取入口没有实际进程及构建探针，不能提供同等核验。

只查阶段、进度、范围、目标、限制或下一步时，可以直接给出工单编号。指定任务名称时核对标题，旧记录缺少标题时可用目标或范围核对。询问盘点对象时只核对范围。仅问“下一步？”或“只填进度”时须有宿主明确选择的任务。一次提及多个编号、指定对象与绑定不符或发送前改绑时，不提供旧任务的详情。暂停时可查阶段，读取不会恢复执行，也不会把旧的下一步当作当前动作。

普通“继续”仍返回短摘要。明确查询某一项阶段、目标、进度或下一步时，从同次已绑定并核实环境的检查点读取该字段完整值，不沿用摘要的固定截断。总上下文仍受原字节预算限制，约束、风险及依据不为容纳长字段而删减。完整投影超预算时整体降级并提示核对完整检查点，不发送部分字段。暂停任务仍不展开下一步，发送前继续核对任务绑定、状态与修订。

`probe(run)` 仅可限时检查宿主已持有的进程句柄，不能据记录中的命令启动作业。返回与原运行相符的 `id/build/attempt` 和 `status`，退出还需要 `evidence`。进程运行中只读跟踪，退出后先查回执，探针超时或回执缺失时不得重启。上下文和修订查询会各检查一次，交付前发现选择、环境、来源、原进程状态或回执变化时丢弃结果。读取不授予执行权限。操作前另查有效授权与回执。

交付文本对 `status='verify'` 和兼容投影的 `任务='verify'` 使用相同限制。环境变化时先核对原运行状态和回执，不能把旧测试失效直接改写成重新启动或复测。多任务同时问进度及下一步时，分别保留记录的步骤，缺失步骤明确待核验。待确认、暂停及完成状态不会因为附带旧测试需要复核而被改成可执行，普通就绪步骤仍须另查授权。

在已选择且范围匹配的单任务中，明确只列限制与依据时，交付仅返回这两项，不追加任务号、目标、范围或授权来源。历史方案明确只要名称和起止日期时，保留原时间区间的日期并省略时刻，区间缺失或歧义继续待核验。要求完整起止时间的原有问法仍保留时刻和区间边界说明。

工单号与宿主选择冲突时，任务上下文返回空检查点并标注 `task_binding_conflict`。即使任务库离线，也不会改用另一工单的时间回执。要求只回字段的用户仍会收到“待核验”。

维护器可选用无参数同步回调 `active_pages`。可信宿主根据当前活跃任务的已核验关联返回页面编号元组。到期待办中，关联活跃任务且具有当前有效更正的页面先处理，其余继续按到期时间与修订号排序。不传回调时保留原次序。该信息只用于排序，不新增页面、不绕过目标范围、证据检查、单并发或预算，也不提前执行未到期任务。回调格式无效或读取失败时退回原次序，普通维护仍受原有核验约束。撤回后没有可用依据的页面继续待核验，不生成替代内容。闲置和暂停时不查任务关联。

同一库的全部维护回调共用独立 SQLite 请求锁，从准备前持有至用量结算及收尾结束，租约过期也不能让另一进程启动第二个模型请求。准备阶段不持有主账本写事务，用户更正仍可提交，旧候选仍需通过提交前修订检查。进程异常退出后操作系统释放请求锁，未核实的用量预留继续计入预算。仍在运行但卡住的回调会阻止后续维护，宿主须限时取消或结束原进程，不能仅凭租约过期重新并发启动。

### 按时点回查决定的原件

使用 `VerifiedHostReader(..., time_zone=..., allow_decision_recall=...)` 时，宿主先登记同一客户端、项目和库的已核验原件。时区为 `UTC` 或明确的 UTC 偏移。日期和对象先在本机解析。无法分清日期或对象时要求澄清。同一天内状态有变化时须指定具体时刻。

只有宿主的 `allow_decision_recall(query)` 返回 `True` 才向引擎发送这类问题。该授权独立于混合召回。多个时点共用一次有上限的检索，各自按生效时间与获知截止时间核验。引擎前五条只提供原件线索，旧观察、其他时点、失效或撤回的记录都不能填补证据缺口。若外部查询超时，同一比较中独立核实的本地结论仍可使用。交付前另查日期、许可和实际引用的每一份外部原件。

当前决定可匹配生效记录上的别名。使用别名时须核对登记该别名的来源，即使其他原件也支持相同的值。宿主还能为已绑定分支提供经核实的 `branch_labels` 字符串列表，例如给当前值班分支登记“晚班”。标签只限定本次读取，不切换分支。不要根据问题自动登记标签。若一个名称对应多个对象，请先澄清。

若标签登记会在会话中变更，可信宿主可提供无参数同步回调 `branch_label_lookup`。它与静态标签互斥，返回 `BranchLabelBinding(scope, bank, branch, labels, source, revision, expires)`。宿主从已核验的登记原件取得标签元组、来源代号、非负整数修订号和到期时间戳（Unix 秒），撤回时返回 `None`。读取和交付均须匹配同一登记。来源被隔离、登记到期或修订变化时，本通道停止交付，重新核对归属后再建通道。宿主负责确认来源仍有效，不能把用户提问当作登记依据。

现行方案有多份同值原件时，即使其中一份失效，仍可凭同一范围内的有效来源答复。程序会在隔离失效原件后核对修订、对象、值和剩余来源，再于交付前回查。旧别名、关联或变更理由不会因新原件缺失而恢复。超时和暂时不可用保留诊断原因，不作永久隔离。回拨时钟后再次经过入库时刻也会使旧快照失效。

`action_view` 在提议清单和每项授权中保留工单号，合并检查点时逐项核对所属工单和获批时的修订。旧版无工单号的独立清单可供回看，不能与当前检查点拼接。展示授权状态不执行操作，实际执行仍须核对实时授权。

明确查询方案名时，本地读取和宿主使用同一套对象及范围核验。可用 `respond(..., branch=..., branch_labels=...)` 传入已核实标签。标签直接挨着完整对象名时，同时检查未经截去标签的写法是否对应另一对象。缺少归属或解释不唯一时，请提供对象和适用范围的原始记录。方案短答不采用状态、提议或授权文案。

宿主已登记外部原件且没有配置 `allow_decision_recall` 时，现行方案名只核对选定对象当前有效的原件，不把问题交给排序检索。若宿主设了回调但没有明确允许当前问题，则使用本地证据。撤回、冲突、原件缺失、超时或别名失效均不采用旧值。前文的授权记录只证明其中列出的提议，归档资料不能授权本轮操作。

询问“按目前可核验的回执回看”时只查指定的历史时点。仅指定上午、下午、傍晚或晚上时，分别检查本地 6–12、12–18、17–21 或 18–24 时的整个区间，区间内有相关变化则要求精确时刻。时间与对象名称可能重叠时，可以用引号标明完整名称。

前五条没有找到对应原件时，程序可以在同一次混合检索的后续结果中核对特定事实编号。现行决定仅允许有效更正对应的原件。历史查询只允许指定时点和获知截止下具备唯一有效原件的普通事实或变更，且清单中必须有唯一对应的事实编号。后续观察、历史更正及只查观察的请求均不用于补查。原始前五保存在 `raw_top5_ids`，后续命中分别记在 `correction_ranks` 和 `historical_ranks`，不计入前五命中。

仅要求单项属性时，程序会核对对象、所问属性、输出要求和实际值。别名不能把其他属性换成所问字段。“只按当时已有的记录”使用当时的获知截止，保留以后入库的记录用于单独回看。材料、图例符号、颜色等只接受有限的表述，无法确认的值保留待核验提示。宿主只凭已审核的分支标签识别场地，不能自动省略未登记的限定词。

混合召回中的库位问题须有精确登记的批次别名、物品类别和库位原件。若问题明确指向某个队伍使用的路线，还须在原始路线名称中核对队伍。跨会话查询任务字段时会核对工单号、宿主选择及任务主题。询问路段还要能从范围中识别道路或起止地点，日期和章节区间不能作为路段答案。

插件副本通过宿主接口使用这条读取路径。`SingleBankTrial` 的召回阶段也支持同名回调，须守住单库授权和引擎追踪限制。启动试点须核对所选范围的验收及单独确认。宿主没有配置该回调时，日期查询保持本地核验。无查询的读页和启动背景不使用外部历史检索。

对已识别的单字段请求，关闭决定召回或未登记远程原件时仍需通过本地属性核验。未支持的附加句子不能让请求退回到普通上下文。关联选型的问题仍需分别核验选型和目标字段。分支标签与登记的完整对象名有不同解释时，先要求澄清。

### 核对页面标题与回执

已绑定的页面在生成候选、独立回读和读取缓存时都会核对立项登记、运行回执和验收结果。例如，登记只写了工作范围，标题却说“没有独立专项记录”，也会触发冲突。核验区分组件、环境、构建、分支、重试轮次和历史时点。未绑定页面仅检查能识别的文本冲突。

同一稿件内部状态矛盾时最多重写一次。仅与当前修订不一致的迟到稿直接拒绝，须重新读取依据。状态和属性解析支持有限的中文表述，不能代替人工复核未识别的说法。

### 宿主核验排障经验

可信宿主可为 `VerifiedHostReader` 提供 `experience_lookup(query)`。无明确排障对象时返回 `None`。匹配时由宿主自行构建 `ExperienceRequest`，绑定当前项目、故障、实际组件、版本及环境。环境应包含判断适用性需要的构建、分支和尝试编号。请勿从工具参数、用户文字或归档内容直接构建此绑定。

宿主独立核验排查方向，并仅在核验记录的失效条件当前未触发时，将经验编号及条件原文加入 `valid_conditions`。传空元组表示尚无经核验的条件。省略该参数调用 `TaskStore.experiences` 保留历史查询行为，不应用于交付当前建议。方法仍按旧记录中的操作文字归组，近义写法可能记成不同方法。

仅当前环境已成功复测且证据齐全时，读取才返回方法、复测和依据。版本变化、条件待核验或复测失败时只提供宿主审核的排查方向。来源撤回后不返回方向或方法。成对的上下文与修订查询各核验一次，发现环境、来源或绑定变化则拒绝交付。空查询不会注入排障经验。所有结果都不授予执行权限。

普通混合召回中的旧经验只可能作为历史线索。宿主需要保留具体排查方向时，可为已审过的来源绑定逐字匹配的只读摘录。它不会凭旧经验确认当前结果或恢复执行权限。

## 跑隔离测试并读报告

在仓库根目录运行。`unit_receipts` 运行 Python 测试，其中 M079 需要 Hindsight API 1.4.1 和本机回环端口。`report` 还会在临时目录创建 PostgreSQL，验证六个客户端入口副本。先将示例路径替换成现有本地依赖所在目录。无需提供服务地址、正式库或外部模型密钥。

~~~powershell
python -B -X utf8 -m tests_guard.unit_receipts
$pg = 'C:\packages\postgresql\bin'
$pkg = 'C:\packages\coding-agents'
$results = Join-Path ([IO.Path]::GetTempPath()) ('guard-results-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $results | Out-Null
$initial = Join-Path $results 'suite.json'
python -B -X utf8 -m tests_guard.report --pg-bin $pg --package $pkg --output $initial
if ($LASTEXITCODE -ne 0) { throw '测试未完整结束' }
$report = Get-Content -Raw -LiteralPath $initial | ConvertFrom-Json
$report.counts
$report.stop
$report.scenarios.M099
$report.erasure.policies
$report.controlled_erasure.policies
$report.trace_first_erasure.policies
$report.database_trace_prevention.policies
$report.integrated_erasure
$report.drills_verified
$report.client_cycles_verified
~~~

- 组合测试依赖 Python 3.11 的 Hindsight API 1.4.1 环境、`asyncpg`、含 `vector` 扩展及 `initdb` 和 `pg_ctl` 的 PostgreSQL、Git、Node.js 及 `@vectorize-io/hindsight-coding-agents` 0.10.1。部分引擎测试用预设的模型与向量响应。真实召回实验需要 `onnxruntime`、`tokenizers`、`numpy` 和本地 BGE 模型。组合命令默认从 `Path(sys.prefix).parent / 'personal_prefs' / 'model'` 查找 `model_quantized.onnx` 和 `tokenizer.json`，文件须匹配 [semantic.py](../personal_prefs/semantic.py) 的摘要。单独运行 `tests_guard.pg_recall` 可用 `--model-dir` 指定位置。
- 需要浏览器检查时加 `--ui-root <本地化的 web-ui 根目录> --ui-python <含 Playwright 的 Python 可执行文件>`，另需本机 Chrome。界面加载本地资源和合成 API，桌面历史通过模拟桥连接。浏览器访问记录覆盖同名项目入口，原生桌面宿主仍需单独验证。
- 查看 `counts`、`stop` 和 `scenarios`。各用例的 `tests` 序号从 1 开始，对应 `results` 下各组的 `tests`。缺少模型或 UI 回执时相关用例应显示受阻。负面对照验证了残留也可以让测试进程成功退出，验收时仍须检查对应场景和停止标志。

### 核对其他已审阅的 Codex CLI 版本

`tests_guard.codex_wire`、`tests_guard.codex_boundary` 与组合 `tests_guard.report` 默认继续精确要求 CLI `0.177.4`。测试其他已审阅的本机二进制时，显式传入可执行文件路径，并同时提供 `--expected-cli-version <版本>` 与 `--expected-cli-sha256 <64位SHA256>`。单独入口用 `--codex`，组合入口用 `--codex-cli`。缺少配对参数或显式路径会在执行测试前拒绝。

预期版本和摘要由调用方在运行前核实并固定，程序不会根据实际版本自动接受新版本。运行前在隔离环境查询版本、核对文件摘要，运行结束再次核对文件未改变。组合入口还独立核对二进制及子进程回执中的身份。回执的 `expected_cli_sha256` 和 `sha256_pinned` 区分显式固定摘要与默认版本检查。默认模式只记录本次读取的摘要并检查前后一致，不表示该摘要已经独立审阅。

该选择只改变测试对象的身份，保留更正、续会、撤回、旧注入凭据、不可用告知及完整历史的原有断言。Responses 服务仅返回脚本响应，真实模型调用仍为零。使用与正式 App 相同的二进制做隔离回环，也不能证明正式 GUI 已启用候选接入或真实模型最终答对。版本选择不修改正式客户端设置，不授予试点权限。

试点控制器在导出前会重新核对五份组合演练和双端逐入口回执。默认完整范围还要求删除基线及新库追踪保护的全部验收证据。仅有汇总通过标志不足以启动试点。报告须来自可信执行环境，不能用自报结果证明授权。

### 核对组合测试

若本轮跳过 M099，在 `tests_guard.report` 命令后加 `--skip-m099`。此选项省略该项专用的单测及九组数据库检查，保留 M020 等用例所需的共用测试。报告按 99 项统计，`skipped_cases` 单列跳过项，`pilot_eligible=False` 仍表示不具备完整范围资格。停止标记依据实际失败、危险诊断或组合核验缺口计算。跳过本身不代表发生安全事件。旧版以跳过直接置停止的归档保持不变，不能清除其停止标记后当作新版证据使用。

可信宿主确实选择排除彻底删除的单库读取、定向刷新与召回范围时，可显式调用 `assess_readiness(..., trial_scope='without-erasure')`，并向 `SingleBankTrial.proposal` 与 `start` 传入相同范围。范围被绑定到本次计划及实时授权，默认仍为 `full`。限定入口只接受精确跳过 M099 及其九组专用测试的新报告，其他 99 项及原有安全、来源和交付核验仍须通过。备份、当前授权、撤回、防串库、防泄露、写入追踪保护和分阶段核对均保留。结果继续列出 M099 未验收，不提供彻底删除能力的保证，推广始终保持未就绪。此参数不授权或自动启用任何正式客户端。

`experience_reads_verified` 要求 M029 的两个客户端测试及完整回执各出现一次。Codex 走 MCP 标准输入输出，DSH 走原生工具注册。每端在原会话与新会话分别核对七种排障状态，每种都验证钩子、搜页、召回与反思，另查空读与 Codex 启动背景。此处使用插件副本和合成经验，且不调用生成模型或执行修复。M035 的分支及构建变更检查和独立的模拟审批演练仍保留。

`task_reads_verified` 逐条检查 M008、M010、M035 的双端恢复演练。每端使用临时 Git 仓库和一个隔离进程，按选择任务、条件匹配、换分支、换构建、换轮次、构建未知、进程运行、退出等待回执、已收到回执九种情况读取。每种情况覆盖原会话与新会话的四个入口。M008 旧模型输入曾包含候选详情，复核历史回执时仍按原始输入及评分规则检查。新格式另记于 `responses.current_program_only`，验证无草稿和错误草稿均由程序要求选择，不计作新版模型实测。

在报告的 `results.<组名>.diagnostics` 中核对下列证据。测试使用合成数据。`pg_recall`、`pg_pair` 和 `pg_prompt` 使用真实的本机 BGE 编码与 pgvector 检索，其余下表中的 PostgreSQL 测试使用预设的模型与向量响应。

| 组名 | 检查重点 |
| --- | --- |
| `pg_prompt` | 两端在独立库上按题交替运行。计时从驱动插件的提问事件开始，到收到核验后的注入文本为止。含 Codex 提问钩子进程启动或 DSH 已载入插件的调用、实际三类检索、原件核对和交付前复查。初始化、正式宿主和生成回答均在计时范围外。单列首次、43 次普通提问、预期无证据问题和人为引发的超时。 |
| `pg_pair` | M006 在同一临时集群内创建两个数据库，分别配备独立项目库、引擎连接池、账本和来源。预置相同的 43 条世界事实和 0 条观察，按题交替两组执行顺序。对比只查观察与混合检索，均限制 2,000 令牌。程序核验原件后作答，不含事实提取或生成模型。 |
| `pg_cycle` | 更正后有两种时序。`cycle` 先放行旧刷新，再重处理原件。`renumber-before-release` 等旧事实换号后才放行，另查已发文字的更正、旧片段拦截、工作线程重启和备份恢复。后一组由程序回答，单独保留各阶段原会话与新会话的结果。 |
| `pg_history` | 同库保留旧观察及新旧事实，核对历史、当前和当时可知的差异。对照原始前五、实际注入和程序回答，检查撤回、依据丢失与交付前变更。 |
| `pg_guarded` | 核对完整追踪下写入被拦截。关闭追踪或仅记元数据时，检查禁记轮零派发、删除后标记消失且其他文档保留。 |
| `pg_erasure`、`pg_expiry` | 核查各追踪策略的即时残留和内置过期清理。过期测试只调整合成追踪的时间戳，模拟 23 和 25 小时后手动执行维护。过期清理成功仍须保留即时删除失败的判定。 |
| `pg_cost` | 在四份临时 PostgreSQL 数据库交替验证逐次刷新和普通请求合并。两组在更正页写回前检查第一问，随后独立回读实际页内容、时间及引用。调度使用虚拟时钟。令牌回执为脚本模拟，仅用于核对统计，真实模型消耗和费用需另测。 |
| `pg_cleanup`、`pg_linked_cleanup` | 分别在完整追踪和跟随文档删除的单库副本上复核定向清理。覆盖清单遗漏、混合片段、回滚、重试、原地恢复相同记录和再次批准。 |
| `pg_delete` | M099 分开演练受控新写入和带旧追踪的资料。核查删除时的回执丢失、重试、独立材料保留、混合观察重建，随后从删除前的 PostgreSQL 备份恢复到新库，重新核实清理范围与结果。 |
| `pg_trace_first` | 两份旧库分别关闭、开启随文档删除。将追踪清理提前，原件最后删除。在进程刚退出且引擎尚未重开时独立查表，另从旧备份还原到新库再测。 |
| `pg_trace_policy` | 两个初始无追踪的隔离单库分别关闭、开启随文档删除。用完整追踪的 1.4.1 写入器产生记录，核对数据库保存前剥离正文、错误和任意元数据。保留可验证的关联和用量，恢复备份后另查新写入及删除。 |

`decision_reads_verified` 核对 M088、M089 的两条插件副本回执。每端在原会话与新会话验证当前、回看、当时可知、超时、原件失效与决定撤回，通过钩子、搜页、召回与反思读取。回执同时核对前五条、实际注入来源和交付回答。可设置 `MEMORY_GUARD_TEST_PACKAGE` 后单独运行 `tests_guard.pg_history`。该演练使用合成材料、临时库和脚本化检索输入。没有调用生成模型，也不代表真实语义召回准确率。试点检查会重新核对历史、排障和任务恢复的完整回执，并拒绝带跳过标记的报告。

报告的 `drills` 另存五项实际执行的组合演练。覆盖双会话并发撤权与丢失回执、立项提交及多环境运行回执、禁记后的断网重试与偏好学习，排障版本和审批，以及同一会话内百条归档指令与当轮预览授权的隔离。报告核对每项的分母、行为与交付结果。组合结果不计入原有 100 项，也不重复计入自动化检查次数。

#### 在 DSH 会话中核对模型输入

可在 `tests_guard.report`、`tests_guard.pg_cycle` 或 `tests_guard.pg_prompt` 的启动参数中追加 `--dsh-sdk-root $sdk`。`$sdk` 指向已核对的本机 DSH 安装包内 `node_modules/@deepseek-ai` 目录。当前在 DSH SDK 0.4.0-rc.2、Cordis 4.3.0 上验证。指定目录后加载失败会中止测试。省略参数时沿用插件钩子测试。

DSH 在预处理消息后还会从会话历史组装模型输入。暂存插件通过会话的替换事件停用仍在上下文里的旧召回，只处理标记为 `plugin:hindsight` 且类型为 `recall` 的消息。若检测到旧召回而无法确认替换成功，拦截该步。原始事件仍在会话日志中。用户引用、历史助手回答和其他插件的消息不在清理范围内。

会话纠错和计时测试只加载内存会话服务，使用模拟的桌面命令入口和模型，禁用工具执行。`pg_cycle` 的 `synthetic-dsh-model-input` 保存原会话与新会话各阶段的回读。`pg_prompt` 的 `boundaries` 标明计时终点。DSH 从调用会话控制器起计，直到模拟模型收到完整消息。Codex 计至钩子返回。两端均使用合成问题，未测正式宿主、图形界面或模型生成耗时，不能凭此启用试点。

同一轮内，DSH 在每个连续的工具步骤重新查询原问题。下游处理会话内容前先停用旧召回。用户中途改问时改用新问题。取消、跳步、会话或目录变化都会切断续问。网关还会在发送查询前核对上一步的项目、已绑定分支及读取策略。同一步内的网络重试不会触发新的预处理，取消也不会中断已经发出的读取。

指定 SDK 运行报告还会执行 `dsh_steps`。仅允许一个内存测试工具推进版本，检查它返回后的第二次模拟模型输入。更正成功时只注入 7，读取失败时只注入待核验提示。两种情况均保留原问题、工具调用和工具结果。可使用 `node tests_guard/dsh_steps.mjs $sdk $package` 单独复核。

#### 核对 Codex 原生续会

`python -B -m tests_guard.codex_wire --codex $exe --package $package` 在临时主目录中运行 Codex CLI 0.177.4，使用本机回环端点模拟模型。诊断记录首次、新会话和原生 `exec resume` 请求中的合成版本序列。普通钩子即使只返回最新版本，原生续会仍会重放历史开发者消息。`staleOnResume=true` 表示复现了这个问题。该诊断独立于钩子计时，不能用于认定最终答案正确。

在隔离报告中追加 `--codex-cli $exe`，或单独运行 `python -B -m tests_guard.codex_boundary --codex $exe --package $pkg`，可复核可信宿主在转发前处理完整请求的效果。测试发起一次旧钩子对照和八次经处理的请求。检查新会话、恢复会话及有旧注入凭据的会话。命中时核对值、来源和修订号，撤销后核对不再含有这些字段。另测账本不可用。两端点均只监听本机回环，返回预设文字，未进行模型推理。

暂存插件支持由可信宿主管理的延迟读取。按以下顺序接入，示例见 `tests_guard/codex_boundary.py`。

1. 宿主从已批准的工作目录调用 `gateway.codexBinding(cwd)`，在首次提问前固定项目范围。每条线程保留独立的 `codex_input.CodexThread(cwd, binding)`。不得从待转发的请求选择项目或读取程序。
2. 将 `begin(prompt)` 的返回值作为本轮钩子的 `MEMORY_GUARD_CODEX_REFERENCE`，并将 `MEMORY_GUARD_CODEX_RECEIPT` 指向私有主目录下一个全新的文件。钩子只发引用，另行写入线程、轮次及目录、提问和项目范围的摘要。两项参数缺失其一或回执文件已存在时均无输出。
3. 在转发前用 `prepare(body, headers, hook, read)` 核对独立回执和实际请求。钩子回执须由宿主保管，不能由请求端提交。读取函数接收原问题与项目指纹。回读进程移除上述两个变量，只将指纹传给 `MEMORY_GUARD_CODEX_EXPECTED`。网关在查询前再次核对项目和已绑定的分支。正常重发也需调用 `prepare` 重查。任何异常均应停止转发，禁止回退到原请求。只把处理过的内容送往模型，禁止存回原始会话。
4. 结束或取消时调用 `finish()` 并清理本轮回执。宿主需串行调度同一线程，退出后不能仅凭线程编号重建绑定。原生回环测试覆盖八次实际请求的转发前核对，重试和取消由单元测试覆盖。

仅支持无服务端状态、显式消息结构、单段纯文本提问的完整请求。已知的旧注入需提供可信消息编号与正文摘要，匹配才会剔除。没有完整凭据应另开干净会话。普通对话、其他工具内容和用户引用均保留。压缩摘要或多轮并发需要宿主单独处理。这个接口不会修改现有客户端配置，也未安装转发服务。

#### 流式回答的证据核对

`stream_verified` 接受同步或异步片段。每段到达后重查本地修订和外部原件，发生变化时停止旧回答并提示用户。取消和上游解析错误会向调用方传递。宿主仍需处理已发出的文字，并另行读取更正结果。`pg_cycle` 用异步片段演练更正期间的拦截及补发。

多份外部原件共同支持一段回答时，宿主须向 `HindsightSources` 传入绑定该库的异步无参函数 `bank_generation`，读取覆盖文档和事实写入的单调提交序号。每段核验前后须读到相同的非负整数。两次读取各受 `timeout` 限制。读取失败、序号变化或回执无效时停发。未提供此函数时，多来源输出暂停，单份外部原件仍可独立回读。本地依据照常核验。这一规则同样适用于 `VerifiedHostReader` 的交付前检查。

#### 把最后一次复核和发送放在一起

对于已确定为项目记忆查询的问题，宿主可在工具执行或模型生成结束后调用 `await host.send_answer(client, project, query, write_now, branch)`。这里的 `host` 是独占当前通道的 `VerifiedHostReader`。先完成上次请求的修订检查。此次调用按当前范围重新读取问题，再次核对任务、环境和原件，只发送宿主能直接核定的答案。无法核定时提示待核验。它不接受模型草稿，也不允许失败时改发草稿。仅对已获授权的只读问题使用，生成的自由文本需要单独评价。

默认保留版本号的来源。宿主约定只答版本时可加 `compact_version=True`，用户明确要求的依据仍保留。读取阶段的 SQLite 错误和超时会触发待核验提示并返回 `False`。权限错误、传输失败等异常仍由宿主处理。返回 `True` 仅表示完成发送，答案也可能是证据不足的说明。

使用 `await send_verified(ledger, snapshot, chunks, resolver, specs, write_now)` 时，宿主传入 `read_verified` 产生的完整快照，保留 `injected` 和 `live_sources`。每个外部来源都需要可锁定的按库修订号。取得同一修订号的共享锁后，程序短暂保留已有任务库、隐私库和项目账本的写入权，再查修订和有效期，最后直接调用同步传输函数。成功返回 `True`。原件失效、修订改变或拿不到锁时只发停止提示并返回 `False`。传输异常向调用方抛出，避免在回执不明时自动重发。

传输函数必须当场写入并返回 `None`。不要用异步函数或延后发送的应用队列。网络排空、用户收到消息的时间和已发文字的更正需要由宿主处理。宿主还须在开始发送前准备各本地库，并在发送期间阻止首次建库、替换文件、恢复备份和切换项目。`stream_verified` 只核验到片段交给调用方为止。

`tests_guard.pg_host_send` 在两个独立临时数据库中分别运行 Codex 和 DSH 插件副本。每端六次读取覆盖原会话和新会话的钩子、召回、页读取与反思。复用上次读取记录，模拟更正、账本离线与恢复、原件消失。宿主重新查询并向无缓冲临时文件写入，每端核对 14 次。传入 `--dsh-sdk-root` 时，DSH 钩子使用实际 SDK 内存会话和模拟回答。报告的 `host_dispatch_verified` 核对两端每次写入的值、来源和次数，缺失或不一致时阻止试点。该结果仅覆盖隔离的宿主与文件回读。

`tests_guard.pg_sources` 演练两份原件共同支持回答时的发送。用独立读写连接池绑定 `bank_generation.bind_generation`，引擎仍用只读连接池。`tests_guard.pg_bank_generation` 验证写入、回滚、跨库移动、同库等待、异库提交与取消释放。触发器覆盖 `banks`、`documents`、`memory_units` 和 `invalidated_memory_units`。安装入口仅接受测试工具创建的本机临时集群。恢复后必须重新建立并核对绑定。

历史决定和直接关联测试在小型隔离库的一次查询中比较文档、事实及失效事实的行版本。正式环境需要宿主提供可信变更序号和同库写入锁。尚未对正式库增加计数器或启用发送接口。

使用同一套本地依赖可单跑下列检查。`$pg` 所指的目录还需有与临时服务器匹配的 `pg_dump` 和 `pg_restore`。`pg_pair` 也支持 `--model-dir`。

~~~powershell
python -B -X utf8 -m tests_guard.pg_cycle --pg-bin $pg --package $pkg
python -B -X utf8 -m tests_guard.pg_pair --pg-bin $pg
$env:MEMORY_GUARD_TEST_PACKAGE = $pkg
python -B -X utf8 -m tests_guard.pg_prompt --pg-bin $pg
python -B -X utf8 -m tests_guard.pg_delete --pg-bin $pg
python -B -X utf8 -m tests_guard.pg_trace_first --pg-bin $pg
python -B -X utf8 -m tests_guard.pg_trace_policy --pg-bin $pg
python -B -X utf8 -m unittest tests_guard.test_guarded_delete tests_guard.test_trial tests_guard.test_degraded tests_guard.test_route_adapters
~~~

`pg_pair` 的 `catalog` 标明两份库及原件。`runs` 逐题列出原始前五、实际注入的来源、回答和失败阶段。`metrics` 分开统计空结果、超时、未答和答对的次数。可答题返回“待核验”仍计错。`recall_p95_ms` 只计算有引擎计时的请求，`elapsed_p95_ms` 还包括证据整理、程序作答及交付前复核。

M079 在临时目录复制双端设置管理模块与两端的 `llm.extract` 适配器。临时引擎入口负责注册请求扩展，项目提取请求使用 1.4.1 的 `LLMProvider.call` 和 `retain` 操作上下文。修改 DSH 偏好模型前后各发四次请求，实际接收方仅为本机模拟端点。检查 `results.python.diagnostics` 中的 `routes`，应只有 DSH 偏好模型变化，Codex 偏好模型和两端共用的项目提取模型保持原值。此项只验证请求分派，未执行完整文档提取或调用真实模型服务。

运行 `node tests_guard/bridge_latency.mjs --output (Join-Path $results 'bridge.json')` 可单独测本机只读桥。输出文件须为新文件。每端分别检查两个项目的首次访问、24 次普通查询和 4 次预期为空的查询。`ordinary.p95_ms` 包含普通查询的全部尝试及交付前复核。计时范围限于本地账本与网关，不含正式宿主、在线检索及回答生成。

### 可选的本机模型诊断

仅在已备妥可信的本机 `llama-server` 和兼容的 GGUF 模型时执行。下列命令沿用上面的变量，输入为合成材料。先冻结输入，保留原始回答及程序交付，用同一份模型和运行程序做引擎联合测试，再把证据关联到新报告。输出目录应位于源码树外，重复实验用新文件名。

~~~powershell
$runner = 'C:\packages\llama\llama-server.exe'
$model = 'C:\packages\llama\local.gguf'
$answers = Join-Path $results 'answers.jsonl'
$joint = Join-Path $results 'joint.json'
$final = Join-Path $results 'evaluated.json'
python -B -X utf8 -m tests_guard.local_eval --evidence $initial --runner $runner --model $model --output $answers
if ($LASTEXITCODE -ne 0) { throw '回答诊断未完成' }
python -B -X utf8 -m tests_guard.pg_local --pg-bin $pg --runner $runner --model $model --output $joint
if ($LASTEXITCODE -ne 0) { throw '联合测试未通过' }
python -B -X utf8 -m tests_guard.report --pg-bin $pg --package $pkg --output $final --answer-receipt $initial --answers $answers --joint $joint
~~~

保留 `answers.inputs.json` 和原始 `suite.json`。若需复核，可用 `--reviews` 提交逐题 JSON，键为回答编号，值包含该条原交付文本的 `ledger.fingerprint` 摘要 `digest` 及具体理由 `reason`。复核不覆盖自动判分。单独的 `tests_guard.run_holdout` 使用 `--runner`、`--model`、`--output`，另加 `--transfer` 选择交接补测。留出题与已看过答案的回放分开记录。可答题的拒答或超时计错。独立性、样本量和真实宿主时延需另行评估，回归通过数无法证明推广指标。

### 只读回放与推广条件

将 `$holdout` 设为 `run_holdout` 保存的 `.jsonl` 路径，运行 `python -B -X utf8 -m tests_guard.replay $holdout`。同目录必须有同名的 `.inputs.json` 和 `.scores.json`。程序核对冻结输入与原始分数，用原回答重放当前交付逻辑，不调用模型。`original`、`report` 和 `changes` 分别保留原始成绩、回放成绩和变化。若有独立保存的三份文件摘要，可向 `replay(path, expected=hashes)` 传入以文件名为键的 SHA-256 字典。缺少独立摘要时只能检查内部一致性。

下例在 Python 中核对四份已解析的 JSON。`report` 是隔离报告，`scores` 和 `inputs` 来自同一次原始留出评测，`timing` 为单独的计时回执。

~~~python
from memory_guard.erasure_status import controlled_erasure, summarize_erasure
from memory_guard.readiness import assess_readiness

erasure = summarize_erasure(report['results'])
status = assess_readiness(report, scores['checked'], timing,
                          manifest=inputs['frozen']['manifest'])
print(erasure['stop'], erasure['reasons'])
print(controlled_erasure(report['results']))
print(status['pilot'], status['rollout'])
~~~

核对 `ratios` 中单侧 95% 下限。前五命中、现行决定、任务恢复的目标分别为 95%、98%、95%。后两项还核对回答正确且注入目标证据的比例，分别见 `current_grounded` 和 `task_grounded`。

总体 `top5` 沿用全部可答题。另查 `search_top5`，只计冻结题型中的现行决定、历史和事实题，单侧 95% 下限也须达到 95%。任务检查点引用单独评价，避免抬高检索成绩。可答检索题即使拒答、超时或缺失也保留在分母中。

推广检查还要求独立复核方通过 `blind_review` 传入 [BlindRunReview](readiness.py)。复核方在首次采集前保存候选源码清单指纹和已见样本的（项目、来源、语义）三元组序列，调用 `check_blind_plan(manifest, excluded=prior)` 核对并保存冻结题目指纹。按现有留出题规则，三项分别去重。同一项目只计一题，跨项目复制的原文沿用同一来源代号。回归或回放可保留重复题以供排查。

复核方可在私有环境先运行 `blind_plan_summary(manifest, excluded=prior)`。它执行同一去重检查，按冻结题型区分全部可答题、需要排序检索的题、现行决定和任务，返回各组在单侧 95% 精确下限下所需的最少命中数 `minimum_hits`。该字段为空表示全对也不足。现行决定和任务的正确回答及其证据采纳两项均需达到对应命中数。`sufficient_counts` 只检查理论样本量、无资料题和边界题是否齐备。该函数不采集答案，输出仅含指纹和汇总统计。首次采集后应完整保留计划内的所有尝试。

采集后由复核方核对原始轨迹并保存核验后成绩的指纹。`sampling.reviewed` 表明复核与回执是否匹配，程序无法自行证明抽样独立、题目未泄露或试跑是首次执行。

此检查默认没有试点确认，不授予权限，也不验证实际备份是否成功。

### 直接读取检查

运行 `python -B -X utf8 -m tests_guard.field_run --output (Join-Path $results 'field.jsonl')` 可在新的临时项目中核对现行决定、任务交接和资料缺失三类问题。程序先冻结问题、答案和源码摘要，再为每题重新打开本地读取入口，核对交付前的修订号。它不调用生成模型。只答单个字段时按原值严格比对。缺证据时附加说明也会影响严格匹配，详情见 `comparison` 下的 `pending_notice` 和逐题回答。

复测请改用新文件名并加 `--replay`。练习题和答案已随代码公开，后续运行均用于回归。检查点证据位于任务摘要，项目事实使用读取结果的证据编号。表中前五条针对本地读取，不计入语义检索或真实宿主的性能统计。

使用 `python -B -X utf8 -m tests_guard.coverage_audit <回放.json 或直读.jsonl>` 复核覆盖率。`answerable.frozen_coverage` 按原始状态计数，`answerable.coverage` 再扣除附带说明的待核验、降级和仅有上下文的返回。错误答案仍算作答，拒答、准备失败和超时仍计入可答题分母。`unknown.strict_match` 与 `unknown.answer_attempts` 分开衡量严格未知匹配和无依据时作答的风险。请逐题查看 `review_ids`。

## 单库试用与停止条件

[SingleBankTrial](trial.py) 供可信宿主在独立副本上使用。新实例从 `baseline` 开始，调度关闭。宿主先过滤本轮内容，按客户端、项目和库指定唯一控制器、独立的非机密配置文件、异步基线读取函数和实时授权查询函数。控制器不安装钩子，也不接管其他进程的调度。以下顺序可在 [隔离测试](../tests_guard/test_trial.py) 中查看。

| 阶段 | 操作和可核对的结果 |
| --- | --- |
| `baseline`、`shadow` | 先用 `await trial.read(query)` 取得原结果，再调用 `trial.shadow()`。下一次读取并行计算原结果和本地校验结果，仍返回宿主的原结果。`trial.comparisons` 只保留摘要和耗时。 |
| 确认和备份 | 有实际注入依据的对照后，用 `trial.proposal(report, through=...)` 限定本次允许到达的阶段。宿主取得针对该计划的授权，提供可实时复查的 `Grant`。`start` 核对源码、回归和删除证据，检查配置副本、账本快照和宿主导出的单库数据及其 `Export` 回执。仅能写入权威目录外的新备份目录。 |
| `read`、`refresh`、`recall` | 启动后先核验读取。取得有效依据后，用 `advance()` 进入获准的下一阶段。`refresh(prepare=..., commit=...)` 只处理指定页面，须验证写入与回读，依赖在线原件的页面另行核验。再次推进后才可用预先绑定的引擎和来源清单混合召回。 |
| `stopped` | 通过 `trial.status` 查看原因和调度状态。普通停机后仅尝试按当前本地限制读取。串库、泄露、越权或撤回后复活时，宿主分别调用 `stop('cross_bank')`、`stop('leak')`、`stop('unauthorized')` 或 `stop('revived')`，后续读取仅提示受限。已停机后确认的安全事件仍会阻止本地读取。 |

`through` 可选 `read`、`refresh` 或 `recall`，授权只覆盖该计划限定的连续阶段。撤权、校验异常或宿主确认效果退化时应停止试用。受控删除复验成功不能解除默认策略的残留警告。报告仍有停止条件时，保留对照结果，不启动试用。

发生串库、泄露、越权或撤回后复活时，控制器在当前项目的账本目录内写入 `trial-safety-stop`，只保存原因代码。已运行的控制器与重启后的实例均须核对该标记。写入或回读返回了其他客户端或项目的快照也会触发安全停止。标记为空、格式无效或无法核实时按停止处理。遇到标记写入失败，宿主须立即停调度并隔离相应入口。外部删除标记、回滚整个权威目录或另起未共享该目录的宿主时，无法仅靠这份标记恢复限制。标记不随引擎备份还原，控制器不自动解除停止。

恢复期间不持有整个控制器锁。停止标记的写入与备份、恢复目录的最终重命名通过同一项目下的空 SQLite 锁文件串行处理。恢复前后都要复查授权。重放期间已发生安全停止时，独立恢复命令和控制器都不会发布恢复目录。即使用量回执异常，刷新返回的跨项目快照仍触发安全停止。可核实的超额按实记录，无法核实的令牌保留原有预留。

### 回退与恢复

1. 在副本中计算对照结果，正式输出保持原路。若发现串库、泄露、越权、撤回后复活或未清理的受控数据，停止扩大试用，保留脱敏回执和限制。单库试用须先另行确认，备份配置与数据，逐项核验读取、定向刷新和召回。
2. 回退时先停止宿主安排新任务，等在途写入结束，复核已提交回执，再关闭隔离入口。只有能继续执行禁记、撤回和来源检查的读取路径才可恢复。旧读取路径无法保证这些限制时，暂停受影响的读取或操作。
3. 用 `Ledger.backup` 创建单项目快照，并单独保留当前修订账本和客户端隐私限制。上例的 `recover_project` 也可通过 `python -B -X utf8 -m memory_guard.recovery --help` 查看命令行参数。恢复目标须在权威目录外、父目录存在且目标尚未创建。事件前缀不符、当前修订改变或隐私限制无法核实都会阻止发布。副本不复制旧授权、任务、缓存页、偏好正文和工作租约。恢复后偏好学习暂停，页面重新排队，先复核原件与任务再开放使用。

## 经授权的删除与核查

彻底删除需要明确授权。应先阻止旧内容继续流转，分别记录停用、清理和核查状态。不要依据一次空召回承诺已彻底删除。

### 复查一个已归属的原件

1. 在停止其他写入的专用单库副本上，由宿主调用 [guarded_delete.review_delete](guarded_delete.py)。提供当前 `SourceSpec`、原轮次、叶页编号和全部关联观察编号。必须能证明该叶页只派生自这一轮，并在账本中核实原件与轮次的对应关系。引擎须关闭追踪或只记元数据。复制旧库后仍要独立检查此前的完整追踪。
2. 同步保留且操作清单和文档历史都为空时，传 `operation_id=None`。若原件经过重处理，传入已完成的父任务编号，核实唯一的子任务、文档、输入及其历史。省略任务编号不能跳过这些检查。附件、混合归属页面、未结束作业或证据不全时，暂停处理并核实范围。
3. 由宿主取得对本次计划摘要的批准。`offline=True` 只声明宿主已确认副本停写，不构成授权。`apply_delete` 重新核对范围，先阻止继续使用原轮次和派生内容，再逐项删除并回读。收到 `review` 时保持限制，核实已完成的步骤。在同一副本、相同来源实例和审批仍有效时，重试同一计划可避免重复提交。`verified` 仅证明所选引擎记录已复核。
4. 宿主须在执行前保护好 `asdict(plan)` 的完整记录。若处理进程中断，在同一停写副本重新打开账本和隐私库，通过 `DeletePlan.from_receipt` 重建上次计划，调用 `review_remaining` 复核。只有已确认的连续步骤和最多一个已发出但缺回执的步骤可计入进度。取得新计划的独立批准后，只处理剩余对象。记录缺失、来源关系或待处理对象变化时停下复核。
5. 另查下列存储层和恢复清单。恢复删除前的备份时，在未开放读取的新库中重放当前限制，重新核实原件与授权。已完成删除的计划不可再次用于恢复的内容。保存独立的最新限制及审批进度，避免两者随旧备份一起回退。`trial.recover` 仅恢复本地账本与限制，宿主另行验证引擎数据的恢复。

### 逐层确认

- `LocalCopies` 第 2 版会核对隐私库身份和另存的派生关系。第 1 版目录缺少这两项证据，须由宿主核实后重建。任务库缺失、被替换或与事件清单不符时，保留未清理状态。升级前已遗失且没有任何索引或检查点回执的记录无法追溯。
- `PrivacyStore.erase` 先排除关联轮次，再按各存储端回执报告进展。`LocalCopies` 只覆盖所管理的六层文件、关联偏好及一个离线备份，保留期从策略读取。备份恢复前重放删除标记，过期清理由宿主调用 `expire()`。`erase_project` 处理已停写项目中有归属的本地账本和检查点，混合来源及未确认任务需另查。
- 另查 Hindsight 原文、分块、事实、观察、页面历史、任务载荷、模型追踪和其他副本。完整追踪及随文档删除策略下都应单查无库归属的追踪。追踪过期维护与即时清除分开验收。新增追踪仅保存元数据也不能清除既有正文。
- `trace_cleanup.review_traces` 仅适用于专用单库离线副本。宿主须独立确定原件、归属轮次和具体追踪编号，无库标识的行另需来源证据。先在只读连接核对预期变更，取得对该次核查摘要的明确批准，并提交对应禁用标记。确认全部相关写入已停后，才可由宿主在该副本上调用 `apply_review`。它仅替换经核对的向量请求中完全匹配的规范原文片段。遇到来源不明、记录变化、混合库或不支持的输入时保留待核实状态。处理后再由独立连接核查，确认保留了其他来源及用量信息。
- 没有归属记录的转述、宿主对话、外部推理、其他进程、磁盘快照和物理介质都需另行说明覆盖范围与保留期限。上述接口只处理各自管理的逻辑记录。
- 用 `erasure_status.summarize_erasure` 分开查看各策略残留、离线修复、过期清理和未覆盖范围。本地逐层结果另用 `erasure_status.local_progress(local, project, backup, restored=checked)` 核对。前三项分别传入 `LocalCopies.erase`、`erase_project` 和 `restore_manifest` 的同范围回执。只有独立检查恢复副本后才能传 `checked=True`。仍在保留期内的离线备份需单列。

### 读懂 M099 的即时删除和受控复验结果

无论是否开启随文档删除，`review_delete` 都要排空普通追踪和记忆编号补写队列，核查缓存和延迟任务。开启随文档删除时，按文档和原始事实编号分别查找引擎会删除的追踪，合并并核对逐条详情。审批记录包含开关状态和每条追踪的编号与摘要。仅处理可确认归属的单条文档向量请求。结果不完整、涉及多项来源、载荷无法确认或审批后范围变化时，流程停止。引擎外的写入者须另行停写。

追踪清理在首次更新前向独立隐私库登记审批已使用。执行失败或旧数据恢复后，先重新核查并取得新的授权。成功后使用相同回执重试仅可确认当前状态。停写时还需由宿主撤销所有未使用的旧授权，单独保留最新隐私库。查询仅能发现完全一致的规范原文。转述、改写和拆分后的片段仍需按来源追查。

`erasure.policies` 对照引擎默认的完整追踪、随文档删除和入库前仅保留元数据三种策略。`controlled_erasure` 单独核查以下三组受控流程。每组分别比较 `initial` 和 `restored` 的 `before`、`afterAPI` 和 `after`，区分引擎删除后的残留和额外核查后的结果。

| 受控流程 | 合成数据和预期的核对结果 |
| --- | --- |
| `guarded_new` | 首次写入前只记元数据，追踪内没有测试正文。 |
| `legacy_reviewed` | 旧库停写后只记元数据。引擎删除文档后仍有 6 条旧追踪，另行审批并定向清理。 |
| `legacy_linked_reviewed` | 同样的旧库另开启随文档删除。引擎删除 2 条，核对实际编号，再另行处理剩余 4 条。两条混合记录内的其他来源内容应保留。 |

三组均用 `pg_dump` 生成删除前的备份，核对摘要后用 `pg_restore` 还原到新数据库，再次清理并复查所有应用表。PostgreSQL 备份只在本次临时演练中存在。14 天是此次本地六层文件备份的测试保留策略。正式环境需按各存储端的实际策略核实。`controlled_erasure.verified` 只针对这三组隔离演练，不会授权试点。

### 查看删除与恢复后的读回结果

`integrated_erasure` 分别核查两端读回、操作经验、账本恢复和会话补交。试点入口重新计算各项结果。原始删除对照仍是独立的停止条件。

- 在 `pg_trace_first` 中，Codex 入口副本使用默认删除，DSH 入口副本使用随文档删除。两份独立的单库分别测试删除前、授权删除后、恢复旧 PostgreSQL 备份但仍处于隔离时、重新核实并清理后四个阶段。每阶段原会话和新会话各读七次，覆盖钩子、列页、读页、搜页、召回及两个对象的反思回答。每个阶段均检查无关资料可读，删除后目标答待核验。隔离期间只有探针能访问副本。正式入口和宿主的外部副本仍需另查。
- 双端读取沿用当前权威账本。另用 `recover_project` 对删除前的本地账本做过滤恢复。默认拒绝与当前事件前缀不符的备份。受信宿主可传入封存时独立保存的 `erased_backup_sha256`，程序在内存中检查独立 SQLite 快照，只容许已封禁事件与对应的空记录间的正文差异。写入新账本的内容取自当前权威数据，保留后续撤回所需的来源关系。`trial.recover` 使用封存清单的摘要，恢复后仍停用。原始备份在保留期内仍含旧内容，应单独管理。
- 宿主登记操作经验的来源关系后，向 `TaskStore.record_experience` 传入 `turn_ref`。撤回后禁止读取和再次保存。获得清理授权后，`erase_project` 清除可归属正文，另报待核查和无归属的数量。无来源的旧记录不会按相似文字猜测归属，仍可能可读。联测要求两项数量均为零。
- `pg_session_erasure` 单独使用只记元数据的隔离库，复现删除会话后文档、分块和事实仍在，原样追加可重建会话。测试宿主先持久化禁用记录，另删会话、文档和已完成的后台任务，拦截原消息和两种派生补交，同时核对无关会话及新消息。此处未接入正式写入端，也未覆盖该端的全量追踪或备份。

### 在删除原件前清理旧追踪

[trace_first](trace_first.py) 适用于已停写、仅含一个项目库的 Hindsight 1.4.1 PostgreSQL 副本。只处理已有归属证据的规范向量请求。宿主应禁止对外读取，关闭所有其他写入，确认引擎不再记录正文，独立保存当前隐私库和审批记录。

1. 先用 `review_delete` 检查原件、派生页、重处理任务及随文档删除的追踪。将不会随文档删除的追踪编号作为 `keys`，将另有独立归属证据的无库编号行作为 `unassigned`。通过专用只读连接调用 `review_trace_first`。漏项或数据库身份不符时停止。
2. 由宿主独立批准并保管整份 `TraceFirstPlan`。保存其中 `asdict(plan.document)` 供故障后复核。此次顺序、追踪清单与检查摘要都是审批内容。批准单个子计划无法启动联合流程。
3. `apply_trace_first` 锁定并重新核查清单，先提交禁用限制，再改写指定追踪中属于原件的片段。保留无关来源。复核后依次移除派生叶页、已结束的重处理父子任务、原件。引擎在删除原件时处理已经批准的级联记录。各步骤之间独立检查审批与数据库实际状态。
4. 这些步骤跨多个存储，可能只完成一部分。中断时保持副本离线。核对已消耗的追踪审批和实际剩余记录。若原件处理日志已有进度，以保存的文档计划通过 `review_remaining` 复核，取得新的批准后才用 `apply_delete` 续办。数据库重启或还原后须重新核对身份和范围，旧审批不能沿用。不可仅凭流程返回值开放读取。
5. 独立检查所有在线表及本地副本和恢复清单。查看 `trace_first_erasure` 与 `results.pg_trace_first.diagnostics` 中的 `afterDocumentCommit`、`afterAPI` 和 `after`。与原始删除对照分开计分。任何即时残留继续阻止试用。

元数据模式仍能持久化调用方传入的附加字段。受控入口要求独立调用上下文，拒绝继承操作、调用元数据或后台任务标识。模型、服务商、结束原因等技术字段仍可能被记录，不能保证任意第三方提供的数据都已脱敏。需要禁用所有追踪时应由有权管理隔离进程的宿主关闭记录器并验证。

### 在隔离库中验证首次追踪写入

[`trace_policy`](trace_policy.py) 限于从未保存过追踪、只监听本机回环地址的废弃式单库测试副本。停写后用只读连接执行 `review_policy`。由宿主核对该库身份及策略摘要，并对该次核查明确批准，再用另一连接调用 `install_policy`。安装在事务内重新核对库、锁和目录。部署入口不会自动安装。复制、重启或恢复后使用独立连接调用 `verify_policy`，旧安装批准不得重用。

数据库在插入和更新时剥离输入、输出、错误正文及任意元数据。它保留用量、时长、可分组的模型和服务商摘要、已知操作标签及符合格式的关联编号。未知标签会被移除，按明文模型名筛选日志的行为会改变。这些标识不足以匿名化记录。应用缓冲区、日志、外部推理、已存在的追踪、旧备份及标识中刻意编码的内容仍在覆盖范围外。正常的受控写入路径继续拒绝完整追踪。

查看 `database_trace_prevention` 及 `results.pg_trace_policy.diagnostics`，核对引擎确实提交了记录，直接插入和更新也被过滤，数值用量可对账，原有联删关联准确。两份备份分别还原后重新验证策略及新写入。此结果不改变原始删除对照、不解除停止条件，也不授权试点。
