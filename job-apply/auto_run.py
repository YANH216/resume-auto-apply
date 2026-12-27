# -*- coding: utf-8 -*-
"""自动化入口：每个中国大陆工作日 10:00 / 15:00 由计划任务调用，四个招聘平台各投 5 个岗位。

流程：工作日判断 → start.py 打开四平台并检查登录（未登录的平台本次跳过并记日志）
→ 【第 0.5 步】send_resumes.py：处理「上一轮投递之后」对方索要简历的会话（每平台一个独立子任务）
→ profile.py 刷新画像（在线简历 + 期望职位）→ 四平台各自「搜索 → 投递 --limit 5 --submit」。

用法（一般由 Windows 计划任务 JobApplyAutoTwiceDaily 调用 run_auto.ps1）:
    python -X utf8 auto_run.py                # 正常：每平台 5 个，真实投递
    python -X utf8 auto_run.py --dry-run      # 演练（不带 --submit）
    python -X utf8 auto_run.py --force        # 忽略非工作日检查
    python -X utf8 auto_run.py --platforms liepin zhaopin   # 只跑指定平台
日志：data/auto_runs/YYYY-MM-DD.log ；状态：data/auto_status.json
"""

from __future__ import annotations

import argparse
import json
import subprocess
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PY = str(ROOT / ".venv" / "Scripts" / "python.exe")
LOG_DIR = ROOT / "data" / "auto_runs"
STATUS_FILE = ROOT / "data" / "auto_status.json"
APPS_FILE = ROOT / "data" / "applications.json"

PLATFORMS = [
    ("liepin", "猎聘", "search.py", "apply.py"),
    ("boss", "BOSS直聘", "boss_search.py", "boss_apply.py"),
    ("zhaopin", "智联招聘", "zhaopin_search.py", "zhaopin_apply.py"),
    ("job51", "前程无忧", "job51_search.py", "job51_apply.py"),
]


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
        return p.returncode, out
    except subprocess.TimeoutExpired:
        log(f"    [TIMEOUT] {script} 超过 {timeout} 秒")
        return 1, ""
    except Exception as exc:  # noqa: BLE001
        log(f"    [ERROR] {exc}")
        return 1, ""


def _applied_keys() -> set[str]:
    try:
        d = json.loads(APPS_FILE.read_text(encoding="utf-8"))
        return {k for k, v in d.get("applied", {}).items()
                if isinstance(v, dict) and v.get("status") == "submitted"}
    except Exception:  # noqa: BLE001
        return set()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=5, help="每个平台本次投递数量（默认 5）")
    parser.add_argument("--dry-run", action="store_true", help="演练模式：不带 --submit")
    parser.add_argument("--force", action="store_true", help="忽略“非工作日”检查")
    parser.add_argument("--platforms", nargs="*", default=None, help="只跑指定平台: liepin boss zhaopin job51")
    parser.add_argument("--only-resume", action="store_true", help="只执行第 0.5 步（处理对方索要简历），不刷新画像/不搜索投递")
    args = parser.parse_args()

    log = _Log()
    today = date.today()
    log(f"=== 自动投递开始 | {datetime.now():%Y-%m-%d %H:%M} | 每平台 {args.limit} 个 | "
        f"{'演练(dry-run)' if args.dry_run else '真实投递'} ===")
    if not args.force and not is_cn_workday(today):
        log(f"{today} 不是中国大陆工作日（周末/法定节假日），跳过本次。")
        return 0

    # 第 0 步：打开四平台 + 检查登录（未登录的平台本次跳过）
    log("--- 第 0 步：打开四个平台并检查登录 ---")
    _, out = run_script("start.py", [], log, timeout=380)
    not_logged: list[str] = []
    for line in out.splitlines():
        if "未登录" in line and "[" in line:
            not_logged.append(line.split("]")[0].lstrip("[").strip())
    if not_logged:
        log("[WARN] 未登录平台（本次跳过，需用户扫码）: " + "、".join(not_logged))

    selected = [p for p in PLATFORMS if not args.platforms or p[0] in args.platforms]

    # 第 0.5 步：每个平台一个独立子任务，处理「上一轮投递之后」对方索要简历的会话 → 自动发送简历
    log("--- 第 0.5 步：处理上一轮投递后对方的简历索要（每平台一个子任务） ---")
    resume_args = ["--submit"] if not args.dry_run else []
    for key, name, _s_script, _a_script in selected:
        if name in not_logged:
            continue
        run_script("send_resumes.py", ["--platform", key] + resume_args, log, timeout=420, tail=12)

    if args.only_resume:
        log("=== --only-resume：只处理简历索要，结束 ===")
        return 0


    # 第 1 步：刷新用户画像（在线简历 + 期望职位 → 规则自动同步）
    log("--- 第 1 步：刷新用户画像（平台在线简历 + 期望职位） ---")
    run_script("profile.py", ["--refresh"], log, timeout=320, tail=10)

    # 第 2 步：各平台 搜索 → 投递
    before = _applied_keys()
    run_start_iso = datetime.now().isoformat(timespec="seconds")
    for key, name, s_script, a_script in selected:
        if name in not_logged:
            continue
        log(f"--- {name}：搜索筛选 ---")
        run_script(s_script, [], log, timeout=600, tail=6)
        log(f"--- {name}：{'演练' if args.dry_run else '真实投递'}（最多 {args.limit} 个） ---")
        a_args = ["--limit", str(args.limit)] + ([] if args.dry_run else ["--submit"])
        run_script(a_script, a_args, log, timeout=1500, tail=20)

    after = _applied_keys()
    new_keys = sorted(after - before)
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
    run_script("self_eval.py", ["--since", run_start_iso], log, timeout=150, tail=40)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
