# -*- coding: utf-8 -*-
"""快速确认某平台登录态是否有效（会打开一次 Chrome 窗口，几秒后自动关闭）。

用法:
    .venv\\Scripts\\python.exe -X utf8 check_login.py liepin
"""

from __future__ import annotations

import sys

import core
from platforms import PLATFORMS

LOGGED_IN_TEXTS = ("退出登录", "我的简历", "我的在线简历", "个人中心", "我的申请", "消息")


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in PLATFORMS:
        print("用法: python check_login.py <platform>")
        print("可选:", ", ".join(PLATFORMS))
        return 1

    key = sys.argv[1]
    info = PLATFORMS[key]
    c = core.Chrome(key, start_url=info["home_url"])
    try:
        c.wait_for("document.readyState === 'complete'", timeout=30)
        core.human_pause(1.0, 2.0)
        try:
            c.goto(info["check_url"], wait=2.5, timeout=40)
        except Exception as exc:  # noqa: BLE001
            print("[WARN] 跳转 check_url 失败:", exc)

        url = c.url()
        title = c.title()
        body = c.body_text()[:20000]

        redirected_to_login = any(h in url.lower() for h in info["login_url_hints"])
        has_logged_in_text = any(t in body for t in LOGGED_IN_TEXTS) or any(
            h in url.lower() for h in info.get("logged_in_url_hints", ())
        )

        print("url  :", url)
        print("title:", title)
        if redirected_to_login:
            print("结论 : ❌ 未登录（被重定向到登录页）")
        elif has_logged_in_text:
            print("结论 : ✅ 看起来已登录")
        else:
            print(f"结论 : ⚠️ 无法确定，请看截图 data/check_{key}.png")

        c.screenshot(core.DATA_DIR / f"check_{key}.png")
        return 0
    finally:
        c.close()


if __name__ == "__main__":
    raise SystemExit(main())
