# -*- coding: utf-8 -*-
"""智联招聘 搜索 + 卡片级预筛。

用法:
    .venv\\Scripts\\python.exe -X utf8 zhaopin_search.py
    .venv\\Scripts\\python.exe -X utf8 zhaopin_search.py --pages 2
    .venv\\Scripts\\python.exe -X utf8 zhaopin_search.py --city <城市码> --keyword <关键词>

输出:
    data/jobs_zhaopin.json      岗位卡片 + 预筛判定 + 分数
    data/candidates_zhaopin.md  可投 / 待定 / 已排除 清单

说明:
- 搜索页 https://www.zhaopin.com/jobs/?jl=<城市码>&kw=<关键词> 是「左列表 + 右详情」的瀑布流，
  往下滚动会自动加载下一页（每页 20 条）；&p=2 这种 URL 参数无效。
- 每条岗位的完整数据挂在左侧 .job-card 的 Vue 实例上（card.__vue__.$props.job），
  JobListPanel 的 $props.list 是已加载的全部岗位（含已加载的后续页）。
- 城市码（jl）：在 config.json → zhaopin_cities 里配置（{"城市名": "城市码"}，可从 zhaopin.com/search 页
  URL 的 jl 参数或 citymap 里查；省级码与市级码不同）。
- 列表页 salary60 有「1.6-2万」「1-1.5万·14薪」「7000-14000元」几种写法；
  rules.parse_salary 不认「元」，这里统一把「元」换算成 K 形式（原始值保留在 salary_raw）。
"""

from __future__ import annotations

import argparse
import json
import random
import re
import time
import urllib.parse
from collections import Counter
from datetime import datetime

import core
import rules

CONFIG_FILE = core.ROOT / "config.json"
JOBS_FILE = core.DATA_DIR / "jobs_zhaopin.json"
CAND_FILE = core.DATA_DIR / "candidates_zhaopin.md"

# 智联搜索页城市码（jl）：来自 config.json → zhaopin_cities（{"城市名": "城市码"} 或 [[名称, code], ...]）


def resolve_cities(cfg: dict) -> list[tuple[str, str]]:
    zc = cfg.get("zhaopin_cities") or {}
    if isinstance(zc, dict):
        return [(str(k), str(v)) for k, v in zc.items()]
    if isinstance(zc, list):
        return [(str(x[0]), str(x[1])) for x in zc if isinstance(x, (list, tuple)) and len(x) >= 2]
    return []

PAGE_SIZE = 20

# 默认每个关键词每个城市抓 3 页（60 条）：智联要求「薪资下限达标 + 明确 13 薪及以上」，
# 1 页（20 条）可投池太小（实测仅 2 个能过详情规则），3 页能过详情规则的约 6 个。
DEFAULT_PAGES = 3

# 卡片就绪：.job-card 的 Vue 实例上有 $props.job
READY_JS = """(() => {
  const c = document.querySelector('.job-card');
  return !!(c && c.__vue__ && c.__vue__.$props && c.__vue__.$props.job);
})()"""

# 已加载数量 / 是否还有更多
LEN_JS = r"""
(() => {
  const card = document.querySelector('.job-card');
  let vm = card && card.__vue__;
  for (let i = 0; vm && i < 6; i++) {
    if (vm.$props && Array.isArray(vm.$props.list)) {
      return {len: vm.$props.list.length, hasMore: !!vm.$props.hasMore, loadingMore: !!vm.$props.loadingMore};
    }
    vm = vm.$parent;
  }
  return {len: 0, hasMore: false, loadingMore: false};
})()
"""

