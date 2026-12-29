# 筛选规则与用户画像（references/rules.md）

## 规则引擎（<你的 job-apply 目录>\rules.py）

`rules.evaluate(job, rules_cfg, card_level=False)` 返回 `{verdict: ok|warn|exclude, exclude_reasons, warn_reasons, tags, salary_min_k, salary_max_k, salary_months, salary_expected_min_k, salary_expected_max_k, expected_city, is_headhunter}`，**不修改传入的 job**（调用方 `job.update(ev)` 拿派生字段）。
`rules_cfg` = `config.json → rules`。**个人筛选偏好（城市、期望薪资、岗位方向词、简历技能词等）不写在代码里、不入库**：都在 `config.json`（使用者自己填）与运行时生成的 `data/profile.json`（`profile.py --refresh` 从在线简历 + 期望职位读取）。

`card_level=True`（搜索阶段卡片预筛）：**只校验卡片上已有的字段**——有薪资文案时先判薪资下限/上限保护/薪数（智联/51job 卡片带完整薪资文案，`card_salary_known=True` 时缺 13 薪也直接排除）；有发布时间/活跃度就判僵尸岗/不活跃；BOSS 卡片没有薪资/时间 → 留到详情页复核。

| 阶段 | 规则 |
|---|---|
| 2 | 岗位名方向词：必须含 `rules.title_include` 之一（为空则不按方向筛）；含 `rules.title_exclude` 任一 → 排除（英文词按词边界，不误伤 JavaScript 等）；学历硕士/博士排除 |
| 2.5 | **工厂/工业管理系统类排除**（`FACTORY_TERMS` + `FACTORY_INDUSTRY_TERMS`，检查 title/jd/company_text/extra_info/publisher_seg）：WMS/WCS/MES/MOM/PLM/ERP/SRM/SCADA/PLC/EMS、工控、工业自动化、智能制造、工厂、车间、产线、仓储、制造执行、生产管理、设备管理、数控、物料管理、工业互联网；行业含工业自动化/电气机械/机械/设备/仪器仪表/整车制造/汽车制造/原材料/化工/矿产/冶金/印刷/包装/食品/医药等 |
| 3 | 常见外包公司名单（中软国际/软通动力/文思海辉/法本/外企德科/科锐国际/科锐/中电金信/京北方…）排除；**岗位公司名 + 招聘方/顾问公司名（`recruiter_text`：猎聘详情页「猎头顾问 · XX公司」、BOSS `.job-boss-info`、智联 proxyName+publisher_seg）都查**；公司/招聘方名含「人力资源/劳务派遣/劳务服务/人才服务/人力资本」或公司介绍含「劳务派遣经营许可证」也排除（匿名公司名的外包岗靠招聘方公司名识别） |
| 4 | 招转培/骗简历词排除（培训费/押金/保证金/内推费/刷单等，带否定语境跳过）；可疑词警告（轻松/日结/加微信…） |
| 5 | 强外包/驻场词排除：驻场/外派/劳务派遣/派遣/人力外包/项目外包/外包/项目制/华为OD/客户现场/驻场开发/外协…（“非外包/不接受外包”等否定会跳过） |
| 6 | 弱外包信号（解决方案/系统集成/IT 服务/实施/交付/甲方/专业技术服务/外包服务/ISV/本地化落地/落地实施…）命中数 ≥ `rules.weak_outsourcing_threshold`（默认 2）→ 警告（warn 默认不自动投） |
| 7 | **薪资硬性规则**：解析薪资（K/万/千-万）与薪数（N薪）；下限必须 ≥ 该城市期望底线（`profile.json → expectations`；读不到用 `rules.expectations`；再无则 `rules.salary_min_k` 兜底，默认 0 = 不设下限）、且必须标注 ≥ `rules.require_months`（默认 13）薪（14/15/16 薪都算）；**上限保护**：岗位薪资下限 > 该城市期望上限 × `rules.salary_upper_ratio`（默认 1.5，0=关）→ 排除（避免 30-55K 远超期望的高薪/疑似猎头外包岗）；未标注/低于/超上限 → 排除；高薪零门槛 → 警告。`card_level=True` 时上述校验只用卡片已有薪资文案（详情页再做完整校验，`未标注薪资`只在详情页判） |
| 8-10 | 发布时间（≥`max_age_days` 默认 60 天未更新排除、≥`warn_age_days` 默认 30 天警告）、招聘者活跃度（≥`inactive_warn_days` 默认 14 天未上线警告）、JD <`min_jd_chars` 默认 60 字警告（JD 长度只在详情页判；发布时间/活跃度卡片上有就判） |
| 11 | 猎头岗标记（匿名公司/猎头顾问）；`exclude_headhunter` 控制是否排除（默认不排除） |

