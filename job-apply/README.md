# 自动投简历助手（job-apply）

用本机 Chrome（常驻共享窗口）+ 轻量 CDP 驱动你自己已登录的 **猎聘 / BOSS直聘 / 智联招聘 / 前程无忧** 四个账号，按规则筛选后自动投递。
纯本地脚本，不调用大模型，不消耗 DeepSeek 余额。

## 铁律

1. **隐私红线**：个人信息（简历/姓名/电话/邮箱/cookie）只能在上述**四个招聘网站**内流转，绝不发往任何第三方服务/API。
2. **不碰密码**：只复用你手动扫码登录后的浏览器资料（`profiles/liepin/` 是共享窗口的资料目录），脚本里没有密码。
3. **真人节奏**：每天有上限、每次间隔随机；遇到验证码——智联/猎聘/BOSS 停下交给人工；前程无忧滑块已获用户授权由脚本代拖（`slider_track.human_drag` 拟人轨迹；失败刷新重试一次，仍不行再交给人工）。
4. **不伪装指纹、不换 IP、不硬闯**。

## 为什么不用 Playwright 直接启动

猎聘等站点检测自动化浏览器（`navigator.webdriver`、调试域）会把页面清成 `about:blank`。
所以用**普通方式启动 Chrome**（`--remote-debugging-port=9333` + `profiles/liepin/`），原生 CDP WebSocket 发
导航 / 读 DOM / JS / 真实鼠标点击 / 拖动 / 文字输入；不启用会被检测的 Runtime 等调试域。
**一个 Chrome 进程、四个平台各一个独立窗口**（`start.py` 调 `core.tile_platform_windows()` 用 CDP `Browser.setWindowBounds` 把四个窗口在屏幕上 2×2 平铺：左上猎聘 / 右上 BOSS直聘 / 左下智联招聘 / 右下前程无忧，方便同屏展示）；窗口常驻；`core.Chrome(platform, start_url)` 按域名找到对应标签页，没有就新开一个。四个窗口共享同一个资料目录与登录态。

## 文件

| 文件 | 作用 |
|---|---|
| `core.py` | 常驻 Chrome + 轻量 CDP（导航、JS、截图、真实鼠标点击/拖动、投递记录读写） |
| `platforms.py` | 四平台登录页/首页/登录检测配置 |
| `login.py` / `check_login.py` / `open_logins.py` | 扫码登录 / 验证登录态 / 一次打开多个平台登录页 |
| `rules.py` | 筛选规则：外包/驻场/派遣、招转培骗简历、僵尸岗、学历、**工厂/工业管理系统类排除**、薪资（按期望职位城市底线 + 必须 13 薪及以上）、简历匹配 `resume_fit`、相关度打分 |
| `config.json` | 关键词、城市码、规则阈值、`expectations`（期望职位薪资）、`apply.ai_note`（AI 投递说明文案） |
| `search.py` / `apply.py` | **猎聘** 搜索 / 投递 |
| `boss_search.py` / `boss_apply.py` | **BOSS直聘** 搜索 / 投递 |
| `zhaopin_search.py` / `zhaopin_apply.py` | **智联招聘** 搜索 / 投递 |
| `job51_search.py` / `job51_apply.py` | **前程无忧** 搜索 / 投递 |
| `slider_track.py` | 拟人滑块拖动轨迹（给 51job 阿里云滑块「拖动到最右边」用：慢逼近 → 谷底犹豫 → 末端甩鞭 → 收尾/回拉，带 y 漂移/量化/停顿，CDP 按时间调度注入） |
| `waits.py` | 统一等待/节奏：所有 `sleep` 走这里，`config.json → waits` 可调倍率/上限/搜索与投递间隔，支持条件等待 |
| `job_cache.py` | 已淘汰岗位缓存（`data/rejected_jobs.json`）：详情规则/简历匹配淘汰的岗位在 TTL（默认 7 天）内不再重复打开详情页；岗位信息变化（指纹不同）自动失效 |
| `config_check.py` | 配置校验：占位符/缺字段/类型错误启动即报错（`python config_check.py`） |
| `publish_repo.py` | 同步脱敏副本到 GitHub 仓库并扫描敏感信息，支持 `--check-only` / `--commit --push` |
| `tests/` | 标准库 unittest 单测：规则/正则/时间解析/重试退避/缓存/并发保存/每日上限/介入判定/配置校验 |
| `send_resumes.py` | **对方消息自动处理**（索要简历 → 发简历，每岗位只投一次；单纯聊天 → 回复 `config.json → apply.auto_reply` 自动回复语，每岗位只回一次；只检查最近 14 天内沟通的岗位；猎聘/BOSS/智联；每次投递任务开始时（第 0.5 步）运行；`--platform` / `--job` / `--days` / `--submit`） |
| `recon.py` / `diag.py` | 页面侦察 / 诊断 |
| `data/` | `jobs_*.json`、`candidates_*.md`、`applications.json`（投递记录）、`screenshots/` |
| `profiles/liepin/` | 共享 Chrome 的资料目录（含四个平台登录态；勿分享） |

