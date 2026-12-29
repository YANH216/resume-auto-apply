# -*- coding: utf-8 -*-
"""打开指定平台的登录页（复用常驻 Chrome 窗口），等你手动扫码登录；检测到登录成功后自动退出。

浏览器窗口不会关闭，后续脚本直接复用同一个窗口。

用法:
    .venv\\Scripts\\python.exe -X utf8 login.py liepin
"""

from __future__ import annotations

import sys
import time

import core
import waits
from platforms import PLATFORMS

MAX_WAIT_SECONDS = 15 * 60


def is_logged_in(c, info) -> bool:
    url = c.url().lower()
    if any(h in url for h in info.get("logged_in_url_hints", ())):
        return True
    try:
        body = c.body_text()[:3000]
    except Exception:  # noqa: BLE001
        return False
    return any(t in body for t in ("退出登录", "你好，", "我的简历", "我的在线简历"))


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in PLATFORMS:
        print("用法: python login.py <platform>")
        print("可选:", ", ".join(f"{k}({v['name']})" for k, v in PLATFORMS.items()))
        return 1

    key = sys.argv[1]
    info = PLATFORMS[key]
    start = info.get("login_url") or info["home_url"]
    c = core.Chrome(key, start_url=start)
    try:
        if is_logged_in(c, info):
            print(f"[{info['name']}] 已经是登录状态（窗口保持打开，可直接复用）")
            return 0

        print(f"[{info['name']}] 已在 Chrome 窗口中打开 {info['home_url']}")
        print("请在 Chrome 窗口中手动完成登录（扫码 / 验证码都行），登录成功后脚本会自动退出。", flush=True)

        deadline = time.time() + MAX_WAIT_SECONDS
        while time.time() < deadline:
            if not c.alive():
                print("Chrome 窗口被关闭，未完成登录。")
                return 1
            if is_logged_in(c, info):
                print(f"[{info['name']}] 检测到登录成功，登录态保存在: {core.PROFILE_DIR / key}")
                return 0
            waits.sleep(2)

        print("等待登录超时。")
        return 1
    finally:
        c.close()


if __name__ == "__main__":
    raise SystemExit(main())
