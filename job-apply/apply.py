# -*- coding: utf-8 -*-
"""猎聘自动投递。

流程（每个岗位）：打开详情页 → 详情级规则复核 → 点「聊一聊」→ 点「发简历」
→ 在「选择附件简历」弹窗点「立即投递」→ 记录结果 → 最后到「我的投递」页核对。

用法:
    .venv\\Scripts\\python.exe -X utf8 apply.py                 # 演练（默认）：走到最后一步，不点「立即投递」
    .venv\\Scripts\\python.exe -X utf8 apply.py --limit 2 --submit   # 真正投递 2 个
    .venv\\Scripts\\python.exe -X utf8 apply.py --job 82971169      # 只处理指定岗位（演练）
"""

from __future__ import annotations

import argparse
import json
import random
import time
from datetime import datetime

import core
import job_cache
import rules
import waits

JOBS_FILE = core.DATA_DIR / "jobs.json"
CONFIG_FILE = core.ROOT / "config.json"
RECORD_URL = "https://c.liepin.com/job/record/apply"

DETAIL_JS = r"""
(() => {
  const text = document.body.innerText;
  const i = text.indexOf('职位介绍');
  const stopMarkers = ['猎聘温馨提示', '其他信息', '公司简介', '企业介绍', '公司介绍', '相似职位', '猜你喜欢', '相关推荐'];
  let jdEnd = text.length;
  for (const m of stopMarkers) {
    const k = text.indexOf(m, i + 4);
    if (i >= 0 && k > i + 4 && k < jdEnd) jdEnd = k;
  }
  const jd = i >= 0 ? text.slice(i + 4, jdEnd).trim() : '';
  // 「其他信息」段（语言要求 / 行业要求等）：外包/行业信号识别用
  let extra = '';
  const oi = text.indexOf('其他信息');
  if (oi >= 0) {
    let oe = Math.min(text.length, oi + 600);
    for (const m of ['猎聘温馨提示', '猜你喜欢', '相关推荐', '相似职位']) {
      const k = text.indexOf(m, oi + 4);
      if (k > oi + 4 && k < oe) oe = k;
    }
    extra = text.slice(oi + 4, oe).replace(/\n+/g, ' ').trim();
  }
  let cStart = -1;
  for (const m of ['公司简介', '企业介绍', '公司介绍']) {
    const k = text.indexOf(m, i >= 0 ? i : 0);
    if (k >= 0 && (cStart < 0 || k < cStart)) cStart = k;
  }
  let comp = '';
  if (cStart >= 0) {
    let cEnd = Math.min(text.length, cStart + 1000);
    for (const m of ['猎聘温馨提示', '猜你喜欢', '相关推荐', '举报']) {
      const k = text.indexOf(m, cStart + 4);
      if (k > cStart + 4 && k < cEnd) cEnd = k;
    }
    comp = text.slice(cStart + 4, cEnd).trim();
  }
  const head = i >= 0 ? text.slice(0, i) : text.slice(0, 1500);
  const posted = (head.match(/(\d+\s*(?:天|个月|年)前更新|\d+月\d+日更新|今天更新|刚刚更新|昨日更新|今天发布|昨日发布)/) || [''])[0];
  const active = (head.match(/(\d+\s*小时前在线|\d+\s*天前在线|一两周前在线|\d+\s*周前在线|一周前在线|两周前在线|一个月前在线|\d+\s*个月前在线|半年前在线|刚刚活跃|今日活跃)/) || [''])[0];
  // 招聘顾问/发布者所在公司（如「猎头顾问 · 北京科锐国际人力资源股份有限公司」）→ 外包/人力资源公司识别用
  const recLine = (head.split('\n').find(l => l.includes('·') && /公司|集团|中心|事务所|工作室/.test(l)) || '').trim();
  const btn = document.querySelector('a.btn-main, .btn-main');
  return {
    url: location.href,
    jd_text: jd,
    company_text: comp,
    extra_info: extra.slice(0, 250),
    recruiter: recLine.slice(0, 120),
    posted_text: posted,
    active_text: active,
    is_headhunter_detail: text.includes('猎头顾问'),
    apply_btn: btn ? (btn.innerText || '').trim() : '',
    head: head.replace(/\n+/g, ' | ').slice(0, 400)
  };
})()
"""

