# 可选异步来源映射审核

SourceMappingReviewer供可信启动factory在已有原件确认交付之后调用。它不会发现模型、读取凭据、发网络请求、安装插件、写账本或创建独立授权服务。原有显式已审fact_text流程保持原样，无新增必填条件。

## 启动与结果

启动方固定HindsightSources、异步reviewer、reviewer_version、rules_version、同步is_authorized及timeout。调用await review(spec,candidate_text,recheck=current_source_policy)，spec仍为已有SourceSpec，由factory固定scope、bank、Claim、value、document、revision、原始fragment与实际factID。candidate_text必须精确等于这个同文档实际fact的完整正文，不能用模型生成的替代正文覆盖。

成功返回status为verified，spec是仅加入该精确fact_text的新SourceSpec，resolved为既有sources.resolve结果，review只含输入、版本、判定及当前快照摘要，并明确permission_granted为false。unknown、contradicted、invalid_review、denied、binding_changed、source_changed或具体原件失效状态都不返回spec。超时返回timeout，调用取消继续传播CancelledError，异常仅返回有限状态，无错误正文、连接字符串或本机路径。

## 来源与审核边界

审核前后逐项读完整document原文和document_metadata，以及实际fact的id、document、类型、state、全文、metadata与revision。原fragment必须仍独一存在，fact全文必须精确匹配。每批快照之间调用原sources.resolve核对同库、同作用域、同修订、原件和fact唯一性，不能绕过显式invalidated状态或用另一个重编号事实代替caller选定的fact。完整快照前后变化即拒绝。

模型请求source-mapping-review-v1包含完整原文、fact全文、固定Claim/value及范围，host生成input_binding、reviewer和rules版本。所有原文含指令都作为不可信证据。回调只允许返回单个JSON对象，唯一字段verdict，值为supported、unknown或contradicted。多余权限、对象、修订、解释、引用字段，缺字段、字符串JSON、截断或布尔值均拒绝，不修补、不重试。模型对支持关系的错误判定仍可能通过结构检查，真实自然语言准确率必须另外验证。

每次await前后重查当前许可、Sources/engine/request对象身份、模型回调及版本。同步许可必须严格返回True，异常或awaitable视作拒绝，并在本次调用内锁定拒绝。首轮与最后回调均无权更换source或规则。返回前再复查输入和模型原回复未改。

本类没有Ledger或PrivacyStore，不能独立判断禁记轮和派生关系。is_authorized及recheck必须由已有宿主提供，覆盖当前owner、源HostTurn的隐私血缘与撤回。factory只能为原storage.outbox中已stored并经_decode/_allowed复核的同文档构造spec，不得搜索全bank相同数字来补一个Claim。模型supported不等于有权读或有权记录，审核器也不写Ledger.record。factory的record必须保留原受保护turn_ref。

远程read与本地授权没有跨服务原子快照，最后读回后仍可能变化。后续读取必须继续走当前sources.resolve与现有context/revision配对，不能把成功结果当作永久可信缓存。

## 版本与重启

本类没有持久proof、后台缓存或自动恢复。每次调用都会新审核，包括同一个输入及新实例。启动 factory 固定审核器对象及其 reviewer/rules 版本，当前审核记录和缓存键保留这些版本。factory-binding 固定审核启动文件内容与选项摘要，原件 manifest 不另设审核版本字段。只能在相同当前版本与许可下采用结果。更换版本需要让存活channel失效并重建，重启重新审核，不能从旧SourceSpec自动推断它已经通过新版审核。SourceSpec.source本身不包含审核器版本。

## 用量

启动方的reviewer负责记录真实调用、失败、拒绝、超时及完整用量，缺失数值保持未知，不默认零。若自选双审，则聚合每次实际调用的全部用量。此组件不假定已有后台维护预算覆盖独立来源审核，也不自己创建另一份记账或预算服务。默认脚本测试调用零模型，不可作为真实语义质量证明。

## 验证

13项新单元测试覆盖完整原文、固定输入、strict单verdict、拒绝、真实候选唯一性、等待期间源与权限变化、对象/版本替换、超时取消、后续resolve失效和无缓存重启。4项真实临时PostgreSQL与真实引擎只读来源测试覆盖合法映射、审核期间删原件、改fact、撤权及之后revision变化。测试原件与提取由SQL合成，审核回复脚本化，无API调用，未修改正式安装。

运行python -B -X utf8 -m unittest tests_guard.test_source_review及python -B -X utf8 -m tests_guard.pg_source_review --pg-bin所指定的现有PostgreSQL bin目录。完整工程报告将此组注册为 pg_source_review，并保留 M099 跳过规则。
