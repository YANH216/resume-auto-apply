# -*- coding: utf-8 -*-
"""智联招聘 自动投递。

流程（每个岗位）：打开详情页 https://www.zhaopin.com/jobdetail/<number>.htm
→ 读薪资（含 13 薪）/城市/经验/学历/发布日/招聘者活跃度/JD/猎头标识
→ 全套规则 rules.evaluate + 简历匹配 rules.resume_fit 复核
→ 检查是否已投递（按钮「已投递」/ hasAppliedPosition / deliveryState 等）
→ 演练（默认）到此为止，输出 dry_run_ready，不点任何按钮
→ 真实投递（--submit）：点「立即投递」（button.a-button）→ 处理智联 job-apply 弹窗
  （选简历 / 投递简历 / 跳过推荐码 / 确定投递 等）→ 等「投递成功 / 已向对方发送简历和打招呼语」
  → 点弹窗里的「继续沟通」进入 IM 会话页（i.zhaopin.com/im?sessionId=…）发一条 AI 投递说明
  → 重新打开详情页核对按钮变为「已投递」/ hasAppliedPosition=true → 记录 applications.json。

用法:
    .venv\\Scripts\\python.exe -X utf8 zhaopin_apply.py                       # 演练（默认，不点立即投递）
    .venv\\Scripts\\python.exe -X utf8 zhaopin_apply.py --limit 3            # 演练最多 3 个（被规则筛掉的、已投过的不占名额）
    .venv\\Scripts\\python.exe -X utf8 zhaopin_apply.py --limit 3 --submit   # 真实投递 3 个
    .venv\\Scripts\\python.exe -X utf8 zhaopin_apply.py --job <job_id>       # 只处理指定岗位（默认演练）

候选顺序：先按列表页 salary60 预排（「13 薪及以上且下限达标」的排前面，仅影响顺序），
再按相关度分数排序；能否投递仍由详情页的 rules.evaluate + resume_fit 决定。
默认最多打开 min(limit*15, 60) 个详情页（--max-attempts 可改）。
"""

from __future__ import annotations

import argparse
import json
import random
import time
from collections import Counter
from datetime import datetime

import core
import job_cache
import rules
import waits
from zhaopin_search import normalize_salary

JOBS_FILE = core.DATA_DIR / "jobs_zhaopin.json"
CONFIG_FILE = core.ROOT / "config.json"

