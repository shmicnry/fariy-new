# Fairy · fariy-new

[V24 文件管理与识海](docs/implementation/Fairy-V24-文件管理与识海.md) 按来源、任务进度和识海引用管理文件，兼容既有存储目录，支持查看十个分区的用途和保留依据。

[V23 认知与持续成长](docs/implementation/Fairy-V23-认知与持续成长.md) 让世界知识、当前判断与方法经验相互核对，支持按目标核实视频读数、跨通话与聊天接续提醒，以及查看和撤回方法经验。

[V22 自主认知与经验进化](docs/implementation/Fairy-V22-自主认知与经验进化.md) 为本机只读查询加入按需发现、核实、降级和方法经验。心智识海可查看和忘记方法，通话或系统忙碌时后台按步骤让路。

[V21 认知与履约](docs/implementation/Fairy-V21-认知与履约.md) 在心智识海中显示待续任务、答复核对和简报投递进度。普通纠音默认只用于语音。聊天和通话可复用同一份缺项信息。

[V20 语言与理解](docs/implementation/Fairy-V20-语言与理解.md) 支持按上下文纠正听错的词、跨通话适应说话节奏，并在 iPhone 和 Web 的心智识海中确认、暂停或忘记。

[V19 实时协作与识海](docs/implementation/Fairy-V19-协作与识海.md) 把通话中的观察、确认过的共同经历、待续目标和当前主机连起来。支持按需看、限时陪看、单次查看指定外接镜头、受控桌面协作，以及[视频副本与跨机书目查询](docs/implementation/V19-resources.md)。

[V18 识海觉知](docs/implementation/Fairy-V18-识海觉知.md) 把主人目标、当前能力、环境和任务回执接入心智识海。支持复查定位权限、续办简报，以及在确认城市后组合每日新闻与气温。

[Mac 桌面协作](docs/implementation/Fairy-Mac桌面协作.md) 支持按目标组合跨应用操作、本地观察指定窗口、在语音通话中暂停或改目标。多步操作要先确认整份计划，接管后不会重放旧任务。

[V17 能力与任务执行](docs/implementation/Fairy-V17-能力与任务执行.md) 让 Fairy 在普通对话中核对当前功能、提出安排、根据追问调整时间，并用实际回执说明办理结果。文档列出了需要确认的场景和隔离测试方法。

[V16 自主卡片](docs/implementation/Fairy-V16-自主卡片.md) 支持在 Web 和 iOS 聊天中自动排版、保留样式和撤销调整。可以直接发送「科技简报」，也可以发送「做一张卡片：周末出行」并换行写清单。

[V15 简报与分题调研](docs/implementation/Fairy-V15-简报与分题调研.md) 包含每日订阅、调研复用、本地日线统计和模型选型的聊天示例与使用条件。

[自主成长与知识空间](docs/implementation/Fairy自主成长与知识空间.md) · [Fairy 的家与换机指南](docs/implementation/Fairy的家与换机指南.md) · [本地音视频读取](docs/implementation/本地音视频读取.md)。打开网页管理台的「本机授权 → Fairy 的家」，可授权后端 Mac 自主安排日常、管理个人资料、查看求助和停止活动。

手机与星图：[iPhone 对话与识海星图](docs/implementation/Fairy-iPhone与识海星图-2026-12-02.md)。iPhone 采用深蓝角色对话首页。识海星图属于网页管理后台，在「心智识海」中可切换星图与四层工作台。

识海更新：[四层识海、心光与心流](docs/implementation/Fairy-四层识海与种子工作台-2026-12-02.md)。从当前焦点可以追溯原文、共源记忆及种子线索，并返回对应的对话、目标或练习。

上一轮更新：[回合回执与错题复习报告](docs/implementation/Fairy-小凌设计对照与实现报告-2026-12-02.md)。Web、macOS 和 iPhone 可核对本轮输入、处理、记忆与执行状态。网页学习测验可从固定题错答进入有原文依据的自主复习候选，经主人确认和预算校验后建立目标。

最新设计规范：[Fairy UI 设计语言与交互规范 v1.1](docs/implementation/Fairy-UI设计语言与交互规范-v1.md)，对应本地 Skill：`$fairy-ui-design`。

2026-11-22 盘点：[功能全景与下一步计划（2026-11-22）](docs/implementation/功能全景与下一步计划-2026-11-22.md)。当时的 PostgreSQL 全量回归 **211 passed**；OpenAPI 契约已重新导出，85 路径 / 100 操作与代码完全一致。

2026-11-22 阶段：[全双工语音与对比进化](docs/implementation/全双工与对比进化-2026-11-22.md)。借鉴 Realtime-Venus 的「完成≠送达」工作生命周期与打断/附和区分，借鉴 Harness² 的行为对比与经验账本；WebSocket 全双工语音会话、后台委派播报、进化对比标签与经验教训已上线。

