# 可选原文与提取事实精确绑定

SourceSpec 原有 fragment 或规范 line 继续代表原始文档中的精确单行。真实提取可能将同一内容改写为不同措辞，可信启动方可显式提供新的仅关键字 fact_text，将独立核过的一份提取全文与原件关联。该字段默认空，原有调用不改变。

~~~python
spec = SourceSpec(
    scope, bank, Claim('driver', 'version'), '6',
    'synthetic-driver-r1', 'r1', retained_fact_id,
    fact_text='The driver version is 6.',
)
~~~

示例的 claim、value、文档及修订由可信宿主预先确定，fact_text 也必须由同级可信启动流程独立选择并核对。禁止直接根据模型回复、相似度、观察文字或用户消息自动创建该映射。精确匹配只能验证当前保存的这两份文本，不能证明它们在语义上正确等价，更不能生成操作授权。

## 两份文本分别核对

原始文档必须属于指定bank、document、client、project与revision，且只出现一次 SourceSpec.line。提取事实必须属于同文档和指定事实类型、当前valid状态，并且全文精确等于 fact_text。未提供新字段时仍要求全文等于line。原有固定事实编号先独立读取，明确invalidated的旧编号不能被另一个live副本替代。

fact_text 非空时为最多65536个字符的单行，精确包含已有对象名和值。这里的包含检查沿用原SourceSpec的基本要求，不能防止受信宿主登记了含否定词或其他相反含义的错误映射。完整claim与环境、时间、类型及值的语义映射由可信宿主承担。旧fragment没有新增长度限制。

在原pinned编号确实不存在时，沿现有完整分页查同文档的所有valid事实。只允许精确唯一匹配的提取文本重新定位。分页总量上限、offset、重复行、空中间页与稳定总量检查保持原样。提取换号本身不改变来源身份，实际页面引用和观察lineage仍须单独更新并核对。原件、版本或提取全文变化会拒绝，不使用自动近似匹配。

## 来源身份与输出

字段为空或与line逐字相同，source哈希与旧实现完全一致。新提取全文不同于原line时，source哈希在原字段列表后追加reviewed-fact-text-v1及精确提取全文。这样改变已登记提取文本会得到不同source，不能借原证据身份悄悄替换。字段等于line时不制造第二个来源身份。fact_id仍只是可变查找提示，不计入稳定来源哈希。

Ledger.record输出仍是受信宿主固定的claim、value、kind和原line摘要。页面审核证据继续来自原始line，fact_text不被自动作为已核实结论全文注入。既有隐私、撤回、修订、发送前复查、独立页面回读与授权检查保持原路。仅新增字段不修改任何正式配置或自动重分析历史，也不解除旧失败或旧限制。

## 验证范围

~~~powershell
python -B -X utf8 -m unittest tests_guard.test_reviewed_fact_text tests_guard.test_hindsight
python -B -X utf8 -m tests_guard.pg_reviewed_fact_text --pg-bin $pg
~~~

单元测试使用人为数据。临时PG测试使用实际只读MemoryEngine来源接口、独立SQL写入及回读，提取事实由SQL构造，没有真实模型调用。覆盖不同措辞显式绑定、原件与事实独立变更、重复、旧编号明确失效、精确唯一换号及页面引用核验。原第64轮真实API诊断的账本0与缺匹配失败继续保留，不能把本候选测试当作旧轮成功或新真实提取联测。

## 旧回执与消费者兼容

新增dataclass字段会使直接asdict(spec)多出fact_text空键。现有代码只有SingleBankTrial.proposal将整个SourceSpec做asdict后计算manifest摘要，因此本候选在该消费者使用_source_manifest，仅当新字段与原line确实不同才保留fact_text。旧字段回执缺少新键仍可按原SourceSpec构造，scope和claim须由可信反序列化恢复原类型。新显式不同文本或其变化仍改变试点计划摘要，旧授权不能沿用。没有放宽试点来源绑定、实时授权或备份回执校验。

prepared_originals、Codex/DSH存储的asdict对象是HostTurn或UserRevision，不含SourceSpec，新字段不会进入其封闭schema。SemanticPageHost._request手工构造原文证据，不序列化整个SourceSpec，默认空字段或fact_text等于line时，旧source与原语义proof绑定保持。不同提取全文会改变source，必须重新登记账本证据并取得新的当前核验，不能把原proof或试点许可升级为新映射。未来外部自定义的asdict(spec)消费者仍需核对，仓库外部schema无法由本补丁保证。