JS_APPLY_BTN_CHECK = "[...document.querySelectorAll('button')].some(b => (b.innerText||'').trim() === '立即投递')"


def load_config() -> dict:
    return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))


def send_ai_note(c, text: str) -> bool:
    """在已打开的对话窗里发送一条文字消息（如“AI 投递”说明）。

    用 CDP Input.insertText 模拟真实输入（React 输入框能识别）；先全选，覆盖掉可能残留的草稿。
    注意：
    - 2×2 平铺后窗口视口变矮（高约 480px），猎聘对话窗底部（发送按钮）可能落到视口外 → 按钮不在视口内时改用 JS click / 回车；
    - 校验看消息列表 `.im-ui-message-item` 里是否真的出现了这条消息（不能看整页 innerText：
      输入框里没发出去的文字也会算进 body.innerText，之前导致 note_sent 假阳性）。
    """
    if not text:
        return False
    prefix = text[:12]

    def _msg_sent() -> bool:
        try:
            return bool(c.js(
                "(() => [...document.querySelectorAll('.im-ui-message-item')].some(m => (m.innerText || '').includes(__P__)))()"
                .replace("__P__", json.dumps(prefix, ensure_ascii=False))
            ))
        except Exception:  # noqa: BLE001
            return False

    def _focus_insert() -> bool:
        focused = c.js(
            """(() => {
                 const ta = document.querySelector('textarea.im-ui-textarea, .ant-im-modal textarea');
                 if (!ta) return false;
                 ta.focus();
                 ta.select();
                 return true;
               })()"""
        )
        if not focused:
            return False
        c.cmd("Input.insertText", {"text": text})
        waits.sleep(0.8)
        return True

    def _click_send() -> bool:
        st = c.js(
            """(() => {
                 const btn = [...document.querySelectorAll('button')].find(b => (b.innerText || '').trim() === '发送');
                 if (!btn) return null;
                 if (btn.disabled || /disabled/.test(String(btn.className || ''))) return null;
                 const r = btn.getBoundingClientRect();
                 if (r.width === 0 || r.height === 0) return null;
                 const inView = r.top >= 0 && r.left >= 0 && r.bottom <= window.innerHeight && r.right <= window.innerWidth;
                 return {inView, x: r.x + r.width / 2, y: r.y + r.height / 2};
               })()"""
        )
        if not st:
            return False
        if st.get("inView"):
            c.mouse_click(st["x"], st["y"])
        else:
            # 视口外（平铺窗口较矮）：真实鼠标点不到，直接触发按钮 click
            c.js("(() => { const btn = [...document.querySelectorAll('button')].find(b => (b.innerText || '').trim() === '发送'); if (btn) btn.click(); return !!btn; })()")
        return True

    def _press_enter() -> None:
        c.cmd("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13, "text": "\r"})
        c.cmd("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13})

    try:
        for _attempt in range(2):
            if not _focus_insert():
                return False
            _click_send()
            waits.sleep(1.2)
            for _ in range(8):
                if _msg_sent():
                    return True
                waits.sleep(0.5)
            # 备用：回车发送
            _focus_insert()
            _press_enter()
            waits.sleep(1.2)
            for _ in range(6):
                if _msg_sent():
                    return True
                waits.sleep(0.5)
        # 没发出去：清掉输入框残留，避免留下草稿
        try:
            c.js("""(() => { const ta = document.querySelector('textarea.im-ui-textarea, .ant-im-modal textarea'); if (ta) { ta.focus(); ta.select(); } return true; })()""")
            c.cmd("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8, "nativeVirtualKeyCode": 8})
            c.cmd("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8, "nativeVirtualKeyCode": 8})
        except Exception:  # noqa: BLE001
            pass
        return False
    except Exception:  # noqa: BLE001
        return False


def fetch_record_ids(c) -> set[str]:
    """读「我的投递」页，返回已投递过的 job_id 集合。"""
    c.goto(RECORD_URL, wait=3.0)
    c.wait_for("document.body && document.body.innerText.length > 200", timeout=15)
    ids = c.js(
        r"""
        (() => [...document.querySelectorAll('a[href]')].map(a => {
          const m = a.href.match(/\/(?:job|a)\/(\d+)\.shtml/);
          return m ? m[1] : null;
        }).filter(Boolean))()
        """
    ) or []
    return set(ids)


def process_job(c, job: dict, cfg: dict, submit: bool, resume_contacted: bool = False) -> dict:
    jid = job["job_id"]
    res: dict = {
        "job_id": jid,
        "title": job.get("title"),
        "company": job.get("company"),
        "salary": job.get("salary_text"),
        "location": job.get("location"),
        "url": job.get("url"),
        "score": job.get("score"),
    }

    # 1) 打开详情页
    c.goto(job["url"], wait=3.0)
    c.wait_for("document.body && document.body.innerText.length > 300", timeout=15)
    detail = c.js(DETAIL_JS) or {}
    res["detail_head"] = detail.get("head", "")
    res["recruiter"] = detail.get("recruiter", "")
    res["extra_info"] = detail.get("extra_info", "")
    res["apply_btn"] = detail.get("apply_btn", "")
    res["posted_text"] = detail.get("posted_text", "")
    res["active_text"] = detail.get("active_text", "")

    # 2) 用详情信息复核规则
    merged = dict(job)
    merged.update({
        "jd_text": detail.get("jd_text", ""),
        "company_text": detail.get("company_text", ""),
        "recruiter_text": detail.get("recruiter", ""),
        "extra_info": detail.get("extra_info", ""),
        "posted_text": detail.get("posted_text", ""),
        "active_text": detail.get("active_text", ""),
        "is_headhunter_detail": detail.get("is_headhunter_detail", False),
    })
    ev = rules.evaluate(merged, cfg.get("rules"))
    fit = rules.resume_fit(merged, cfg.get("resume_fit"))
    res["detail_verdict"] = ev["verdict"]
    res["fit"] = fit["fit"]
    res["fit_positive"] = fit["positive"]
    res["fit_mismatch"] = fit["mismatch"]
    res["detail_reasons"] = (
        ev["exclude_reasons"] + ev["warn_reasons"]
        + (fit["reasons"] if fit["fit"] != "ok" else [])
    )
    res["tags"] = ev["tags"] + ([f"简历命中:{'/'.join(fit['positive'][:4])}"] if fit["positive"] else [])
    if ev["verdict"] == "exclude":
        res["status"] = "skipped_by_detail_rules"
        return res
    if fit["fit"] == "exclude":
        res["status"] = "skipped_by_resume_fit"
        return res

    # 3) 已聊过/已投过
    btn_text = (detail.get("apply_btn") or "").strip()
    res["resumed_contacted"] = False
    if "继续聊" in btn_text:
        if not resume_contacted:
            res["status"] = "contacted_before"
            return res
        # 演练时点过「聊一聊」会让按钮变成「继续聊」；加 --resume-contacted 时继续走后续流程。
        res["resumed_contacted"] = True

    # 4) 聊一聊 → 打开对话窗
    clicked = c.js(
        "(() => { const b = document.querySelector('a.btn-main, .btn-main'); if (!b) return false; b.click(); return true; })()"
    )
    if not clicked:
        res["status"] = "error_no_chat_button"
        return res
    if not c.wait_for("!!document.querySelector('.chatwin-action .action-resume')", timeout=12):
        res["status"] = "error_chat_not_open"
        c.screenshot(core.SCREEN_DIR / f"apply_{jid}_error_chat.png")
        return res
    waits.sleep(random.uniform(1.0, 2.0))

    # 4.5) 真实投递时，先发一条“AI 投递”说明
    if submit:
        note_tpl = (cfg.get("apply") or {}).get("ai_note", "")
        if note_tpl:
            msg = note_tpl.replace("{title}", (job.get("title") or "").strip()).replace(
                "{company}", (job.get("company") or "").strip()
            )
            res["note_sent"] = send_ai_note(c, msg)
            waits.sleep(random.uniform(0.6, 1.2))

    # 5) 发简历 → 打开「选择附件简历」弹窗
    c.js("document.querySelector('.chatwin-action .action-resume')?.click()")
    if not c.wait_for(JS_APPLY_BTN_CHECK, timeout=12):
        res["status"] = "error_no_apply_modal"
        c.screenshot(core.SCREEN_DIR / f"apply_{jid}_error_modal.png")
        return res
    waits.sleep(random.uniform(0.8, 1.6))

    if not submit:
        c.screenshot(core.SCREEN_DIR / f"apply_{jid}_dryrun.png")
        res["status"] = "dry_run_ready"  # 已走到最后一步，未点「立即投递」
        return res

    # 6) 点「立即投递」（真实鼠标事件）
    pos = c.js(
        """(() => {
             const b = [...document.querySelectorAll('button')].find(b => (b.innerText||'').trim() === '立即投递');
             if (!b) return null;
             const r = b.getBoundingClientRect();
             return {x: r.x + r.width / 2, y: r.y + r.height / 2};
           })()"""
    )
    if not pos:
        res["status"] = "error_apply_button_missing"
        return res
    c.mouse_click(pos["x"], pos["y"])
    waits.sleep(random.uniform(3.0, 4.5))
    c.screenshot(core.SCREEN_DIR / f"apply_{jid}_submitted.png")
    after = c.js(
        """(() => {
             const t = document.body.innerText;
             const b = document.querySelector('.btn-main');
             return {
               modalStillOpen: [...document.querySelectorAll('button')].some(x => (x.innerText||'').trim() === '立即投递'),
               successText: /投递成功|发送成功|已投递/.test(t),
               btnText: b ? (b.innerText || '').trim() : ''
             };
           })()"""
    ) or {}
    res["after"] = after
    res["status"] = "submitted"
    return res


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None, help="本次最多处理几个岗位（默认用 config.apply.daily_limit）")
    parser.add_argument("--submit", action="store_true", help="真正点击「立即投递」；不加则只演练")
    parser.add_argument("--warn", action="store_true", help="允许处理「待定」岗位（默认只处理可投）")
    parser.add_argument("--job", action="append", default=None, help="只处理指定 job_id，可重复")
    parser.add_argument("--resume-contacted", action="store_true",
                        help="按钮已是「继续聊」的岗位也继续投递（演练点过聊一聊后再次正式投递时用）")
    parser.add_argument("--ignore-daily-cap", action="store_true",
                        help="忽略每日投递上限（默认跨多次运行累计 config.apply.daily_limit）")
    args = parser.parse_args()

    cfg = load_config()
    apply_cfg = cfg.get("apply", {})
    daily_limit = int(apply_cfg.get("daily_limit", 15))
    requested = args.limit if args.limit is not None else daily_limit
    if args.ignore_daily_cap or not args.submit:
        limit = requested
    else:
        limit, used_today, remain = core.effective_limit("liepin", requested, daily_limit)
        print(f"[INFO] 每日上限 {daily_limit}：今日已投 {used_today} 个，今日剩余 {remain} 个；本次最多 {limit} 个")
        if limit <= 0:
            print("[STOP] 猎聘今日投递已达每日上限，跳过本次（--ignore-daily-cap 可忽略）")
            return 0
    cache_days = int((cfg.get("rules") or {}).get("rejected_cache_days", 7))

    if not JOBS_FILE.exists():
        print("没有 data/jobs.json，请先运行 search.py")
        return 1
    payload = json.loads(JOBS_FILE.read_text(encoding="utf-8"))
    jobs = payload.get("jobs", [])

    apps = core.load_applications()
    apps.setdefault("applied", {})
    apps.setdefault("log", [])

    allowed_verdicts = {"ok", "warn"} if args.warn else {"ok"}

    c = core.Chrome("liepin")
    try:
        try:
            record_ids = fetch_record_ids(c)
            print(f"[INFO] 我的投递页现有 {len(record_ids)} 条记录")
        except Exception as exc:  # noqa: BLE001
            print("[WARN] 读取我的投递页失败:", str(exc)[:120])
            record_ids = set()

        already = set(record_ids) | {
            k.split(":", 1)[-1] for k, v in apps["applied"].items()
            if isinstance(v, dict) and v.get("status") == "submitted"
        }

        cands = [
            j for j in jobs
            if j.get("verdict") in allowed_verdicts
            and j.get("job_id") not in already
            and not j.get("applied_before")
        ]
        if args.job:
            want = set(args.job)
            cands = [j for j in jobs if j.get("job_id") in want]
        cands.sort(key=lambda j: -(j.get("score") or 0))

        if not cands:
            print("没有可处理的候选岗位。")
            return 0

        print(f"[INFO] 本次目标 {limit} 个岗位；模式：{'真实投递' if args.submit else '演练（不发送）'}")
        submitted: list[str] = []
        processed = 0
        attempted = 0
        cooldown = False
        for job in cands:
            if processed >= limit or attempted >= limit * 5:
                break
            if not args.job:
                cached = job_cache.is_rejected("liepin", job, cache_days)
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
                res = process_job(c, job, cfg, submit=args.submit, resume_contacted=args.resume_contacted)
            except Exception as exc:  # noqa: BLE001
                res = {"job_id": job["job_id"], "title": job.get("title"), "url": job.get("url"),
                       "status": "error_exception", "error": str(exc)[:200]}

            res["ts"] = datetime.now().isoformat(timespec="seconds")
            res["mode"] = "submit" if args.submit else "dry_run"
            if str(res.get("status", "")).startswith(("error_", "blocked")):
                import skill_health
                skill_health.note("猎聘", f"投递流程异常（{res.get('status')}）", res.get("error") or res.get("detail_head") or "")
            apps["log"].append(core.slim_log_entry(res))
            print(f"[{processed + 1}/{limit}] {job['job_id']} | {job.get('title')} | {job.get('company')} -> {res['status']}"
                  + (f" | {'；'.join(res.get('detail_reasons', []))}" if res.get("detail_reasons") else ""))

            # 被详情规则/简历匹配筛掉 / 已聊过的不占名额
            if res["status"] in ("skipped_by_detail_rules", "skipped_by_resume_fit", "contacted_before"):
                if not args.job and res["status"] in ("skipped_by_detail_rules", "skipped_by_resume_fit"):
                    job_cache.mark_rejected("liepin", job, res.get("detail_reasons") or res["status"], cache_days)
                core.save_applications(apps)
                continue
            processed += 1
            cooldown = True

            if res["status"] == "submitted":
                submitted.append(job["job_id"])
                apps["applied"][f"liepin:{job['job_id']}"] = {
                    "job_id": job["job_id"],
                    "title": job.get("title"),
                    "company": job.get("company"),
                    "salary": job.get("salary_text"),
                    "location": job.get("location"),
                    "url": job.get("url"),
                    "status": "submitted",
                    "submitted_at": res["ts"],
                    "verified": False,
                    "note_sent": bool(res.get("note_sent")),
                }
            core.save_applications(apps)

        # 最后到「我的投递」页核对
        if submitted:
            waits.sleep(2)
            try:
                fresh = fetch_record_ids(c)
                for jid in submitted:
                    key = f"liepin:{jid}"
                    if key in apps["applied"]:
                        apps["applied"][key]["verified"] = jid in fresh
                core.save_applications(apps)
                ok_cnt = sum(1 for jid in submitted if apps["applied"].get(f"liepin:{jid}", {}).get("verified"))
                print(f"[OK] 已投递 {len(submitted)} 个，其中「我的投递」页核对到 {ok_cnt} 个")
            except Exception as exc:  # noqa: BLE001
                print("[WARN] 核对投递结果失败:", str(exc)[:150])

        return 0
    finally:
        c.close()


if __name__ == "__main__":
    raise SystemExit(main())
