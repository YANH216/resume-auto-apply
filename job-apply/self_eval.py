# -*- coding: utf-8 -*-
"""投递后自我评价 + 概率权重校准（持续优化闭环）。

指标（基于投递时记录的数据 + 用户画像 data/profile.json）：
- 简历匹配度 resume_match_pct (0-100)：JD 命中的简历技能词数 / 6 封顶
- 面试邀约概率估算 interview_prob_pct (0-100，启发式)：
    简历匹配 40% + HR活跃度 15% + 岗位新鲜度 10% + 薪资期望匹配 10%
    + 经验匹配 10% + 学历匹配 5% + 直招/猎头 5% + 详情页质量 5%
    → 原始概率 prob_raw = 100 × 0.55 × 加权分（封顶 70）
- **概率校准**：读取 data/self_eval/outcomes.json（sync_outcomes.py 从四平台“我的投递/消息”同步的真实状态），
    对已成熟样本（有面试邀约/被查看/不合适，或投递满 3 天）计算观测邀约率，与模型预测均值做贝叶斯平滑，
    得到校准系数 scale（0.6~1.4）存到 data/self_eval/weights.json，之后的面试邀约概率 = prob_raw × scale。

输出：data/self_eval/latest.md、report_*.md、history.json、learning.json、weights.json

用法:
    python -X utf8 self_eval.py                       # 评估全部已投递岗位（累计复盘 + 校准）
    python -X utf8 self_eval.py --since 2026-12-28T10:00:00   # 只报告该时间之后投递的（auto_run 用）
"""

from __future__ import annotations

import argparse
import json
import re
from datetime import datetime
from pathlib import Path

import core
import rules

EVAL_DIR = core.DATA_DIR / "self_eval"
HISTORY_FILE = EVAL_DIR / "history.json"
LEARNING_FILE = EVAL_DIR / "learning.json"
WEIGHTS_FILE = EVAL_DIR / "weights.json"
OUTCOMES_FILE = EVAL_DIR / "outcomes.json"
LATEST_MD = EVAL_DIR / "latest.md"

MATURE_DAYS = 3      # 投递满几天仍无进展才算“未邀约”样本
ALPHA_PRIOR = 20     # 贝叶斯先验强度（样本少时不要大幅调整）
SCALE_MIN, SCALE_MAX = 0.6, 1.4


def _load_json(path: Path, default):
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        pass
    return default


def _job_index() -> dict:
    idx: dict = {}
    for fname in ("jobs.json", "jobs_boss.json", "jobs_zhaopin.json", "jobs_job51.json"):
        data = _load_json(core.DATA_DIR / fname, {})
        for j in data.get("jobs", []) or []:
            if j.get("job_id"):
                idx[j["job_id"]] = j
    return idx


def _factor_freshness(posted: str) -> tuple[float, str]:
    d = rules.parse_days(posted or "")
    if d is None:
        return 0.5, "发布时间未知"
    if d <= 3:
        return 1.0, f"{d}天内发布"
    if d <= 7:
        return 0.8, f"{d}天前发布"
    if d <= 30:
        return 0.5, f"{d}天前发布"
    return 0.25, f"{d}天前发布"


def _factor_active(active: str) -> tuple[float, str]:
    d = rules.parse_days(active or "")
    if d is None:
        return 0.5, "活跃度未知"
    if d <= 1:
        return 1.0, "HR近期活跃"
    if d <= 3:
        return 0.85, "HR 3天内活跃"
    if d <= 7:
        return 0.7, "HR 7天内活跃"
    if d <= 14:
        return 0.5, "HR 2周内活跃"
    return 0.25, f"HR约{d}天未上线"


def _factor_salary(salary_text: str, location: str) -> tuple[float, str]:
    smin, smax = rules.parse_salary(salary_text or "")
    if smin is None:
        return 0.5, "薪资未标注"
    exp_min = None
    for e in (rules.load_profile().get("expectations") or []):
        names = [e.get("city", "")] + list(e.get("aliases", []))
        if any(n and n in (location or "") for n in names):
            exp_min = e.get("salary_min_k")
            break
    if exp_min is None:
        return 0.8, f"薪资 {smin:g}K"
    if smin >= exp_min:
        return 1.0, f"薪资 {smin:g}K ≥ 期望 {exp_min:g}K"
    if smax is not None and smax >= exp_min:
        return 0.8, f"薪资 {smin:g}-{smax:g}K（覆盖期望 {exp_min:g}K）"
    return 0.5, f"薪资低于期望 {exp_min:g}K"


