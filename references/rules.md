# 筛选规则与用户画像（references/rules.md）

## 规则引擎（E:\workspace\job-apply\rules.py）

`rules.evaluate(job, rules_cfg, card_level=False)` 返回 `{verdict: ok|warn|exclude, exclude_reasons, warn_reasons, tags}`：

| 阶段 | 规则 |
|---|---|
| 2 | 岗位名必须含前端方向词（前端/web/frontend/h5/全栈/小程序/React/Vue…）；排除含实习/兼职/校招/销售/客服/测试/后端/安卓/iOS/嵌入式/Java/Python 等词（英文词按词边界，不误伤 JavaScript）；学历硕士/博士排除 |
| 2.5 | **工厂/工业管理系统类排除**（`FACTORY_TERMS` + `FACTORY_INDUSTRY_TERMS`）：WMS/WCS/MES/MOM/PLM/ERP/SRM/SCADA/PLC/EMS、工控、工业自动化、智能制造、工厂、车间、产线、仓储、制造执行、生产管理、设备管理、数控、物料管理、工业互联网；行业含工业自动化/电气机械/机械/设备/仪器仪表/整车制造/汽车制造/原材料/化工/矿产/冶金/印刷/包装/食品/医药等 |
| 3 | 常见外包公司名单（中软国际/软通动力/文思海辉/法本/外企德科/科锐国际/科锐/中电金信/京北方…）排除；**岗位公司名 + 招聘方/顾问公司名（`recruiter_text`：猎聘详情页「猎头顾问 · XX公司」、BOSS `.job-boss-info` 如「张女士｜科锐国际｜猎头顾问」、智联 proxyName+publisher_seg）都查**；公司/招聘方名含「人力资源/劳务派遣/劳务服务/人才服务/人力资本」或公司介绍含「劳务派遣经营许可证」也排除（2026-12-28 加：外企德科/北京科锐等把公司匿名成「某深圳大型通信设备公司」时靠招聘方公司名识别） |
| 4 | 招转培/骗简历词排除（培训费/押金/保证金/内推费/刷单等，带否定语境跳过）；可疑词警告（轻松/日结/加微信…） |
| 5 | 强外包/驻场词排除：驻场/外派/劳务派遣/派遣/人力外包/项目外包/外包/项目制/华为OD/客户现场/驻场开发/外协…（“非外包/不接受外包”等否定会跳过） |
| 6 | 弱外包信号（解决方案/系统集成/IT 服务/实施/交付/甲方…）≥3 个 → 警告 |
| 7 | **薪资硬性规则**：解析薪资（K/万/千-万）与薪数（N薪）；下限必须 ≥ 该城市期望底线（来自 `profile.json → expectations`）、且必须标注 ≥13 薪（14/15/16 薪都算）；未标注/低于 → 排除；高薪零门槛 → 警告 |
| 8-10 | 发布时间（≥60 天未更新排除、≥30 天警告）、招聘者活跃度（≥14 天未上线警告）、JD <60 字警告（`card_level=True` 时跳过） |
| 11 | 猎头岗标记（匿名公司/猎头顾问）；`exclude_headhunter` 控制是否排除（默认不排除） |

`rules.resume_fit(job)`：JD 至少命中 `min_positive=2` 个**简历里有的技能词**（优先用 `profile.json → resume_terms`，没有则用内置 `RESUME_POSITIVE`）。`RESUME_MISMATCH`（Java/Python/数据库/微服务…）只做记录，**不排除**（用户确认后端要求无所谓）。

`rules.relevance_score(job)`：前端方向 + AI 关键词 + 前端栈命中 + 经验匹配 + 新鲜度 + 薪资。

## 用户画像（profile.py → data/profile.json）

- `resume_sources`：四个平台在线简历页（BOSS `web/geek/resume`、智联 `i.zhaopin.com/resume`、51job `www.51job.com/resume/center`、猎聘 `c.liepin.com/resume/edit`）
- `resume_terms`：把四页文本合并后按 `TERM_DICT` 命中得到的技能词（React/Vue/TS/Taro/小程序/React Native/鸿蒙 ArkTS/ECharts/Prompt/大模型…）
- `expectations`：各平台**期望职位**的薪资合并（同城取最低下限、最高上限）：BOSS 简历页「前端开发工程师13-16K杭州」；51job 首页「我的求职意向：海口 前端开发 1.2万-1.5万/月」；智联「根据求职意向匹配：南京 JavaScript 12000-15000/月」
- `rules.py` 每次调用会自动 `load_profile()`（按文件 mtime 缓存）→ **换用户/改简历/改期望后重跑 `profile.py --refresh`，筛选规则自动跟着变**

## 配置（config.json）

- `keywords`：搜索关键词（四平台共用）
- `cities`（猎聘）、`boss_cities`（BOSS）：城市码列表；智联/51job 的城市码在各自 `*_search.py` 顶部常量里
- `rules.salary_min_k`：无匹配城市时的兜底底薪；`rules.require_months`: 13（必须 13 薪及以上）
- `rules.expectations`：期望职位读不到时的兜底（与 profile.json 的 expectations 结构相同）
- `apply.daily_limit` / `min_delay_seconds` / `max_delay_seconds` / `ai_note`（AI 投递说明模板，`{title}` 会替换成岗位名）

## 用户偏好变更时

用户说“以后只看某城市/薪资要多少/排除某某/换一句 AI 留言/某个行业不要”时：
改 `config.json`（关键词、城市、ai_note、rules 阈值）或在 `rules.py` 对应词表里增删，改完跑对应 `*_search.py` + `*_apply.py --limit 2` 演练确认，再把变化同步到 SKILL 文档。