## 用法

```powershell
cd <你的 job-apply 目录>
$py = ".venv\Scripts\python.exe"

# 登录（首次）：Chrome 窗口里手动扫码
& $py -X utf8 login.py liepin      # 或 boss / zhaopin / job51
& $py -X utf8 open_logins.py       # 一次打开 BOSS/智联/前程无忧 登录页

# 搜索 + 筛选（每个平台）
& $py -X utf8 search.py            # 猎聘 → data/jobs.json
& $py -X utf8 boss_search.py       # BOSS → data/jobs_boss.json
& $py -X utf8 zhaopin_search.py    # 智联 → data/jobs_zhaopin.json
& $py -X utf8 job51_search.py      # 前程无忧 → data/jobs_job51.json

# 对方索要简历 → 发简历（每岗位一次）；对方单纯聊天 → 回复自动回复语（每岗位一次）；只查最近 14 天沟通的岗位（--days）
# 默认演练（只检测不发送）；--submit 才真正发送；--platform liepin|boss|zhaopin；--job <id>；--days 14（0=不限）
& $py -X utf8 send_resumes.py                                   # 演练：只检测
& $py -X utf8 send_resumes.py --platform boss --submit          # 真实发送（BOSS直聘）

# 配置校验 / 单元测试 / 发布脱敏副本
& $py -X utf8 config_check.py
& $py -X utf8 -m unittest discover -s tests
& $py -X utf8 publish_repo.py --check-only

# 投递（默认演练，不点投递按钮；加 --submit 才真实投递；--limit N；--job <id>）
& $py -X utf8 apply.py        --limit 3 --submit
& $py -X utf8 boss_apply.py   --limit 2 --submit
& $py -X utf8 zhaopin_apply.py --limit 2 --submit
& $py -X utf8 job51_apply.py  --limit 2 --submit

# 猎聘演练会点「聊一聊」，该岗位按钮会变成「继续聊」，正式投递时会被当作 contacted_before 跳过；
# 用 --resume-contacted 让「继续聊」的岗位继续走完发说明 + 发简历 + 立即投递：
& $py -X utf8 apply.py --job 81361541 --submit --resume-contacted
```

## 四平台投递链路

- **猎聘**：详情页「聊一聊」→ 对话窗发 AI 投递说明 →「发简历」→「选择附件简历」弹窗点「立即投递」→ 核对「我的投递」页。
- **BOSS直聘**：详情页「立即沟通」（自动发默认问候）→ 对话窗发 AI 投递说明（Enter 发送）→ 按钮变「继续沟通」即成功。
  「发简历」按钮 BOSS 限制“双方回复后可用”，所以投递=立即沟通+AI说明。
  搜索页薪资是加密字体读不出，只能详情页读；列表页无发布时间（详情页有「页面更新时间」）。
- **智联招聘**：详情页「立即投递」→ 选择简历弹窗「立即申请」→ 成功提示「已向对方发送简历和打招呼语」→ IM 会话页发 AI 投递说明 → 核对按钮变「已投递」。
  坑：新手引导遮罩 `im-message-entry-guide__mask` 会盖住按钮（点击前移除）；窗口窄时按钮可能在视口外（点击前 `scrollIntoView`）。
