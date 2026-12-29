# resume-auto-apply — Claude Code 自动投简历 Skill

一个在本地运行的 **Claude Code Skill**：复用你本机 Chrome 里已手动登录的 **猎聘 / BOSS直聘 / 智联招聘 / 前程无忧** 账号，
按简历与期望自动筛选岗位 → 演练确认 → 自动投递并发送「AI 投递」说明 → 自动复盘；对方发来消息自动回复，索要简历自动发简历。

> 纯本地脚本 + 原生 CDP（Chrome DevTools Protocol），不接入任何第三方 API/统计/上传服务；不保存密码，只复用你扫码后的登录态。

## 功能

- **四平台登录检查 + 2×2 同屏展示**：`start.py` 打开四个平台（已登录直接继续，未登录自动切登录页等扫码），
  并把四个平台分别展开成 4 个独立窗口，在屏幕上 2×2 平铺（左上猎聘 / 右上 BOSS直聘 / 左下智联招聘 / 右下前程无忧）。
- **用户画像自动刷新**：`profile.py --refresh` 从四平台在线简历提取技能词 `resume_terms`、从期望职位读各城市薪资 `expectations` → `data/profile.json`（运行时生成、不入库）。
- **筛选规则**：个人筛选偏好（城市码、期望薪资、岗位方向词、简历技能词等）**不入库、不写死在代码里**——运行时由 `profile.py` 从你的在线简历 + 期望职位读取到 `data/profile.json`，其余填在 `config.json`（`config.example.json` 里都是占位符）；
  `rules.py` 只放通用规则：外包/驻场/OD/派遣/外包公司名单、人力资源/劳务公司（公司名或招聘方/顾问公司名）、招转培骗简历、僵尸岗、工厂/工业管理系统类岗位；薪资下限按该城市期望底线 + 必须 ≥13 薪（`config.json → rules` 可调）；JD 至少命中 `min_positive` 个简历技能词；候选按岗位新旧排序。
- **演练 → 真实投递**：`*_search.py` 搜索筛选 → `*_apply.py`（默认演练不点投递，`--submit` 真投）；投递后到平台投递记录页核对；每日上限、间隔随机。
- **对方消息自动处理**（`send_resumes.py`）：每次投递任务开始时（`auto_run.py` 第 0.5 步）检查各平台**最近 14 天内对方有回复的会话**（按会话列表时间；不限是否本系统投递的岗位，超过 14 天的不再检查）：
  - 对方索要简历（文字、BOSS「求简历」卡片或智联索要卡片）→ **直接发送简历**（同一会话从头到尾只投递一次）；
  - 对方只是聊天（不是索要简历）→ 回复 `config.json → apply.auto_reply` 自动回复语（同一会话从头到尾只回复一次）。
- **自我评价与概率校准**：`sync_outcomes.py` 同步四平台真实投递状态 → `self_eval.py` 计算简历匹配度、面试邀约概率估算并校准（`data/self_eval/`）。
- **改版预警**：`skill_health.py` 的选择器/验证码/按钮缺失检测 → `[SKILL_UPDATE_NEEDED]`。
- **平台子代理**：在 Claude Code 中执行时，主代理为 4 个平台各启动一个子代理并行执行对应平台的投递工作（见 `SKILL.md`「平台子代理」）。
- **定时任务**：`auto_run.py` 可由 Windows 计划任务在工作日 10:00 / 15:00 运行（`register_task.py` 注册，另注册 `JobApplyAutoCatchUp` 补跑错过的时段）；第 2 步四个平台**并行**跑「搜索 → 投递」（线程池，各平台仍使用自己的窗口与节奏；`applications.json` / `skill_health.json` 用跨进程文件锁 + 合并保存防并发丢数据），整轮约 10~12 分钟；`--catch-up` 在电脑解锁/登录后检查最新时段是否已跑、没跑才补一次。
- **提效 / 稳定性**：卡片级预筛（薪资/13薪/发布时间，减少详情页打开与 51job 风控）+ 已淘汰岗位缓存 `data/rejected_jobs.json`（TTL 7 天，`job_cache.py`）；跨运行每日上限（`--ignore-daily-cap` 可忽略）；`waits.py` 统一可调等待；CDP 断线重连 + Chrome 路径自动探测；发送失败指数退避（`attempts`）；`applications.json` 日志精简 + 过期截图/步骤日志清理 + 原子写；`config_check.py` 配置校验；`publish_repo.py` 脱敏同步 + 敏感信息扫描；`tests/` unittest（规则/正则/缓存/并发保存/每日上限/介入判定/配置校验）。
- **QQ 执行总结通知（可选）**：`auto_run.py` 每次跑完（成功 / 有异常 / 异常中断）后，可通过外部工具 `qq-notify`（QQ 官方机器人）把本次执行总结私聊发给用户；在 `config.json → notify.qq` 里配置 `{"enabled": true, "script": "<qq-notify/notify.py 路径>"}` 开启，`--no-notify` 可单次关闭。总结只含统计与岗位信息，不含简历原文等个人信息。
- **异常判定 & 自动介入（定时任务）**：`auto_run.py` 每轮结束先判定本次运行有没有问题（子进程非零退出/超时/异常、`skill_health` 改版预警如 `blocked_by_captcha` / `error_*` / 搜索页解析不到卡片 / 会话列表打不开、未捕获异常；登录失效/验证码/职位关闭等环境类只记录不介入）；有可介入问题就先生成脱敏诊断摘要（姓名/手机号/邮箱脱敏），再无头启动一次 Claude Code（`claude -p`，工作目录=项目，`--permission-mode acceptEdits`，`--allowedTools Read,Edit,Write,Glob,Grep,Bash`，限时 900s + 预算上限 $0.5（美元）+ 每日最多 `max_per_day` 次），让它读脱敏摘要与 SKILL、判断根因、最小改动修复并复跑失败步骤，最终给 `结论/根因/处理/验证`。**每次介入都写日志**：当天 `data/auto_runs/YYYY-MM-DD.log` 的 `[JUDGE]` 行、`data/auto_runs/interventions.jsonl`、`data/auto_runs/interventions/<时间>_<status>.md`；QQ 总结多一行「🤖 自动介入」。`--no-intervention` 可单次关闭。

