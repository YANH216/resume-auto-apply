# 四平台接入细节 & 改版自查（references/platforms.md）

所有平台共用一个**常驻 Chrome 窗口**（`--remote-debugging-port=9333`，资料目录 `<你的 job-apply 目录>\profiles\liepin`），
`core.Chrome(platform)` 按域名找标签页、`close()` 只断开不关窗口。原生 CDP（不发 Runtime.enable），避免被猎聘等检测成 `about:blank`。

## 平台速查

### 猎聘（liepin）
- 搜索：`https://www.liepin.com/zhaopin/?key=<kw>&city=<code>&dq=<code>&page=N`（page 从 1 起）
- 卡片 `.job-card-pc-container`，jobId 在 `data-tlg-ext`；详情：猎头岗 `/a/<8位id>.shtml`，直招 `/job/<10位id>.shtml`
- 城市码：填 `config.json → cities`（搜索页 URL 的 `city` / `dq` 参数；全国 410）
- 投递：`.btn-main`（聊一聊）→ 对话窗 `textarea.im-ui-textarea` 发 AI 说明（`Input.insertText`+发送）→ `.chatwin-action .action-resume`（发简历）→ 弹窗「立即投递」→ 核对 `https://c.liepin.com/job/record/apply`
- 细节：「聊一聊」会自动发默认打招呼语；`btn-main` 文字变「继续聊」= 已沟通过（跳过）；「发简历」后点「立即投递」才真正投递
- 详情页「其他信息」段（语言要求 / 行业要求）：`apply.py → DETAIL_JS` 抽成 `extra_info` 交给规则（如「行业要求：专业技术服务」计入弱外包信号）；招聘顾问行抽成 `recruiter_text`

### BOSS直聘（boss）
- 搜索：`https://www.zhipin.com/web/geek/jobs?query=<kw>&city=<code>`，卡片 `li.job-card-box`（`a.job-name`、`.boss-name`、`.company-location`、`.tag-list li`）
- 城市码：填 `config.json → boss_cities`（搜索页 URL 的 `city` 参数）
- 详情：`https://www.zhipin.com/job_detail/<id>.html`；详情页薪资可读（如 `15-30K·14薪`），列表页薪资是加密字体读不出
- 投递：详情页 `a.btn-startchat`（立即沟通）→ 弹出对话窗（自动发默认问候），`textarea.input-area` 输入 AI 说明后 **Enter 发送**（.chat-page 里输入框是 `.chat-input` contenteditable）；投完按钮变「继续沟通」；「发简历」按钮 **aria-label: 双方回复后可用**（平台限制，所以 BOSS 投递 = 立即沟通 + AI 说明）
- 活跃度文案：「刚刚活跃 / 今日活跃 / 3日内活跃 / 2周内活跃 / 2月内活跃」；详情页底部「页面更新时间：YYYY-MM-DD」

### 智联招聘（zhaopin）
- 搜索：`https://www.zhaopin.com/jobs/?jl=<code>&kw=<kw>`（`jl` 城市码），SPA 滚动加载（每页 20，`&p=` 无效）；数据在 `window.__INITIAL_STATE__` 与卡片 Vue 实例（`card.__vue__.$props.job`）
- 城市码（jl）：填 `config.json → zhaopin_cities`（搜索页 URL 的 `jl` 参数）；详情：`https://www.zhaopin.com/jobdetail/<positionNumber>.htm`
- 详情数据：`__INITIAL_STATE__.jobDetail.detailedPosition`（salary/city/exp/edu/description/updateText/staff.hrOnlineState/hasAppliedPosition/positionBehaviorState.deliveryState）
- 投递：`button.a-button`「立即投递」→ job-apply 弹窗（`.a-job-apply-workflow`：`a-job-apply-resume-selection-panel__deliver`「立即申请」/ 推荐码跳过 / 确定投递）→ 成功提示「已向对方发送简历和打招呼语」→ IM 会话页 `i.zhaopin.com/im?sessionId=…`（`textarea.im-sender__input` + `button.im-sender__send-btn`）发 AI 说明 → 核对按钮变「已投递」
- 两个坑（已修）：① 新手引导遮罩 `im-message-entry-guide__mask` 会盖住「立即投递」→ 点击前 `el.remove()`；② 窗口窄时按钮可能出视口 → 点击前 `scrollIntoView({block:'center', inline:'center'})`
- 卡片级预筛：搜索阶段 `card_level=True` 现在用卡片上的 `salary_text` / `posted_text` / `active_text` 先筛（薪资下限/上限保护/13 薪/僵尸岗）；`to_job` 标 `card_salary_known=True`；列表里被筛掉的不再打开详情页；详情页仍做完整复核（`extra_info` 也从详情文本抽取）

