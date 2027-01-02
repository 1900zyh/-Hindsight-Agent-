# 可选任务工厂接线

isolated_dsh_intent_factory可成对接受可信启动参数task_factory与task_options。未配置时WorkerBindings.tasks仍为None，原记忆、意图和最新更正进度路径保持既有行为。模块不创建任务、不选择任务命令、不启动进程或模型，不发现授权来源，也不新增服务。

## 显式启动接口

任务文件是可信绝对Python路径，内容摘要、路径及task_options摘要进入原工厂重启身份。原始options不保存到身份文件。同目录改变任务工厂、store路径或session等options会拒绝，启动方可在新隔离root中复用其原有TaskStore并提供当前新会话。

可信文件导出以下异步函数。

~~~python
async def create_tasks(storage, options, *, is_authorized):
    # 由现有可信宿主提供TaskStore、session及行动/环境/执行回调。
    # 返回现有TaskWorkerBindings。此函数没有逐条消息或工具payload。
    ...
~~~

返回精确TaskWorkerBindings，host是已有TaskSelectionHost或TaskCardSelectionHost精确类型，store.client/project与storage.scope相同。此可选接线要求host.is_current保留传入guard的同一对象，使已有TaskWorkerBindings可固定它。该要求只适用于本工厂接口，不要求一般宿主修改其原有回调。额外宿主策略可由可信builder主动拒绝，现有environment、action_for、create_execution、execution_for和probe继续由宿主选定，并能按其原规则拒绝，不由工厂替换成允许策略。

传入guard前后核对基础父状态、任务文件、store/host/session/callback/方法绑定及既有task_request_current。任务调用仍通过ProjectWorker.task_serial、dispatch_task_call、run_task_call和原父permission RPC。启动时没有当前任务请求，不伪造任务许可。任务权限与记忆读取许可、意图模型健康分别检查，任务不可用不自动撤销正常原文存储。

## 身份固定与关闭

TaskWorkerBindings本轮增加内部_host及_methods快照，公开构造签名仍为TaskWorkerBindings(host)。原有6个callback、store路径及scope/session固定继续保留。current同时要求原host身份以及receive、propose_selected、request、approve_card和close方法相同。这修复了替换同scope host或receive后绕开原_live检查的具体缺口。独立复现保留旧实现被替换回调实际调用的失败和新实现调用前拒绝的结果。

关闭先撤销外层工厂，使用捕获的原task host.close。即使任务关闭异常，也在finally关闭原reviewer和engine。任务host本身不拥有任意远程资源，执行句柄清理由可信任务factory选择的原close负责。初始化资源失败时builder仍负责清理其尚未返回的自有资源。

单个任务host固定一个startup session。项目共享worker不会自动赋予其他会话任务权威，跨会话任务消息拒绝，正常记忆通道不因此改变。文本不能选择TaskStore路径、身份、scope、任意命令或新权限。

## 执行与重建边界

任务选择、歧义候选与卡片审批复用已有实现。显示或批准卡片不会自动执行，后续当前工具调用才能到原TaskExecutionHost。未知操作不因新授权、新host或重建而重新提交。正在运行的既有任务可借原可信probe观察，continue可能合法保存观察或检查点，所谓只读跟踪指不新提交、不新启动进程，不承诺所有SQLite表零写。

新host不恢复原host内存approved/card状态。已有TaskStore的durable授权记录仍服从现有版本、会话和当前host确认检查。没有执行句柄或观测依据时保持原unknown/verify状态，工厂不从任务文本重建进程。

## 隔离可执行检查

~~~powershell
python -B -X utf8 -m unittest tests_guard.test_isolated_dsh_task_factory tests_guard.test_task_worker_permissions
python -B -X utf8 -m tests_guard.pg_dsh_task_factory --package $package --dsh-sdk-root $sdk --pg-bin $pg
~~~

SDK/PG测试通过实际SessionController、Gateway、ActionCards、私有ProjectWorker和新可选工厂。三个真实SDK用户输入依次为继续、继续UI-4任务、继续，首先显示两任务歧义，然后精确选择并批准卡片。允许控制只启动一次固定无害计算子进程。最终边界撤权和generation失效各保留unknown且零启动，重新授权不重发。API-8整条检查点不改变。

允许场景在原子进程仍运行时创建实际新SDK Agent、实际新worker和新root，复用同一owned TaskStore。新host的选择输入由可信测试宿主直接发送worker，未经过新Agent的owner prompt/消费钩子，因此该重建部分不宣称是完整SDK用户意图回放。它验证新session没有旧授权/执行句柄，start和continue均track、executed=false且新进程0，原worker随后独立结束子进程并读取实际结果。

测试生成、权限peer、任务初始检查点和固定计算回调为合成夹具。引擎和临时PostgreSQL实际初始化，任务状态在既有本地TaskStore，记忆账本仍0且不种事实。无外部模型调用。正式桌面安装、真实人类同意、远程身份登录及独立盲测仍未建立。既有意图known60诊断56/60的语义缺口不因任务接线改善。
