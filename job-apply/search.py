# -*- coding: utf-8 -*-
"""猎聘岗位搜索 + 筛选。

用法:
    .venv\\Scripts\\python.exe -X utf8 search.py
    .venv\\Scripts\\python.exe -X utf8 search.py --keyword 前端开发 --pages 2

输出:
    data/jobs.json       全部岗位卡片 + 判定 + 分数
    data/candidates.md   可投(ok) / 待定(warn) / 已排除 清单
"""

from __future__ import annotations

import argparse
import json
import random
import time
import urllib.parse
from datetime import datetime

import core
import rules

CONFIG_FILE = core.ROOT / "config.json"
JOBS_FILE = core.DATA_DIR / "jobs.json"
CAND_FILE = core.DATA_DIR / "candidates.md"

CARD_JS = r"""
(() => [...document.querySelectorAll('.job-card-pc-container')].map(el => {
  let ext = {};
  try { ext = JSON.parse(decodeURIComponent(el.getAttribute('data-tlg-ext') || '%7B%7D')); } catch (e) {}
  const titled = [...el.querySelectorAll('[title]')].map(x => x.getAttribute('title'));
  const lines = el.innerText.split('\n').map(s => s.trim()).filter(Boolean);
  const infoNick = el.querySelector('[data-nick="job-detail-company-info"]');
  let location = '';
  if (infoNick && infoNick.nextElementSibling) location = (infoNick.nextElementSibling.innerText || '').trim();
  const expRe = /^(\d+-\d+年|\d+年以上|\d+年以下|\d+年|经验不限|在校\/应届|应届|1年以下|1年以内)$/;
  const eduRe = /^(统招本科|本科|大专|学历不限|硕士|博士|中专|高中|MBA)$/;
  const salaryRe = /\d+(?:\.\d+)?\s*[-~至]\s*\d+(?:\.\d+)?\s*[kK]|\d+(?:\.\d+)?\s*[kK]|面议|元\/[天时]/;
  const rest = lines.slice(1);
  return {
    source: 'liepin',
    job_id: ext.jobId || '',
    kind: ext.jobKind || '',
    title: titled[0] || lines[0] || '',
    company: titled[1] || (infoNick ? (infoNick.innerText || '').trim() : ''),
    location: location,
    salary_text: rest.find(s => salaryRe.test(s)) || '',
    exp: rest.find(s => expRe.test(s)) || '',
    edu: rest.find(s => eduRe.test(s)) || '',
    is_ad: lines.includes('广告'),
    card_text: lines.join(' | ')
  };
}))()
"""


def load_config() -> dict:
    return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))


def build_url(keyword: str, page: int = 1, city: str | None = None) -> str:
    url = "https://www.liepin.com/zhaopin/?key=" + urllib.parse.quote(keyword)
    if city:
        url += f"&city={city}&dq={city}"
    if page > 1:
        url += f"&page={page}"
    return url


def detail_url(job_id: str) -> str:
    # 猎头职位: /a/<id>.shtml（8 位 id）；企业直招: /job/<id>.shtml（10 位 id）
    if len(job_id) >= 10:
        return f"https://www.liepin.com/job/{job_id}.shtml"
    return f"https://www.liepin.com/a/{job_id}.shtml"


def fetch_page(cards_url: str) -> list[dict]:
    for attempt in (1, 2):
        try:
            c = core.Chrome("liepin", start_url=cards_url)
            try:
                c.wait_for("document.readyState === 'complete'", timeout=40)
                ok = c.wait_for("document.querySelectorAll('.job-card-pc-container').length > 0", timeout=25)
                cards = c.js(CARD_JS) or []
                if not ok or not cards:
                    import skill_health
                    skill_health.note("猎聘", "搜索页未解析到岗位卡片（可能改版/登录失效/被验证页拦截）",
                                      f"{c.title()[:40]} | {c.url()[:90]}")
                return cards
            finally:
                c.close()
        except Exception as exc:  # noqa: BLE001
            print(f"[WARN] 第 {attempt} 次抓取失败: {exc}")
            time.sleep(2)
    return []