### 前程无忧（job51）
- 搜索：`https://we.51job.com/pc/search?keyword=<kw>&jobArea=<code>&sortType=1`（最新优先）；卡片 `.joblist-item`
- 城市码（jobArea）：填 `config.json → job51_cities`（搜索页 URL 的 `jobArea` 参数）；详情：`https://jobs.51job.com/all/<jobId>.html`
- 详情字段：薪资 `.jTitle strong`（如 `1.5-2.5万·13薪`）、JD `.bmsg.job_msg`、`.apply-btn-new`（立即投递/已投递 disabled）、`.hr-card`（招聘官/活跃；页脚“猎头招聘”勿误判）、issueDate
- 卡片级预筛：`job51_search.py` 用卡片 `salary_text`（规整后）+ `posted_text` 在搜索阶段先判薪资/13 薪/僵尸岗（`card_salary_known=True`，缺 13 薪直接排除），大幅减少详情页打开次数 → 降低触发阿里云滑块的概率
- 投递：`.apply-btn-new` → `.apply-component-resume-dialog`「请选择需要投递的简历」→「立即申请」→ 核对；「我的申请」页 `i.51job.com/userset/my_apply.php` 去重
- 无文字聊天（只有微信扫码沟通）→ AI 说明发不了
- 风控：连续打开详情页约 6~11 个后会弹滑块「访问验证」（2026-12-28 起是阿里云验证码 2.0：`#WAF_NC_WRAPPER`（弹窗在详情页上）或整页「访问验证 / 别离开…请按住滑块，拖动到最右边」；把手 `#aliyunCaptcha-sliding-slider`（`.aliyunCaptcha-sliding-slider`，40×40，初始 x=轨道左+10），轨道 `#aliyunCaptcha-sliding-text-box`（整页版宽 360、详情页弹窗版宽 320），拖到最右端）。`job51_apply.py → drag_slider()` 已加这些选择器（旧 nc 选择器保留兜底）。被拦截后约 20~30 分钟会自动解除（页面又能正常打开），不用一直等
  - **坑（2026-12-28）**：新滑块是阿里云验证码 2.0，服务端有行为/轨迹校验——平滑曲线拖动（ease-out / 线性 + 抖动）会被判 `VerifyCode=F001`（风控：轨迹像机器），页面显示「验证失败，请刷新」并重置；整页「访问验证」会持续 10+ 分钟。F001 与落点无关（落点错误是 `F015`）；判定码在 `POST https://<hash>-verify.captcha-pro-open.aliyuncs.com/` 的响应 `Result.VerifyCode` 里（T001=通过）
  - 已按公开资料（kangleyao/slider-captcha-lab、jackspeng/aliyun-slider-solve）的轨迹形态结论自写 `slider_track.py → human_drag()`：慢逼近 → 谷底犹豫（40~110ms）→ 末端甩鞭（峰值速度在行程 ~70% 处、4000~18000 px/s）→ 收尾/回拉，带 y 轴向上缓漂、0.5px 量化、静止帧、长尾 dt；落点故意多拖 5~12px 让组件钳在右端。**2026-12-28 19:08~19:20 实测：整页版（轨道 360 宽）连续 3 次 `VerifyCode=T001` 通过（含 `job51_apply.drag_slider` 应用内路径）；详情页弹窗版（`#WAF_NC_WRAPPER`，轨道 320 宽）19:01 拖过 1 次失败（未拿到判定码，下次遇到再确认）**。失败后 `drag_slider` 会刷新页面重试一次（连续 F001 有会话粘性），再失败才刷新成新验证码交给 `wait_captcha_clear` 等用户手动拖，仍不行记 `blocked_by_captcha` 并停止本轮
  - 通过后页面自动跳回原详情页；WAF 随后下发 `acw_sc__v3`（约 24 分钟）和 `ssxmod_itna`/`ssxmod_itna2`（约 30 分钟）等 cookie，有效期内不再弹滑块（调试时删掉这些 cookie 可模拟过期、重新触发滑块）
  - 判定码抓取（调试）：页面加载后注入 XHR 钩子，拦截 `/-verify\./` 响应取 `Result.VerifyCode`（T001 通过），同时写 `sessionStorage` 以便跳转后回读；调试脚本 `data/_51dbg.py`（本机调试用、未入库；`trigger`：清 WAF cookie + 连开详情页触发滑块；`drag`：直接拖当前验证码页）