# 从 JobListPanel.$props.list 提取前 n 条岗位（裁剪成列表页需要的字段）
EXTRACT_JS = r"""
(() => {
  const card = document.querySelector('.job-card');
  let vm = card && card.__vue__;
  let list = null, hasMore = false;
  for (let i = 0; vm && i < 6; i++) {
    if (vm.$props && Array.isArray(vm.$props.list)) {
      list = vm.$props.list;
      hasMore = !!vm.$props.hasMore;
      break;
    }
    vm = vm.$parent;
  }
  if (!list) return {items: [], hasMore: false, total: 0};
  const want = __WANT__;
  const items = list.slice(0, want).map(j => {
    const jd = (j.jobDetailData && typeof j.jobDetailData === 'object') ? j.jobDetailData : {};
    const pos = jd.position || {};
    const base = pos.base || {};
    const desc = pos.desc || {};
    const date = pos.date || {};
    const staff = jd.staff || {};
    const labels = (j.commercialLabel || []).map(x => (x && x.typeName) || '').filter(Boolean);
    const skills = (j.skillLabel || []).map(x => (x && x.value) || '').filter(Boolean);
    const proxyName = (j.proxyModel && j.proxyModel.proxiedOrgName)
      || (jd.companyProxy && jd.companyProxy.companyName)
      || (pos.other && pos.other.rpoProxyDisplayOrgName) || '';
    const number = j.number || base.positionNumber || '';
    return {
      number: number,
      title: j.name || base.positionName || '',
      company: j.companyName || '',
      salary: j.salary60 || base.salary || '',
      salaryReal: j.salaryReal || '',
      city: j.workCity || '',
      district: j.cityDistrict || '',
      street: j.streetName || '',
      exp: j.workingExp || base.positionWorkingExp || '',
      edu: j.education || base.education || '',
      publishTime: j.publishTime || base.publishTime || '',
      updateText: date.positionUpdateTimeText || '',
      jd: desc.description || j.jobDescription || '',
      labels: labels,
      skills: skills.slice(0, 12),
      proxyName: proxyName,
      industry: j.industryName || '',
      scale: j.companySize || '',
      property: j.property || '',
      hrOnline: staff.hrOnlineState || '',
      lastOnline: staff.lastOnlineTimeText || '',
      activity: Array.isArray(staff.activityLevel) ? staff.activityLevel : [],
      hasApplied: !!j.hasAppliedPosition,
      url: j.positionUrl || j.positionURL || (number ? ('https://www.zhaopin.com/jobdetail/' + number + '.htm') : ''),
    };
  });
  return {items, hasMore, total: list.length};
})()
"""

YUAN_RE = re.compile(r"(\d+(?:\.\d+)?)\s*[-~至]\s*(\d+(?:\.\d+)?)\s*元(\s*·\s*\d+\s*薪)?")


def load_config() -> dict:
    return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))


def normalize_salary(text: str) -> str:
    """'7000-14000元' -> '7-14K'；'8000-10000元·13薪' -> '8-10K·13薪'；万/K 格式原样返回。

    日薪/时薪/按次（含 '/' 的，如 '130-150元/天'、'180元/次'）不做换算。
    """
    t = (text or "").strip()
    if not t or "/" in t:
        return t
    m = YUAN_RE.search(t)
    if m:
        lo, hi = float(m.group(1)) / 1000.0, float(m.group(2)) / 1000.0
        suffix = (m.group(3) or "").replace(" ", "")
        return f"{lo:g}-{hi:g}K{suffix}"
    return t


def build_url(kw: str, city_code: str) -> str:
    return "https://www.zhaopin.com/jobs/?jl=" + str(city_code) + "&kw=" + urllib.parse.quote(kw)


def _connect(url: str) -> core.Chrome:
    c = core.Chrome("zhaopin", start_url=url)
    try:
        c.wait_for("document.readyState === 'complete'", timeout=40)
    except Exception:  # noqa: BLE001
        pass
    return c


def fetch_page(url: str, pages: int = 1) -> list[dict]:
    """打开搜索页，按需向下滚动加载到 pages 页，返回岗位原始条目列表。"""
    want = pages * PAGE_SIZE
    for attempt in (1, 2):
        c = None
        try:
            c = _connect(url)
            ok = c.wait_for(READY_JS, timeout=25)
            if not ok:
                # 可能是空结果页
                info = c.js(LEN_JS) or {}
                if not info.get("len"):
                    return []
            # 滚动加载更多页
            deadline = time.time() + 25 + 3 * pages
            while time.time() < deadline:
                info = c.js(LEN_JS) or {}
                if info.get("len", 0) >= want or not info.get("hasMore"):
                    break
                c.js("window.scrollTo(0, document.documentElement.scrollHeight)")
                time.sleep(2.0)
            res = c.js(EXTRACT_JS.replace("__WANT__", str(want))) or {}
            items = res.get("items") or []
            if not items:
                import skill_health
                skill_health.note("智联招聘", "搜索页未解析到岗位数据（可能改版/登录失效/被验证页拦截）",
                                  f"{c.title()[:40]} | {c.url()[:90]}")
            return items
        except Exception as exc:  # noqa: BLE001
            print(f"[WARN] 第 {attempt} 次抓取失败: {exc}")
            time.sleep(2)
        finally:
            if c is not None:
                c.close()
    return []


