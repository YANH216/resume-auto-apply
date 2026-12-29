---
name: resume-auto-apply
description: 自动投简历（猎聘 / BOSS直聘 / 智联招聘 / 前程无忧）：打开四个招聘平台并引导登录、从平台在线简历与期望职位生成用户画像、按规则筛选岗位、演练确认后自动投递并发送「AI 投递」说明。当用户说「自动投简历 / 帮我批量投递 / 找工作投递 / 刷新求职画像 / 招聘网站改版了 / 筛选规则按简历来」时使用。
---

# 简历自动投递（resume-auto-apply）

工作目录：`<你的 job-apply 目录>`（Python：`.venv\Scripts\python.exe`，所有命令加 `-X utf8`，在该目录下执行）。
完整说明见项目 `README.md`。

## 铁律（必须遵守）

1. **隐私红线**：用户的个人信息（简历/姓名/电话/邮箱/账号 cookie/截图）**只允许**与四个招聘网站交互——猎聘 liepin.com、BOSS直聘 zhipin.com、智联招聘 zhaopin.com、前程无忧 51job.com。禁止任何第三方 API/统计/上传服务。
2. **不碰密码**：只复用用户手动扫码后的登录态（`profiles/liepin/` 是共享 Chrome 窗口的资料目录）。
3. **先演练后真投**：默认不带 `--submit` 是演练（不点真实投递按钮）；真实投递前把 `dry_run_ready` 清单给用户确认。
4. **克制节奏**：每天上限 `config.json → apply.daily_limit`（15），每次间隔 20–45 秒，能被规则筛掉的不占名额。
5. **验证码**：猎聘/智联/BOSS 遇到验证码停下交给用户手动处理；前程无忧滑块已获用户授权由脚本代拖——`slider_track.human_drag` 拟人轨迹（阿里云验证码 2.0 会校验轨迹形态，平滑曲线判 `F001` 风控；整页版 2026-12-28 实测 `T001` 通过）；自动拖失败会刷新页面重试一次，仍不行再等用户手动拖（`wait_captcha_clear`）。
6. **对方消息自动处理（用户已授权，第 0.5 步执行）**：每次投递任务开始时，检查各平台「我的沟通 / 消息 / 聊天」列表里**最近 14 天内对方有回复的会话**（不限是否本系统投递的岗位；按会话列表时间判断，超过 14 天的不再检查；`--days` 可调）：
   - 对方**在索要简历**（文字、BOSS「求简历」卡片、智联索要卡片）→ **直接投递简历**；**同一会话从头到尾只投递一次**
   - 对方**只是聊天**（不是索要简历）→ 回复 `config.json → apply.auto_reply` 自动回复语（`text` + 填了 `github_url` 才追加 `github_text` GitHub 链接句）；**同一会话从头到尾只回复一次**
   - 两类动作二选一、不叠加（`send_resumes.py`，无需逐条再确认）。

## 平台子代理（每次执行投递任务时必须）

每次执行投递任务（包括定时任务由 Claude 执行时），**主代理不亲自跑平台脚本**，而是**给每个招聘平台各配一个子代理**来执行该平台的投递工作：

- 用 Agent 工具启动 4 个子代理（`subagent_type: "general-purpose"`，**4 个并行**，一个平台一个）：

| 子代理 | 平台 key | 该子代理只负责的脚本链路 |
|---|---|---|
| 猎聘子代理 | liepin | `send_resumes.py --platform liepin --submit` → `search.py` → `apply.py` |
| BOSS直聘子代理 | boss | `send_resumes.py --platform boss --submit` → `boss_search.py` → `boss_apply.py` |
| 智联招聘子代理 | zhaopin | `send_resumes.py --platform zhaopin --submit` → `zhaopin_search.py` → `zhaopin_apply.py` |
| 前程无忧子代理 | job51 | `job51_search.py` → `job51_apply.py`（`send_resumes.py` 跳过：前程无忧网页端无文字聊天） |