`rules.resume_fit(job, cfg)`（`cfg` = `config.json → resume_fit`，可选）：JD 至少命中 `min_positive`（默认 2）个**简历里有的技能词**——优先用 `profile.json → resume_terms`（运行时从在线简历提取），没有画像时退回 `resume_fit.resume_positive`（config），都没有就跳过这项检查；`resume_fit.resume_mismatch`（config，可选）只做记录、不排除。

`rules.relevance_score(job, rules_cfg)`：`title_include` 命中标题 +5、`ai_terms` 命中标题 +4、正文中 `ai_terms` / `fe_terms` 命中加分（各封顶）+ 经验年限匹配 + 新鲜度 + 薪资。

## 用户画像（profile.py → data/profile.json，运行时生成，不入库）

- `resume_sources`：四个平台在线简历页（BOSS `web/geek/resume`、智联 `i.zhaopin.com/resume`、51job `www.51job.com/resume/center`、猎聘 `c.liepin.com/resume/edit`）
- `resume_terms`：把四页文本合并后，按 `config.json → profile.term_dict` 命中得到的技能词（没配 term_dict 时用 `profile.py` 内置的通用技术词表 `DEFAULT_TERM_DICT` 兜底）
- `expectations`：各平台**期望职位**的薪资合并（同城取最低下限、最高上限；别名 `aliases` 沿用旧配置/profile 里的设置）：BOSS 简历页「期望职位：城市 + 岗位 + 薪资范围」、51job 首页「我的求职意向」、智联「根据求职意向匹配」
- `rules.py` 每次调用会自动 `load_profile()`（按文件 mtime 缓存）→ **换用户/改简历/改期望后重跑 `profile.py --refresh`，筛选规则自动跟着变**

## 配置（config.json，不入库）

- `keywords`：搜索关键词（四平台共用）
- `cities`（猎聘）、`boss_cities`（BOSS）、`zhaopin_cities`（智联，`{"城市名": "城市码"}`）、`job51_cities`（51job，`["城市码", ...]`）：城市码（在对应平台搜索页 URL 里查）
- `profile.term_dict`：从在线简历提取技能词用的词典（可选）
- `rules.title_include` / `title_exclude` / `ai_terms` / `fe_terms`：方向词 / 排除词 / 打分词
- `rules.salary_min_k`：无匹配城市期望时的兜底底薪（默认 0 = 不设）；`rules.require_months`：薪数下限（默认 13）
- `rules.salary_upper_ratio`：薪资上限保护倍数（默认 1.5；0=关闭）；`rules.weak_outsourcing_threshold`：弱外包信号告警阈值（默认 2）；`rules.rejected_cache_days`：详情淘汰缓存 TTL 天数（默认 7，0=关闭）
- `rules.expectations`：期望职位读不到时的兜底（与 profile.json 的 expectations 结构相同）
- `resume_fit.resume_positive` / `resume_fit.resume_mismatch` / `resume_fit.min_positive`：简历匹配（可选）
- `apply.daily_limit`（**跨多次运行累计的每日上限**：每个 `*_apply.py` 按 `applications.json` 当天 submitted 数扣减，`--ignore-daily-cap` 可忽略）/ `min_delay_seconds` / `max_delay_seconds` / `ai_note`（AI 投递说明模板，`{title}` 会替换成岗位名）
- `apply.send_retries.max_attempts` / `backoff_minutes`：`send_resumes.py` 发送失败重试上限与退避分钟数（默认 3 次 / 120 分钟）
- `waits`（scale/max_single/search_min/search_max/resume_between/cond_timeout/cond_interval）、`retention`（screenshots_days/step_logs_days）、`auto_login_wait_seconds`、`intervention.max_per_day`

## 用户偏好变更时

用户说“以后只看某城市/薪资要多少/排除某某/换一句 AI 留言/某个行业不要”时：
改 `config.json`（关键词、城市码、ai_note、rules 阈值与各词表）或改在线简历/期望职位（`profile.py --refresh` 自动同步），改完跑对应 `*_search.py` + `*_apply.py --limit 2` 演练确认。
