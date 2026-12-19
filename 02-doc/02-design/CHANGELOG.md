# 未发布 (2026年12月15日)

## 去二进制：移除 Run.exe，改为纯源码部署

`06-src/Run.exe` 是上游带来的 10 KB .NET 启动器，做三件事：查 Python/pip、
`pip install` 依赖、拉起 Web 配置页。它有两个问题：一是 **`pip install` 打在系统
Python 上**，与仓库的 `.venv` 并列出两套依赖；二是 `06-src/__init__.py` 里那句
`subprocess.call(Run.exe)` 让「import 本目录」带有装依赖、起服务的副作用。
bot 侧本来就不经过它——`config_editor.py` 的 `/start_bot` 一直优先用
`[sys.executable, bot.py]`，`bot.exe` 只是不存在的 fallback。

排查过程中一度以为「venv 与系统 Python 各起了一套 webui + bot」，实为测量假象，已用
`psutil` 逐条核实并否定：`.venv\Scripts\python.exe` 是重定向壳，每次启动都会留下
「壳进程（路径在 `.venv`）+ 实际解释器进程（镜像路径是基 Python）」一对，两者 argv 相同、
父子相连，而 worker 的 `memory_maps` 全部指向 `.venv\Lib\site-packages`。
判据：看 `psutil.Process().exe()` 或已加载模块路径，不能看进程数量与命令行里的解释器路径。
结论是**本机始终只有一套 webui + 一套 bot 在跑**，不存在双实例重复回复。

- 删除 `06-src/Run.exe`、`06-src/__init__.py`（后者整份内容就是这个启动壳）。
- 新增 `setup_env.bat`：仓库根建 `.venv` + 按 `requirements.txt` 装依赖，四步自检
  （宿主 Python 是否 64 位 3.9+ / venv / pip / import），可重复执行、不碰系统 Python。
  脚本内容保持纯 ASCII——cmd.exe 会错解 .bat 里的非 ASCII 字节。
- `start_webui.bat`、`一键启动.bat`、`restart_webui.ps1` 的硬编码 `E:\01-CC\...`
  改为按脚本自身所在目录推导（`%~dp0` / `$PSScriptRoot`），整目录可搬迁。
- `MANIFEST.in`：不再打包 exe 与启动壳，改为收录这四个启动/维护脚本，
  sdist 的「一键」职责由 Run.exe 移交 `setup_env.bat`。
- `readme.md`：快速上手改写为 setup_env → 一键启动 → Start Bot 的源码流程，
  并说明 `pip install wechatbot-new` 后 `wechatbot` / `wechatbot-webui` 两个入口等效。
- 免安装离线包不受影响：它走自己的 `start.bat` + 嵌入式 Python，从来不依赖 Run.exe。

## 打包收口：出厂包不再夹带打包机的运行态

顺手审计了构建产物（临时 setuptools 环境实测 `build_sdist` / `build_wheel`），
发现与 Run.exe 无关的老问题：从脏工作副本构建时，包内会带进

- 8 个 `06-src/plugins/whisper-stt/data/voice/*.silk` —— **文件名就是 wxid / 群号**，
  等于把收到的语音消息发给下游用户；
- 12 个 `plugins/*/data/*.json`、5 个 `plugins/*/logs/plugin.log`、3 个 `state.json`；
- 12 个 `__pycache__/*.pyc` 二进制。

根因是 `[tool.setuptools.packages.find]` 的 `namespaces` 默认为 `true`：`plugins.news.data`、
`plugins/__pycache__` 这类目录会被发现成「包」，再叠加 `package-data "*" = ["*", "*/*", "*/*/*", "*/*/*/*"]`
的四层通配，整棵运行态子树就被兜进了 wheel。只加 `exclude-package-data` 挡不住（深度基准对不上），
必须在**发现阶段**排除。

- `pyproject.toml`：`packages.find.exclude = ["*.data", "*.data.*", "*.logs", "*.logs.*", "*.__pycache__", "*.dist-info"]`；
  `package-data` 通配由四层收到两层；新增 `exclude-package-data` 兜住扩展名。
- `MANIFEST.in`：`global-exclude` + `prune` 同套规则，管住 sdist。
- 实测（对比改动前后完整清单）：**wheel 99 → 68 项，运行态泄漏 31 → 0；sdist 161 → 109，
  泄漏 46 → 2**（剩下两项是 sdist 正常的 `wechatbot_new.egg-info` 元数据）。
  合法内容零误删：emoji 23、prompts 4、templates 3、static 6、五个插件的 `main.py` /
  `plugin.json` / `requirements.txt` 全在。
- 注意：从干净 checkout 构建本来就没这些文件（`data/`、`05-log/` 均已 gitignore），
  这次收口保护的是**直接从工作副本打包**这条路径。

遗留：系统 Python（`%LOCALAPPDATA%\Programs\Python\Python312`）里那份由旧 Run.exe
装进去的 `wechatauto-replica` 等包仍在。它不参与本项目运行（`.venv` 自成一套），
卸载会波及同解释器上的其它项目，故只做记录、不擅自清除。

## 清理：删掉一条永远加不上的监听项

`LISTEN_LIST` 末项 `['47808632588@chatroom', '抽象的女的']` 填的是 chatroom id 而不是
微信显示名。监听按会话名匹配 UIA 列表，拿 id 当名字永远找不到，于是从 12-13 起每 60 秒
刷一条 `新增监听会话 … 失败：微信里找不到同名会话`，`assistant.db` 里该联系人 `chat_name`
也是裸 id、`remark` 空、`messages` 零条留档——一条从未生效过的死配置。

- 走 `POST /assistant/api/contacts/delete` 删除（该接口同时清 `contacts` 行与
  `LISTEN_LIST`），不手改 `config.py`：WebUI 保存会整份重写 `config.py`，手改的值会被冲掉。
- 只删这一条不能立刻止吵：`bot.py` 的 `user_names` 是启动快照，`keep_alive()` 只做加法，
  故按 API 重启了一次 bot。重启后观察 160 秒，该 id 出现 0 次。

## 修：页面启停机器人被守护线程当成意外退出

现象：从助手页点重启，`webui.log` 出现 `检测到 bot 进程意外退出 (code=15)，自动拉起 (1/3)…`
连拉三次，每次都在 20 秒后因抢不到 `.bot_instance.lock` 退出（`同一目录下已有一个机器人进程
在运行`），第三次触发 `放弃自动拉起`——把 15 分钟的限流额度白白耗尽，而真正在跑的实例反而失去
了守护。两层原因：

- **句柄按 PID 相等才清空**。`bot_process` 是 `.venv\Scripts\python.exe` 的重定向壳 PID，
  心跳上报的 `current_bot_pid` 才是真实解释器 PID，两者不相等；`stop_bot_process()` 原来只在
  `pid_to_kill == bot_process.pid` 时清空句柄，于是句柄留着指向一个已死的进程，守护线程把
  这次手动停止读成了意外退出。现改为：确认停止成功后按「句柄进程是否已死」收尾，并在收尾前
  检查其名下是否还有存活子进程，避免误杀刚启动的新实例。
- **更深一层：存在两份 config_editor 模块**。`start_webui.bat` 直接跑
  `python config_editor.py`，运行中的 Flask 应用及其 `bot_process` / 守护线程都挂在
  `__main__` 上；`assistant_routes._ce()` 却 `import config_editor` 另加载一份副本，两份
  各有独立全局。结果是页面起的机器人守护线程根本不认识（真崩了不拉起），页面停止也清不掉
  守护线程的句柄。现 `_ce()` 优先返回带 `bot_process` 属性的 `__main__`，取不到才 import 模块
  ——这样 `pip install` 后用 `wechatbot-webui` 入口（应用即以 `config_editor` 模块运行）同样正确。
- 另加 `MANUAL_STOP_GRACE = 45` 秒窗口兜住 terminate 与句柄清空之间的毫秒级间隙，
  防止守护线程那一拍插进来。

`07-test/_verify_supervisor.py` 为这条链路的可复跑验证：页面启动 → 硬杀解释器 → 页面重启 →
页面停止 → 恢复，11 项断言（含「手动停止不得拉起」的反向用例）全部通过。

## 仅文档：记忆体系选型定稿 v3，并做实现前一致性检查

记忆重构的方案讨论收口，**未动任何代码**。登记 issue
`02-doc/00-issue/20261215-001-记忆体系现状与重构.md`，两版设计并列保留：
v2 在线分层（`20261215-001`）、v3 两态 + 离线批处理（`20261215-002`）。

用户拍板 7 条（v3 §12）：话题边界淘汰、空转守卫、画像搭车压缩、
提炼触发选**候选批量 + 静默兜底**（废弃 `MAX_MESSAGE_LOG_ENTRIES=30` 纯条数阈值）、
接受普通事实 ≤24h 新鲜度（承诺/纠正/显式三类即时）、批处理放凌晨 03:00
（DeepSeek 空闲时段半价）+ 当日最多 3 次追加重试 + 失败顺延次日、**起点选 v3**（v2 留作升级路径）。

