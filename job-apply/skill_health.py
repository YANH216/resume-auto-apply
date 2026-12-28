# -*- coding: utf-8 -*-
"""技能健康度 / 改版预警。

运行中遇到「招聘网站布局更新或策略变化」的迹象（解析不到岗位卡片、投递按钮/弹窗找不到、
被验证页拦住等）时调用 note()：
  - 在终端打印 [SKILL_UPDATE_NEEDED] 提示用户需要更新 SKILL；
  - 追加记录到 data/skill_health.json，方便回看。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
HEALTH_FILE = DATA_DIR / "skill_health.json"


def note(platform: str, reason: str, detail: str = "") -> None:
    try:
        import core  # 同目录的 core（提供跨进程文件锁，防止并行投递时丢事件）
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with core.file_lock("skill_health"):
            data = json.loads(HEALTH_FILE.read_text(encoding="utf-8")) if HEALTH_FILE.exists() else {"events": []}
            events = data.setdefault("events", [])
            events.append({
                "ts": datetime.now().isoformat(timespec="seconds"),
                "platform": platform,
                "reason": reason,
                "detail": str(detail)[:300],
            })
            data["events"] = events[-200:]
            HEALTH_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    print(f"[SKILL_UPDATE_NEEDED] 平台={platform}｜原因={reason}" + (f"｜详情={str(detail)[:120]}" if detail else ""))
    print("  → 招聘网站可能改版或策略变化；请按 SKILL 的 references/platforms.md 用 recon 重新侦察并更新对应脚本/选择器，然后复跑演练。")