def to_job(item: dict, keyword: str, city_label: str) -> dict:
    salary_raw = (item.get("salary") or "").strip()
    salary_text = normalize_salary(salary_raw)
    loc = " ".join(x for x in [item.get("city") or city_label, item.get("district"), item.get("street")] if x)

    posted = (item.get("updateText") or "").strip()
    if not posted:
        posted = (item.get("publishTime") or "")[:10]  # 'YYYY-MM-DD HH:MM:SS' -> 'YYYY-MM-DD'

    active = (item.get("hrOnline") or "").strip()
    if not active:
        for a in item.get("activity") or []:
            if any(k in str(a) for k in ("活跃", "在线", "回复")):
                active = str(a)
                break
    if not active:
        active = (item.get("lastOnline") or "").strip()

    labels = item.get("labels") or []
    proxy = (item.get("proxyName") or "").strip()
    is_headhunter = (
        "猎头" in (item.get("company") or "")
        or any("代招" in l for l in labels)
        or bool(proxy)
    )

    card_text = " | ".join(
        x for x in [
            item.get("exp"),
            item.get("edu"),
            " ".join(item.get("skills") or []),
            item.get("industry"),
            item.get("scale"),
            " ".join(labels),
            ("代招企业:" + proxy) if proxy else "",
        ] if x
    )
    company_text = " ".join(
        x for x in [item.get("industry"), item.get("scale"), item.get("property"), proxy] if x
    )

    jid = item.get("number") or ""
    url = item.get("url") or (f"https://www.zhaopin.com/jobdetail/{jid}.htm" if jid else "")
    return {
        "source": "zhaopin",
        "job_id": jid,
        "title": item.get("title") or "",
        "company": item.get("company") or "",
        "location": loc or city_label,
        "exp": item.get("exp") or "",
        "edu": item.get("edu") or "",
        "salary_text": salary_text,
        "salary_raw": salary_raw,
        "salary_real": item.get("salaryReal") or "",
        "card_text": card_text,
        "jd_text": item.get("jd") or "",
        "company_text": company_text,
        "posted_text": posted,
        "active_text": active,
        "is_headhunter": is_headhunter,
        "url": url,
        "keyword": keyword,
        "search_city": city_label,
        "platform_applied": bool(item.get("hasApplied")),
    }