DETAIL_JS = r"""
(() => {
  const st = window.__INITIAL_STATE__ || {};
  const dp = (st.jobDetail && st.jobDetail.detailedPosition) || null;
  const text = document.body ? document.body.innerText : '';
  const vis = e => { if (!e) return false; const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const out = {url: location.href, title: document.title, text_len: text.length};

  // ---- 1) 结构化字段（__INITIAL_STATE__.jobDetail.detailedPosition） ----
  if (dp) {
    const staff = dp.staff || {};
    const behavior = dp.positionBehaviorState || {};
    out.state = {
      number: dp.number || '',
      name: dp.name || '',
      company: dp.companyName || '',
      salary: dp.salary || '',
      city: dp.positionWorkCity || dp.workCity || '',
      district: dp.positionCityDistrict || dp.cityDistrict || '',
      exp: dp.workingExp || dp.positionWorkingExp || '',
      edu: dp.education || '',
      description: dp.description || '',
      updateText: dp.positionUpdateTimeText || '',
      publishTime: dp.positionPublishTime || dp.publishTime || '',
      hrOnline: staff.hrOnlineState || '',
      lastOnlineText: staff.lastOnlineTimeText || '',
      activity: Array.isArray(staff.activityLevel) ? staff.activityLevel : [],
      labels: (dp.positionCommercialLabel || []).map(x => (x && x.typeName) || '').filter(Boolean),
      proxyName: (dp.companyProxy && dp.companyProxy.companyName) || dp.rpoProxyDisplayOrgName || '',
      rpoProxy: !!dp.rpoProxy,
      hasApplied: !!dp.hasAppliedPosition,
      deliveryState: behavior.deliveryState,
      deliveredPreviously: behavior.deliveredPreviously,
      imChatStatus: dp.imChatStatus,
      imChatStatusForChatBeforeDelivery: dp.imChatStatusForChatBeforeDelivery,
      deliveryType: dp.positionDeliveryType || '',
      applyType: dp.applyType,
      positionSourceType: dp.positionSourceType,
      workAddress: dp.workAddress || '',
    };
  } else {
    out.state = null;
  }

  // ---- 2) 页面文本兜底提取 ----
  const i = text.indexOf('职位描述');
  let end = text.length;
  for (const w of ['工作地点', '公司信息', '相似职位', '职位发布者', '竞争力分析', '工商信息']) {
    const k = text.indexOf(w, i + 4);
    if (i >= 0 && k > i + 4 && k < end) end = k;
  }
  out.text_jd = i >= 0 ? text.slice(i + 4, end).trim() : '';
  const head = i >= 0 ? text.slice(0, i) : text.slice(0, 1200);
  out.head = head.replace(/\n+/g, ' | ').slice(0, 500);
  // 标题下方第一处薪资：'1.6-2万' / '1-1.5万·14薪' / '8000-12000元' / '15-20K·13薪'
  const salM = head.match(/\d+(?:\.\d+)?\s*[-~至]\s*\d+(?:\.\d+)?\s*(?:万|元|[kK])(?:\s*·\s*\d+\s*薪)?/);
  out.text_salary = salM ? salM[0].replace(/\s+/g, '') : '';
  const pm = head.match(/(\d{1,2}月\d{1,2}日发布|今日发布|昨日发布|\d{4}-\d{2}-\d{2})\s*(?:发布)?/);
  out.text_posted = pm ? pm[0].trim() : '';
  const am = text.match(/(今日活跃|本周活跃|本月活跃|刚刚活跃|\d+\s*天前活跃|\d+\s*周前活跃|\d+\s*月前活跃)/);
  out.text_active = am ? am[1] : '';

  let cStart = -1;
  for (const m of ['公司信息', '公司介绍']) {
    const k = text.indexOf(m, i >= 0 ? i : 0);
    if (k >= 0 && (cStart < 0 || k < cStart)) cStart = k;
  }
  let comp = '';
  if (cStart >= 0) {
    let cEnd = Math.min(text.length, cStart + 900);
    for (const m of ['工商信息', '相似职位', '认证资质', '职位发布者', '求职工具']) {
      const k = text.indexOf(m, cStart + 4);
      if (k > cStart + 4 && k < cEnd) cEnd = k;
    }
    comp = text.slice(cStart + 4, cEnd).trim();
  }
  out.company_text = comp.replace(/\n+/g, ' ').slice(0, 600);
  const exM = text.match(/(?:行业要求|语言要求|其他信息)[\s\S]{0,160}/);
  out.extra_info = exM ? exM[0].replace(/\n+/g, ' ').trim().slice(0, 250) : '';

  // ---- 3) 按钮 / 弹窗 / 猎头标识 ----
  const applyBtn = document.querySelector('.summary-planes__action button, .summary-plane__action button')
    || [...document.querySelectorAll('button')].find(b => /^(立即投递|已投递|继续沟通|同意并投递)$/.test((b.innerText || '').trim()));
  out.apply_btn = applyBtn ? (applyBtn.innerText || '').trim() : '';
  out.prechat_btn = !!document.querySelector('.summary-planes__prechat');
  const dm = document.querySelector('.deliver-greeting-modal');
  out.greeting_modal_visible = vis(dm);
  out.greeting_modal_text = out.greeting_modal_visible ? (dm.innerText || '').trim().replace(/\n+/g, ' ').slice(0, 120) : '';
  // 猎头标识：只看「职位发布者」那一段（避免把底部「相似职位/智联猎头」误判成猎头岗）
  const pubIdx = text.lastIndexOf('职位发布者');
  const pubSeg = pubIdx >= 0 ? text.slice(pubIdx, pubIdx + 200) : '';
  out.publisher_seg = pubSeg.replace(/\n+/g, ' ').slice(0, 120);
  out.is_headhunter_detail = pubSeg.includes('猎头');
  return out;
})()
"""