- **前程无忧**：详情页右上「立即投递」→ 选择简历弹窗「立即申请」→ 核对；网页端无文字聊天（只有微信扫码沟通），**AI 说明发不了**。
  风控：连开约 6~11 个详情页会弹滑块「访问验证」（2026-12-28 起换成阿里云验证码 2.0：`#WAF_NC_WRAPPER` 弹窗 / 整页「访问验证 别离开…请按住滑块，拖动到最右边」；把手 `#aliyunCaptcha-sliding-slider`、轨道 `#aliyunCaptcha-sliding-text-box`）→ 服务端有行为/轨迹校验，平滑曲线拖动会被判 `VerifyCode=F001`（风控：轨迹像机器），页面显示「验证失败，请刷新」。`job51_apply.py → drag_slider()` 改用 `slider_track.human_drag` 拟人轨迹（慢逼近 → 谷底犹豫 → 末端甩鞭 → 收尾/回拉，落点故意多拖 5~12px 钳在右端）；**2026-12-28 19:08~19:20 实测：整页版连续 3 次 `T001` 通过（含 `drag_slider` 应用内路径）；详情页弹窗版（轨道 320 宽）拖过 1 次失败，待再遇确认**。失败刷新页面重试一次，仍不行才 `wait_captcha_clear` 等人工，再不行记 `blocked_by_captcha` 停止本轮。通过后 WAF 下发 `acw_sc__v3`（约 24 分钟）/`ssxmod_itna*`（约 30 分钟）cookie，有效期内不再弹滑块；被拦截后约 20~30 分钟自动解除。

## 对方消息自动处理（`send_resumes.py`）

- **时机**：每次投递任务开始时（`auto_run.py` 第 0.5 步；SKILL 手动执行也同样先做）。处理的是「上一轮投递之后」对方发来的留言。
- **范围**：各平台会话列表里**最后一条不是我们发的（对方有回复）且列表时间在最近 14 天内**的会话——不限是否本系统投递的岗位（HR 主动来消息的「新招呼」也算）；超过 14 天前沟通的不再检查（`--days` 可调，默认 14；0=不限）。列表时间解析：`HH:MM`/`昨天`/`星期X`/`M月D日` 等，解析不了就跳过。
- **判定**：只看「对方在我方最后一条消息之后」的留言（同一轮两类动作二选一、不叠加）：
  - **对方在索要简历 → 直接投递简历**：文字命中（发/给/提供/传 + 简历、简历 + 发/看看、求/方便/需要 + 简历 等，带「不用发/简历不合适/已收到」等否定排除）；**BOSS「求简历」卡片**（「我想要一份您的附件简历，您是否同意 拒绝 同意」）与**智联「我想要一份你的简历，你是否同意？」卡片**也算。**同一会话从头到尾只投递一次**（之后对方再要也不重复发，也不再回自动回复语）。
  - **对方只是聊天（不是索要简历）→ 回复自动回复语**：文案 `config.json → apply.auto_reply`：`text` 是正文；`github_url` 填了之后自动在末尾追加 `github_text`（`{url}` 替换为链接）；`enabled=false` 可关闭。**同一会话从头到尾只回复一次**。
  - 同一轮二选一（索要简历优先）；但简历已处理过（已发 / 职位已下线 `skipped_job_closed`）而对方还发过聊天消息 → 仍按「单纯聊天」补回一次自动回复（`decide_actions(..., has_chat)`）。
- **发送**：自动回复 = BOSS `#chat-input`(Enter/发送)｜猎聘 `textarea.im-ui-textarea` + 发送按钮｜智联 `textarea.im-sender__input` + `im-sender__send-btn`；简历 = BOSS「发简历 → 确定」（**对方发过「求简历」卡片时点「发简历」直接发送、不弹确认框** → 轮询新消息含「简历/已发送」即算成功）；猎聘「发简历 → 立即投递」；智联「同意/发附件」或「发简历 → 选择简历 → 发送」；前程无忧无文字聊天跳过。
  - 文字发送后**按消息列表校验**（`.im-ui-message-item` / `.chat-record .message-item` / `.im-message__bubble` 是否出现该文本），不用 body.innerText（输入框里的文字也会算进去）；平铺小窗口下发送按钮在视口外时改 JS click。
  - 智联索要卡片：点「同意/发附件」成功后卡片变「已同意」（`.im-msg-11__processed--agree`）+ 可能 toast「发送简历成功」，**不一定新增消息气泡** → 以此作为成功依据。**弹窗报「该职位已下线或删除」→ 无法发送，记 `skipped_job_closed`（不再重试）**；开新会话前先关残留 `.im-dialog`（`.im-dialog__close`），点会话后等 header 姓名匹配再处理。