上一阶段：[模型测验草稿与人工确认](docs/implementation/模型测验草稿与人工确认.md)。本地 Ollama 可生成候选题，但必须由所有者核对、修改和确认后才可执行。

上一阶段：[云费用预算与原生图标](docs/implementation/云费用预算与原生图标.md)。云模型支持 Token 单价、派发前预留、实际结算和每日金额硬上限；iOS、iPad、macOS 与 PWA 已使用重新生成的无透明 Fairy 图标。

上一阶段：[备份健康、扫描 PDF 与来源白名单](docs/implementation/备份健康、扫描PDF与来源白名单.md)。备份会执行自动恢复演练，扫描 PDF 支持逐页 Vision OCR，网页来源支持域名白名单和版本差异摘要。

上一阶段：[PostgreSQL 单一数据库迁移](docs/implementation/PostgreSQL单一数据库迁移.md)。本机、API、worker、测试与备份已全部切换到 PostgreSQL 16，SQLite 运行支持和旧数据文件已移除。

上一阶段：[来源周期检查与 Xcode App 骨架](docs/implementation/来源周期检查与Xcode-App骨架.md)。网页来源支持计划检查、每日网络上限和失败退避；SwiftUI Package 已补齐可构建的 macOS/iOS App target、Info.plist 与 entitlements。

上一阶段：[网页来源版本刷新](docs/implementation/网页来源版本刷新.md)。网页内容变化会创建新来源与课程，失效旧来源及派生记忆；未变化和失败都有独立审计状态。

上一阶段：[自主执行账本与表单保稿](docs/implementation/自主执行账本与表单保稿.md)。自主目标现支持启动、暂停、继续、完成结算、取消释放和无上限时间自动停机；Web 与 SwiftUI 已同步。

最新全量审计：[P3–P5 缺漏审计与修复](docs/implementation/P3-P5缺漏审计与修复.md)。修复技能调用状态未持久化、自主页覆盖 Mac 授权、原生请求超时、PWA 离线回退、配置边界、Compose 端口和 CI PostgreSQL 缺口；加入执行账本、来源刷新、周期检查、OCR、备份演练、费用预算、模型草稿与允许目录内受控文件创建后，PostgreSQL 全量回归 **142 passed**。

最新审计：[P2缺漏审计与修复](docs/implementation/P2审计修复.md)。修复文件幂等、学习结论撤销、精确最终依据、来源失效、测验取消和撤回入口等问题；最终在隔离 Postgres 16 上 **108 项回归全部通过**。

最新P2：[学习、来源与世界知识闭环](docs/implementation/P2学习与世界知识.md)。新增链接登记、来源复核、带出处的知识主张、练习评分和效果记录；真实公网采集在当前DNS环境下受阻，详见限制。

最新进展：[P1可靠性收尾与P2文件学习启动](docs/implementation/P1收尾与P2启动.md)。学习中心现支持TXT/Markdown文件、带位置的阅读分块、断点续读和带出处的练习；数据库新增版本迁移与备份恢复命令。

Fairy 0.3 实现 **Ollama 本地主模型 + 可配置云副模型 + 可审阅记忆 + 学习与世界知识 + 技能/Mac + iPhone/Mac 界面 + 自主预算与隔离进化实验**。当前版本还增加了 macOS 常驻 worker/API、全页面 SSE 更新、通知中心、本地 TTS/OCR、Mac 权限探测与居家动作桥接组件和 SwiftUI 操作页面。

## V4.1 三端交付

iPhone 使用对话、收件箱、资料库三个标签；连接与通知设置从资料库右上角进入。收件箱按待处理、提醒和历史分区，资料库提供文件互传、记忆原文、课程和关键词检索。Mac 侧栏的「文件互传」与手机复用收发组件。网页管理操作从「设备与连接」进入。服务端接受非空且不超过 1 MiB 的文件，元数据保存在 PostgreSQL，正文按 SHA-256 放入数据根的 transfers 目录。完整恢复需要同时备份该目录与数据库。

Mac 的全局桌宠允许和本机可见分别控制。私有人物图层仅在本机打包时加入，公共代码使用 Fairy 图标作为缺省形象。运行 `scripts/package_macos.sh /path/to/Fairy.dmg` 生成 ad hoc 签名的 Apple Silicon 本机包。

## 当前可以做什么