# --submit 后：检查投递结果 / 处理 job-apply 弹窗（选简历、推荐码、确定投递、跳过…）
APPLY_POLL_JS = r"""
(() => {
  const vis = e => { if (!e) return false; const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const text = (document.body && document.body.innerText) || '';
  const dm = document.querySelector('.deliver-greeting-modal');
  const modalVisible = vis(dm);
  const btn = document.querySelector('.summary-planes__action button, .summary-plane__action button');
  const btnText = btn ? (btn.innerText || '').trim() : '';
  const st = window.__INITIAL_STATE__ || {};
  const dp = (st.jobDetail && st.jobDetail.detailedPosition) || {};
  const success = modalVisible || /投递成功|已向对方发送简历|已向对方发送打招呼语/.test(text) || btnText === '已投递' || !!dp.hasAppliedPosition;

  // 阻断 / 失败 / 异常面板
  let errText = '';
  for (const s of ['.a-job-apply-error-message-panel', '.a-job-apply-block-panel', '.a-job-apply-resume-creation-panel', '.a-job-apply-not-login-panel', '.a-attachment-resume-tip']) {
    const el = document.querySelector(s);
    if (el && vis(el)) { errText = (el.innerText || '').trim().slice(0, 140).replace(/\n+/g, ' '); break; }
  }

  // 按优先级找要点的按钮（都在智联 job-apply widget 的弹层里）
  const sels = [
    ['.a-job-apply-resume-selection-panel__deliver', '选简历→立即申请'],
    ['.a-attachment-select__action-btn__delivery', '选附件简历→投递简历'],
    ['.a-job-apply-invite-code-panel__confirm-btn', '推荐码→确定'],
    ['.a-job-apply-block-panel__primary', '确定投递'],
    ['.a-job-apply-success-message-panel__title', ''],
  ];
  let target = null, desc = '';
  for (const [s, d] of sels) {
    if (!d) continue;
    const el = document.querySelector(s);
    if (el && vis(el)) { target = el; desc = d + ':' + (el.innerText || '').trim(); break; }
  }
  if (!target) {
    // 推荐码弹窗：优先「跳过」
    for (const el of document.querySelectorAll('.a-job-apply-workflow a, .a-job-apply-workflow button, .a-job-apply-workflow span, .a-job-apply-workflow div')) {
      if ((el.innerText || '').trim() === '跳过' && vis(el)) { target = el; desc = '推荐码→跳过'; break; }
    }
  }
  if (!target) {
    // 通用兜底：可见弹层里的确认/投递按钮
    const re = /^(确认投递|确定投递|确认|确定|立即申请|投递简历|继续投递|确认并投递|投递|同意并投递)$/;
    const scopes = [...document.querySelectorAll('.a-job-apply-workflow, [class*=dialog], [class*=modal], [role=dialog]')].filter(vis);
    for (const sc of scopes) {
      if (sc.classList && sc.classList.contains('deliver-greeting-modal')) continue;
      for (const el of sc.querySelectorAll('button, a, [role=button]')) {
        const t = (el.innerText || '').trim();
        if (re.test(t) && vis(el)) { target = el; desc = '弹窗:' + t; break; }
      }
      if (target) break;
    }
  }
  let tpos = null;
  if (target) {
    target.scrollIntoView({block: 'center', inline: 'center'});
    const r = target.getBoundingClientRect();
    tpos = {x: r.x + r.width / 2, y: r.y + r.height / 2};
  }
  return {
    success, modalVisible,
    modalText: modalVisible ? (dm.innerText || '').trim().replace(/\n+/g, ' ').slice(0, 120) : '',
    btnText, errText, target: tpos ? Object.assign(tpos, {desc}) : null,
  };
})()
"""

CHAT_TA_READY_JS = "!!document.querySelector('textarea.im-sender__input')"


def load_config() -> dict:
    return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))


def _nonzero(v) -> bool:
    return v not in (0, None, "", "0", False)


