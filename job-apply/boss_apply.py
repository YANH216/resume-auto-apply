# -*- coding: utf-8 -*-
"""BOSS直聘 自动投递。

流程（每个岗位）：打开详情页 → 读薪资/JD/活跃度 → 全套规则 + 简历匹配复核
→ 点「立即沟通」（BOSS 会自动发一句打招呼语）→ 在对话窗发「AI 投递」说明
→ 重新打开详情页，按钮变成「继续沟通」即成功。
（BOSS 的「发简历」按钮要等对方回复后才可用，所以这里投递 = 立即沟通 + AI 说明。）

用法:
    .venv\\Scripts\\python.exe -X utf8 boss_apply.py                       # 演练（默认，不点立即沟通）
    .venv\\Scripts\\python.exe -X utf8 boss_apply.py --limit 3 --submit    # 真实投递 3 个
"""

from __future__ import annotations

import argparse
import json
import random
import re
import time
from datetime import datetime

import core
import job_cache
import rules
import waits

JOBS_FILE = core.DATA_DIR / "jobs_boss.json"
CONFIG_FILE = core.ROOT / "config.json"

DETAIL_JS = r"""
(() => {
  const text = document.body.innerText;
  const m = text.match(/(\d+(?:\.\d+)?\s*-\s*\d+(?:\.\d+)?\s*K(?:\s*·\s*\d+\s*薪)?)/);
  const salary = m ? m[1].replace(/\s+/g, '') : '';
  const stop = ['竞争力分析', 'BOSS 安全提示', '看过该职位的人还看了', '精选职位', '认证资质', '公司基本信息', '工作地址', '相似职位'];
  const i = text.indexOf('职位描述');
  let end = text.length;
  for (const w of stop) {
    const k = text.indexOf(w, i + 4);
    if (i >= 0 && k > i + 4 && k < end) end = k;
  }
  const jd = i >= 0 ? text.slice(i + 4, end).trim() : '';
  let comp = '';
  for (const startMark of ['公司基本信息', '公司介绍']) {
    const j = text.indexOf(startMark);
    if (j >= 0) {
      let cEnd = Math.min(text.length, j + 900);
      for (const w of ['竞争力分析', 'BOSS 安全提示', '看过该职位的人还看了', '工作地址']) {
        const k = text.indexOf(w, j + 4);
        if (k > j + 4 && k < cEnd) cEnd = k;
      }
      comp = text.slice(j + 4, cEnd).trim();
      break;
    }
  }
  const upd = text.match(/页面更新时间[：:]\s*(\d{4}-\d{2}-\d{2})/);
  // 活跃度：优先取 .boss-active-time（如「刚刚活跃」「3日内活跃」「2周内活跃」），
  // 猎头岗该节点为空；招聘者在线的写作「在线」，只在 .job-boss-info 里找，避免误匹配正文里的“在线”。
  const bossInfo = (document.querySelector('.job-boss-info')?.innerText || '').replace(/\s+/g, ' ');
  const actSel = (document.querySelector('.boss-active-time')?.innerText || '').trim();
  const actHit = (actSel || bossInfo).match(/(刚刚活跃|今日活跃|昨日活跃|半年前活跃|本周活跃|本月活跃|\d+\s*(?:分钟|小时|天|日|周|月|年)\s*(?:前|内)?活跃)/);
  let active = actHit ? actHit[0].replace(/\s+/g, '') : '';
  if (!active && actSel) active = actSel;  // 出现没覆盖到的新文案时原样保留，交给人工/后续规则
  if (!active && /(?:^|\s)在线(?:\s|$)/.test(bossInfo)) active = '在线';
  const btn = document.querySelector('a.btn-startchat, .btn-startchat');
  return {
    url: location.href,
    salary_text: salary,
    jd_text: jd,
    company_text: comp,
    boss_info: bossInfo.slice(0, 150),  // 如「张女士 | 科锐国际 | · | 猎头顾问」→ 外包/人力资源公司识别用
    posted_text: upd ? upd[1] : '',
    active_text: active,
    apply_btn: btn ? (btn.innerText || '').trim() : '',
    is_headhunter_detail: text.includes('猎头顾问'),
    head: text.slice(0, 500).replace(/\n+/g, ' | ')
  };
})()
"""


def load_config() -> dict:
    return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))