def _factor_exp(exp: str) -> tuple[float, str]:
    e = exp or ""
    if not e:
        return 0.7, "经验要求未知"
    if re.search(r"3-5年|3-6年|5-10年|3年以上|5年以上|经验不限|1-5年", e):
        return 1.0, f"经验 {e}"
    if "1-3年" in e:
        return 0.6, f"经验 {e}"
    return 0.7, f"经验 {e}"


def _factor_edu(edu: str) -> tuple[float, str]:
    e = edu or ""
    if not e:
        return 0.8, "学历要求未知"
    if e in ("硕士", "博士"):
        return 0.3, f"学历 {e}"
    return 1.0, f"学历 {e}"


def evaluate_one(applied: dict, log: dict, card: dict) -> dict:
    """计算单个岗位的指标（prob_raw 未校准；调用方再乘 scale 得到最终概率）。"""
    jid = applied.get("job_id")
    title = applied.get("title") or log.get("title") or ""
    company = applied.get("company") or log.get("company") or ""
    salary = log.get("salary_text") or applied.get("salary") or ""
    location = log.get("location") or applied.get("location") or ""

    pos = log.get("fit_positive") or []
    if pos:
        match_pct = min(100, round(100 * len(pos) / 6))
        match_basis = "命中：" + "、".join(pos[:6])
    elif log.get("score"):
        match_pct = min(100, int(log.get("score") or 0) * 5)
        match_basis = f"按相关度分数估算（{log.get('score')}）"
    else:
        match_pct = 50
        match_basis = "缺少技能命中记录（估算）"

    f_active, d_active = _factor_active(log.get("active_text") or "")
    f_fresh, d_fresh = _factor_freshness(log.get("posted_text") or "")
    f_sal, d_sal = _factor_salary(salary, location)
    f_exp, d_exp = _factor_exp((card or {}).get("exp") or "")
    f_edu, d_edu = _factor_edu((card or {}).get("edu") or "")
    is_headhunter = any("猎头" in str(t) for t in (log.get("tags") or []))
    f_src, d_src = (0.9, "猎头岗") if is_headhunter else (1.0, "企业直招")
    dv = log.get("detail_verdict")
    f_qual, d_qual = (1.0, "详情复核通过") if dv == "ok" else (0.85, "有弱信号提醒")

    weighted = (
        0.40 * (match_pct / 100) + 0.15 * f_active + 0.10 * f_fresh + 0.10 * f_sal
        + 0.10 * f_exp + 0.05 * f_edu + 0.05 * f_src + 0.05 * f_qual
    )
    prob_raw = max(5, min(70, round(100 * 0.55 * weighted)))
    platform = (applied.get("_key") or "").split(":", 1)[0] or "?"

    return {
        "platform": platform, "job_id": jid, "title": title, "company": company,
        "salary": salary, "location": location,
        "submitted_at": applied.get("submitted_at"), "url": applied.get("url"),
        "resume_match_pct": match_pct, "match_basis": match_basis,
        "prob_raw": prob_raw, "interview_prob_pct": prob_raw,
        "factors": {"hr_active": d_active, "freshness": d_fresh, "salary": d_sal,
                    "exp": d_exp, "edu": d_edu, "source": d_src, "quality": d_qual},
    }


def calibrate(all_jobs: list[dict], outcomes: dict) -> dict:
    """用真实投递状态校准：scale = 平滑后的观测邀约率 / 模型预测均值（限制 0.6~1.4）。"""
    now = datetime.now()
    labeled: list[tuple[dict, str]] = []
    for j in all_jobs:
        key = f"{j['platform']}:{j['job_id']}"
        oc = outcomes.get(key)
        if not oc:
            continue
        st = oc.get("state")
        if st in ("interview", "viewed", "rejected"):
            labeled.append((j, st))
        elif st == "submitted":
            # 投递满 MATURE_DAYS 天仍无进展的才算“未邀约”样本
            try:
                sat = datetime.fromisoformat(j.get("submitted_at") or "")
                if (now - sat).days >= MATURE_DAYS:
                    labeled.append((j, st))
            except Exception:  # noqa: BLE001
                pass
    n = len(labeled)
    k = sum(1 for _, st in labeled if st == "interview")
    prior_mean = (sum(j["prob_raw"] for j, _ in labeled) / n / 100.0) if n else 0.0
    if n > 0 and prior_mean > 0:
        smoothed = (k + ALPHA_PRIOR * prior_mean) / (n + ALPHA_PRIOR)
        scale = smoothed / prior_mean
        scale = max(SCALE_MIN, min(SCALE_MAX, scale))
    else:
        scale = 1.0
    from collections import Counter
    cnt = Counter(v.get("state") for v in outcomes.values())
    weights = {
        "updated_at": now.isoformat(timespec="seconds"),
        "scale": round(scale, 3),
        "n_labeled": n,
        "interviews": k,
        "prior_mean": round(prior_mean, 3),
        "outcome_counts": dict(cnt),
        "mature_days": MATURE_DAYS,
    }
    EVAL_DIR.mkdir(parents=True, exist_ok=True)
    WEIGHTS_FILE.write_text(json.dumps(weights, ensure_ascii=False, indent=2), encoding="utf-8")
    return weights