def applied_signals(detail: dict) -> list[str]:
    """详情页上“已投递/已沟通过”的信号。返回命中的信号列表（空 = 没投过）。"""
    st = detail.get("state") or {}
    btn = (detail.get("apply_btn") or "").strip()
    sig: list[str] = []
    if "已投递" in btn or "已申请" in btn or "继续沟通" in btn:
        sig.append(f"按钮={btn}")
    if st.get("hasApplied"):
        sig.append("hasAppliedPosition=true")
    if _nonzero(st.get("deliveryState")):
        sig.append(f"deliveryState={st.get('deliveryState')}")
    if _nonzero(st.get("deliveredPreviously")):
        sig.append(f"deliveredPreviously={st.get('deliveredPreviously')}")
    return sig


def build_merged(job: dict, detail: dict) -> dict:
    """用详情页信息（优先结构化 state，其次页面文本）覆盖卡片字段，供 rules 复核。"""
    st = detail.get("state") or {}
    salary_raw = (st.get("salary") or "").strip() or (detail.get("text_salary") or "").strip() \
        or (job.get("salary_raw") or job.get("salary_text") or "")
    salary_text = normalize_salary(salary_raw)

    loc = " ".join(x for x in [st.get("city"), st.get("district")] if x).strip() or job.get("location") or ""

    posted = (st.get("updateText") or "").strip()
    if not posted:
        pt = (st.get("publishTime") or "").strip()
        posted = pt[:10] if pt else ""
    if not posted:
        posted = (detail.get("text_posted") or "").strip() or job.get("posted_text") or ""

    active = (st.get("hrOnline") or "").strip()
    if not active:
        for a in st.get("activity") or []:
            if any(k in str(a) for k in ("活跃", "在线", "回复")):
                active = str(a)
                break
    if not active:
        active = (st.get("lastOnlineText") or "").strip() or detail.get("text_active") or job.get("active_text") or ""

    company = (st.get("company") or job.get("company") or "").strip()
    labels = st.get("labels") or []
    proxy = (st.get("proxyName") or "").strip()
    is_headhunter = bool(
        job.get("is_headhunter")
        or "猎头" in company
        or any("代招" in l for l in labels)
        or proxy
        or st.get("rpoProxy")
    )

    merged = dict(job)
    merged.update({
        "title": (st.get("name") or job.get("title") or "").strip(),
        "company": company,
        "location": loc,
        "exp": st.get("exp") or job.get("exp") or "",
        "edu": st.get("edu") or job.get("edu") or "",
        "salary_raw": salary_raw,
        "salary_text": salary_text,
        "jd_text": (st.get("description") or detail.get("text_jd") or job.get("jd_text") or "").strip(),
        "company_text": (detail.get("company_text") or job.get("company_text") or "").strip(),
        "recruiter_text": " ".join(x for x in (proxy, (detail.get("publisher_seg") or "")) if x).strip(),
        "extra_info": detail.get("extra_info", ""),
        "posted_text": posted,
        "active_text": active,
        "is_headhunter": is_headhunter,
        "is_headhunter_detail": bool(detail.get("is_headhunter_detail")),
    })
    return merged


def send_ai_note(c, text: str) -> bool:
    """在智联 IM 会话页（i.zhaopin.com/im）输入并发送一条文字消息。

    输入框 textarea.im-sender__input；发送按钮 button.im-sender__send-btn（无内容时 disabled）。
    """
    if not text:
        return False
    try:
        focused = c.js(
            """(() => {
                 const ta = document.querySelector('textarea.im-sender__input');
                 if (!ta) return false;
                 const r = ta.getBoundingClientRect();
                 if (r.width === 0 || r.height === 0) return false;
                 ta.focus();
                 ta.select();
                 return true;
               })()"""
        )
        if not focused:
            return False
        c.cmd("Input.insertText", {"text": text})
        waits.sleep(0.9)
        pos = c.js(
            """(() => {
                 const btn = document.querySelector('button.im-sender__send-btn');
                 if (!btn) return null;
                 const r = btn.getBoundingClientRect();
                 if (r.width === 0 || r.height === 0) return null;
                 if (btn.disabled || /disabled/.test(String(btn.className || ''))) return null;
                 return {x: r.x + r.width / 2, y: r.y + r.height / 2};
               })()"""
        )
        if not pos:
            return False
        c.mouse_click(pos["x"], pos["y"])
        waits.sleep(1.8)
        return text[:12] in c.body_text()
    except Exception:  # noqa: BLE001
        return False


