# -*- coding: utf-8 -*-
"""自动化入口：每个中国大陆工作日 10:00 / 15:00 由计划任务调用，四个招聘平台各投 5 个岗位。

流程：工作日判断 → start.py 打开四平台并检查登录（未登录的平台本次跳过并记日志）
→ 【第 0.5 步】send_resumes.py：处理「上一轮投递之后」对方索要简历的会话（每平台一个独立子任务）
→ profile.py 刷新画像（在线简历 + 期望职位）
→ 【第 2 步】四平台**并行**执行「搜索 → 投递 --limit 5 --submit」（每平台一个线程/子进程，各用自己平台的
   Chrome 窗口与标签页；单平台内节奏不变，总耗时 = 最慢的平台 ≈ 8~10 分钟，而不是四平台相加的 ~27 分钟；
  applications.json / skill_health.json 写入走 core.file_lock + 合并保存，防止并行互相覆盖）
→ 同步投递状态 → 自我评价 → 【第 4 步 异常判定 & 自动介入】→ 通过 QQ 官方机器人（qq-notify）把本次执行总结发给用户。

异常判定 & 自动介入：
  每次运行结束时先做「判定」（judge_problems）：脚本非零退出/超时/异常、skill_health 改版预警
  （投递流程异常 blocked_by_captcha / error_*、搜索页解析不到岗位卡片、在线简历读不到、会话列表打不开…）、
  未捕获异常等。发现问题就无头启动一次 Claude Code（claude -p，工作目录=本项目），把问题清单和日志路径
  交给它：读 SKILL.md / references（含铁律）与本次日志 → 判断根因 → 最小改动修复 → 演练确认 → 复跑失败步骤。
  单次限时 / 预算上限；每次介入都写日志：当天日志的 [JUDGE] 行、data/auto_runs/interventions.jsonl、
  data/auto_runs/interventions/<时间>.md（问题清单 + Claude 的结论/根因/处理/验证），并写进 QQ 总结。
  只有登录失效（需用户扫码）不触发自动介入。--no-intervention 可单次关闭；
  config.json → intervention 可调开关/超时/预算/权限参数。

QQ 通知配置：config.json → notify.qq（enabled / script，script 指向 qq-notify 的 notify.py）。
无论成功、失败还是异常中断，结束时都会尝试发送总结；通知失败只记日志，不影响任务结果。

用法（Windows 计划任务 JobApplyAutoTwiceDaily 调用）:
    python -X utf8 auto_run.py                # 正常：每平台 5 个，真实投递
    python -X utf8 auto_run.py --dry-run      # 演练（不带 --submit）
    python -X utf8 auto_run.py --force        # 忽略非工作日检查
    python -X utf8 auto_run.py --platforms liepin zhaopin   # 只跑指定平台
    python -X utf8 auto_run.py --only-resume  # 只处理对方索要简历
    python -X utf8 auto_run.py --no-notify    # 本次不发送 QQ 总结
    python -X utf8 auto_run.py --no-intervention  # 本次异常也不启动自动介入
日志：data/auto_runs/YYYY-MM-DD.log ；状态：data/auto_status.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import threading
import time
import waits
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime
from pathlib import Path

import config_check
import core

ROOT = Path(__file__).resolve().parent
PY = str(ROOT / ".venv" / "Scripts" / "python.exe")
LOG_DIR = ROOT / "data" / "auto_runs"
STATUS_FILE = ROOT / "data" / "auto_status.json"
APPS_FILE = ROOT / "data" / "applications.json"
HEALTH_FILE = ROOT / "data" / "skill_health.json"
CONFIG_FILE = ROOT / "config.json"
INTERV_LOG = LOG_DIR / "interventions.jsonl"
INTERV_DIR = LOG_DIR / "interventions"
RUNS_FILE = LOG_DIR / "runs.jsonl"
STEP_LOG_DIR = LOG_DIR / "steps"
ACTIVE_FILE = LOG_DIR / ".active_run"
SKILL_MD = Path.home() / ".claude" / "skills" / "resume-auto-apply" / "SKILL.md"
INTERV_ENV_FLAG = "JOBAPPLY_INTERVENTION_ACTIVE"

PLATFORMS = [
    ("liepin", "猎聘", "search.py", "apply.py"),
    ("boss", "BOSS直聘", "boss_search.py", "boss_apply.py"),
    ("zhaopin", "智联招聘", "zhaopin_search.py", "zhaopin_apply.py"),
    ("job51", "前程无忧", "job51_search.py", "job51_apply.py"),
]
PLATFORM_NAMES = {key: name for key, name, _s, _a in PLATFORMS}

_STEP_ISSUES: list[str] = []


def is_cn_workday(d: date) -> bool:
    """中国大陆工作日（含法定节假日 / 调休；chinese_calendar 离线数据；失败则退回周一~周五）。"""
    try:
        from chinese_calendar import is_workday
        return bool(is_workday(d))
    except Exception:  # noqa: BLE001
        return d.weekday() < 5


class _Log:
    _lock = threading.Lock()  # 四平台并行时多线程共用同一个日志文件

    def __init__(self) -> None:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        self.path = LOG_DIR / f"{datetime.now().strftime('%Y-%m-%d')}.log"

    def __call__(self, msg: str) -> None:
        line = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"
        with _Log._lock:
            print(line, flush=True)
            try:
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
            except Exception:  # noqa: BLE001
                pass


def run_script(script: str, args: list[str], log: _Log, timeout: int, tail: int = 25) -> tuple[int, str]:
    cmd = [PY, "-X", "utf8", script] + args
    log("$ python " + script + " " + " ".join(args))
    try:
        p = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
        out = (p.stdout or "") + (p.stderr or "")
        show = tail
        full_path = None
        if p.returncode != 0:
            # 失败时完整输出落盘，日志里多打一些尾部（之前只留 25 行，早期报错会被截掉）
            try:
                STEP_LOG_DIR.mkdir(parents=True, exist_ok=True)
                full_path = STEP_LOG_DIR / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{Path(script).stem}.log"
                full_path.write_text(out or "（无输出）", encoding="utf-8")
            except Exception:  # noqa: BLE001
                full_path = None
            show = max(tail, 80)
        for line in out.splitlines()[-show:]:
            log("    " + line[:280])
        if p.returncode != 0:
            _STEP_ISSUES.append(f"{script} {' '.join(args)} 退出码 {p.returncode}".replace("  ", " "))
            if full_path:
                log(f"    [LOG] {script} 完整输出：{full_path}")
        return p.returncode, out
    except subprocess.TimeoutExpired as exc:
        log(f"    [TIMEOUT] {script} 超过 {timeout} 秒")
        try:
            STEP_LOG_DIR.mkdir(parents=True, exist_ok=True)
            full_path = STEP_LOG_DIR / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{Path(script).stem}_timeout.log"
            partial = ((exc.stdout or b"") if isinstance(exc.stdout, bytes) else (exc.stdout or "")) + ((exc.stderr or b"") if isinstance(exc.stderr, bytes) else (exc.stderr or ""))
            if isinstance(partial, bytes):
                partial = partial.decode("utf-8", errors="replace")
            full_path.write_text(str(partial or "（超时无输出）"), encoding="utf-8")
            log(f"    [LOG] {script} 超时前输出：{full_path}")
        except Exception:  # noqa: BLE001
            pass
        _STEP_ISSUES.append(f"{script} 超时（>{timeout}s）")
        return 1, ""
    except Exception as exc:  # noqa: BLE001
        log(f"    [ERROR] {exc}")
        _STEP_ISSUES.append(f"{script} 运行出错：{exc}")
        return 1, ""


def _apps_snapshot() -> dict:
    try:
        d = json.loads(APPS_FILE.read_text(encoding="utf-8"))
        applied = d.get("applied") or {}
        return applied if isinstance(applied, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _applied_keys() -> set[str]:
    return {k for k, v in _apps_snapshot().items()
            if isinstance(v, dict) and v.get("status") == "submitted"}


def _last_line_starting(out: str, prefix: str) -> str:
    line = ""
    for ln in out.splitlines():
        if ln.strip().startswith(prefix):
            line = ln.strip()
    return line


def _resume_summary(out: str) -> str:
    """从 send_resumes.py 的输出里提取一行总结。"""
    line = _last_line_starting(out, "[OK] 对方消息处理")
    if line:
        return re.sub(r"^\[OK\]\s*", "", line)
    for ln in out.splitlines():
        s = ln.strip()
        if s.startswith("[resume]") and "跳过" in s and "超过" not in s:
            return re.sub(r"^\[resume\](\[[^\]]+\])?\s*", "", s)
    return ""


def _self_eval_summary(out: str) -> str:
    for prefix in ("[self_eval] 评估", "[self_eval] 没有需要评估"):
        line = _last_line_starting(out, prefix)
        if line:
            return re.sub(r"^\[self_eval\]\s*", "", line)
    return ""


def _new_health_events(since_iso: str) -> list[dict]:
    try:
        d = json.loads(HEALTH_FILE.read_text(encoding="utf-8"))
        events = d.get("events") or []
        return [e for e in events if isinstance(e, dict) and str(e.get("ts", "")) >= since_iso]
    except Exception:  # noqa: BLE001
        return []


# ---------------------------------------------------------------- 运行记录 & 错过时段补跑

def _scheduled_slots(d: date) -> list[tuple[int, str]]:
    """当天计划时段：工作日 10:00 / 15:00（非工作日为空）。"""
    if not is_cn_workday(d):
        return []
    return [(10, "10:00"), (15, "15:00")]


def _slot_for_start(started: datetime) -> str:
    """按启动时间归类本次运行属于哪个计划时段（9~13 点=10:00 时段，14~21 点=15:00 时段，其余 manual）。"""
    h = started.hour
    if 9 <= h < 13:
        return "10:00"
    if 14 <= h < 21:
        return "15:00"
    return "manual"


def _load_runs(day: str | None = None) -> list[dict]:
    out: list[dict] = []
    try:
        if not RUNS_FILE.exists():
            return out
        for ln in RUNS_FILE.read_text(encoding="utf-8").splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                r = json.loads(ln)
            except Exception:  # noqa: BLE001
                continue
            if not isinstance(r, dict):
                continue
            if day and str(r.get("date") or "") != day:
                continue
            out.append(r)
    except Exception:  # noqa: BLE001
        pass
    return out


def _append_run_record(ctx: dict, args, t0: float) -> None:
    started: datetime = ctx["started"]
    rec = {
        "date": started.strftime("%Y-%m-%d"),
        "started": started.isoformat(timespec="seconds"),
        "finished": datetime.now().isoformat(timespec="seconds"),
        "slot": "catch_up" if getattr(args, "catch_up", False) else _slot_for_start(started),
        "catch_up": bool(getattr(args, "catch_up", False)),
        "catch_up_for": ctx.get("catch_up_for"),
        "mode": ctx.get("mode"),
        "new_submitted": len(ctx.get("new_keys") or []),
        "issues": len(ctx.get("issues") or []),
        "error": (str(ctx.get("error") or ""))[:200],
        "duration_s": round(time.monotonic() - t0, 1),
    }
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with open(RUNS_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        pass


def _catch_up_target(now: datetime) -> str | None:
    """错过时段补跑：只检查「当前应执行的最新时段」是否已有运行记录。

    - 10:00~14:59：最新时段是 10:00；15:00 之后：最新时段是 15:00。
    - 当天任何一次运行（含 10:00 之后的手动/补跑）覆盖了最新时段就不再补，避免重复跑。
    返回 '10:00' / '15:00' / None。
    """
    slots = _scheduled_slots(now.date())
    due = [(h, label) for h, label in slots if now.hour >= h]
    if not due:
        return None
    latest = due[-1][1]
    today_runs = _load_runs(now.strftime("%Y-%m-%d"))
    for r in today_runs:
        if r.get("catch_up") or r.get("slot") == latest:
            return None
        # 最新时段之后开始的任何一次运行都视为已覆盖（例如 19:05 手动补跑算覆盖 15:00）
        try:
            st = datetime.fromisoformat(str(r.get("started") or ""))
        except Exception:  # noqa: BLE001
            st = None
        if st is not None:
            slot_h = 15 if latest == "15:00" else 10
            if st.hour >= slot_h and st.strftime("%Y-%m-%d") == now.strftime("%Y-%m-%d"):
                return None
    return latest


def _active_run_recent(minutes: int = 30) -> bool:
    """是否已有另一个 auto_run 正在运行（.active_run 标记较新）。"""
    try:
        if not ACTIVE_FILE.exists():
            return False
        return (time.time() - ACTIVE_FILE.stat().st_mtime) < minutes * 60
    except Exception:  # noqa: BLE001
        return False


def _mark_active(ctx: dict) -> None:
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        ACTIVE_FILE.write_text(json.dumps({"pid": os.getpid(), "started": ctx["started"].isoformat(timespec="seconds")}), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def _clear_active() -> None:
    try:
        ACTIVE_FILE.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------- 异常判定 & 自动介入（无头 Claude Code）

def _intervention_cfg() -> dict:
    """读取 config.json → intervention（都可省略，代码里有默认值）。"""
    try:
        cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
        it = (cfg.get("intervention") if isinstance(cfg, dict) else None) or {}
        return it if isinstance(it, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


_ENV_ONLY_HEALTH = (
    "blocked_by_captcha", "验证码", "滑块", "访问验证",
    "职位已下线", "职位关闭", "job_closed", "已招满",
)


def _health_intervenable(reason: str) -> bool:
    """环境类问题（验证码/登录/职位关闭）不是脚本 bug，不触发无头 Claude 介入；其余选择器/解析类才介入。"""
    r = str(reason or "")
    if any(k in r for k in _ENV_ONLY_HEALTH):
        return False
    return True


def judge_problems(ctx: dict) -> list[dict]:
    """异常判定：把本次运行里的「问题」收集成统一结构（空列表 = 流程正常）。

    每条带 `intervenable`：True = 值得交给自动介入（脚本/选择器/解析类 bug、步骤异常、fatal）；
    False = 环境/需人工处理（登录失效、验证码/滑块、职位下线）。
    """
    problems: list[dict] = []
    for e in ctx.get("health_events") or []:
        reason = str(e.get("reason") or "")[:120]
        problems.append({
            "kind": "health",
            "platform": str(e.get("platform") or ""),
            "reason": reason,
            "detail": str(e.get("detail") or "")[:300],
            "ts": str(e.get("ts") or ""),
            "intervenable": _health_intervenable(reason),
        })
    for issue in ctx.get("issues") or []:
        problems.append({"kind": "step_issue", "detail": str(issue)[:300], "intervenable": True})
    for name in ctx.get("not_logged") or []:
        problems.append({"kind": "login_required", "platform": str(name),
                         "detail": f"{name} 未登录（需要用户扫码，不能自动修复）", "intervenable": False})
    if ctx.get("error"):
        problems.append({"kind": "fatal", "detail": str(ctx["error"])[:300], "intervenable": True})
    seen: set[tuple] = set()
    out: list[dict] = []
    for p in problems:
        key = (p.get("kind"), p.get("platform"), p.get("reason"), p.get("detail"))
        if key in seen:
            continue
        seen.add(key)
        out.append(p)
    return out


def _fmt_problem(p: dict) -> str:
    return "｜".join(str(x) for x in (
        p.get("kind") or "?",
        p.get("platform") or "",
        p.get("reason") or "",
        (p.get("detail") or "")[:160],
    ) if x)


def _claude_exe(cfg: dict) -> str:
    cmd = str(cfg.get("claude_cmd") or "claude")
    w = shutil.which(cmd)
    if w:
        return w
    if os.name == "nt":  # 计划任务环境 PATH 兜底：npm 全局目录
        cand = Path.home() / "AppData" / "Roaming" / "npm" / "claude.cmd"
        if cand.exists():
            return str(cand)
    return cmd


def _parse_claude_json(out: str) -> dict:
    """解析 `claude -p --output-format json` 的输出（容错：输出里可能夹了别的行）。"""
    s = (out or "").strip()
    if not s:
        return {}
    try:
        d = json.loads(s)
        return d if isinstance(d, dict) else {}
    except Exception:  # noqa: BLE001
        pass
    for ln in reversed(s.splitlines()):
        ln = ln.strip()
        if ln.startswith("{") and ln.endswith("}"):
            try:
                d = json.loads(ln)
                if isinstance(d, dict):
                    return d
            except Exception:  # noqa: BLE001
                continue
    return {}


# ---------------------------------------------------------------- 介入前的脱敏诊断（个人信息不外传）

_RE_PHONE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_RE_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def _redact_terms() -> list[str]:
    """从本地 config 里取出需要脱敏的姓名等词（不把 config.json 交给模型）。"""
    terms: list[str] = []
    try:
        cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
        privacy = (cfg.get("privacy") or {}) if isinstance(cfg, dict) else {}
        terms.extend(str(x) for x in (privacy.get("redact_terms") or []) if str(x).strip())
        apply_cfg = (cfg.get("apply") or {}) if isinstance(cfg, dict) else {}
        for text in (str(apply_cfg.get("ai_note") or ""), str((apply_cfg.get("auto_reply") or {}).get("text") or "")):
            m = re.search(r"我是\s*(.+?)(?:\s*(?:利用|开发|[，,。；;\s]))", text)
            if m and m.group(1) not in terms:
                terms.append(m.group(1))
    except Exception:  # noqa: BLE001
        pass
    return [t for t in dict.fromkeys(terms) if len(t.strip()) >= 1]


def _redact(text: str) -> str:
    """脱敏：手机号 / 邮箱 / 姓名（来自本地 config 自动提取）。"""
    s = str(text or "")
    s = _RE_PHONE.sub("<手机号>", s)
    s = _RE_EMAIL.sub("<邮箱>", s)
    for t in _redact_terms():
        s = s.replace(t, "<姓名>")
    return s


def _write_diag(ctx: dict, problems: list[dict], cfg: dict) -> Path:
    """写脱敏诊断摘要给介入代理看（只含问题清单 + 本次日志脱敏尾段），不把完整日志/简历/联系方式交给模型。"""
    started: datetime = ctx["started"]
    log_path = LOG_DIR / f"{started.strftime('%Y-%m-%d')}.log"
    tail_lines: list[str] = []
    try:
        if log_path.exists():
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            # 只取本次运行开始之后的日志
            marker = f"=== 自动投递开始 | {started:%Y-%m-%d %H:%M}"
            start_i = 0
            for i, ln in enumerate(lines):
                if marker in ln:
                    start_i = i
            tail_lines = lines[start_i:][-80:]
    except Exception:  # noqa: BLE001
        tail_lines = []
    INTERV_DIR.mkdir(parents=True, exist_ok=True)
    p = INTERV_DIR / f"_diag_{started.strftime('%Y%m%d_%H%M%S')}.md"
    body = [
        f"# 自动介入脱敏诊断 {started:%Y-%m-%d %H:%M:%S}",
        "",
        "## 问题清单（已脱敏）",
        "```json",
        _redact(json.dumps(problems, ensure_ascii=False, indent=2)),
        "```",
        "",
        "## 本次运行日志尾部（已脱敏，最后 80 行）",
        "```",
        _redact("\n".join(tail_lines))[-12000:],
        "```",
        "",
    ]
    p.write_text("\n".join(body), encoding="utf-8")
    return p


def build_intervention_prompt(ctx: dict, problems: list[dict], cfg: dict, diag_path: Path | None = None) -> str:
    started: datetime = ctx["started"]
    skill_md = Path(str(cfg.get("skill_md") or SKILL_MD))
    mode = "演练（dry-run，不真实投递）" if ctx.get("mode") == "dry_run" else "真实投递"
    diag = Path(diag_path) if diag_path else _write_diag(ctx, problems, cfg)
    lines = [
        "你是「自动投递定时任务」的异常自动介入代理。auto_run.py 刚跑完一轮，判定机制发现了下面的问题，"
        "需要你介入：判断哪里出了问题，然后当场解决。",
        "没有人实时看你的输出；只有你的最终回复会被记录进日志并随 QQ 总结发给用户，所以要写清楚你做了什么。",
        "",
        f"- 本次运行：{started:%Y-%m-%d %H:%M} 开始｜模式：{mode}｜每平台上限 {ctx.get('limit')} 个｜"
        f"本次新投递 {len(ctx.get('new_keys') or [])} 个。",
        f"- 工作目录：{ROOT}（Python：.venv\\Scripts\\python.exe，所有命令加 -X utf8；Chrome 常驻 9333 端口）。",
        f"- 脱敏诊断摘要（问题清单 + 本次日志尾部，已隐去姓名/手机号/邮箱；需要日志细节只读这个文件）：{diag}",
        "- 出于隐私保护，完整日志（含真实姓名/聊天原文）与 config.json / data 下的其它文件不提供给你；",
        "  需要了解页面结构时，可用 recon.py / diag.py / core.Chrome 重新查现场（只看 DOM/选择器，不要在输出里抄录个人信息）。",
        f"- 技能说明（必读，含铁律与平台细节）：{skill_md}，以及同目录 references\\platforms.md、references\\rules.md。",
        "",
        "判定机制发现的问题（JSON）：",
        json.dumps(problems, ensure_ascii=False, indent=2),
        "",
        "要求：",
        "1. 先读 SKILL.md + references 与脱敏诊断摘要，判断根因；需要更多现场信息时用只读诊断命令"
        "（recon.py / diag.py）或检查代码，不要读取原始聊天日志 / data/profile.json / config.json；"
        "不要在最终回复里写任何真实姓名、手机号、邮箱、HR 聊天原文。",
        "2. 遵守 SKILL 铁律：隐私红线（个人信息只能发往猎聘/BOSS/智联/前程无忧四个网站，绝不外传任何第三方）；"
        "不碰密码；不删 data/profiles；不做破坏性 git 操作；不要改 config.json 里与本次问题无关的配置；"
        "不要读取/修改 data/profile.json、applications.json 里的个人简历内容；不要向任何外部服务发送信息。",
        "3. 若根因是网站改版 / 选择器失效 / 验证码风控 / 脚本 bug：做最小必要修改（代码、选择器、文档），"
        "先演练（不加 --submit）确认，再用现有脚本复跑失败的步骤或受影响的岗位"
        "（本定时任务本来就授权真实投递；但若本次是演练模式，复跑时不要加 --submit）。",
        "4. 若需要用户亲自处理（例如扫码登录、人工验证码）：不要尝试绕过登录，说明清楚即可。",
        "5. 不要运行 auto_run.py，不要自己发 QQ 通知（外层会发）。同一个失败动作不要反复重试超过 2 次；"
        "无法当场解决就停下来说明原因与建议。",
        "6. 如果改了代码/文档，逐条写清楚改了哪个文件、怎么改的；如果复跑了脚本，写清楚命令与结果。",
        "",
        "最终回复请严格按这个格式（纯文本，不要代码块）：",
        "结论：已解决 / 部分解决 / 无法解决 / 需用户处理",
        "根因：……",
        "处理：……",
        "验证：……",
    ]
    return "\n".join(lines)


def _intervention_summary_line(rec: dict) -> str:
    """把介入结果压成一行，给日志 / QQ 总结用。"""
    text = (rec.get("result") or "").strip()
    parts: list[str] = []
    for ln in text.splitlines():
        s = ln.strip()
        if s.startswith(("结论：", "结论:", "根因：", "根因:")):
            parts.append(s[:100])
        if len(parts) >= 2:
            break
    line = "｜".join(parts) if parts else " ".join(text.split())[:140]
    if rec.get("status") == "timeout":
        line = "（超时未完成）" + line
    elif rec.get("status") == "error" and not line:
        line = "（介入运行出错）" + str(rec.get("error") or "")[:100]
    return line[:220]


def run_intervention(ctx: dict, problems: list[dict], cfg: dict, log: _Log) -> dict:
    """启动一次无头 Claude Code 介入：诊断 → 修复 → 复跑；全程写日志（当天日志 + jsonl + md 报告）。"""
    timeout = int(cfg.get("timeout_seconds") or 900)
    budget = cfg.get("max_budget_usd")
    if budget is None:
        budget = 0.5  # 美元；单次介入的 API 花费上限
    diag_path = _write_diag(ctx, problems, cfg)
    prompt = build_intervention_prompt(ctx, problems, cfg, diag_path=diag_path)
    log(f"[JUDGE] 已生成脱敏诊断摘要：{diag_path}")
    exe = _claude_exe(cfg)
    cmd = [
        exe, "-p", "--output-format", "json",
        "--permission-mode", str(cfg.get("permission_mode") or "acceptEdits"),
        "--allowedTools", str(cfg.get("allowed_tools") or "Read,Edit,Write,Glob,Grep,Bash"),
    ]
    if budget:
        cmd += ["--max-budget-usd", str(budget)]
    log(f"[JUDGE] 启动自动介入：claude -p（限时 {timeout}s，预算上限 ${budget}）…")
    t0 = time.monotonic()
    env = os.environ.copy()
    env[INTERV_ENV_FLAG] = "1"  # 防止内层再触发介入 / 误跑 auto_run 介入
    out, err, rc = "", "", None
    status = "done"
    try:
        p = subprocess.Popen(
            cmd, cwd=str(ROOT), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", env=env,
        )
        try:
            out, err = p.communicate(input=prompt, timeout=timeout)
            rc = p.returncode
        except subprocess.TimeoutExpired:
            status = "timeout"
            try:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
            except Exception:  # noqa: BLE001
                pass
            try:
                out, err = p.communicate(timeout=10)
            except Exception:  # noqa: BLE001
                out, err = "", ""
            rc = p.returncode
    except Exception as exc:  # noqa: BLE001
        status = "error"
        err = f"{type(exc).__name__}: {exc}"
    elapsed = round(time.monotonic() - t0, 1)
    data = _parse_claude_json(out or "")
    result_text = str(data.get("result") or "").strip()
    if not result_text:
        result_text = ((out or "") + "\n" + (err or "")).strip()[:3000]
    if status != "timeout":
        status = "error" if (rc not in (0, None) or data.get("is_error")) else "done"
    rec: dict = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "run_started": ctx["started"].isoformat(timespec="seconds"),
        "mode": ctx.get("mode"),
        "status": status,
        "exit_code": rc,
        "duration_s": elapsed,
        "is_error": data.get("is_error"),
        "num_turns": data.get("num_turns"),
        "cost_usd": data.get("total_cost_usd"),
        "session_id": data.get("session_id"),
        "permission_denials": data.get("permission_denials"),
        "problems": problems,
        "diag_path": str(diag_path),
        "result": result_text[:8000],
        "stderr_tail": (err or "").strip()[-500:],
    }
    log(f"[JUDGE] 自动介入结束：status={status}｜耗时 {elapsed}s｜turns={rec['num_turns']}｜"
        f"cost=${rec['cost_usd']}｜session={rec['session_id']}")
    for ln in result_text.splitlines()[:24]:
        log("[JUDGE]     " + ln[:280])

    # 1) 结构化日志（追加 jsonl）
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with open(INTERV_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception as exc:  # noqa: BLE001
        log(f"[JUDGE] 写 interventions.jsonl 失败：{exc}")
    # 2) 本次介入的 Markdown 报告
    try:
        INTERV_DIR.mkdir(parents=True, exist_ok=True)
        rp = INTERV_DIR / f"{datetime.now().strftime('%Y-%m-%d_%H%M%S')}_{status}.md"
        md = [
            f"# 自动介入报告 {datetime.now():%Y-%m-%d %H:%M:%S}",
            "",
            f"- 触发问题：{len(problems)} 项；本次运行开始于 {rec['run_started']}（模式 {rec['mode']}）",
            f"- 结果：status={status}｜耗时 {elapsed}s｜turns={rec['num_turns']}｜cost=${rec['cost_usd']}｜session={rec['session_id']}",
            f"- 本次运行日志：{LOG_DIR / (ctx['started'].strftime('%Y-%m-%d') + '.log')}",
            "",
            "## 判定机制发现的问题",
            "```json",
            json.dumps(problems, ensure_ascii=False, indent=2),
            "```",
            "",
            "## Claude 介入结论（最终回复）",
            result_text or "（空）",
            "",
        ]
        if rec.get("stderr_tail"):
            md += ["## stderr 末尾", "```", rec["stderr_tail"], "```", ""]
        rp.write_text("\n".join(md), encoding="utf-8")
        rec["report_path"] = str(rp)
        log(f"[JUDGE] 介入报告已写入：{rp}")
    except Exception as exc:  # noqa: BLE001
        log(f"[JUDGE] 写介入报告失败：{exc}")
    return rec


def _jobs_from_keys(new_keys: list[str]) -> list[dict]:
    apps = _apps_snapshot()
    out: list[dict] = []
    for key in new_keys:
        pf = key.split(":", 1)[0]
        rec = apps.get(key) or {}
        out.append({
            "platform": PLATFORM_NAMES.get(pf, pf),
            "title": str(rec.get("title") or "").strip(),
            "company": str(rec.get("company") or "").strip(),
            "salary": str(rec.get("salary") or "").strip(),
            "location": str(rec.get("location") or "").strip(),
        })
    return out


def _status_counts(new_keys: list[str]) -> dict:
    return {p[0]: sum(1 for k in new_keys if k.startswith(p[0] + ":")) for p in PLATFORMS}


def _write_status(ctx: dict) -> None:
    new_keys = ctx.get("new_keys") or []
    summary = {
        "finished_at": datetime.now().isoformat(timespec="seconds"),
        "mode": ctx.get("mode"),
        "limit_per_platform": ctx.get("limit"),
        "not_logged": ctx.get("not_logged") or [],
        "new_submitted": len(new_keys),
        "new_submitted_by_platform": _status_counts(new_keys),
        "new_keys": new_keys,
    }
    if ctx.get("interventions"):
        summary["interventions"] = [
            {"ts": it.get("ts"), "status": it.get("status"),
             "summary": _intervention_summary_line(it)}
            for it in ctx["interventions"]
        ]
    try:
        core.atomic_write_json(STATUS_FILE, summary)
    except Exception:  # noqa: BLE001
        pass


def _judge_and_intervene(ctx: dict, args, log: _Log) -> None:
    """异常判定 → 有问题就让无头 Claude 介入现场解决；一切写日志。绝不向外抛异常。"""
    try:
        ctx["ended"] = datetime.now()
        ctx["issues"] = list(_STEP_ISSUES)
        ctx["health_events"] = _new_health_events(ctx["started"].isoformat(timespec="seconds"))
        problems = judge_problems(ctx)
        if not problems:
            log("[JUDGE] 流程判定：未发现问题，无需介入")
            return
        log(f"[JUDGE] 流程判定：发现 {len(problems)} 项问题")
        for p in problems:
            log("[JUDGE]   - " + _fmt_problem(p))
        fixable = [p for p in problems if p.get("intervenable")]
        if not fixable:
            log("[JUDGE] 只有登录/验证码/职位关闭等环境类问题，不触发自动介入（不需要改代码）")
            return
        if getattr(args, "no_intervention", False):
            log("[JUDGE] 指定了 --no-intervention，跳过自动介入")
            return
        if os.environ.get(INTERV_ENV_FLAG) == "1":
            log(f"[JUDGE] 当前进程已是介入子会话（{INTERV_ENV_FLAG}=1），不递归介入")
            return
        cfg = _intervention_cfg()
        if not cfg.get("enabled", True):
            log("[JUDGE] config.json → intervention.enabled=false，跳过自动介入")
            return
        max_per_day = int(cfg.get("max_per_day", 2) or 0)
        if max_per_day > 0:
            today = datetime.now().strftime("%Y-%m-%d")
            done_today = 0
            try:
                if INTERV_LOG.exists():
                    for ln in INTERV_LOG.read_text(encoding="utf-8", errors="replace").splitlines():
                        if ln.strip().startswith(f'{{"ts": "{today}'):
                            done_today += 1
            except Exception:  # noqa: BLE001
                done_today = 0
            if done_today >= max_per_day:
                log(f"[JUDGE] 今日自动介入已达上限（{max_per_day} 次），跳过自动介入")
                return
        try:
            rec = run_intervention(ctx, problems, cfg, log)
        except Exception as exc:  # noqa: BLE001
            log(f"[JUDGE] 自动介入运行出错：{type(exc).__name__}: {exc}")
            rec = {"ts": datetime.now().isoformat(timespec="seconds"), "status": "error",
                   "problems": problems, "result": "", "error": f"{type(exc).__name__}: {exc}"[:300]}
        ctx.setdefault("interventions", []).append(rec)
        # 介入可能补投了岗位：刷新本次新投递统计（供 QQ 总结 / 状态文件）
        try:
            before = ctx.get("_before_keys")
            if before is not None:
                after = _applied_keys()
                new_keys = sorted(after - before)
                if set(new_keys) != set(ctx.get("new_keys") or []):
                    ctx["new_keys"] = new_keys
                    ctx["new_jobs"] = _jobs_from_keys(new_keys)
                    log(f"[JUDGE] 介入后刷新投递统计：新投递 {len(new_keys)} 个")
            _write_status(ctx)
        except Exception as exc:  # noqa: BLE001
            log(f"[JUDGE] 介入后刷新统计失败：{exc}")
    except Exception as exc:  # noqa: BLE001
        log(f"[JUDGE] 判定阶段异常：{type(exc).__name__}: {exc}")


# ---------------------------------------------------------------- QQ 执行总结通知

def _notify_cfg() -> dict:
    """读取 config.json → notify.qq 配置（enabled / script / to）。"""
    try:
        cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
        qq = ((cfg.get("notify") or {}).get("qq")) if isinstance(cfg, dict) else None
        return qq if isinstance(qq, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _fmt_duration(seconds: float) -> str:
    s = int(round(max(0.0, seconds)))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    parts: list[str] = []
    if h:
        parts.append(f"{h} 小时")
    if m:
        parts.append(f"{m} 分")
    parts.append(f"{sec} 秒")
    return " ".join(parts)


def send_qq_summary(subject: str, body: str, log: _Log) -> bool:
    """通过独立的 qq-notify 工具（QQ 官方机器人）把总结发给用户；失败只记日志。"""
    qcfg = _notify_cfg()
    if not qcfg.get("enabled"):
        log("[QQ] 未开启 QQ 通知（config.json → notify.qq.enabled），跳过发送执行总结")
        return False
    script = Path(os.environ.get("QQ_NOTIFY_SCRIPT") or qcfg.get("script") or "")
    if not str(script) or not Path(script).exists():
        log(f"[QQ] 找不到 qq-notify 脚本：{script or '（config.json → notify.qq.script 未配置）'}")
        return False
    cmd = [PY, "-X", "utf8", str(script), "--subject", subject, "--stdin", "--quiet"]
    if qcfg.get("to"):
        cmd += ["--to", str(qcfg["to"])]
    log("[QQ] 发送执行总结……")
    last_err = ""
    for attempt in range(1, 4):
        try:
            p = subprocess.run(cmd, input=body, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=90)
            out = ((p.stdout or "") + (p.stderr or "")).strip().replace("\n", " ")
            if p.returncode == 0:
                log("[QQ] ✅ 执行总结已发送到 QQ")
                return True
            last_err = out[-400:]
        except Exception as exc:  # noqa: BLE001
            last_err = str(exc)
        if attempt < 3:
            delay = 5 * attempt
            log(f"[QQ] 第 {attempt} 次发送失败（{last_err[:120]}），{delay} 秒后重试…")
            waits.sleep(delay)
    log(f"[QQ] ❌ QQ 通知发送失败：{last_err}")
    return False


def build_summary(ctx: dict) -> tuple[str, str]:
    """根据本次运行的上下文生成 (标题, 正文)。"""
    started: datetime = ctx["started"]
    ended: datetime = ctx["ended"]
    elapsed = (ended - started).total_seconds()
    dry = ctx["mode"] == "dry_run"
    mode = "演练（dry-run，未真实投递）" if dry else "真实投递"
    tag = f"{started:%m-%d %H:%M}"
    n_new = len(ctx["new_keys"])
    by_pf = {k: sum(1 for key in ctx["new_keys"] if key.startswith(k + ":")) for k in PLATFORM_NAMES}

    if ctx.get("error"):
        subject = f"自动投递 {tag} 异常中断：{str(ctx['error'])[:60]}"
    elif ctx.get("only_resume"):
        subject = f"自动投递 {tag} 简历索要处理完成"
    else:
        flag = "（有异常）" if (ctx["issues"] or ctx["health_events"]) else ""
        subject = f"自动投递 {tag} {'演练' if dry else '完成'}{flag}：新投递 {n_new} 个"

    mode_line = f"模式：{mode}"
    if ctx.get("limit"):
        mode_line += f"｜每平台最多 {ctx['limit']} 个"
    if ctx.get("catch_up_for"):
        mode_line += f"｜补跑 {ctx['catch_up_for']} 时段"
    lines = [
        "任务：自动投递（resume-auto-apply 定时任务）",
        f"时间：{started:%Y-%m-%d %H:%M:%S} ~ {ended:%H:%M:%S}（耗时 {_fmt_duration(elapsed)}）",
        mode_line,
        "",
    ]

    if ctx["not_logged"]:
        lines.append(f"⚠ 登录：未登录 → {'、'.join(ctx['not_logged'])}（本次跳过，需重新扫码）")
    elif ctx.get("only_resume"):
        lines.append("✅ 登录：四平台登录检查通过")
    else:
        lines.append("✅ 登录：四个平台均已登录")

    if ctx["resume_lines"]:
        lines.append("对方消息（第 0.5 步）：")
        for key, text in ctx["resume_lines"].items():
            lines.append(f"  · {PLATFORM_NAMES.get(key, key)}：{text}")

    if not ctx.get("only_resume"):
        lines.append(
            f"新投递：{n_new} 个（"
            + "｜".join(f"{PLATFORM_NAMES[k]} {by_pf[k]}" for k in PLATFORM_NAMES)
            + "）"
        )
        jobs = ctx.get("new_jobs") or []
        for j in jobs[:8]:
            salary = j.get("salary") or "薪资未标"
            lines.append(f"  · {j.get('platform', '')}｜{j.get('title', '')}｜{j.get('company', '')}｜{salary}")
        if len(jobs) > 8:
            lines.append(f"  … 另有 {len(jobs) - 8} 个")
        if not jobs and not dry and not ctx.get("error"):
            lines.append("  （本次没有符合条件的新岗位）")

    if ctx.get("self_eval_line"):
        lines.append(f"自我评价：{ctx['self_eval_line']}")
    if ctx["health_events"]:
        brief = "；".join(f"[{e.get('platform', '?')}] {str(e.get('reason', ''))[:60]}" for e in ctx["health_events"][:3])
        lines.append(f"⚠ 改版预警：{brief}")
    else:
        lines.append("改版预警：无")
    if ctx["issues"]:
        lines.append("⚠ 异常步骤：" + "；".join(ctx["issues"][:4]))
    else:
        lines.append("异常：无")
    for it in ctx.get("interventions") or []:
        st = "已介入" if it.get("status") == "done" else f"介入未完成（{it.get('status')}）"
        lines.append(f"🤖 自动介入（{st}）：{_intervention_summary_line(it)}")
    if ctx.get("error"):
        lines.append(f"⚠ 错误：{str(ctx['error'])[:300]}")
    return subject, "\n".join(lines)


def _finish_notify(ctx: dict, args, log: _Log, t0: float) -> None:
    """收尾：补齐上下文 → 生成总结 → 通过 QQ 发出（失败不影响任务退出码）。"""
    ctx["ended"] = datetime.now()
    ctx["issues"] = list(_STEP_ISSUES)
    ctx["health_events"] = _new_health_events(ctx["started"].isoformat(timespec="seconds"))
    log(f"--- 执行汇总：耗时 {_fmt_duration(time.monotonic() - t0)}｜异常 {len(ctx['issues'])} 项｜"
        f"改版预警 {len(ctx['health_events'])} 条 ---")
    _append_run_record(ctx, args, t0)
    _clear_active()
    if getattr(args, "no_notify", False):
        log("[QQ] 指定了 --no-notify，不发送执行总结")
        return
    try:
        subject, body = build_summary(ctx)
        send_qq_summary(subject, body, log)
    except Exception as exc:  # noqa: BLE001
        log(f"[QQ] 生成/发送执行总结出错：{exc}")


# ---------------------------------------------------------------- 主流程

def _platform_chain(key: str, name: str, s_script: str, a_script: str, args, log: _Log) -> dict:
    """一个平台的「搜索 → 投递」链路（四个平台并行跑；单平台内仍串行、节奏不变）。

    每个平台有自己的 Chrome 窗口/标签页（同一个常驻 Chrome 进程里），互不干扰；
    并行后总耗时 = 最慢的那个平台，而不是四个平台相加。
    """
    t0 = time.monotonic()
    out: dict = {"key": key, "name": name, "search_out": "", "apply_out": ""}
    log(f"--- {name}：搜索筛选 ---")
    _, s_out = run_script(s_script, [], log, timeout=600, tail=6)
    out["search_out"] = s_out
    log(f"--- {name}：{'演练' if args.dry_run else '真实投递'}（最多 {args.limit} 个） ---")
    a_args = ["--limit", str(args.limit)] + ([] if args.dry_run else ["--submit"])
    _, a_out = run_script(a_script, a_args, log, timeout=1500, tail=20)
    out["apply_out"] = a_out
    cached_n = sum(1 for ln in a_out.splitlines() if "[跳过缓存]" in ln)
    if cached_n:
        log(f"--- {name}：跳过已淘汰缓存 {cached_n} 个（未打开详情页） ---")
    out["duration_s"] = round(time.monotonic() - t0, 1)
    log(f"--- {name}：链路完成（耗时 {_fmt_duration(time.monotonic() - t0)}） ---")
    return out



def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=5, help="每个平台本次投递数量（默认 5）")
    parser.add_argument("--dry-run", action="store_true", help="演练模式：不带 --submit")
    parser.add_argument("--force", action="store_true", help="忽略“非工作日”检查")
    parser.add_argument("--platforms", nargs="*", default=None, help="只跑指定平台: liepin boss zhaopin job51")
    parser.add_argument("--only-resume", action="store_true", help="只执行第 0.5 步（处理对方索要简历），不刷新画像/不搜索投递")
    parser.add_argument("--no-notify", action="store_true", help="本次不发送 QQ 执行总结")
    parser.add_argument("--no-intervention", action="store_true", help="本次异常也不启动自动介入（无头 Claude）")
    parser.add_argument("--catch-up", action="store_true",
                        help="错过时段补跑：检查今天最新的计划时段（10:00/15:00）是否已有运行记录，没有才补跑一次（供计划任务/登录触发器调用）")
    args = parser.parse_args()

    _STEP_ISSUES.clear()
    log = _Log()
    today = date.today()
    started = datetime.now()
    t0 = time.monotonic()
    log(f"=== 自动投递开始 | {started:%Y-%m-%d %H:%M} | 每平台 {args.limit} 个 | "
        f"{'演练(dry-run)' if args.dry_run else '真实投递'} ===")
    if not args.force and not is_cn_workday(today):
        log(f"{today} 不是中国大陆工作日（周末/法定节假日），跳过本次。")
        return 0

    # 配置校验：占位符/缺字段直接失败，避免静默跑空
    cfg_all, cfg_errors, cfg_warnings = config_check.load_and_validate(CONFIG_FILE)
    for w in cfg_warnings:
        log(f"[CONFIG][WARN] {w}")
    if cfg_errors:
        for e in cfg_errors:
            log(f"[CONFIG][ERROR] {e}")
        log("[STOP] config.json 校验失败，本次不执行（运行 python config_check.py 查看详情）")
        return 1

    catch_up_for = None
    if args.catch_up:
        if _active_run_recent():
            log("[CATCH-UP] 检测到另一个 auto_run 正在运行（.active_run 标记较新），跳过补跑")
            return 0
        catch_up_for = _catch_up_target(started)
        if not catch_up_for:
            log("[CATCH-UP] 今日计划时段均已执行或尚未到时段，无需补跑")
            return 0
        log(f"[CATCH-UP] 检测到错过的时段 {catch_up_for}，开始补跑一次完整流程")

    # 清理过期截图 / 步骤日志（保留策略来自 config.json → retention）
    try:
        ret = cfg_all.get("retention") or {}
        removed = core.cleanup_old_files(int(ret.get("screenshots_days", 30)), int(ret.get("step_logs_days", 14)))
        if removed.get("screenshots") or removed.get("step_logs"):
            log(f"[CLEANUP] 清理过期文件：截图 {removed.get('screenshots', 0)} 张，步骤日志 {removed.get('step_logs', 0)} 个")
    except Exception as exc:  # noqa: BLE001
        log(f"[CLEANUP] 清理过期文件失败（忽略）：{exc}")

    run_start_iso = started.isoformat(timespec="seconds")
    selected = [p for p in PLATFORMS if not args.platforms or p[0] in args.platforms]
    ctx: dict = {
        "started": started,
        "ended": started,
        "mode": "dry_run" if args.dry_run else "submit",
        "limit": args.limit,
        "not_logged": [],
        "resume_lines": {},
        "new_keys": [],
        "new_jobs": [],
        "self_eval_line": "",
        "health_events": [],
        "issues": [],
        "error": None,
        "only_resume": bool(args.only_resume),
        "catch_up_for": catch_up_for,
        "interventions": [],
        "_before_keys": None,  # 第 2 步开始时记录已投递 keys；--only-resume 时保持 None
    }
    _mark_active(ctx)

    try:
        # 第 0 步：打开四平台 + 检查登录（未登录的平台本次跳过）
        log("--- 第 0 步：打开四个平台并检查登录 ---")
        wait_login = int(cfg_all.get("auto_login_wait_seconds", 20) or 0)
        _, out = run_script("start.py", ["--wait-seconds", str(wait_login)], log, timeout=380)
        not_logged: list[str] = []
        for line in out.splitlines():
            if "未登录" in line and "[" in line:
                not_logged.append(line.split("]")[0].lstrip("[").strip())
        if not_logged:
            log("[WARN] 未登录平台（本次跳过，需用户扫码）: " + "、".join(not_logged))
        ctx["not_logged"] = not_logged

        # 第 0.5 步：每个平台一个独立子任务，处理「上一轮投递之后」对方索要简历的会话 → 自动发送简历
        log("--- 第 0.5 步：处理上一轮投递后对方的简历索要（每平台一个子任务） ---")
        resume_args = ["--submit"] if not args.dry_run else []
        for key, name, _s_script, _a_script in selected:
            if name in not_logged:
                continue
            _, r_out = run_script("send_resumes.py", ["--platform", key] + resume_args, log, timeout=420, tail=12)
            r_text = _resume_summary(r_out)
            if r_text:
                ctx["resume_lines"][key] = r_text
            for ln in r_out.splitlines():
                if "处理异常" in ln:
                    _STEP_ISSUES.append(f"send_resumes {name}：{ln.strip()[:140]}")

        if args.only_resume:
            log("=== --only-resume：只处理简历索要，结束 ===")
            _judge_and_intervene(ctx, args, log)
            _finish_notify(ctx, args, log, t0)
            return 0

        # 第 1 步：刷新用户画像（在线简历 + 期望职位 → 规则自动同步）
        log("--- 第 1 步：刷新用户画像（平台在线简历 + 期望职位） ---")
        run_script("profile.py", ["--refresh"], log, timeout=320, tail=10)

        # 第 2 步：各平台「搜索 → 投递」——四个平台并行（各用自己平台的窗口/标签页；单平台内仍串行、节奏不变）
        before = _applied_keys()
        ctx["_before_keys"] = before
        active = [(k, n, s, a) for (k, n, s, a) in selected if n not in not_logged]
        if active:
            log(f"--- 第 2 步：{len(active)} 个平台并行执行（搜索 → 投递） ---")
            t_par = time.monotonic()
            with ThreadPoolExecutor(max_workers=len(active), thread_name_prefix="pf") as ex:
                futs = {ex.submit(_platform_chain, k, n, s, a, args, log): (k, n) for (k, n, s, a) in active}
                for fut in as_completed(futs):
                    key, name = futs[fut]
                    try:
                        fut.result()
                    except Exception as exc:  # noqa: BLE001
                        _STEP_ISSUES.append(f"{name} 平台链路异常：{type(exc).__name__}: {exc}")
                        log(f"[ERROR] {name} 平台链路异常：{type(exc).__name__}: {exc}")
            log(f"--- 第 2 步：全部平台完成，并行段耗时 {_fmt_duration(time.monotonic() - t_par)} ---")

        apps_after = _apps_snapshot()
        after = {k for k, v in apps_after.items() if isinstance(v, dict) and v.get("status") == "submitted"}
        new_keys = sorted(after - before)
        ctx["new_keys"] = new_keys
        ctx["new_jobs"] = _jobs_from_keys(new_keys)
        _write_status(ctx)
        log(f"=== 完成：本次新投递 {len(new_keys)} 个 | 按平台 {_status_counts(new_keys)} ===")
        if not_logged:
            log(f"    需要用户重新登录的平台: {'、'.join(not_logged)}")

        # 第 3 步：同步四平台投递状态 → 校准概率权重 → 投递自我评价（复盘本次投递）
        log("--- 第 3 步：同步投递状态（四平台）→ 校准概率权重 → 自我评价 ---")
        run_script("sync_outcomes.py", [], log, timeout=320, tail=10)
        _, eval_out = run_script("self_eval.py", ["--since", run_start_iso], log, timeout=150, tail=40)
        ctx["self_eval_line"] = _self_eval_summary(eval_out)
    except Exception as exc:  # noqa: BLE001
        ctx["error"] = f"{type(exc).__name__}: {exc}"
        log(f"[ERROR] 自动投递异常中断：{ctx['error']}")
        _judge_and_intervene(ctx, args, log)
        _finish_notify(ctx, args, log, t0)
        return 1

    # 第 4 步：异常判定 → 有问题就让无头 Claude 介入（判断根因、当场修复/复跑、写日志）
    log("--- 第 4 步：异常判定（有问题则自动介入） ---")
    _judge_and_intervene(ctx, args, log)
    _finish_notify(ctx, args, log, t0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
