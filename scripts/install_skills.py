#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 6 个技能装进任意 Agent 的技能目录（Claude Code 之外的通用装法）。

用法（在仓库根目录跑）：
    python scripts/install_skills.py                      # 自动找本机已有的常见技能目录
    python scripts/install_skills.py --target ~/.agents/skills
    python scripts/install_skills.py --target .dsh/skills
    python scripts/install_skills.py --target .trae/skills
    python scripts/install_skills.py --target .cursor/skills
    python scripts/install_skills.py --target ~/.workbuddy/skills

做两件事：
1. 把 skills/<名字>/SKILL.md 复制到 <target>/<名字>/SKILL.md（一层目录；DSH 等要求技能直接落在根目录下）。
2. 副本里的 ${CLAUDE_PLUGIN_ROOT} 换成这个仓库的绝对路径（原件不动，Claude Code 插件方式照旧）。

不填 --target 时，会在本机已有的常见技能目录（见 CANDIDATES）里装；一个都没找到就停下，提示用 --target 指定。
技能目录以各 Agent 自己的文档为准；目标目录里已有同名技能时默认跳过，加 --force 覆盖。
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 自动识别时检查的常见技能目录：(Agent, 路径)。只装进本机已经存在的目录。
CANDIDATES = [
    ("WorkBuddy", "~/.workbuddy/skills"),
    ("Claude Code", "~/.claude/skills"),
    ("TRAE", "~/.trae/skills"),
    ("TRAE（项目内）", ".trae/skills"),
    ("Cursor", "~/.cursor/skills"),
    ("Cursor（项目内）", ".cursor/skills"),
    ("通用约定", "~/.agents/skills"),
    ("通用约定（项目内）", ".agents/skills"),
    ("DSH（项目内）", ".dsh/skills"),
]


def detect_targets():
    """返回本机已存在的常见技能目录（去重、保持顺序）。"""
    found, seen = [], set()
    for _label, raw in CANDIDATES:
        p = Path(raw).expanduser().resolve()
        if p.is_dir() and p not in seen:
            seen.add(p)
            found.append(p)
    return found


def install_to(target, names, skills_dir, root_text, force):
    """把技能装到一个目标目录，返回 (已装, 跳过)。"""
    done, skipped = [], []
    for name in names:
        src = skills_dir / name / "SKILL.md"
        dst_dir = target / name
        dst = dst_dir / "SKILL.md"
        if dst.exists() and not force:
            skipped.append(name)
            continue
        dst_dir.mkdir(parents=True, exist_ok=True)
        text = src.read_text(encoding="utf-8").replace("${CLAUDE_PLUGIN_ROOT}", root_text)
        dst.write_text(text, encoding="utf-8")
        done.append(name)
    return done, skipped


def main():
    ap = argparse.ArgumentParser(description="把 wecom-crm 的技能装到任意 Agent 的技能目录")
    ap.add_argument("--target", help="目标技能目录，例如 ~/.workbuddy/skills 或 .trae/skills；不填则自动找本机已有的常见目录")
    ap.add_argument("--force", action="store_true", help="覆盖已存在的同名技能")
    args = ap.parse_args()

    skills_dir = ROOT / "skills"
    if not skills_dir.is_dir():
        print("找不到 skills/ 目录：" + str(skills_dir), file=sys.stderr)
        return 1

    names = sorted(p.name for p in skills_dir.iterdir() if (p / "SKILL.md").is_file())
    if not names:
        print("skills/ 里没有技能", file=sys.stderr)
        return 1

    if args.target:
        targets = [Path(args.target).expanduser().resolve()]
    else:
        targets = detect_targets()
        if not targets:
            print("没找到已知的技能目录，请用 --target 指定你的技能目录。常见位置：", file=sys.stderr)
            for label, raw in CANDIDATES:
                print("  " + label + "：" + raw, file=sys.stderr)
            return 1
        print("自动识别到 " + str(len(targets)) + " 个技能目录：" + "、".join(str(t) for t in targets))

    root_text = ROOT.as_posix()  # 用 / 分隔，Windows 的 bash 里也能直接用
    for target in targets:
        done, skipped = install_to(target, names, skills_dir, root_text, args.force)
        if done:
            print("已安装到 " + str(target) + "：" + "、".join(done))
        if skipped:
            print("已存在、跳过（加 --force 覆盖）：" + "、".join(skipped) + " @ " + str(target))
    print("装好后在对话里说「帮我整理企微客户」即可。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
