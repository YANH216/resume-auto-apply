# -*- coding: utf-8 -*-
"""诊断：打开某平台首页，等几秒后截图并输出 URL/标题/正文长度，然后自动关闭。

用法:
    .venv\\Scripts\\python.exe -X utf8 diag.py liepin
"""

from __future__ import annotations

import sys

import core
from platforms import PLATFORMS


def main() -> int:
    key = sys.argv[1] if len(sys.argv) > 1 else "liepin"
    info = PLATFORMS[key]
    c = core.Chrome(key, start_url=info["home_url"])
    try:
        c.wait_for("document.readyState === 'complete'", timeout=40)
        c.wait_for("document.body && document.body.innerText.trim().length > 0", timeout=10)
        print("url  :", c.url())
        print("title:", c.title())
        text = c.body_text().strip()
        print("body chars:", len(text), "| excerpt:", text[:120].replace("\n", " "))
        out = core.DATA_DIR / f"diag_{key}.png"
        c.screenshot(out)
        print("screenshot:", out)
        return 0
    finally:
        c.close()


if __name__ == "__main__":
    raise SystemExit(main())
