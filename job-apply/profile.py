# -*- coding: utf-8 -*-
"""用户画像刷新：从四个招聘网站上的【在线简历 + 期望职位】生成 data/profile.json。

- 简历内容来源：四个平台的在线简历页（不读本地文件），合并后提取“简历里有的技能词”(resume_terms)
- 期望薪资来源：各平台的期望职位/求职意向（BOSS 简历页、51job 首页、智联“我的智联”）
rules.py 自动读取 profile.json：换用户 / 简历或期望职位变化后，重跑本脚本即可让筛选规则同步变化：
    .venv\\Scripts\\python.exe -X utf8 profile.py --refresh
"""

from __future__ import annotations

import argparse
import json
import re
import time
from datetime import datetime
from pathlib import Path

import core
import rules

PROFILE_FILE = core.DATA_DIR / "profile.json"
CONFIG_FILE = core.ROOT / "config.json"

# 在线简历页 URL（四个平台）
RESUME_PAGES = [
    ("boss", "BOSS直聘", "https://www.zhipin.com/web/geek/resume"),
    ("zhaopin", "智联招聘", "https://i.zhaopin.com/resume"),
    ("job51", "前程无忧", "https://www.51job.com/resume/center"),
    ("liepin", "猎聘", "https://c.liepin.com/resume/edit"),
]

# 从在线简历里提取「这个人会什么」的技能词时用的词典（命中即加入 resume_terms）。
# 每个人/方向的词表不同：优先用 config.json → profile.term_dict（不入库）；
# 没配时用下面这份通用技术词表兜底。
DEFAULT_TERM_DICT = [
    # 通用编程语言 / 前端 / 后端 / 数据 / 运维 / 测试 / AI 等常见词（彼此独立，与具体简历无关）
    "python", "java", "javascript", "typescript", "go", "c++", "c#", "php", "rust", "ruby", "swift", "kotlin",
    "react", "vue", "angular", "svelte", "node.js", "next.js", "nuxt", "jquery", "html", "html5", "css", "css3", "sass", "less",
    "webpack", "vite", "redux", "vuex", "pinia", "react native", "flutter", "uni-app", "taro", "小程序", "electron",
    "spring", "spring boot", "django", "flask", "fastapi", "express", "nestjs",
    "mysql", "postgresql", "oracle", "sqlite", "redis", "mongodb", "elasticsearch", "kafka", "rabbitmq",
    "docker", "kubernetes", "k8s", "linux", "git", "nginx", "微服务", "分布式", "高并发",
    "hadoop", "spark", "flink", "hive", "机器学习", "深度学习", "pytorch", "tensorflow", "大模型", "llm", "prompt", "rag",
    "android", "ios", "echarts", "d3", "three.js", "webgl", "canvas", "svg", "websocket", "sse",
    "自动化测试", "测试开发", "运维", "数据分析", "数据可视化", "项目管理", "excel", "sql", "英语",
]


def get_term_dict(cfg: dict) -> list[str]:
    """在线简历技能词词典：config.json → profile.term_dict 优先，否则用通用词表。"""
    td = ((cfg or {}).get("profile") or {}).get("term_dict")
    return list(td) if isinstance(td, list) and td else list(DEFAULT_TERM_DICT)


def read_config() -> dict:
    return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))


# ---------------- 在线简历读取 ----------------

def read_platform_resume(key: str, url: str) -> tuple[str, bool]:
    """打开平台的在线简历页，返回 (页面正文文本, 是否像一份简历)。"""
    c = core.Chrome(key, start_url=url)
    try:
        c.wait_for("document.readyState === 'complete'", timeout=40)
        text = ""
        deadline = time.time() + 18
        while time.time() < deadline:
            text = c.body_text()
            if len(text) > 1000:
                break
            time.sleep(1.5)
        time.sleep(1.0)
        text = c.body_text()
        return text, len(text) > 1000
    finally:
        c.close()


# ---------------- 期望职位读取 ----------------

def parse_boss_expectations(text: str) -> list[dict]:
    out: list[dict] = []
    i = text.rfind("期望职位")
    seg = text[i:i + 600] if i >= 0 else ""
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)\s*K\s*([\u4e00-\u9fa5]{2,4})", seg):
        out.append({"source": "boss", "city": m.group(3),
                    "salary_min_k": float(m.group(1)), "salary_max_k": float(m.group(2))})
    return out


def read_job51_expectations() -> list[dict]:
    out: list[dict] = []
    c = core.Chrome("job51", start_url="https://www.51job.com/")
    try:
        c.wait_for("document.readyState === 'complete'", timeout=40)
        c.wait_for("(document.body && document.body.innerText || '').includes('我的求职意向')", timeout=12)
        time.sleep(1.0)
        text = c.body_text()
        i = text.find("我的求职意向")
        if i < 0:
            return out
        lines = [ln.strip() for ln in text[i:i + 260].split("\n") if ln.strip()]
        for idx, ln in enumerate(lines):
            m = re.search(r"(\d+(?:\.\d+)?)\s*万?\s*[-~]\s*(\d+(?:\.\d+)?)\s*万", ln)
            if m and idx >= 2:
                city = lines[idx - 2]
                if re.fullmatch(r"[\u4e00-\u9fa5]{2,4}", city):
                    out.append({"source": "job51", "city": city,
                                "salary_min_k": float(m.group(1)) * 10,
                                "salary_max_k": float(m.group(2)) * 10})
                    break
    finally:
        c.close()
    return out


