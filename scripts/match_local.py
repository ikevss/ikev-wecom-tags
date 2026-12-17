#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
第二层：用户自己的名单 × 企微客户 交叉匹配。

场景：用户手上有一份 Excel/CSV（客户名单、CRM 导出、尽调表），
想把里面的分类信息打到企微客户身上。企微自己能拿到的字段太少
（微信用户拿不到公司和职位），所以要靠外部资料补。

用法：
    python 代码/wecom-crm/scripts/match_local.py --contacts 数据/contacts.csv --local 我的名单.csv
    python 代码/wecom-crm/scripts/match_local.py --contacts 数据/contacts.csv --local 名单.xlsx --batch --key-col 公司名 --tag-col 分类

匹配分两档：
  可信  —— 对上了企微里的公司名（精确 / 包含 / 6 字以上的模糊），或昵称与公司名完全相同。进 plan_match.csv。
  待确认 —— 短公司名的模糊匹配、只在客户昵称里像（昵称包含、昵称相近）。可能张冠李戴，
            单独进 plan_match_待确认.csv，人工看过再用。

只读、只产出报告和 plan，不调用任何写接口。
"""

import argparse
import csv
import difflib
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
# 数据所在：环境变量 WECOM_HOME 有值就用它，否则用当前工作目录
HOME = Path(os.environ["WECOM_HOME"]).resolve() if os.environ.get("WECOM_HOME") else Path.cwd().resolve()
DATA = HOME / "数据"          # 客户名单、方案


def load_member_names():
    """userid → {name, dept, title}。通讯录接口同步下来的；没有就返回空。"""
    try:
        return json.loads((DATA / "member_names.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def member_name(uid, names):
    n = names.get(uid or "")
    return (n or {}).get("name") or uid or ""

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
    "match_how": "匹配方式",
    "source": "来源行",
}
# 前面是给人看的（员工姓名、客户昵称、标签、备注）；成员/客户ID 是机器字段，放最后。
PLAN_FIELDS = ["member_name", "name", "add_tags", "remove_tags", "remark", "description",
               "remark_company", "userid", "external_userid", "match_how", "source"]
PENDING_FIELDS = ["来源行", "标签", "匹配方式", "客户昵称", "员工姓名", "成员", "客户ID"]

CONTACT_CN = {
    "成员": "userid", "客户ID": "external_userid", "客户昵称": "name",
    "备注": "remark", "描述": "description", "企业标签": "tags",
    "个人标签": "personal_tags", "公司简称": "corp_name",
    "公司全称": "corp_full_name", "职位": "position", "客户类型": "type",
    "加好友时间": "createtime", "添加来源": "add_way",
    "获客渠道": "state", "添加人": "oper_userid",
}

# 公司名归一化时要去掉的噪音
NOISE = re.compile(
    r"(有限责任公司|股份有限公司|有限公司|集团|控股|公司|\(.*?\)|（.*?）|【.*?】|"
    r"[\s　·・\-—_/\\|,.，。:：;；'\"“”‘’])"
)
SUFFIX = re.compile(r"(股份|科技|网络|信息|技术|电子|实业|投资|资产|资本|咨询|"
                    r"管理|服务|贸易|传媒|文化|医药|生物|能源|地产|建设)$")

CONFIDENT = {"公司名精确", "公司名包含", "公司名模糊", "昵称精确"}


def norm(s):
    if not s:
        return ""
    s = str(s).strip().lower()
    s = NOISE.sub("", s)
    s = SUFFIX.sub("", s)
    return s


# ---------------------------------------------------------------- 读文件

def read_xlsx(path):
    """用标准库读 .xlsx 的第一个工作表。日期会读成数字，够用（匹配靠公司名）。"""
    import zipfile
    from xml.etree import ElementTree as ET
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        shared = []
        if "xl/sharedStrings.xml" in names:
            for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall(ns + "si"):
                shared.append("".join(t.text or "" for t in si.iter(ns + "t")))
        sheets = sorted(n for n in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n))
        if not sheets:
            raise ValueError("这个 Excel 里没有工作表")
        target = "xl/worksheets/sheet1.xml" if "xl/worksheets/sheet1.xml" in sheets else sheets[0]
        grid = []
        for r in ET.fromstring(z.read(target)).iter(ns + "row"):
            cells = {}
            for c in r.findall(ns + "c"):
                col = 0
                for ch in c.get("r") or "":
                    if ch.isalpha():
                        col = col * 26 + (ord(ch.upper()) - 64)
                    else:
                        break
                v = c.find(ns + "v")
                if c.get("t") == "s" and v is not None and v.text:
                    val = shared[int(v.text)] if int(v.text) < len(shared) else ""
                elif c.get("t") == "inlineStr":
                    val = "".join(x.text or "" for x in c.iter(ns + "t"))
                else:
                    val = v.text if v is not None else ""
                cells[col - 1] = val or ""
            if cells:
                grid.append([cells.get(i, "") for i in range(max(cells) + 1)])
    if not grid:
        return []
    head = [str(h).strip() for h in grid[0]]
    out = []
    for r in grid[1:]:
        if not any(str(x).strip() for x in r):
            continue
        out.append({head[i]: (str(r[i]).strip() if i < len(r) else "")
                    for i in range(len(head)) if head[i]})
    return out


def read_any(path):
    p = Path(path)
    if p.suffix.lower() in (".xlsx", ".xlsm"):
        return read_xlsx(p)
    for enc in ("utf-8-sig", "gb18030"):  # 中文 Windows 上 Excel 默认导出 GBK
        try:
            with open(p, "r", encoding=enc, newline="") as f:
                return list(csv.DictReader(f))
        except UnicodeDecodeError:
            continue
    raise ValueError("这个文件既不是 UTF-8 也不是 GBK 编码，请用 Excel 另存为「CSV UTF-8」")


def load_contacts(path):
    rows = []
    for r in read_any(path):
        rows.append({CONTACT_CN.get(k.strip(), k.strip()): (v or "").strip()
                     for k, v in r.items()})
    return rows


def ask(prompt, default=""):
    try:
        v = input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        # 后台运行时没有输入可读。绝不能当成功退出，否则 AI 会以为匹配做完了。
        print("\n[FAIL] 需要在对话框里选列，请改用 --batch --key-col 列名 --tag-col 列名", file=sys.stderr)
        sys.exit(2)
    return v or default


def pick_columns(local_rows):
    cols = list(local_rows[0].keys()) if local_rows else []
    print("你的名单有这些列：")
    for i, c in enumerate(cols, 1):
        sample = str(local_rows[0].get(c, ""))[:24] if local_rows else ""
        print(f"  {i}. {c}    （示例：{sample or '空'}）")

    # 自动推荐：含公司/单位/企业 的列做匹配键
    key_guess = next((c for c in cols if re.search(r"公司|单位|企业|机构|客户|名称", c)), "")
    tag_guess = next((c for c in cols if re.search(r"标签|分类|类型|行业|级别|分层|角色", c)), "")

    print()
    key_col = ask(f"哪一列用来跟企微里的公司名匹配？"
                  f"{'[' + key_guess + ']' if key_guess else ''}：", key_guess)
    tag_col = ask(f"哪一列是要打的标签？"
                  f"{'[' + tag_guess + ']' if tag_guess else ''}：", tag_guess)
    return key_col, tag_col


# ---------------------------------------------------------------- 匹配

def build_index(contacts):
    """公司名和昵称分开建索引。混在一起会把「华泰证券」匹配到昵称叫「华」的人身上。"""
    comp, nick = {}, {}
    for c in contacts:
        for field in ("corp_full_name", "corp_name"):
            k = norm(c.get(field, ""))
            if k:
                comp.setdefault(k, []).append(c)
        k = norm(c.get("name", ""))
        if k:
            nick.setdefault(k, []).append(c)
    return comp, nick


def _contains(k, keys):
    # 两边都至少两个字才允许包含匹配，否则「华」会命中「华泰证券」
    if len(k) < 2:
        return None
    for ik in keys:
        if len(ik) >= 2 and (k in ik or ik in k):
            return ik
    return None


def match_one(key, comp, nick, cutoff=0.82):
    k = norm(key)
    if not k:
        return [], "空值"
    if k in comp:
        return comp[k], "公司名精确"
    hit = _contains(k, comp)
    if hit:
        return comp[hit], "公司名包含"
    close = difflib.get_close_matches(k, list(comp), n=1, cutoff=cutoff)
    if close:
        # 短名字差一个字就可能是另一家（「测试客户」vs「测试公司」），只进待确认，不自动打标
        return comp[close[0]], "公司名模糊" if len(k) >= 6 else "公司名相近"
    if k in nick:
        return nick[k], "昵称精确"
    hit = _contains(k, nick)
    if hit:
        return nick[hit], "昵称包含"
    close = difflib.get_close_matches(k, list(nick), n=1, cutoff=cutoff)
    if close:
        return nick[close[0]], "昵称相近"
    return [], "未匹配"


def main(argv=None):
    ap = argparse.ArgumentParser(description="本地名单 × 企微客户 交叉匹配")
    ap.add_argument("--contacts", default=str(DATA / "contacts.csv"))
    ap.add_argument("--local", required=True, help="你自己的名单（.xlsx 或 .csv）")
    ap.add_argument("--key-col", default="", help="用来匹配的列名")
    ap.add_argument("--tag-col", default="", help="要打的标签列名")
    ap.add_argument("--tag-prefix", default="", help="给标签加统一前缀，如「行业-」")
    ap.add_argument("--out", default=str(DATA / "plan_match.csv"))
    ap.add_argument("--report", default="", help="未匹配清单输出路径")
    ap.add_argument("--cutoff", type=float, default=0.82)
    ap.add_argument("--batch", action="store_true", help="不交互，只用命令行参数")
    args = ap.parse_args(argv)

    for p in (args.contacts, args.local):
        if not Path(p).exists():
            print(f"[FAIL] 找不到 {p}", file=sys.stderr)
            return 2

    try:
        local = read_any(args.local)
    except Exception as e:
        print(f"[FAIL] 读不了 {args.local}：{e}", file=sys.stderr)
        return 2
    if not local:
        print("[FAIL] 你的名单是空的", file=sys.stderr)
        return 2

    if args.batch:
        key_col, tag_col = args.key_col, args.tag_col
        if not key_col:
            print("[FAIL] --batch 模式必须给 --key-col", file=sys.stderr)
            return 2
    elif args.key_col and args.tag_col:
        key_col, tag_col = args.key_col, args.tag_col
    else:
        key_col, tag_col = pick_columns(local)

    cols = list(local[0].keys())
    if key_col not in cols:
        print(f"[FAIL] 没有列 {key_col}。名单里的列：{'、'.join(cols)}", file=sys.stderr)
        return 2
    if tag_col and tag_col not in cols:
        print(f"[FAIL] 没有列 {tag_col}。名单里的列：{'、'.join(cols)}", file=sys.stderr)
        return 2

    contacts = load_contacts(args.contacts)
    comp, nick = build_index(contacts)

    plan_map = {}   # external_userid -> row
    pending, unmatched = [], []
    stat = {}
    names = load_member_names()

    for r in local:
        key = (r.get(key_col, "") or "").strip()
        tag = (r.get(tag_col, "") or "").strip() if tag_col else ""
        if tag and args.tag_prefix:
            tag = args.tag_prefix + tag
        hits, how = match_one(key, comp, nick, args.cutoff)
        stat[how] = stat.get(how, 0) + 1
        if not hits:
            unmatched.append({"来源行": key, "标签": tag})
            continue
        if how not in CONFIDENT:
            for c in hits:
                pending.append({"来源行": key, "标签": tag, "匹配方式": how,
                                "客户昵称": c.get("name", ""),
                                "员工姓名": member_name(c.get("userid", ""), names),
                                "成员": c.get("userid", ""),
                                "客户ID": c.get("external_userid", "")})
            continue
        for c in hits:
            eid = c.get("external_userid", "")
            if not eid:
                continue
            row = plan_map.setdefault(eid, {
                "member_name": member_name(c.get("userid", ""), names),
                "userid": c.get("userid", ""),
                "external_userid": eid,
                "name": c.get("name", ""),
                "add_tags": "",
                "remove_tags": "",
                "remark": "",
                "description": "",
                "remark_company": "",
                "match_how": how,
                "source": key,
            })
            if key not in row["source"].split("；"):
                row["source"] += "；" + key
            if tag:
                cur = [t for t in row["add_tags"].split(",") if t]
                for t in tag.replace("，", ",").split(","):
                    t = t.strip()
                    if t and t not in cur:
                        cur.append(t)
                row["add_tags"] = ",".join(cur)

    plan = [v for v in plan_map.values() if v["add_tags"] or v["remark"]]
    with open(args.out, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=[PN[k] for k in PLAN_FIELDS], extrasaction="ignore")
        w.writeheader()
        for r in plan:
            w.writerow({PN[k]: r.get(k, "") for k in PLAN_FIELDS})

    total = len(local)
    matched = total - stat.get("未匹配", 0) - stat.get("空值", 0)
    print()
    print(f"你的名单 {total} 行，命中 {matched} 行（{matched * 100 // max(total, 1)}%）")
    for k in ("公司名精确", "公司名包含", "公司名模糊", "公司名相近", "昵称精确", "昵称包含", "昵称相近",
              "未匹配", "空值"):
        if stat.get(k):
            print(f"  {k}: {stat[k]}")
    print(f"可信匹配，去重后影响企微客户 {len(plan)} 个 → {args.out}")

    if pending:
        f = Path(args.out).with_name(Path(args.out).stem + "_待确认.csv")   # 和计划放在同一个文件夹
        with open(f, "w", encoding="utf-8-sig", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=PENDING_FIELDS)
            w.writeheader()
            w.writerows(pending)
        print(f"有 {len(pending)} 条只在客户昵称里像，可能张冠李戴，没有进计划：{f}")
        print("  人工看过确认没问题，再把这几行加进计划。")

    if unmatched:
        rep = args.report or str(Path(args.out).with_name(Path(args.out).stem + "_未匹配.csv"))
        with open(rep, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["来源行", "标签"])
            w.writeheader()
            w.writerows(unmatched)
        print(f"未匹配的 {len(unmatched)} 行单独存了一份：{rep}")
        print("  这些通常是公司名写法差异太大，或企微里根本没有这家公司的人。")

    if not plan:
        print("[FAIL] 没有任何可信匹配，计划是空的。", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