随后按"接下来要照这份文档实现"的要求做了一致性检查，只读探测 `assistant.db` 与逐行核对源码，
修掉 17 处会导致实现分歧的问题（v3 §15 有逐条记录）。其中四处是硬伤：

- **FTS5 中文零命中**：默认 `unicode61` 分词器下 `周三/打折/那家店` 命中全为 0，
  `trigram` 只支持 ≥3 字。改为 **bigram 预切分 + 独立 grams 表**，实测 8 个查询全部正确命中、
  `哈哈哈`→0、单次 0.02–0.13 ms。照抄原 DDL 会让整套召回静默失效。
- **成本口径自相矛盾**：原文"按 chat 分组各一次调用"与"每天 1 次 ≈2.4k"冲突
  （实测每天活跃 chat 1–3 个）。定为每日一个任务 = 一次调用、多 chat 分段合并、
  超 2000 tokens 按 chat 边界分批，输出必带 `chat_key` 且写库前校验。
- **`messages` 没有会话 wxid**：而 `chat_name='群A'` 同时有 group 99 行 / private 10 行，
  后者源自 `assistant_store.py:1227` seed INSERT 硬编码 `"private"`。
  补 `chat_wxid` 列 + 三级推导规则 + 历史回填；`sender_wxid` 缺失 110/259 也定了降级口径。
- **`contacts.profile` 不是画像层**：实测它是 WebUI 专用 JSON（`intent/notes/role`），
  bot 回复路径从不读；bot 侧的"档案"是 `get_history_profile()` 读风格 md。
  权威画像改为 `memories(kind='profile')`，并明确**风格档案本次不删不改**。

另补全了此前缺失的实现依据：`memory_trace` DDL、`created_ts/updated_ts/status/vec` 列、
写前去重的可执行判据（bigram Jaccard ≥ 0.62 且同 scope）、`sessions` 重放规则与"轮"的定义、
候选筛选口径（只 in、排除撤回、`text/quote/voice`，**图片/表情的模型描述不入**——
in 的 image 6 条竟有 2237 字，纳入会翻倍且自我污染）。
估算改用实测口径：合格原料 **76 行 / ≈2350 字**，首次回填 2 次 ≈3.2k tokens。
代码坐标全部核实纠正（`recurring_reminder_checker` 函数在 4534、线程 5153；
`scheduled_restart_checker` 的启动行 5137 是 `if False and …` **已硬禁用**；
WAL 在 178-179；`render_memories_block` 定义在 `vl_memory_bridge.py:141`）。

## 记忆体系 v3 M0：双写上线（零模型调用，线上行为不变）

按 v3 设计文 §10 的 M0 落地。**旧回复路径一行未改**，新数据同时写进新结构，
关掉开关即完全回到旧行为。

- `assistant_store.py`：`SCHEMA` 追加 `sessions` / `memories` / `memories_fts` /
  `memory_trace` 四表与索引（含 `idx_messages_chat_wxid`，会话窗口不再全表扫描）；
  `messages` 四列（`screened_at` / `extracted_at` / `chat_wxid` / `meta`）
  **同时**写进建表语句与 `_MIGRATION_COLUMNS`——索引在 `executescript` 阶段就要用到
  新列，只挂迁移表会让新库报 `no such column`。
  `record_message` 增 `chat_wxid` 参数，commit 后经 `_notify_memory()` 挂钩子；
  钩子吞异常并只警告一次，记忆侧崩溃不影响留档。
  `enrich_message` 改为先取 id、按 id UPDATE、再重筛——语音转写补写后
  筛选口径会变（占位串 → 真转写），必须重打水位。
- 新增 `memory_service.py`：`observe`（规则筛选 + 会话态）与 `recall`
  （bigram FTS + 四道过滤 + 排序 + 预算截断 + 命中写回）。
  **零模型调用**；`batch` / `correct` 属 M1，本步不留空壳。
  中文检索必须存字符 bigram 预切分文本：实测默认 `unicode61` 分词器对中文零命中。
  `pinned=1` 可越过置信度/版本/过期三道，但**绝不越过 scope 白名单**。
- `assistant_bridge.py`：主记录点与 `enrich_incoming` 兜底插入点传 `chat_wxid`
  （取 `msg._chat._wxid`，同值原已在视频截获处取用）。
- 新增 `07-test/_verify_memory_m0.py`：**70 项断言全通过**，全程临时库；
  线上库只用 sqlite backup API 取只读快照做迁移演练。
  实测中修掉五个真 bug：① 撤回/补写降级后 `screened_at` 不回收，
  会把撤回内容当次日提炼原料；② 单字查询走不到 LIKE 降级
  （`grams()` 对单字返回原字而非空，`if g:` 判断失效）；
  ③ 识图/表情描述有 3 行以 `msg_type='text'` 落库，绕过类型白名单，
  增前缀判据 `发送了图片：`/`发送了表情包：` 一律排除；
  ④ 会话窗口按 `chat_wxid` 查询原是全表扫描，补 `idx_messages_chat_wxid`；
  ⑤ **话题锚点被 bot 自己的拆句回复改写**（只有线上流量才暴露）：
  `_update_session` 原先对 in/out 一律判话题，同一轮内 `topic_key` 跳变、
  `topic_text` 变成 bot 的话；改为只在 `direction='in'` 时判定，
  符合 §4「以 in 为锚，out 跟随」，补 D3b/D3c 两项断言。
- 新增 `07-test/_watch_memory_live.py`：只读观察窗（到期打印 `EXPIRED` 可续跑，
  取证追加到 `05-log/logs/memory_m0_watch.log`）。`_notify_memory` 是懒导入——
  **没有真实消息就不会 import `memory_service`，"进程活着"不等于双写已验证**。
- 线上真实流量实测两轮（in + out 共 11 行）：19:29 的「新闻」2 字无槽位 → `screened_at=0`；
  20:30 的「我明天去深圳」→ `screened_at>0`（正例通路证实）；全部 out 行水位为 0；
  11 行 `chat_wxid` 均已填，`chat_key='private:wxid_…'` 走二级推导无降级，
  `sessions` 单行滚动更新，`memory_trace` 无 `key_fallback`，历史 259 行未动。
  同时登记两条既有问题（M1 处理）：out 方向拆句与合并全文重复留档；
  窗口在 `chat_wxid` 回填前只覆盖新行，回填后须复测跨度。
- 筛选松紧实测（线上 259 行）：类型合格 78 行 / 2279 字 → 内容判据后
  **29 行 / 511 字**，故设计文 §6 的"首次回填 2 次 ≈3.2k tokens"是上界，
  M1 须以实测值回填。
- 线上迁移前备份 `assistant.db.bak-20261215-170723`；迁移前后
  `messages 259 / contacts 6 / replies 60 / settings 12` 完全一致，`integrity_check = ok`。
- 文档同步：v3 文补 §16 验收记录，一致性检查增第 18/19 条
  （`messages` 缺 `meta` 列却要求按 `meta.legacy_seed` 排除；M0 门面函数范围含糊）。

运维登记：直接 kill bot 会被旧 WebUI 守护线程在 20 秒内自动拉起，孤儿 bot 占住
单实例锁，新 WebUI 再 start 就撞锁退出并被连拉 3 次。收口顺序应为
`POST /stop_bot`（打 `manual_stop_ts` 抑制守护）→ 重启 WebUI → `POST /start_bot`。
另：`restart_webui.ps1` 可能返回 -1 却实际成功，判据看产物（进程链 / 计数文件）不看退出码。

## 记忆体系 v3 M2：切读上线（回复行为改变）+ 即时例外通道 + 纯规则维护

按 v3 设计文 §10 的 M2 落地，验收记录见该文 **§18**。用户三选拍板：全量切读、
旧通路一并停用、即时通道后台异步。**这是本次重构第一次改变线上回复行为。**

- `config.py` 新增 `MEMORY_V3_READ = True` 总闸（30 秒缓存）。置 `False` 一键回退到
  M1 之前的旧记忆路径——旧文件与旧代码分支全部原样保留，未删任何东西。
- 回复路径（`bot.py`）：记忆块改走 `memory_service.memory_block()`（画像 + 按需召回），
  历史改走 `window_history()`（8 轮原文窗口，in 行带 `[MM-DD HH:MM]`，排除微信回显拆句，
  保证 user/assistant 交替）。**`bot.py` 的 `user_id` 是聊天名不是 wxid**，
  故先查 `contacts` 定位类型再解析 wxid，改昵称不断档。
- 旧通路统一收口到 `bot.py:_v3_read_on()`：`chat_contexts.json` 读写、
  `core_memory` JSON 合并（那 10 条已迁进 `memories`）、`memory_temp` 的**三个**写入口
  （用户消息 / AI 回复 / 提醒原始消息）、旧 `memory_manager` 抽取线程启动，全部在切读后停用。