def normalize_active(text: str) -> str:
    """把 BOSS 的活跃度文案转成 rules.parse_days 能识别的写法（rules.py 是共享文件，不改它）。

    「刚刚活跃 / 今日活跃 / 在线」→ 0 天；「昨日活跃」→ 1 天；
    「3日内活跃」→「3天前活跃」；「2周内活跃」→「2周前活跃」；「2月内活跃」→「2月前活跃」；
    「本周活跃」→ 7 天；「本月活跃」→ 30 天；「半年前活跃」→「半年前」；「N小时前活跃」→ 0 天。
    """
    t = (text or "").strip().replace(" ", "")
    if not t:
        return ""
    if t in ("刚刚活跃", "今日活跃", "今天活跃", "刚刚", "今日", "今天", "在线"):
        return "刚刚活跃"
    if t in ("昨日活跃", "昨天活跃"):
        return "1天前活跃"
    if t.startswith("本周"):
        return "7天前活跃"
    if t.startswith("本月"):
        return "30天前活跃"
    if t.startswith("半年前"):
        return "半年前"
    m = re.match(r"(\d+)(分钟|小时|天|日|周|月|年)(?:前|内)?活跃", t)
    if m:
        n, unit = m.group(1), m.group(2)
        if unit in ("分钟", "小时"):
            return "0小时前"
        return f"{n}{'天' if unit == '日' else unit}前活跃"
    return t


