# -*- coding: utf-8 -*-
"""统一的等待 / 节奏参数（所有 sleep 走这里，配置在 config.json → waits，可选）。

配置项（都可省略）：
  waits.scale             全局等待倍率（默认 1.0；调小可加速、调大更保守）
  waits.max_single        单次等待上限秒（默认 60）
  waits.search_min/max    搜索翻页/关键词之间的间隔（默认 1.5~3.0 秒）
  waits.apply_min/max     投递间隔（不配则用 config.apply.min_delay_seconds / max_delay_seconds）
  waits.resume_between    同一会话处理后的间隔（默认 2.5 秒）
  waits.cond_timeout      条件等待默认超时秒（默认 20）
  waits.cond_interval     条件等待轮询间隔秒（默认 0.3）
"""
from __future__ import annotations

import json
import random
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG_FILE = ROOT / "config.json"
_lock = threading.Lock()
_cache = {"mtime": None, "waits": {}, "apply": {}}


def _load() -> dict:
    try:
        m = CONFIG_FILE.stat().st_mtime
    except OSError:
        return _cache
    with _lock:
        if _cache.get("mtime") == m:
            return _cache
        try:
            cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
        except Exception:  # noqa: BLE001
            cfg = {}
        w = cfg.get("waits") if isinstance(cfg, dict) and isinstance(cfg.get("waits"), dict) else {}
        a = cfg.get("apply") if isinstance(cfg, dict) and isinstance(cfg.get("apply"), dict) else {}
        _cache.update({"mtime": m, "waits": w, "apply": a})
        return _cache


def cfg() -> dict:
    return dict(_load().get("waits") or {})


def _f(key: str, default: float) -> float:
    try:
        return float(cfg().get(key, default))
    except Exception:  # noqa: BLE001
        return float(default)


def scale() -> float:
    return max(0.0, _f("scale", 1.0))


def max_single() -> float:
    return max(0.0, _f("max_single", 60.0))


def sleep_raw(seconds: float) -> None:
    """原样睡眠（不套倍率），给已经算好延迟的调用方用。"""
    try:
        s = float(seconds)
    except Exception:  # noqa: BLE001
        return
    if s > 0:
        time.sleep(s)


def sleep(seconds: float, jitter: float = 0.0) -> None:
    """统一的等待入口：套全局倍率、可选抖动和单次上限。"""
    try:
        s = float(seconds)
    except Exception:  # noqa: BLE001
        return
    if s <= 0:
        return
    if jitter:
        s += random.uniform(0, float(jitter))
    s = min(s * scale(), max_single())
    if s > 0:
        time.sleep(s)


def _uniform(lo: float, hi: float) -> float:
    try:
        lo, hi = float(lo), float(hi)
    except Exception:  # noqa: BLE001
        return 0.0
    if hi < lo:
        lo, hi = hi, lo
    return min(random.uniform(lo, hi) * scale(), max_single())


def search_delay() -> float:
    return _uniform(_f("search_min", 1.5), _f("search_max", 3.0))


def wait_search() -> None:
    sleep_raw(search_delay())


def apply_delay() -> float:
    a = _load().get("apply") or {}
    lo = cfg().get("apply_min", a.get("min_delay_seconds", 20))
    hi = cfg().get("apply_max", a.get("max_delay_seconds", 45))
    return _uniform(lo, hi)


def wait_apply() -> None:
    sleep_raw(apply_delay())


def resume_delay() -> float:
    return min(max(0.0, _f("resume_between", 2.5)) * scale(), max_single())


def wait_resume() -> None:
    sleep_raw(resume_delay())


def wait_until(c, expression: str, timeout: float | None = None, interval: float | None = None) -> bool:
    """条件等待（替代固定 sleep）：轮询表达式直到为真；超时/轮询间隔可配置。"""
    t = timeout if timeout is not None else _f("cond_timeout", 20.0)
    iv = interval if interval is not None else _f("cond_interval", 0.3)
    try:
        return bool(c.wait_for(expression, timeout=float(t), interval=float(iv)))
    except Exception:  # noqa: BLE001
        return False