- 即时例外通道：`/记一下`、纠正、带时间的承诺三类消息当场提炼，
  `max_tokens=240 / timeout=60`，**后台守护线程**执行不阻塞回复；`INSTANT_MAX_AGE=600`
  保证历史重放不触发模型；失败记 `instant_failed` 且不回填水位，次日批处理兜底。
  纠正走 INSERT + `supersedes`，旧条降到 `confidence=0.2` 退出注入但保留可追
  （**不能用 Jaccard 合并**：「喜欢」/「不喜欢」字面重合度极高会被误合）。
- 纯规则维护 `maintain()`：承诺到期归档 + 90 天零命中折叠，两条 UPDATE、**0 模型调用**，
  每日跨日先跑一次（不受空转守卫拦截）；core 与 pinned 永不折叠，只改 status 不删行。
- `due` 字段进提炼 schema（仅 promise），解析 `YYYY-MM-DD` → 当日 23:59:59 写 `expires_ts`。
- 新增 `07-test/_verify_memory_m2.py`：**74 项断言全通过**（A 切读 23 / B 即时 32 /
  C 维护 10 / D 旧通路闸门 8），全程临时库 + 假模型。M0 70 项、M1 64 项同步复跑全通过。
  M0/M1 套件需 `memory_v3_instant=False`，否则留档钩子会在测试里真调模型。
- 新增只读观察窗 `07-test/_watch_memory_m2.py`（`mode=ro`，日志
  `05-log/logs/memory_m2_watch.log`），打印新增 messages / trace / memories 与旧文件
  `size@mtime` 基线对照，到期自动续。

线上实测（用户实发四条）：`/记一下` 即时落库 322 tokens；纠正当场生效且机器人口头改口；
普通消息只入候选不即时花钱；跨轮追问答出「12月16号去深圳」。四次回复召回注入
221–241 tokens 均 ≤ 400 预算；`chat_contexts.json` 全程未变。

实测又修掉 4 个缺陷：① 一条 ~600 字早报超预算导致**整个窗口被丢弃**（先改截断，
再加 `WINDOW_ROW_SHARE=0.4` 单条占比上限，窗口从 0 条恢复到 9 条/328 字）；
② 画像被注入两遍（`recall()` 未排除 `kind='profile'`）；③ 即时通道**每条消息触发两次**
（留档钩子被 `record_message` 与 `enrich_message` 各调一次，两线程都读到 `extracted_at=0`），
已加进程内在途集合去重；④ `memory_temp` 只堵了一个写入口，另两个仍在写。

修复后线上复验：重启后新流量（in + AI 回复）到达而两个旧文件 `size@mtime` 未变 → 停写成立；
复发 `/记一下` 只产一条 instant 度量（292 tokens，修复前两条各 322）→ 单触发成立。
新增 `06-src/tools/migrations/20261215_m2_dedup_instant.py`（默认 dry，`--apply` 才写）
清掉双触发遗留的重复条：`mem 37 → folded` + `meta.dup_of=36`，备份 +
`05-log/logs/m2_dedup_20261215-221151.json` 可逐行回滚。

**取代链修复（方案 A，用户拍板）**：`recall` 排除被 `supersedes` 的 id，而 `explicit`
走 Jaccard UPDATE 老条，导致「喜欢 → 纠正成不喜欢 → 再确认喜欢」时第三次表态记进库
却永远注入不进去（线上症状：机器人回「所以到底喜不喜欢 / 我脑子要打结了」）。
新增 `_chain_head()` 顺 `supersedes` 找链上活跃条（seen 集合 + 20 步环保护）：
`_upsert_fact` 命中死条时改 INSERT 新条取代活跃头、把活跃头降权、`source_ids` 并入历史来源；
`_supersede_fact` 的 `old_id` 同样取链头。两条路径共用新的 `_insert_fact()` 落库。
M2 加 B17a–B17f 六项，**74 项全通过**，22:20:45 重启生效。
22:23 线上复验：再确认一次 → `mem 38` INSERT `supersedes=36`（活跃头非死条）、
`source_ids=[343,368,375]` 可追三次表态、36 降到 0.2、召回注入 38，
机器人回「好嘞记下了 / 美式咖啡」不再自相矛盾；即时调用 280 tokens 且只一条。

## 记忆体系 v3 M3：旧通路收口 + WebUI 记忆库页改读 assistant.db

按 v3 设计文 §10 的 M3 落地，验收记录见该文 **§19**。用户三选拍板：**先建 v3 页再删旧**、
**`/总结` 改调 v3 批处理**、**旧文件与 `MEMORY_V3_READ` 回退保留**。

- 新增 9 个 `/assistant/api/memory3/*` 接口（overview / facts / sources / trace / batch /
  maintain / settings / facts 改状态），`page-vault` 与 `A.pages.vault` 整段重写：
  统计卡 + 四条运行开关 + 会话侧栏 + 事实卡片/调用流水双 tab。事实可溯源看原文、置顶、
  归档、恢复；流水可「看这几条」跳到本次召回的事实。开关与列表行补 `role`/`tabindex`
  与 Enter/Space 激活（旧页是裸 div，读屏与键盘都到不了）。
- `read` 开关区分 `read_cfg`（config 原值）与 `read_on`（与「记录聊天」相与的生效值），
  避免关了记录聊天后开关显示 off 却拨不回来。
- 删除：`vl_memory/`（3 文件）、`vl_memory_bridge.py`、`vl_memory_routes.py`、
  `memory_files.py`，以及 `config_editor` 注册块、`config.py` 4 个 `VL_MEMORY_*`、
  `pyproject` 打包项、`bot.py` 三处桥接调用、8 个 `/assistant/api/memory/{contexts,core}*`
  接口、`assistant2.js` 的 `memPanel`（231 行）与 `memory-data` 挂载点。
  4 处死函数与 `settings.seeded_chat_contexts` 一并清（回滚 JSON 在 `05-log/logs/`）。
- **搬迁不是删除**：`memory_files` 里的 `recall_dir/recall_events` 其实服务防撤回页，
  拆成 `recall_files.py`；`data/memory_bridge/`（210 节点，M1 已全量导出）移到
  `data/exports/memory_bridge-archive-20261215/`。
- `/总结`、`/ms` 改调 `batch(force=True)` 并回报原料/新增/更新/取代/token；
  `force` 让手动结账不受「定时结账」开关限制（开关只管每日定时器），
  无候选与「记录聊天」关闭分别给不同话术，不再误报「没有新消息」。
- 新增 `07-test/_verify_memory_m3.py`：**42 项全通过**（A 已删 10 / B 回退资产 8 /
  C 接口页面 19 / D 线上数据 5），只读源码与线上库。M0 70 / M1 64 / M2 74 回归全绿。
- 浏览器逐项实测：会话与类型/状态筛选、溯源弹窗、流水跳转、置顶/归档/恢复（刷新后保持）、
  四个开关落库与落 config、「立即结账」2 条原料 → 新增 2 条 883 tokens、
  「整理记忆」零成本、记忆页与防撤回页无回归、控制台零 error。

**主动不做**（回退口径优先）：`MAX_MESSAGE_LOG_ENTRIES` 等旧阈值常量保留——回退分支还在用；
`forum/`、`recurring_reminders.json` 暂不搬出 `data/`——要改论坛与提醒的路径，超出记忆收口范围。

## 记忆体系 v3 M1：回填与提炼上线（首次真实模型调用）

按 v3 设计文 §10 的 M1 落地。**回复路径仍未改**（切读是 M2），本步把数据层补齐并跑通提炼。

- 新增 `06-src/tools/migrations/20261215_m1_memory_backfill.py`：默认 dry-run，`--apply` 才写。
  写前 sqlite backup 存 `assistant.db.bak-20261215-204358`，原值存
  `05-log/logs/m1_migration_<stamp>.json` 可逐行回滚。五步：
  ① 群A 10 行 `private` 误标改回 group 并打 `meta.legacy_seed=1`（永不入候选）；
  ② 按 id 升序重放 `observe()` 回填 `chat_wxid` **270/270**、sessions 与筛选水位；
  ③ 标记微信回显拆句；④ `core_memory` 10 条迁为 `kind='core'`（`meta.legacy=1` + 来源文件，
  `source_ids` 按连续摘要时间区间对齐真实 `messages.id`）；⑤ `memory_bridge` 210 节点导出
  `data/exports/`。回显判定**只按内容不认昵称**（改昵称也认得出）：单句行在 180s 内
  能找到一条多行 out 且该句正好是其中一行 → 标 `echo_split=1` + `echo_of`，共 88 行。
- `memory_service.py` 补批处理：`batch()` / `extract_batch()` / `_llm_call()` /
  `_parse_payload()` / `_upsert_fact()` / `_write_profile()` / `memory_batch_loop()`。
  凌晨 03:00 一次调用（DeepSeek 空闲时段半价），只写库不发消息；无候选 0 调用并记 `skip`；
  超 `BATCH_MAX_INPUT=2000` 按 chat 边界切；失败不回填水位（积压不丢），当日最多 3 次追加
  重试、用尽记 `batch_deferred` 顺延次日。`bot.py` 在 `ENABLE_MEMORY` 分支后起 `MemoryBatch` 线程。