- **主代理负责**：第 0 步 `start.py`（登录确认 + 四平台窗口 2×2 平铺）、第 1 步 `profile.py --refresh`、把 4 个子代理的演练结果汇总给用户确认、用户确认后通知子代理真实投递、第 6 步 `sync_outcomes.py` + `self_eval.py`、最终汇报。
- **每个子代理的 prompt 必须交代清楚**（子代理只有这一段上下文）：
  - 工作目录 `<你的 job-apply 目录>`，命令用 `.venv\Scripts\python.exe -X utf8 <脚本>`；
  - 只操作自己平台的 Chrome 标签页（四平台共用同一个常驻 Chrome 进程的登录态，各平台在各自独立窗口里，严禁碰其他平台的窗口/标签页）；
  - 阶段 A（演练，**不准带 `--submit`**）：`send_resumes.py --platform <key>`（仅演练，只报告）→ `<平台>_search.py` → `<平台>_apply.py --limit 3`；回报 `dry_run_ready` 清单（标题/公司/薪资/地点/简历命中/url）与被筛掉的主要原因；
  - 阶段 B（真实投递，**只有主代理转达用户确认后才做**）：`<平台>_apply.py --limit N --submit`（可带 `--job <id>`）；`send_resumes.py --platform <key> --submit` 可在阶段 A 一开始就执行（简历索要属已授权自动发送）；
  - 遇验证码 / 登录失效 / `[SKILL_UPDATE_NEEDED]` / `error_*` / `blocked_*`：立刻停下，原样回报，不硬闯、不换平台操作；
  - 回报要简洁：只给结果（岗位表 + 异常），不要贴大段日志。
- 定时任务 `auto_run.py` 没有 Claude 子代理，由脚本执行同样的链路：第 0.5 步 `send_resumes.py --platform <key>`（每平台一个独立子进程，四平台依次）→ 画像 → **第 2 步 四平台并行**（`ThreadPoolExecutor`，每平台一个线程/子进程跑 搜索 → 投递，各用自己平台的窗口/标签页，单平台节奏不变；并行安全靠 `core.file_lock` + `save_applications` 合并保存 + `_Log` 线程锁）→ 复盘 → **第 4 步 异常判定 & 自动介入**。整轮约 10~12 分钟（原 27~28 分钟）。
- **异常判定 & 自动介入（auto_run.py 第 4 步，已授权）**：每轮结束 `judge_problems` 汇总本次问题并标注 `intervenable`——子进程非零退出/超时/异常、`send_resumes` 的「处理异常」、`skill_health` 中**脚本/选择器/解析类**预警（搜索页解析不到岗位卡片、在线简历读不到、会话列表打不开、`投递流程异常（error_*）` 等）、未捕获异常 → 可介入；**验证码/滑块/职位关闭/未登录**等环境类 → 只记录不介入。判定有可介入问题 → `run_intervention` 先写脱敏诊断摘要 `data/auto_runs/interventions/_diag_<时间>.md`（姓名/手机号/邮箱脱敏），再无头启动 `claude -p`（工作目录 `<你的 job-apply 目录>`，`--permission-mode acceptEdits`，`--allowedTools Read,Edit,Write,Glob,Grep,Bash`，限时 900s，预算上限 $0.5（美元），`intervention.max_per_day` 默认 2 次/日，环境变量 `JOBAPPLY_INTERVENTION_ACTIVE=1` 防递归），把问题清单 + 脱敏摘要 + 必读本 SKILL.md/references 交给它：判根因 → 最小改动修脚本/选择器 → 先演练确认 → 复跑失败步骤/受影响岗位（真实投递复跑属定时任务授权；演练模式复跑不加 `--submit`）；最终回复格式 `结论 / 根因 / 处理 / 验证`。**全部写日志**：当天 `data/auto_runs/YYYY-MM-DD.log` 的 `[JUDGE] …` 行、`data/auto_runs/interventions.jsonl`（结构化一条/次）、`data/auto_runs/interventions/<时间>_<status>.md`；QQ 总结加「🤖 自动介入」行。`--no-intervention` 可单次关闭。
- **效率/稳定性机制（2026-12-29 加）**：
  - **卡片级预筛 + 已淘汰岗位缓存**：`rules.evaluate(card_level=True)` 用卡片已有的薪资/发布时间先筛（智联/51job 卡片带完整薪资文案，`card_salary_known=True` 缺 13 薪直接排除；`salary_upper_ratio` 默认 1.5 上限保护）；`job_cache.py`（`data/rejected_jobs.json`）把详情淘汰的岗位按「平台:job_id+卡片指纹」缓存 `rules.rejected_cache_days`（默认 7 天）→ 不再重复打开详情页（日志 `[跳过缓存]`）。
  - **每日上限跨运行生效**：四个 `*_apply.py` 统计 `applications.json` 当天该平台 submitted 数，超过 `apply.daily_limit` 停止；`--ignore-daily-cap` 可忽略。
  - **等待统一 `waits.py`**：`config.json → waits`（scale/max_single/search_min/search_max/resume_between/cond_timeout/cond_interval）；搜索/投递间隔、条件等待（如 BOSS 发简历弹窗）都走它。
  - **CDP 断线重连**：`core.Chrome.cmd` 网络类异常自动重连重试一次（`Input.*` 不重试）；Chrome 路径自动探测 `CHROME_EXE`/常见路径/PATH。
  - **错过时段补跑**：`auto_run.py --catch-up` 检查当天最新时段（10:00/15:00）是否已有 `data/auto_runs/runs.jsonl` 记录，没有才补跑一次；`register_task.py` 会注册 `JobApplyAutoCatchUp`（10:15 起每小时 + 登录触发）；`auto_run` 用 `.active_run` 防并发；`start.py --wait-seconds` 默认 300，定时任务传 `auto_login_wait_seconds`（默认 20）。
  - **发送失败退避**：`send_resumes.py` 的 `attempts`：失败最多 `apply.send_retries.max_attempts`（默认 3）次、间隔 `backoff_minutes`（默认 120）→ `skipped_retry_backoff`。
  - **可观测/原子写/瘦身**：子进程失败完整输出写 `data/auto_runs/steps/`；状态文件 `core.atomic_write_json`；`applications.json` 日志去掉 `detail_head` 大字段、最多 1200 条；`retention` 自动清理 30 天前截图 / 14 天前步骤日志。
  - **配置校验 / 发布脱敏 / 单测**：`python config_check.py`（`auto_run.py` 启动也会校验）；`python publish_repo.py --check-only|--commit --push`；`python -m unittest discover -s tests`（规则/正则/时间解析/退避/缓存/并发保存/每日上限/介入判定/配置校验）。