def write_markdown(jobs: list[dict]) -> None:
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    ok = sorted([j for j in jobs if j["verdict"] == "ok"], key=lambda j: -j["score"])
    warn = sorted([j for j in jobs if j["verdict"] == "warn"], key=lambda j: -j["score"])
    exc = [j for j in jobs if j["verdict"] == "exclude"]

    lines = [
        f"# 智联招聘 岗位筛选结果（{now}）",
        "",
        f"- 共 {len(jobs)} 个岗位：✅ 可投 {len(ok)}｜⚠️ 待定 {len(warn)}｜❌ 排除 {len(exc)}",
        "- 卡片级预筛（rules.evaluate card_level=True）：不校验薪资底线 / 13薪 / 发布时间 / 活跃度 / JD 长度，"
        "这些在详情页由 zhaopin_apply.py 复核（列表页 salary 已尽量列出供参考：须 13 薪及以上且下限达标）。",
        "- 薪资写法统一为 K 形式（「7000-14000元」→「7-14K」）；原始写法见 jobs_zhaopin.json 的 salary_raw。",
        "",
        "## ✅ 可投（按相关度排序）",
        "",
    ]
    for i, j in enumerate(ok[:120], 1):
        flag = "（已投递过）" if j.get("applied_before") else ""
        lines += [
            f"{i}. **{j['title']}**｜{j['company']}｜{j['salary_text'] or '薪资未标'}｜{j['exp']}｜{j['edu']}｜{j['location']}｜分数 {j['score']}{flag}",
            f"   - {j['url']}",
        ]
        if j.get("tags"):
            lines.append("   - 标签：" + "；".join(j["tags"]))

    lines += ["", "## ⚠️ 待定", ""]
    for i, j in enumerate(warn[:60], 1):
        lines += [
            f"{i}. **{j['title']}**｜{j['company']}｜{j['salary_text'] or '薪资未标'}｜{j['location']}｜分数 {j['score']}",
            f"   - 原因：" + "；".join(j["warn_reasons"] + j["tags"]),
            f"   - {j['url']}",
        ]

    lines += ["", "## ❌ 已排除（按原因统计）", ""]
    cnt = Counter()
    for j in exc:
        for r in j["exclude_reasons"]:
            cnt[r] += 1
    for reason, n in cnt.most_common(20):
        lines.append(f"- {reason}：{n} 个")

    # 附：带 13 薪及以上的岗位（方便查看可投池子）
    mit = sorted(
        [j for j in jobs if (j.get("salary_months") or 0) >= 13],
        key=lambda j: -j["score"],
    )
    lines += ["", f"## 💰 标注了 13 薪及以上的岗位（{len(mit)} 个，供参考）", ""]
    for j in mit[:60]:
        lines.append(
            f"- {j['verdict']}｜**{j['title']}**｜{j['company']}｜{j['salary_text']}｜{j['location']}｜分数 {j['score']}"
            + (f"｜排除：{'；'.join(j['exclude_reasons'])}" if j["verdict"] == "exclude" else "")
        )
    CAND_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keyword", action="append", default=None, help="覆盖 config 里的 keywords，可重复")
    parser.add_argument("--pages", type=int, default=None,
                        help=f"每个关键词每个城市抓几页（每页 20 条，默认 {DEFAULT_PAGES}；也可用 config 的 zhaopin_pages）")
    parser.add_argument("--city", action="append", default=None, help="只抓指定城市码/城市名（可重复），默认用 config.json → zhaopin_cities")
    args = parser.parse_args()

    cfg = load_config()
    keywords = args.keyword or cfg["keywords"]
    pages = args.pages or cfg.get("zhaopin_pages") or DEFAULT_PAGES
    all_cities = resolve_cities(cfg)
    cities = [c for c in all_cities if not args.city or c[1] in args.city or c[0] in args.city]
    if not cities:
        print("[WARN] config.json 没有配置 zhaopin_cities（智联城市码），跳过智联搜索")
        return 1

    cards: list[dict] = []
    for (city_label, city_code) in cities:
        for kw in keywords:
            url = build_url(kw, city_code)
            got = fetch_page(url, pages=pages)
            print(f"[INFO] {city_label}({city_code}) | {kw} | {pages} 页: {len(got)} 条")
            for item in got:
                job = to_job(item, kw, city_label)
                if job["job_id"]:
                    cards.append(job)
            time.sleep(random.uniform(1.5, 3.0))

    # 去重：同一个 job_id 保留 JD 更完整的一条，合并 keywords
    best: dict[str, dict] = {}
    kw_map: dict[str, list[str]] = {}
    for job in cards:
        jid = job["job_id"]
        old = best.get(jid)
        if old is None or len(job.get("jd_text", "")) > len(old.get("jd_text", "")):
            best[jid] = job
        kws = kw_map.setdefault(jid, [])
        if job["keyword"] not in kws:
            kws.append(job["keyword"])

    try:
        apps = core.load_applications()
        applied_ids = {
            k.split(":", 1)[-1] for k, v in apps.get("applied", {}).items()
            if k.startswith("zhaopin:") and isinstance(v, dict) and v.get("status") == "submitted"
        }
    except Exception:  # noqa: BLE001
        applied_ids = set()

    jobs = []
    for jid, job in best.items():
        ev = rules.evaluate(job, cfg.get("rules"), card_level=True)
        job.update(ev)
        job["score"] = rules.relevance_score(job, cfg.get("rules"))
        job["keywords"] = kw_map.get(jid, [])
        job["applied_before"] = jid in applied_ids or bool(job.get("platform_applied"))
        jobs.append(job)

    jobs.sort(key=lambda j: (-j["score"], j["job_id"]))
    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "platform": "zhaopin",
        "keywords": keywords,
        "cities": {label: code for label, code in cities},
        "pages_per_keyword": pages,
        "total": len(jobs),
        "jobs": jobs,
    }
    JOBS_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    write_markdown(jobs)

    n_ok = sum(1 for j in jobs if j["verdict"] == "ok")
    n_warn = sum(1 for j in jobs if j["verdict"] == "warn")
    n_exc = sum(1 for j in jobs if j["verdict"] == "exclude")
    n_13 = sum(1 for j in jobs if (j.get("salary_months") or 0) >= 13)
    print(f"[OK] 共 {len(jobs)} 个岗位：可投 {n_ok}｜待定 {n_warn}｜排除 {n_exc}｜其中标注13薪及以上 {n_13}")
    print(f"[OK] 数据: {JOBS_FILE}")
    print(f"[OK] 清单: {CAND_FILE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