def read_zhaopin_expectations() -> list[dict]:
    out: list[dict] = []
    c = core.Chrome("zhaopin", start_url="https://i.zhaopin.com/")
    try:
        c.wait_for("document.readyState === 'complete'", timeout=40)
        c.wait_for("(document.body && document.body.innerText || '').includes('根据求职意向匹配')", timeout=12)
        time.sleep(1.0)
        text = c.body_text()
        i = text.find("根据求职意向匹配")
        if i < 0:
            return out
        lines = [ln.strip() for ln in text[i:i + 200].split("\n") if ln.strip()]
        for idx, ln in enumerate(lines):
            m = re.search(r"(\d+)\s*[-~]\s*(\d+)\s*/\s*月", ln)
            if m and idx >= 2:
                city = lines[idx - 2]
                if re.fullmatch(r"[\u4e00-\u9fa5]{2,4}", city):
                    out.append({"source": "zhaopin", "city": city,
                                "salary_min_k": round(float(m.group(1)) / 1000, 1),
                                "salary_max_k": round(float(m.group(2)) / 1000, 1)})
                    break
    finally:
        c.close()
    return out


def merge_expectations(items: list[dict], old: list[dict]) -> list[dict]:
    """同城市取：最低下限、最高上限；沿用旧配置/profile 里该城市的 aliases（省/别名，可选）。"""
    alias_map = {e.get("city"): e.get("aliases", []) for e in old if isinstance(e, dict)}
    by_city: dict[str, dict] = {}
    for x in items:
        city = x["city"]
        cur = by_city.setdefault(city, {
            "city": city, "salary_min_k": x["salary_min_k"], "salary_max_k": x["salary_max_k"],
            "aliases": alias_map.get(city, []),
        })
        cur["salary_min_k"] = min(cur["salary_min_k"], x["salary_min_k"])
        cur["salary_max_k"] = max(cur["salary_max_k"], x["salary_max_k"])
    return list(by_city.values())


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--refresh", action="store_true", help="刷新画像（默认行为）")
    parser.add_argument("--skip-expect", action="store_true", help="不读期望职位，只更新简历技能词")
    args = parser.parse_args()

    cfg = read_config()
    old = {}
    if PROFILE_FILE.exists():
        try:
            old = json.loads(PROFILE_FILE.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            old = {}

    # 1) 从四个平台的在线简历页读简历内容
    texts: list[str] = []
    sources: list[dict] = []
    boss_text = ""
    for key, name, url in RESUME_PAGES:
        try:
            text, ok = read_platform_resume(key, url)
            print(f"[INFO] {name} 在线简历页: {len(text)} 字{'（已读取）' if ok else '（内容偏少，可能未登录/改版）'}")
            if ok:
                texts.append(text)
                sources.append({"platform": name, "url": url, "chars": len(text)})
                if key == "boss":
                    boss_text = text
            else:
                try:
                    import skill_health
                    skill_health.note(name, "在线简历页读取不到内容（可能未登录/页面改版）", url)
                except Exception:  # noqa: BLE001
                    pass
        except Exception as exc:  # noqa: BLE001
            print(f"[WARN] 读取 {name} 在线简历失败: {str(exc)[:120]}")

    if texts:
        combined = "\n".join(texts)
        terms = [t for t in get_term_dict(cfg) if rules._hit(combined, t)]
        print(f"[INFO] 在线简历合并 {len(combined)} 字 → 识别出 {len(terms)} 个技能词")
    else:
        terms = []
        print("[WARN] 四个平台都没读到在线简历，resume_terms 为空（rules 会退回内置词表）")

    # 2) 期望职位 / 期望薪资
    cfg_exp = cfg.get("rules", {}).get("expectations", [])
    old_exp = old.get("expectations") or cfg_exp
    exp_items: list[dict] = []
    if not args.skip_expect:
        if boss_text:
            got = parse_boss_expectations(boss_text)
            print(f"[INFO] BOSS直聘 期望职位: {json.dumps(got, ensure_ascii=False)}")
            exp_items.extend(got)
        for name, fn in (("前程无忧", read_job51_expectations), ("智联招聘", read_zhaopin_expectations)):
            try:
                got = fn()
                print(f"[INFO] {name} 期望职位: {json.dumps(got, ensure_ascii=False)}")
                exp_items.extend(got)
            except Exception as exc:  # noqa: BLE001
                print(f"[WARN] 读取 {name} 期望职位失败: {str(exc)[:120]}")
    expectations = merge_expectations(exp_items, old_exp) if exp_items else old_exp

    profile = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "resume_sources": sources,
        "resume_chars": sum(s["chars"] for s in sources),
        "resume_terms": terms,
        "expectations": expectations,
        "raw_expectations": exp_items,
    }
    PROFILE_FILE.write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[OK] 画像已写入 {PROFILE_FILE}")
    print("     技能词:", "、".join(terms[:20]) + ("…" if len(terms) > 20 else ""))
    print("     期望薪资:", json.dumps([{e['city']: f"{e['salary_min_k']}-{e['salary_max_k']}K"} for e in expectations], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
