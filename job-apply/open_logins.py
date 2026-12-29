# -*- coding: utf-8 -*-
"""在共用的常驻 Chrome 窗口里，为 BOSS直聘 / 智联招聘 / 前程无忧 各打开一个登录标签页。"""

from __future__ import annotations

import time

import core
import waits
from platforms import PLATFORMS

TARGETS = ["boss", "zhaopin", "job51"]


def main() -> int:
    for key in TARGETS:
        info = PLATFORMS[key]
        url = info.get("login_url") or info["home_url"]
        try:
            c = core.Chrome(key, start_url=url)
            try:
                waits.sleep(2)
                print(f"[{info['name']}] 已打开: {c.url()[:90]} | {c.title()[:40]}")
            finally:
                c.close()
        except Exception as exc:  # noqa: BLE001
            print(f"[{info['name']}] 打开失败: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