- **去重**：`data/resume_requests.json`（`handled`=简历已发或 `skipped_job_closed`、`replied`=自动回复已发，键=`<平台>:conv:<会话标识>`（BOSS `公司|HR名`、猎聘 toImid、智联 sessionId），每个会话各只做一次；`log` 记录每次检测/发送）。
- 默认演练（只检测），`--submit` 才真正发送；`--platform` / `--job`（key/岗位包含该字符串）/ `--days` 过滤。

## 城市码 / 筛选偏好（代码不内置任何个人偏好，全部来自 config.json 与运行时画像）

- 城市码（各平台搜索的城市参数名不同，填到 `config.json`；在对应平台搜索页选好城市后，地址栏 URL 里带的就是城市码）：
  - 猎聘：`cities`（`["<城市码>", ...]`；搜索页 URL 的 `city` / `dq` 参数；全国用 `410`）
  - BOSS直聘：`boss_cities`（`zhipin.com/web/geek/jobs?...&city=<城市码>`）
  - 智联招聘：`zhaopin_cities`（`{"城市名": "城市码"}`；`zhaopin.com/jobs/?jl=<城市码>&kw=...` 的 `jl` 参数）
  - 前程无忧：`job51_cities`（`["<城市码>", ...]`；`we.51job.com/pc/search?...&jobArea=<城市码>`）
- **筛选偏好不入库、不在代码里**：城市、期望薪资、简历技能词等属于使用者的简历信息，实际运行时由 `profile.py --refresh` 从四个平台的**在线简历 + 期望职位**读取，写入 `data/profile.json`（不入库）：
  - `expectations`：各城市期望薪资 → 薪资底线按它判定（薪资下限 ≥ 该城市期望下限）；读不到时兜底用 `config.json → rules.expectations`；
  - `resume_terms`：在线简历里识别出的技能词 → `resume_fit` 用（JD 至少命中 `min_positive` 个）；
  - 提取技能词用的词典：`config.json → profile.term_dict`（不配则用 `profile.py` 里的通用技术词表兜底）。
- `config.json` 里由使用者自己填的偏好项（`config.example.json` 里都是占位符/空值）：`keywords`、`cities`、`boss_cities`、`zhaopin_cities`、`job51_cities`、`rules.title_include` / `rules.title_exclude`（岗位名方向词）、`rules.ai_terms` / `rules.fe_terms`（相关度加分词）、`rules.salary_min_k`、`rules.expectations`、`resume_fit.resume_positive` / `resume_fit.resume_mismatch`、`profile.term_dict`。
- **通用规则（不涉及个人信息，写在 rules.py）**：
  - 接受猎头岗（`exclude_headhunter` 可关）；严格排除外包/驻场/OD/派遣/外包公司名单、**人力资源/劳务公司**（公司名或招聘方/顾问公司名含「人力资源/劳务派遣/劳务服务/人才服务/人力资本」；招聘方公司名取自猎聘详情页「猎头顾问 · XX公司」、BOSS `.job-boss-info`、智联 proxyName — 匿名化成「某XX公司」的外包岗靠它识别）。
  - **薪资**：必须标注 `require_months`（默认 13）薪及以上（14/15/16 薪也算）；薪资下限低于该城市期望底线 → 排除。
  - **工厂/工业管理系统类直接排除**：WMS/WCS/MES/MOM/PLM/ERP/SRM/SCADA/PLC/EMS、工控、工业自动化、工厂、车间、产线、仓储、制造执行、生产管理、设备管理、工业互联网，及工业自动化/电气机械/仪器仪表/整车制造/汽车制造/原材料/化工/冶金等行业。
  - **简历匹配（resume_fit）**：JD 至少命中 `min_positive`（默认 2）个**简历里有的技能词**（`data/profile.json → resume_terms`）；`resume_mismatch`（可选，config）只做记录、不排除。
  - **排序**：候选按岗位新旧排序（新发布优先；智联/前程无忧用卡片发布时间，BOSS 列表无时间暂按相关度）。
  - 投递前需过详情页复核（薪资/13薪/时间/活跃度/JD/简历匹配）；已投递自动去重。
