# -*- coding: utf-8 -*-
"""前程无忧(51job) 自动投递。

流程（每个岗位）：打开详情页 https://jobs.51job.com/all/<jobId>.html → 读薪资/JD/发布时间/活跃度/招聘官
→ 全套规则 + 简历匹配复核 → [--submit] 点「立即投递」→ 处理「请选择需要投递的简历」弹窗点「立即申请」
→ 等“投递成功/已投递” → 重新打开详情页核对按钮是否变成「已投递」（disabled）
→ 最后到「我的申请」页核对 jobId 是否在投递记录里。

去重：applications.json 里 job51: 的 submitted + 「我的申请」页已投递记录 + 详情页按钮已是「已投递/已申请」。
AI 说明：51job 网页端没有文字沟通入口（详情页只有“直接跟hr沟通·微信扫一扫”，搜索页“去聊聊”也是微信二维码），
        --submit 时不发 AI 说明，记录 note_sent=False。
风控：jobs.51job.com 详情页连续快速打开约 6 个后会弹阿里云滑块「访问验证」（10+ 分钟不退，需人工拖一次）。
     脚本每个岗位间隔 8-15 秒（--submit 时 20-45 秒）；遇到滑块会等 --captcha-wait 秒让用户手动拖，
     仍未通过则记 blocked_by_captcha 并停止本轮（不误判为被规则筛掉）。

用法:
    .venv\\Scripts\\python.exe -X utf8 job51_apply.py                       # 演练（默认，只到 dry_run_ready，不点投递）
    .venv\\Scripts\\python.exe -X utf8 job51_apply.py --limit 3             # 演练 3 个
    .venv\\Scripts\\python.exe -X utf8 job51_apply.py --limit 3 --submit    # 真实投递 3 个
    .venv\\Scripts\\python.exe -X utf8 job51_apply.py --job 174285786       # 只处理指定岗位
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
import slider_track
import waits
from job51_search import normalize_salary

JOBS_FILE = core.DATA_DIR / "jobs_job51.json"
CONFIG_FILE = core.ROOT / "config.json"
MY_APPLY_URL = "https://i.51job.com/userset/my_apply.php?lang=c&type=sh&tagType=all&page={page}"

APPLIED_BTN_RE = re.compile(r"已投递|已申请|继续沟通|已应聘")
CAPTCHA_RE_JS = r"""(() => {
  const t = document.body ? document.body.innerText : '';
  const title = document.title || '';
  return /访问验证|拖动到最右边|滑动验证/.test(t) || /滑动验证|访问验证|安全验证/.test(title);
})()"""

DETAIL_JS = r"""
(() => {
  const raw = document.documentElement.outerHTML;
  const pick = (k) => { const m = raw.match(new RegExp(k + ':"([^"]*)"')); return m ? m[1] : ''; };
  const txt = (sel) => { const e = document.querySelector(sel); return e ? (e.innerText || '').trim() : ''; };
  const norm = (t) => (t || '').replace(/\s+/g, ' ').trim();
  const salary = pick('provideSalaryString') || norm(txt('.tHeader .jTitle strong')) || norm(txt('.tHeader strong'));
  const issue = pick('issueDate');
  const posted = issue ? issue.slice(0, 10) : '';
  let active = pick('activeStatus');
  const hrCard = norm(txt('.hr-card'));
  if (!active) {
    const m = hrCard.match(/(刚刚活跃|今日活跃|昨日活跃|本周活跃|本月活跃|\d+\s*(?:小时|天|周|个月)前活跃)/);
    active = m ? m[1] : '';
  }
  const jd = txt('.bmsg.job_msg');
  const comp = txt('.job-corp').slice(0, 1200);
  const btnEl = document.querySelector('.apply-btn-new') || document.querySelector('.jobapply-wrapper .but_sq');
  const btn = btnEl ? norm(btnEl.innerText) : '';
  const btnCls = btnEl ? String(btnEl.className || '') : '';
  const body = document.body.innerText || '';
  const title = document.title || '';
  const invalid = /职位已失效|该职位已下线|职位不存在|职位已过期|已停止招聘/.test(body) || /职位已失效|已下线|不存在/.test(title);
  const captcha = /访问验证|拖动到最右边|滑动验证/.test(body) || /滑动验证|访问验证|安全验证/.test(title);
  return {
    url: location.href,
    page_title: title,
    salary_text: salary,
    jd_text: jd,
    company_text: comp,
    posted_text: posted,
    active_text: active,
    hr_card: hrCard,
    is_headhunter_detail: /猎头/.test(hrCard),
    apply_btn: btn,
    apply_btn_cls: btnCls,
    invalid,
    captcha,
    head: norm(body.slice(0, 400))
  };
})()
"""

# 当前可见的 Element-UI 弹窗：文字 + 可点击按钮（带页面坐标）
DIALOG_JS = r"""
(() => {
  const isVisible = (el) => {
    if (!el) return false;
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const wrappers = [...document.querySelectorAll('.el-dialog__wrapper, .el-message-box__wrapper, [role=dialog]')].filter(isVisible);
  const out = [];
  for (const w of wrappers) {
    const text = (w.innerText || '').replace(/\s+/g, ' ').trim();
    const btns = [];
    for (const e of w.querySelectorAll('a, button, span, div')) {
      if (e.children.length > 0 || !isVisible(e)) continue;
      const t = (e.innerText || '').trim();
      if (!t || t.length > 12) continue;
      const r = e.getBoundingClientRect();
      btns.push({t, tag: e.tagName, cls: String(e.className || '').slice(0, 60), x: r.x + r.width / 2, y: r.y + r.height / 2});
    }
    const choices = [...w.querySelectorAll('input[type=radio], .el-radio, [class*=resume-item], [class*=resumeItem], [class*=resume-list] li')].filter(isVisible);
    const checked = w.querySelectorAll('input[type=radio]:checked, .el-radio.is-checked').length;
    const choicePos = choices.length ? (() => { const r = choices[0].getBoundingClientRect(); return {x: r.x + r.width / 2, y: r.y + r.height / 2, cls: String(choices[0].className || '').slice(0, 60)}; })() : null;
    out.push({
      cls: String(w.className || '').slice(0, 80),
      text: text.slice(0, 400),
      btns: btns.slice(0, 12),
      choices: choices.length,
      checked,
      choicePos
    });
  }
  return out;
})()
"""

SUCCESS_JS = r"""
(() => {
  const norm = (t) => (t || '').replace(/\s+/g, ' ').trim();
  const isVisible = (el) => {
    if (!el) return false;
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden') return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const visDialogs = [...document.querySelectorAll('.el-dialog__wrapper, .el-message, .el-message-box')].filter(isVisible).map(w => norm(w.innerText)).filter(Boolean);
  const b = document.querySelector('.apply-btn-new') || document.querySelector('.jobapply-wrapper .but_sq');
  const btnText = b ? norm(b.innerText) : '';
  const body = document.body.innerText || '';
  const re = /投递成功|申请成功|简历投递成功|已投递成功/;
  const dlgHit = visDialogs.find(x => re.test(x));
  const bodyHit = (body.match(re) || [''])[0];
  return {
    success: !!dlgHit || !!bodyHit,
    successText: (dlgHit || bodyHit || '').slice(0, 80),
    btnText,
    btnApplied: /已投递|已申请|继续沟通/.test(btnText),
    dialogText: visDialogs.slice(0, 3).join(' || ').slice(0, 200)
  };
})()
"""


def load_config() -> dict:
    return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))


def is_captcha_page(c) -> bool:
    try:
        return bool(c.js(CAPTCHA_RE_JS))
    except Exception:  # noqa: BLE001
        return False


def drag_slider(c) -> bool:
    """51job 弹出滑块访问验证时，用鼠标拖动滑块通过（用户已授权由脚本代拖）。返回是否通过。

    51job 当前的「访问验证」是阿里云滑块（DOM：`#aliyunCaptcha-sliding-wrapper` →
    `#aliyunCaptcha-sliding-slider` 圆角方块把手 40×40，
    `#aliyunCaptcha-sliding-text-box` 是轨道，宽 360px）。把把手从轨道左端拖到轨道最右端即可。

    2026-12-28：平滑的 ease-out 拖动被服务端判 `VerifyCode=F001`（风控：轨迹像机器）。
    改用 slider_track.human_drag 的拟人轨迹（慢逼近 → 谷底犹豫 → 末端甩鞭 → 收尾/回拉，
    落点故意多拖几像素让组件钳在右端）。失败后先刷新页面拿一张新验证码再试（连续 F001 有会话粘性）。
    旧版 nc 滑块（`.btn_slide` / `#nc_1_n1z` 等）选择器保留兜底（走原来的平滑拖动）。
    """
    for _attempt in range(2):
        pos = c.js(
            r"""
            (() => {
              const sels = ['#aliyunCaptcha-sliding-slider', '.aliyunCaptcha-sliding-slider',
                            '.btn_slide', '.nc_iconfont.btn_slide', '#nc_1_n1z', '[class*=slide-btn]',
                            '[class*=slider] [class*=btn]', '[class*=slider] [class*=handle]', '[class*=slider] [class*=block]',
                            '[class*=captcha] [class*=btn]'];
              for (const s of sels) {
                const el = document.querySelector(s);
                if (!el) continue;
                const r = el.getBoundingClientRect();
                if (r.width === 0 || r.height === 0) continue;
                let track = null;
                const isAliyun = /aliyuncaptcha/i.test(String(el.id || '') + ' ' + String(el.className || ''));
                if (isAliyun) {
                  track = document.querySelector('#aliyunCaptcha-sliding-text-box, .aliyunCaptcha-sliding-text-box')
                       || document.querySelector('#aliyunCaptcha-sliding-wrapper, .aliyunCaptcha-sliding-wrapper');
                }
                if (!track) track = el.closest('[class*=scale], [class*=track], [class*=slider]');
                if (track === el) track = null;
                const tr = track ? track.getBoundingClientRect() : null;
                const tx = tr ? tr.right - r.width / 2 : Math.min(window.innerWidth - 10, r.x + 260);
                return {x: r.x + r.width / 2, y: r.y + r.height / 2, tx, ty: r.y + r.height / 2,
                        w: r.width, aliyun: isAliyun, cls: String(el.id || el.className).slice(0, 50)};
              }
              return null;
            })()
            """
        )
        if not pos:
            print("[WARN] 找不到滑块把手")
            return not is_captcha_page(c)
        if pos.get("aliyun"):
            # 拖到最右：把手中心目标 = 轨道 right - 把手宽/2；再故意多拖 5~12px（组件会钳在右端）
            total_dx = (pos["tx"] - pos["x"]) + random.uniform(5.0, 12.0)
            print(f"[INFO] 检测到滑块验证（{pos.get('cls', '')}），拟人轨迹自动拖动 {total_dx:.0f}px…")
            try:
                info = slider_track.human_drag(c, pos["x"], pos["y"], total_dx)
                print(f"[INFO] 轨迹：{info.get('events')} 帧 / {info.get('ms')} ms / dx={info.get('dx')}")
            except Exception as exc:  # noqa: BLE001
                print(f"[WARN] 滑块拖动异常：{str(exc)[:120]}")
            # 等判定：通过后页面会自动跳回原页面
            deadline = time.time() + 10.0
            while time.time() < deadline:
                waits.sleep(0.6)
                if not is_captcha_page(c):
                    waits.sleep(1.0)
                    return True
        else:
            print(f"[INFO] 检测到滑块验证，自动拖动通过（{pos.get('cls', '')}）…")
            c.mouse_drag(pos["x"], pos["y"], pos["tx"], pos["ty"], steps=36, step_delay=0.02)
            waits.sleep(2.0)
            if not is_captcha_page(c):
                return True
        # 失败：刷新页面拿一张新验证码再试（验证失败后组件停在 fail 态，不刷新拖不了）
        if _attempt == 0:
            print("[WARN] 滑块未通过，刷新页面重试一次…")
            try:
                cur = c.url()
                if cur.startswith("http"):
                    c.goto(cur, wait=3.0)
                    c.wait_for("!!document.querySelector('#aliyunCaptcha-sliding-slider')", timeout=15)
                    waits.sleep(1.2)
            except Exception:  # noqa: BLE001
                pass
    if is_captcha_page(c):
        # 交给用户手动拖之前也先刷新成一张新验证码，否则 fail 态下拖了也没用
        try:
            cur = c.url()
            if cur.startswith("http"):
                c.goto(cur, wait=3.0)
        except Exception:  # noqa: BLE001
            pass
    return not is_captcha_page(c)


def pass_captcha(c, wait_s: float) -> bool:
    """先尝试自动拖滑块；不行再等用户手动拖。"""
    if drag_slider(c):
        return True
    return wait_captcha_clear(c, wait_s)


def wait_captcha_clear(c, wait_s: float) -> bool:
    """51job 触发滑块访问验证时，等用户在 51job 标签页里手动拖一下滑块（不自动破解）。"""
    if wait_s <= 0:
        return not is_captcha_page(c)
    print(f"[WARN] 51job 弹出滑块访问验证：请在 Chrome 的「51job」标签页手动拖动滑块（最多等 {wait_s:.0f} 秒）…")
    deadline = time.time() + wait_s
    while time.time() < deadline:
        waits.sleep(2.0)
        if not is_captcha_page(c):
            waits.sleep(1.0)
            return True
    return False


def fetch_applied_ids(c, max_pages: int = 4) -> set[str]:
    """读「我的申请」页（社会申请，每页 15 条，共约 3 页），返回已投递过的 job_id 集合。"""
    ids: set[str] = set()
    for page in range(1, max_pages + 1):
        c.goto(MY_APPLY_URL.format(page=page), wait=2.2)
        c.wait_for("document.body && document.body.innerText.length > 200", timeout=20)
        waits.sleep(0.8)
        page_ids = c.js(
            r"""(() => [...document.querySelectorAll('a[href]')].map(a => {
                   const m = (a.getAttribute('href') || '').match(/\/all\/(\d+)\.html/);
                   return m ? m[1] : null;
                 }).filter(Boolean))()"""
        ) or []
        new = set(page_ids) - ids
        if not new:
            break  # 翻到头（末页后再翻会回到第 1 页）
        ids |= new
    return ids


def handle_apply_dialogs(c, res: dict) -> tuple[bool, str]:
    """点「立即投递」后处理确认/选择简历弹窗。

    返回 (clicked_any, abort_status)。只点 立即申请/确认/确定/投递/选择简历/发送 这类确认按钮；
    遇到“去完善/简历不完整”或需要登录 → 中止，不点任何会改资料/跳转的按钮。
    """
    clicked_any = False
    seen: list[dict] = res.setdefault("dialogs_seen", [])
    for _ in range(4):
        waits.sleep(0.35)
        dialogs = c.js(DIALOG_JS) or []
        dialogs = [d for d in dialogs if (d.get("text") or d.get("btns"))]
        if not dialogs:
            break
        d = dialogs[0]
        text = d.get("text") or ""
        btns = d.get("btns") or []
        if "去完善" in text or "简历不完整" in text or "完善简历" in text:
            seen.append({"cls": d.get("cls"), "text": text[:150], "action": "abort_hint_完善"})
            return clicked_any, "error_resume_incomplete_hint"
        if "登录" in text and "立即申请" not in [b["t"] for b in btns]:
            seen.append({"cls": d.get("cls"), "text": text[:150], "action": "abort_login"})
            return clicked_any, "error_login_required"

        names = [b["t"] for b in btns]
        # 1) 简历选择弹窗：列表里还没选中任何一项 → 先点第一项
        if d.get("choices") and not d.get("checked") and d.get("choicePos"):
            cp = d["choicePos"]
            c.mouse_click(cp["x"], cp["y"])
            seen.append({"cls": d.get("cls"), "text": text[:120], "action": "select_first_resume"})
            clicked_any = True
            continue

        # 2) 确认按钮：优先 立即申请，其次 确认/确定/投递/发送
        target = None
        for want in ("立即申请", "确认投递", "确认", "确定", "投递", "继续投递", "发送", "选择简历"):
            target = next((b for b in btns if b["t"] == want), None)
            if target:
                break
        if target is None:
            for b in btns:
                if any(w in b["t"] for w in ("确认", "确定", "投递", "选择简历", "立即申请")) and not any(x in b["t"] for x in ("取消", "不投", "放弃")):
                    target = b
                    break
        if target:
            c.mouse_click(target["x"], target["y"])
            seen.append({"cls": d.get("cls"), "text": text[:120], "action": "click:" + target["t"]})
            clicked_any = True
            continue

        # 3) 只有「我知道了」这类纯提示 → 关掉继续
        if names and all(n in ("我知道了", "知道了", "好的", "关闭") for n in names):
            b = next((x for x in btns if x["t"] in ("我知道了", "知道了", "好的")), btns[0])
            c.mouse_click(b["x"], b["y"])
            seen.append({"cls": d.get("cls"), "text": text[:120], "action": "dismiss:" + b["t"]})
            waits.sleep(0.4)
            continue

        # 其他弹窗（不确定）：记录后停止
        seen.append({"cls": d.get("cls"), "text": text[:150], "action": "unknown_dialog_stop", "btns": names[:8]})
        return clicked_any, "error_unknown_dialog"
    return clicked_any, ""


def wait_apply_result(c, timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    last: dict = {}
    while time.time() < deadline:
        try:
            last = c.js(SUCCESS_JS) or {}
        except Exception:  # noqa: BLE001
            last = {}
        if last.get("success") or last.get("btnApplied"):
            return last
        waits.sleep(0.6)
    return last


def process_job(c, job: dict, cfg: dict, submit: bool, captcha_wait: float = 90.0) -> dict:
    jid = job["job_id"]
    res: dict = {
        "job_id": jid, "title": job.get("title"), "company": job.get("company"),
        "location": job.get("location"), "url": job.get("url"), "score": job.get("score"),
    }

    # 1) 打开详情页（服务端渲染）
    c.goto(job["url"], wait=2.8)
    if is_captcha_page(c):
        if not pass_captcha(c, captcha_wait):
            res["status"] = "blocked_by_captcha"
            res["detail_head"] = (c.body_text() or "").replace("\n", " ")[:120]
            c.screenshot(core.SCREEN_DIR / f"job51_{jid}_captcha.png")
            return res
        c.wait_for("document.readyState === 'complete'", timeout=15)
        waits.sleep(1.5)
    c.wait_for("document.body && document.body.innerText.length > 300", timeout=20)
    c.wait_for(
        "!!document.querySelector('.apply-btn-new, .jobapply-wrapper')"
        " || /职位已失效|该职位已下线|职位不存在/.test(document.body.innerText || '')",
        timeout=10,
    )
    waits.sleep(0.8)
    detail = c.js(DETAIL_JS) or {}
    res["detail_url"] = detail.get("url", "")
    res["detail_head"] = detail.get("head", "")
    res["apply_btn"] = detail.get("apply_btn", "")
    res["apply_btn_cls"] = detail.get("apply_btn_cls", "")
    res["posted_text"] = detail.get("posted_text", "") or job.get("posted_text", "")
    res["active_text"] = detail.get("active_text", "")
    res["hr_card"] = detail.get("hr_card", "")[:160]
    res["salary_text"] = detail.get("salary_text") or job.get("salary_text") or ""

    if detail.get("captcha"):
        res["status"] = "blocked_by_captcha"
        c.screenshot(core.SCREEN_DIR / f"job51_{jid}_captcha.png")
        return res
    if detail.get("invalid"):
        res["status"] = "job_closed"
        return res

    # 2) 合并详情信息，全套规则 + 简历匹配复核（薪资文案先规整：千→万、年薪→月薪）
    salary_norm = normalize_salary(res["salary_text"])
    merged = dict(job)
    merged.update({
        "salary_text": salary_norm,
        "jd_text": detail.get("jd_text", ""),
        "company_text": detail.get("company_text", ""),
        "posted_text": res["posted_text"],
        "active_text": res["active_text"],
        "detail_text": detail.get("hr_card", ""),
        "is_headhunter_detail": detail.get("is_headhunter_detail", False),
    })
    res["jd_len"] = len(merged["jd_text"])
    res["salary_norm"] = salary_norm
    ev = rules.evaluate(merged, cfg.get("rules"))
    fit = rules.resume_fit(merged, cfg.get("resume_fit"))
    res["detail_verdict"] = ev["verdict"]
    res["fit"] = fit["fit"]
    res["fit_positive"] = fit["positive"]
    res["fit_mismatch"] = fit["mismatch"]
    res["detail_reasons"] = (
        ev["exclude_reasons"] + ev["warn_reasons"] + (fit["reasons"] if fit["fit"] != "ok" else [])
    )
    res["tags"] = ev["tags"] + ([f"简历命中:{'/'.join(fit['positive'][:4])}"] if fit["positive"] else [])

    # 3) 页面按钮已经是「已投递/已申请」→ 投过，跳过（不占名额）
    btn_text = (detail.get("apply_btn") or "").strip()
    if APPLIED_BTN_RE.search(btn_text):
        res["status"] = "applied_on_page_before"
        return res

    if ev["verdict"] == "exclude":
        res["status"] = "skipped_by_detail_rules"
        return res
    if fit["fit"] == "exclude":
        res["status"] = "skipped_by_resume_fit"
        return res

    if not submit:
        res["status"] = "dry_run_ready"
        return res

    # 4) 真实投递：点「立即投递」（真实鼠标）
    pos = c.js(
        """(() => {
             const el = document.querySelector('.apply-btn-new') || document.querySelector('.jobapply-wrapper .but_sq');
             if (!el) return null;
             if (/已投递|已申请|继续沟通/.test((el.innerText || '').trim())) return null;
             el.scrollIntoView({block: 'center'});
             const r = el.getBoundingClientRect();
             if (r.width === 0 || r.height === 0) return null;
             return {x: r.x + r.width / 2, y: r.y + r.height / 2};
           })()"""
    )
    if not pos:
        res["status"] = "error_no_apply_button"
        return res
    c.mouse_click(pos["x"], pos["y"])
    waits.sleep(1.5)  # 等弹窗出现

    res["dialogs_seen"] = []
    clicked_any, abort = handle_apply_dialogs(c, res)
    res["dialog_clicked"] = clicked_any
    if abort:
        res["status"] = abort
        c.screenshot(core.SCREEN_DIR / f"job51_{jid}_{abort}.png")
        return res
    if not clicked_any:
        # 没出现弹窗：可能是直接投递成功，也可能被风控/无响应 → 看成功信号
        res["dialogs_seen"].append({"action": "no_dialog"})

    after = wait_apply_result(c, timeout=10.0)
    res["after"] = after
    res["success_text"] = after.get("successText", "")
    res["after_btn_inline"] = after.get("btnText", "")
    c.screenshot(core.SCREEN_DIR / f"job51_{jid}_submitted.png")

    # 5) 重新打开详情页核对按钮是否变成「已投递」
    waits.sleep(1.2)
    after_btn = ""
    try:
        c.goto(job["url"], wait=2.8)
        c.wait_for("document.body && document.body.innerText.length > 300", timeout=15)
        c.wait_for("!!document.querySelector('.apply-btn-new, .jobapply-wrapper')", timeout=8)
        after_btn = c.js(
            "(document.querySelector('.apply-btn-new')?.innerText || document.querySelector('.jobapply-wrapper')?.innerText || '').replace(/\\s+/g, ' ').trim()"
        ) or ""
    except Exception as exc:  # noqa: BLE001
        res["verify_error"] = str(exc)[:120]
    res["after_btn"] = after_btn
    btn_verified = bool(APPLIED_BTN_RE.search(after_btn))
    success_seen = bool(after.get("success")) or bool(after.get("btnApplied")) or btn_verified
    res["btn_verified"] = btn_verified
    res["success_text_seen"] = bool(after.get("success")) or bool(after.get("btnApplied"))
    res["status"] = "submitted" if success_seen else "submitted_unverified"

    # 6) AI 投递说明：51job 网页端无文字沟通入口（详情页/搜索页“聊聊”均为微信二维码），无法发送
    res["note_sent"] = False
    res["note_skipped"] = "51job网页端无在线文字沟通入口（仅微信扫码），未发送AI说明"
    return res


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--submit", action="store_true", help="真正点击「立即投递」；不加则只演练")
    parser.add_argument("--warn", action="store_true", help="允许处理「待定」岗位（默认只处理可投）")
    parser.add_argument("--job", action="append", default=None, help="只处理指定 job_id，可重复")
    parser.add_argument("--no-remote-check", action="store_true", help="不读 51job「我的申请」页做去重")
    parser.add_argument("--captcha-wait", type=float, default=90.0,
                        help="遇到 51job 滑块访问验证时，等手动验证的最长秒数（默认 90；0=立即停止）")
    parser.add_argument("--ignore-daily-cap", action="store_true", help="忽略每日投递上限")
    args = parser.parse_args()

    cfg = load_config()
    apply_cfg = cfg.get("apply", {})
    daily_limit = int(apply_cfg.get("daily_limit", 15))
    requested = args.limit if args.limit is not None else daily_limit
    if args.ignore_daily_cap or not args.submit:
        limit = requested
    else:
        limit, used_today, remain = core.effective_limit("job51", requested, daily_limit)
        print(f"[INFO] 每日上限 {daily_limit}：今日已投 {used_today} 个，今日剩余 {remain} 个；本次最多 {limit} 个")
        if limit <= 0:
            print("[STOP] 前程无忧今日投递已达每日上限，跳过本次（--ignore-daily-cap 可忽略）")
            return 0
    cache_days = int((cfg.get("rules") or {}).get("rejected_cache_days", 7))

    if not JOBS_FILE.exists():
        print("没有 data/jobs_job51.json，请先运行 job51_search.py")
        return 1
    payload = json.loads(JOBS_FILE.read_text(encoding="utf-8"))
    jobs = payload.get("jobs", [])

    apps = core.load_applications()
    apps.setdefault("applied", {})
    apps.setdefault("log", [])

    allowed_verdicts = {"ok", "warn"} if args.warn else {"ok"}
    already = {
        k.split(":", 1)[-1] for k, v in apps["applied"].items()
        if k.startswith("job51:") and isinstance(v, dict) and v.get("status") == "submitted"
    }

    print(f"[INFO] 本次目标 {limit} 个岗位；模式：{'真实投递' if args.submit else '演练（不点投递）'}")
    c = core.Chrome("job51")
    try:
        record_ids: set[str] = set()
        if not args.no_remote_check:
            try:
                record_ids = fetch_applied_ids(c)
                overlap = [j["job_id"] for j in jobs if j.get("job_id") in record_ids]
                print(f"[INFO] 51job「我的申请」页已投递 {len(record_ids)} 条；与本次候选重合 {len(overlap)} 个（自动跳过）")
            except Exception as exc:  # noqa: BLE001
                print("[WARN] 读取 51job 我的申请页失败:", str(exc)[:120])

        skip_ids = already | record_ids
        cands = [
            j for j in jobs
            if j.get("verdict") in allowed_verdicts
            and j.get("job_id") not in skip_ids
            and not j.get("card_applied")
        ]
        if args.job:
            want = set(args.job)
            cands = [j for j in jobs if j.get("job_id") in want]
        # 按岗位新旧排序（新发布的排前面），同一天再按相关度分数
        def _fresh_days(j: dict) -> int:
            d = rules.parse_days(j.get("posted_text") or "")
            return d if d is not None else 9999

        cands.sort(key=lambda j: (_fresh_days(j), -(j.get("score") or 0)))
        if not cands:
            print("没有可处理的候选岗位。")
            return 0

        submitted: list[str] = []
        processed = 0
        attempted = 0
        cooldown = False
        cooldown_long = False
        for job in cands:
            if processed >= limit or attempted >= limit * 5:
                break
            if not args.job:
                cached = job_cache.is_rejected("job51", job, cache_days)
                if cached:
                    print(f"[跳过缓存] {job['job_id']} | {job.get('title')} | {job.get('company')} -> skipped_cached_rejection | {cached[:120]}")
                    continue
            if cooldown:
                if args.submit:
                    if cooldown_long:
                        lo, hi = apply_cfg.get("min_delay_seconds", 20), apply_cfg.get("max_delay_seconds", 45)
                    else:
                        lo, hi = 8.0, 15.0
                else:
                    lo, hi = 8.0, 15.0  # 演练也放慢节奏（实测 ~4.5 秒/个、连开 6 个详情页会触发 51job 滑块风控）
                delay = min(random.uniform(lo, hi) * waits.scale(), waits.max_single())
                print(f"[INFO] 等待 {delay:.0f} 秒…")
                waits.sleep_raw(delay)
                cooldown = False
            attempted += 1
            try:
                res = process_job(c, job, cfg, submit=args.submit, captcha_wait=args.captcha_wait)
            except Exception as exc:  # noqa: BLE001
                res = {"job_id": job["job_id"], "title": job.get("title"), "url": job.get("url"),
                       "status": "error_exception", "error": str(exc)[:200]}

            res["ts"] = datetime.now().isoformat(timespec="seconds")
            res["mode"] = "submit" if args.submit else "dry_run"
            if str(res.get("status", "")).startswith(("error_", "blocked")):
                import skill_health
                skill_health.note("前程无忧", f"投递流程异常（{res.get('status')}）", res.get("error") or res.get("detail_head") or "")
            apps["log"].append(core.slim_log_entry(res))
            extra = ""
            if res.get("detail_reasons"):
                extra = " | " + "；".join(res["detail_reasons"])
            elif res.get("tags"):
                extra = " | " + "；".join(res["tags"])
            if res["status"] == "dry_run_ready" and res.get("salary_norm") and res.get("salary_norm") != res.get("salary_text"):
                extra = f" | 规整薪资:{res['salary_norm']}" + extra
            print(
                f"[{processed + 1}/{limit}] {job['job_id']} | {job.get('title')} | {job.get('company')} | "
                f"{res.get('salary_text', job.get('salary_text', ''))} -> {res['status']}{extra}"
            )

            if res["status"] == "blocked_by_captcha":
                core.save_applications(apps)
                print("[STOP] 51job 滑块访问验证未通过，停止本次运行；请在 Chrome 的 51job 标签页手动完成验证后重跑"
                      "（或稍等几分钟再跑，脚本已内置 3-6 秒/岗位 的间隔）。")
                break

            # 被规则/简历匹配筛掉、已投过、职位关闭的不占名额
            if res["status"] in (
                "skipped_by_detail_rules", "skipped_by_resume_fit", "applied_on_page_before", "job_closed",
            ):
                if not args.job and res["status"] in ("skipped_by_detail_rules", "skipped_by_resume_fit", "job_closed"):
                    job_cache.mark_rejected("job51", job, res.get("detail_reasons") or res["status"], cache_days)
                core.save_applications(apps)
                cooldown = True
                cooldown_long = False
                continue
            processed += 1
            cooldown = True
            cooldown_long = bool(args.submit)

            if res["status"] in ("submitted", "submitted_unverified"):
                submitted.append(job["job_id"])
                apps["applied"][f"job51:{job['job_id']}"] = {
                    "job_id": job["job_id"], "title": job.get("title"), "company": job.get("company"),
                    "location": job.get("location"), "salary": res.get("salary_text") or job.get("salary_text"),
                    "url": job.get("url"), "status": "submitted", "submitted_at": res["ts"],
                    "verified": bool(res.get("btn_verified")),
                    "success_text_seen": bool(res.get("success_text_seen")),
                    "note_sent": False,
                }
            core.save_applications(apps)

        # 真实投递后，到「我的申请」页核对
        if submitted and args.submit and not args.no_remote_check:
            waits.sleep(2)
            try:
                fresh = fetch_applied_ids(c)
                for jid in submitted:
                    key = f"job51:{jid}"
                    if key in apps["applied"]:
                        apps["applied"][key]["verified"] = bool(apps["applied"][key].get("verified")) or (jid in fresh)
                        apps["applied"][key]["verified_in_my_apply"] = jid in fresh
                core.save_applications(apps)
                ok_cnt = sum(1 for jid in submitted if apps["applied"].get(f"job51:{jid}", {}).get("verified"))
                print(f"[OK] 已投递 {len(submitted)} 个，核对成功 {ok_cnt} 个")
            except Exception as exc:  # noqa: BLE001
                print("[WARN] 核对投递结果失败:", str(exc)[:150])
        elif submitted:
            ok_cnt = sum(1 for jid in submitted if apps["applied"].get(f"job51:{jid}", {}).get("verified"))
            print(f"[OK] 已投递 {len(submitted)} 个，核对成功 {ok_cnt} 个")
        return 0
    finally:
        c.close()


if __name__ == "__main__":
    raise SystemExit(main())