- 先调用本机 Ollama 原生 `/api/chat`。本地明确表示能力/知识不足，或发生已配置的技术故障时，最多调用一次云副模型。
- 在「模型与路由」切换已安装的本地模型，配置兼容 Chat Completions 的云地址、模型、密钥、升级条件及每日请求次数。
- 云端可配置输入/输出 Token 单价和每日金额上限；派发前预留，完成后结算，缺少 usage 时保守计费。
- 每轮可选择自动路由、仅本机、先本机再请副模型协助。云端默认只收到当前问题；额外发送本轮检索到的已确认记忆需要明确选择。
- 对话生成有逐字出处的记忆提案；确认后才参与长期召回。支持拒绝、查看来源、纠正、版本记录及遗忘。记忆保留逐字原文，同时标明主体和第三人称事实；明确的饮品偏好问句只依据对应主体的已确认记录回答。
- 纠正会屏蔽相关旧对话来源；来源变化或取消后，旧模型结果不能提交，也不能继续发往云端。
- 投喂 TXT/Markdown/PDF/DOCX，按页或段落保留出处，扫描 PDF 可逐页 OCR；网页来源提供域名白名单、版本差异、每日网络上限和失败退避。
- 技能安装、限时授权、启用和停用分离；Mac 桥可读取状态、应用和允许目录，并可在四层条件满足时启动允许列表中的应用。
- 管理界面接收 SSE 事件并更新相关页面；小表单有未提交内容时会保留草稿并显示刷新提示。
- 通知中心保存后台更新、审批和提醒；浏览器授权后可在页面后台显示系统通知。
- macOS 使用 `/usr/bin/say` 提供本地 TTS；配置 Whisper CLI 与模型后可使用本地 ASR。
- macOS Vision helper 可对用户明确上传的图片做 OCR，并报告真实辅助功能/屏幕录制权限状态。
- iPhone 可安装为 PWA；SwiftUI 页面可操作记忆、课程、审批、技能和自主候选，并提供设备本地通知与朗读。
- 自主候选受每日分钟和候选数量硬预算；接受后的目标可启动、暂停、完成或取消，达到预留时间后自动暂停；隔离进化实验不会自动修改运行版本。

**居家活动默认关闭。** 确认设备后，可在已授权应用中执行指定按键和单窗口文字识别。辅助功能和屏幕录制仍需用户在后端 Mac 授权。主动消息可进入聊天，手机推送另需有效的 APNs 配置和设备注册。

## 在这台 Mac 上运行

Python 3.11+，从仓库根目录执行：

```sh
brew services start postgresql@16
createdb fairy
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.lock
python -m pip install -e '.[test]'
export FAIRY_OLLAMA_MODEL='qwen3:4b'
export FAIRY_DATABASE_URL="postgresql+psycopg://$USER@127.0.0.1:5432/fairy"
FAIRY_TOKEN='替换为你自己生成的足够长的随机令牌' scripts/start_local_api.sh
```

Ollama 应已启动，且模型已经安装。本次在你的机器上使用已有 `qwen3:4b` 完成真实验收，没有下载新模型。

打开 `http://127.0.0.1:8010`，输入同一 `FAIRY_TOKEN` 连接。令牌只在页面内存保存，刷新后需重新连接。主模型默认地址为 `http://127.0.0.1:11434`。`.env.example` 是说明文件，程序不自动读取它。

打开「模型与路由」，点击「检测本机模型」，选择模型并保存。模型配置保存在 SQL；环境变量仅用于首次建立配置，之后在后台更新，防止重启覆盖已保存的配置。

### 配置云副模型

1. 在「模型与路由」填写 HTTPS 接口根地址，例如服务商的 `/v1` 根地址、模型名和密钥。当前适配 `/chat/completions`、`max_tokens` 和普通文本响应。
2. 选择允许发送的内容、升级条件和每日请求上限。
3. 开启「允许本地能力不足或故障时调用云副模型」并保存。

密钥不写入 SQL、不返回给页面、不进入事件日志；本机凭证文件权限为 `0600`，目录为 `0700`，位于 `FAIRY_STATE_DIR/credentials`。当前为私有文件存储，尚未使用后端 Keychain，也不提供文件内容加密。更换接口地址需要重新提供密钥，避免把旧密钥发送到新地址。

也可用 `FAIRY_CLOUD_BASE_URL`、`FAIRY_CLOUD_MODEL` 初始化云配置，并通过与该地址绑定的 `FAIRY_CLOUD_API_KEY` 提供环境密钥。界面不回显环境密钥，清除它需要修改启动环境并重启。云模型默认关闭，填好配置后再开启。

当前没有真实云凭证，因此云端路由通过可控 HTTP 服务测试；没有发出付费云请求。模型自报“需要帮助”是升级信号，不能证明回答正确；需要实时数据时，云模型也不会凭空获得联网工具。用户要求补充信息和明确拒绝不会自动升级。

## Mac、iPhone 与 PWA

「Mac 操作」页可配置应用与目录允许范围。`mac_execute` 只有在至少一个允许应用存在时才能开启；开启后仍需要安装并限时授权 `Mac 启动允许应用` 技能，返回结果明确标为“窗口未验证”。`mac_file_write` 与目录范围同时开启后，可逐次授权 `Mac 创建允许文件`，仅在允许目录内创建 `0600` 新文件，不覆盖已有文件，并回读字节与 SHA-256。常规技能不接受任意命令行、输入和屏幕采集。独立的居家动作接口只接受限定动作，每步复核权限和目标。

