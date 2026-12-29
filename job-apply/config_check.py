# -*- coding: utf-8 -*-
"""config.json 校验：启动时发现缺字段 / 占位符 / 类型错误，避免静默跑空。"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEFAULT_CONFIG = ROOT / "config.json"
PLACEHOLDER = re.compile(r"^\s*<[^>]+>\s*$")


def _has_placeholder(v) -> bool:
    if isinstance(v, str):
        return bool(PLACEHOLDER.match(v))
    if isinstance(v, list):
        return any(_has_placeholder(x) for x in v)
    if isinstance(v, dict):
        return any(_has_placeholder(k) or _has_placeholder(x) for k, x in v.items())
    return False


def validate(cfg: dict) -> tuple[list[str], list[str]]:
    """返回 (errors, warnings)。errors 会阻止自动任务运行，warnings 只提示。"""
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(cfg, dict):
        return ["config 不是 JSON 对象"], []
    if _has_placeholder(cfg):
        errors.append("config 里仍有示例占位符（<...>），请按 config.example.json 的说明填写真实配置")
    kws = cfg.get("keywords")
    if not isinstance(kws, list) or not [k for k in kws if str(k).strip()]:
        errors.append("keywords 必须是非空列表")
    for key in ("cities", "boss_cities"):
        v = cfg.get(key)
        if not isinstance(v, list) or not v:
            errors.append(f"{key} 必须是非空列表（城市码在对应平台搜索页 URL 里查）")
    for key in ("zhaopin_cities", "job51_cities"):
        v = cfg.get(key)
        if not v:
            warnings.append(f"未配置 {key}：对应平台搜索会被跳过")
    r = cfg.get("rules")
    if not isinstance(r, dict):
        errors.append("rules 缺失或不是对象")
    else:
        if not isinstance(r.get("title_include"), list) or not r.get("title_include"):
            warnings.append("rules.title_include 为空：不会按岗位名方向筛选")
        if not isinstance(r.get("expectations"), list):
            warnings.append("rules.expectations 不是列表（期望薪资为空时将由 profile.json 提供）")
        for k in ("salary_min_k", "require_months", "max_age_days", "weak_outsourcing_threshold", "salary_upper_ratio"):
            if k in r and not isinstance(r[k], (int, float)):
                errors.append(f"rules.{k} 必须是数字")
        if r.get("require_months", 0) and not isinstance(r.get("require_months"), int):
            errors.append("rules.require_months 必须是整数")
    a = cfg.get("apply")
    if not isinstance(a, dict):
        errors.append("apply 缺失或不是对象")
    else:
        dl = a.get("daily_limit", 15)
        if not isinstance(dl, int) or dl <= 0:
            errors.append("apply.daily_limit 必须是正整数")
        for k in ("min_delay_seconds", "max_delay_seconds"):
            if k in a and not isinstance(a[k], (int, float)):
                errors.append(f"apply.{k} 必须是数字")
        ar = a.get("auto_reply")
        if isinstance(ar, dict) and ar.get("enabled") and not str(ar.get("text") or ar.get("github_text") or "").strip():
            warnings.append("apply.auto_reply.enabled=true 但 text 为空：自动回复不会发送")
    it = cfg.get("intervention")
    if isinstance(it, dict):
        for k in ("timeout_seconds", "max_budget_usd", "max_per_day"):
            if k in it and not isinstance(it[k], (int, float)):
                errors.append(f"intervention.{k} 必须是数字")
    w = cfg.get("waits")
    if w is not None and not isinstance(w, dict):
        errors.append("waits 必须是对象")
    elif isinstance(w, dict):
        for k in ("scale", "max_single", "search_min", "search_max", "resume_between", "cond_timeout", "cond_interval"):
            if k in w and not isinstance(w[k], (int, float)):
                errors.append(f"waits.{k} 必须是数字")
    return errors, warnings


def load_and_validate(path: Path = DEFAULT_CONFIG) -> tuple[dict, list[str], list[str]]:
    try:
        cfg = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception as exc:  # noqa: BLE001
        return {}, [f"读取/解析 config 失败：{exc}"], []
    errors, warnings = validate(cfg)
    return cfg, errors, warnings


def main() -> int:
    ap = argparse.ArgumentParser(description="校验 config.json")
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    args = ap.parse_args()
    cfg, errors, warnings = load_and_validate(Path(args.config))
    for w in warnings:
        print(f"[WARN] {w}")
    if errors:
        for e in errors:
            print(f"[ERROR] {e}")
        return 1
    print(f"[OK] config 校验通过（{len(cfg)} 个顶层字段）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