def _markdown(report: dict) -> str:
    lines = [
        f"# 投递自我评价报告（{report['ts']}）",
        "",
        f"- 评估岗位数：**{report['count']}**（{'本次' if report.get('scope') == 'run' else '累计'}）",
        f"- 平均简历匹配度：**{report['avg_match']} / 100**｜平均面试邀约概率估算：**{report['avg_prob']}%**",
    ]
    if report.get("trend"):
        t = report["trend"]
        lines.append(f"- 趋势（对比上次）：简历匹配 {t['match_delta']:+d}｜邀约概率 {t['prob_delta']:+d}")
    cal = report.get("calibration") or {}
    if cal:
        oc = cal.get("outcome_counts") or {}
        lines += [
            "",
            "## 概率校准（真实投递状态反馈）",
            "",
            f"- 已同步投递状态：{sum(oc.values())} 个（面试邀约 {oc.get('interview', 0)}｜被查看 {oc.get('viewed', 0)}｜"
            f"不合适 {oc.get('rejected', 0)}｜已投递 {oc.get('submitted', 0)}）",
            f"- 参与校准样本：{cal.get('n_labeled', 0)} 个（有进展的，或投递满 {cal.get('mature_days', MATURE_DAYS)} 天的）",
            f"- 校准系数：**×{cal.get('scale', 1.0)}**（观测/预测={cal.get('prior_mean', 0)}，邀约 {cal.get('interviews', 0)} 个）",
        ]
    lines += ["", "## 逐岗评估", "", "| 平台 | 岗位 | 公司 | 薪资 | 简历匹配 | 邀约概率 | 状态 | 主要依据 |",
              "|---|---|---|---|---:|---:|---|---|"]
    for j in sorted(report["jobs"], key=lambda x: -x["interview_prob_pct"]):
        basis = "；".join(str(x) for x in j["factors"].values())
        lines.append(f"| {j['platform']} | {j['title']} | {j['company']} | {j['salary'] or '—'} | "
                     f"{j['resume_match_pct']} | {j['interview_prob_pct']}% | {j.get('outcome', '—')} | {basis} |")
    lines += ["", "## 优化建议", ""]
    lines += [f"- {s}" for s in report["suggestions"]]
    lines += ["", "> 说明：邀约概率是基于简历匹配、HR 活跃度、发布时间、薪资/经验/学历/直招等信号的**启发式估算**，"
                  "并会用真实投递状态（面试邀约/被查看/不合适）校准；用于岗位间横向比较，不代表真实结果。"
                  "每次投递累计进 `history.json` 与 `learning.json`。"]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--since", default=None, help="ISO 时间，只报告该时间之后投递的岗位；不传=全部累计")
    args = parser.parse_args()

    EVAL_DIR.mkdir(parents=True, exist_ok=True)
    apps = _load_json(core.APPLICATIONS_FILE, {})
    applied = apps.get("applied", {}) or {}
    logs = apps.get("log", []) or []
    idx = _job_index()

    log_by_job: dict = {}
    for e in logs:
        if isinstance(e, dict) and e.get("status") == "submitted" and e.get("job_id"):
            log_by_job[e["job_id"]] = e

    all_jobs: list[dict] = []
    for key, rec in applied.items():
        if not isinstance(rec, dict) or rec.get("status") != "submitted":
            continue
        rec2 = dict(rec)
        rec2["_key"] = key
        jid = rec.get("job_id")
        all_jobs.append(evaluate_one(rec2, log_by_job.get(jid, {}), idx.get(jid, {})))

    # 校准：读取状态 → 计算 scale → 应用到所有岗位
    outcomes = (_load_json(OUTCOMES_FILE, {}) or {}).get("items", {}) or {}
    weights = calibrate(all_jobs, outcomes) if all_jobs else {"scale": 1.0, "n_labeled": 0, "outcome_counts": {}}
    scale = float(weights.get("scale", 1.0))
    state_label = {"interview": "面试邀约", "viewed": "被查看", "rejected": "不合适", "submitted": "已投递"}
    for j in all_jobs:
        key = f"{j['platform']}:{j['job_id']}"
        j["interview_prob_pct"] = max(5, min(80, round(j["prob_raw"] * scale)))
        oc = outcomes.get(key)
        j["outcome"] = state_label.get(oc.get("state"), oc.get("state")) if oc else "—"

    jobs = [j for j in all_jobs if not args.since or (j.get("submitted_at") or "") >= args.since]
    if not jobs:
        print("[self_eval] 没有需要评估的投递记录。")
        return 0

    count = len(jobs)
    avg_match = round(sum(j["resume_match_pct"] for j in jobs) / count)
    avg_prob = round(sum(j["interview_prob_pct"] for j in jobs) / count)

    history = _load_json(HISTORY_FILE, {"runs": []})
    runs = history.get("runs", [])
    prev = runs[-1] if runs else None
    trend = None
    if prev and args.since:
        trend = {
            "match_delta": avg_match - int(prev.get("avg_match", avg_match)),
            "prob_delta": avg_prob - int(prev.get("avg_prob", avg_prob)),
        }

    per_platform: dict = {}
    for j in jobs:
        p = j["platform"]
        d = per_platform.setdefault(p, {"count": 0, "match": 0, "prob": 0})
        d["count"] += 1
        d["match"] += j["resume_match_pct"]
        d["prob"] += j["interview_prob_pct"]
    for d in per_platform.values():
        d["avg_match"] = round(d["match"] / d["count"])
        d["avg_prob"] = round(d["prob"] / d["count"])

    suggestions: list[str] = []
    if avg_match < 60:
        suggestions.append("简历与 JD 的技能词重合偏弱：可把简历里已有但未写满的高频词（如 JD 高频技能）补进项目/能力描述，或调整搜索关键词。")
    if avg_prob < 35:
        suggestions.append("整体邀约概率估算偏低：下次优先投「3 天内发布 + HR 近期活跃 + 直招」的岗位，或适当提高薪资/城市底线。")
    zero = [p for p in ("liepin", "boss", "zhaopin", "job51") if p not in per_platform]
    if zero:
        suggestions.append(f"以下平台本次 0 投递：{', '.join(zero)} —— 可检查对应平台是否有符合条件的新岗位，或补充关键词。")
    top = sorted(jobs, key=lambda x: -x["interview_prob_pct"])[:3]
    if any(j["interview_prob_pct"] >= 50 for j in top):
        suggestions.append("高概率岗位：" + "；".join(f"{j['title']}（{j['company']}，{j['interview_prob_pct']}%）" for j in top[:3])
                           + " —— 这类信号组合（直招/活跃 HR/近 3 天/高匹配）下次优先投。")
    if not suggestions:
        suggestions.append("各项指标正常，继续保持当前策略并关注回复情况。")

    ts = datetime.now().isoformat(timespec="seconds")
    report = {
        "ts": ts, "since": args.since, "scope": "run" if args.since else "all",
        "count": count, "avg_match": avg_match, "avg_prob": avg_prob,
        "trend": trend, "per_platform": per_platform,
        "calibration": weights, "jobs": jobs, "suggestions": suggestions,
    }
    md = _markdown(report)
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    (EVAL_DIR / f"report_{stamp}.md").write_text(md, encoding="utf-8")
    LATEST_MD.write_text(md, encoding="utf-8")

    runs.append({
        "ts": ts, "scope": report["scope"], "count": count,
        "avg_match": avg_match, "avg_prob": avg_prob,
        "scale": scale, "per_platform": per_platform,
        "job_ids": [j["job_id"] for j in jobs],
    })
    history["runs"] = runs[-100:]
    HISTORY_FILE.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")

    learning = _load_json(LEARNING_FILE, {})
    learning.update({
        "updated_at": ts, "total_runs": len(runs),
        "total_evaluated": sum(r.get("count", 0) for r in runs),
        "last_avg_match": avg_match, "last_avg_prob": avg_prob,
        "last_per_platform": per_platform, "last_suggestions": suggestions,
        "calibration": {"scale": scale, "n_labeled": weights.get("n_labeled", 0),
                        "outcome_counts": weights.get("outcome_counts", {})},
    })
    LEARNING_FILE.write_text(json.dumps(learning, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"[self_eval] 评估 {count} 个投递｜平均简历匹配 {avg_match}/100｜平均邀约概率估算 {avg_prob}%（校准系数 ×{scale}，成熟样本 {weights.get('n_labeled', 0)} 个）")
    for j in sorted(jobs, key=lambda x: -x["interview_prob_pct"]):
        print(f"   - {j['title']}｜{j['company']}｜匹配 {j['resume_match_pct']}｜概率 {j['interview_prob_pct']}%｜状态 {j.get('outcome')}")
    for s in suggestions:
        print("   * 建议:", s)
    print(f"[self_eval] 报告已写入 {LATEST_MD}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