def send_ai_note(c, text: str) -> bool:
    """在 BOSS 对话窗/聊天页里输入并发送一条文字消息（优先 Enter 发送，不行再点发送按钮）。"""
    if not text:
        return False
    try:
        focused = c.js(
            """(() => {
                 const el = document.querySelector('textarea.input-area, .chat-input, [contenteditable=true]');
                 if (!el) return false;
                 const r = el.getBoundingClientRect();
                 if (r.width === 0 || r.height === 0) return false;
                 el.focus();
                 try { if (el.select) el.select(); } catch (e) {}
                 if (el.isContentEditable) {
                   const range = document.createRange();
                   range.selectNodeContents(el);
                   const sel = window.getSelection();
                   sel.removeAllRanges();
                   sel.addRange(range);
                 }
                 return true;
               })()"""
        )
        if not focused:
            return False
        c.cmd("Input.insertText", {"text": text})
        waits.sleep(0.8)
        # 方式 1：回车发送（BOSS 输入框支持按 Enter 发送）
        c.cmd("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13, "text": "\r"})
        c.cmd("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13})
        waits.sleep(1.5)
        if text[:12] in c.body_text():
            return True
        # 方式 2：点「发送」按钮（先滚进视口，窗口窄时按钮可能在视口外）
        pos = c.js(
            """(() => {
                 const els = [...document.querySelectorAll('button, div, span')];
                 for (const el of els) {
                   if ((el.innerText || '').trim() !== '发送') continue;
                   if (/disabled|disable/.test(String(el.className))) continue;
                   const r = el.getBoundingClientRect();
                   if (r.width === 0 || r.height === 0) continue;
                   el.scrollIntoView({block: 'center', inline: 'center'});
                   const r2 = el.getBoundingClientRect();
                   return {x: r2.x + r2.width / 2, y: r2.y + r2.height / 2};
                 }
                 return null;
               })()"""
        )
        if not pos:
            return False
        c.mouse_click(pos["x"], pos["y"])
        waits.sleep(1.5)
        return text[:12] in c.body_text()
    except Exception:  # noqa: BLE001
        return False


def process_job(c, job: dict, cfg: dict, submit: bool) -> dict:
    jid = job["job_id"]
    res: dict = {
        "job_id": jid, "title": job.get("title"), "company": job.get("company"),
        "location": job.get("location"), "url": job.get("url"), "score": job.get("score"),
    }

    c.goto(job["url"], wait=1.2)
    # 等新详情页真正渲染出来（URL 已是本岗位 + 出现「页面更新时间」），避免读到上一个岗位的残留 DOM
    ready = c.wait_for(
        "location.href.includes(" + json.dumps(jid) + ")"
        " && document.body && document.body.innerText.includes('页面更新时间')"
        " && document.body.innerText.length > 300",
        timeout=20,
    )
    detail = c.js(DETAIL_JS) or {}
    raw_active = detail.get("active_text", "")
    active_norm = normalize_active(raw_active)
    res["detail_head"] = detail.get("head", "")
    res["apply_btn"] = detail.get("apply_btn", "")
    res["posted_text"] = detail.get("posted_text", "")
    res["active_text"] = raw_active
    res["detail_url"] = detail.get("url", "")
    res["posted_days"] = rules.parse_days(detail.get("posted_text", ""))
    res["active_days"] = rules.parse_days(active_norm)
    if not ready:
        res["page_ready"] = False

    merged = dict(job)
    merged.update({
        "salary_text": detail.get("salary_text") or job.get("salary_text") or "",
        "jd_text": detail.get("jd_text", ""),
        "company_text": detail.get("company_text", ""),
        "recruiter_text": detail.get("boss_info", ""),
        "posted_text": detail.get("posted_text", ""),
        "active_text": active_norm,
        "is_headhunter_detail": detail.get("is_headhunter_detail", False),
    })
    res["salary_text"] = merged["salary_text"]

    ev = rules.evaluate(merged, cfg.get("rules"))
    fit = rules.resume_fit(merged, cfg.get("resume_fit"))
    res["detail_verdict"] = ev["verdict"]
    res["fit"] = fit["fit"]
    res["fit_positive"] = fit["positive"]
    res["detail_reasons"] = (
        ev["exclude_reasons"] + ev["warn_reasons"] + (fit["reasons"] if fit["fit"] != "ok" else [])
    )
    res["tags"] = ev["tags"] + ([f"简历命中:{'/'.join(fit['positive'][:4])}"] if fit["positive"] else [])
    if ev["verdict"] == "exclude":
        res["status"] = "skipped_by_detail_rules"
        return res
    if fit["fit"] == "exclude":
        res["status"] = "skipped_by_resume_fit"
        return res

    btn_text = (detail.get("apply_btn") or "").strip()
    if "继续沟通" in btn_text:
        res["status"] = "contacted_before"
        return res
    if not submit:
        res["status"] = "dry_run_ready"
        return res

    # 点「立即沟通」（真实鼠标）
    pos = c.js(
        """(() => {
             const el = document.querySelector('a.btn-startchat, .btn-startchat');
             if (!el) return null;
             const t = (el.innerText || '').trim();
             if (t.includes('继续沟通')) return null;
             const r = el.getBoundingClientRect();
             return {x: r.x + r.width / 2, y: r.y + r.height / 2};
           })()"""
    )
    if not pos:
        res["status"] = "error_no_startchat_button"
        return res
    c.mouse_click(pos["x"], pos["y"])

    if not c.wait_for(
        "(() => { const ta = document.querySelector('textarea.input-area'); if (!ta) return false; const r = ta.getBoundingClientRect(); return r.width > 0 && r.height > 0; })()",
        timeout=12,
    ):
        # 点完没出现输入框：可能直接跳了聊天页或被风控
        res["status"] = "error_chat_dialog_not_open"
        res["after_click_url"] = c.url()[:120]
        c.screenshot(core.SCREEN_DIR / f"boss_{jid}_error_chat.png")
        return res
    waits.sleep(random.uniform(1.0, 1.8))

    note_tpl = (cfg.get("apply") or {}).get("ai_note", "")
    note_ok = False
    if note_tpl:
        msg = note_tpl.replace("{title}", (job.get("title") or "").strip()).replace(
            "{company}", (job.get("company") or "").strip()
        )
        note_ok = send_ai_note(c, msg)
    res["note_sent"] = note_ok
    c.screenshot(core.SCREEN_DIR / f"boss_{jid}_submitted.png")

    # 重新打开详情页，按钮变「继续沟通」即成功
    waits.sleep(1.5)
    c.goto(job["url"], wait=1.5)
    c.wait_for(
        "(document.querySelector('a.btn-startchat, .btn-startchat')?.innerText || '').includes('继续沟通')",
        timeout=12,
    )
    after_btn = c.js("(document.querySelector('a.btn-startchat, .btn-startchat')?.innerText || '').trim()")
    res["after_btn"] = after_btn
    res["status"] = "submitted" if "继续沟通" in (after_btn or "") else "submitted_unverified"
    return res


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--submit", action="store_true")
    parser.add_argument("--warn", action="store_true")
    parser.add_argument("--job", action="append", default=None)
    parser.add_argument("--ignore-daily-cap", action="store_true", help="忽略每日投递上限")
    args = parser.parse_args()

    cfg = load_config()
    apply_cfg = cfg.get("apply", {})
    daily_limit = int(apply_cfg.get("daily_limit", 15))
    requested = args.limit if args.limit is not None else daily_limit
    if args.ignore_daily_cap or not args.submit:
        limit = requested
    else:
        limit, used_today, remain = core.effective_limit("boss", requested, daily_limit)
        print(f"[INFO] 每日上限 {daily_limit}：今日已投 {used_today} 个，今日剩余 {remain} 个；本次最多 {limit} 个")
        if limit <= 0:
            print("[STOP] BOSS直聘今日投递已达每日上限，跳过本次（--ignore-daily-cap 可忽略）")
            return 0
    cache_days = int((cfg.get("rules") or {}).get("rejected_cache_days", 7))

    if not JOBS_FILE.exists():
        print("没有 data/jobs_boss.json，请先运行 boss_search.py")
        return 1
    payload = json.loads(JOBS_FILE.read_text(encoding="utf-8"))
    jobs = payload.get("jobs", [])

    apps = core.load_applications()
    apps.setdefault("applied", {})
    apps.setdefault("log", [])

    allowed_verdicts = {"ok", "warn"} if args.warn else {"ok"}
    already = {
        k.split(":", 1)[-1] for k, v in apps["applied"].items()
        if k.startswith("boss:") and isinstance(v, dict) and v.get("status") == "submitted"
    }
    cands = [
        j for j in jobs
        if j.get("verdict") in allowed_verdicts and j.get("job_id") not in already
    ]
    if args.job:
        want = set(args.job)
        cands = [j for j in jobs if j.get("job_id") in want]
    cands.sort(key=lambda j: -(j.get("score") or 0))
    if not cands:
        print("没有可处理的候选岗位。")
        return 0

    print(f"[INFO] 本次目标 {limit} 个岗位；模式：{'真实投递' if args.submit else '演练（不发送）'}")
    c = core.Chrome("boss")
    try:
        submitted: list[str] = []
        processed = 0
        attempted = 0
        cooldown = False
        for job in cands:
            if processed >= limit or attempted >= limit * 5:
                break
            if not args.job:
                cached = job_cache.is_rejected("boss", job, cache_days)
                if cached:
                    print(f"[跳过缓存] {job['job_id']} | {job.get('title')} | {job.get('company')} -> skipped_cached_rejection | {cached[:120]}")
                    continue
            if cooldown:
                delay = waits.apply_delay()
                print(f"[INFO] 等待 {delay:.0f} 秒…")
                waits.sleep_raw(delay)
                cooldown = False
            attempted += 1
            try:
                res = process_job(c, job, cfg, submit=args.submit)
            except Exception as exc:  # noqa: BLE001
                res = {"job_id": job["job_id"], "title": job.get("title"), "url": job.get("url"),
                       "status": "error_exception", "error": str(exc)[:200]}

            res["ts"] = datetime.now().isoformat(timespec="seconds")
            res["mode"] = "submit" if args.submit else "dry_run"
            if str(res.get("status", "")).startswith(("error_", "blocked")):
                import skill_health
                skill_health.note("BOSS直聘", f"投递流程异常（{res.get('status')}）", res.get("error") or res.get("detail_head") or "")
            apps["log"].append(core.slim_log_entry(res))
            skipped = res["status"] in ("skipped_by_detail_rules", "skipped_by_resume_fit", "contacted_before")
            tag = f"跳过 #{attempted}" if skipped else f"{processed + 1}/{limit}"
            print(f"[{tag}] {job['job_id']} | {job.get('title')} | {job.get('company')} -> {res['status']}"
                  + (f" | {'；'.join(res.get('detail_reasons', []))}" if res.get("detail_reasons") else ""))

            if skipped:
                if not args.job and res["status"] in ("skipped_by_detail_rules", "skipped_by_resume_fit"):
                    job_cache.mark_rejected("boss", job, res.get("detail_reasons") or res["status"], cache_days)
                core.save_applications(apps)
                continue
            processed += 1
            cooldown = True

            if res["status"] in ("submitted", "submitted_unverified"):
                submitted.append(job["job_id"])
                apps["applied"][f"boss:{job['job_id']}"] = {
                    "job_id": job["job_id"], "title": job.get("title"), "company": job.get("company"),
                    "location": job.get("location"), "salary": res.get("salary_text"),
                    "url": job.get("url"), "status": "submitted", "submitted_at": res["ts"],
                    "verified": res["status"] == "submitted",
                    "note_sent": res.get("note_sent", False),
                }
            core.save_applications(apps)

        if submitted:
            print(f"[OK] 已处理 {len(submitted)} 个，其中按钮已变为「继续沟通」: "
                  f"{sum(1 for j in submitted if apps['applied'].get(f'boss:{j}', {}).get('verified'))}")
        return 0
    finally:
        c.close()


if __name__ == "__main__":
    raise SystemExit(main())
