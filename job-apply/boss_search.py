# -*- coding: utf-8 -*-
"""BOSS直聘 搜索 + 卡片级预筛。

用法:
    .venv\\Scripts\\python.exe -X utf8 boss_search.py
    .venv\\Scripts\\python.exe -X utf8 boss_search.py --pages 2

输出:
    data/jobs_boss.json      岗位卡片 + 预筛判定 + 分数
    data/candidates_boss.md  可投 / 待定 / 已排除 清单
"""

from __future__ import annotations

import argparse
import json
import random
import time
import urllib.parse
from collections import Counter
from datetime import datetime

import core
import rules

CONFIG_FILE = core.ROOT / "config.json"
JOBS_FILE = core.DATA_DIR / "jobs_boss.json"
CAND_FILE = core.DATA_DIR / "candidates_boss.md"

CARD_JS = r"""
(() => [...document.querySelectorAll('li.job-card-box')].map(el => {
  const q = s => { const x = el.querySelector(s); return x ? (x.innerText || '').trim().replace(/\s+/g, ' ') : ''; };
  const a = el.querySelector('a.job-name');
  const href = a ? (a.getAttribute('href') || '') : '';
  const m = href.match(/\/job_detail\/([^.?]+)\.html/);
  const tags = [...el.querySelectorAll('.tag-list li')].map(li => (li.innerText || '').trim());
  const area = q('.company-location').split('·').filter(Boolean).slice(0, 2).join('-');
  return {
    source: 'boss',
    job_id: m ? m[1] : '',
    title: q('a.job-name'),
    company: q('.boss-name'),
    location: area,
    exp: tags.find(t => /年|经验|应届|在校/.test(t)) || '',
    edu: tags.find(t => /本科|大专|硕士|博士|学历不限|中专|高中/.test(t)) || '',
    salary_text: '',
    card_text: tags.join(' | '),
    url: href ? ('https://www.zhipin.com' + href) : ''
  };
}))()
"""


def load_config() -> dict:
    return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))


def build_url(kw: str, city: str, page: int = 1) -> str:
    u = "https://www.zhipin.com/web/geek/jobs?query=" + urllib.parse.quote(kw) + "&city=" + city
    if page > 1:
        u += f"&page={page}"
    return u


def fetch_page(url: str) -> list[dict]:
    for attempt in (1, 2):
        try:
            c = core.Chrome("boss", start_url=url)
            try:
                c.wait_for("document.readyState === 'complete'", timeout=40)
                ok = c.wait_for("document.querySelectorAll('li.job-card-box').length > 0", timeout=25)
                cards = c.js(CARD_JS) or []
                if not ok or not cards:
                    import skill_health
                    skill_health.note("BOSS直聘", "搜索页未解析到岗位卡片（可能改版/登录失效/被验证页拦截）",
                                      f"{c.title()[:40]} | {c.url()[:90]}")
                return cards
            finally:
                c.close()
        except Exception as exc:  # noqa: BLE001
            print(f"[WARN] 第 {attempt} 次抓取失败: {exc}")
            time.sleep(2)
    return []


def write_markdown(jobs: list[dict]) -> None:
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    ok = sorted([j for j in jobs if j["verdict"] == "ok"], key=lambda j: -j["score"])
    warn = sorted([j for j in jobs if j["verdict"] == "warn"], key=lambda j: -j["score"])
    exc = [j for j in jobs if j["verdict"] == "exclude"]

    lines = [
        f"# BOSS直聘 岗位筛选结果（{now}）",
        "",
        f"- 共 {len(jobs)} 个岗位：✅ 可投 {len(ok)}｜⚠️ 待定 {len(warn)}｜❌ 排除 {len(exc)}",
        "- 卡片级预筛：列表页薪资是加密字体读不到，薪资/13薪/活跃度/外包词在详情页再复核（boss_apply.py）。",
        "",
        "## ✅ 可投（按相关度排序）",
        "",
    ]
    for i, j in enumerate(ok[:80], 1):
        lines += [
            f"{i}. **{j['title']}**｜{j['company']}｜{j['exp']}｜{j['edu']}｜{j['location']}｜分数 {j['score']}",
            f"   - {j['url']}",
        ]
    lines += ["", "## ⚠️ 待定", ""]
    for i, j in enumerate(warn[:40], 1):
        lines += [
            f"{i}. **{j['title']}**｜{j['company']}｜{j['location']}｜分数 {j['score']}",
            f"   - 原因：" + "；".join(j["warn_reasons"] + j["tags"]),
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
    parser.add_argument("--keyword", action="append", default=None)
    parser.add_argument("--pages", type=int, default=1)
    args = parser.parse_args()

    cfg = load_config()
    keywords = args.keyword or cfg["keywords"]
    cities = cfg.get("boss_cities") or []  # 城市码列表在 config.json 里配置（不入库）
    if not cities:
        print("[WARN] config.json 没有配置 boss_cities（BOSS 城市码列表），跳过 BOSS 搜索")
        return 1

    cards: list[dict] = []
    for kw in keywords:
        for city in cities:
            for page in range(1, args.pages + 1):
                got = fetch_page(build_url(kw, city, page))
                print(f"[INFO] {kw} | city={city} | page={page}: {len(got)} 张卡片")
                for card in got:
                    card["keyword"] = kw
                cards.extend(got)
                time.sleep(random.uniform(1.5, 3.0))

    best: dict[str, dict] = {}
    for card in cards:
        jid = card.get("job_id")
        if not jid:
            continue
        old = best.get(jid)
        if old is None or len(card.get("card_text", "")) > len(old.get("card_text", "")):
            best[jid] = card

    try:
        apps = core.load_applications()
        applied_ids = {
            k.split(":", 1)[-1] for k, v in apps.get("applied", {}).items()
            if isinstance(v, dict) and v.get("status") == "submitted"
        }
    except Exception:  # noqa: BLE001
        applied_ids = set()

    jobs = []
    for jid, job in best.items():
        ev = rules.evaluate(job, cfg.get("rules"), card_level=True)
        job.update(ev)
        job["score"] = rules.relevance_score(job, cfg.get("rules"))
        job["applied_before"] = jid in applied_ids
        jobs.append(job)

    jobs.sort(key=lambda j: (-j["score"], j["job_id"]))
    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "platform": "boss",
        "keywords": keywords,
        "total": len(jobs),
        "jobs": jobs,
    }
    JOBS_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    write_markdown(jobs)

    n_ok = sum(1 for j in jobs if j["verdict"] == "ok")
    n_warn = sum(1 for j in jobs if j["verdict"] == "warn")
    n_exc = sum(1 for j in jobs if j["verdict"] == "exclude")
    print(f"[OK] 共 {len(jobs)} 个岗位：可投 {n_ok}｜待定 {n_warn}｜排除 {n_exc}")
    print(f"[OK] 清单: {CAND_FILE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
