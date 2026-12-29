# -*- coding: utf-8 -*-
"""SKILL 入口：打开四个招聘平台标签页并检查登录态。

- 已登录 → 直接进入投递流程（本脚本会把四个平台都过一遍并打印状态）。
- 未登录 → 自动切到该平台的登录页并置前，等用户在 Chrome 窗口里扫码；
  脚本会轮询等待（最多 5 分钟），全部登录后打印 [OK] 退出。

用法:
    .venv\\Scripts\\python.exe -X utf8 start.py
"""

from __future__ import annotations

import argparse
import sys
import time

import core
import waits
from platforms import PLATFORMS

ORDER = ["liepin", "boss", "zhaopin", "job51"]
MARKERS = ("退出登录", "我的简历", "我的在线简历", "在线简历", "我的申请", "我的求职", "个人中心", "你好，", "hi,")


def _check(c, info: dict) -> bool:
    url = c.url().lower()
    if any(h in url for h in info.get("logged_in_url_hints", ())):
        return True
    try:
        body = c.body_text()[:4000]
    except Exception:  # noqa: BLE001
        return False
    low = body.lower()
    if ("登录/注册" in body or "立即登录" in body or "请登录" in body) and "你好" not in body and "退出" not in body:
        return False
    return any(m.lower() in low for m in MARKERS)


def open_and_check(key: str) -> bool:
    info = PLATFORMS[key]
    c = core.Chrome(key, start_url=info["check_url"])
    try:
        c.wait_for("document.readyState === 'complete'", timeout=40)
        try:
            c.wait_for("document.body && document.body.innerText.length > 200", timeout=15)
        except Exception:  # noqa: BLE001
            pass
        waits.sleep(1.5)
        ok = _check(c, info)
        if not ok:
            c.goto(info.get("login_url") or info["home_url"], wait=2.0)
            try:
                c.cmd("Page.bringToFront")
            except Exception:  # noqa: BLE001
                pass
            waits.sleep(1.5)
            ok = _check(c, info)
        print(f"[{info['name']}] {'✅ 已登录' if ok else '❌ 未登录 → 已打开登录页（Chrome 窗口对应标签页），请扫码登录'}")
        return ok
    finally:
        c.close()


def _tile_windows() -> None:
    """把四个平台分别展开为独立窗口并在屏幕上 2x2 平铺（同一 Chrome 进程，登录态共享）。"""
    try:
        res = core.tile_platform_windows(ORDER)
    except Exception as exc:  # noqa: BLE001
        print(f"[WARN] 四平台窗口平铺失败: {str(exc)[:150]}")
        return
    if len(res) == len(ORDER) and all(v == "ok" for v in res.values()):
        print("[OK] 四个平台界面已分别展开并 2x2 平铺到屏幕上（左上猎聘 / 右上BOSS直聘 / 左下智联招聘 / 右下前程无忧）")
    else:
        print(f"[WARN] 四平台窗口平铺未完全成功: {res}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--wait-seconds", type=float, default=300,
                    help="未登录时等待扫码的最长秒数（默认 300；定时任务传小值避免无人值守白等）")
    args = ap.parse_args()
    status = {key: open_and_check(key) for key in ORDER}
    _tile_windows()
    pending = [k for k in ORDER if not status[k]]
    if not pending:
        print("[OK] 四个平台均已登录，可以直接开始投递流程。")
        return 0

    wait_s = max(0.0, float(args.wait_seconds))
    print(f"[INFO] 等待未登录平台完成扫码（最多 {int(wait_s)} 秒）…")
    deadline = time.time() + wait_s
    while pending and time.time() < deadline:
        waits.sleep(3)
        for key in list(pending):
            info = PLATFORMS[key]
            c = core.Chrome(key)
            try:
                ok = _check(c, info)
            except Exception:  # noqa: BLE001
                ok = False
            finally:
                c.close()
            if ok:
                pending.remove(key)
                print(f"[{info['name']}] 登录成功 ✅")
    if pending:
        print("[WARN] 还没登录完成:", "、".join(PLATFORMS[k]["name"] for k in pending))
        print("       请在 Chrome 窗口里扫码登录后再运行 start.py（或直接开始下一步）。")
        return 1
    _tile_windows()
    print("[OK] 四个平台均已登录，可以直接开始投递流程。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