管理网页已是可安装 PWA。iPhone 本地用 Safari 连接可信 HTTPS 地址后，可通过“添加到主屏幕”使用页头菜单、44pt 控件、毛玻璃和安全区布局。Service Worker 只缓存静态外壳，不缓存 `/v2/` API 数据。

默认 API 只接受回环 Host。物理 iPhone 接入时，应通过可信 HTTPS 反代或 Tailscale Serve，并同时设置：

```sh
export FAIRY_ALLOW_LAN=1
export FAIRY_ALLOWED_HOSTS='你的精确HTTPS主机名'
```

只监听可信私有网络，不应把 `0.0.0.0:8010` 明文暴露到公网。原生 SwiftUI 页面的地址栏可填写该 HTTPS 地址，登录密码保存到 Keychain。

### 体验记忆闭环

1. 在「对话」输入“请记住，我喜欢喝茉莉花茶。”
2. 打开「记忆审阅」，查看原文，再点击「确认记住」。
3. 回到对话询问“我喜欢喝什么？”
4. 在记忆页纠正为“我现在喜欢喝温水。”并填写原因；查看版本记录，再次询问。
5. 遗忘该记忆后，当前条目和版本不再召回，相关旧来源从后续上下文屏蔽。

纠正保留历史，遗忘清除对应记忆版本；原始材料/对话证据保留供手动查看。需要删除来源时使用来源删除 API，会级联失效其派生内容。不保证清除 PostgreSQL 物理页、已有备份或供应商副本。

## macOS 数据目录与网页登录

在 DMG 打开「安装 Fairy 服务」，首次安装会让你选择数据文件夹。也可以在本机运行：

```sh
/opt/homebrew/bin/python3.12 scripts/fairy_local.py install --data-folder /Volumes/FastStorage/Fairy
```

安装器需要 Homebrew Python 3.12 和 PostgreSQL 16。这个兼容旧布局的示例使用 `/Volumes/FastStorage/Fairy/fairy-data-v1`。运行 `python3 scripts/fairy_local.py data-root` 可核对当前绑定。代码、虚拟环境、数据库套接字、服务日志及 API 管理凭据使用本机目录。

V1 布局中，数据库、状态、身份形象与音色、语音模型、文件中心、传输文件及备份分别存放在数据根的 `database`、`state`、`identity`、`models`、`files`、`transfers`、`backups`。Ollama 的权重位置由运行 `ollama serve` 的进程决定。如果使用专用 Ollama 服务，可在该服务启动配置中将 `OLLAMA_MODELS` 指向数据根的 `models/ollama`。既有权重需在停写、复制并校验后切换。共享 Ollama 实例应先确认其他调用方的模型需求。

本机所有者对话从数据根的 `identity/persona.yaml` 读取已确认的人设（`status: confirmed`）。维护这个文件即可更新说话方式；读取器识别原版的单行身份字段、性格种子、语气和简单列表。旧版资料位于所选目录的 `orchestrator/identity`。旧后端还通过 `orchestrator/code/persona_profile.py` 定义了气质、音乐喜好、闲聊和工作风格。已核实的四项文本可保存在数据根的 `identity/dialogue-profile.json`，随主档一起读取。首次沿用旧设定时，应核对并保全原件。人格资料仅供本机模型使用。已确认的个人偏好和经历由 PostgreSQL 保存，涉及 Fairy 本人时按记忆主体区分。

同目录升级沿用原数据。另选目录迁移时，安装器预估容量、停止 Fairy 写入服务、导出并恢复数据库、核对表记录数，对复制的普通文件逐一核对 SHA-256，再切换绑定。原数据保留。已绑定的外置盘离线时请接回原盘；服务启动会核对挂载、卷 UUID（升级旧绑定后记录）和数据标识。

主人可以用 Fairy、已确认的人设名称或自定义称呼发起提醒。自定义称呼可写入数据根的 `identity/aliases.json`，例如 `["小晴"]`，最多 32 个名称，文件不超过 4 KiB。推荐在称呼后加逗号，例如「小晴，明天七点喊我起床」。此文件只供本机匹配，请随身份目录备份，不要提交到代码仓库。聊天回执确认提醒时间，系统闹钟或本地通知是否已安排以手机显示为准。

语音转写中常见的同音称呼可以单独放在同目录的 `voice-aliases.json`，格式和大小限制相同。只在语音输入时匹配，不改原始转写。文字和语音都能触发卡片。普通短对话由本机模型选择文字或语音，尊重明确的文字或语音请求。提醒和待办默认用文字，方便核对。

