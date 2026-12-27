# -*- coding: utf-8 -*-
"""处理对方的沟通：索要简历 → 发简历（每岗位只投一次）；单纯聊天 → 回复自动回复语（每岗位只回一次）。

运行时机：每次投递任务开始时（auto_run.py 第 0.5 步 / SKILL 第 0.5 步）——
处理「上一轮投递之后」的沟通：查询已投递岗位对应的会话，看对方（HR/猎头）在我方最后一条消息之后
发了什么（用户 2026-12-27 确认的规则）：
  - 对方在索要简历（如「方便发一份你的简历吗」/ 智联的索要简历卡片）→ 直接投递简历；
    同一岗位从头到尾只投递一次（之后对方再要也不重复发，也不再回自动回复语）
  - 对方只是聊天（不是索要简历）→ 回复 config.json → apply.auto_reply 的自动回复文案；
    同一岗位从头到尾只回复一次

- 范围：只处理 data/applications.json 里 status=submitted 的已投递岗位（= 已沟通过的岗位），
  且沟通（投递）时间 submitted_at 在最近 14 天内的岗位；超过 14 天前沟通的不再检查对方是否回复（--days 可调，0=不限）
- 去重：只看「对方在我方最后一条消息之后」的留言；同一岗位 简历/自动回复 各只做一次
  （data/resume_requests.json：handled=简历已发、replied=自动回复已发，键=平台:job_id；log 历史）
- 默认演练（只检测不发送）；加 --submit 才真正发送
- 前程无忧：网页端没有文字聊天入口，跳过

用法:
  .venv\\Scripts\\python.exe -X utf8 send_resumes.py                    # 演练（全部平台）
  .venv\\Scripts\\python.exe -X utf8 send_resumes.py --submit           # 真实发送（全部平台）
  .venv\\Scripts\\python.exe -X utf8 send_resumes.py --platform boss --submit
  .venv\\Scripts\\python.exe -X utf8 send_resumes.py --job <job_id> --submit
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import time
from datetime import datetime

import core
import skill_health

STATE_FILE = core.DATA_DIR / "resume_requests.json"
CONFIG_FILE = core.ROOT / "config.json"
PLATFORM_NAMES = {"liepin": "猎聘", "boss": "BOSS直聘", "zhaopin": "智联招聘", "job51": "前程无忧"}
DEFAULT_PLATFORMS = ["liepin", "boss", "zhaopin"]

# ---------------------------------------------------------------- 简历索要识别

# 明确「不是索要」的说法（收到简历/简历不合适/不用发）
RESUME_NOT_REQUEST = [
    r"(不用|不需要|无需|不必|不要|先不|暂不|别)\s*(再)?\s*(发|传|提供|给)?\s*.{0,4}简历",
    r"简历.{0,6}(不合适|不符合|不匹配|未通过|不通过|已收到|收到|已看|看过|已阅|已查看|已过|已转|已推荐)",
    r"(已收到|收到)(了)?(你的|您的)?简历",
    r"(不要|别)(再)?(发|投)简历",
]
RESUME_NOT_REQUEST_RE = [re.compile(p) for p in RESUME_NOT_REQUEST]

# 「索要简历」的说法
RESUME_REQUEST = [
    # 发/给/提供/传… + 简历
    r"(发|发送|发一下|发下|发一份|发份|发个|发我|发过来|给|给我|给一下|提供|提供一下|传|传一下|传下|上传|分享|丢|扔|递|带|附)\s*.{0,8}(简历|履历|resume|cv)",
    # 简历… + 发/给/提供/看看…
    r"(简历|履历|resume|cv)\s*.{0,8}(发|给|提供|传|过来|拿来|看看|看下|看一下|发我|发一下|发一份|发份|方便|呢|呗|来一份)",
    # 要/需要/想要/求/能否/方便/麻烦… + 简历
    r"(要|需要|想要|求|索取|看下|看看|看一下|能否|能不能|可以|方便|麻烦|有没有|有)\s*.{0,8}(一份|份|下|你的|您的|我的)?\s*(简历|履历|resume|cv)",
    # 英文
    r"(send|share|provide|attach|forward|email|need|want|request)\b.{0,24}\b(resume|cv)\b",
    r"\b(resume|cv)\b.{0,16}\b(send|share|provide|attach|forward|email|please)\b",
]
RESUME_REQUEST_RE = [re.compile(p, re.I) for p in RESUME_REQUEST]

SYSTEM_PREVIEWS = (
    "不支持此消息查看", "您可以修改打招呼语", "我们为您生成了合适的打招呼语", "[优先沟通]",
    "求职过程中如遇", "在线简历",
)
OUR_PREVIEW_TAGS = ("[送达]", "[已读]", "[未读]")


def is_resume_request(text: str) -> bool:
    """判断一段对方发来的文字是不是在索要简历。"""
    t = (text or "").strip()
    if not t or "简历" not in t and "履历" not in t.lower() and "resume" not in t.lower() and "cv" not in t.lower():
        return False
    # 我方固定话术（AI 投递说明 / 默认打招呼语 / 发简历附言）绝不算对方索要
    if "AI 投递" in t or "简历自动投递" in t or "这是我的简历" in t or "我对这份工作非常感兴趣" in t:
        return False
    for rx in RESUME_NOT_REQUEST_RE:
        if rx.search(t):
            return False
    for rx in RESUME_REQUEST_RE:
        if rx.search(t):
            return True
    return False


# ---------------------------------------------------------------- 自动回复文案（config.json）

def load_config() -> dict:
    try:
        return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def build_auto_reply(cfg: dict | None = None) -> str:
    """拼出自动回复文案：config.json → apply.auto_reply。

    text 是正文；github_text 是带 {url} 的 GitHub 句子，github_url 没填（还没上传 GitHub）时自动省略该句。
    enabled=false 时不自动回复（只保留索要简历→发简历）。
    """
    cfg = cfg if cfg is not None else load_config()
    ar = ((cfg.get("apply") or {}).get("auto_reply")) or {}
    if not ar.get("enabled", True):
        return ""
    text = (ar.get("text") or "").strip()
    url = (ar.get("github_url") or "").strip()
    gtxt = (ar.get("github_text") or "").strip()
    if url and gtxt:
        part = gtxt.replace("{url}", url)
        text = (text + part) if text else part
    return text


# ---------------------------------------------------------------- 去重 + 动作执行

def _check_prev(state: dict, key: str) -> tuple[bool, bool]:
    """返回 (resume_done, reply_done)：这个会话（已投递岗位）是否已经发过简历 / 已回复过自动回复语。

    规则（用户 2026-12-27 确认）：同一个岗位从头到尾——简历只投递一次、自动回复语只回复一次。
    """
    h = (state.get("handled") or {}).get(key)
    r = (state.get("replied") or {}).get(key)
    resume_done = bool(h and str(h.get("status", "")).startswith("sent"))
    reply_done = bool(r and str(r.get("status", "")).startswith("sent"))
    return resume_done, reply_done


def decide_actions(resume_done: bool, reply_done: bool, is_request: bool, reply_text: str) -> tuple[bool, bool]:
    """按用户规则决定本次动作（返回 need_resume, need_reply）：

    - 对方在索要简历 → 只发简历（同一会话从头到尾只投递一次；不再发自动回复语）
    - 对方只是聊天（不是索要简历）→ 只回复自动回复语（同一会话从头到尾只回复一次）
    """
    if is_request:
        return (not resume_done), False
    return False, bool(reply_text) and not reply_done


def _fmt_actions(acts: dict) -> str:
    parts = []
    r = acts.get("resume") or {}
    rs = str(r.get("status") or "")
    if rs == "dry_run_ready":
        parts.append("将发送简历")
    elif rs.startswith("sent"):
        parts.append("简历已发送")
    elif rs in ("failed", "partial"):
        parts.append(f"简历发送失败（{r.get('detail', '')}）")
    q = acts.get("reply") or {}
    qs = str(q.get("status") or "")
    if qs == "dry_run_ready":
        parts.append("将发送自动回复")
    elif qs.startswith("sent"):
        parts.append("自动回复已发送")
    elif qs == "failed":
        parts.append(f"自动回复失败（{q.get('detail', '')}）")
    return "，".join(parts) or "无动作"


def _process_actions(base: dict, state: dict, submit: bool,
                     need_resume: bool, has_resume: bool, need_reply: bool,
                     send_resume_fn, send_text_fn, reply_text: str) -> dict:
    """演练/真实执行一组动作（发简历 + 自动回复），写状态和日志，返回记录。"""
    key, sig, ts = base["key"], base["sig"], base["ts"]
    acts: dict = {
        "resume": ({"status": "dry_run_ready"} if not submit else {"status": "pending"}) if need_resume
        else {"status": "already_handled" if has_resume else "not_needed"},
        "reply": ({"status": "dry_run_ready"} if not submit else {"status": "pending"}) if need_reply
        else {"status": "already_handled" if reply_text else "disabled"},
    }
    if not submit:
        res = {**base, "actions": acts, "status": "dry_run_ready"}
        _record(state, res)
        return res
    if acts["resume"]["status"] == "pending":
        status, detail = send_resume_fn()
        acts["resume"] = {"status": status, "detail": detail}
        if str(status).startswith("sent"):
            state["handled"][key] = {"sig": sig, "at": ts, "status": status,
                                     "text": (base.get("request_text") or "")[:120]}
            _mark_applied_field(key, resume_sent_at=ts, resume_sent_to_request=True)
    if acts["reply"]["status"] == "pending":
        ok = bool(send_text_fn(reply_text))
        acts["reply"] = {"status": "sent" if ok else "failed",
                         "detail": "已发送自动回复" if ok else "自动回复发送失败"}
        if ok:
            state["replied"][key] = {"sig": sig, "at": ts, "status": "sent", "text": reply_text[:120]}
            _mark_applied_field(key, auto_reply_at=ts)
    sts = [a["status"] for a in acts.values() if a["status"] not in ("already_handled", "not_needed", "disabled")]
    if sts and all(str(s).startswith("sent") for s in sts):
        status = "sent"
    elif any(str(s).startswith("sent") for s in sts):
        status = "partial"
    else:
        status = "failed"
    res = {**base, "actions": acts, "status": status}
    _record(state, res)
    return res


# ---------------------------------------------------------------- 通用小工具

def norm(s: str) -> str:
    return re.sub(r"[\s（）()【】\[\]·\-/|:：,，。.、_~～!！?？\"'“”‘’]+", "", (s or "")).lower()


def company_match(a: str, b: str) -> bool:
    na, nb = norm(a), norm(b)
    if len(na) < 3 or len(nb) < 3:
        return False
    if na in nb or nb in na:
        return True
    # 列表页公司名常被截断（如「杭州金智云联网络科技」vs「...有限公司」）
    k = 0
    while k < min(len(na), len(nb)) and na[k] == nb[k]:
        k += 1
    return k >= 6


def match_applied(recs: list[dict], text: str) -> dict | None:
    """从一段会话标题/岗位信息里匹配出 applications.json 的已投递记录。

    要求足够具体，避免「前端工程师」这种通用岗位名误配到别的会话：
      命中 公司名（含截断的前缀匹配） 或 岗位名 + 薪资 同时命中；优先更具体的。
    """
    nt = norm(text)
    if not nt:
        return None
    best = None  # (score_tuple, rec)
    for r in recs:
        t = norm(r.get("title") or "")
        comp = norm(r.get("company") or "")
        sal = norm(r.get("salary") or "")
        title_hit = len(t) >= 4 and t in nt
        comp_hit = len(comp) >= 4 and (comp in nt or (len(nt) >= 6 and nt in comp))
        sal_hit = len(sal) >= 4 and sal in nt
        if not (comp_hit or (title_hit and sal_hit)):
            # 公司名被截断（如列表页「杭州金智云联网络科技」）也认
            comp_hit = any(company_match(r.get("company"), seg) for seg in [text] if seg)
            if not (comp_hit or (title_hit and sal_hit)):
                continue
        score = (1 if comp_hit else 0, 1 if (title_hit and sal_hit) else 0, len(t) if title_hit else 0)
        if best is None or score > best[0]:
            best = (score, r)
    return best[1] if best else None


def _sig(msgs: list[dict]) -> str:
    """同一段对方留言的签名（用于去重）。"""
    parts = []
    for m in msgs:
        parts.append(f"{m.get('mid') or ''}:{m.get('text') or m.get('all') or ''}")
    return hashlib.sha1("||".join(parts).encode("utf-8")).hexdigest()[:16]


def _center(c, expr: str):
    return c.js(expr)


# ---------------------------------------------------------------- 状态文件

def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            d = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            d.setdefault("handled", {})
            d.setdefault("replied", {})
            d.setdefault("log", [])
            return d
        except Exception:  # noqa: BLE001
            pass
    return {"updated_at": "", "handled": {}, "replied": {}, "log": []}


def save_state(state: dict) -> None:
    state["updated_at"] = datetime.now().isoformat(timespec="seconds")
    state["log"] = state.get("log", [])[-500:]
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def _record(state: dict, res: dict) -> None:
    state["log"].append(res)
    save_state(state)


# ================================================================ BOSS直聘

BOSS_CHAT_URL = "https://www.zhipin.com/web/geek/chat"

BOSS_LIST_JS = r"""
(() => [...document.querySelectorAll('.user-list li')].map((li, idx) => {
  const nameEl = li.querySelector('.name-text');
  const spans = [...li.querySelectorAll('.name-box > span')].map(s => (s.innerText || '').trim()).filter(Boolean);
  const st = li.querySelector('.message-status');
  const lm = li.querySelector('.last-msg-text');
  const badge = li.querySelector('.notice-badge');
  return {
    idx,
    name: nameEl ? (nameEl.innerText || '').trim() : '',
    company: spans.length >= 2 ? spans[1] : '',
    role: spans.length >= 3 ? spans[2] : '',
    lastMsg: lm ? (lm.innerText || '').trim() : '',
    status: st ? (st.innerText || '').trim() : '',
    unread: badge ? (badge.innerText || '').trim() : '',
    time: (li.querySelector('.time') || {}).innerText || ''
  };
}))()
"""

BOSS_MSG_JS = r"""
(() => [...document.querySelectorAll('.chat-record .message-item')].map((m, i) => {
  const self = m.classList.contains('item-myself');
  const friend = m.classList.contains('item-friend');
  const system = m.classList.contains('item-system');
  const tc = m.querySelector('.text-content');
  return {
    i, mid: m.getAttribute('data-mid') || '', self, friend, system,
    text: tc ? (tc.innerText || '').trim() : '',
    all: (m.innerText || '').replace(/\n+/g, ' ').trim()
  };
}))()
"""

BOSS_POS_JS = "(document.querySelector('.chat-position-content')?.innerText || '').replace(/\\n+/g, ' ').trim()"


def _boss_click_item(c, idx: int) -> bool:
    expr = r"""(() => {
      const lis = [...document.querySelectorAll('.user-list li')];
      const li = lis[__IDX__];
      if (!li) return null;
      li.scrollIntoView({block: 'center'});
      const r = li.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) return null;
      return {x: r.x + Math.min(150, r.width / 2), y: r.y + r.height / 2};
    })()""".replace("__IDX__", str(int(idx)))
    pos = c.js(expr)
    if not pos:
        return False
    c.mouse_click(pos["x"], pos["y"])
    return True


def boss_send_resume(c) -> tuple[str, str]:
    """在已打开的 BOSS 会话里走「发简历 → 确定」。返回 (status, detail)。

    成功后 BOSS 会在对话里追加系统消息：「附件简历请求已发送」→「简历.pdf | 点击预览附件简历」→
    「对方已同意，您的附件简历已发送给对方」（item-system，不是 item-myself）。
    """
    before = c.js(BOSS_MSG_JS) or []
    n_before = len(before)

    pos = c.js(r"""(() => {
      const b = [...document.querySelectorAll('.toolbar-btn')].find(x => (x.innerText || '').includes('发简历'));
      if (!b) return {err: 'no_btn'};
      if (/unable/.test(String(b.className || ''))) return {err: 'locked', tip: b.getAttribute('aria-label') || ''};
      const r = b.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) return {err: 'invisible'};
      return {x: r.x + r.width / 2, y: r.y + r.height / 2};
    })()""")
    if not pos:
        return "failed", "找不到「发简历」按钮"
    if pos.get("err") == "no_btn":
        return "failed", "找不到「发简历」按钮（聊天工具栏结构可能变了）"
    if pos.get("err") == "locked":
        return "failed", f"「发简历」按钮不可用：{pos.get('tip') or '未解锁'}"
    if pos.get("err"):
        return "failed", "「发简历」按钮不可见"

    c.mouse_click(pos["x"], pos["y"])
    time.sleep(1.8)

    panel = c.js(r"""(() => {
      const vis = el => { if (!el) return false; const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
      const p = [...document.querySelectorAll('.panel-resume')].find(vis);
      const up = [...document.querySelectorAll('.upload-resume-dialog')].find(vis);
      return {
        panel: p ? (p.innerText || '').replace(/\n+/g, ' ').trim().slice(0, 200) : null,
        upload: up ? (up.innerText || '').replace(/\n+/g, ' ').trim().slice(0, 120) : null
      };
    })()""") or {}
    if panel.get("upload") and not panel.get("panel"):
        # 没有附件简历 → 平台弹上传框；关掉不操作
        c.cmd("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27})
        c.cmd("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27})
        return "failed", "账号未上传附件简历（弹出上传框），跳过"
    if not panel.get("panel"):
        return "failed", "点击「发简历」后没有出现确认弹窗"

    ok_pos = c.js(r"""(() => {
      const p = [...document.querySelectorAll('.panel-resume')].find(el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; });
      if (!p) return null;
      const b = p.querySelector('.btn-sure-v2') || [...p.querySelectorAll('span, button, div')].find(x => (x.innerText || '').trim() === '确定');
      if (!b) return null;
      const r = b.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) return null;
      return {x: r.x + r.width / 2, y: r.y + r.height / 2};
    })()""")
    if not ok_pos:
        return "failed", "确认弹窗里找不到「确定」按钮"
    c.mouse_click(ok_pos["x"], ok_pos["y"])
    time.sleep(3.0)

    deadline = time.time() + 10
    after = before
    while time.time() < deadline:
        after = c.js(BOSS_MSG_JS) or []
        new = after[n_before:]
        if any("简历" in (m.get("all") or "") or "已发送给对方" in (m.get("all") or "") for m in new):
            break
        if len(after) > n_before and any(m.get("self") or m.get("system") for m in new):
            time.sleep(1.0)
            break
        time.sleep(1.0)
    new = after[n_before:]
    if any(("已发送给对方" in (m.get("all") or "")) or ("点击预览附件简历" in (m.get("all") or "")) or
           ("简历" in (m.get("all") or "") and ("已发送" in (m.get("all") or "") or "已同意" in (m.get("all") or "")))
           for m in new):
        return "sent", "已发送简历（对话出现「附件简历已发送 / 简历.pdf / 对方已同意」消息）"
    if any("简历" in (m.get("all") or "") for m in new):
        return "sent", "已发送简历（对话新增简历相关消息）"
    if new and any(m.get("self") or m.get("system") for m in new):
        return "sent_unverified", "对话新增了消息（未识别到简历字样）"
    return "failed", "点击「确定」后对话里没有出现新消息"


def boss_send_text(c, text: str) -> bool:
    """在已打开的 BOSS 聊天页输入并发送一条文字消息（Enter 发送，不行再点「发送」按钮）。"""
    if not text:
        return False
    try:
        focused = c.js(r"""(() => {
          const el = document.querySelector('#chat-input, .chat-input[contenteditable="true"], textarea.input-area');
          if (!el) return false;
          const r = el.getBoundingClientRect();
          if (r.width === 0 || r.height === 0) return false;
          el.focus();
          if (el.isContentEditable) {
            const range = document.createRange();
            range.selectNodeContents(el);
            const sel = window.getSelection();
            sel.removeAllRanges();
            sel.addRange(range);
          } else if (el.select) { el.select(); }
          return true;
        })()""")
        if not focused:
            return False
        c.cmd("Input.insertText", {"text": text})
        time.sleep(0.8)
        c.cmd("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13, "text": "\r"})
        c.cmd("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13})
        time.sleep(1.8)
        if text[:12] in c.body_text():
            return True
        pos = c.js(r"""(() => {
          const els = [...document.querySelectorAll('button, div, span')];
          for (const el of els) {
            if ((el.innerText || '').trim() !== '发送') continue;
            if (/disabled|disable/.test(String(el.className || ''))) continue;
            const r = el.getBoundingClientRect();
            if (r.width === 0 || r.height === 0) continue;
            el.scrollIntoView({block: 'center', inline: 'center'});
            const r2 = el.getBoundingClientRect();
            return {x: r2.x + r2.width / 2, y: r2.y + r2.height / 2};
          }
          return null;
        })()""")
        if not pos:
            return False
        c.mouse_click(pos["x"], pos["y"])
        time.sleep(1.8)
        return text[:12] in c.body_text()
    except Exception:  # noqa: BLE001
        return False


def process_boss(recs: list[dict], submit: bool, only_jobs: set[str], state: dict, reply_text: str = "") -> list[dict]:
    results: list[dict] = []
    c = core.Chrome("boss", start_url=BOSS_CHAT_URL)
    try:
        try:
            c.cmd("Page.bringToFront")
        except Exception:  # noqa: BLE001
            pass
        c.wait_for("document.readyState === 'complete'", timeout=40)
        if not c.wait_for("document.querySelectorAll('.user-list li').length > 0", timeout=20):
            skill_health.note("BOSS直聘", "聊天页会话列表加载失败（.user-list li 为空）", c.url())
            return results
        time.sleep(2.0)
        convs = c.js(BOSS_LIST_JS) or []
        print(f"[resume][BOSS直聘] 会话 {len(convs)} 个，已投递记录 {len(recs)} 个")
        for cv in convs:
            last_is_mine = bool((cv.get("status") or "").strip()) or bool(cv.get("unread"))
            # 只处理「最后一条不是我方发的」会话（对方有回复）
            if last_is_mine:
                continue
            if not _boss_click_item(c, cv["idx"]):
                continue
            time.sleep(2.2)
            posi = c.js(BOSS_POS_JS) or ""
            rec = match_applied(recs, posi + " " + (cv.get("company") or ""))
            if not rec or (only_jobs and str(rec.get("job_id")) not in only_jobs):
                continue
            msgs = c.js(BOSS_MSG_JS) or []
            # 边界 = 我方最后一条消息之后（系统消息如「对方已同意，您的附件简历已发送给对方」不算边界；
            # 简历/自动回复各按「同一会话从头到尾只做一次」去重，不会重复发）
            last_mine = max([m["i"] for m in msgs if m.get("self")], default=-1)
            tail = [m for m in msgs if m.get("friend") and m["i"] > last_mine]
            # 对方真正发来的文字消息（推广卡片没有 .text-content，不算）
            any_msgs = [m for m in tail if (m.get("text") or "").strip()]
            if not any_msgs:
                continue
            req_msgs = [m for m in any_msgs if is_resume_request(m.get("text") or "")]
            sig = _sig(tail)
            key = f"boss:{rec.get('job_id')}"
            last_text = (any_msgs[-1].get("text") or "")[:200]
            base = {
                "ts": datetime.now().isoformat(timespec="seconds"), "platform": "boss", "key": key,
                "job_id": rec.get("job_id"), "title": rec.get("title"), "company": rec.get("company"),
                "hr": cv.get("name"), "conversation": cv.get("company") or cv.get("name"),
                "request_text": last_text, "sig": sig, "is_request": bool(req_msgs),
                "mode": "submit" if submit else "dry_run",
            }
            resume_done, reply_done = _check_prev(state, key)
            is_req = bool(req_msgs)
            need_resume, need_reply = decide_actions(resume_done, reply_done, is_req, reply_text)
            if not need_resume and not need_reply:
                why = "简历已投递过（只投一次）" if is_req else ("自动回复已发过（只回一次）" if reply_done else "无需处理")
                print(f"[resume][BOSS直聘] {rec.get('title')}｜{rec.get('company')}：{why} → 跳过（{last_text[:40]}）")
                continue
            res = _process_actions(
                base, state, submit, need_resume, is_req, need_reply,
                lambda: boss_send_resume(c), lambda t: boss_send_text(c, t), reply_text,
            )
            results.append(res)
            print(f"[resume][BOSS直聘] {rec.get('title')}｜{rec.get('company')}｜{cv.get('name')} → {res['status']}（{_fmt_actions(res['actions'])}）：{last_text[:60]}")
            if submit:
                time.sleep(2.5)
    finally:
        c.close()
    return results


# ================================================================ 猎聘

LIE_IM_HOME = "https://c.liepin.com/"

LIE_LIST_JS = r"""
(() => [...document.querySelectorAll('.im-ui-contact-list-item')].map((li, idx) => {
  const q = s => li.querySelector(s);
  let ext = {};
  try { ext = JSON.parse(decodeURIComponent(li.getAttribute('data-tlg-ext') || '%7B%7D')); } catch (e) {}
  const rs = q('.im-ui-message-read-status');
  return {
    idx,
    name: (q('.im-ui-contact-title-name')?.innerText || '').trim(),
    sub: (q('.im-ui-contact-title-sub')?.innerText || '').trim(),
    time: (q('.contact-time')?.innerText || '').trim(),
    msg: (q('.im-ui-last-message')?.innerText || '').trim(),
    mine: !!rs,
    toImid: ext.to_imid || ''
  };
}))()
"""

LIE_CHAT_JS = r"""
(() => {
  const cont = document.querySelector('.im-ui-chat-container');
  if (!cont) return null;
  const head = (cont.innerText || '').replace(/\n+/g, ' | ').slice(0, 500);
  const msgs = [...cont.querySelectorAll('.im-ui-message-item')].map((m, i) => {
    const body = m.querySelector('.im-ui-message-item-body');
    const cls = body ? String(body.className || '') : '';
    const self = cls.includes('im-ui-message-item-send');
    const recv = cls.includes('im-ui-message-item-receive');
    const txtEl = m.querySelector('.im-ui-txt-content');
    const card = m.querySelector('.im-ui-send-attachment-card');
    return {
      i, mid: m.getAttribute('data-mid') || '', self, recv,
      text: txtEl ? (txtEl.innerText || '').trim() : '',
      card: card ? (card.innerText || '').replace(/\n+/g, ' ').trim() : '',
      all: (m.innerText || '').replace(/\n+/g, ' ').trim()
    };
  });
  return {head, msgs, url: location.href};
})()
"""


def _liepin_open_im(c) -> bool:
    """打开猎聘「我的沟通」抽屉（联系人列表）。"""
    try:
        # 抽屉滑入动画依赖页面可见；标签页在后台时动画会卡在屏幕外 → 先置前
        c.cmd("Page.bringToFront")
    except Exception:  # noqa: BLE001
        pass
    for first in (True, False):
        if first:
            c.goto(LIE_IM_HOME, wait=2.5)
            c.wait_for("document.body && document.body.innerText.length > 200", timeout=15)
            time.sleep(1.5)
        if c.js("document.querySelectorAll('.im-ui-contact-list-item').length") > 0:
            return True
        pos = c.js(r"""(() => {
          const e = document.querySelector('.im-ui-basic-entry');
          if (!e) return null;
          const r = e.getBoundingClientRect();
          if (r.width === 0 || r.height === 0) return null;
          return {x: r.x + r.width / 2, y: r.y + r.height / 2};
        })()""")
        if pos:
            c.mouse_click(pos["x"], pos["y"])
            if c.wait_for("document.querySelectorAll('.im-ui-contact-list-item').length > 0", timeout=12):
                return True
        else:
            c.goto("https://www.liepin.com/", wait=2.5)
    return c.js("document.querySelectorAll('.im-ui-contact-list-item').length") > 0


def _liepin_click_contact(c, idx: int) -> bool:
    expr = r"""(() => {
      const li = [...document.querySelectorAll('.im-ui-contact-list-item')][__IDX__];
      if (!li) return null;
      li.scrollIntoView({block: 'center'});
      const r = li.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) return null;
      return {x: r.x + r.width / 2, y: r.y + r.height / 2};
    })()""".replace("__IDX__", str(int(idx)))
    pos = c.js(expr)
    if not pos:
        return False
    c.mouse_click(pos["x"], pos["y"])
    return True


def liepin_send_resume(c) -> tuple[str, str]:
    """在已打开的猎聘会话（我的沟通 → 聊天窗）里走「发简历 → 立即投递」。"""
    before = c.js(LIE_CHAT_JS) or {"msgs": []}
    n_before = len(before.get("msgs") or [])
    n_cards_before = sum(1 for m in before.get("msgs") or [] if m.get("card"))

    pos = c.js(r"""(() => {
      const cont = document.querySelector('.im-ui-chat-container') || document;
      const b = cont.querySelector('.chatwin-action .action-resume, .action-item.action-resume');
      if (!b) return null;
      const r = b.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) return null;
      return {x: r.x + r.width / 2, y: r.y + r.height / 2};
    })()""")
    if not pos:
        return "failed", "聊天窗里找不到「发简历」按钮"
    c.mouse_click(pos["x"], pos["y"])
    time.sleep(1.5)

    ok = c.wait_for(
        "[...document.querySelectorAll('button')].some(b => (b.innerText||'').trim() === '立即投递' && b.getBoundingClientRect().width > 0)",
        timeout=8,
    )
    if not ok:
        return "failed", "点击「发简历」后未出现「选择附件简历」弹窗"
    time.sleep(0.8)
    pos2 = c.js(r"""(() => {
      const b = [...document.querySelectorAll('button')].find(b => (b.innerText || '').trim() === '立即投递');
      if (!b) return null;
      const r = b.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) return null;
      return {x: r.x + r.width / 2, y: r.y + r.height / 2};
    })()""")
    if not pos2:
        return "failed", "弹窗里找不到「立即投递」按钮"
    c.mouse_click(pos2["x"], pos2["y"])
    time.sleep(3.0)

    deadline = time.time() + 8
    after = before
    while time.time() < deadline:
        after = c.js(LIE_CHAT_JS) or {"msgs": []}
        msgs = after.get("msgs") or []
        n_cards = sum(1 for m in msgs if m.get("card"))
        new = msgs[n_before:]
        if n_cards > n_cards_before or any(("简历" in (m.get("card") or "")) or ("简历" in (m.get("text") or "") and m.get("self")) for m in new):
            return "sent", "已发送简历（对话里出现简历卡片）"
        if len(msgs) > n_before:
            break
        time.sleep(1.0)
    after = c.js(LIE_CHAT_JS) or {"msgs": []}
    if len(after.get("msgs") or []) > n_before:
        return "sent_unverified", "对话新增了消息（未识别到简历卡片）"
    return "failed", "点击「立即投递」后对话里没有出现新消息"


def liepin_send_text(c, text: str) -> bool:
    """在已打开的猎聘聊天窗（textarea.im-ui-textarea）输入并发送一条文字消息。"""
    if not text:
        return False
    try:
        focused = c.js(r"""(() => {
          const cont = document.querySelector('.im-ui-chat-container') || document;
          const ta = cont.querySelector('textarea.im-ui-textarea') || cont.querySelector('textarea');
          if (!ta) return false;
          const r = ta.getBoundingClientRect();
          if (r.width === 0 || r.height === 0) return false;
          ta.focus();
          ta.select();
          return true;
        })()""")
        if not focused:
            return False
        c.cmd("Input.insertText", {"text": text})
        time.sleep(0.8)
        pos = c.js(r"""(() => {
          const cont = document.querySelector('.im-ui-chat-container') || document;
          const btn = [...cont.querySelectorAll('button')].find(b => (b.innerText || '').trim() === '发送');
          if (!btn) return null;
          if (btn.disabled || /disabled/.test(String(btn.className || ''))) return null;
          const r = btn.getBoundingClientRect();
          if (r.width === 0 || r.height === 0) return null;
          return {x: r.x + r.width / 2, y: r.y + r.height / 2};
        })()""")
        if pos:
            c.mouse_click(pos["x"], pos["y"])
        else:
            c.cmd("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13, "text": "\r"})
            c.cmd("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13})
        time.sleep(1.8)
        return text[:12] in c.body_text()
    except Exception:  # noqa: BLE001
        return False


def process_liepin(recs: list[dict], submit: bool, only_jobs: set[str], state: dict, reply_text: str = "") -> list[dict]:
    results: list[dict] = []
    c = core.Chrome("liepin")
    try:
        if not _liepin_open_im(c):
            skill_health.note("猎聘", "「我的沟通」联系人列表打不开（.im-ui-contact-list-item 为空）", c.url())
            return results
        time.sleep(1.0)
        contacts = c.js(LIE_LIST_JS) or []
        print(f"[resume][猎聘] 沟通联系人 {len(contacts)} 个，已投递记录 {len(recs)} 个")
        for ct in contacts:
            if ct.get("mine"):
                continue
            msg = (ct.get("msg") or "").strip()
            if any(msg.startswith(p) or p in msg[:20] for p in SYSTEM_PREVIEWS):
                continue
            if not _liepin_click_contact(c, ct["idx"]):
                continue
            if not c.wait_for("!!document.querySelector('.im-ui-chat-container')", timeout=8):
                continue
            time.sleep(1.6)
            chat = c.js(LIE_CHAT_JS) or {}
            head = chat.get("head") or ""
            rec = match_applied(recs, head)
            if not rec or (only_jobs and str(rec.get("job_id")) not in only_jobs):
                continue
            msgs = chat.get("msgs") or []
            last_self = max([m["i"] for m in msgs if m.get("self")], default=-1)
            tail = [m for m in msgs if m.get("recv") and m["i"] > last_self]
            any_msgs = [m for m in tail if (m.get("text") or "").strip()]
            if not any_msgs:
                continue
            req_msgs = [m for m in any_msgs if is_resume_request(m.get("text") or "")]
            sig = _sig(tail)
            key = f"liepin:{rec.get('job_id')}"
            last_text = (any_msgs[-1].get("text") or "")[:200]
            base = {
                "ts": datetime.now().isoformat(timespec="seconds"), "platform": "liepin", "key": key,
                "job_id": rec.get("job_id"), "title": rec.get("title"), "company": rec.get("company"),
                "hr": ct.get("name"), "conversation": ct.get("sub") or ct.get("name"),
                "request_text": last_text, "sig": sig, "is_request": bool(req_msgs),
                "mode": "submit" if submit else "dry_run",
            }
            resume_done, reply_done = _check_prev(state, key)
            is_req = bool(req_msgs)
            need_resume, need_reply = decide_actions(resume_done, reply_done, is_req, reply_text)
            if not need_resume and not need_reply:
                why = "简历已投递过（只投一次）" if is_req else ("自动回复已发过（只回一次）" if reply_done else "无需处理")
                print(f"[resume][猎聘] {rec.get('title')}｜{rec.get('company')}：{why} → 跳过（{last_text[:40]}）")
                continue
            res = _process_actions(
                base, state, submit, need_resume, is_req, need_reply,
                lambda: liepin_send_resume(c), lambda t: liepin_send_text(c, t), reply_text,
            )
            results.append(res)
            print(f"[resume][猎聘] {rec.get('title')}｜{rec.get('company')}｜{ct.get('name')} → {res['status']}（{_fmt_actions(res['actions'])}）：{last_text[:60]}")
            if submit:
                time.sleep(2.5)
    finally:
        c.close()
    return results


# ================================================================ 智联招聘

ZHAOPIN_IM_URL = "https://i.zhaopin.com/im"

ZHAOPIN_LIST_JS = r"""
(() => [...document.querySelectorAll('.im-session-item')].map((li, idx) => {
  const q = s => li.querySelector(s);
  return {
    idx,
    name: (q('.im-session-item__name')?.innerText || '').trim(),
    company: (q('.im-session-item__company-name')?.innerText || '').trim(),
    job: (q('.im-session-item__job')?.innerText || '').trim(),
    salary: (q('.im-session-item__salary')?.innerText || '').trim(),
    tag: (q('.im-session-item__tag')?.innerText || '').trim(),
    preview: (q('.im-session-item__preview-text')?.innerText || '').trim(),
    time: (q('.im-session-item__time')?.innerText || '').trim()
  };
}))()
"""

ZHAOPIN_CHAT_JS = r"""
(() => {
  const tl = document.querySelector('.im-main-panel__timeline');
  if (!tl) return null;
  const header = {
    name: (document.querySelector('.im-chat-header__name')?.innerText || '').trim(),
    job: (document.querySelector('.im-chat-header__job-title')?.innerText || '').trim(),
    meta: (document.querySelector('.im-chat-header__meta-text')?.innerText || '').trim()
  };
  const bubbles = [...tl.querySelectorAll('.im-message__bubble')].map((b, i) => {
    const self = b.classList.contains('im-message__bubble--me');
    const txtEl = b.querySelector('.im-msg-text, .im-msg-rich, .im-msg-11__title');
    const reqCard = b.querySelector('.im-msg-11');
    return {
      i, mid: b.getAttribute('data-mid') || '', self,
      text: txtEl ? (txtEl.innerText || '').trim() : '',
      all: (b.innerText || '').replace(/\n+/g, ' ').trim(),
      reqCard: !!reqCard,
      reqText: reqCard ? (reqCard.innerText || '').replace(/\n+/g, ' ').trim() : '',
      hasAgree: !!b.querySelector('.im-msg-11__btn--agree'),
      resumeCard: !!b.querySelector('.im-msg-130')
    };
  });
  return {header, bubbles, url: location.href};
})()
"""


def _zhaopin_click_session(c, idx: int) -> bool:
    expr = r"""(() => {
      const li = [...document.querySelectorAll('.im-session-item')][__IDX__];
      if (!li) return null;
      li.scrollIntoView({block: 'center'});
      const r = li.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) return null;
      return {x: r.x + r.width / 2, y: r.y + r.height / 2};
    })()""".replace("__IDX__", str(int(idx)))
    pos = c.js(expr)
    if not pos:
        return False
    c.mouse_click(pos["x"], pos["y"])
    return True


def _zhaopin_handle_dialog(c) -> dict:
    """智联发送简历弹窗：确保选中简历（优先附件简历）→ 点「发送/确定」。返回 {found, clicked, info}。"""
    dlg = None
    deadline = time.time() + 3.5
    while time.time() < deadline:
        dlg = c.js(r"""(() => {
          const d = [...document.querySelectorAll('.im-dialog')].find(x => { const r = x.getBoundingClientRect(); return r.width > 0 && r.height > 0; });
          if (!d) return null;
          const items = [...d.querySelectorAll('.im-resume-select__item')].map((li, i) => {
            const r = li.getBoundingClientRect();
            return {i, t: (li.innerText || '').replace(/\n+/g, ' ').trim().slice(0, 80),
                    active: li.classList.contains('is-active'), disabled: li.classList.contains('is-disabled') || r.width === 0};
          });
          const btns = [...d.querySelectorAll('button')].filter(b => { const r = b.getBoundingClientRect(); return r.width > 0 && r.height > 0; })
            .map(b => ({t: (b.innerText || '').trim(), cls: String(b.className || '').slice(0, 80)}));
          return {title: (d.innerText || '').replace(/\n+/g, ' ').slice(0, 120), items, btns};
        })()""")
        if dlg:
            break
        time.sleep(0.5)
    if not dlg:
        return {"found": False, "clicked": False, "info": {}}

    items = [it for it in dlg.get("items") or [] if not it.get("disabled")]
    if items:
        pick = None
        # 1) 已选中的；否则优先附件简历；否则第一个可用
        pick = next((it for it in items if it.get("active")), None)
        if not pick:
            pick = next((it for it in items if "附件" in it.get("t", "")), None)
        if not pick:
            pick = items[0]
        if not pick.get("active"):
            pos = c.js(r"""(() => {
              const d = [...document.querySelectorAll('.im-dialog')].find(x => { const r = x.getBoundingClientRect(); return r.width > 0 && r.height > 0; });
              if (!d) return null;
              const li = [...d.querySelectorAll('.im-resume-select__item')][__IDX__];
              if (!li) return null;
              const r = li.getBoundingClientRect();
              return {x: r.x + r.width / 2, y: r.y + r.height / 2};
            })()""".replace("__IDX__", str(int(pick["i"]))))
            if pos:
                c.mouse_click(pos["x"], pos["y"])
                time.sleep(0.8)

    btn_pos = c.js(r"""(() => {
      const d = [...document.querySelectorAll('.im-dialog')].find(x => { const r = x.getBoundingClientRect(); return r.width > 0 && r.height > 0; });
      if (!d) return null;
      const b = [...d.querySelectorAll('button')].find(x => {
        const t = (x.innerText || '').trim();
        const r = x.getBoundingClientRect();
        return r.width > 0 && r.height > 0 && (t === '发送' || t === '确定') && !x.disabled && !/disabled/.test(String(x.className || ''));
      });
      if (!b) return null;
      const r = b.getBoundingClientRect();
      return {x: r.x + r.width / 2, y: r.y + r.height / 2, t: (b.innerText || '').trim()};
    })()""")
    if not btn_pos:
        return {"found": True, "clicked": False, "info": dlg}
    c.mouse_click(btn_pos["x"], btn_pos["y"])
    return {"found": True, "clicked": True, "info": dlg, "btn": btn_pos.get("t")}


def zhaopin_send_resume(c, req_idx: int | None) -> tuple[str, str]:
    """在已打开的智联会话里发送简历。req_idx 为索要简历卡片气泡下标；None 表示文字索要（点底部「发简历」）。"""
    before = c.js(ZHAOPIN_CHAT_JS) or {"bubbles": []}
    n_before = len(before.get("bubbles") or [])

    if req_idx is not None:
        pos = c.js(r"""(() => {
          const b = [...document.querySelectorAll('.im-main-panel__timeline .im-message__bubble')][__IDX__];
          if (!b) return null;
          const btn = b.querySelector('.im-msg-11__btn--agree');
          if (!btn) return null;
          const r = btn.getBoundingClientRect();
          if (r.width === 0 || r.height === 0) return null;
          return {x: r.x + r.width / 2, y: r.y + r.height / 2, t: (btn.innerText || '').trim()};
        })()""".replace("__IDX__", str(int(req_idx))))
        if not pos:
            return "failed", "索要简历卡片里找不到「同意/发附件」按钮"
        c.mouse_click(pos["x"], pos["y"])
        time.sleep(2.0)
    else:
        pos = c.js(r"""(() => {
          const b = document.querySelector('.im-send-resume-nav__chip');
          if (!b) return {err: 'no_btn'};
          if (b.disabled || /locked/.test(String(b.className || ''))) return {err: 'locked', t: (b.innerText || '').trim()};
          const r = b.getBoundingClientRect();
          if (r.width === 0 || r.height === 0) return {err: 'invisible'};
          return {x: r.x + r.width / 2, y: r.y + r.height / 2};
        })()""")
        if not pos:
            return "failed", "找不到「发简历」入口"
        if pos.get("err") == "locked":
            return "failed", "「发简历」按钮当前不可用（未解锁）"
        if pos.get("err"):
            return "failed", "找不到可用的「发简历」按钮"
        c.mouse_click(pos["x"], pos["y"])
        time.sleep(2.0)

    dlg = _zhaopin_handle_dialog(c)
    if dlg.get("found") and not dlg.get("clicked"):
        return "failed", "发送简历弹窗里找不到可用的「发送/确定」按钮"

    time.sleep(2.0)
    deadline = time.time() + 8
    after = before
    while time.time() < deadline:
        after = c.js(ZHAOPIN_CHAT_JS) or {"bubbles": []}
        new = (after.get("bubbles") or [])[n_before:]
        if any(b.get("resumeCard") or ("简历" in (b.get("all") or "")) for b in new):
            return "sent", "已发送简历（对话里出现简历消息）"
        if len(after.get("bubbles") or []) > n_before:
            return "sent_unverified", "对话新增了消息（未识别到简历卡片）"
        time.sleep(1.0)
    return "failed", "点击发送后对话里没有出现新消息"


def zhaopin_send_text(c, text: str) -> bool:
    """在智联 IM 会话页（textarea.im-sender__input）输入并发送一条文字消息。"""
    if not text:
        return False
    try:
        focused = c.js(r"""(() => {
          const ta = document.querySelector('textarea.im-sender__input');
          if (!ta) return false;
          const r = ta.getBoundingClientRect();
          if (r.width === 0 || r.height === 0) return false;
          ta.focus();
          ta.select();
          return true;
        })()""")
        if not focused:
            return False
        c.cmd("Input.insertText", {"text": text})
        time.sleep(0.9)
        pos = c.js(r"""(() => {
          const btn = document.querySelector('button.im-sender__send-btn');
          if (!btn) return null;
          const r = btn.getBoundingClientRect();
          if (r.width === 0 || r.height === 0) return null;
          if (btn.disabled || /disabled/.test(String(btn.className || ''))) return null;
          return {x: r.x + r.width / 2, y: r.y + r.height / 2};
        })()""")
        if not pos:
            return False
        c.mouse_click(pos["x"], pos["y"])
        time.sleep(1.8)
        return text[:12] in c.body_text()
    except Exception:  # noqa: BLE001
        return False


def process_zhaopin(recs: list[dict], submit: bool, only_jobs: set[str], state: dict, reply_text: str = "") -> list[dict]:
    results: list[dict] = []
    c = core.Chrome("zhaopin", start_url=ZHAOPIN_IM_URL)
    try:
        try:
            c.cmd("Page.bringToFront")
        except Exception:  # noqa: BLE001
            pass
        c.wait_for("document.readyState === 'complete'", timeout=40)
        if not c.wait_for("document.querySelectorAll('.im-session-item').length > 0", timeout=20):
            skill_health.note("智联招聘", "IM 会话列表加载失败（.im-session-item 为空）", c.url())
            return results
        time.sleep(2.0)
        sessions = c.js(ZHAOPIN_LIST_JS) or []
        print(f"[resume][智联招聘] 会话 {len(sessions)} 个，已投递记录 {len(recs)} 个")
        for sv in sessions:
            tag = (sv.get("tag") or "").strip()
            is_ours = any(tag.startswith(t) for t in OUR_PREVIEW_TAGS)
            # 匹配已投递记录（公司名可能被截断 / 岗位名）
            rec = None
            for r in recs:
                if company_match(sv.get("company"), r.get("company")) or (
                    norm(sv.get("job")) and norm(sv.get("job")) == norm(r.get("title"))
                ) or (len(norm(sv.get("job") or "")) >= 4 and norm(sv.get("job")) in norm(r.get("title") or "")):
                    rec = r
                    break
            if not rec or (only_jobs and str(rec.get("job_id")) not in only_jobs):
                continue
            # 最后一条是我方消息（[送达]/[已读]/[未读]）→ 对方还没回复
            if is_ours:
                continue
            if not _zhaopin_click_session(c, sv["idx"]):
                continue
            if not c.wait_for("!!document.querySelector('.im-main-panel__timeline')", timeout=10):
                continue
            time.sleep(2.0)
            chat = c.js(ZHAOPIN_CHAT_JS) or {"bubbles": [], "header": {}}
            bubbles = chat.get("bubbles") or []
            last_self = max([b["i"] for b in bubbles if b.get("self")], default=-1)
            tail = [b for b in bubbles if not b.get("self") and b["i"] > last_self]
            card_reqs = [b for b in tail if b.get("reqCard") and b.get("hasAgree") and "简历" in (b.get("reqText") or "")]
            text_reqs = [b for b in tail if not b.get("reqCard") and is_resume_request(b.get("text") or b.get("all") or "")]
            # 对方发来的任何消息（文字 / 索要卡片）；纯图片等无文字气泡忽略
            any_msgs = [b for b in tail if (b.get("text") or "").strip() or b.get("reqCard")]
            if not any_msgs:
                continue
            req_idx = card_reqs[-1]["i"] if card_reqs else None
            req_text = (card_reqs[-1].get("reqText") if card_reqs else (text_reqs[-1].get("text") if text_reqs else any_msgs[-1].get("text"))) or ""
            sig = _sig(tail)
            key = f"zhaopin:{rec.get('job_id')}"
            base = {
                "ts": datetime.now().isoformat(timespec="seconds"), "platform": "zhaopin", "key": key,
                "job_id": rec.get("job_id"), "title": rec.get("title"), "company": rec.get("company"),
                "hr": sv.get("name"), "conversation": sv.get("company") or sv.get("name"),
                "request_text": req_text[:200], "request_type": "card" if card_reqs else "text",
                "sig": sig, "is_request": bool(card_reqs or text_reqs),
                "mode": "submit" if submit else "dry_run",
            }
            has_resume = bool(card_reqs or text_reqs)
            resume_done, reply_done = _check_prev(state, key)
            need_resume, need_reply = decide_actions(resume_done, reply_done, has_resume, reply_text)
            if not need_resume and not need_reply:
                why = "简历已投递过（只投一次）" if has_resume else ("自动回复已发过（只回一次）" if reply_done else "无需处理")
                print(f"[resume][智联招聘] {rec.get('title')}｜{rec.get('company')}：{why} → 跳过（{req_text[:40]}）")
                continue
            res = _process_actions(
                base, state, submit, need_resume, has_resume, need_reply,
                lambda: zhaopin_send_resume(c, req_idx), lambda t: zhaopin_send_text(c, t), reply_text,
            )
            results.append(res)
            print(f"[resume][智联招聘] {rec.get('title')}｜{rec.get('company')}｜{sv.get('name')} → {res['status']}（{_fmt_actions(res['actions'])}）：{req_text[:60]}")
            if submit:
                time.sleep(2.5)
    finally:
        c.close()
    return results


# ---------------------------------------------------------------- applications 回写

def _mark_applied_field(key: str, **fields) -> None:
    """在 applications.json 的 applied 记录里写标记字段（resume_sent_at / auto_reply_at 等，不改状态）。"""
    try:
        apps = core.load_applications()
        rec = (apps.get("applied") or {}).get(key)
        if isinstance(rec, dict):
            rec.update(fields)
            core.save_applications(apps)
    except Exception:  # noqa: BLE001
        pass


# ================================================================ 入口

MAX_COMM_AGE_DAYS = 14  # 超过 14 天前沟通（投递）的岗位：不再检查对方是否回复


def _comm_days_ago(rec: dict, now: datetime | None = None) -> float | None:
    """距「沟通（投递）时间」submitted_at 过去了多少天；没有/解析失败返回 None。"""
    s = (rec.get("submitted_at") or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s)
    except Exception:  # noqa: BLE001
        return None
    now = now or datetime.now()
    return (now - dt).total_seconds() / 86400.0


def main() -> int:
    parser = argparse.ArgumentParser(description="对方索要简历 → 发简历（每岗位一次）；对方单纯聊天 → 回复自动回复语（每岗位一次）")
    parser.add_argument("--submit", action="store_true", help="真正发送；不加则只演练（检测+打印）")
    parser.add_argument("--platform", action="append", default=None, help="只处理指定平台: liepin boss zhaopin（可重复）")
    parser.add_argument("--job", action="append", default=None, help="只处理指定 job_id（可重复）")
    parser.add_argument("--days", type=int, default=MAX_COMM_AGE_DAYS,
                        help="只检查最近 N 天内沟通（投递）的岗位（默认 14；0 表示不限）")
    args = parser.parse_args()

    platforms = args.platform or list(DEFAULT_PLATFORMS)
    only_jobs = set(args.job or [])
    reply_text = build_auto_reply()
    print(f"[resume] 自动回复文案：{'开｜' + reply_text[:50] + ('…' if len(reply_text) > 50 else '') if reply_text else '关（config.json → apply.auto_reply.enabled / text 为空）'}")
    apps = core.load_applications()
    applied = apps.get("applied") or {}
    by_platform: dict[str, list[dict]] = {}
    skipped_old = 0
    for key, rec in applied.items():
        if isinstance(rec, dict) and rec.get("status") == "submitted":
            if args.days and args.days > 0:
                age = _comm_days_ago(rec)
                if age is not None and age > args.days:
                    skipped_old += 1
                    continue
            pf = key.split(":", 1)[0]
            r = dict(rec)
            r["job_id"] = rec.get("job_id") or key.split(":", 1)[-1]
            by_platform.setdefault(pf, []).append(r)
    if skipped_old:
        print(f"[resume] 已跳过 {skipped_old} 个超过 {args.days} 天前沟通的岗位（不再检查对方是否回复）")

    state = load_state()
    all_results: list[dict] = []
    for pf in platforms:
        name = PLATFORM_NAMES.get(pf, pf)
        if pf == "job51":
            print(f"[resume][{name}] 网页端没有文字聊天入口，跳过")
            continue
        recs = by_platform.get(pf, [])
        if not recs:
            print(f"[resume][{name}] 暂无已投递记录，跳过")
            continue
        fn = {"boss": process_boss, "liepin": process_liepin, "zhaopin": process_zhaopin}.get(pf)
        if not fn:
            continue
        print(f"[resume][{name}] {'真实发送' if args.submit else '演练（不发送）'}｜检查已投递岗位 {len(recs)} 个的会话")
        try:
            all_results.extend(fn(recs, args.submit, only_jobs, state, reply_text))
        except Exception as exc:  # noqa: BLE001
            print(f"[resume][{name}] 处理异常: {str(exc)[:200]}")
            skill_health.note(name, f"简历索要/自动回复检查异常（{type(exc).__name__}）", str(exc)[:200])

    from collections import Counter
    cnt = Counter(r["status"] for r in all_results)
    mode = "真实发送" if args.submit else "演练"
    if all_results:
        print(f"[OK] 对方消息处理（{mode}）：发现 {len(all_results)} 个 → " + "，".join(f"{k} {v}" for k, v in cnt.items()))
    else:
        print(f"[OK] 对方消息处理（{mode}）：没有发现对方的新留言")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
