#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
按规则生成执行计划 plan.csv。

用法：
    python 代码/wecom-crm/scripts/plan_rule.py --contacts 数据/contacts.csv --rules 数据/规则/src/来源.json --out 数据/plan.csv

规则文件可以是明文 .json，也可以是加密的 .pack（脚本用本机企业ID自动解开）。
可以给多个 --rules，标签会合并。

规则格式：
{
  "name": "添加来源",
  "field": "add_way",            # contacts.csv 里的列，中文或英文都认
  "skip_values": ["未知来源"],    # 这些值不打
  "map": {"扫描二维码": "来源-活码"},
  "tag_prefix": "",              # 可选：给所有标签加前缀
  "remark_template": "",         # 可选：备注模板，占位符写列名，如 "{corp_name}-{position}"
  "remark_max": 20
}

只读名单、只写计划，不调用任何写接口。
"""

import argparse
import csv
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
# 数据所在：环境变量 WECOM_HOME 有值就用它，否则用当前工作目录
HOME = Path(os.environ["WECOM_HOME"]).resolve() if os.environ.get("WECOM_HOME") else Path.cwd().resolve()
DATA = HOME / "数据"          # 客户名单、方案、凭证
sys.path.insert(0, str(HERE))

import rulepack as R  # noqa: E402

PN = {
    "member_name": "员工姓名",
    "userid": "成员",
    "external_userid": "客户ID",
    "name": "客户昵称",
    "add_tags": "要打的企业标签",
    "remove_tags": "要移除的标签",
    "remark": "备注",
    "description": "描述",
    "remark_company": "备注公司名",
}

# contacts.csv 中文表头 → 内部键（只列规则可能用到的）
CONTACT_CN = {
    "成员": "userid",
    "客户ID": "external_userid",
    "客户昵称": "name",
    "备注": "remark",
    "描述": "description",
    "企业标签": "tags",
    "个人标签": "personal_tags",
    "公司简称": "corp_name",
    "公司全称": "corp_full_name",
    "职位": "position",
    "客户类型": "type",
    "加好友时间": "createtime",
    "添加来源": "add_way",
    "获客渠道": "state",
    "添加人": "oper_userid",
}
KEY_CN = {v: k for k, v in CONTACT_CN.items()}

# 前面是给人看的（员工姓名、客户昵称、标签、备注）；成员/客户ID 是机器字段，放最后。
PLAN_FIELDS = ["member_name", "name", "add_tags", "remove_tags", "remark", "description",
               "remark_company", "userid", "external_userid"]

PLACEHOLDER = re.compile(r"\{([^{}]+)\}")


def corp_id():
    cfg = DATA / "config.json"
    if cfg.exists():
        try:
            d = json.loads(cfg.read_text(encoding="utf-8"))
            if d.get("corp_id"):
                return d["corp_id"].strip()
        except Exception:
            pass
    return (os.environ.get("WECOM_CORP_ID") or "").strip()


def resolve_rule_path(p):
    """加密包的明文在 rules/src/。明文比包新（或包不存在）就用明文——否则改了规则却按旧包生成。"""
    path = Path(p)
    if path.suffix != ".pack":
        return path, "明文"
    src = path.parent / "src" / (path.stem + ".json")
    if src.exists() and (not path.exists() or src.stat().st_mtime >= path.stat().st_mtime):
        return src, "明文（比加密包新）"
    return path, "加密包"


def read_contacts(path):
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        raw = list(csv.DictReader(f))
    out = []
    for r in raw:
        row = {}
        for k, v in r.items():
            row[CONTACT_CN.get(k.strip(), k.strip())] = (v or "").strip()
        out.append(row)
    return out


def load_member_names():
    """userid → {name, dept, title}。通讯录接口同步下来的；没有就返回空。"""
    try:
        return json.loads((DATA / "member_names.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def member_name(uid, names):
    n = names.get(uid or "")
    return (n or {}).get("name") or uid or ""


def write_plan(path, rows):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(
            f, fieldnames=[PN[k] for k in PLAN_FIELDS], extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({PN[k]: r.get(k, "") for k in PLAN_FIELDS})


def split_tags(v):
    if not v:
        return []
    return [x.strip() for x in str(v).replace("，", ",").split(",") if x.strip()]


def rule_field(rule):
    f = (rule.get("field") or "").strip()
    return CONTACT_CN.get(f, f)


def apply_rule(row, rule, stats):
    val = row.get(rule_field(rule), "")
    skip = rule.get("skip_values") or []
    if val in skip or not val:
        stats["跳过（空值或豁免）"] += 1
        return []

    tag = (rule.get("map") or {}).get(val)
    if not tag:
        stats["跳过（规则未覆盖）"] += 1
        stats.setdefault("_uncovered", {})[val] = stats.get("_uncovered", {}).get(val, 0) + 1
        return []

    prefix = rule.get("tag_prefix") or ""
    return [prefix + t for t in split_tags(tag)]


def render_remark(tpl, row):
    """把 {列名} 换成这一行的值。出现不认识的占位符直接报错——宁可停下，也不能把占位符写进客户备注。"""
    if not tpl:
        return ""

    def sub(m):
        name = m.group(1).strip()
        key = CONTACT_CN.get(name, name)
        if key not in row:
            raise ValueError(f"备注模板里的 {{{name}}} 不是 contacts.csv 的列"
                             f"（可用：{'、'.join(KEY_CN.get(k, k) for k in row if k in KEY_CN)}）")
        return row.get(key) or ""

    out = PLACEHOLDER.sub(sub, tpl)
    out = re.sub(r"[\s\-_/|]{2,}", "-", out).strip(" -_/|")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="按规则生成执行计划")
    ap.add_argument("--contacts", default=str(DATA / "contacts.csv"))
    ap.add_argument("--rules", action="append", required=True, help="规则文件，可重复")
    ap.add_argument("--out", default=str(DATA / "plan.csv"))
    ap.add_argument("--limit", type=int, default=0, help="只取前 N 行（试跑用）")
    ap.add_argument("--skip-has-tags", action="store_true",
                    help="已有企业标签的客户跳过，避免重复打")
    args = ap.parse_args(argv)

    cid = corp_id()
    rules, sources = [], []
    for p in args.rules:
        path, kind = resolve_rule_path(p)
        if not path.exists():
            print(f"[FAIL] 找不到规则文件 {path}", file=sys.stderr)
            return 2
        try:
            rules.append(R.load_rules(str(path), cid))
            sources.append(f"{path.name}（{kind}）")
        except PermissionError:
            print(f"[FAIL] {path} 是给别的企业加密的，本机解不开。"
                  f"用明文规则：{path.parent}/src/{path.stem}.json", file=sys.stderr)
            return 2
        except Exception as e:
            print(f"[FAIL] {path}: {e}", file=sys.stderr)
            return 2

    if not Path(args.contacts).exists():
        print(f"[FAIL] 找不到 {args.contacts}", file=sys.stderr)
        return 2

    contacts = read_contacts(args.contacts)
    if not contacts:
        print(f"[FAIL] {args.contacts} 是空的", file=sys.stderr)
        return 2
    for rule in rules:
        f = rule_field(rule)
        if f not in contacts[0]:
            print(f"[FAIL] 规则「{rule.get('name', '?')}」的字段 {rule.get('field')!r} 在名单里不存在。"
                  f"可用字段：{'、'.join(KEY_CN.get(k, k) for k in contacts[0] if k in KEY_CN)}",
                  file=sys.stderr)
            return 2

    stats = {"总数": len(contacts), "打标签": 0, "跳过（空值或豁免）": 0,
             "跳过（规则未覆盖）": 0, "跳过（已有标签）": 0, "备注被截断": 0}
    plan, bad = [], []
    names = load_member_names()

    for i, row in enumerate(contacts, start=2):
        if args.skip_has_tags and row.get("tags"):
            stats["跳过（已有标签）"] += 1
            continue
        tags = []
        for rule in rules:
            tags += apply_rule(row, rule, stats)
        tags = list(dict.fromkeys(tags))  # 去重保序

        remark = ""
        for rule in rules:
            if rule.get("remark_template"):
                try:
                    r = render_remark(rule["remark_template"], row)
                except ValueError as e:
                    bad.append(f"第 {i} 行：{e}")
                    break
                if r:
                    mx = int(rule.get("remark_max", 20))
                    if len(r) > mx:
                        stats["备注被截断"] += 1
                        r = r[:mx]
                    remark = r
                    break
        if bad:
            continue

        if not tags and not remark:
            continue

        stats["打标签"] += 1
        plan.append({
            "member_name": member_name(row.get("userid", ""), names),
            "userid": row.get("userid", ""),
            "external_userid": row.get("external_userid", ""),
            "name": row.get("name", ""),
            "add_tags": ",".join(tags),
            "remove_tags": "",
            "remark": remark,
            "description": "",
            "remark_company": "",
        })

    if bad:
        print(f"[FAIL] 备注模板有问题，已停止，没有写计划：\n  " + "\n  ".join(bad[:5]), file=sys.stderr)
        return 2
    if args.limit:
        plan = plan[:args.limit]
    if not plan:
        print("[FAIL] 规则一条都没匹配上，计划是空的。检查 field 和 map 里的值是否和名单里的写法一致。",
              file=sys.stderr)
        return 1

    write_plan(args.out, plan)

    print(f"规则：{'，'.join(sources)}")
    print(f"名单：{stats['总数']} 条  →  计划：{len(plan)} 行  →  {args.out}")
    print()
    for k, v in stats.items():
        if k.startswith("_"):
            continue
        print(f"  {k}: {v}")
    unc = stats.get("_uncovered") or {}
    if unc:
        print("\n规则没覆盖到的值（可能需要补规则）：")
        for k, v in sorted(unc.items(), key=lambda x: -x[1])[:8]:
            print(f"    {k}  ×{v}")
    if stats["备注被截断"]:
        print(f"\n注意：{stats['备注被截断']} 条备注超过长度上限被截断，建议改短模板。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