- 「帮我添加一条待办，明天下午三点提醒我交报告」创建定时待办。「待办，买菜」只记事项，在同一话题紧接着说「明早七点提醒我」即可补时间。
- 创建定时事项时，聊天只确认时间。iOS 同时回读系统闹钟或通知状态，未到点的事项可在收件箱管理。到点后，后台向原来可见的主人会话投递一条操作卡，不占用自主联系次数。通过管理页创建的事项、来源已隐藏或删除的事项仍按原有通知方式处理，不会另开会话。无时间的待办可以直接在聊天中管理。
- 到点只标记已提醒，等待你确认完成。在 iOS 点「再睡 10 分钟」或「10 分钟后」可直接延后，长按可选择其他间隔或取消。延后会撤掉旧按钮，到新时间再发。旧版未启用通知的待办不会补发。跨设备修改后，让手机联网同步最新状态。普通通知、系统闹钟和服务器收件箱各有自己的送达条件。
- 「帮我记一下，车停在负二层西区」保存便笺，可查询和归档。「这条先给我确认再保存，快递柜在北门」只发出确认卡。主人五分钟内核对内容并批准一次后，站内笔记与关联便笺在同一事务中保存。拒绝、过期或只在聊天里说“同意”都不会代为批准。便笺正文按原文保存，其中的链接和指令不会触发浏览或执行。
- 「我明天下午三点得去交报告」可自动记成定时待办，「我得记得带充电器」只记事项。仅解析主人在当前聊天发出的文字与语音转写。紧接单张到期卡，可说「做完了」「我起床了」「十分钟后再提醒我」等。连续多张到期时请点对应卡片。说「知道了」不会勾掉待办。
- 「明天八点半我要出发去科技园」会让 Fairy 建议按早上 08:30 出发，提前半小时在 08:00 提醒。紧接着问「你不应该帮我建个提醒吗」会保留行程。回复「好的」采用提前建议，也可以明确选 08:30 或 20:30 在出发时提醒。回复「不用」取消本次建议。
- 开启主动联系和公开新闻阅读后，可发「以后每天9点给我发新闻简报」。北京时间 09:00 起两小时内，有新报道且空闲时才会发到当前话题，受静默和联系额度限制。可发「查看每日简报」或「取消每日简报」管理订阅。
- 「记下妈妈的生日，5月20日」可设置年度纪念日，日期按公历。生日默认每年，普通纪念日默认一次，可以明确说「每年」或「只提醒这一次」。没说时间时默认当地 09:00，含糊时追问。2 月 29 日跳到下一个闰日。已到期的年度卡可确认本次，即使未确认，下一次仍会按计划投递。新纪念日只走定时投递，旧记录保留原有问候规则。
- 后端用主人凭据读写卡片、笔记和审批。普通卡没有执行权限，事项确认只支持保存站内笔记。手动创建提醒、纪念日必须给带时区的时间。年度计划还接受 IANA 时区 timezone 和布尔值 repeat_yearly。便笺和卡片查询回执不作为后续模型的近期对话内容。
- `POST /v2/cards/{id}/respond` 接收当前版本 revision 和 action（complete、snooze、cancel、acknowledge）。acknowledge 用于便笺归档或已到期的纪念日确认。仅 snooze 需传 minutes，取值 1 到 1440。请求需要主人凭据和 Idempotency-Key。版本冲突时刷新卡片，避免覆盖其他设备已确认的决定。

每日 `backups/fairy-*.dump` 和恢复演练覆盖 PostgreSQL 数据。完整的文件级备份还应包含数据根的其他业务目录，特别是 `files`、`transfers`、`identity`、`state` 和 `models`。

安装完成后访问 `http://127.0.0.1:8010/`。首次安装在服务终端中设置密码，浏览器和原生客户端都使用此密码连接。浏览器刷新保留会话，原生客户端将密码存入钥匙串。「设备与连接」显示当前数据目录。服务只监听本机。受信的旧设备与命令行自动化仍可走兼容 API，网页和原生客户端都使用密码。浏览器验收脚本使用环境变量 `FAIRY_PASSWORD`。

### V12 存储迁移

旧数据盘仍按原绑定启动。选择 V12 时，指定一个独立的现有父目录，目标为该目录下新的 `Fairy`。不要把目标放进原工程、数据库目录或 Git 仓库。保留旧工程及原数据盘，先做独立备份，再在空闲时段执行迁移。以下示例假定已准备好父目录。

```sh
python3 scripts/fairy_local.py plan-v12 --data-folder "/Volumes/FastStorage/Fairy-V12"
python3 scripts/fairy_local.py install --v12 --data-folder "/Volumes/FastStorage/Fairy-V12"
python3 scripts/fairy_local.py data-root
python3 scripts/fairy_local.py state-dir
```

第一行只读核对源文件、目录冲突和目标。文件量不含运行中的数据库。第二行会停服，在暂存目录复制文件、校验 SHA-256、导出并恢复 PostgreSQL，核对各表数量、源文件清单与原盘标识后切换。请暂停外部应用对旧目录的写入。若服务启动失败，安装器尝试还原旧绑定、运行副本和启动项，把已发布的失败副本隔离在同级 `.fairy-failed-*`。如某个旧服务也启动失败，终端会列出相应服务。成功切换后旧数据不会同步更新，回退前需先保护新增内容。