## 目录结构

```
resume-auto-apply/
├── SKILL.md                 # Claude Code Skill 定义（触发词、铁律、标准流程、平台子代理）
├── references/
│   ├── platforms.md         # 四平台 DOM 选择器、投递/聊天/发简历流程、窗口平铺、改版自查
│   └── rules.md             # 规则引擎、用户画像、配置说明
└── job-apply/               # 本地脚本工程（Python）
    ├── core.py / platforms.py / rules.py / skill_health.py
    ├── start.py / profile.py / login.py / check_login.py ...
    ├── search.py / apply.py            # 猎聘
    ├── boss_search.py / boss_apply.py  # BOSS直聘
    ├── zhaopin_search.py / zhaopin_apply.py  # 智联招聘
    ├── job51_search.py / job51_apply.py      # 前程无忧
    ├── slider_track.py        # 拟人滑块拖动轨迹（前程无忧阿里云滑块验证，用户授权下使用）
    ├── send_resumes.py        # 索要简历→发简历（每岗位一次）；单纯聊天→自动回复语（每岗位一次）；仅最近14天岗位（第 0.5 步）
    ├── sync_outcomes.py / self_eval.py       # 状态同步 + 自我评价/概率校准
    ├── auto_run.py / register_task.py        # 定时任务入口/注册
    ├── config.example.json    # 配置示例（复制为 config.json 后修改）
    ├── requirements.txt
    └── README.md              # 工程完整说明
```

## 使用

1. 安装 Python 依赖（建议虚拟环境）：`pip install -r job-apply/requirements.txt`（`websocket-client`、`chinesecalendar`）。
2. 复制配置：`job-apply/config.example.json` → `job-apply/config.json`，改成你的关键词、城市、期望薪资、`ai_note`、`auto_reply` 等。
3. 安装 Skill：把 `SKILL.md` 与 `references/` 放到 `~/.claude/skills/resume-auto-apply/`，把 `SKILL.md` 里的工作目录改成你的 `job-apply` 路径。
4. 首次登录：运行 `start.py`，在打开的 Chrome 窗口里分别扫码登录四个平台（登录态保存在 `job-apply/profiles/liepin/`，请勿分享）。
5. 之后对 Claude 说「自动投简历」即可：登录检查 + 四窗口平铺 → 第 0.5 步处理对方消息 → 刷新画像 → 四平台子代理 搜索 → 演练 → 你确认后真实投递 → 复盘。

### 自动回复配置（`config.json → apply.auto_reply`）

```json
"auto_reply": {
  "enabled": true,
  "text": "您好，我是……利用 AI 开发的自动投递简历助手。如果想具体了解信息，请直接电话联系我的开发者。",
  "github_text": "本助手 Skill 已上传至 GitHub，链接：{url}",
  "github_url": "https://github.com/<你的账号>/resume-auto-apply"
}
```

- `text` 为正文；`github_url` 非空时自动在末尾追加 `github_text`（`{url}` 替换为链接），留空则不带 GitHub 句。
- `enabled: false` 可关闭自动回复（只保留「索要简历 → 发简历」）。

## 隐私与合规

- 登录态（`profiles/`）、投递记录、截图、`data/` 均在本地，**不要提交到仓库**（`.gitignore` 已忽略 `profiles/`、`data/`、`config.json`）。
- 个人筛选偏好（关键词、城市码、期望薪资、岗位方向词、简历技能词等）只在本地 `config.json` 或运行时生成的 `data/profile.json` 里，**不入库**；仓库里的 `config.example.json` 只有占位符。
- 不接触账号密码；遇到验证码（猎聘/智联/BOSS）会停下交由人工处理；前程无忧滑块在用户授权下由脚本以拟人轨迹尝试拖动，失败会刷新重试一次后交人工。
- 仅用于个人求职学习；请控制投递频率、遵守各招聘平台规则。
