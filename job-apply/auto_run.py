# -*- coding: utf-8 -*-
"""自动化入口：每个中国大陆工作日 10:00 / 15:00 由计划任务调用，四个招聘平台各投 5 个岗位。

流程：工作日判断 → start.py 打开四平台并检查登录（未登录的平台本次跳过并记日志）
→ 【第 0.5 步】send_resumes.py：处理「上一轮投递之后」对方索要简历的会话（每平台一个独立子任务）
→ profile.py 刷新画像（在线简历 + 期望职位）→ 四平台各自「搜索 → 投递 --limit 5 --submit」
→ 同步投递状态 → 自我评价 → 通过 QQ 官方机器人（qq-notify）把本次执行总结发给用户。

QQ 通知配置：config.json → notify.qq（enabled / script，script 指向 qq-notify 的 notify.py）。
无论成功、失败还是异常中断，结束时都会尝试发送总结；通知失败只记日志，不影响任务结果。

用法（Windows 计划任务 JobApplyAutoTwiceDaily 调用）:
    python -X utf8 auto_run.py                # 正常：每平台 5 个，真实投递
    python -X utf8 auto_run.py --dry-run      # 演练（不带 --submit）
    python -X utf8 auto_run.py --force        # 忽略非工作日检查
    python -X utf8 auto_run.py --platforms liepin zhaopin   # 只跑指定平台
    python -X utf8 auto_run.py --only-resume  # 只处理对方索要简历
    python -X utf8 auto_run.py --no-notify    # 本次不发送 QQ 总结
日志：data/auto_runs/YYYY-MM-DD.log ；状态：data/auto_status.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import time
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PY = str(ROOT / ".venv" / "Scripts" / "python.exe")
LOG_DIR = ROOT / "data" / "auto_runs"
STATUS_FILE = ROOT / "data" / "auto_status.json"
APPS_FILE = ROOT / "data" / "applications.json"
HEALTH_FILE = ROOT / "data" / "skill_health.json"
CONFIG_FILE = ROOT / "config.json"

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
    def __init__(self) -> None:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        self.path = LOG_DIR / f"{datetime.now().strftime('%Y-%m-%d')}.log"

    def __call__(self, msg: str) -> None:
        line = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"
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
        for line in out.splitlines()[-tail:]:
            log("    " + line[:280])
        if p.returncode != 0:
            _STEP_ISSUES.append(f"{script} {' '.join(args)} 退出码 {p.returncode}".replace("  ", " "))
        return p.returncode, out
    except subprocess.TimeoutExpired:
        log(f"    [TIMEOUT] {script} 超过 {timeout} 秒")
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
            time.sleep(delay)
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
    if getattr(args, "no_notify", False):
        log("[QQ] 指定了 --no-notify，不发送执行总结")
        return
    try:
        subject, body = build_summary(ctx)
        send_qq_summary(subject, body, log)
    except Exception as exc:  # noqa: BLE001
        log(f"[QQ] 生成/发送执行总结出错：{exc}")


# ---------------------------------------------------------------- 主流程

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=5, help="每个平台本次投递数量（默认 5）")
    parser.add_argument("--dry-run", action="store_true", help="演练模式：不带 --submit")
    parser.add_argument("--force", action="store_true", help="忽略“非工作日”检查")
    parser.add_argument("--platforms", nargs="*", default=None, help="只跑指定平台: liepin boss zhaopin job51")
    parser.add_argument("--only-resume", action="store_true", help="只执行第 0.5 步（处理对方索要简历），不刷新画像/不搜索投递")
    parser.add_argument("--no-notify", action="store_true", help="本次不发送 QQ 执行总结")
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
    }

    try:
        # 第 0 步：打开四平台 + 检查登录（未登录的平台本次跳过）
        log("--- 第 0 步：打开四个平台并检查登录 ---")
        _, out = run_script("start.py", [], log, timeout=380)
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
            _finish_notify(ctx, args, log, t0)
            return 0

        # 第 1 步：刷新用户画像（在线简历 + 期望职位 → 规则自动同步）
        log("--- 第 1 步：刷新用户画像（平台在线简历 + 期望职位） ---")
        run_script("profile.py", ["--refresh"], log, timeout=320, tail=10)

        # 第 2 步：各平台 搜索 → 投递
        before = _applied_keys()
        for key, name, s_script, a_script in selected:
            if name in not_logged:
                continue
            log(f"--- {name}：搜索筛选 ---")
            run_script(s_script, [], log, timeout=600, tail=6)
            log(f"--- {name}：{'演练' if args.dry_run else '真实投递'}（最多 {args.limit} 个） ---")
            a_args = ["--limit", str(args.limit)] + ([] if args.dry_run else ["--submit"])
            run_script(a_script, a_args, log, timeout=1500, tail=20)

        apps_after = _apps_snapshot()
        after = {k for k, v in apps_after.items() if isinstance(v, dict) and v.get("status") == "submitted"}
        new_keys = sorted(after - before)
        new_jobs: list[dict] = []
        for key in new_keys:
            pf = key.split(":", 1)[0]
            rec = apps_after.get(key) or {}
            new_jobs.append({
                "platform": PLATFORM_NAMES.get(pf, pf),
                "title": str(rec.get("title") or "").strip(),
                "company": str(rec.get("company") or "").strip(),
                "salary": str(rec.get("salary") or "").strip(),
                "location": str(rec.get("location") or "").strip(),
            })
        ctx["new_keys"] = new_keys
        ctx["new_jobs"] = new_jobs

        summary = {
            "finished_at": datetime.now().isoformat(timespec="seconds"),
            "mode": "dry_run" if args.dry_run else "submit",
            "limit_per_platform": args.limit,
            "not_logged": not_logged,
            "new_submitted": len(new_keys),
            "new_submitted_by_platform": {
                p[0]: sum(1 for k in new_keys if k.startswith(p[0] + ":")) for p in PLATFORMS
            },
            "new_keys": new_keys,
        }
        try:
            STATUS_FILE.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
        log(f"=== 完成：本次新投递 {len(new_keys)} 个 | 按平台 {summary['new_submitted_by_platform']} ===")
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
        _finish_notify(ctx, args, log, t0)
        return 1

    _finish_notify(ctx, args, log, t0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