## 改版自查与更新（出现 `[SKILL_UPDATE_NEEDED]` 时）

1. **先看现场**：
   ```powershell
   cd <你的 job-apply 目录>
   & .venv\Scripts\python.exe -X utf8 recon.py <platform> <url>   # 导出截图/HTML/候选按钮到 data/recon/
   & .venv\Scripts\python.exe -X utf8 diag.py <platform>          # 打开首页截图看是否正常
   ```
   `data/skill_health.json` 里有最近的事件（时间/平台/原因/详情）。
2. **对照本文件**上面的选择器与流程，用 CDP 在页面里 `c.js(...)` 查新 DOM（`document.querySelectorAll`）。
3. **只改对应文件**：
   - 搜索：`search.py`（猎聘）、`boss_search.py`、`zhaopin_search.py`、`job51_search.py`
   - 投递：`apply.py`（猎聘）、`boss_apply.py`、`zhaopin_apply.py`、`job51_apply.py`
   - 平台 URL/登录规则：`platforms.py`；规则：`rules.py`；配置：`config.json`
   - 如新增易变点，在脚本里补 `skill_health.note(平台, 原因, 详情)` 的触发条件
4. **先演练**：对应 `*_apply.py --limit 2`（不带 `--submit`）确认回到了 `dry_run_ready`，再真实投递。
5. **更新文档**：把新选择器/新坑写回本文件与项目 `README.md`，下次就不会再踩。

## 聊天 / 对方消息自动处理（`send_resumes.py`）

每次投递任务开始时运行：检查各平台会话列表里**最近 14 天内对方有回复的会话**（会话列表时间，`--days`，0=不限；不限是否本系统投递的岗位——对方主动来消息的「新招呼」也算）；只看「对方在我方最后一条消息之后」的留言：
- **索要简历（文字、BOSS「求简历」卡片、智联索要卡片）→ 直接发简历**；**同一会话从头到尾只投递一次**
- **单纯聊天（不是索要简历）→ 回复自动回复语**（文案 `config.json → apply.auto_reply.text` + 填了 `github_url` 时的 `github_text`）；**同一会话从头到尾只回复一次**
- 同一轮二选一（索要简历优先）；但**简历已处理过**（已发 / `skipped_job_closed`）而对方还发过聊天消息 → 仍会按「单纯聊天」补回一次自动回复（`decide_actions(..., has_chat)`）
去重：`data/resume_requests.json`（`handled`=简历已发或 `skipped_job_closed`、`replied`=自动回复已发，键=`<平台>:conv:<会话标识>`（BOSS 公司|HR名、猎聘 toImid、智联 sessionId），每个只做一次；`log`）。默认演练，`--submit` 才发送。
- 列表时间解析（`parse_list_time`）：`HH:MM`（今天）/`昨天`/`昨天 HH:MM`/`星期X`/`M月D日`/`YYYY-MM-DD`/`N天前`/`刚刚`；解析不了 → 跳过（宁可不看）。例：今天 12-28 周一，`星期六`→12-26，`12月17日`→12-17（11 天，算 14 天内），`12月9日`→超 14 天跳过。
- 去重键示例：`boss:conv:<公司>|<HR名>`、`liepin:conv:<toImid>`、`zhaopin:conv:<sessionId>`；旧版 `平台:job_id` 键已废弃。