def open_chat_and_send(c, msg: str) -> bool:
    """投递成功后：点「已向对方发送简历和打招呼语」弹窗里的「继续沟通」→ 进入 IM 会话页 → 发 AI 说明。"""
    # 弹窗可能比「投递成功」toast 晚一点出现，先等一下
    c.wait_for(
        """(() => {
             const dm = document.querySelector('.deliver-greeting-modal');
             if (!dm) return false;
             const r = dm.getBoundingClientRect();
             return r.width > 0 && r.height > 0 && !!dm.querySelector('.deliver-greeting-modal__btn--primary');
           })()""",
        timeout=5,
    )
    pos = c.js(
        """(() => {
             const dm = document.querySelector('.deliver-greeting-modal');
             if (!dm) return null;
             const r0 = dm.getBoundingClientRect();
             if (r0.width === 0 || r0.height === 0) return null;
             const b = dm.querySelector('.deliver-greeting-modal__btn--primary');
             if (!b) return null;
             const r = b.getBoundingClientRect();
             if (r.width === 0 || r.height === 0) return null;
             return {x: r.x + r.width / 2, y: r.y + r.height / 2, text: (b.innerText || '').trim()};
           })()"""
    )
    if not pos:
        return False
    c.mouse_click(pos["x"], pos["y"])
    if not c.wait_for(CHAT_TA_READY_JS, timeout=15):
        return False
    waits.sleep(1.5)
    return send_ai_note(c, msg)


def salary_prerank(job: dict, rules_cfg: dict) -> int:
    """用列表页的薪资先排序（仅影响处理顺序，能不能投仍由详情页 rules.evaluate 决定）。

    列表页 salary60 基本都带「·13薪/·14薪」标注，先挑「13 薪及以上且下限达标」的岗位，
    避免把详情页打开次数浪费在明显不满足薪资要求的岗位上。
    """
    text = job.get("salary_text") or ""
    smin, _smax = rules.parse_salary(text)
    months = rules.parse_months(text)
    need_m = rules_cfg.get("require_months") or 0
    exp_min = rules_cfg.get("salary_min_k", 0)
    loc = job.get("location") or ""
    for e in rules_cfg.get("expectations", []):
        names = [e.get("city", "")] + list(e.get("aliases", []))
        if any(n and n in loc for n in names):
            exp_min = e.get("salary_min_k", exp_min)
            break
    ok_salary = smin is not None and smin >= exp_min and (not need_m or (months or 0) >= need_m)
    return 1 if ok_salary else 0


def click_apply_and_confirm(c, res: dict) -> dict:
    """--submit：点「立即投递」→ 处理确认弹窗 → 等到投递成功信号。返回 {success, modalText, steps, errText}。"""
    # 清掉可能盖住按钮的新手引导遮罩（如 im-message-entry-guide__mask）
    try:
        c.js(
            """(() => {
                 for (const el of document.querySelectorAll('[class*=message-entry-guide], [class*=guide-mask], [class*=guide__mask]')) el.remove();
                 return true;
               })()"""
        )
    except Exception:  # noqa: BLE001
        pass
    pos = c.js(
        """(() => {
             const b = document.querySelector('.summary-planes__action button, .summary-plane__action button')
               || [...document.querySelectorAll('button')].find(x => (x.innerText || '').trim() === '立即投递');
             if (!b) return null;
             const t = (b.innerText || '').trim();
             if (t !== '立即投递' && t !== '同意并投递') return null;
             b.scrollIntoView({block: 'center', inline: 'center'});
             const r = b.getBoundingClientRect();
             if (r.width === 0 || r.height === 0) return null;
             return {x: r.x + r.width / 2, y: r.y + r.height / 2, text: t};
           })()"""
    )
    if not pos:
        return {"success": False, "errText": "no_apply_button", "steps": []}
    c.mouse_click(pos["x"], pos["y"])
    waits.sleep(1.5)

    steps: list[str] = []
    clicked = 0
    deadline = time.time() + 16
    last = {}
    while time.time() < deadline:
        last = c.js(APPLY_POLL_JS) or {}
        if last.get("success"):
            return {"success": True, "modalText": last.get("modalText", ""), "btnText": last.get("btnText", ""),
                    "steps": steps, "errText": ""}
        tgt = last.get("target")
        if tgt and clicked < 4:
            steps.append(tgt.get("desc") or "click")
            c.mouse_click(tgt["x"], tgt["y"])
            clicked += 1
            waits.sleep(1.5)
            continue
        if last.get("errText") and not tgt:
            return {"success": False, "errText": last.get("errText", ""), "steps": steps, "modalText": ""}
        waits.sleep(1.0)
    return {"success": False, "errText": last.get("errText") or "timeout_waiting_success", "steps": steps,
            "modalText": last.get("modalText", "")}


