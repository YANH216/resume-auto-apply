# -*- coding: utf-8 -*-
"""前程无忧(51job) 搜索 + 卡片级预筛。

新版搜索页：https://we.51job.com/pc/search?keyword=<kw>&jobArea=<城市码>（SPA，接口渲染）
城市码（jobArea）：在 config.json → job51_cities 里配置（可从 51job 搜索页 URL 的 jobArea 参数查）
详情页：https://jobs.51job.com/all/<jobId>.html（服务端渲染，直接可用）

用法:
    .venv\\Scripts\\python.exe -X utf8 job51_search.py
    .venv\\Scripts\\python.exe -X utf8 job51_search.py --keyword <关键词> --city <城市码>

输出:
    data/jobs_job51.json      岗位卡片 + 预筛判定 + 分数
    data/candidates_job51.md  可投 / 待定 / 已排除 清单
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
JOBS_FILE = core.DATA_DIR / "jobs_job51.json"
CAND_FILE = core.DATA_DIR / "candidates_job51.md"

# 51job 新版搜索 jobArea 城市码：来自 config.json → job51_cities（list[str]，或 {"城市名": "城市码"}）


def resolve_cities(cfg: dict) -> list[str]:
    c = cfg.get("job51_cities")
    if isinstance(c, dict):
        return [str(v) for v in c.values()]
    return [str(x) for x in (c or [])]

CARD_JS = r"""
(() => [...document.querySelectorAll('.joblist-item')].map(el => {
  const q = s => { const x = el.querySelector(s); return x ? (x.innerText || '').trim().replace(/\s+/g, ' ') : ''; };
  const sd = el.querySelector('[sensorsdata]');
  let d = {};
  try { d = JSON.parse(sd.getAttribute('sensorsdata') || '{}'); } catch (e) {}
  const btn = el.querySelector('button.btn.apply, .br button.btn, .br .btn.apply');
  const tags = [...el.querySelectorAll('.tags .tag')].map(x => (x.innerText || '').trim()).filter(Boolean);
  const area = (d.jobArea || q('.area')).replace(/·/g, '-');
  const comp = q('.cname');
  const compInfo = q('.bc');
  const tip = q('.tip');
  const jt = String(d.jobTime || '');
  const posted = /^\d{4}-\d{2}-\d{2}/.test(jt) ? jt.slice(0, 10) : '';
  const btnText = btn ? (btn.innerText || '').trim() : '';
  // 卡片底部「投递」按钮：如果变成 已投递/继续沟通，记在 btn_text 里
  return {
    source: 'job51',
    job_id: String(d.jobId || ''),
    title: (d.jobTitle || q('.jname') || '').trim(),
    company: comp,
    location: area,
    exp: d.jobYear || '',
    edu: d.jobDegree || '',
    salary_text: d.jobSalary || q('.sal'),
    posted_text: posted,
    active_text: '',
    card_tip: tip,
    card_text: tags.join(' | ') + (tip ? ' | ' + tip : ''),
    company_text: compInfo,
    tags,
    is_ad: !!(d.advId && String(d.advId).trim()),
    is_promote: d.isPromote === '是',
    is_headhunter: false,
    btn_text: btnText,
    card_applied: /已申请|已投递/.test(btnText),
    url: d.jobId ? ('https://jobs.51job.com/all/' + d.jobId + '.html') : ''
  };
}))()
"""


def load_config() -> dict:
    return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))


def normalize_salary(text: str) -> str:
    """把 51job 的薪资文案规整成 rules.parse_salary 能正确解析的“月薪 · N薪”格式。

    - '8千-1.3万·13薪' → '0.8-1.3万·13薪'（否则 parse_salary 会把 8千-1.3万 误读成 (13, 13)）
    - '5-8千' → '0.5-0.8万'
    - '12-16万·13薪' / '20-30万/年' → 年薪，换算成月薪：'1-1.33万·13薪' / '1.67-2.5万'
    仅用于规则计算；页面原始文案仍保存在 salary_text 里。
    """
    s = (text or "").strip()
    if not s:
        return ""
    m_months = re.search(r"(\d{1,2})\s*薪", s)
    suffix = f"·{m_months.group(1)}薪" if m_months else ""
    if "万" not in s and "千" not in s:
        # K 格式（如 '12-18K·13薪'）或日薪/面议等：去掉空格原样返回
        return re.sub(r"\s+", "", s) if re.search(r"[kK]", s) else s

    def _wan(v: float, u: str) -> float:
        return v / 10 if u == "千" else v

    m = re.search(r"(\d+(?:\.\d+)?)\s*(千|万)?\s*[-~至]\s*(\d+(?:\.\d+)?)\s*(千|万)", s)
    if m:
        ua = m.group(2) or m.group(4)
        ub = m.group(4)
        vals = [_wan(float(m.group(1)), ua), _wan(float(m.group(3)), ub)]
        has_qian = "千" in (ua, ub)
    else:
        m1 = re.search(r"(\d+(?:\.\d+)?)\s*(千|万)", s)
        if not m1:
            return s
        vals = [_wan(float(m1.group(1)), m1.group(2))]
        has_qian = m1.group(2) == "千"
    # 年薪：带“/年/年薪”，或带“N薪”且数值 ≥10 万（如 12-16万·13薪；51job 月薪不会到 10 万）
    if "/年" in s or "年薪" in s or (m_months and not has_qian and all(v >= 10 for v in vals)):
        vals = [round(v / 12, 2) for v in vals]
    num = f"{vals[0]:g}-{vals[1]:g}万" if len(vals) == 2 else f"{vals[0]:g}万"
    return num + suffix


def build_url(kw: str, city_code: str, sort: int = 1) -> str:
    """sort=1 最新优先（默认，配合规则“60 天内有效”更合适）；sort=0 综合排序。"""
    u = (
        "https://we.51job.com/pc/search?keyword="
        + urllib.parse.quote(kw)
        + "&jobArea="
        + urllib.parse.quote(str(city_code))
    )
    if sort != 0:
        u += f"&sortType={int(sort)}"
    return u


def fetch_page(url: str) -> list[dict]:
    for attempt in (1, 2):
        try:
            c = core.Chrome("job51", start_url=url)
            try:
                c.wait_for("document.readyState === 'complete'", timeout=40)
                c.wait_for(
                    "document.querySelectorAll('.joblist-item').length > 0"
                    " || /暂无|没有找到|无相关/.test((document.body && document.body.innerText) || '')",
                    timeout=25,
                )
                time.sleep(1.2)  # 等卡片上的传感器/按钮渲染完整
                cards = c.js(CARD_JS) or []
                if not cards:
                    body = c.body_text()[:3000]
                    if not re.search(r"暂无|没有找到|无相关|搜索结果为空", body):
                        import skill_health
                        skill_health.note("前程无忧", "搜索页未解析到岗位卡片（可能改版/登录失效/被验证页拦截）",
                                          f"{c.title()[:40]} | {c.url()[:90]}")
                return cards
            finally:
                c.close()
        except Exception as exc:  # noqa: BLE001
            print(f"[WARN] 第 {attempt} 次抓取失败: {exc}")
            time.sleep(2)
    return []


def write_markdown(jobs: list[dict], cities: list[str]) -> None:
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    ok = sorted([j for j in jobs if j["verdict"] == "ok"], key=lambda j: -j["score"])
    warn = sorted([j for j in jobs if j["verdict"] == "warn"], key=lambda j: -j["score"])
    exc = [j for j in jobs if j["verdict"] == "exclude"]

    lines = [
        f"# 前程无忧(51job) 岗位筛选结果（{now}）",
        "",
        f"- 共 {len(jobs)} 个岗位：✅ 可投 {len(ok)}｜⚠️ 待定 {len(warn)}｜❌ 排除 {len(exc)}",
        f"- 搜索城市码：{'、'.join(cities)}；排序：最新优先（sortType=1）",
        "- 卡片级预筛：`rules.evaluate(..., card_level=True)` 只查标题方向/公司名/广告位；"
        "**薪资下限（按 profile.json 的期望薪资 / config.json）、13薪及以上、发布时间、活跃度、JD 外包词与简历匹配**"
        "都在详情页由 job51_apply.py 复核（51job 卡片上薪资含「·13薪/·14薪」标注，可先看个大概）。",
        "",
        "## ✅ 可投（卡片级通过，按相关度排序）",
        "",
    ]
    for i, j in enumerate(ok[:80], 1):
        flags = []
        if j.get("card_applied"):
            flags.append("卡片按钮显示已申请（51job 投递过）")
        elif j.get("applied_before"):
            flags.append("已在 applications.json 投递过")
        lines += [
            f"{i}. **{j['title']}**｜{j['company']}｜{j.get('salary_text', '')}｜{j['exp']}｜{j['edu']}｜"
            f"{j['location']}｜{j.get('posted_text', '')}｜分数 {j['score']}"
            + (f"｜{'；'.join(flags)}" if flags else ""),
            f"   - {j['url']}",
        ]
    lines += ["", "## ⚠️ 待定", ""]
    for i, j in enumerate(warn[:40], 1):
        lines += [
            f"{i}. **{j['title']}**｜{j['company']}｜{j.get('salary_text', '')}｜{j['location']}｜分数 {j['score']}",
            f"   - 原因：" + "；".join(j["warn_reasons"] + j["tags"]),
            f"   - {j['url']}",
        ]
    lines += ["", "## ❌ 已排除（按原因统计）", ""]
    cnt = Counter()
    for j in exc:
        for r in j["exclude_reasons"]:
            cnt[r] += 1
    for reason, n in cnt.most_common(15):
        lines.append(f"- {reason}：{n} 个")
    CAND_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keyword", action="append", default=None, help="覆盖 config.keywords")
    parser.add_argument(
        "--city", action="append", default=None,
        help="城市码（可重复）；config.json → job51_cities 配了 {城市名: 城市码} 时也可传城市名",
    )
    parser.add_argument("--sort", type=int, default=1, help="排序：1=最新优先（默认），0=综合排序")
    args = parser.parse_args()

    cfg = load_config()
    keywords = args.keyword or cfg["keywords"]
    if args.city:
        cmap = cfg.get("job51_cities") if isinstance(cfg.get("job51_cities"), dict) else {}
        cities = [str(cmap.get(x, x)) for x in args.city]
    else:
        cities = resolve_cities(cfg)
    if not cities:
        print("[WARN] config.json 没有配置 job51_cities（51job 城市码列表），跳过 51job 搜索")
        return 1

    cards: list[dict] = []
    for kw in keywords:
        for city in cities:
            got = fetch_page(build_url(kw, city, args.sort))
            print(f"[INFO] {kw} | jobArea={city}: {len(got)} 张卡片")
            for card in got:
                card["keyword"] = kw
                card["city_code"] = city
            cards.extend(got)
            time.sleep(random.uniform(1.5, 3.0))

    best: dict[str, dict] = {}
    for card in cards:
        jid = card.get("job_id")
        if not jid:
            continue
        old = best.get(jid)
        if old is None or len(card.get("card_text", "")) + len(card.get("tags") or []) > len(old.get("card_text", "")) + len(old.get("tags") or []):
            best[jid] = card

    try:
        apps = core.load_applications()
        applied_ids = {
            k.split(":", 1)[-1] for k, v in apps.get("applied", {}).items()
            if k.startswith("job51:") and isinstance(v, dict) and v.get("status") == "submitted"
        }
    except Exception:  # noqa: BLE001
        applied_ids = set()

    jobs = []
    for jid, job in best.items():
        # 规则用规整后的月薪文案计算（页面原文保留在 salary_text 里用于展示）
        probe_job = dict(job, salary_text=normalize_salary(job.get("salary_text", "")))
        ev = rules.evaluate(probe_job, cfg.get("rules"), card_level=True)
        job.update(ev)
        job["salary_norm"] = probe_job["salary_text"]
        job["salary_min_k"] = probe_job.get("salary_min_k")
        job["salary_max_k"] = probe_job.get("salary_max_k")
        job["salary_months"] = probe_job.get("salary_months")
        job["score"] = rules.relevance_score(probe_job, cfg.get("rules"))
        job["applied_before"] = jid in applied_ids or bool(job.get("card_applied"))
        jobs.append(job)

    jobs.sort(key=lambda j: (-j["score"], j["job_id"]))
    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "platform": "job51",
        "keywords": keywords,
        "cities": cities,
        "sort": "最新优先" if args.sort == 1 else "综合排序",
        "total": len(jobs),
        "jobs": jobs,
    }
    JOBS_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    write_markdown(jobs, cities)

    n_ok = sum(1 for j in jobs if j["verdict"] == "ok")
    n_warn = sum(1 for j in jobs if j["verdict"] == "warn")
    n_exc = sum(1 for j in jobs if j["verdict"] == "exclude")
    print(f"[OK] 共 {len(jobs)} 个岗位：可投 {n_ok}｜待定 {n_warn}｜排除 {n_exc}")
    print(f"[OK] 数据: {JOBS_FILE}")
    print(f"[OK] 清单: {CAND_FILE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