| V12 位置 | 用途 |
| --- | --- |
| `manifest.json`、`README.md`、`.fairy-storage` | 版本、中文说明和绑定标记，请保留 |
| `storage/database`、`storage/state`、`storage/files` | 数据库、运行状态和文件中心 |
| `identity`、`models`、`integrations` | 人设原件、头像音色、模型和本机集成 |
| `resources/{library,documents,music,videos}/{life,work,research}` | 依次为书房、文档、音乐、视频，每类按生活、工作和研究分区 |
| `knowledge/{life,work,research}` | 各空间知识摘要。课程等非空间摘要另存于 `knowledge/current.json` |
| `profile`、`memory`、`interests`、`experiences` | 档案、可展示的已确认记忆、兴趣和经历 |
| `settings`、`skills`、`learning`、`requests` | 设置、技能、学习成果和求助 |
| `transfers`、`workspace`、`backups` | 传输文件、工作区和本机备份 |

界面保留中文。资料可使用中文文件名。系统迁移保留旧的资源编号，不要自行改空间名或整体拖动分类。在 `life` 下不要再建旧的「工作空间」「研究空间」一级目录，这两个名称会被跳过。请通过管理台修改知识与设置，自动生成的 `current.json` 仅用于查看，完整记录保存在数据库。

**跨机备份**　使用服务的 Python 运行 `scripts/fairy_home.py export <新备份目录>`，离线保存返回的 SHA-256。用 `verify <备份目录> --sha256 <摘要>` 校验，用 `restore <备份目录> <空的父目录> --sha256 <摘要>` 恢复到未绑定的新目录。V12 包为格式 2，旧版包继续用格式 1。恢复过程不会切换服务。备份之后若发生撤回，请结合 `export-revocations` 的撤回清单及摘要恢复。跨机包包含数据库和可迁移资料，排除本机状态目录、隐藏项、外部集成及 MLX 虚拟环境。换机需重新配置本机密钥和运行环境。备份未加密，请妥善保管。

**旧工程归档**　`python3 scripts/fairy_archive.py <旧工程目录>` 默认只读盘点。显式增加 `--archive` 才会复制到同级 `Fairy-Archive/<版本>/legacy`，再用 `python3 scripts/fairy_archive.py <版本目录> --verify <摘要>` 复核。只复制清单允许的历史代码、文档和媒体。跳过 .git、运行数据和可识别的凭据等，保留原件，不执行脚本。清单中的 `in_v1` 仅表示指定范围内的内容摘要相同。归档未加密，筛选不保证覆盖所有私人信息，不能用归档结果决定删除原件。

## 开发部署的独立 API 和学习 worker

macOS 用户级 LaunchAgent 使用独立运行副本和共享状态目录，避免后台进程受 `Documents` 目录 TCC 限制：

```sh
scripts/fairy_worker_service.sh install
scripts/fairy_api_service.sh install
scripts/fairy_backup_service.sh install
```

安装后：

- API：`http://127.0.0.1:8010`
- API owner token：`$HOME/Library/Application Support/Fairy/api-token`
- 本机状态与凭证目录：`$HOME/Library/Application Support/Fairy/state`
- 数据库：本机 PostgreSQL `fairy`
- 运行副本：`$HOME/Library/Application Support/Fairy/worker-runtime`
- 日志：`$HOME/Library/Logs/Fairy`

服务和 token 文件不包含在 Git 中。常用命令：

```sh
scripts/fairy_worker_service.sh status
scripts/fairy_worker_service.sh logs
scripts/fairy_worker_service.sh restart
scripts/fairy_api_service.sh status
scripts/fairy_api_service.sh logs
scripts/fairy_api_service.sh restart
scripts/fairy_backup_service.sh run
scripts/fairy_backup_service.sh status
```

worker 具有单实例锁、心跳、异常退避和 SIGTERM 停止处理。API 界面在「运行总览」显示真实心跳。

文字材料经过提取式阅读进入待验证，所有者填写练习证据后确认；形成的习得知识没有执行权限。自主预算使用 Mac 本地日期，记录预留、执行秒数和结算；每日设置不能降到当前已预留和已执行时间以下。

## 验证

```sh
export FAIRY_TEST_POSTGRES_URL="postgresql+psycopg://$USER@127.0.0.1:5432/postgres"
python -m pytest -q
python scripts/export_contract.py
# 显式运行真实本机模型验收；使用临时数据库和合成资料，不调用云端：
python scripts/acceptance_ollama.py
```

P1 基线 **62 项回归通过**；加入常驻服务、同步、语音、OCR、语义检索、原生操作、P3–P5 缺漏修复、自主执行账本、来源版本刷新、周期检查、PostgreSQL 单一库、备份恢复演练、扫描 PDF、云费用预算、模型草稿与受控文件创建后，在 PostgreSQL 16 上 **142 项全部通过，0 skipped**。真实浏览器和本机 Ollama 闭环分别保留在报告中：

