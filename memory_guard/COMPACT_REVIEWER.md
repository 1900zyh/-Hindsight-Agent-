# 可选精简语义审核适配器

CompactSemanticReviewer 可作为 SemanticPageHost 的 reviewer。可信启动方提供异步 model(request) 回调，返回已严格解析的 JSON 对象，并给 adapter 与 host 使用相同的 reviewer_version 和 rules_version。该模块不选择模型或提供商，不发网络请求，也不修改现有安装。

宿主固定完整标题、分隔符、正文及原件清单。标题与分隔换行独立覆盖，正文按句末标点与换行逐段保留，不把多个句子拼成一个判定片段。超长单段按 Python 字符位置切分。中文句号、问号、叹号、分号及换行形成边界，英文句点在后接空白或结尾时形成边界。十进制数和常见构建号中的句点保持原样。最多200段，超限整体拒绝，不会删掉多出的句子。尾随纯空白在不超过片段上限时附在前一正文段，字符覆盖完整。逗号及连接词不会自动拆分，同句多个主张仍依赖审核器判断全部受到支持。模型输入仍含完整 name、content、text、每段原文及完整当前原件和类别。所有文本都作为不可信证据数据。切分方法不依赖模型输出，模型无需计算 Unicode 字符位置或复制引文。

适配器默认执行两次独立请求。首轮只在全部片段均受支持且结构有效后才启动第二轮。第二轮从相同完整候选、片段、原件和上下文重新构造请求，标记review_pass为independent_verification，并明确逐条核对同句内的所有事实、范围和数量主张。第二轮不接收首轮标签、引用选择或解释。任一轮不完整、unknown、contradicted或错误格式均拒绝。两轮都检查原输入、版本和回调身份未变。使用同一模型的错误可能相关，不能把误判概率相乘或宣称双审保证正确。

模型仅按固定顺序为每段返回 verdict、category 及 evidence 原件索引清单。例子如下。

~~~json
{"segments":[{"verdict":"supported","category":"deployment","evidence":[0]},{"verdict":"supported","category":"deployment","evidence":[0]}]}
~~~

每个 supported 片段都必须提供一个或多个确实支持该完整片段的原件索引，标题与中性状态标题同样适用。没有合适原件时返回 unknown，不能以空引用声明 supported，也不能为了满足格式猜引用、借用其他片段或首轮的引用。两轮共享这条可信说明，原件类别、非空、不重复与索引范围仍由宿主校验。

第 65 轮已保留一例合法多原件联合说明误拒。第二轮标题返回 supported 及空引用，正文引用有效，宿主因空引用拒绝。当前说明将已有引用要求显式传给模型，旧失败材料和拒绝规则保持原样。说明完善和脚本测试无法证明真实模型已消除该误拒，也无法证明通用语义准确性。

示例的段数必须对应实际宿主分段数。verdict 为 unknown 或 contradicted 时整体拒绝，neutral 或其他类别、缺段、多段、额外字段、空引用、重复引用、布尔值或越界索引也拒绝。标题与结论必须获得模型明确判定，不会因属于标题而自动通过。

宿主将成功回复展开成现有 semantic-page-decision-v1。原 input_binding、审核与规则版本、每段起止位置及原文、原件 source/version 和精确完整原件引用均由宿主从本次固定请求生成。每个引用的原件类别须匹配模型判定类别，完整覆盖检查继续由现有 SemanticPageHost.validate_review 执行。没有放宽原 Pages、候选校验或 current 的原件再读规则。

~~~python
adapter = CompactSemanticReviewer(
    model=owned_async_model_callback,
    reviewer_version='compact-dual-citation-v6',
    rules_version='semantic-dual-citation-rules-v6',
)
# 在启动方既有的 SemanticPageHost 构造中传入 reviewer=adapter。
# host 使用相同版本，并保留原先的 ledger、sources、授权与注册页绑定。
~~~

改变审核实现或规则时，宿主须为适配器与 host 同时提供新的版本标识。已有审核证明绑定显式版本，单纯替换回调或程序文件不会使旧证明自动失效。`current(reaudit=True)` 在旧证明仍匹配时也可能复用证明，不能将这个参数当作强制重审。新版本下先保持当前页不可用，经显式审核或既有后台维护流程重新取得证明后，再独立回读。pending 维护、未结算用量及撤权仍沿原规则阻止交付。

回调负责发送真实模型请求、处理超时及严格 JSON 解码。adapter 不修补截断 JSON，不猜测缺失字段，不将字符串回复转为批准，也不重试。回复、输入或回调绑定被修改会拒绝。后台维护时继续用现有 host.reviewer_usage 聚合报告两轮实际发生的全部调用及失败用量。首轮拒绝时只有一次调用，第二轮发生后必须包括两份回执。适配器不替宿主收集或猜测用量，回调缺项时继续拒绝结算。后台维护须报告这次审核的真实数值回执，缺少用量保持未知并暂停，adapter 不自动声明零调用。

## 隔离验证

~~~powershell
python -B -X utf8 -m unittest tests_guard.test_compact_reviewer
python -B -X utf8 -m tests_guard.pg_compact_reviewer --package $pkg --dsh-sdk-root $sdk --pg-bin $pg
~~~

测试以脚本回复验证四类证据、完整标题正文和结论、原件删除、截断或错误回复拒绝，使用真实临时引擎和数据库。审核、生成及向量为合成依赖，真实模型调用为零。JSON输出减少只能作为格式诊断，无法证明实际 token、费用、延迟或模型准确率改善。自然语言支持关系仍依赖审核器，正式部署及独立未见题验收仍保留缺口。