- 新增 `06-src/tools/memory_batch_run.py`：手动补跑入口，`--dry` 打印分次与逐会话输入预览、
  `--backfill` 不带上下文、`--reset` 只清非 legacy 产物与水位（core 迁移条保留）。
- 新增 `07-test/_verify_memory_m1.py`：**64 项断言全通过**。A 组 24 项只读线上库；
  B 组 8 项在 sqlite backup 快照上验召回；C 组 27 项在临时库用假模型验批处理全流程；
  D 组 5 项验输出解析健壮性。**线上库不写一个字节**的写测试全在快照/临时库上做。
- 实测中修掉四个真 bug：
  ① **跨会话张冠李戴**（最严重）：多会话候选拉平成一个输入，模型把群A的
  「抢票 / 开庭 / 12306」写进了 群B 的 scope。改为按 chat 分块输入（`_segments` 保留
  per-chat blocks，群聊行带说话人昵称）+ 两道闸：`chat_key` 白名单、
  `source_ids ⊆ 该会话自己的消息 id`，越界丢弃并记 `scope_mismatch` / `source_mismatch`。
  ② **中文召回的第二处零命中**：`grams()` 是写入侧切分，拿它切查询串会产生跨词 bigram
  （「护照 权益」→「照权」），FTS5 默认 AND 下整条必然零命中。查询侧改 `_match_expr()`
  以 **OR** 连接，加引号转义与 64 词上限。
  ③ **模型不知道今天是哪天**：首次回填把「下周三」算成 **2025** 年，29 行只产 1 条事实。
  提示词补 `今天是 YYYY-MM-DD（周X）` 与「逐条过候选、摘要不能替代 facts」。
  ④ **WAL 单写者**：`batch()` 持未提交写事务时调自开连接的 `trace()` → `database is locked`。
  `trace()` 加 `con=`，`observe` 的 `key_fallback` 同改。
  另修 `Extra data: line 2 column 1`——模型返回多段 JSON，`_parse_payload` 用 `raw_decode`
  循环合并 facts/chats，兼容围栏与尾部解释文字；解析失败留原文到 `memory_batch_raw.log`
  再抛错走重试，不静默吞。
- **首次回填实测成本：1 次调用 1359 in + 623 out = 1982 tokens**（设计文原估 2 次 ≈3.2k 是上界，
  §6 已按实测改写）。调试共 4 次调用 ≈7.0k，其中 1 次解析失败。
  第 4 次结果正确：7 条事实 + 3 份画像 + 3 条摘要，`dropped=0`，日期全为 2026，
  归属正确（开源/火火兔→群B、抢票/开庭→群A、深圳行程→私聊会话）。
- **M0 遗留问题复测关闭**：回填后窗口真正跨到历史——群B 8 轮/9 条、群A 8/19、
  私聊联系人 8/27、filehelper 0/1；排除回显后行数近乎减半（53→19、51→27）。
  `sessions` 4 条全为 wxid 键，`key_fallback` 度量 0。
- 两处参数改动（用户拍板）：`RECALL_BUDGET` 150→**400**（197 字的长 core 摘要原先永远注不进去，
  代价是注入上限提高）；`config.py` `VL_MEMORY_ENABLED` True→**False**（bridge 停写）。
- 服务按收口顺序重启，`bot.log` 21:14:33「记忆批处理线程已启动（每日 3 点）」，
  单进程链核对通过。M0 70 项复跑仍全绿。
- 文档同步：v3 文补 **§17 M1 验收记录**（代码与产物坐标、前后数据对照、四次调用成本、
  四个真 bug、参数改动与代价、顺延到 M2 的事项），§3/§4.1/§6/§9/§10 同步；
  issue 文补「M1 上线后新发现」。
- **顺延到 M2**（§17.6）：即时例外通道（`/记一下`、承诺、纠正）、纯规则维护
  （承诺到期归档、`FACT_FOLD_DAYS=90` 折叠、被取代事实降权）、`memory_trace` 周报。
  M2 会改变线上回复行为，开工前单独确认。

# v2.2.8.6 (2026年11月1日)

## 仅文档：离线包换成 2.2.8.5 那份

2.2.8.5 修了「每条消息都被回复两遍」（防双实例 + 同会话别名去重），离线包同步重打：
包内 `wechatauto-replica 1.2.9`（含表情截图后消息列表滚回底部的修复）。解压副本闸门
58 项 0 失败（含真实取密钥 24/24），zip 上传后回读核对 `ETag == 本地 md5`。

- 新包：`wechatbot-new-offline-2.2.8.5.zip`（143.0 MB，解压后 395 MB，4707 个文件 + 891 个目录条目）。
- **代码与 2.2.8.5 零改动**；`2.2.8.5 → 2.2.8.6` 只为让链接进 PyPI 描述（描述不可改）。

# v2.2.8.5 (2026年10月31日)

## 修：每条消息都被回复两遍

线上表现：机器人对**每一条**收到的消息都回两遍，内容完全相同。不是模型复读，
是同一条消息被两个「监听者」各处理了一次。两个来源：

1. **同时跑了两个 bot 进程**（主因）。网页上的 Start 按钮以前只认 Flask 自己拉起的
   那个子进程——网页服务重启过、或 bot 是从命令行/Run.exe 直接启动的，`bot_process`
   就是空的，按钮显示「已停止」，再点一次 Start 就起了第二个实例；两个进程各连一份
   监听库、各维护一份水位，同一条消息各回一遍。`stop_bot` 也只杀自己记录的那个，
   另一个孤儿进程会一直留着。
2. **同一个会话被两个名字订阅**（单进程内也会双回）。监听按「昵称字符串」去重，
   但备注和昵称可能解析到同一个 wxid；监听器按 wxid 分发消息，两个回调都会触发。

修复：

- **单实例锁**：bot.py 启动即取本目录排他锁（Windows `msvcrt` / POSIX `flock`，
  进程崩溃由操作系统释放，不留死锁文件）；第二个实例启动时打红字提示并退出。
  `/重启`（`os.execv`）前先主动放锁，execv 失败会把锁取回来。
- **启动拦截**：网页 Start 前扫描本目录所有在跑的 bot（含不是本 Flask 拉起的），
  已在跑就返回 409 并显示 PID，前端弹窗提示。
- **停止全杀**：Stop 一次清掉本目录全部 bot 实例——旧版本留下的第二个进程也能一并清掉。
- **别名去重**：`AddListenChat` 按解析出的 wxid 判重，同一会话的第二个名字只登记别名，
  不重复注册回调。
- 锁文件 `.bot_instance.lock` 运行时生成，已加进 `.gitignore`。

回归：`test_wxbot.py` 新增 7 项（锁的获取/互斥/重取/PID 写入 4 项 + 别名判定 3 项），
锁另做了跨进程真实验证：子进程持锁时父进程必拿不到、kill 后操作系统立即释放、
放锁后同进程可立即重取；启动 409 拦截与「一次停掉两个实例」用假 bot 进程实测。

# v2.2.8.4 (2026年10月17日)

## 仅文档：离线包换成 2.2.8.3 那份

2.2.8.3 的描述里，离线包链接还是 2.2.8.1 的包——**那份带着 `status_votes()` 的连接泄漏**
（就是 2.2.8.3 修的那个刷 `PermissionError(13)`）。用离线包的人会踩同一个坑，所以把链接换掉。

- 新包：`wechatbot-new-offline-2.2.8.3.zip`（142.8 MB，解压后 394 MB，4704 个文件 + 890 个目录条目，
  包内 `wechatauto-replica 1.2.6.1`）。出包后对**解压副本**重跑闸门：58 项 0 失败；
  zip 上传后回读核对 `ETag == 本地 md5`。
- **代码与 2.2.8.3 零改动**；`2.2.8.3 → 2.2.8.4` 只为让链接进 PyPI 描述（描述不可改）。
- 流程教训：离线包必须在**最后一次代码构建之前**定版，否则每换一次包就要多占一个版本号。

# v2.2.8.3 (2026年10月17日)

## 修：监听轮询与防撤回扫描刷屏 `PermissionError(13, '拒绝访问。')`

线上表现：控制台被 `listener poll error: PermissionError(13, '拒绝访问。')` 和
`recall scan error: ...` 刷满，**同时收不到新消息**（监听线程每轮都在抛，等于停摆）。

根因是 2.2.8 新加的 `status_votes()`（判「我」时读 `status` 列）漏关数据库连接。
`WeChatDB._msg_conns()` 的 docstring 明写「**调用方负责 close 连接**（避免 Windows 下删除缓存被占用）」，
漏关之后这些句柄一直占着解密缓存，wechatauto 每次重建缓存时 `os.replace(tmp, message_N.db)` 都会
被 Windows 拒绝——`os.replace` 抛 `WinError 5`，Python 包成 `PermissionError(13)`。监听轮询和
防撤回扫描都会触发重建，于是两边一起刷屏，且不会自愈（直到进程重启）。

- 修复：`status_votes()` 用 `try/finally` 关闭全部分片连接（含表名不合规、查询抛错两条提前返回的路径）。
  `tools/style_profile.py` 里同一段代码一并修了。
