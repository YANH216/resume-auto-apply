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
    # 2026-12-29 补充：外包/驻场常见的「专业技术服务」行业、ISV 本地化落地实施表述
    "专业技术服务", "外包服务", "isv", "本地化落地", "落地实施",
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

# ---- 方向 / 打分词表：来自使用者的 config.json（不入库；每个人的求职方向和技能各不相同）----
#   rules.title_include  岗位名必须包含其一（为空则不按方向筛）
#   rules.title_exclude  岗位名包含即排除
#   rules.ai_terms       加分词（标题含 → +4；正文命中 → 每个 +2，最多 4 个）
#   rules.fe_terms       技能栈加分词（正文命中 → 每个 +1，最多 6 个）

DEFAULT_RULES = {
    "exclude_outsourcing": True,     # 强外包词/外包名单 直接排除
    "exclude_headhunter": False,     # 是否排除猎头岗（匿名“某…”公司）
    "salary_min_k": 0,               # 无匹配城市期望时的兜底薪资下限（K）；0=不设底线（期望底线来自 profile.json → expectations）
    "salary_upper_ratio": 1.5,       # 薪资上限保护：岗位薪资下限 > 期望上限 × 该倍数 → 排除（0=关闭）
    "require_months": 13,            # 硬性要求：必须标注 13 薪及以上（14/15/16 薪也算；0=不要求）
    "weak_outsourcing_threshold": 2, # 弱外包信号命中多少个 → 警告（warn 默认不会自动投）
    "rejected_cache_days": 7,        # 详情页淘汰缓存 TTL（天；0=关闭）
    "max_age_days": 60,              # 超过此天数未更新 → 排除（疑似僵尸岗）
    "warn_age_days": 30,             # 超过此天数未更新 → 警告
    "inactive_warn_days": 14,        # 招聘者超过此天数未上线 → 警告
    "high_salary_low_bar_k": 20,     # 高薪 + 零门槛 → 警告
    "min_jd_chars": 60,              # JD 少于这么多字 → 警告
}