- **QQ 通知（已绑定）**：定时任务结束（成功 / 有步骤异常 / 异常中断，含 `--only-resume`）后，`auto_run.py` 会调用 `<你的 qq-notify 目录>\notify.py`（QQ 官方机器人；开关和脚本路径在 `<你的 job-apply 目录>\config.json → notify.qq`）把本次执行总结私聊发给用户：时间/耗时、登录情况、第 0.5 步对方消息处理、新投递数与岗位明细、自我评价、改版预警、异常步骤。**只发统计与岗位信息，不发简历原文、联系方式等个人信息**；`--no-notify` 可关闭单次通知；非工作日跳过不发。手动执行 SKILL（Claude 流程）不经过 `auto_run.py`，结果直接在对话里汇报给用户。

## 标准流程

```powershell
cd <你的 job-apply 目录>
$py = ".venv\Scripts\python.exe"
```

### 第 0 步：打开四个平台并确认登录（每次都先做）

```powershell
& $py -X utf8 config_check.py   # 先校验 config（占位符/缺字段/类型错误会直接报错）
& $py -X utf8 start.py
```

- 会把四个平台都打开并逐个检查登录态；随后把**四个平台界面分别展开为独立 Chrome 窗口并在屏幕上 2×2 平铺**（左上猎聘 / 右上 BOSS直聘 / 左下智联招聘 / 右下前程无忧，同一 Chrome 进程、共享登录态，方便展示）。
- **未登录的平台会自动切到登录页并置前**，脚本轮询等待（默认最多 300 秒，`--wait-seconds N` 可调；`auto_run` 定时任务传 `auto_login_wait_seconds`，默认 20 秒，避免无人值守白等）。
- 输出 `[OK] 四个平台均已登录` 后，直接进入下一步；若超时，请用户在 Chrome 里扫码后再运行一次。

### 第 0.5 步：处理上一轮投递后对方的留言（每次开始时都做）

```powershell
& $py -X utf8 send_resumes.py --platform <key>            # 演练：只检测、打印
& $py -X utf8 send_resumes.py --platform <key> --submit   # 真实发送（自动回复 / 简历）
```

