# -*- coding: utf-8 -*-
"""同步「我的投递」状态 → data/self_eval/outcomes.json，供 self_eval.py 校准概率权重。

数据源：
- 猎聘   https://c.liepin.com/job/record/apply （状态：已投递/已查看/面试邀约/不合适）
- 智联   https://i.zhaopin.com/schedule       （状态：成功投递/被查看/有意向/邀面试/不合适；按标题+公司匹配）
- 前程无忧 https://i.51job.com/userset/my_apply.php（按 job_id 对应；状态若能识别则记录）
- BOSS直聘 https://www.zhipin.com/web/geek/chat （聊天制：按公司名匹配会话；[已读]=被查看、[送达]=已投递/已沟通；
  对方回复后最后一条非我方消息，若含“面试”→interview、含“不合适”→rejected）

状态归一化：interview（面试邀约）/ viewed（被查看/感兴趣）/ rejected（不合适）/ submitted（已投递）
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime

import core

EVAL_DIR = core.DATA_DIR / "self_eval"
OUTCOMES_FILE = EVAL_DIR / "outcomes.json"
JOB51_APPLY_URL = "https://i.51job.com/userset/my_apply.php?lang=c&type=sh&tagType=all&page={page}"


def classify(raw: str) -> str:
    s = (raw or "").strip()
    if any(k in s for k in ("面试邀约", "邀面试", "面试邀请", "邀请面试")):
        return "interview"
    if any(k in s for k in ("不合适", "淘汰", "拒绝", "不合适")):
        return "rejected"
    if any(k in s for k in ("查看", "查阅", "感兴趣", "有意向", "看过")):
        return "viewed"
    return "submitted"


def _norm(s: str) -> str:
    return re.sub(r"[\s（）()【】\[\]·\-/]", "", s or "").lower()


def _applied() -> dict:
    apps = json.loads(core.APPLICATIONS_FILE.read_text(encoding="utf-8"))
    return apps.get("applied", {}) or {}


def fetch_liepin() -> dict:
    """返回 {job_id: {state, raw, date}}。"""
    res: dict = {}
    c = core.Chrome("liepin", start_url="https://c.liepin.com/job/record/apply")
    try:
        c.wait_for("document.readyState === 'complete'", timeout=40)
        c.wait_for("document.body && document.body.innerText.length > 300", timeout=20)
        time.sleep(2.5)
        lines = [ln.strip() for ln in c.body_text().split("\n") if ln.strip()]
        known = ("已投递", "已查看", "面试邀约", "不合适", "感兴趣", "已邀约", "已淘汰")
        pairs: list[tuple[str, str]] = []
        for i, ln in enumerate(lines):
            if re.match(r"^\d{4}-\d{2}-\d{2} \d{1,2}:\d{2}$", ln) and i > 0 and lines[i - 1] in known:
                pairs.append((lines[i - 1], ln))
        ids = c.js(
            r"""(() => { const out = []; for (const a of document.querySelectorAll('a[href]')) { const m = a.href.match(/liepin\.com\/(?:job|a)\/(\d+)\.shtml/); if (m && !out.includes(m[1])) out.push(m[1]); } return out; })()"""
        ) or []
        if len(ids) == len(pairs) or (ids and pairs and len(ids) >= len(pairs)):
            for i, jid in enumerate(ids):
                if i < len(pairs):
                    st, dt = pairs[i]
                    res[str(jid)] = {"state": classify(st), "raw": st, "date": dt}
                else:
                    break
        elif ids and pairs:
            # 数量对不上时不乱配，靠标题匹配（本函数不做，留给上层）
            pass
    finally:
        c.close()
    return res


def fetch_zhaopin(recs: list[dict]) -> dict:
    """recs: applications.json 里 zhaopin 的 applied 记录。按标题/公司匹配。返回 {job_id: {...}}。"""
    res: dict = {}
    if not recs:
        return res
    c = core.Chrome("zhaopin", start_url="https://i.zhaopin.com/schedule")
    try:
        c.wait_for("document.readyState === 'complete'", timeout=40)
        time.sleep(3.5)
        lines = [ln.strip() for ln in c.body_text().split("\n") if ln.strip()]
        statuses = ("成功投递", "被查看", "有意向", "邀面试", "不合适", "已查看", "面试")
        for i, ln in enumerate(lines):
            if not re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}", ln) or i == 0:
                continue
            st = lines[i - 1]
            if st not in statuses:
                continue
            window = _norm(" ".join(lines[max(0, i - 16):i]))
            for rec in recs:
                t = _norm(rec.get("title") or "")
                comp = _norm(rec.get("company") or "")
                if (t and len(t) >= 4 and t[:12] in window) or (comp and len(comp) >= 4 and comp in window):
                    res[str(rec["job_id"])] = {"state": classify(st), "raw": st, "date": ln}
                    break
    finally:
        c.close()
    return res


def fetch_job51() -> dict:
    res: dict = {}
    seen: set = set()
    for page in (1, 2, 3):
        c = core.Chrome("job51", start_url=JOB51_APPLY_URL.format(page=page))
        try:
            c.wait_for("document.readyState === 'complete'", timeout=40)
            time.sleep(3.0)
            items = c.js(
                r"""
                (() => [...document.querySelectorAll('a[href]')].map(a => {
                  const m = (a.getAttribute('href') || '').match(/\/all\/(\d+)\.html/);
                  if (!m) return null;
                  let box = a; for (let i = 0; i < 6 && box.parentElement; i++) { box = box.parentElement; if ((box.innerText || '').length > 40) break; }
                  return {id: m[1], text: (box.innerText || '').replace(/\s+/g, ' ').slice(0, 200)};
                }).filter(Boolean))()
                """
            ) or []
            new = 0
            for it in items:
                jid = it["id"]
                if jid in seen:
                    continue
                seen.add(jid)
                new += 1
                txt = it["text"]
                st = "已投递"
                for kw, state in (("邀面试", "interview"), ("面试邀请", "interview"), ("感兴趣", "viewed"),
                                  ("已查阅", "viewed"), ("已查看", "viewed"), ("不合适", "rejected")):
                    if kw in txt:
                        st = state
                        break
                res[str(jid)] = {"state": st, "raw": st, "date": ""}
            if new == 0:
                break
        finally:
            c.close()
    return res


def fetch_boss(recs: list[dict]) -> dict:
    """BOSS 聊天制：从消息页会话列表推导状态。返回 {job_id: {state, raw, date}}。"""
    res: dict = {}
    if not recs:
        return res
    c = core.Chrome("boss", start_url="https://www.zhipin.com/web/geek/chat")
    try:
        c.wait_for("document.readyState === 'complete'", timeout=40)
        c.wait_for("document.body && document.body.innerText.length > 300", timeout=20)
        time.sleep(2.5)
        items = c.js(
            r"""
            (() => [...document.querySelectorAll('li')]
              .map(li => (li.innerText || '').replace(/\s+/g, ' ').trim())
              .filter(t => t.length > 8 && t.length < 400 && (/\[(已读|送达)\]/.test(t) || /\d{1,2}:\d{2}/.test(t))))()
            """
        ) or []
        for rec in recs:
            comp = _norm(rec.get("company") or "")
            title = _norm(rec.get("title") or "")
            for t in items:
                nt = _norm(t)
                if not ((comp and len(comp) >= 3 and comp in nt) or (title and len(title) >= 4 and title[:10] in nt)):
                    continue
                raw, state = "已沟通", "submitted"
                if "[已读]" in t:
                    raw, state = "对方已读", "viewed"
                elif "[送达]" in t:
                    raw, state = "已送达", "submitted"
                else:
                    # 会话最后一条不是我方固定话术（含“AI 投递”/“感兴趣”），说明对方回复了
                    if "AI 投递" not in t and "我对这份工作" not in t:
                        raw, state = "对方回复", "viewed"
                if "面试" in t and "面试邀约" not in (rec.get("title") or ""):
                    raw, state = "提及面试", "interview"
                if "不合适" in t or "不太合适" in t:
                    raw, state = "不合适", "rejected"
                res[str(rec["job_id"])] = {"state": state, "raw": raw, "date": ""}
                break
    finally:
        c.close()
    return res


def main() -> int:
    EVAL_DIR.mkdir(parents=True, exist_ok=True)
    applied = _applied()
    by_platform: dict[str, list[dict]] = {}
    for key, rec in applied.items():
        if isinstance(rec, dict) and rec.get("status") == "submitted":
            pf = key.split(":", 1)[0]
            r = dict(rec)
            r["job_id"] = rec.get("job_id") or key.split(":", 1)[-1]
            by_platform.setdefault(pf, []).append(r)

    items: dict = {}
    try:
        lp = fetch_liepin()
        for rec in by_platform.get("liepin", []):
            jid = str(rec["job_id"])
            if jid in lp:
                items[f"liepin:{jid}"] = lp[jid]
        print(f"[outcomes] 猎聘: 页面上 {len(lp)} 条带状态, 匹配到我们的投递 {sum(1 for k in items if k.startswith('liepin:'))} 个")
    except Exception as exc:  # noqa: BLE001
        print("[WARN] 猎聘状态同步失败:", str(exc)[:120])

    try:
        zp = fetch_zhaopin(by_platform.get("zhaopin", []))
        for rec in by_platform.get("zhaopin", []):
            jid = str(rec["job_id"])
            if jid in zp:
                items[f"zhaopin:{jid}"] = zp[jid]
        print(f"[outcomes] 智联: 匹配到我们的投递 {sum(1 for k in items if k.startswith('zhaopin:'))} 个")
    except Exception as exc:  # noqa: BLE001
        print("[WARN] 智联状态同步失败:", str(exc)[:120])

    try:
        j51 = fetch_job51()
        for rec in by_platform.get("job51", []):
            jid = str(rec["job_id"])
            if jid in j51:
                items[f"job51:{jid}"] = j51[jid]
        print(f"[outcomes] 前程无忧: 页面上 {len(j51)} 条, 匹配到我们的投递 {sum(1 for k in items if k.startswith('job51:'))} 个")
    except Exception as exc:  # noqa: BLE001
        print("[WARN] 前程无忧状态同步失败:", str(exc)[:120])

    try:
        bp = fetch_boss(by_platform.get("boss", []))
        for rec in by_platform.get("boss", []):
            jid = str(rec["job_id"])
            if jid in bp:
                items[f"boss:{jid}"] = bp[jid]
        print(f"[outcomes] BOSS直聘: 匹配到我们的投递 {sum(1 for k in items if k.startswith('boss:'))} 个")
    except Exception as exc:  # noqa: BLE001
        print("[WARN] BOSS直聘状态同步失败:", str(exc)[:120])

    old = {}
    try:
        if OUTCOMES_FILE.exists():
            old = json.loads(OUTCOMES_FILE.read_text(encoding="utf-8")).get("items", {})
    except Exception:  # noqa: BLE001
        old = {}
    merged = dict(old)
    now = datetime.now().isoformat(timespec="seconds")
    for k, v in items.items():
        merged[k] = {**v, "updated_at": now}
    OUTCOMES_FILE.write_text(json.dumps({"updated_at": now, "items": merged}, ensure_ascii=False, indent=2), encoding="utf-8")

    from collections import Counter
    cnt = Counter(v.get("state") for v in merged.values())
    print(f"[outcomes] 共 {len(merged)} 个投递状态: " + ", ".join(f"{k}={v}" for k, v in cnt.items()))
    print(f"[outcomes] 已写入 {OUTCOMES_FILE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