- 回归：`test_wxbot.py` 加 4 项（假连接断言 `close()` 一定被调用：正常、表名不合规、execute 抛错）。
  另做了一次真实库验证：判完「我」之后强制 `_invalidate_cache()` 再读——修复前抛 `PermissionError`，
  修复后正常返回。
- **已经装 2.2.8 / 2.2.8.1 / 2.2.8.2 的，重启一次进程即可临时恢复；装了本版才是根治。**

# v2.2.8.2 (2026年10月03日)

## 仅文档：离线包链接换成 2.2.8.1 那份

`readme.md` 的「免安装离线包」一节此前指向 2.2.7 的 zip（那是上一版打的包）。现在换成
`wechatbot-new-offline-2.2.8.1.zip`（142.6 MB，解压后 393 MB，4700 个文件 + 889 个目录条目，
包内 `wechatauto-replica 1.2.4.4`）。出包后对**解压出来的副本**重跑过验收闸门：58 项 0 失败。

**代码、依赖、配置项与 2.2.8.1 零改动**；`2.2.8.1 → 2.2.8.2` 只是为了让这条链接出现在 PyPI 的
项目描述里（PyPI 不允许改已发布版本的描述）。离线包本身仍是 2.2.8.1 那份，与本版本代码一致，
只差这两行文档。

同一天给构建脚本补了两道闸门（在 `tools/make_offline_bundle_wechatbot.py` 里，不进发布物）：
包内 `wechatauto` 版本必须满足 `requirements.txt` 的下限、且 `WeChatDB._msg_conns` 必须存在 ——
新的「我」判定要靠它读 `status`，版本不够不会报错，只会静默退回 `sender_id == 2` 的老判法。

# v2.2.8.1 (2026年10月03日)

## 撤回重发：2.2.8 的发布物里带出了本机 config.py

**代码与 2.2.8 一字未改**，这一版只是把发布物换掉。

`2.2.8` 的 wheel 与 sdist 里打的 `config.py` 是打包机上**当前工作副本**那份真的，不是仓库里的占位版：`LISTEN_LIST` 1 个联系人昵称 + 角色位、`HISTORY_STYLE_USERS` 2 个名字。逐类扫过发布物：没有 API Key、没有令牌、没有 URL、没有手机号、没有 wxid、没有账号目录哈希——**只有这 2 个键的昵称**。GitHub 那边（提交、tag、Release 正文）是干净的，用的确实是占位版。

原因是流程顺序错了：`python -m build` 取的是工作目录当前状态。第一次构建时 `config.py` 是占位版（当时也验过）；随后发现 sdist 漏了 `test_wxbot.py`，就先把真实 `config.py` 还原回去、**又重跑了一次构建**，然后上传的是第二次的产物。"PyPI 的 sha256 与本地一致"只证明传对了文件，证明不了本地那份是占位的。

- 处置：2.2.8 的两个文件从 PyPI 撤回（用户账号的 API token 没有删除权限，需在网页端登录操作），版本号 `2.2.8` 作废，改用本版。
- 防复发：发布链路上加了 `check_release_config.py`，构建前查工作副本、构建后查产物，判据是 `LISTEN_LIST` 必须是占位串、`HISTORY_STYLE_USERS` 必须为空、且与 `git show HEAD:config.py` 一致。先对这次的坏状态跑过，pre/post 都正确报错。

# v2.2.8 (2026年10月03日)

## 修复：读历史时「这条是不是我发的」判错，风格档案会照着对方学

`real_sender_id` 是**分片内**的短编号，同一个人换个分片就换个号。实测一个会话里 2025-07~2026-02 本机自己是 `4`、2026-06 之后是 `2`，而代码里写的是 `sender_id == 2`。后果：那一段历史里你发的每一条都被标成"对方说的"，风格档案于是描述的是**对方**的口吻——而这份档案会替代该用户的 Prompt。

- `wxbot.py` 新增 `status_votes()` / `classify_senders()` / `resolve_self_ids()`，只认两条正向证据：① `status == 2`（微信给自己发出的消息打的标，跨分片稳定；实测自己是 43/43 与 44/53，对方两个编号都是 0/N）；② 表情/图片 XML 里的 `fromusername == 本机 wxid`。整场都没有正向证据才退回 `== 2`；只要判得出"我"，剩下的 id 一律算对方——群里十几个成员编号，不该有一个靠 `== 2` 混进来（这条是在一个 11 人的群里实测出来的假阳性）。
- 历史文本与实时监听两条路都改用它。实时那条在**订阅会话时算一次**（只看该会话最近 400 条），不放在每条消息的回调里，几万条的群不做全表扫描。`WxMessage` 里 `str(sender_id) == self._self_wxid` 这一臂永远不成立（左边是数字、右边是 `wxid_…` 字符串），随之去掉。
- `sender_username` 不再用来认人：它取自 `message_resource.db` 的全局 rowid，跨分片会串号（实测把本机自己的 `2` 号解析成了陌生人的 wxid）。单聊用会话昵称，群聊用正文前缀里的 wxid，群里解析不出的（图片/表情这类没有前缀）标成"群成员"，不再输出裸 wxid。
- 同秒连发可能倒序：`get_messages()` 是"新的在前"，只按 `create_time` 稳定排序会把同一秒内保持成倒序，现在统一先按 `sort_seq` 正序。
- 依赖下限 `wechatauto-replica >= 1.2.4.1 → 1.2.4.4`（读 `status` 要用 1.2.4.4 的分片接口，顺带把 1.2.4.3 里朋友圈发送的修复纳进下限）。低版本不会崩，但会退回旧的 `== 2` 判法。

## 修复：其它几处

- **合并转发的内容永远是空的**：`_merge` 只在构造时赋过 `None`、从没被填过，`msg.get_messages()` 因此恒返回 `None`。现在按 `<record>/<item>` 解析成 `[[发送者, 内容, 时间], ...]`（属性名各版本不一致，每个字段给一串候选键；解析不出来返回空列表）。
- **识图接口没有 timeout**：`requests.post` 不传就是永远等，一个不响应的端点能把线程挂死。加上 180 秒（不复用 `REQUESTS_TIMEOUT=10`，多模态调用比抓网页慢得多）。
- **诊断信息自己先崩**：读不到聊天记录时那句提示引用了变量 `username`，而函数里的叫 `_uname`，于是抛 `NameError` 被上层当成"预读失败"，写给用户的"昵称和微信显示名不一致"永远看不到。
- **重试耗尽一律报「api余额不足」**：超时、上下文超长、本地代码抛错都会被说成"你去充值"。现在带上最后一次真实原因。
- **`get_dynamic_config` 用 `eval()` 解析 config.py 的值**——那文件里写什么就会被执行什么。换成 `ast.literal_eval`（配置编辑器同一件事本来用的就是它）。
- **机器人写 `config.py` 没和编辑器共用文件锁**（开关指令那条路），两边同时保存会互相覆盖；现在锁同一个 `config.py.lock`。它的正则原本带 `|.+$`：键的值要是写成跨行列表，只替换第一行会把续行留下变成语法错误——现在只认 `True`/`False`，现值不是布尔就拒绝改写并报错。
- `ENABLE_URL_FETCHING`（抓取消息里的网页链接）此前只有默认值、没有界面控件，只能手改文件。

新增 `test_wxbot.py`：20 项桩测试，不启动微信、不碰界面，专测上面这些判据（每条判据都配了正反两例）。真机端到端仍**未测**。

# v2.2.7.1 (2026年10月02日)

## 仅文档：免安装离线包

- `readme.md` 新增「免安装离线包（不用装 Python）」一节，给出 zip 直链与用法。**代码、依赖、配置项零改动**，`2.2.7 → 2.2.7.1` 只是为了让这条链接出现在 PyPI 的项目描述里（PyPI 不允许给已发布的版本补文件或改描述）。
- 离线包是一个自包含目录：官方嵌入式 Python 3.12.9 + 本项目全部依赖装在 `Lib\site-packages` + 项目源码平铺在根目录。目标机不需要装 Python、不需要联网、不需要管理员权限，也不打成 exe（打成 exe 会被杀软按行为特征误报）。
- 入口：`start.bat`（配置网页）、`wx.bat 脚本.py`（包内解释器跑任意脚本）、`diagnose.bat` / `check_env.py`（自检能否解密本地数据库、读到哪些监听用户）。
- 出厂 `config.py` 是占位内容（`微信名1` / `角色1`，`HISTORY_STYLE_USERS` 为空）；包内不含 `HistoryProfiles`、`chat_contexts.json`、`CoreMemory`、密钥缓存、日志，也不含 `Run.exe`（它的第一步是往系统 Python 里 `pip install`，目标机没有系统 Python）。
- 出包脚本在仓库外：`tools/make_offline_bundle_wechatbot.py`（与 `wechatauto-offline` 同一套路）。它自带一道验收闸门（56 项：版本、源码能否编译、30 个运行时依赖能否 import、关键文件与目录是否齐、配置是否占位、DPI awareness 是否 `PER_MONITOR_AWARE_V2`、可选真实取密钥），本次是**把 zip 解压出来再跑闸门**通过的，不是对着打包目录跑的。