def process_job(c, job: dict, cfg: dict, submit: bool) -> dict:
    jid = job["job_id"]
    res: dict = {
        "job_id": jid, "title": job.get("title"), "company": job.get("company"),
        "location": job.get("location"), "url": job.get("url"), "score": job.get("score"),
    }

    # 1) 打开详情页，解析
    c.goto(job["url"], wait=3.0)
    c.wait_for("document.body && document.body.innerText.length > 300", timeout=15)
    detail = c.js(DETAIL_JS) or {}
    st = detail.get("state") or {}
    res["detail_head"] = detail.get("head", "")
    res["apply_btn"] = detail.get("apply_btn", "")
    res["posted_text"] = detail.get("text_posted", "")
    res["active_text"] = detail.get("text_active", "")
    res["publisher_seg"] = detail.get("publisher_seg", "")
    res["detail_flags"] = {
        "hasAppliedPosition": st.get("hasApplied"),
        "deliveryState": st.get("deliveryState"),
        "deliveredPreviously": st.get("deliveredPreviously"),
        "imChatStatus": st.get("imChatStatus"),
        "imChatStatusForChatBeforeDelivery": st.get("imChatStatusForChatBeforeDelivery"),
        "deliveryType": st.get("deliveryType"),
        "hrOnlineState": st.get("hrOnline"),
    }

    # 2) 已投递 / 已沟通过 → 不占名额
    sig = applied_signals(detail)
    if sig:
        res["applied_signal"] = sig
        res["status"] = "already_applied"
        return res

    # 3) 详情级规则 + 简历匹配复核
    merged = build_merged(job, detail)
    ev = rules.evaluate(merged, cfg.get("rules"))
    fit = rules.resume_fit(merged, cfg.get("resume_fit"))
    res["salary_text"] = merged.get("salary_text", "")
    res["salary_raw"] = merged.get("salary_raw", "")
    res["location"] = merged.get("location", "")
    res["posted_text"] = merged.get("posted_text", "")
    res["active_text"] = merged.get("active_text", "")
    res["detail_verdict"] = ev["verdict"]
    res["fit"] = fit["fit"]
    res["fit_positive"] = fit["positive"]
    res["fit_mismatch"] = fit["mismatch"]
    res["tags"] = ev["tags"] + ([f"简历命中:{'/'.join(fit['positive'][:4])}"] if fit["positive"] else [])
    res["detail_reasons"] = (
        ev["exclude_reasons"] + ev["warn_reasons"] + (fit["reasons"] if fit["fit"] != "ok" else [])
    )
    if ev["verdict"] == "exclude":
        res["status"] = "skipped_by_detail_rules"
        return res
    if fit["fit"] == "exclude":
        res["status"] = "skipped_by_resume_fit"
        return res

    # 4) 演练到此为止：不点任何投递按钮
    if not submit:
        res["status"] = "dry_run_ready"
        return res

    # 5) 真实投递：点「立即投递」+ 处理弹窗
    out = click_apply_and_confirm(c, res)
    res["apply_steps"] = out.get("steps", [])
    res["success_modal"] = out.get("modalText", "")
    res["after_click_btn"] = out.get("btnText", "")
    c.screenshot(core.SCREEN_DIR / f"zhaopin_{jid}_after_apply.png")
    if not out.get("success"):
        res["status"] = "error_apply_failed"
        res["error"] = (out.get("errText") or "")[:200]
        return res

    # 6) 发 AI 投递说明：弹窗「继续沟通」→ IM 会话页 → 输入发送
    note_ok = False
    note_tpl = (cfg.get("apply") or {}).get("ai_note", "")
    if note_tpl:
        msg = note_tpl.replace("{title}", (merged.get("title") or "").strip()).replace(
            "{company}", (merged.get("company") or "").strip()
        )
        try:
            note_ok = open_chat_and_send(c, msg)
        except Exception:  # noqa: BLE001
            note_ok = False
        c.screenshot(core.SCREEN_DIR / f"zhaopin_{jid}_chat.png")
    res["note_sent"] = note_ok

    # 7) 重新打开详情页核对：按钮变「已投递」/ hasAppliedPosition=true / deliveryState
    waits.sleep(1.5)
    try:
        c.goto(job["url"], wait=3.0)
        c.wait_for("document.body && document.body.innerText.length > 300", timeout=15)
        again = c.js(DETAIL_JS) or {}
        sig_after = applied_signals(again)
        res["after_btn"] = again.get("apply_btn", "")
        res["after_signals"] = sig_after
        res["verified"] = bool(sig_after)
    except Exception as exc:  # noqa: BLE001
        res["after_signals"] = []
        res["verified"] = False
        res["verify_error"] = str(exc)[:150]
    res["status"] = "submitted" if res.get("verified") else "submitted_unverified"
    return res


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None, help="本次最多处理几个岗位（默认用 config.apply.daily_limit）")
    parser.add_argument("--submit", action="store_true", help="真正点击「立即投递」；不加则只演练")
    parser.add_argument("--warn", action="store_true", help="允许处理「待定」岗位（默认只处理可投）")
    parser.add_argument("--job", action="append", default=None, help="只处理指定 job_id（number），可重复")
    parser.add_argument("--max-attempts", type=int, default=None,
                        help="最多打开多少个详情页（默认 min(limit*15, 60)；被规则筛掉/已投过的不占 limit 名额）")
    parser.add_argument("--ignore-daily-cap", action="store_true", help="忽略每日投递上限")
    args = parser.parse_args()

    cfg = load_config()
    apply_cfg = cfg.get("apply", {})
    daily_limit = int(apply_cfg.get("daily_limit", 15))
    requested = args.limit if args.limit is not None else daily_limit
    if args.ignore_daily_cap or not args.submit:
        limit = requested
    else:
        limit, used_today, remain = core.effective_limit("zhaopin", requested, daily_limit)
        print(f"[INFO] 每日上限 {daily_limit}：今日已投 {used_today} 个，今日剩余 {remain} 个；本次最多 {limit} 个")
        if limit <= 0:
            print("[STOP] 智联招聘今日投递已达每日上限，跳过本次（--ignore-daily-cap 可忽略）")
            return 0
    cache_days = int((cfg.get("rules") or {}).get("rejected_cache_days", 7))
    max_attempts = args.max_attempts if args.max_attempts is not None else min(max(limit * 15, 15), 60)

    if not JOBS_FILE.exists():
        print("没有 data/jobs_zhaopin.json，请先运行 zhaopin_search.py")
        return 1
    payload = json.loads(JOBS_FILE.read_text(encoding="utf-8"))
    jobs = payload.get("jobs", [])

    apps = core.load_applications()
    apps.setdefault("applied", {})
    apps.setdefault("log", [])

    allowed_verdicts = {"ok", "warn"} if args.warn else {"ok"}
    already = {
        k.split(":", 1)[-1] for k, v in apps["applied"].items()
        if k.startswith("zhaopin:") and isinstance(v, dict) and v.get("status") == "submitted"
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
    rules_cfg = cfg.get("rules") or {}

    # 按岗位新旧排序（新发布的排前面），同一天再按薪资预排 / 相关度分数
    def _fresh_days(j: dict) -> int:
        d = rules.parse_days(j.get("posted_text") or "")
        return d if d is not None else 9999

    cands.sort(key=lambda j: (_fresh_days(j), -salary_prerank(j, rules_cfg), -(j.get("score") or 0)))
    if not cands:
        print("没有可处理的候选岗位。")
        return 0

    print(f"[INFO] 候选 {len(cands)} 个；本次目标 {limit} 个（最多打开 {max_attempts} 个详情页）；"
          f"模式：{'真实投递' if args.submit else '演练（不点击投递）'}")

    # 不占名额的状态：被规则/简历匹配筛掉、详情页显示已投递/已沟通
    no_quota = {"skipped_by_detail_rules", "skipped_by_resume_fit", "already_applied", "contacted_before"}

    c = core.Chrome("zhaopin")
    try:
        submitted: list[str] = []
        processed = 0
        attempted = 0
        cooldown = False
        tally: Counter = Counter()
        for job in cands:
            if processed >= limit or attempted >= max_attempts:
                break
            if not args.job:
                cached = job_cache.is_rejected("zhaopin", job, cache_days)
                if cached:
                    print(f"[跳过缓存] {job['job_id']} | {job.get('title')} | {job.get('company')} -> skipped_cached_rejection | {cached[:120]}")
                    continue
            if cooldown and args.submit:
                delay = waits.apply_delay()
                print(f"[INFO] 等待 {delay:.0f} 秒…")
                waits.sleep_raw(delay)
                cooldown = False
            attempted += 1
            try:
                res = process_job(c, job, cfg, submit=args.submit)
            except Exception as exc:  # noqa: BLE001
                res = {"job_id": job["job_id"], "title": job.get("title"), "company": job.get("company"),
                       "url": job.get("url"), "status": "error_exception", "error": str(exc)[:200]}

            res["ts"] = datetime.now().isoformat(timespec="seconds")
            res["mode"] = "submit" if args.submit else "dry_run"
            if str(res.get("status", "")).startswith(("error_", "blocked")):
                import skill_health
                skill_health.note("智联招聘", f"投递流程异常（{res.get('status')}）", res.get("error") or res.get("detail_head") or "")
            apps["log"].append(core.slim_log_entry(res))
            tally[res["status"]] += 1
            reasons = res.get("detail_reasons") or []
            extra = ""
            if res["status"] == "already_applied":
                extra = f" | 已投递信号: {', '.join(res.get('applied_signal') or [])}"
            elif reasons:
                extra = f" | {'；'.join(reasons)}" if res["status"].startswith("skipped") else f" | 提示: {'；'.join(reasons)}"
            print(f"[{processed + 1}/{limit}] {job['job_id']} | {job.get('title')} | {job.get('company')} | "
                  f"{res.get('salary_text') or job.get('salary_text') or '薪资未标'} -> {res['status']}{extra}")

            if res["status"] in no_quota:
                if not args.job and res["status"] in ("skipped_by_detail_rules", "skipped_by_resume_fit"):
                    job_cache.mark_rejected("zhaopin", job, res.get("detail_reasons") or res["status"], cache_days)
                core.save_applications(apps)
                continue
            processed += 1
            cooldown = True

            if res["status"] in ("submitted", "submitted_unverified"):
                submitted.append(job["job_id"])
                apps["applied"][f"zhaopin:{job['job_id']}"] = {
                    "job_id": job["job_id"], "title": job.get("title"), "company": job.get("company"),
                    "location": res.get("location") or job.get("location"),
                    "salary": res.get("salary_text") or job.get("salary_text"),
                    "url": job.get("url"), "status": "submitted", "submitted_at": res["ts"],
                    "verified": bool(res.get("verified")),
                    "note_sent": bool(res.get("note_sent", False)),
                }
            core.save_applications(apps)

        if submitted:
            ok_cnt = sum(1 for j in submitted if apps["applied"].get(f"zhaopin:{j}", {}).get("verified"))
            note_cnt = sum(1 for j in submitted if apps["applied"].get(f"zhaopin:{j}", {}).get("note_sent"))
            print(f"[OK] 已投递 {len(submitted)} 个：详情页核对到「已投递」{ok_cnt} 个；AI 说明发送成功 {note_cnt} 个")
        summary = "｜".join(f"{k} {v}" for k, v in tally.most_common())
        print(f"[OK] 本次打开 {attempted} 个详情页，结果统计：{summary}")
        return 0
    finally:
        c.close()


if __name__ == "__main__":
    raise SystemExit(main())