- `AI 说明`：猎聘/智联/BOSS 会发 `config.json → apply.ai_note` 文案；前程无忧发不了。猎聘的说明发送**校验看消息列表**（`.im-ui-message-item`）而不是整页 innerText；2×2 平铺小窗口下「发送」按钮在视口外时用 JS click（2026-12-28 修复：之前 AI 说明没发出去却记成 note_sent=True）。
- **QQ 执行总结**：`auto_run.py → _finish_notify → send_qq_summary` 调 `<你的 qq-notify 目录>\notify.py`；失败自动重试 3 次（间隔 5s/10s）；qq-notify 取 token 时主地址失败会重试并走备用地址。

## SKILL 与自动化

- **SKILL**：`~\.claude\skills\resume-auto-apply\SKILL.md`（含 `references/platforms.md`、`references/rules.md`）。说“自动投简历”即可触发：`start.py` 打开四个平台并引导登录 + 四窗口 2×2 平铺（已登录直接继续）→ 第 0.5 步 `send_resumes.py`（最近 14 天沟通的岗位：索要简历发简历一次 / 单纯聊天回自动回复语一次）→ `profile.py --refresh` 刷新用户画像（**在线简历 + 期望职位**，规则自动随简历变化）→ 四平台搜索/演练/投递（**每个招聘平台一个子代理并行执行**）。若出现 `[SKILL_UPDATE_NEEDED]` 说明平台改版或策略变化，需要按 `references/platforms.md` 更新选择器/流程。
- **自动化（Windows 计划任务）**：任务名 `JobApplyAutoTwiceDaily`，每周一~周五 **10:00 与 15:00** 运行 `.venv\Scripts\pythonw.exe -X utf8 auto_run.py`（工作目录本目录；`register_task.py` 注册）。
  - `auto_run.py`：中国工作日判断（`chinese_calendar`，法定节假日/调休；非工作日跳过）→ `start.py` 检查登录并四平台窗口 2×2 平铺（未登录的平台本次跳过并记日志）→ **第 0.5 步 `send_resumes.py --platform <key> --submit`（每平台一个独立子任务：仅最近 14 天沟通的岗位——对方索要简历就发简历（每岗位一次）；对方单纯聊天就回自动回复语（每岗位一次））** → `profile.py --refresh` → **第 2 步 四平台并行** `*_search.py` + `*_apply.py --limit 5 --submit`（每平台一个线程/子进程，各用自己平台的窗口；单平台内节奏不变，总耗时 = 最慢的平台）→ `sync_outcomes.py` → `self_eval.py` → **第 4 步 异常判定 & 自动介入**（见下节）→ **QQ 执行总结通知**（见下节）。
  - **平台子代理**：在 Claude Code 里执行投递任务时（SKILL 标准流程），主代理为 4 个平台各启动一个子代理（Agent 工具，并行）分别负责该平台的 `send_resumes.py --platform <key>` → 搜索 → 演练/投递，主代理只做登录、画像、汇总确认和复盘（详见 SKILL.md 的「平台子代理」）。定时任务没有 Claude 子代理，由 `auto_run.py` 用线程池把四个平台并行跑（每平台一个子进程跑同样的链路，各用自己平台的窗口/标签页）。
  - 日志 `data/auto_runs/YYYY-MM-DD.log`、状态 `data/auto_status.json`、改版预警 `data/skill_health.json`；自动介入另有 `data/auto_runs/interventions.jsonl` 和 `data/auto_runs/interventions/`。
  - 演练：`python auto_run.py --dry-run --limit 1 --force --platforms liepin`；停用：`Unregister-ScheduledTask -TaskName JobApplyAutoTwiceDaily`；不发 QQ 通知：加 `--no-notify`；本次异常也不自动介入：加 `--no-intervention`。

## 并行加速（auto_run.py 第 2 步）