def collect(keywords, pages, cities) -> list[dict]:
    all_cards: list[dict] = []
    for kw in keywords:
        for city in cities:
            for page in range(1, pages + 1):
                url = build_url(kw, page, city)
                cards = fetch_page(url)
                print(f"[INFO] {kw} | city={city or '全国'} | page={page}: {len(cards)} 张卡片")
                for card in cards:
                    card["keyword"] = kw
                all_cards.extend(cards)
                time.sleep(random.uniform(1.5, 3.0))
    return all_cards


def write_markdown(jobs: list[dict], applied_ids: set[str]) -> None:
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    ok = [j for j in jobs if j["verdict"] == "ok"]
    warn = [j for j in jobs if j["verdict"] == "warn"]
    exc = [j for j in jobs if j["verdict"] == "exclude"]
    ok.sort(key=lambda j: -j["score"])
    warn.sort(key=lambda j: -j["score"])

    lines = [
        f"# 猎聘岗位筛选结果（{now}）",
        "",
        f"- 共 {len(jobs)} 个岗位：✅ 可投 {len(ok)}｜⚠️ 待定 {len(warn)}｜❌ 排除 {len(exc)}",
        "- 判定规则见 `rules.py`；「待定」不一定差，只是有需要你人工确认的信号。",
        "",
        "## ✅ 可投（按相关度排序）",
        "",
    ]
    for i, j in enumerate(ok, 1):
        flag = "（已投递过）" if j["job_id"] in applied_ids else ""
        lines += [
            f"{i}. **{j['title']}**｜{j['company']}｜{j['salary_text'] or '薪资未标'}｜{j['exp']}｜{j['edu']}｜{j['location']}｜分数 {j['score']}{flag}",
            f"   - {j['url']}",
        ]
        if j["tags"]:
            lines.append("   - 标签：" + "；".join(j["tags"]))

    lines += ["", "## ⚠️ 待定（有警告信号，建议人工看一眼）", ""]
    for i, j in enumerate(warn[:60], 1):
        lines += [
            f"{i}. **{j['title']}**｜{j['company']}｜{j['salary_text']}｜{j['location']}｜分数 {j['score']}",
            f"   - 原因：" + "；".join(j["warn_reasons"] + j["tags"]),
            f"   - {j['url']}",
        ]

    lines += ["", "## ❌ 已排除（按原因统计）", ""]
    from collections import Counter

    cnt = Counter()
    for j in exc:
        for r in j["exclude_reasons"]:
            cnt[r] += 1
    for reason, n in cnt.most_common(20):
        lines.append(f"- {reason}：{n} 个")

    CAND_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keyword", action="append", default=None, help="覆盖 config 里的 keywords，可重复")
    parser.add_argument("--pages", type=int, default=None, help="每个关键词抓几页（默认用 config）")
    args = parser.parse_args()

    cfg = load_config()
    keywords = args.keyword or cfg["keywords"]
    pages = args.pages or cfg.get("pages_per_keyword", 1)
    cities = cfg.get("cities") or [None]

    cards = collect(keywords, pages, cities)

    # 去重（同一个 job_id 保留信息更完整的一条）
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
        ev = rules.evaluate(job, cfg.get("rules"))
        job.update(ev)
        job["score"] = rules.relevance_score(job, cfg.get("rules"))
        job["url"] = detail_url(jid)
        job["applied_before"] = jid in applied_ids
        jobs.append(job)

    jobs.sort(key=lambda j: (-j["score"], j["job_id"]))
    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "keywords": keywords,
        "cities": cfg.get("cities") or [],
        "total": len(jobs),
        "jobs": jobs,
    }
    JOBS_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    write_markdown(jobs, applied_ids)

    n_ok = sum(1 for j in jobs if j["verdict"] == "ok")
    n_warn = sum(1 for j in jobs if j["verdict"] == "warn")
    n_exc = sum(1 for j in jobs if j["verdict"] == "exclude")
    print(f"[OK] 共 {len(jobs)} 个岗位：可投 {n_ok}｜待定 {n_warn}｜排除 {n_exc}")
    print(f"[OK] 数据: {JOBS_FILE}")
    print(f"[OK] 清单: {CAND_FILE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
