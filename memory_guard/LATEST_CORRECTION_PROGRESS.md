# 当前 Claim 的最新更正进度

isolated_dsh_intent_factory 支持可信启动选项 progress_query。它是最长256字符的固定非空别名，例如“查看当前更正进度”。没有配置时保持原有契约，读取行为及重启身份文件原字段不变。配置后别名进入重启绑定，同目录不能静默更换。

已有 createCorrectionProgressCommand 可把固定别名发送给当前所有者 capability。调用方提供现有项目scope、当前实际Agent及isCurrent，继续使用已捕获方法和Agent身份检查。用户无需知道event_id、turn_ref、数据库路径或来源位置。此接线不创建GUI、服务器、授权服务、动作工具或通用事件选择接口。

## 选择与状态

仅在别名完全相等时，查询固定完整 Claim.key 的最新 correct 或 withdraw 事件，按本地rev倒序取一条。选择前不按隐私、source_hold、排除或当前可用性过滤，防止最新记录不可用后泄露较旧更正。其他Claim或branch不会成为候选。最新withdraw继续使用已有撤回进度语义，显示已保存及当前记录已撤回。

选中事件交给既有 CorrectionProgressRequest、VerifiedHostReader 与 correction_progress，检查源排除、holds、remove_source、隐私及当前修订。最新源不能使用时显示待核验，不搜索更早记录。尚无更正时使用内部确定且已核实不存在的标识进入既有待核验渲染路径，避免落入普通事实召回。若该内部标识碰撞已有事件，查询拒绝。

显示沿用三步中文内容，分别说明更正保存、旧结论停用和关联页面本地核验数。没有登记页面时明确说明未查到关联页面，不把0/0当完成。允许执行始终为false，仅提供重新读取进度。页面计数仅属于本账本规范回执，不代表所有语义页面实时正确。

## 只读与生命周期

查询不调用意图模型、引擎refresh、后台维护、reconcile或事件写入，沿用context/revision配对及最终交付检查。当前父读取权限、reviewer方法及对象绑定继续在前后复核。新更正、隐私变更或修订变化会使旧配对不能交付。插件重新加载后必须用新capability创建命令，旧命令继续拒绝已关闭capability。

## 可执行验证

~~~powershell
python -B -X utf8 -m unittest tests_guard.test_latest_correction_progress
python -B -X utf8 -m tests_guard.pg_dsh_latest_progress --package $package --dsh-sdk-root $sdk --pg-bin $pg
~~~

16项作者unit覆盖无事件、最新更正、隐私排除、holds、remove_source、合法withdraw、全限定Claim、配对变化、启动别名和兼容性。相关100项测试通过。

SDK测试从空账本实际消费初始6及更正7，调用已有中文命令读取三步进度。再次消费更正8后读取最新进度，再从既有PrivacyStore撤回最新原文后返回待核验。每次查询前后比较5份本地SQLite全部表及临时PG public中全部业务表内容摘要，意图调用计数与SDK生成计数均保持不变。测试模型、提取、向量及owner许可为脚本，真实SDK、私有worker、引擎和PG实际执行，不发外部API。

测试在快照前通过单独status夹具等待先前retain的既有LLM metadata缓冲flush完成，快照保留llm_requests等全部表。该排空发生在进度查询之前，产品status和进度查询未增加flush或写入。诊断计数文件由脚本模型调用时更新，查询只读取其计数。

正式桌面命令注册、一般主题Claim发现、所有读取入口、通用语义准确性和独立盲测验收仍有缺口。当前意图实现既有60题诊断56项符合预期，不能由本轮只读接线推导语义达标。