- 原先四个平台串行（猎聘 → BOSS → 智联 → 前程无忧）整轮约 27~28 分钟；现在第 2 步用 `ThreadPoolExecutor` 让**四个平台同时跑**「搜索 → 投递」：
  - 每个平台仍是自己的子进程、自己的 Chrome 窗口/标签页、自己的请求节奏（间隔 20~45s 不变），**不改变任何单平台行为**；只是平台之间不再互相等待。
  - 实测（2026-12-28 晚，`--dry-run --limit 1 --platforms liepin zhaopin`）：两平台并行段 3 分 21 秒 = 较慢那条链路的耗时（串行需 5 分 13 秒）；按当天日志估算，四平台并行后整轮 ≈ 10~12 分钟（原 27~28 分钟）。
  - 并行安全：`core.save_applications` 改为 `core.file_lock`（跨进程文件锁，`data/.locks/`）+ 与磁盘合并（applied 按 key 取时间戳较新者、log 去重合并）+ 写临时文件后 `os.replace`；`skill_health.note` 也加同一把锁；`auto_run._Log` 加线程锁；各平台搜索输出文件（`jobs_<平台>.json`、`candidates_<平台>.md`）和截图文件名本身就是按平台区分的，无冲突。
  - 未改动的串行步骤：`start.py`（~20s）、第 0.5 步 `send_resumes.py`（4 平台依次，约 25~60s）、`profile.py --refresh`（~40s）、`sync_outcomes.py`（~35s）、`self_eval.py`（几秒~30s）。

## 异常判定 & 自动介入（auto_run.py 第 4 步）

- **判定（`judge_problems`）**：每次运行结束时汇总本次的问题——
  - 脚本问题：子进程非零退出 / 超时 / 异常（`_STEP_ISSUES`）、`send_resumes.py` 的「处理异常」行、未捕获异常；
  - 改版预警（`data/skill_health.json` 本次新增）：`投递流程异常（blocked_by_captcha / error_*）`、搜索页解析不到岗位卡片、在线简历读不到、聊天会话列表打不开等；
  - 未登录平台：只记日志/QQ 总结（需要用户扫码），**不触发**自动介入。
- **介入（`run_intervention`）**：判定有可修复问题 → 无头启动一次 Claude Code（`claude -p`，工作目录=本项目），把问题清单（JSON）+ 本次日志路径 + 必读的 `~/.claude/skills/resume-auto-apply/SKILL.md`（含 references、铁律）交给它：读日志判根因 → 最小改动修代码/选择器 → 先演练确认 → 用现有脚本复跑失败步骤或受影响岗位（真实投递复跑属于定时任务授权范围；本次是演练模式时复跑不加 `--submit`）。要求最终回复固定格式：`结论 / 根因 / 处理 / 验证`。
  - 参数（`config.json → intervention`，缺省用代码默认）：`enabled=true`、`claude_cmd="claude"`、`timeout_seconds=900`、`max_budget_usd=0.5（美元）`、`permission_mode="acceptEdits"`、`allowed_tools="Read,Edit,Write,Glob,Grep,Bash"`、`skill_md`（可选）；内层带环境变量 `JOBAPPLY_INTERVENTION_ACTIVE=1` 防递归，`--no-intervention` 可单次关闭。
  - 介入期间若补投了岗位，会刷新本次「新投递」统计（QQ 总结/状态文件）。
  - 注意：会调用本机 Claude Code CLI，消耗 Claude Code 的 token/额度（只在有异常时触发；已按用户确认采用「完整介入」权限模式）。
- **日志（全部落盘）**：
  - 当天日志 `data/auto_runs/YYYY-MM-DD.log` 的 `[JUDGE] …` 行：判定结果、问题清单、介入启动/结束（status / 耗时 / turns / cost / session_id）、Claude 结论逐行、报告路径；
  - `data/auto_runs/interventions.jsonl`（追加）：每次介入一条 JSON（时间、触发问题、status、exit_code、duration_s、num_turns、cost_usd、session_id、permission_denials、result 全文、stderr 末尾）；
  - `data/auto_runs/interventions/<时间>_<status>.md`：一次介入一份可读报告（问题清单 + Claude 的结论/根因/处理/验证）；
  - QQ 总结新增「🤖 自动介入（已介入）：结论…｜根因…」行；`data/auto_status.json` 也记录最近介入摘要。

## QQ 执行总结通知（auto_run.py 定时任务）