- **时机**：上一次投递任务做完之后、本次任务刚开始执行时（`auto_run.py` 的第 0.5 步自动调用；手动执行 SKILL 也先做这一步）。`<key>` = liepin / boss / zhaopin / job51。
- **范围**：各平台会话列表（BOSS 聊天页 `.user-list li`、猎聘「我的沟通」联系人、智联 IM 会话列表）里**最后一条不是我们发的**（对方有回复）且**列表时间在最近 14 天内**的会话——不限是不是本系统投递的岗位（对方主动来消息的「新招呼」也算）。超过 14 天前沟通的不再看对方是否回复；`--days` 可调（0=不限）。
- **规则**：只看「对方在我方最后一条消息之后」的留言：
  - **索要简历 → 直接投递简历**（文字如「方便发一份你的简历吗」/「发一下简历」/「可以发一份简历吗」；BOSS「我想要一份您的附件简历，您是否同意」求简历卡片；智联「我想要一份你的简历，你是否同意？」卡片）——**同一会话从头到尾只投递一次**（之后再要也不重复发）
  - **单纯聊天（不是索要简历）→ 回复自动回复语**（`config.json → apply.auto_reply`：`text` 正文 + 填了 `github_url` 才追加 `github_text` 里的 GitHub 链接句；`enabled=false` 关闭）——**同一会话从头到尾只回复一次**
  - 同一轮里两类动作二选一、不叠加（索要简历优先）；但**简历已经处理过**（已发 / 已跳过，如智联职位已下线 `skipped_job_closed`）而对方还发过聊天消息 → 仍会按「单纯聊天」补回一次自动回复（`decide_actions(resume_done, reply_done, is_request, reply_text, has_chat)`）；回复过之后不再回
  - BOSS直聘：聊天页 `#chat-input`（contenteditable，Enter/发送按钮；发送按钮在视口外时 JS click）；「发简历」→ 确认弹窗「确定」（对方回复后可用）；**若对方发过「求简历」卡片，点「发简历」会直接发送、不弹确认弹窗** → 轮询新消息里出现「简历/已发送」即算成功
  - 猎聘：「我的沟通」→ 会话窗 `textarea.im-ui-textarea`；「发简历」→「选择附件简历」弹窗「立即投递」
  - 智联招聘：IM 会话页 `textarea.im-sender__input`；文字索要 → 输入框上方「发简历」→ 选择简历弹窗「发送」；索要卡片 →「同意 / 发附件」→（如有）「确定」；**同意成功后卡片变为「已同意」**（`.im-msg-11__processed--agree`，不一定会新增消息气泡）→ 以此 + 页面提示「发送简历成功」作为发送成功依据；**弹窗提示「该职位已下线或删除」→ 无法发送，记 `skipped_job_closed`（以后不再重试）**
  - 前程无忧：网页端没有文字聊天入口，跳过
- **去重**：`data/resume_requests.json` 的 `handled`（简历已发，或 `skipped_job_closed`=职位已下线无法发）/ `replied`（自动回复已发），键=`<平台>:conv:<会话标识>`（BOSS `公司|HR名`、猎聘 `toImid`、智联 `sessionId`）——每个会话简历只发一次、自动回复只回一次。
- **失败退避**：发送失败记 `attempts`（最多 `apply.send_retries.max_attempts` 默认 3 次，间隔 `backoff_minutes` 默认 120 分钟）；退避中输出 `skipped_retry_backoff` 不再真发；成功清除。
- **索要简历判定**：`is_resume_request` 已修正「不符合岗位要求…将您的简历录入企业人才库」这类婉拒消息的误判（否定语境：不符合/不合适/暂不考虑/录入人才库/婉拒/岗位关闭等）。
- **实现坑**：
  - BOSS 会话列表的未读红点（`notice-badge`）是「对方发来的消息未读」→ 必须处理；只有 `.message-status`（[送达]/[已读]）才代表最后一条是我方消息（之前把未读当跳过条件，导致对方的新消息全被漏掉）；
  - BOSS 发简历后会追加 `item-system` 消息（「附件简历请求已发送」→「简历.pdf」→「对方已同意，您的附件简历已发送给对方」）——不算边界，边界只认我方消息；有「求简历」卡片时点「发简历」直接发送（不弹 `.panel-resume`）→ 旧逻辑以为失败，实际已发送；
  - 智联：打开会话前若残留 `.im-dialog` 先点 `.im-dialog__close`（否则挡住后续会话点击、读到错会话）；点会话后要等 header 姓名与列表项一致再处理；「该职位已下线或删除」→ `skipped_job_closed`；
  - 2×2 平铺后窗口视口只有约 1055×484：猎聘对话窗高 528px，底部「发送」按钮在视口外（y≈488）→ 真实鼠标点不到；发送函数在按钮不在视口内时改用 JS click / 回车；**校验必须看消息列表（`.im-ui-message-item`）有没有出现这条消息，不能用 body.innerText**（输入框里没发出去的文字也会算进 innerText，导致 note_sent 假阳性、AI 说明没发出去）；
  - 猎聘会话预览可能带标签（如「[简历][优先沟通]」）→ 不要用预览文案做过滤，直接点开看消息。