# v2.2.7 (2026年10月01日)

## 新增：用聊天记录生成「模仿我」的风格档案（替代该用户的 Prompt）

- 用户列表每行新增 **「读聊天记录」勾选** 与 **「读取聊天记录」按钮**：按钮会读该会话在本机的聊天记录（`wxbot.read_history_text()`，纯读库、不操作界面），交给模型提炼**「我」这一方的说话风格**与近期上下文，存成 `HistoryProfiles/<昵称>.md`（另存 `.meta` 记录生成时间）。
- **启用后该用户不再使用他原来选的 Prompt 文件**（`get_user_prompt()` 优先返回风格档案）；核心记忆、`UPLOAD_MEMORY_TO_AI` 这些规则照旧生效 —— 记忆合并逻辑抽成 `_apply_memory_to_prompt()`，档案和 prompt 走同一条路。
- 勾选状态存在 `HISTORY_STYLE_USERS` 名单里。前端用「隐藏域 + 勾选时写入昵称」的方式提交，避免未勾选的复选框不随表单提交导致名单与昵称错位（`syncHistoryModeFields()`，保存前和勾选时都会同步）。
- 新配置项：`HISTORY_PROFILE_DIR`、`HISTORY_READ_LIMIT`（默认 60 条）、`HISTORY_PROFILE_MAX_CHARS`（默认 3000 字）。
- **`HISTORY_PROFILE_MODEL`（档案生成模型）**：留空就跟「Chat 模型」一致，填了就用这个模型名生成档案 —— API 地址与 Key 仍沿用 Chat 那一套，只换模型名。典型用法是 Chat 挂本地慢模型、把档案生成交给一个快模型。界面上给了下拉框 + 「获取可用模型」（列表来自 Chat 的地址），也可选手填；生成完成后弹窗会写明这次用的是哪个模型。注意这一栏改完要先「保存配置」，生成时读的是已落盘的 `config.py`。
- 后端路由 `POST /read_chat_history`；生成用的提示词固定要求：只写记录里确有的内容、不编造细节、600 字以内、结尾给「模仿要点」。

## 新增：按需读取聊天上下文（未启用风格档案的用户）

- 配置项 `ENABLE_CONTEXT_FETCH`（默认关）。开启后：
  1. **启动时预读**一次每个监听用户的最近聊天记录（`preload_history_contexts()`，跳过已启用风格档案的用户）；
  2. 每条消息先让模型判断「这条需不需要更多上下文」（`detect_need_history_context()`，与联网检测同一套路，优先用辅助模型）；
  3. 判「需要」时才**重新读库**（拿到此刻最新的记录），判「不需要」就一次库都不多读。
- 背景**合并进首条 `system` 消息**注入（`inject_history_context()`），不新开第二条 system —— 本地模型（llama.cpp / Ollama 系）的 GGUF chat template 见到非首位 system 会直接报错返回 500（`System message must be at the beginning.`）。文案里说明「我」是本机账号这一方、不要逐句复述。
- 可调 `CONTEXT_MESSAGE_LIMIT`（默认 30 条）、`CONTEXT_MAX_CHARS`（默认 2500 字）。

## 新增：模型配置可自定义 + 自动获取可用模型

- Chat / 辅助 / 识图 / 联网四个模型区各加 **「获取可用模型」** 按钮：按当前填写的 API 地址与 Key 调 `GET <base_url>/models`，把返回的模型填进下拉框（`POST /list_models`，15 秒超时，失败时把接口原文提示出来）。
- 拉回来的列表里若没有当前已保存的模型名，会自动切到「其它（自定义）」并把原名填进自定义输入框 —— 不会因为刷新列表把用户手填的模型弄丢。
- 自定义模型名沿用原有「其它」输入框，无需改动配置文件。

## 修正

- **配置界面现在会把 `config.py` 里缺失的新配置项追加进去**。此前 `update_config()` 只改写文件里已经存在的键，老 `config.py` 的用户在网页里填了新字段（例如这次的 `HISTORY_PROFILE_MODEL`）保存后会被静默丢掉，下次打开又变回空。追加只认登记过的键（`get_default_config()`），表单里的非配置字段不会混进去。
- 按需上下文不再新开第二条 `system` 消息（原因见上，实测会让本地模型整个请求 500，机器人当场不回话）。

## 修正：消息识别层（真机日志自查得出，2026年10月01日）

- **正文不再输出整坨 XML**。实测 5307 行里约 800 行（15%）交给模型的「正文」是原始 XML（`<msg><emoji …>`、`<?xml …<appmsg>`），其中 462 行还带着微信资源地址；现在按类型折成一行可读文本（`[动画表情]` / `[视频号视频] 标题` / `[文件] 名` / `[合并转发的聊天记录]` / `[引用消息] …` / `[红包] …` / `[位置] 地点`），复检 5307 行：**正文含 URL 从 462 行降到 14 行**（剩下 14 行是用户真的在发网盘/会议/文章链接），**XML 残片 0 行**。
- **「莫名识别到链接」的根因**：那些是表情与视频号卡片里的 CDN 下载地址（`vweixinf.tc.qq.com`、`wxapp.tc.qq.com` 的 `stodownload`），不是网页。现在兼容层只把卡片 `<url>` 里的**网页**地址当链接，抓取前再过一道微信资源域名黑名单；被拦下时日志会写「已忽略 N 个微信资源地址（不是网页链接）」，不再静默变成「提取不到有效文本」。
- **链接 / 引用 / 合并转发的判据第一次真正生效**。`get_message_row()` 给的原始列是 zstd 压缩帧（实测 336/336 行都是 `28 B5 2F FD`），而判据没解压就读 → 结果 5307 行里判成 link 的有 **0 条**，等于这段代码一直是死的。现在解码后再判：真库里判出 **52 条链接**（全是 `mp.weixin.qq.com/s?…` 这类文章）、引用 131、合并转发 59，且资源地址 0 条。
- **群聊的「按需上下文」不再恒空**。`search_contact` 覆盖不到群（实测 5/5 个群按群名读不到，空名字还会误命中 `notifymessage` 这种假成功），现在解析不到时按 `nickname_map()` 反查群名：6 个群里 5 个读到内容（112–517 字），空名/查不到的输入返回 `(None, "")`。
- **联网失败不再伪装成搜索结果**。以前在线 API 出错时返回一句「抱歉，在线搜索功能暂时出错了。」，而这句话会被当成"联网搜索到的参考信息"塞进主模型提示词 —— 表现就是「联网结果有时是空的」。现在鉴权/欠费类错误（401/402/Invalid token/余额）单独报一行明说地址与原因，并返回 None 走常规回复。
- **风格档案改成「生成即启用」**。以前生成档案和勾选启用是两步，中间页面一刷新勾选就丢：实测档案 17:19:54 落盘、配置 17:20:08 保存，`HISTORY_STYLE_USERS` 仍是空表，于是静默回落 prompt 人设。现在 `/read_chat_history` 成功后直接把昵称写进名单，弹窗说明「已自动勾选并写入 config.py」，机器人运行时也会提示下一条消息起生效。
- **启动自检会报人设来源**：每个监听用户打印「风格档案（大小/路径/生成时间）」或所用 prompt 文件；档案文件在但名字不在名单里时，明确警告「有档案但未启用」并给开启方法。

## 说明

- 风格档案与上下文都只读本地微信数据库、不驱动界面；但**聊天记录内容会进入模型上下文**（含发给 API 服务商的部分），介意隐私就别开。
- 读库走的是与 bot 同一份解密缓存；wechatauto 1.2.4 起并发打开同一库的中间产物按 pid+线程唯一命名，配置编辑器和 bot 同时读不会互相踩。

---

# v2.2.6.1 (2026年09月25日)

## 打包修正：一键启动器进源码包

- `Run.exe`（10 KB 的 .NET 启动器，负责装依赖并打开 Web 配置页）此前只在 GitHub 仓库里，PyPI 的两份制品都没有它；现在通过 `MANIFEST.in` 把它和仓库根目录的 `__init__.py` 一起纳入 **sdist**。
- `__init__.py` 里的 `os.system('Run.exe')` 改为按**自身所在目录**用绝对路径调用：原来的写法要求调用者的当前目录正好是项目目录，从别处 `import` 会静默失败。非 Windows 或文件缺失时安静跳过，不影响正常导入。
- 说明：wheel 不适合放启动器 —— pip 装出来的目录里没有 `requirements.txt` 与项目源码，启动器第一步就会失败；需要用启动器的用户请下载源码包（tar.gz）解压后运行。

---

# v2.2.6 (2026年09月25日)

## 依赖更新：wechatauto-replica >= 1.2.4.1（微信 4.1.15 上发送会直接失败）

### 为什么必须抬下限
`wechatauto-replica 1.2.4` 才修好微信 4.1.15 的**收起式搜索入口**。在 4.1.15.13 上，低于 1.2.4 的版本 `open_chat` 会直接失败——机器人根本发不出去消息。此前下限停在 `>=1.2.0`（`requirements.txt` 更是停在 `>=1.0.4`），用户装到老版本就会表现为「收到消息但发不出去」。

