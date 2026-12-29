# -*- coding: utf-8 -*-
"""已淘汰岗位缓存：同一岗位在 TTL 内不重复打开详情页评估。

文件：data/rejected_jobs.json
键：<platform>:<job_id>；值：{sig(卡片指纹), reason, rejected_at, title, company}
卡片指纹由 title/company/salary/location/posted/exp/edu 计算——岗位信息变了（比如更新了发布时间、改了薪资）就不会命中缓存，会重新评估。
TTL 默认 7 天，可在 config.json → rules.rejected_cache_days 调整（0=关闭缓存）。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta

import core

CACHE_FILE = core.DATA_DIR / "rejected_jobs.json"
DEFAULT_TTL_DAYS = 7


def fingerprint(job: dict) -> str:
    """岗位卡片指纹：只取会变化的展示字段；相对时间（今天/刚刚）归一化。"""
    posted = str(job.get("posted_text") or "").strip()
    if any(k in posted for k in ("今天", "今日", "刚刚", "昨日", "昨天")):
        posted = "recent"
    parts = [str(job.get(k) or "").strip() for k in ("title", "company", "salary_text", "location", "exp", "edu")]
    parts.append(posted)
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:16]


def _load_unlocked() -> dict:
    if not CACHE_FILE.exists():
        return {"rejected": {}}
    try:
        d = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {"rejected": {}}
    if not isinstance(d, dict):
        return {"rejected": {}}
    if not isinstance(d.get("rejected"), dict):
        d["rejected"] = {}
    return d


def load() -> dict:
    with core.file_lock("rejected_jobs"):
        return _load_unlocked()


def _prune(data: dict, ttl_days: int) -> None:
    cutoff = datetime.now() - timedelta(days=ttl_days)
    rejected = data.get("rejected") or {}
    for k in list(rejected.keys()):
        rec = rejected[k]
        try:
            ts = datetime.fromisoformat(str((rec or {}).get("rejected_at") or ""))
        except Exception:  # noqa: BLE001
            ts = cutoff - timedelta(seconds=1)
        if ts < cutoff:
            del rejected[k]


def is_rejected(platform: str, job: dict, ttl_days: int | None = None) -> str | None:
    """命中未过期的淘汰缓存时返回原因文本，否则 None。指纹不一致（岗位信息变了）不命中。"""
    ttl = DEFAULT_TTL_DAYS if ttl_days is None else int(ttl_days)
    if ttl <= 0:
        return None
    rec = (load().get("rejected") or {}).get(f"{platform}:{job.get('job_id')}")
    if not isinstance(rec, dict):
        return None
    try:
        ts = datetime.fromisoformat(str(rec.get("rejected_at") or ""))
    except Exception:  # noqa: BLE001
        return None
    if datetime.now() - ts > timedelta(days=ttl):
        return None
    if rec.get("sig") != fingerprint(job):
        return None
    return str(rec.get("reason") or "规则淘汰")


def mark_rejected(platform: str, job: dict, reasons: list[str] | str, ttl_days: int | None = None) -> None:
    """记录一个被详情规则/简历匹配淘汰的岗位（TTL 内不再打开详情页）。"""
    ttl = DEFAULT_TTL_DAYS if ttl_days is None else int(ttl_days)
    if ttl <= 0:
        return
    reason = reasons if isinstance(reasons, str) else "；".join(str(r) for r in (reasons or []))
    key = f"{platform}:{job.get('job_id')}"
    with core.file_lock("rejected_jobs"):
        data = _load_unlocked()
        _prune(data, ttl)
        data["rejected"][key] = {
            "job_id": str(job.get("job_id") or ""),
            "title": str(job.get("title") or "")[:120],
            "company": str(job.get("company") or "")[:120],
            "sig": fingerprint(job),
            "reason": reason[:200],
            "rejected_at": datetime.now().isoformat(timespec="seconds"),
        }
        data["updated_at"] = datetime.now().isoformat(timespec="seconds")
        core.atomic_write_json(CACHE_FILE, data)