- **汇报**：哪些会话发了自动回复、哪些发了简历（平台/岗位/公司/HR/对方原文/结果），没发出的原因。

### 第 1 步：刷新用户画像（规则随简历/期望职位自动变化）

```powershell
& $py -X utf8 profile.py --refresh
```

- 从**四个平台的在线简历页**读简历（BOSS `web/geek/resume`、智联 `i.zhaopin.com/resume`、51job `www.51job.com/resume/center`、猎聘 `c.liepin.com/resume/edit`）→ 提取 `resume_terms`（这个人会的技能词）。
- 从**期望职位**读各城市期望薪资（BOSS 简历页 / 51job 首页“我的求职意向” / 智联“根据求职意向匹配”）→ `expectations`。
- 写入 `data/profile.json`，`rules.py` 自动读取（`resume_fit` 用 `resume_terms`；薪资底线用 `expectations`）。
- **换用户 / 简历更新 / 期望职位变化 → 必跑**。用户说“按我的简历来”就指这条链路。

### 第 2 步：搜索 + 筛选（四个平台，由各平台子代理并行执行）

```powershell
& $py -X utf8 search.py          # 猎聘
& $py -X utf8 boss_search.py     # BOSS直聘
& $py -X utf8 zhaopin_search.py  # 智联招聘
& $py -X utf8 job51_search.py    # 前程无忧
```

输出：`data/candidates_*.md`（可投 / 待定 / 已排除及原因）。

### 第 3 步：演练（默认，不真实投递；由各平台子代理并行执行）

```powershell
& $py -X utf8 apply.py        --limit 3
& $py -X utf8 boss_apply.py   --limit 3
& $py -X utf8 zhaopin_apply.py --limit 3
& $py -X utf8 job51_apply.py  --limit 3
```

把各平台 `dry_run_ready` 的岗位（标题/公司/薪资/地点/简历命中）汇总给用户确认。

### 第 4 步：真实投递（用户确认后；由各平台子代理并行执行）

```powershell
& $py -X utf8 apply.py        --limit 3 --submit
& $py -X utf8 boss_apply.py   --limit 3 --submit
& $py -X utf8 zhaopin_apply.py --limit 3 --submit
& $py -X utf8 job51_apply.py  --limit 3 --submit
```

- 也可 `--job <job_id>` 指定岗位。
- 投递记录：`data/applications.json`（去重依据，含 `note_sent` / `verified`）。
- 能沟通的平台（猎聘/BOSS/智联）会自动发 `config.json → apply.ai_note` 的「AI 投递」说明；前程无忧网页端没有文字聊天入口，发不了。

### 第 5 步：汇报

给用户一张表：平台 / 岗位 / 公司 / 薪资 / 地点 / AI 说明是否发送 / 核对结果；没有投出去的说明是「被规则筛掉」还是「平台异常」。

### 第 6 步：自我评价与持续优化（每次投递完成后必做）

```powershell
& $py -X utf8 sync_outcomes.py             # ① 同步四平台投递状态 → data/self_eval/outcomes.json
& $py -X utf8 self_eval.py                 # ② 累计复盘 + 用真实状态校准概率权重
& $py -X utf8 self_eval.py --since <ISO时间>   # 只复盘某次运行（auto_run.py 自动调用）
```

- **状态同步 `sync_outcomes.py`**（四个平台都要）：
  - 猎聘 `c.liepin.com/job/record/apply`（已投递/已查看/面试邀约/不合适）
  - 智联 `i.zhaopin.com/schedule`（成功投递/被查看/有意向/邀面试/不合适，按标题+公司匹配）
  - 前程无忧 `i.51job.com/userset/my_apply.php`（按 job_id）
  - BOSS直聘 `zhipin.com/web/geek/chat`（聊天制：按公司名匹配会话；`[已读]`=被查看、`[送达]`=已投递/已沟通，对方回复含“面试/不合适”则识别）
  - 归一化为 `interview / viewed / rejected / submitted` 写入 `data/self_eval/outcomes.json`