- `pyproject.toml` / `requirements.txt` 统一为 `wechatauto-replica[guia]>=1.2.4.1`
- 该版本还带 `_open` 并发修复、`get_messages` 负数入参改为空返回

## 新增：接入 wechatauto 1.2.x 的新能力

1. **群消息发送者身份**（1.2.4.1）：`WxMessage.sender_wxid` 是真 wxid，`sender` 是备注/昵称。此前群里的**图片/文件/语音**只能解析出一个数字 ID，日志和给模型的上下文里都是无意义的数字；现在同样能认出人（库侧实测非文本 0% → 99.6%）。群聊图片/表情识别完成后也会补上发送者。
2. **语音取不到音频的原因**（1.2.4.1）：`WxMessage.voice_note()` 区分「微信没把音频落盘（要在微信里播放过一次）」和「库/索引读不到」，并随语音消息一起进入模型上下文，不再只给模型一个空的 `[语音消息]:`。
3. **防撤回**（`RecallGuard`）：`ENABLE_RECALL_GUARD` 开启后把监听会话的消息镜像到本地（只读微信库 + 写自己的镜像目录 `~/Documents/wechatauto_recall`，不操作界面），新增 `/撤回`（`/rc`）指令查看被撤回的原文。监听开始前就被撤回的救不回来，会明确显示「原文没救回来」。
4. **朋友圈查询**（纯读 `sns.db`，不打开微信界面）：新增 `/朋友圈`（`/pyq`）指令，查看当前聊天对象最近 N 条动态（时间、正文摘要、图/视频/赞/评论数）。配置项 `ENABLE_MOMENTS_COMMAND`、`MOMENTS_QUERY_LIMIT`。
5. **群成员**：`WeChat.GetGroupMembers()`（静态读库），配合 `sender_wxid` 可以认出不在通讯录里的群成员。

## 新增：识图接上 DeepSeek（官方 API 已支持图片输入）

- Web UI「图片/表情包识别配置」的服务商下拉新增 **DeepSeek官方**，模型下拉自动给出 `deepseek-flash`。
  请求体与现有 Moonshot/WeAPIs 路径完全一致（`image_url` + base64 data URL、图片放在 user 消息里），所以沿用的还是原来那一组配置字段：
  - 接口：`https://api.deepseek.com/chat/completions`，模型 `deepseek-flash`
  - API Key 填 DeepSeek 官方 Key（与 Chat 的 `DEEPSEEK_API_KEY` 可以不同，填在识图区块的 API Key 里）
  - 文档：https://api-docs.deepseek.com/zh-cn/guides/vision
  - 用第三方中转（如 WeAPIs）的，仍可在服务商里选「其它/WeAPIs」并手填支持识图的 deepseek 模型名
- 顺手改：
  - 图片 MIME 按扩展名给（png/gif/webp/jpeg）。原来统一声明 `image/jpeg`，对按格式校验的服务端有被拒风险。
  - 识图接口非 200 时把服务端返回体写进日志 —— 换服务商最容易踩请求体不合规（例如图片没放在 user 消息里），而 `raise_for_status` 抛出的异常不带响应体，光看异常看不出来。
  - `recognize_image_with_moonshot` 改名 `recognize_image`：它早就不只服务 Moonshot 了。

## 新增功能：防撤回 / 朋友圈（多开关 + 多指令）

### 防撤回
- `/撤回 10`（或 `/rc 10`）：临时指定条数，最多 50（不写数字默认 5）。
- `/撤回统计`（或 `/rcs`）：本会话一共被撤回多少次、谁最常撤回（前 3）、最近一次是什么时候。
- **撤回提醒**（`ENABLE_RECALL_NOTICE`，默认关）：发现新的撤回时，机器人主动往**那个会话**发一条带原文的提醒。首轮只建立水位，不会把历史记录翻出来重发；同一条只发一次；原文没救回来会写明。
- 三个可调项：`RECALL_BACKFILL`（启动时每会话回填多少条历史，0 = 不补）、`RECALL_SCAN_INTERVAL`（扫描间隔秒）、`RECALL_SCAN_LIMIT`（每轮每会话重读条数）。

### 朋友圈
- `/朋友圈 老王`：查看指定昵称/备注的人最近动态；`/朋友圈 10`：临时指定条数。
- `/朋友圈互动`（或 `/pyqi`，`ENABLE_MOMENTS_INTERACTIONS`，默认关）：谁赞了、谁评论了你的朋友圈（带未读标记）。属账号社交信息，默认关闭。
- **朋友圈监听**（`ENABLE_MOMENTS_WATCH` + `MOMENTS_WATCH_INTERVAL`，默认关）：轮询监听对象的新动态，等对方下次发消息时随上下文一起给模型（例如对方刚发了动态，机器人聊天时就知道）。纯读本地 `sns.db`，首轮只建水位。
- 兼容层新增 `WeChat.GetNickname()`（wxid → 备注/昵称），用于把动态发布者对到「用户列表」里填的名字。

### 网页
- 配置页的「防撤回」「朋友圈查询」两个面板改成**以开关和输入框为主**（新增 5 个开关/数值项），原理性长文移到帮助页。
- 帮助页 `/bzwd` 的这两节改成「能做什么 / 注意」的功能清单，并列出全部指令与开关。

## 修正

- **默认节流档位改为 `fast`**：wechatauto 1.2.3 起对外发写动作默认按 `natural` 档限速（间隔 2.5~6s、120s 内 6 次后冷却 30~75s），会把本项目的分段回复拖住。现在兼容层用 `os.environ.setdefault("WECHATAUTO_RHYTHM", "fast")` 设为快档（间隔 0.6~1.4s、20 次/120s），用户自己设的同名环境变量仍然优先。
- `GetAllSubWindow()` 的会话上限从 50 提到 500（与 wechatauto 自己的监听发现一致）：此前「最近 50 个会话之外」的群聊会判不出类型。

---

# v2.2.5 (2026年08月31日)

## Bug 修复：WAL 合并后数据库缓存损坏导致死循环

### 问题根因
WAL 合并把过期/错位页写进解密缓存后，`_check_merged` 只用 `SELECT count(*) FROM sqlite_master` 校验——这只查 schema 树，数据页已损坏却依然通过。缓存 stamp 又标记为"已是最新"，于是后续每秒轮询都复用这份坏缓存，反复抛 `database disk image is malformed`，清缓存重建后同样复现（因为合并结果照样逃过校验），形成死循环。

### 修复内容
1. **`_check_merged`**：改用 `PRAGMA quick_check` 全库校验（含数据页/索引页），合并结果一损坏立即触发全量重建重试（db.py:974）
2. **新增 `_invalidate_cache()`**：清空 workdir 中全部解密 .db/.stamp 缓存（保留 keys.json），日志输出「已清 N 个缓存文件等待重建」（db.py:1131）
3. **查询统一入口 `_run_msg_query`**：`get_messages`/`get_new_messages`/`get_message_row`/`_find_media_rows` 查询命中 malformed 时清缓存→重建→自动重试一次，彻底恢复则抛给 Listener 跳过本轮，不再卡死（db.py:1180）
4. **`_msg_conn` 修复**：命中连接之外的分片库连接立即关闭，避免 Windows 下删除缓存文件被占用（db.py:1151）

### 验证
- 损坏数据页时旧校验通过但 SELECT 抛 malformed、新校验返回 False
- 模拟「首次损坏→清缓存重建→重试成功」与「持续损坏→重抛被 Listener 兜住」两条路径均通过

### 依赖变更
- wechatauto-replica 最低版本要求提升至 1.2.0（包含上述修复）

---

# v2.2.4 (2026年08月17日)
# 更新日志 / CHANGELOG

本文件记录了WeChatBot_WXAUTO_SE相对于原始KouriChat项目的主要修改历史。

## 重要说明
- 本项目基于KouriChat项目进行了大量修改和重构
- 由于修改范围广泛且深入，无法精确标注每处修改的具体日期
- 所有修改均在2026年期间完成，遵循GPL-3.0许可证

# v2.2.4 (2026年08月17日)
- 修复首条消息响应延迟约 40 秒的问题：聊天类型判断改为优先读取监听缓存（O(1)），不再全量扫描会话
- wxbot 新增 GetListenChatType() 接口，bot 的 get_chat_type_info() 优先使用监听缓存，未监听时才回退全量扫描
- 感谢 @liyifu-2026 提出的优化建议与方案

# v2.2.3 (2026年08月16日)
- 兼容层接上 wechatauto 新能力：拍一拍（WxMessage.tickle）、撤回消息（select_option('撤回')）、语音通话（WeChat.VoiceCall）——UIA 热激活 + OCR，委托 wechatauto 1.1.x 的 Chat.Poke / Chat.RecallLastMessage / Chat.VoiceCall
- 语音通话不再降级跳过（原返回 False），现在真正发起（需 UIA 驱动可用）

# v2.1.6 (2026年01月16日)
- 现已支持 WeChatBot 4.1.6.46 版
- 删除一些不必要的代码
- 优化启动速度
- 其他等下个版本再更新