- 定时任务 `auto_run.py` 每次跑完（成功 / 有步骤异常 / 异常中断，含 `--only-resume`）都会把本次执行总结通过 **QQ 官方机器人**私聊发给用户，不在电脑旁也能知道结果；非工作日跳过时不发。
- 通道：独立小工具 `<你的 qq-notify 目录>\notify.py`（QQ 官方机器人 API；机器人配置在 `<你的 qq-notify 目录>\config.json`，其中 `client_secret` 为 Windows DPAPI 密文）。
- 本项目的开关与脚本路径在 `config.json → notify.qq`（已配置好）：

  ```json
  "notify": { "qq": { "enabled": true, "script": "E:\\workspace\\qq-notify\\notify.py" } }
  ```

  - `enabled=false` 或缺省 → 不发送；`--no-notify` 可让单次运行不发；`to` 可选（覆盖 qq-notify 里的 openid）。
- 总结内容：时间与耗时、登录/未登录平台、第 0.5 步对方消息处理、本次新投递数量（按平台）与岗位明细（平台｜岗位｜公司｜薪资）、自我评价（匹配度 / 邀约概率 / 校准系数）、改版预警（`skill_health`）、异常步骤 / 中断错误、自动介入结果（如有，见上节）。**只发统计与岗位信息，不发简历原文、联系方式等个人信息。**
- 标题示例：`自动投递 12-28 10:00 完成：新投递 5 个`；有异常时 `自动投递 12-28 10:00 完成（有异常）：…`；异常中断时 `自动投递 12-28 10:00 异常中断：…`。
- 通知失败不影响任务本身（`[QQ] …` 记在 `data/auto_runs/YYYY-MM-DD.log`）；发送结果记录在 `<你的 qq-notify 目录>\sent.log`。

## 自我评价与概率校准（投递复盘 & 持续优化指标）

- `sync_outcomes.py`：同步四平台真实投递状态 → `data/self_eval/outcomes.json`（归一化 state：interview / viewed / rejected / submitted）
  - 猎聘 `c.liepin.com/job/record/apply`；智联 `i.zhaopin.com/schedule`；前程无忧 `i.51job.com/userset/my_apply.php`；BOSS直聘 `zhipin.com/web/geek/chat`（按公司匹配会话，[已读]/[送达]/对方回复关键词）
- `self_eval.py`：每次投递后生成量化报告 → `data/self_eval/latest.md`、`report_*.md`、`history.json`、`learning.json`、`weights.json`。
  - **简历匹配度** 0-100（JD 命中简历技能词数 / 6）
  - **面试邀约概率估算** 0-100（简历匹配 40% + HR活跃 15% + 新鲜度 10% + 薪资期望 10% + 经验 10% + 学历 5% + 直招/猎头 5% + 详情质量 5%，×0.55、封顶 70）
  - **校准**：用成熟样本（有面试邀约/被查看/不合适 或 投递满 3 天）的观测邀约率与模型预测均值做贝叶斯平滑（先验 20）→ 校准系数 `scale`(0.6~1.4)，最终概率 = 原始分 × scale
  - 与上一次运行的趋势对比、逐岗状态/依据、优化建议
- `auto_run.py` 每次自动任务结束依次调用 `sync_outcomes.py` → `self_eval.py --since <本次开始时间>`。

## 进度

- [x] 四平台登录（共享常驻 Chrome 窗口，扫码一次）
- [x] 四平台搜索 + 筛选 + 简历匹配 + 工厂/外包/骗简历/僵尸岗规则
- [x] 四平台投递（演练 + 真实投递）+ 去重 + 记录
- [x] 2026-12-26 真实投递：猎聘 4、智联 1（WMS/WCS，早于工厂排除规则）、BOSS 2；前程无忧当天无符合条件岗位
- [ ] 每日定时运行（自动 search + apply + 汇总）

## 2026-12-29 优化记录