- **校准闭环**：`self_eval.py` 用成熟样本（有进展的，或投递满 3 天的）计算观测邀约率，与模型预测均值做贝叶斯平滑（先验强度 20），得到校准系数 `scale`（0.6~1.4）存 `data/self_eval/weights.json`；之后的面试邀约概率 = 原始分 × scale。
- **指标**：① 简历匹配度 0-100（JD 命中的简历技能词数 / 6）；② 面试邀约概率估算 0-100（简历匹配 40% + HR活跃 15% + 新鲜度 10% + 薪资期望 10% + 经验 10% + 学历 5% + 直招/猎头 5% + 详情质量 5%，×0.55、封顶 70，再 ×scale）；③ 与上次运行的趋势差；④ 逐岗状态/依据与优化建议。
- **输出**：`data/self_eval/latest.md`、`report_*.md`、`history.json`、`learning.json`、`weights.json`、`outcomes.json`。
- **汇报时**附上：平均匹配、平均概率（含校准系数/成熟样本数）、Top 岗位、趋势变化、建议；把建议落到下次动作（改关键词 / 补简历词 / 调薪资底线 / 优先直招·活跃 HR·近 3 天岗位）。
- 这是持续优化的量化闭环：每次定时任务结束自动生成，和历史对比；若某个平台长期 0 投递或平均分下滑，按 `references/rules.md` 调整配置并在下次运行验证。

## SKILL 自更新（改版 / 策略变化时必须提示用户）

运行中只要看到 `[SKILL_UPDATE_NEEDED]`（由 `skill_health.py` 打印，同时写入 `data/skill_health.json`），或出现 `error_*` / `blocked_*` 状态，就**必须停下来告诉用户**：

> 「平台 X 因为 <原因>（例如：搜索页解析不到岗位卡片 / 投递按钮或弹窗找不到 / 被验证页拦截），SKILL 需要更新。」

原因判定：
- 搜索页 0 张卡片（且不是“暂无结果”）→ 卡片选择器可能失效 / 登录失效 / 被验证页拦截；
- `error_no_apply_button`、`error_no_chat_button`、`error_chat_not_open`、`error_no_apply_modal`、`error_apply_failed`、`error_no_startchat_button`、`error_chat_dialog_not_open` → 投递入口/弹窗结构变了；
- `blocked_by_captcha` → 该平台风控策略变了；
- 登录检测反复失败 → 登录页/登录态规则变了。

更新步骤（详见 `references/platforms.md` 的「改版自查与更新」）：
1. 用 `recon.py`/`diag.py` 重新打开该平台页面，抓当前 DOM/按钮/截图，确认哪里的选择器或流程变了；
2. 只改对应的 `*_search.py` / `*_apply.py`（必要时 `platforms.py` / `rules.py` / `config.json`），修完在脚本里补/改 `skill_health.note(...)` 的判定；
3. 先跑演练确认恢复，再继续真实投递；最后更新 `references/platforms.md` 与项目 `README.md`。

## 规则与配置速查

- **个人偏好不入库、不写死在代码里**：城市（城市码）、期望薪资、岗位方向词、简历技能词等属于使用者的简历信息，都在 `config.json`（不入库）与运行时生成的 `data/profile.json`（`profile.py --refresh`：从在线简历 + 期望职位读取）里。
- 城市码：猎聘 `cities`、BOSS `boss_cities`、智联 `zhaopin_cities`、51job `job51_cities`（在对应平台搜索页 URL 里查）。
- 薪资：按 `profile.json → expectations` 的城市底线（读不到用 `config.json → rules.expectations`，再不行 `rules.salary_min_k` 兜底）+ **必须标注 `rules.require_months`（默认 13）薪及以上**；**上限保护** `rules.salary_upper_ratio`（默认 1.5：岗位薪资下限 > 期望上限×倍数 → 排除）。
- 简历匹配：JD 至少命中 `min_positive`（默认 2）个 `profile.json → resume_terms` 里的技能词（运行时从在线简历提取；无画像时退回 `config.json → resume_fit.resume_positive`）；`resume_mismatch` 只记录不排除。
- 方向词 / 打分词：`rules.title_include`、`title_exclude`、`ai_terms`、`fe_terms`（都在 config.json）；弱外包信号阈值 `rules.weak_outsourcing_threshold`（默认 2；词表含专业技术服务/ISV/本地化落地/落地实施等；详情页 `extra_info` 的「行业要求/语言要求」也参与判断）；通用规则（外包/人力公司/招转培/僵尸岗/工厂类排除、活跃度）写在 `rules.py`；接受猎头岗。
- 排序：候选按岗位新旧（新发布优先；智联/51job 用卡片发布时间）。
- 关键词 / AI 说明文案 / 简历偏好：`config.json`；细化说明见 `references/rules.md`。