# ---------------- 简历匹配（resume_fit） ----------------
# 「简历里会什么」的技能词在运行时由 profile.py 从在线简历提取（data/profile.json → resume_terms）；
# 兜底正向词表 resume_positive 与「简历里没有的词表」resume_mismatch 都在 config.json → resume_fit（不入库）。
DEFAULT_FIT = {
    "min_positive": 2,       # JD 至少命中 2 个简历里的技能词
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
    # 简历技能词：优先 profile.json → resume_terms（profile.py 运行时从在线简历提取）；
    # 没有画像时退回 config.json → resume_fit.resume_positive；都没有就跳过这项检查。
    pos_terms = load_profile().get("resume_terms") or c.get("resume_positive") or []
    mis_terms = c.get("resume_mismatch") or []
    if not pos_terms:
        return {"fit": "ok", "positive": [], "mismatch": [],
                "reasons": ["尚无简历画像（resume_terms 为空，先跑 profile.py --refresh）"]}
    pos = [t for t in pos_terms if _hit(text, t)]
    mis = [t for t in mis_terms if _hit(text, t)]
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

    不修改传入的 job；薪资/猎头等派生字段放在返回 dict 里（调用方 job.update(ev) 即可拿到）。
    card_level=True：卡片级预筛——只校验卡片上已经有的字段：薪资/薪数（有薪资文案时）、发布时间、
    招聘者活跃度；没有的字段跳过、交给详情页复核（例如 BOSS 卡片没有薪资 → 不校验薪资）。
    """
    cfg = dict(DEFAULT_RULES)
    cfg.update(rules or {})

    title = (job.get("title") or "").strip()
    company = (job.get("company") or "").strip()
    exp = job.get("exp") or ""
    edu = job.get("edu") or ""
    jd = job.get("jd_text") or ""
    company_text = job.get("company_text") or ""
    extra_info = job.get("extra_info") or ""
    text_all = "\n".join([title, jd, company_text, extra_info])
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

    # 2) 标题方向（词表来自 config.json → rules.title_include / title_exclude）
    tl = title.lower()
    title_include = cfg.get("title_include") or []
    title_exclude = cfg.get("title_exclude") or []
    if title_include and not any(t.lower() in tl for t in title_include):
        exclude("岗位名不含方向词（config rules.title_include）")
    for w in title_exclude:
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
    factory_text = "\n".join([title, jd, company_text, extra_info, job.get("publisher_seg") or ""])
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

    # 6) 弱外包信号（命中数量达到阈值 → warn；warn 默认不会被自动投递）
    weak_all = [t for t in WEAK_OUTSOURCING_TERMS if t in text_all or t.lower() in text_all.lower()]
    weak = list(dict.fromkeys(weak_all))
    weak_threshold = int(cfg.get("weak_outsourcing_threshold") or 3)
    if weak_threshold > 0 and len(weak) >= weak_threshold:
        warn("外包弱信号较多：" + "、".join(weak[:5]))
    elif weak:
        tags.append("弱信号:" + "/".join(weak[:3]))

    # 7) 薪资与门槛
    salary_text = job.get("salary_text") or ""
    smin, smax = parse_salary(salary_text)
    months = parse_months(salary_text)
    if (
        smax is not None
        and smax >= cfg["high_salary_low_bar_k"]
        and re.search(r"经验不限|在校|应届|1年以下|1年以内", exp)
        and "不限" in edu
    ):
        warn("高薪但零门槛（疑似虚假/引流岗）")
    # 硬性要求：薪资下限 ≥ 期望职位里对应城市的底线，且明确标注 ≥ require_months 薪
    exp_min_k = cfg["salary_min_k"]
    exp_max_k = 0.0
    exp_city = ""
    location = job.get("location") or ""
    for e in (load_profile().get("expectations") or cfg.get("expectations", [])):
        names = [e.get("city", "")] + list(e.get("aliases", []))
        if any(n and n in location for n in names):
            exp_min_k = e.get("salary_min_k", exp_min_k)
            try:
                exp_max_k = float(e.get("salary_max_k") or 0)
            except Exception:  # noqa: BLE001
                exp_max_k = 0.0
            exp_city = e.get("city", "")
            break
    exp_min_k = float(exp_min_k or 0)
    need_m = cfg.get("require_months") or 0
    upper_ratio = 0.0
    try:
        upper_ratio = float(cfg.get("salary_upper_ratio") or 0)
    except Exception:  # noqa: BLE001
        upper_ratio = 0.0

    def check_salary(detail: bool) -> None:
        """薪资/薪数校验：card_level 时只校验卡片上确实有值的情况；详情页做完整校验。"""
        if smin is None:
            if detail:
                tip = f"{exp_min_k:g}K+" if exp_min_k else "期望"
                exclude(f"未标注薪资/薪数，无法确认是否满足期望（{tip} 且 {need_m} 薪）" if need_m else f"未标注薪资/薪数，无法确认是否满足期望（{tip}）")
            return
        if exp_min_k and smin < exp_min_k:
            where = f"（{exp_city}期望）" if exp_city else ""
            exclude(f"薪资下限 {smin:g}K 低于期望底线 {exp_min_k:g}K{where}（{salary_text}）")
        if exp_max_k and upper_ratio > 0 and smin > exp_max_k * upper_ratio:
            where = f"（{exp_city}期望上限 {exp_max_k:g}K）" if exp_city else f"（期望上限 {exp_max_k:g}K）"
            exclude(f"薪资下限 {smin:g}K 高于期望上限的 {upper_ratio:g} 倍{where}（{salary_text}）")
        if need_m:
            if months is None:
                # 卡片上通常带完整薪资文案（含「·13薪」）；只有标记了 card_salary_known 的平台才在卡片级按缺省排除
                if detail or job.get("card_salary_known"):
                    exclude(f"未标注 {need_m} 薪及以上（{salary_text}）")
            elif months < need_m:
                exclude(f"薪数 {months} 薪低于 {need_m} 薪（{salary_text}）")

    # 卡片级：只校验卡片已有字段；详情级：完整校验
    check_salary(detail=not card_level)
    age = parse_days(job.get("posted_text") or "")
    if age is not None:
        if age >= cfg["max_age_days"]:
            exclude(f"职位已 {age} 天未更新（疑似僵尸岗）")
        elif age >= cfg["warn_age_days"]:
            warn(f"职位已 {age} 天未更新")
    act = parse_days(job.get("active_text") or "")
    if act is not None and act >= cfg["inactive_warn_days"]:
        warn(f"招聘者约 {act} 天未上线")
    if not card_level and jd and len(jd) < cfg["min_jd_chars"]:
        warn(f"JD 过于简短（{len(jd)} 字）")

    # 11) 猎头岗
    hh = is_headhunter(job)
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
        "salary_min_k": smin,
        "salary_max_k": smax,
        "salary_months": months,
        "salary_expected_min_k": exp_min_k,
        "salary_expected_max_k": exp_max_k,
        "expected_city": exp_city,
        "is_headhunter": hh,
    }


def relevance_score(job: dict, rules: dict | None = None) -> int:
    """相关性打分（词表来自 config.json → rules.title_include / ai_terms / fe_terms）。"""
    r = rules or {}
    ti = r.get("title_include") or []
    ai = r.get("ai_terms") or []
    fe = r.get("fe_terms") or []
    text = (job.get("title") or "") + "\n" + (job.get("jd_text") or "") + "\n" + (job.get("card_text") or "")
    score = 0
    title = (job.get("title") or "").lower()
    if any(t.lower() in title for t in ti):
        score += 5
    if any(t.lower() in title for t in ai):
        score += 4
    ai_hits = sum(1 for t in ai if re.search(re.escape(t), text, re.I))
    fe_hits = sum(1 for t in fe if re.search(re.escape(t), text, re.I))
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
