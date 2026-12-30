# Hindsight 全站界面与中文补译

此补丁适配已经完成中文化及个人偏好接入的控制台 1.4.1。全站使用统一的浅色与深色主题、桌面导航、表面色、排版、表单、弹窗和提示样式。

## 页面清单

| 页面 | 路径或页签 | 检查内容 |
| --- | --- | --- |
| 记忆库首页 | /dashboard | 工作空间导航、智能体分组、独立偏好入口、项目列表、创建弹窗 |
| 文档库目录 | /knowledge-banks | 工作空间导航、目录、列表及空状态 |
| 项目概览 | /banks/{id}?view=home | 侧栏、统计、图表、时间范围 |
| 记忆 | view=data | 世界、经历、观察，列表、详情、编辑弹窗 |
| 页面 | view=pages | 页面列表、心智模型、观察树 |
| 心智模型 | pagesTab=models | 创建与编辑窗口、刷新预算、结构化输出编辑器 |
| 召回与反思 | view=recall、view=reflect | 表单、选项、结果容器及空状态 |
| 文档与会话 | view=documents | 文档列表、会话页签、添加文档弹窗 |
| 实体 | view=entities | 列表、筛选与详情容器 |
| 记忆库配置 | view=profile | 概览、操作、记忆防护、配置、事件回调、审计日志、大模型请求 |
| 文档库详情 | /knowledge-banks/{id} | 首页、文档、搜索、设置、图表及侧栏 |
| Codex 与 DSH 个人偏好 | 两个现有专属路由 | 归属隔离、状态、列表、候选、运行记录和弹窗样式 |
| 全局模型设置 | 首页大模型设置按钮 | 用途分配、动态配置数量、模型库和添加模型弹窗 |
| 通用界面 | 全站 | 登录、加载、空状态、错误、提示、选择器、键盘关闭和焦点 |

项目名称、品牌与模型名称、用户正文、接口地址、标识、代码和 JSON 字段保留原文。预算、事实类型和结构类型只转换显示文字，提交值保持原样。JSON 查看器的项目计数、脚注、复制提示和结构校验错误补齐中文。

## 安装边界

先备份当前构建登记文件、计划涉及的静态文件和待覆盖的发布脚本，再执行预览与安装。

```powershell
python -B dashboard/site_redesign.py --web-root C:/Hindsight/web-ui --dry-run
python -B dashboard/site_redesign.py --web-root C:/Hindsight/web-ui
```

安装器只允许修改构建登记文件、已登记的主题样式及指定前端脚本。它在写入前核对所有输入，验证脚本语法，遇到并发修改时停止，写入失败时回退已写文件，并检查重复执行没有新增变更。

保留现有静态地址以支持运行中的网页服务。安装后使用强制刷新重新加载浏览器缓存。无需重启网页、记忆接口或数据库，不修改后端配置，不启动提取、生成、同步、测试模型或模型列表查询。

后续重新生成控制台构建时，需要在原有中文化与偏好补丁之后重新执行此补丁。发布脚本依赖同目录的 refresh_all.py、site_chinese.py、site_shell.js 和 site_theme.css。

## 验证方法

```powershell
python -B -m unittest discover -s tests -p test_site_redesign.py
python -B -m unittest discover -s tests -p test_site_chinese.py
node --test tests/site-shell.test.cjs

$env:DSH_SITE_TEST_PORT = '9999'
python -B -m unittest discover -s tests -p test_site_design.py
```

浏览器测试需要 Playwright 和 Chrome。所有接口响应使用合成数据，外部连接和未声明的写请求被阻断。它验证真实部署的页面与静态资源，覆盖浅深色、较窄桌面窗口、英文浏览器和旧英文语言设置，以及内部页签、嵌套弹窗、预算和结构类型选项、中文错误和原文保留。此套检查不会验证真实记忆提取或模型生成结果。

如需安装前预览，可将 DSH_SITE_PREVIEW_ROOT 指向网页安装目录。测试会在浏览器内替换计划修改的静态响应，正式文件保持不变。DSH_SITE_SCREENSHOT_DIR 可指定本机截图目录，截图仅用于本机验收。

记忆库目录的根容器使用 min-h-screen，文档库目录使用 min-h-dvh。工作空间的侧栏和顶栏留白同时匹配这两种容器，并限定在 workspace 页面，避免影响项目详情和登录页面。tests/site_geometry.py 校验内容区、标题及切换栏与固定导航的实际边界，同时检查标题的命中位置。隔离测试覆盖直接加载、前端切换、窗口调整、滚动和浅深色主题，桌面宽度覆盖 960、1100、1280、1440 和 1920 像素。真实页面检查也会验证两个目录的布局边界。

## 模型设置更新后的页面可用性

模型设置和工作空间导航共享前端脚本的闭包。更新模型设置时必须保留原有导航及其他独立辅助定义，避免留下引用已不存在组件的调用。test_model_controls_composition.py 覆盖交替更新、重复执行、作用域和损坏脚本校验。

另有显式启用的 test_site_live.py 使用真实本机数据验证首页、文档库、项目概览、记忆列表和两个个人偏好页面。设置 DSH_SITE_LIVE_PORT 后运行该测试，设置 DSH_SITE_LIVE_ROOT 为网页安装目录时，还会在浏览器内预览模型设置重新生成后的脚本。它只允许读取和 summary、list 两种本机查询，阻断其他写请求、外部连接和 WebSocket，不调用提取或模型接口，不输出或保存记忆正文。