### BOSS直聘
- 聊天页 `https://www.zhipin.com/web/geek/chat`；左侧会话列表 `.user-list li`（`.name-box > span` = 姓名/公司/角色，`.last-msg-text`，`.message-status` 有值 = 最后一条是我方发的 [送达]/[已读]，`.notice-badge` = 对方未读数）
- **坑（2026-12-28 修）**：`notice-badge`（未读红点）代表「对方发来的消息未读」→ **必须处理**；之前代码 `if status or unread: continue` 把未读会话当成了「最后一条是我方消息」全跳过 → 对方索要简历/聊天全没回。现在只按 `.message-status` 判断 last-is-mine
- 打开会话：对该 li 真实鼠标点击（`li.click()` 无效）；会话岗位 `.chat-position-content`（文本里有岗位名+薪资+地点）；消息 `.chat-record .message-item.item-myself / .item-friend / .item-system`，文本 `.text-content`（推广卡片「你与该职位竞争者PK情况」无 `.text-content`，不算对方消息）、`data-mid`
- **「求简历」卡片**：`.message-item.item-friend .message-dialog-both`，标题 `.message-card-top-title`「我想要一份您的附件简历，您是否同意」，按钮 `.card-btn`（拒绝/同意）→ `BOSS_MSG_JS` 取 `cardText`/`cardButtons`，`简历`+`同意` → 视为索要简历（用工具栏发简历流程发送即可）
- 边界：`item-myself`（我方消息）之后才算对方的新消息。发简历成功会追加 system：「附件简历请求已发送」→「简历.pdf | 点击预览附件简历」→「对方已同意，您的附件简历已发送给对方」——**不算边界**；简历/自动回复各按「同一会话从头到尾只做一次」去重（`handled`/`replied`，键=`boss:conv:公司|HR名`）
- **自动回复**：输入框 `#chat-input`（`div.chat-input[contenteditable=true]`）聚焦选中 → `Input.insertText` → Enter 发送（兜底 `button.btn-send`「发送」/ JS click）；**校验看 `.chat-record .message-item.item-myself .text-content` 是否包含该文本**（不能看 body.innerText）
- 发简历：工具栏 `.toolbar-btn`（文本「发简历」）。未满足条件时 class 含 `unable` + aria-label「求简历：双方回复后可用」（收到对方消息后即可用；`bothTalked=false` 但 `exchangeOptGray=true` 时也可用）；点击 → 弹 `.panel-resume`（「确定向 Boss 发送简历吗？」）→ 点 `.btn-sure-v2`「确定」→ 对话里出现 system 消息（校验要认 system）。**若对方发过「求简历」卡片，点「发简历」会直接发送、不弹 `.panel-resume`** → `boss_send_resume` 轮询最多 6 秒，新消息里出现「简历/已发送」也算成功（2026-12-28 之前会误报 failed）。若弹 `.upload-resume-dialog` = 账号没有附件简历。

### 猎聘
- 「我的沟通」：`https://c.liepin.com/` → 点 `.im-ui-basic-entry`（我的沟通）→ 右侧抽屉（`.ant-im-drawer`）联系人列表 `.im-ui-contact-list-item`
  - **坑**：标签页在后台时抽屉滑入动画会卡在 translateX(280px)（联系人 rect 跑到视口外 x≈2128）→ 操作前先 `Page.bringToFront`（`_liepin_open_im` 已做）；四分屏独立窗口后每个页面都是可见窗口里的活动页
  - 联系人：`.im-ui-contact-title-name` / `.im-ui-contact-title-sub` / `.contact-time` / `.im-ui-last-message`；有 `.im-ui-message-read-status`（`[未读]/[已读]`）= 最后一条是我方消息
  - 预览文案可能带标签（如「[简历][优先沟通]」），**不要按预览过滤**（会把对方真发的「可以聊聊」挡掉）→ 直接点开看消息
  - 点联系人（真实鼠标）→ 聊天窗（`.im-ui-chat-container`，在 `.ant-im-modal.im-ui-basic-chat-modal` 里）；可直接点下一个联系人切换会话（列表在右侧，聊天窗不遮挡）
  - 聊天窗首部文本含：姓名 | 公司 | 角色 | 岗位名 | 学历 | 经验 | 薪资 | 雇主（匿名）| 地点
  - 消息：`.im-ui-message-item` → body 带 `im-ui-message-item-send`（我方）/ `im-ui-message-item-receive`（对方）；文字 `.im-ui-txt-content`；简历卡片 `.im-ui-send-attachment-card`（「<姓名>的简历 | 在线简历 | 附件简历」）
  - **坑（2026-12-28 修，AI 说明没发出去）**：2×2 平铺后窗口视口约 1055×484，而聊天窗 `.im-ui-chat-container` 高 528 → 底部 textarea（y≈424）与「发送」按钮（y≈488）**在视口外**，真实鼠标点不到；输入的文字留在输入框里，而 `document.body.innerText` 会包含输入框里的文字 → 旧校验 `text[:12] in body_text()` 假阳性（`note_sent=True` 但消息没发出去）。修复：发送按钮不在视口内时用 JS click（apply.py `send_ai_note` / send_resumes.py `liepin_send_text`），回车兜底；**校验改成消息列表 `.im-ui-message-item` 里是否出现该文本**
- **自动回复**：聊天窗 `textarea.im-ui-textarea` 聚焦选中 → `Input.insertText` → 点 `button.im-ui-basic-send-btn`（文本「发送」，视口外则 JS click）/ 兜底 Enter → 看 `.im-ui-chat-container .im-ui-message-item` 是否包含该文本
- 发简历：`.im-ui-chat-container .chatwin-action .action-resume`（发简历）→ 弹窗「选择附件简历」（`button` 文本「立即投递」）→ 点击 → 对话出现 `.im-ui-send-attachment-card` 简历卡片（同时带一句默认消息「这是我的简历，合适的话可以随时联系我～」）