- [P1 实施与验证记录](docs/implementation/P1-模型与记忆闭环.md)
- [Ollama 实测结果](docs/implementation/p1-ollama-acceptance.json)
- [浏览器实测结果](docs/implementation/p1-browser-results.json)
- [P1 运行截图](docs/implementation/screenshots/p1/)
- [P3–P5 纵切记录](docs/implementation/P3-P5-纵切交付与验证.md)
- [P3–P5 缺漏审计与修复](docs/implementation/P3-P5缺漏审计与修复.md)
- [自主执行账本与表单保稿](docs/implementation/自主执行账本与表单保稿.md)
- [网页来源版本刷新](docs/implementation/网页来源版本刷新.md)
- [来源周期检查与 Xcode App 骨架](docs/implementation/来源周期检查与Xcode-App骨架.md)
- [PostgreSQL 单一数据库迁移](docs/implementation/PostgreSQL单一数据库迁移.md)
- [备份健康、扫描 PDF 与来源白名单](docs/implementation/备份健康、扫描PDF与来源白名单.md)
- [云费用预算与原生图标](docs/implementation/云费用预算与原生图标.md)
- [模型测验草稿与人工确认](docs/implementation/模型测验草稿与人工确认.md)
- [P3–P5 浏览器结果](docs/implementation/p3-p5-browser-results.json)
- [UI 控件审查与优化](docs/implementation/UI控件审查与优化.md)
- [Fairy UI 设计语言与交互规范 v1.1](docs/implementation/Fairy-UI设计语言与交互规范-v1.md)
- [fairy-ui-design Skill](.agents/skills/fairy-ui-design/SKILL.md)
- [UI 交互语言浏览器结果](docs/implementation/ui-language-browser-results.json)
- [UI 控件浏览器审计结果](docs/implementation/ui-audit-browser-results.json)
- [运行底座与自主能力增强](docs/implementation/运行底座与自主能力增强.md)
- [SSE 同步与通知浏览器结果](docs/implementation/sync-notifications-browser-results.json)
- [OCR 与本地语音浏览器结果](docs/implementation/ocr-voice-browser-results.json)
- [bge-m3 语义检索浏览器结果](docs/implementation/semantic-retrieval-browser-results.json)
- [通知中心截图](docs/implementation/screenshots/notification-center.png)
- [P3 Mac 页面截图](docs/implementation/screenshots/p3-mac-desktop.png)
- [P5 自主与进化截图](docs/implementation/screenshots/p5-autonomy-desktop.png)
- [iPhone PWA 截图](docs/implementation/screenshots/p4-iphone-layout.png)

云端请求预留在调用日志中，每个回合的每个阶段只派发一次。失败和超时也计入每日次数，超时费用为未知，不自动重试。重启时过期请求标记为结果未知；未过期的 pending 可以在对话或识海页中断。每日次数上限不是金额硬上限。

从 `apps/ios/FairyApp` 可运行 `swift build`，也可直接构建 `FairyApp.xcodeproj` 的 macOS/iOS Simulator App target；工程已包含显式 Info.plist、iOS entitlements 与 macOS App Sandbox 网络权限。尚缺开发者团队签名、APNs、真机推送和媒体验收。

GitHub Actions 已全绿（仓库改为 public 后 runner 正常分配；CI 固定 ubuntu-24.04 对齐本地 PostgreSQL 16 客户端，180 项测试与契约导出在云端全部通过）。`compose.yaml` 是已有 Postgres/API/worker 模板，本轮未运行容器验收；Postgres在P1收尾时已通过独立实例回归。Ollama 回环连接目前按宿主进程部署，容器不能把其自身的 `127.0.0.1` 当作宿主 Mac。

## 工程与资料

```text
server/fairy/        领域服务、记忆/学习、模型、技能、Mac 桥、自主预算、进化实验、API、worker
apps/web/            管理端、iPhone PWA、记忆/学习/技能/Mac/自主页面和 SSE
apps/ios/FairyApp/   macOS/iOS SwiftUI Package、Keychain、真实 API 页面
apps/mac-bridge/     Mac 探测、居家动作、受限应用启动与受控文件创建边界
contracts/           从代码生成的实际 OpenAPI
scripts/             契约导出、隔离的真实模型/浏览器验收
tests/              自动回归
docs/reference/     原始 v4.2 设计、Word、原型、截图、流程图、示例
docs/implementation/ v4.3 方案、P1 最新交付与运行证据
```

原始资料中的命令与部署建议仅作设计输入。仓库保持私有，未替你选择开源许可证。当前服务是本机单所有者模型，没有公网多用户认证。

### Compose 网页密码