# v2.1.5 (2026年01月14日)
- 修复授权失败问题
- 优化逻辑


## v2.1.4 (2026年1月07日)
- 修复了一些BUG
- 重写部分代码


## v3.24 (2025年9月13日)
- Bot学会了识别拍一拍，并可以在回复中使用[tickle]和[tickle_self]来拍一拍用户和机器人自己
- 学会了使用撤回功能，可以在回复中使用[recall]来撤回机器人上一条发送的消息
- 增加核心记忆功能，记忆片段可以自行选择保存在Prompt当中或核心记忆文件当中
- 趣味论坛功能的头像设置修改为从本地上传图片作为头像
- 新增/总结（或/ms）指令，可以立即进行一次临时记忆总结成记忆片段
- 新增选择旧版本文件夹并一键完整导入prompts、emojis等数据功能
- 完善ext报错处理
- 修复其它bug并优化使用体验

## v3.23 (2025年8月20日)
- 新增趣味实验室-角色论坛功能（可以让你喜欢的角色发布论坛帖子！欢迎尝鲜！）
- 新增指令功能：可控制重启、主动消息、语音通话和清除记忆
- 完善记忆整理功能，避免'utf-8' codec can't decode byte...问题
- 修复给群聊设置备注后会识别成私聊的问题
- 完善更新器使其支持国内更新源
- 针对NoneType object has no attribute 'strip问题进行优化
- 修复其它bug并优化使用体验

## v3.22.1 (2025年7月12日)
- 新增一键排查程序问题功能
- 为图片识别和表情包识别增加重试机制，提高识别成功率
- 为文本消息和表情包发送增加重试机制，提高发送成功率
- 修复程序启动时微信主界面没打开导致消息发送失败
- 修复手机端打开配置编辑器出现显示异常问题
- 隐藏了网页端Api Key避免泄露
- 优化使用体验

## v3.21.1 (2025年6月23日)
- 修复3.21群聊问题
- 修复了引用消息无法识别的问题
- 新增对合并转发消息的识别功能，并且支持识别合并消息中的图片
- 支持了遇到敏感词检测时自动清除上下文功能，避免反复报错问题
- 修复了表情包识别的裁切问题
- 修复部分用户会出现图片保存失败的问题
- 修复小概率出现not supported between instances of 'int' and 'str'问题
- 优化微信版本检测体验
- 修复其它已知问题

## v3.20 (2025年6月14日)
- 新增辅助模型功能，可以使用辅助模型进行表情包、联网、定时提醒判断以减小消耗
- 主动消息支持屏蔽群聊
- 现在支持全后台微信操作并大幅度优化微信自动控制的性能
- 语音通话和表情包识别不再需要弹出微信界面
- 现在微信语音设置为非简体中文也能正常使用程序
- 配置编辑器新增恢复默认设置按钮
- 支持了微信版本检测
- 优化聊天效果修复一些聊天时的小bug

## v3.19 (2025年5月25日)
- 程序自动重启后主动消息时间不再重新计时
- 修复换行符会被移除的问题
- 新增强制移除括号及其中内容功能
- 修复3.18版本在python3.8-3.9无法运行的问题
- WeAPIs新增Claude4

## v3.18 (2025年5月17日)
- 修复程序自动重启后配置编辑器显示程序未启动的问题
- 修复重复启动Bot导致一条消息回复两次（甚至多次）
- 优化定时提醒识别逻辑，现在使用claude模型也能正常设置定时提醒
- 修复其它已知问题

## v3.17 (2025年5月15日)
- 配置编辑器全新升级，更加直观易用，针对手机端优化显示效果
- 配置编辑器支持删除用户的上下文临时记忆
- 新增快速上手页面方便新用户快速完成配置
- 群聊支持设置触发回复关键词和回复概率
- 新增定时重启功能以解决程序长时间运行后回复速度变慢问题
- 增加了配置文件校验避免缺项导致程序无法运行
- 接收语音消息时增加了延迟提高识别成功率
- 修复时间戳清理不干净导致回复带']'的问题
- 修复其它已知问题

## v3.16 (2025年5月7日)
- 修改图片保存逻辑，避免保存失败导致图片无法识别
- 支持设置用户与AI的对话上下文轮数
- 重启程序不再损失上下文记忆
- 新增内存监控，当内存超过阈值时自动清理避免拖慢程序运行
- 兼容Gemini新思考模型回复，避免输出思考过程
- 修复无strip报错:未知错误：'NoneType' object has no attribute 'strip'
- 新增获取回复失败时自动重试功能
- 修复其它已知问题

## v3.15 (2025年4月24日)
- 新增读取链接和卡片链接内容功能
- 修复识图功能可能导致微信崩溃的问题
- 允许自行决定是否以换行符分隔消息
- WeAPIs新增Gemini 2.5 Pro支持
- 修改flask配置以便开放端口
- 去除消息队列的五条消息限制
- 修复其它已知问题和优化使用体验

## v3.14 (2025年4月16日)
- 新增定时提醒功能并支持拨打语音通话提醒
- 新增联网搜索功能
- 新增从历史版本的config.py文件导入配置功能
- 改善图片识别功能，提高识别成功率
- 现在可选是否允许AI读取Prompt当中的记忆片段
- 现在允许自定义识图模型
- 修复监听列表有多个人时主动消息无法正常使用的问题
- 增加使用文档链接
- 更新器增加备份重要文件功能
- 修复其它已知问题

## v3.13 (2025年4月7日)
- 优化logging和取消.venv环境以避免拖慢bot运行速度

## v3.12 (2025年4月6日)
- WeAPIs新增豆包模型支持
- 现在可以在网页端查看日志信息
- 修复wxauto文件被占用导致程序停止运行的问题
- 修复无法获取新记忆片段时间的问题
- 不再保存自己发送的图片或表情包
- 不再输出查询Bot状态消息
- 修复更新器无法下载更新的问题
- 修复其它已知问题

## v3.11 (2025年4月3日)
- 现在支持接收语音消息（需要在微信 设置-通用设置-打开'聊天中的语音消息自动转文字'）
- 实现了后台收发消息，修复滑动微信窗口会重复接收消息的问题
- 为时间轴增加了显示当前星期几的功能
- 改进了记忆功能当中ai与用户的称呼（现在使用prompt文件名作为ai对自己的称呼，用用户微信名作为ai对用户的称呼）
- 优化了提示词生成功能，避免默认人设对提示词生成造成影响
- 优化了部分页面的显示，为prompt编辑页面增加字数显示
- 修复了其它一些bug

## v3.10 (2025年3月16日)
- 新增自定义表情包分类功能
- 新增密码登录功能并支持修改网页端口
- 修复主动消息未带时间戳的问题
- 完善法律信息
- 优化配置编辑器页面
- 修复其它已知问题

## v3.9 (2025年3月6日)
- 修复主动消息时间无法配置为小数的问题
- 新增WeAPIs接口:支持GPT、Grok、Claude、Gemini、Deepseek R1联网版等多种全新模型
- 修复了一些已知的问题

## v3.8 (2025年3月3日)
- 修复了配置未保存但仍然显示保存成功的问题
- 修复等待时间无法设置为小数的问题
- 新版本的更新器更新时可以保留config.py的内容

## v3.7 (2025年3月2日)
- 修复config.py可能被清空的问题
- 修复emojis/False不存在
- 修复输出可能带时间的问题
- 修复了记忆重要度功能和淘汰功能
- 优化文本

## v3.6 (2025年2月27日)
- 现在可以为微信用户自由分配Prompt
- 增加依赖包
- 完善Run.bat
- 修复bugs
- 增加错误提示

## v3.5 (2025年2月25日)
- 增加自动更新功能

## v3.4 (2025年2月25日)
- 新增提示词生成器

## v3.3 (2025年2月23日)
- 新增群聊功能
- 增加自定义API提供商功能

## v3.2 (2025年2月19日)
- 替换lf换行为crlf解决使用Run.bat无法正常启动程序的问题

## v3.1 (2025年2月19日)
- 完善readme.md和文本

## v3.0 (2025年2月19日)
- 新增记忆功能
- 新增识别情绪回复表情包功能

## v2.2 (2025年2月19日)
- 新增网页prompt编辑器
- 新增网页端启动Bot

## v2.1 (2025年2月18日)
- 新增功能开关
- 优化启动程序

## v2.0 (2025年2月18日)
- 新增Web UI

## v1.2 (2025年2月13日)
- 优化使用体验
- 优化聊天体验

## v1.1 (2025年2月13日)
- 增加Run.bat

## v1.0 (2025年2月12日)
- 优化多用户聊天体验
- 支持为每个用户分配单独的Prompt
- 增加识图功能
- 智能消息队列，自动调整消息间隔
- 支持时间感知
- 自动发送表情包

## 许可证合规声明
- 本项目保持与原项目相同的GPL-3.0许可证
- 保留了原项目的版权信息和归属
- 所有修改均公开透明，遵循自由软件原则
- 用户享有与原项目相同的自由软件权利