- **卡片级预筛（省详情页访问 / 降低 51job 风控）**：`rules.evaluate(..., card_level=True)` 现在会校验卡片上已有的字段——有薪资文案时先判薪资下限、上限保护（`rules.salary_upper_ratio`，默认 1.5：岗位薪资下限 > 期望上限×倍数 → 排除）、薪数（智联/51job 卡片带完整薪资文案，缺 13 薪直接判掉）；有发布时间时判僵尸岗。BOSS 卡片没有薪资/时间 → 仍留到详情页复核。
- **已淘汰岗位缓存**：`job_cache.py` → `data/rejected_jobs.json`；详情规则/简历匹配淘汰（以及 51job 职位关闭）的岗位按「平台:job_id + 卡片指纹」缓存 7 天（`rules.rejected_cache_days`），TTL 内不再打开详情页；卡片信息变了（指纹不同）自动失效。日志输出 `[跳过缓存]`。
- **等待/节奏统一**：新增 `waits.py`，全部 `time.sleep` 改为 `waits.sleep`（受 `config.json → waits.scale` 全局倍率与 `max_single` 上限控制）；搜索间隔用 `waits.wait_search()`（`waits.search_min/max`），投递间隔 `waits.apply_delay()`（`apply.min/max_delay_seconds` 或 `waits.apply_min/max`），条件等待 `waits.wait_until()`（BOSS 发简历弹窗等待等）。默认 `scale=1.0` 与原行为一致。
- **跨运行每日上限**：`core.effective_limit(platform, requested, daily_limit)` 统计 `applications.json` 里当天该平台 `submitted` 数量；四个 `*_apply.py` 启动时计算剩余额度并打印 `每日上限 X：今日已投 Y，今日剩余 Z；本次最多 N`，名额为 0 直接退出；`--ignore-daily-cap` 可显式忽略。
- **CDP 重连 + Chrome 路径探测**：`core.Chrome.cmd` 遇到 websocket 断开/超时自动重连并重试一次（`Input.*` 不重试，避免重复点击/输入）；`core.find_chrome()` 按 `CHROME_EXE` 环境变量 → 常见安装路径 → PATH 查找 Chrome/Edge。
- **错过时段补跑**：`auto_run.py --catch-up` 检查当天最新计划时段（10:00 / 15:00）是否已有 `runs.jsonl` 记录，没有才补跑一次；`register_task.py` 同时注册 `JobApplyAutoCatchUp`（每天 10:15 起每小时 + 登录时触发）。`auto_run.py` 每次运行追加 `data/auto_runs/runs.jsonl` 并写 `.active_run` 防并发重复；`start.py --wait-seconds` 默认 300s，`auto_run` 传 `auto_login_wait_seconds`（默认 20s）避免无人值守白等。
- **发送失败退避**：`send_resumes.py` 记录 `attempts`：发送失败最多尝试 `apply.send_retries.max_attempts`（默认 3）次，两次之间至少间隔 `backoff_minutes`（默认 120 分钟），退避中输出 `skipped_retry_backoff`；成功后清除 attempts。
- **索要简历正则修正**：不再把「不符合岗位要求…将您的简历录入企业人才库」误判为索要简历；新增婉拒/人才库/岗位关闭等否定语境。
- **异常判定分级 & 介入脱敏**：`judge_problems` 每条问题带 `intervenable`——验证码/滑块/职位关闭/未登录等环境类不触发自动介入；有脚本/选择器/解析/fatal 问题才启动无头 Claude。介入前生成脱敏诊断摘要 `data/auto_runs/interventions/_diag_*.md`（姓名/手机号/邮箱脱敏），prompt 不再给完整日志路径；`intervention.max_per_day`（默认 2）限制每日介入次数。
- **可观测性**：子进程失败时完整 stdout/stderr 落盘 `data/auto_runs/steps/<时间>_<脚本>.log`，日志多打最后 80 行；`_write_status` / `profile.json` / `skill_health.json` / `resume_requests.json` / `self_eval` / `sync_outcomes` 统一原子写；`applications.json` 日志精简（去掉 `detail_head` 等大字段、最多保留 1200 条）；过期截图（30 天）/步骤日志（14 天）自动清理（`config.json → retention`）。
- **筛选准确性**：新增 `extra_info` 提取（猎聘「其他信息」、智联「行业要求/语言要求」）；`WEAK_OUTSOURCING_TERMS` 增加 `专业技术服务 / 外包服务 / ISV / 本地化落地 / 落地实施`，弱信号阈值 `rules.weak_outsourcing_threshold` 可配（默认 2，命中 → warn，默认不自动投）；薪资上限保护见上；`rules.evaluate` 不再修改传入 job dict（派生字段放返回 dict）。
- **工程化**：新增 `config_check.py` 配置校验（`auto_run.py` 启动时校验，占位符/类型错误即失败）；`publish_repo.py` 自动同步脱敏副本 + 敏感信息扫描；`tests/` 23 个 unittest（`python -m unittest discover -s tests`）；GitHub 可加 CI 跑单测。