启动 Compose 的 API 后，运行 `docker compose exec api python -m fairy.web_login /app/var/web-password.json` 交互设置密码。密码文件保存在已有的 fairy_state 卷中。再次启动沿用该文件，主动更换密码可加 `--replace`。

### 本机搜索、肖像和专属音色

在已选数据根的 `integrations/searxng.port` 填本机 SearXNG 的回环端口（须启用 JSON 格式）。网页端在「世界模型 → 来源管理」提交联网搜索；对话工具提供直达入口。在 iPhone 对话里发送“联网查 SwiftUI 文档”，Fairy 会在本机整理 SearXNG 的搜索结果，并附上支持回答的来源。“鄂尔多斯的天气”和“帮我查上海今天天气”等城市天气问题使用 Open-Meteo 的地名及逐日预报接口，仅查询公开城市和城市坐标，按当地日期给出状况和气温范围。天气查询缺少城市时，Fairy 会在当前话题中询问城市。通用查询在本机提取公开关键词；历史对话、记忆和附件不会附在发往搜索引擎的请求中。

主人在文字聊天里发送抖音作品并要求查看时，Fairy 先按居家主机、抖音活动、生活空间聊天检索和来源域名策略读取公开文字。只接受一个官方 HTTPS 作品链接，短链最多映射一次。开通桌面操作和 Mac 应用启动并允许 Google Chrome 后，单发作品链接或标准分享口令也会触发尝试。明确说「不要打开」、转述他人问题或包含多条链接时不会自动查看。

可选的浏览器组件使用后端 Mac 上的 Google Chrome 和 /opt/homebrew/bin/node。请在服务账号的 `~/Library/Application Support/Fairy/browser-runtime` 中用 `npm install --save-exact --ignore-scripts playwright-core@1.66.0` 准备依赖。每次创建独立静音会话，只检查对应作品的播放器或明确标记的可见封面。遇到登录、验证或作品不符会停下。没有可识别的画面时，答复会标注公开文字或分享文案的来源。最多取一张图片供本机回环地址的 Ollama 识别，沿用 FAIRY_CAMERA_MODEL 或 qwen3-vl:4b-instruct。没有声音分析，不使用个人浏览器配置，不保存截图、导入知识库或自动登录、点赞、评论。可在 Mac 授权中移除 Chrome 停用此路径。


「你能学习唱歌吗」会说明当前的学习和语音能力。开启学习与反思后，可明确说「你去学一下唱歌」，或者在同一话题里紧接着说「你去学一下」。后台从已有本机文本中检索相关知识，不能通过这条指令训练歌声或按曲谱演唱。

将原肖像放入 `identity/avatar/portrait.png`。参考录音和逐字稿位于 `identity/voice/reference.wav` 和 `reference.txt`，Qwen3-TTS MLX Base 权重放入 `models/fairy-tts`，包含 MLX Audio 的本机 Python 环境位于 `models/mlx-env`。这些私有资源由所选数据根承载。配置参考音后，语音服务使用可复用的本机模型进程；资源缺失会返回具体错误。未配置参考音的安装可以使用原有 macOS 系统语音。

### iOS 移动工作区

移动端沿用现有的登录、会话 Cookie、设备吊销与本地模型设置。安装新版 API 并重启后，数据库会在事务中为既有对话建立可检索的消息索引。升级前请使用项目的备份流程。新版原生客户端访问 `/v2`；同一 REST API 也挂载在 `/api/v1`。

- 文件中心默认开放 `$FAIRY_DATA_ROOT/files`（V12 为 `$FAIRY_DATA_ROOT/storage/files`），未设置数据目录时使用状态目录下的 `files`。可用 `FAIRY_FILES_ROOT` 指向专门授权的目录。上传、预览和下载使用同一文件路径，支持 HTTP Range。
- 主人在 iPhone 的「文件 → 选择目录 → 选择 Mac 文件夹」中，可以从后台 Mac 的个人文件夹或已挂载磁盘逐层进入目标目录，点「使用这个文件夹」后即可预览、下载和上传。选择记录存放在默认共享目录内。更换目录后，原先的额外共享路径失效，Fairy 默认共享目录仍可使用。Mac 对所选目录的读写权限同样适用于手机。
- 会话列表、搜索和逐页回放位于 `/v2/sessions`。旧客户端的对话仍可在「历史对话」查看。发送文档或图片时，支持的文档摘录或图片数据随请求交给已配置的本地模型。图片理解依赖支持视觉输入的模型。
- `/v2/notifications` 返回后台任务异常、待确认操作与到期提醒，`/v2/health` 返回主机资源及工作进程状态。两者均需登录。
- 语音识别与播报使用现有本地 ASR/TTS 服务。视频入口可通过 `FAIRY_VIDEO_ROOM_URL` 指向自建的 HTTPS 数字人通话页面。该页面负责 WebRTC 媒体和字幕，按自身要求鉴权；App 独立加载它，不向房间转交 Fairy 密码。未配置时用户可切换到语音。
