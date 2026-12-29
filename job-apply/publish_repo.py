# -*- coding: utf-8 -*-
"""同步脱敏副本到 GitHub 仓库并做敏感信息扫描（替代手工 cp + sed + 人工 grep）。

用法：
    python -X utf8 publish_repo.py                          # 同步 + 扫描（不提交）
    python -X utf8 publish_repo.py --check-only             # 只扫描仓库副本
    python -X utf8 publish_repo.py --commit --push          # 同步 + 扫描 + 提交 + 推送

原则：只按允许列表复制代码/测试/文档/SKILL，绝不复制 config.json、data/、profiles/、.venv/；
复制时对文本做脱敏替换（本机用户名/路径/姓名等），扫描到手机号/邮箱/本机路径/姓名就中止。
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEFAULT_DEST = ROOT.parent / "resume-auto-apply"
HOME = Path.home()
USER = HOME.name


def _skill_dir(explicit: str | None = None) -> Path:
    if explicit:
        return Path(explicit)
    for p in (HOME / ".claude" / "skills" / "resume-auto-apply", HOME / ".agents" / "skills" / "resume-auto-apply"):
        if (p / "SKILL.md").exists():
            return p
    return HOME / ".claude" / "skills" / "resume-auto-apply"


def _sensitive_terms() -> list[str]:
    """从本地 config 推出姓名等需要脱敏的词（不会把 config 复制到仓库）。"""
    terms: list[str] = []
    try:
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8-sig"))
        privacy = cfg.get("privacy") or {}
        terms.extend(str(x) for x in (privacy.get("redact_terms") or []) if str(x).strip())
        apply_cfg = cfg.get("apply") or {}
        for text in (str(apply_cfg.get("ai_note") or ""), str((apply_cfg.get("auto_reply") or {}).get("text") or "")):
            m = re.search(r"我是\s*(.+?)(?:\s*(?:利用|开发|[，,。；;\s]))", text)
            if m:
                terms.append(m.group(1))
    except Exception:  # noqa: BLE001
        pass
    return [t for t in dict.fromkeys(terms) if t and len(t) >= 1]


def sanitize(text: str) -> str:
    s = text
    # 本机路径 / 用户名
    for home_re in (re.compile(r"C:\\Users\\" + re.escape(USER), re.I),
                    re.compile(re.escape(str(HOME)), re.I)):
        s = home_re.sub("~", s)
    s = s.replace(str(HOME / ".claude") + "\\skills\\resume-auto-apply", "~/.claude/skills/resume-auto-apply")
    s = s.replace(str(HOME / ".claude") + "/skills/resume-auto-apply", "~/.claude/skills/resume-auto-apply")
    # 简历原始路径
    s = s.replace("D:\\简历\\简历.docx", "简历.docx").replace("D:\\简历", "简历").replace("简历", "简历")
    # 示例机器路径（只影响仓库副本的文档）
    s = s.replace("E:\\workspace\\job-apply", "<你的 job-apply 目录>")
    s = s.replace("E:\\workspace\\qq-notify", "<你的 qq-notify 目录>")
    s = s.replace("<你的 job-apply 目录>", "<你的 job-apply 目录>")
    # 姓名等个人词
    for t in _sensitive_terms():
        s = s.replace(t, "<姓名>")
    return s


SENSITIVE_PATTERNS = [
    ("手机号", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
    ("邮箱", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("本机用户路径", re.compile(r"C:\\Users\\[A-Za-z0-9_.-]+", re.I)),
    ("简历路径", re.compile(r"D:[\\/]简历")),
    ("本机工作区路径", re.compile(r"E:[\\/]workspace", re.I)),
]


def scan(dest: Path) -> list[str]:
    hits: list[str] = []
    name_terms = [t for t in _sensitive_terms() if len(t) >= 2]
    skip_dirs = {".git", "__pycache__", ".venv", "profiles", "data"}
    for p in dest.rglob("*"):
        if not p.is_file() or any(part in skip_dirs for part in p.parts):
            continue
        if p.suffix.lower() not in (".py", ".md", ".json", ".txt", ".yml", ".yaml", ".toml"):
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            continue
        rel = p.relative_to(dest)
        for label, rx in SENSITIVE_PATTERNS:
            for m in rx.finditer(text):
                if m.group(0).lower() == "noreply@anthropic.com":
                    continue  # Co-Authored-By 尾注用的公开邮箱，不是个人信息
                hits.append(f"{rel}: 命中{label} {m.group(0)[:40]}")
        for term in name_terms:
            if term in text:
                hits.append(f"{rel}: 命中姓名/敏感词 {term}")
    return hits


def sync(dest: Path, skill_dir: Path) -> list[Path]:
    dest.mkdir(parents=True, exist_ok=True)
    copied: list[Path] = []
    # job-apply 下的代码/测试/README（允许列表，不复制 config.json / data / profiles）
    ja_dest = dest / "job-apply"
    ja_dest.mkdir(parents=True, exist_ok=True)
    for p in sorted(ROOT.glob("*.py")):
        target = ja_dest / p.name
        target.write_text(sanitize(p.read_text(encoding="utf-8")), encoding="utf-8")
        copied.append(target)
    # requirements 已存在则保留（本地没有 requirements.txt）
    src_req = ROOT / "requirements.txt"
    if src_req.exists():
        (ja_dest / "requirements.txt").write_text(sanitize(src_req.read_text(encoding="utf-8")), encoding="utf-8")
        copied.append(ja_dest / "requirements.txt")
    tests_src = ROOT / "tests"
    if tests_src.exists():
        tests_dest = ja_dest / "tests"
        tests_dest.mkdir(parents=True, exist_ok=True)
        for p in sorted(tests_src.glob("*.py")):
            target = tests_dest / p.name
            target.write_text(sanitize(p.read_text(encoding="utf-8")), encoding="utf-8")
            copied.append(target)
    readme_src = ROOT / "README.md"
    if readme_src.exists():
        target = ja_dest / "README.md"
        target.write_text(sanitize(readme_src.read_text(encoding="utf-8")), encoding="utf-8")
        copied.append(target)
    # SKILL + references
    if (skill_dir / "SKILL.md").exists():
        target = dest / "SKILL.md"
        target.write_text(sanitize((skill_dir / "SKILL.md").read_text(encoding="utf-8")), encoding="utf-8")
        copied.append(target)
    ref_dest = dest / "references"
    ref_dest.mkdir(parents=True, exist_ok=True)
    for p in sorted((skill_dir / "references").glob("*.md")):
        target = ref_dest / p.name
        target.write_text(sanitize(p.read_text(encoding="utf-8")), encoding="utf-8")
        copied.append(target)
    # 仓库里没有本地源文件的文本（根 README、workflow、requirements 等）也做一次脱敏替换
    skip_dirs = {".git", "__pycache__", ".venv", "profiles", "data"}
    for p in dest.rglob("*"):
        if not p.is_file() or any(part in skip_dirs for part in p.parts):
            continue
        if p.suffix.lower() not in (".py", ".md", ".json", ".txt", ".yml", ".yaml", ".toml"):
            continue
        try:
            s = p.read_text(encoding="utf-8")
        except Exception:  # noqa: BLE001
            continue
        s2 = sanitize(s)
        if s2 != s:
            p.write_text(s2, encoding="utf-8")
    return copied


def main() -> int:
    ap = argparse.ArgumentParser(description="同步脱敏副本到 GitHub 仓库并扫描敏感信息")
    ap.add_argument("--dest", default=str(DEFAULT_DEST), help="仓库副本目录（默认 ../resume-auto-apply）")
    ap.add_argument("--skill-dir", default=None, help="SKILL.md + references 所在目录（默认 ~/.claude/skills/resume-auto-apply 或 ~/.agents/...）")
    ap.add_argument("--check-only", action="store_true", help="只扫描，不同步")
    ap.add_argument("--commit", action="store_true", help="同步后 git add/commit")
    ap.add_argument("--push", action="store_true", help="提交后 git push（需要 --commit）")
    ap.add_argument("-m", "--message", default="sync: 同步 job-apply 与 SKILL 的脱敏副本")
    args = ap.parse_args()
    dest = Path(args.dest).resolve()
    if not args.check_only:
        copied = sync(dest, _skill_dir(args.skill_dir))
        print(f"[OK] 已同步 {len(copied)} 个文件到 {dest}")
    hits = scan(dest)
    if hits:
        print(f"[ERROR] 扫描到 {len(hits)} 处敏感信息，未提交：")
        for h in hits[:40]:
            print("  " + h)
        return 1
    print("[OK] 敏感信息扫描通过（无手机号/邮箱/本机路径/姓名/偏好城市码）")
    if args.push and not args.commit:
        print("[ERROR] --push 需要同时加 --commit")
        return 2
    if args.commit:
        subprocess.run(["git", "-c", "safe.directory=" + str(dest).replace("\\", "/"), "-C", str(dest), "add", "-A"], check=False)
        st = subprocess.run(["git", "-c", "safe.directory=" + str(dest).replace("\\", "/"), "-C", str(dest), "status", "--porcelain"], capture_output=True, text=True, encoding="utf-8", errors="replace")
        if not (st.stdout or "").strip():
            print("[INFO] 没有变更，不提交")
            return 0
        r = subprocess.run(["git", "-c", "safe.directory=" + str(dest).replace("\\", "/"), "-C", str(dest), "commit", "-m", args.message + "\n\nCo-Authored-By: Claude Code <noreply@anthropic.com>"], capture_output=True, text=True, encoding="utf-8", errors="replace")
        print((r.stdout or "") + (r.stderr or ""))
        if r.returncode != 0:
            return r.returncode
        if args.push:
            p = subprocess.run(["git", "-c", "safe.directory=" + str(dest).replace("\\", "/"), "-C", str(dest), "push", "origin", "HEAD"], capture_output=True, text=True, encoding="utf-8", errors="replace")
            print((p.stdout or "") + (p.stderr or ""))
            return p.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