### 智联招聘
- 消息页 `https://i.zhaopin.com/im`；会话列表 `.im-session-item`（`__name` / `__company-name`（可能被截断）/ `__job` / `__salary` / `__tag`（`[送达]/[已读]`=最后是我方；`[新招呼]/[索要简历]` 或空=对方）/ `__preview-text` / `__time`）
- 打开会话：真实鼠标点 `.im-session-item` → URL `i.zhaopin.com/im?sessionId=…`（sessionId 用作会话键）；聊天区 `.im-main-panel__timeline`；header `.im-chat-header__name / __job-title / __meta-text`
- 消息气泡 `.im-message__bubble`（我方 = 带 `im-message__bubble--me`）：文字 `.im-msg-text`（card-type=text）/ `.im-msg-rich`（card-type=131，含打招呼）；在线简历卡片 `.im-msg-130`（card-type=130）；**索要简历卡片** `.im-msg-11`（card-type=11）：「我想要一份你的(附件)简历，你是否同意？」+ 按钮 `.im-msg-11__btn--agree`（同意/发附件）/ `--refuse`；**同意后卡片变为 `.im-msg-11__processed--agree`「已同意」**（`agreed`）
- **自动回复**：`textarea.im-sender__input` 聚焦选中 → `Input.insertText` → 点 `button.im-sender__send-btn` → 校验看 `.im-main-panel__timeline .im-message__bubble` 是否包含该文本
- 发简历：
  - 文字索要 → 输入框上方按钮 `.im-send-resume-nav__chip`（发简历；可能带 `--locked` / disabled）→ 弹 `.im-dialog`（「请选择要发送的简历」，选项 `li.im-resume-select__item`（`.is-active`/`.is-disabled`，优先选含「附件」的），确认按钮文本「发送」；或 confirm 模式「确定发送附件简历吗？」按钮「确定」）
  - 索要卡片 → 点该气泡的 `.im-msg-11__btn--agree`（同意/发附件）→ `onAccept`（bCardOnline/bCardAttach 预设 `directIfSingleCompliant:true`：单份合规简历直接发送，不弹窗）→ **成功后卡片变「已同意」，不一定新增消息气泡**（之前只找新气泡 → 15:01 明明已同意却报 failed）
  - **成功判定**：新气泡含简历 / 新气泡数量增加 / 页面 toast「发送简历成功」/ 该卡片 `.im-msg-11__processed--agree` 出现，任一即可
  - **职位已下线（2026-12-28）**：同意索要卡片 / 点发送后，`.im-dialog` 里报「该职位已下线或删除」→ 平台不允许发送。`zhaopin_send_resume` 认到这句话（或「已下线或删除/职位已关闭/职位不存在」）→ 关闭弹窗并返回 `closed`，`send_resumes` 记 `handled[<key>] = skipped_job_closed`（以后不再重试）
  - **坑**：该弹窗不关会一直盖在页面上，后续点会话点在弹窗上（读到错会话）→ 点会话前先 `_zhaopin_close_dialog(c)`（点 `.im-dialog__close`）；点会话后要等 header 姓名（`.im-chat-header__name`）与列表项 `__name` 一致再处理（最多 ~8.4s）

### 前程无忧
- 网页端无文字聊天（只有微信扫码沟通），`send_resumes.py` 跳过。

## 四个平台窗口 2×2 平铺（展示用，`core.tile_platform_windows` / `start.py`）

- `start.py` 打开并检查完四个平台后调用 `core.tile_platform_windows(ORDER)`：同一 Chrome 进程/资料目录不变（端口 9333，登录态共享），把四平台拆成 4 个独立窗口，用 CDP `Browser.getWindowForTarget` + `Browser.setWindowBounds` 按屏幕 `screen.availWidth/availHeight` 切成 2×2（左上猎聘 / 右上 BOSS直聘 / 左下智联招聘 / 右下前程无忧）。
- 拆窗：同一窗口里多个平台时保留排前面的，其余 `Target.createTarget(url, newWindow=true)` 新开窗口后 `Target.closeTarget` 关旧标签；窗口若 maximized 先 `windowState: normal` 再设 left/top/width/height（Chrome 最小窗口约 1108×709，允许设到 ~1069×577 没问题，实测 2×2 正常）。
- 每窗口实际内宽约 1050px，各平台脚本此前就在 ~1069 宽度下验证过；脚本按域名找标签页，不受多窗口影响。
