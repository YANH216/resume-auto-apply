# -*- coding: utf-8 -*-
"""岗位筛选规则：识别外包、招转培/骗简历、僵尸岗，并给相关性打分。

说明：全部是启发式判断（关键词 + 公司名单 + 时间/活跃度信号），
只用于减少噪音，最终是否投递由你确认（首轮）/ 规则配置决定。
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

# 用户画像（profile.py 生成）：简历技能词 + 各城市期望薪资。换用户/改简历后重跑 profile.py 即可生效。
PROFILE_FILE = Path(__file__).resolve().parent / "data" / "profile.json"
_profile_cache: dict = {"mtime": None, "data": {}}


def load_profile() -> dict:
    try:
        if not PROFILE_FILE.exists():
            return {}
        m = PROFILE_FILE.stat().st_mtime
        if _profile_cache["mtime"] != m:
            _profile_cache["data"] = json.loads(PROFILE_FILE.read_text(encoding="utf-8"))
            _profile_cache["mtime"] = m
        return _profile_cache["data"]
    except Exception:  # noqa: BLE001
        return {}

# ---------------- 词表 ----------------

# 常见人力外包/劳务派遣公司（公司名包含即命中）—— 名单可自行增删
OUTSOURCING_COMPANIES = [
    "中软国际", "软通动力", "软通", "文思海辉", "文思创新", "法本信息", "法本",
    "外企德科", "德科", "科锐国际", "科锐", "中电金信", "京北方", "博彦科技", "博彦", "中科软",
    "东软集团", "东软", "佰钧成", "诚迈科技", "诚迈", "中科创达", "人瑞人才",
    "人瑞", "万宝盛华", "易才", "FESCO", "中智", "亿达信息", "宇信科技",
    "长亮科技", "高伟达", "南天信息", "神州信息", "太极股份", "华宇软件",
    "中企人力", "仕邦", "英格玛", "锐博", "博尔捷", "云锐", "中科江南",
]

# 强外包信号（命中即视为外包；否定语境如“非外包/不接受外包”会跳过）
STRONG_OUTSOURCING_TERMS = [
    "驻场", "外派", "劳务派遣", "派遣", "人力外包", "项目外包", "外包", "项目制",
    "华为OD", "OD岗位", "OD招聘", "长期出差", "客户现场", "甲方现场",
    "客户方现场", "驻场开发", "外协",
]

# 弱外包信号（出现 3 个以上 → 黄色警告）
WEAK_OUTSOURCING_TERMS = [
    "解决方案", "系统集成", "IT服务", "信息技术服务", "人力资源服务", "人才服务",
    "技术服务", "科技推广服务", "咨询", "实施", "交付", "甲方", "客户方",
    "供应商", "众包", "承接",
]

# 工厂/工业管理系统类岗位（用户要求直接排除）：WMS/WCS/MES/MOM/PLM/ERP/工控/工厂/车间/产线等
FACTORY_TERMS = [
    "wms", "wcs", "mes", "mom", "plm", "erp", "srm", "scada", "plc", "ems",
    "工控", "工业自动化", "智能制造", "智能工厂", "工厂", "车间", "产线",
    "仓储", "制造执行", "生产管理", "设备管理", "数控", "物料管理", "工业互联网",
]
FACTORY_INDUSTRY_TERMS = [
    "工业自动化", "电气机械", "机械/设备", "仪器仪表", "整车制造", "汽车制造",
    "原材料", "化工", "矿产", "冶金", "印刷", "包装", "食品/饮料", "医药/生物",
]

# 招转培 / 骗简历 / 高风险词（命中即排除）
SCAM_TERMS = [
    "招转培", "培训贷", "先培训", "培训费", "包就业", "保offer", "付费内推",
    "内推费", "押金", "保证金", "服装费", "体检费", "报名费", "材料费",
    "刷单", "打字员", "数据录入",
]

# 可疑词（命中 → 警告，需人工看一眼）
SUSPICIOUS_TERMS = [
    "无责任底薪", "轻松", "居家办公", "在家工作", "日结", "下载APP", "下载App",
    "加微信", "加QQ", "试岗", "无经验可做", "高额回报", "月入过万",
]

# 岗位名要包含其一，才认为是前端方向
TITLE_INCLUDE = [
    "前端", "web", "frontend", "h5", "全栈", "小程序", "react", "vue",
    "node", "大前端", "javascript", "js", "跨端", "electron", "taro",
]

# 岗位名包含即排除
TITLE_EXCLUDE = [
    "实习", "兼职", "校招", "应届", "销售", "客服", "运营", "主播", "文员",
    "助理", "测试", "算法", "运维", "实施", "项目经理", "产品经理", "安卓",
    "android", "ios", "嵌入式", "硬件", "java", "python", "后端", "大数据",
    "数据开发", "管培生", "招聘专员", "行政", "人事", "财务", "讲师", "教师",
]

AI_TERMS = [
    "AI", "大模型", "LLM", "Agent", "智能体", "RAG", "MCP", "Prompt", "提示词",
    "Cursor", "Copilot", "Claude", "ChatGPT", "OpenAI", "DeepSeek", "知识库",
    "流式", "SSE", "Function Calling", "LangChain", "LangGraph", "向量",
]
FE_TERMS = [
    "React", "Vue", "Vue3", "Angular", "Svelte", "TypeScript", "JavaScript",
    "ES6", "HTML5", "CSS3", "Webpack", "Vite", "组件库", "工程化", "性能优化",
    "单元测试", "CI/CD", "Monorepo", "小程序", "React Native", "Taro",
    "Flutter", "Electron", "鸿蒙", "ArkTS", "uni-app", "Node.js", "WebSocket",
]

DEFAULT_RULES = {
    "exclude_outsourcing": True,     # 强外包词/外包名单 直接排除
    "exclude_headhunter": False,     # 是否排除猎头岗（匿名“某…”公司）
    "salary_min_k": 12,              # 硬性要求：薪资下限 >= 12K
    "require_months": 13,            # 硬性要求：必须标注 13 薪及以上（14/15/16 薪也算）
    "max_age_days": 60,              # 超过此天数未更新 → 排除（疑似僵尸岗）
    "warn_age_days": 30,             # 超过此天数未更新 → 警告
    "inactive_warn_days": 14,        # 招聘者超过此天数未上线 → 警告
    "high_salary_low_bar_k": 20,     # 高薪 + 零门槛 → 警告
    "min_jd_chars": 60,              # JD 少于这么多字 → 警告
}

# ---------------- 简历匹配（基于 简历内容） ----------------
# 简历里有的：React / Vue / TS / Taro 小程序 / React Native / 鸿蒙 ArkTS·ArkUI /
# Vite·Webpack / Redux·Vuex·Pinia / ElementUI·AntDesign·ECharts / 性能优化·组件化 /
# AI 工具(Claude Code·Cursor·Copilot)·Prompt·大模型 API·SSE·WebSocket / 飞书 / 项目管理
RESUME_POSITIVE = [
    "react", "vue", "typescript", "javascript", "html5", "css3", "taro", "小程序",
    "react native", "arkts", "arkui", "鸿蒙", "harmony", "vite", "webpack", "redux",
    "vuex", "pinia", "elementui", "element ui", "ant design", "antd", "echarts",
    "websocket", "sse", "prompt", "claude", "cursor", "copilot", "大模型", "飞书",
    "数据可视化", "后台管理", "中后台", "多端", "性能优化", "组件化", "组件库", "工程化",
]

# 简历里没有的（JD 里要求这些越多，越不搭）
RESUME_MISMATCH = [
    "java", "python", "golang", "go语言", "c++", "c#", "php", "rust", "spring",
    "springboot", "django", "flask", "fastapi", ".net", "mysql", "redis", "mongodb",
    "postgres", "数据库", "微服务", "分布式", "高并发", "kafka", "docker", "kubernetes",
    "k8s", "hadoop", "spark", "flink", "大数据", "机器学习", "深度学习", "算法工程",
    "嵌入式", "驱动开发", "flutter", "electron", "webgl", "three.js", "threejs",
    "cocos", "unity", "音视频", "webrtc", "直播", "低代码", "运维", "测试开发",
    "自动化测试", "android原生", "ios原生", "objective-c", "swift", "kotlin", "dart",
]

DEFAULT_FIT = {
    "min_positive": 2,       # JD 至少命中 2 个简历里的技能词（React/Vue/TS/小程序/鸿蒙/AI 等）
    # 注：JD 里顺带要求 Python/Java/数据库/微服务等后端技术不影响投递（用户确认：无所谓）
}


def _hit(text: str, term: str) -> bool:
    if re.fullmatch(r"[A-Za-z0-9 +#./-]+", term):
        return re.search(r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])", text, re.I) is not None
    return term.lower() in text


def resume_fit(job: dict, cfg: dict | None = None) -> dict:
    """判断岗位 JD 和简历的技能重合度。返回 {fit: ok|exclude, positive, mismatch, reasons}。

    只看「JD 里有没有简历里的东西」；JD 额外要求后端/数据库等不算减分项。
    """
    c = dict(DEFAULT_FIT)
    c.update(cfg or {})
    text = "\n".join([
        job.get("title") or "",
        job.get("jd_text") or "",
        job.get("card_text") or "",
    ])
    pos_terms = load_profile().get("resume_terms") or RESUME_POSITIVE
    pos = [t for t in pos_terms if _hit(text, t)]
    mis = [t for t in RESUME_MISMATCH if _hit(text, t)]
    reasons: list[str] = []
    fit = "ok"
    if len(pos) < c["min_positive"]:
        fit = "exclude"
        reasons.append(f"JD 与简历技能重合太少（命中：{'、'.join(pos) or '无'}）")
    return {"fit": fit, "positive": pos[:8], "mismatch": mis[:8], "reasons": reasons}


# ---------------- 工具函数 ----------------

def parse_salary(text: str) -> tuple[float | None, float | None]:
    """'15-20k·13薪' / '1.2-1.5万·13薪' -> (15.0, 20.0) / (12.0, 15.0)；解析不出返回 (None, None)。"""
    if not text:
        return None, None
    # “8千-1.3万”：8 千 = 8K，1.3 万 = 13K
    m = re.search(r"(\d+(?:\.\d+)?)\s*千\s*[-~至]\s*(\d+(?:\.\d+)?)\s*万", text)
    if m:
        return float(m.group(1)), float(m.group(2)) * 10
    m = re.search(r"(\d+(?:\.\d+)?)\s*[-~至]\s*(\d+(?:\.\d+)?)\s*万", text)
    if m:
        return float(m.group(1)) * 10, float(m.group(2)) * 10
    m = re.search(r"(\d+(?:\.\d+)?)\s*万", text)
    if m:
        v = float(m.group(1)) * 10
        return v, v
    m = re.search(r"(\d+(?:\.\d+)?)\s*[-~至]\s*(\d+(?:\.\d+)?)\s*[kK]", text)
    if m:
        return float(m.group(1)), float(m.group(2))
    m = re.search(r"(\d+(?:\.\d+)?)\s*[kK]", text)
    if m:
        v = float(m.group(1))
        return v, v
    return None, None


def parse_months(text: str) -> int | None:
    """'15-20k·13薪' -> 13；没有标注薪数返回 None。"""
    if not text:
        return None
    m = re.search(r"(\d{1,2})\s*薪", text)
    if m:
        return int(m.group(1))
    return None


def parse_days(text: str) -> int | None:
    """'3天前更新' / '一周前在线' / '12月2日更新' -> 距今天数。"""
    if not text:
        return None
    t = text.strip()
    if re.search(r"刚刚|今日|今天|在线$|今日活跃|刚刚活跃", t):
        return 0
    m = re.search(r"(\d+)\s*小时前", t)
    if m:
        return 0
    # 先处理“2026-12-26” /“12月2日”这类日期，避免被后面的“N个月”规则误匹配
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", t)
    if m:
        try:
            d = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            return max((datetime.now() - d).days, 0)
        except ValueError:
            return None
    m = re.search(r"(\d{1,2})月(\d{1,2})日", t)
    if m:
        now = datetime.now()
        try:
            d = datetime(now.year, int(m.group(1)), int(m.group(2)))
            if d > now:
                d = d.replace(year=now.year - 1)
            return (now - d).days
        except ValueError:
            return None
    m = re.search(r"(\d+)\s*天", t)
    if m:
        return int(m.group(1))
    m = re.search(r"(\d+)\s*日内", t)  # BOSS 的“3日内活跃”
    if m:
        return int(m.group(1))
    m = re.search(r"(\d+)\s*周", t)
    if m:
        return int(m.group(1)) * 7
    if "半年前" in t:
        return 180
    m = re.search(r"(\d+)\s*个?月", t)
    if m:
        return int(m.group(1)) * 30
    m = re.search(r"(\d+)\s*年", t)
    if m:
        return int(m.group(1)) * 365
    return None


NEG_PREFIX = re.compile(r"(非|不|无|拒|勿|免|不含|不涉及|无需|杜绝|严禁)[^，。；\n]{0,4}$")


def hit_nonnegated(text: str, term: str) -> bool:
    """匹配词，但跳过 '非外包' / '不接受外包' 这类否定语境。"""
    for m in re.finditer(re.escape(term), text, flags=re.I):
        before = text[max(0, m.start() - 8):m.start()]
        if NEG_PREFIX.search(before):
            continue
        return True
    return False


def is_headhunter(job: dict) -> bool:
    company = (job.get("company") or "").strip()
    if company.startswith("某"):
        return True
    if job.get("is_headhunter_detail") or "猎头顾问" in (job.get("detail_text") or ""):
        return True
    return bool(job.get("is_headhunter"))


# ---------------- 主判定 ----------------

def evaluate(job: dict, rules: dict | None = None, card_level: bool = False) -> dict:
    """返回 {verdict: ok|warn|exclude, exclude_reasons, warn_reasons, tags}。

    card_level=True：只做卡片级预筛（不检查薪资/时间/活跃度/JD 长度，这些要详情页才知道）。
    """
    cfg = dict(DEFAULT_RULES)
    cfg.update(rules or {})

    title = (job.get("title") or "").strip()
    company = (job.get("company") or "").strip()
    exp = job.get("exp") or ""
    edu = job.get("edu") or ""
    jd = job.get("jd_text") or ""
    company_text = job.get("company_text") or ""
    text_all = "\n".join([title, jd, company_text])
    exclude_reasons: list[str] = []
    warn_reasons: list[str] = []
    tags: list[str] = []

    def exclude(msg: str) -> None:
        exclude_reasons.append(msg)

    def warn(msg: str) -> None:
        warn_reasons.append(msg)

    # 1) 平台广告位
    if job.get("is_ad"):
        exclude("平台广告位岗位")

    # 2) 标题方向
    tl = title.lower()
    if not any(t.lower() in tl for t in TITLE_INCLUDE):
        exclude("岗位名不是前端方向")
    for w in TITLE_EXCLUDE:
        if re.fullmatch(r"[A-Za-z0-9 +#./-]+", w):
            hit = re.search(r"(?<![A-Za-z0-9])" + re.escape(w) + r"(?![A-Za-z0-9])", title, re.I) is not None
        else:
            hit = w.lower() in tl
        if hit:
            exclude(f"岗位名含「{w}」")
            break
    if edu in ("硕士", "博士"):
        exclude(f"学历要求{edu}")

    # 2.5) 工厂/工业管理系统类岗位（用户要求直接排除）
    factory_text = "\n".join([title, jd, company_text, job.get("publisher_seg") or ""])
    f_hits: list[str] = []
    for t in FACTORY_TERMS:
        if re.fullmatch(r"[A-Za-z0-9 +#./-]+", t):
            if re.search(r"(?<![A-Za-z0-9])" + re.escape(t) + r"(?![A-Za-z0-9])", factory_text, re.I):
                f_hits.append(t)
        elif t in factory_text:
            f_hits.append(t)
    for t in FACTORY_INDUSTRY_TERMS:
        if t in company_text:
            f_hits.append("行业:" + t)
    if f_hits:
        exclude("工厂/工业管理系统类岗位（" + "、".join(dict.fromkeys(f_hits)) + "）")

    # 3) 外包公司名单（岗位公司名 + 招聘方/顾问公司名 都查；匿名化的外包岗如「某深圳大型通信设备公司」
    #    只能靠详情页里的招聘顾问/发布者公司名识别，如「猎头顾问 · 北京科锐国际人力资源股份有限公司」）
    recruiter_text = (job.get("recruiter_text") or "").strip()
    out_hit = ""
    for name in OUTSOURCING_COMPANIES:
        nl = name.lower()
        if nl in company.lower():
            out_hit = f"公司在常见外包/人力公司名单（{name}）"
            break
        if recruiter_text and nl in recruiter_text.lower():
            out_hit = f"招聘方是外包/人力公司（{name}｜{recruiter_text[:40]}）"
            break
    if not out_hit:
        m_hr = re.search(r"人力资源|劳务派遣|劳务服务|人才服务|人力资本", company + " " + recruiter_text)
        if m_hr:
            out_hit = f"公司/招聘方是人力资源/劳务公司（{m_hr.group(0)}｜{(recruiter_text or company)[:40]}）"
    if out_hit:
        exclude(out_hit)

    # 4) 招转培 / 骗简历
    for term in SCAM_TERMS:
        if hit_nonnegated(text_all, term):
            exclude(f"含高风险词「{term}」（疑似招转培/骗简历）")
            break
    for term in SUSPICIOUS_TERMS:
        if hit_nonnegated(text_all, term):
            warn(f"含可疑词「{term}」")
            break

    # 5) 强外包词
    out_terms = [t for t in STRONG_OUTSOURCING_TERMS if hit_nonnegated(text_all, t)]
    if out_terms:
        if cfg["exclude_outsourcing"]:
            exclude("含外包/驻场信号：" + "、".join(out_terms[:3]))
        else:
            tags.append("外包信号:" + "/".join(out_terms[:3]))

    # 6) 弱外包信号
    weak = [t for t in WEAK_OUTSOURCING_TERMS if t in text_all]
    if len(weak) >= 3:
        warn("外包弱信号较多：" + "、".join(weak[:4]))
    elif weak:
        tags.append("弱信号:" + "/".join(weak[:3]))

    # 7) 薪资与门槛
    salary_text = job.get("salary_text") or ""
    smin, smax = parse_salary(salary_text)
    months = parse_months(salary_text)
    job["salary_min_k"], job["salary_max_k"], job["salary_months"] = smin, smax, months
    if (
        smax is not None
        and smax >= cfg["high_salary_low_bar_k"]
        and re.search(r"经验不限|在校|应届|1年以下|1年以内", exp)
        and "不限" in edu
    ):
        warn("高薪但零门槛（疑似虚假/引流岗）")
    # 硬性要求：薪资下限 ≥ 期望职位里对应城市的底线，且明确标注 ≥ require_months 薪
    exp_min_k = cfg["salary_min_k"]
    exp_city = ""
    location = job.get("location") or ""
    for e in (load_profile().get("expectations") or cfg.get("expectations", [])):
        names = [e.get("city", "")] + list(e.get("aliases", []))
        if any(n and n in location for n in names):
            exp_min_k = e.get("salary_min_k", exp_min_k)
            exp_city = e.get("city", "")
            break
    job["salary_expected_min_k"] = exp_min_k
    if not card_level:
        if smin is None:
            exclude("未标注薪资/薪数，无法确认是否满足期望（12K+ 且 13 薪）")
        else:
            if smin < exp_min_k:
                where = f"（{exp_city}期望）" if exp_city else ""
                exclude(f"薪资下限 {smin:g}K 低于期望底线 {exp_min_k}K{where}（{salary_text}）")
            need_m = cfg.get("require_months") or 0
            if need_m:
                if months is None:
                    exclude(f"未标注 13 薪及以上（{salary_text}）")
                elif months < need_m:
                    exclude(f"薪数 {months} 薪低于 {need_m} 薪（{salary_text}）")

        # 8) 更新时间（僵尸岗）
        age = parse_days(job.get("posted_text") or "")
        if age is not None:
            if age >= cfg["max_age_days"]:
                exclude(f"职位已 {age} 天未更新（疑似僵尸岗）")
            elif age >= cfg["warn_age_days"]:
                warn(f"职位已 {age} 天未更新")

        # 9) 招聘者活跃度
        act = parse_days(job.get("active_text") or "")
        if act is not None and act >= cfg["inactive_warn_days"]:
            warn(f"招聘者约 {act} 天未上线")

        # 10) JD 空泛
        if jd and len(jd) < cfg["min_jd_chars"]:
            warn(f"JD 过于简短（{len(jd)} 字）")

    # 11) 猎头岗
    hh = is_headhunter(job)
    job["is_headhunter"] = hh
    if hh:
        tags.append("猎头岗")
    if hh and cfg["exclude_headhunter"]:
        exclude("猎头岗位（按配置排除）")

    verdict = "exclude" if exclude_reasons else ("warn" if warn_reasons else "ok")
    return {
        "verdict": verdict,
        "exclude_reasons": exclude_reasons,
        "warn_reasons": warn_reasons,
        "tags": tags,
    }


def relevance_score(job: dict) -> int:
    """和求职者背景（7 年前端、偏 AI 应用）的相关性打分。"""
    text = (job.get("title") or "") + "\n" + (job.get("jd_text") or "") + "\n" + (job.get("card_text") or "")
    score = 0
    title = job.get("title") or ""
    if re.search(r"前端|web|frontend|全栈", title, re.I):
        score += 5
    if re.search(r"AI|大模型|智能体|Agent", title, re.I):
        score += 4
    ai_hits = sum(1 for t in AI_TERMS if re.search(re.escape(t), text, re.I))
    fe_hits = sum(1 for t in FE_TERMS if re.search(re.escape(t), text, re.I))
    score += min(ai_hits, 4) * 2 + min(fe_hits, 6)

    exp = job.get("exp") or ""
    if re.search(r"3-5年|3-6年|5-10年|3年以上|5年以上", exp):
        score += 4
    elif "经验不限" in exp:
        score += 1
    elif re.search(r"10年以上", exp):
        score -= 3

    age = parse_days(job.get("posted_text") or "")
    if age is not None:
        if age <= 3:
            score += 4
        elif age <= 7:
            score += 2

    smin, smax = job.get("salary_min_k"), job.get("salary_max_k")
    if smax is not None and smax >= 15:
        score += 1
    return score
