# -*- coding: utf-8 -*-
"""侦察一个岗位详情页：导出候选按钮、整页截图、HTML，供编写投递逻辑用。

用法:
    .venv\\Scripts\\python.exe -X utf8 recon.py liepin <job_url>
    .venv\\Scripts\\python.exe -X utf8 recon.py liepin --search "前端"
"""

from __future__ import annotations

import json
import sys
from datetime import datetime

import core
from platforms import PLATFORMS

CANDIDATE_JS = r"""
(() => {
  const out = [];
  const els = document.querySelectorAll('button, a, [role=button], [class*=btn], [class*=button], span, div, li');
  for (const el of els) {
    const t = (el.innerText || '').trim();
    if (!t || t.length > 30) continue;
    if (!/投递|申请|沟通|聊聊|立即|继续|已投递|已申请|打招呼|收藏|登录|注册|不合适|感兴趣/.test(t)) continue;
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) continue;
    let cls = '';
    try { cls = (el.className && el.className.toString ? el.className.toString() : ''); } catch (e) {}
    out.push({
      tag: el.tagName.toLowerCase(),
      text: t,
      cls: cls.slice(0, 160),
      id: el.id || '',
      href: el.getAttribute('href') || ''
    });
  }
  return out;
})()
"""


def main() -> int:
    if len(sys.argv) < 3 or sys.argv[1] not in PLATFORMS:
        print("用法: python recon.py <platform> <job_url>")
        print("  或: python recon.py <platform> --search <关键字>")
        return 1

    key = sys.argv[1]
    info = PLATFORMS[key]
    target = sys.argv[2]
    if target == "--search":
        kw = sys.argv[3] if len(sys.argv) > 3 else "前端"
        url = info.get("search_url", info["home_url"]).replace("{kw}", kw)
    else:
        url = target

    c = core.Chrome(key, start_url=url)
    try:
        c.wait_for("document.readyState === 'complete'", timeout=40)
        the_page_url = c.url()
        the_page_title = c.title()
        the_html = c.js("document.documentElement.outerHTML") or ""
        the_body = c.body_text()[:3000]
        cands = c.js(CANDIDATE_JS) or []

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_dir = core.RECON_DIR / f"{key}_{stamp}"
        out_dir.mkdir(parents=True, exist_ok=True)
        c.screenshot(out_dir / "page.png")
        (out_dir / "page.html").write_text(the_html, encoding="utf-8")
        (out_dir / "body_excerpt.txt").write_text(the_body, encoding="utf-8")

        seen = set()
        uniq = []
        for cand in cands:
            sig = (cand["tag"], cand["text"], cand["cls"][:60])
            if sig in seen:
                continue
            seen.add(sig)
            uniq.append(cand)
        (out_dir / "candidates.json").write_text(
            json.dumps(uniq, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        print("title:", the_page_title)
        print("url  :", the_page_url)
        print(f"候选按钮 {len(uniq)} 个。已保存到: {out_dir}")
        for cand in uniq[:40]:
            print(f" - {cand['tag']:6s} | {cand['text']} | {cand['cls'][:70]}")
        return 0
    finally:
        c.close()


if __name__ == "__main__":
    raise SystemExit(main())
