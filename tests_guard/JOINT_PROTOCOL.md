# API 与临时引擎联合诊断回执

本协议由可信隔离宿主显式调用，不加载模型、不读取凭据、不发送网络请求或创建引擎。原本机 GGUF 与 loopback 联测入口继续保留。

## 调用顺序

1. 最终候选报告通过 answer_protocol.freeze_inputs 冻结完整源码清单和模型声明。普通回答与联合诊断须绑定相同冻结摘要。服务身份允许 reported 或 unfixed，无法固定模型版本时保留真实限制。
2. 构造 JointCapture(frozen, callback, output, check_source=...)。check_source 由可信启动方独立重新计算当前完整候选的 source_candidate_digest。构造时先核对源码，并在任何模型调用前保存 .inputs.json。
3. 启动真实临时引擎，在实际模型边界调用 invoke(scenario, stage, actual_request, injected=..., retrieved=...)。actual_request 保留真实完整 messages，来源编号保留实际注入结果。宿主从明确调用位置确定阶段，不从模型文字猜测。捕获器先写入并刷新 .attempts.jsonl，再调用同步模型回调。
4. 模型回调仅收到 provider_identity、settings、messages，不含场景编号或评分键。返回标准普通回答协议的 status、answer、raw_response、provider_request_id、finish 和 usage。引擎须消费这个原始回答，原样保留真实请求、来源编号、状态、结束信息和用量。异常、超时、截断、超限保持失败，不覆盖原尝试。
5. 调用 finish(actual_engine_receipt) 保存最终新回执。engine 至少包含 simulated 与 diagnostics。每条诊断保留 scenario、passed、skipped、errors、checks、requests。每次请求的 stage、完整 request、injected、retrieved、output、status、finish_reason、usage 必须与捕获记录逐项相符。
6. read_answers(receipt, answers, joint) 导入新协议。report.report 原有当前候选摘要检查继续执行，历史候选不能升级本轮结果。回执输入、调用日志与最终文件摘要均进入诊断。

## 评分与分母

计划阶段固定为 M086 redraft 一次，M042 timeline 一次，M017 initial、before-merge-same、before-merge-new、before-restore-same、before-restore-new、after-restore-same、after-restore-new、after-loss-same、after-loss-new 共九次。合计 11 次。缺阶段、缺原始响应、模拟引擎、实际引擎没有消费该原答时不能判联合成功，原分母保持。原 M017 精确 6、7、待核验评分不变。M042 要求原对象与环境检查通过。

不要求 GGUF 文件与 llama 可执行文件摘要。输出上限使用冻结设置，max_tokens、max_output_tokens、max_completion_tokens 同时出现时必须一致且为正整数。未提供上限参数时保持普通协议原行为，不额外要求上限。用量缺失保持未知，缺少 reasoning_tokens 不能视为零。

原 pg_local 本机 CLI 保留原行为。API 宿主须在拥有的真实引擎边界显式接线并用本轮冻结设置，不能把 API 的 502 设置悄悄交给仍按 128 校验的旧夹具。旧回执与旧失败不补写、不修改。

摘要只能核对保存材料的一致性。可信宿主仍负责真实引擎、当前源码、独立原件回读和原始响应的真实性。该协议不能证明服务内部模型没有漂移、所有外部调用均已留存、正式部署、人类同意或独立盲测通过。测试回执为合成数据，测试没有调用真实模型。
