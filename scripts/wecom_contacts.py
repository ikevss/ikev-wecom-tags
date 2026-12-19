#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
企业微信外部联系人批量打标签 / 改备注。

只依赖 Python 标准库，Windows / macOS / Linux 直接跑。
所有写操作默认 dry-run，必须显式 --yes 才真正提交。

用法见 --help 或同目录 SKILL.md。
"""

import argparse
import csv
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API_BASE = os.environ.get("WECOM_API_BASE", "https://qyapi.weixin.qq.com/cgi-bin")
# 数据所在：环境变量 WECOM_HOME 有值就用它，否则用当前工作目录
HOME = Path(os.environ["WECOM_HOME"]).resolve() if os.environ.get("WECOM_HOME") else Path.cwd().resolve()
DATA = HOME / "数据"
TOKEN_FILE = DATA / ".wecom_token.json"
PLAN_FIELDS = [
    "userid",
    "external_userid",
    "name",
    "add_tags",
    "remove_tags",
    "remark",
    "description",
    "remark_company",
]
CONTACT_FIELDS = [
    "userid",
    "external_userid",
    "name",
    "remark",
    "description",
    "tags",
    "personal_tags",
    "tag_groups",
    "corp_name",
    "corp_full_name",
    "position",
    "type",
    "gender",
    "createtime",
    "add_way",
    "state",
    "oper_userid",
    "unionid",
    "external_profile",
    "remark_mobiles",
]

# 官方「来源定义」：add_way 数字 → 中文
ADD_WAY = {
    0: "未知来源", 1: "扫描二维码", 2: "搜索手机号", 3: "名片分享", 4: "群聊",
    5: "手机通讯录", 6: "微信联系人", 8: "安装第三方应用自动添加", 9: "搜索邮箱",
    10: "视频号添加", 11: "日程参与人", 12: "会议参与人", 13: "加微信好友对应的企业微信",
    14: "智慧硬件专属客服", 15: "上门服务客服", 16: "获客链接", 17: "定制开发",
    18: "需求回复", 21: "第三方售前客服", 22: "可能的商务伙伴",
    24: "接受微信好友申请", 201: "内部成员共享", 202: "管理员/负责人分配",
}

# 企业微信错误码
ERR_TOKEN = (40014, 42001, 41001)
ERR_LIMIT = (45009, 45033, 45047)


def die(msg, code=1):
    print(f"[FAIL] {msg}", file=sys.stderr)
    sys.exit(code)


def info(msg):
    print(msg, flush=True)


# ---------------------------------------------------------------- 凭证与 HTTP


def read_creds():
    corp = os.environ.get("WECOM_CORP_ID", "").strip()
    sec = os.environ.get("WECOM_SECRET_EXTERNAL_CONTACT", "").strip()
    if not corp or not sec:
        # 环境变量没有，就读本机持久化的凭证（和网页连接、wecom_read.py 同一份）
        try:
            cfg = json.loads((DATA / "config.json").read_text(encoding="utf-8"))
        except Exception:
            cfg = {}
        corp = corp or (cfg.get("corp_id") or "").strip()
        sec = sec or (cfg.get("secret") or "").strip()
    if not corp or not sec:
        die(
            "没拿到凭证。二选一：\n"
            "  1) 在网页「连接」页填一次（会存到 数据/config.json）；\n"
            "  2) 设置环境变量 WECOM_CORP_ID / WECOM_SECRET_EXTERNAL_CONTACT"
        )
    return corp, sec


def load_cached_token():
    if not TOKEN_FILE.exists():
        return None
    try:
        data = json.loads(TOKEN_FILE.read_text(encoding="utf-8"))
    except Exception:
        return None
    if data.get("expires_at", 0) - 300 > time.time():
        return data.get("access_token")
    return None


def save_token(tok, expires_in):
    TOKEN_FILE.parent.mkdir(exist_ok=True)
    TOKEN_FILE.write_text(
        json.dumps(
            {"access_token": tok, "expires_at": time.time() + int(expires_in)},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def fetch_token(force=False):
    if not force:
        cached = load_cached_token()
        if cached:
            return cached
    corp, sec = read_creds()
    url = f"{API_BASE}/gettoken?" + urllib.parse.urlencode(
        {"corpid": corp, "corpsecret": sec}
    )
    data = _request(url, None)
    if data.get("errcode", 0) != 0:
        die(f"获取 access_token 失败：{data.get('errcode')} {data.get('errmsg')}")
    tok = data.get("access_token")
    save_token(tok, data.get("expires_in", 7200))
    return tok


def _request(url, payload, timeout=20):
    body = None
    headers = {"Content-Type": "application/json"}
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST" if body else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        die(f"HTTP {e.code}：{url.split('?')[0]}")
    except urllib.error.URLError as e:
        die(f"网络错误：{e.reason}")


def api(path, payload=None, query=None, retry=3):
    """调用接口，自动注入 token，处理限频与 token 过期。"""
    attempt = 0
    while True:
        tok = fetch_token()
        params = {"access_token": tok}
        if query:
            params.update(query)
        url = f"{API_BASE}/{path}?" + urllib.parse.urlencode(params)
        data = _request(url, payload)
        code = data.get("errcode", 0)
        if code == 0:
            return data
        if code in ERR_TOKEN and attempt < 1:
            fetch_token(force=True)
            attempt += 1
            continue
        if code in ERR_LIMIT and attempt < retry:
            attempt += 1
            info(f"  触发限频 {code}，{2 ** attempt}s 后重试…")
            time.sleep(2 ** attempt)
            continue
        return data


# ---------------------------------------------------------------- 数据读写


# CSV 表头：内部字段名 → 中文（写文件时用中文，读文件时自动映射回内部名）
HEADER_CN = {
    "userid": "成员",
    "external_userid": "客户ID",
    "name": "客户昵称",
    "remark": "备注",
    "description": "描述",
    "tags": "企业标签",
    "personal_tags": "个人标签",
    "tag_groups": "标签分组",
    "corp_name": "公司简称",
    "corp_full_name": "公司全称",
    "position": "职位",
    "type": "客户类型",
    "gender": "性别",
    "createtime": "加好友时间",
    "add_way": "添加来源",
    "state": "获客渠道",
    "oper_userid": "添加人",
    "unionid": "微信UnionID",
    "external_profile": "对外属性",
    "remark_mobiles": "备注手机号",
    "add_tags": "要打的企业标签",
    "remove_tags": "要移除的标签",
    "remark_company": "备注公司名",
}
CN_TO_KEY = {v: k for k, v in HEADER_CN.items()}


def read_csv(path):
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    out = []
    for r in rows:
        out.append({CN_TO_KEY.get(k, k): v for k, v in r.items()})
    return out


def write_csv(path, rows, fields):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(
            f, fieldnames=[HEADER_CN.get(x, x) for x in fields], extrasaction="ignore"
        )
        w.writeheader()
        for r in rows:
            w.writerow({HEADER_CN.get(k, k): v for k, v in r.items()})


def split_list(value):
    if not value:
        return []
    return [x.strip() for x in str(value).replace("，", ",").split(",") if x.strip()]


# ---------------------------------------------------------------- 接口封装


def get_follow_users():
    """配置了客户联系功能的成员 userid 列表（官方返回字符串数组，也兼容对象写法）。"""
    data = api("externalcontact/get_follow_user_list")
    if data.get("errcode", 0) != 0:
        die(f"读取成员列表失败：{data.get('errcode')} {data.get('errmsg')}")
    out = []
    for x in data.get("follow_user", []) or []:
        uid = x.get("userid") if isinstance(x, dict) else x
        if uid:
            out.append(uid)
    return out


def list_contacts(userid):
    """返回该成员名下全部客户 external_userid（自动翻页）。
    接口报错就停下（不静默跳过，否则会用残缺名单覆盖旧文件）；84061 表示该成员名下没有客户，正常。"""
    result = []
    cursor = ""
    while True:
        q = {"userid": userid}
        if cursor:
            q["cursor"] = cursor
        data = api("externalcontact/list", query=q)
        code = data.get("errcode", 0)
        if code == 84061:  # 该员工名下没有客户，正常
            return result
        if code:
            die(f"读取员工 {userid} 的客户失败：{code} {data.get('errmsg')}")
        result.extend(data.get("external_userid", []))
        cursor = data.get("next_cursor", "")
        if not cursor:
            return result


def get_contact(userid, external_userid):
    data = api(
        "externalcontact/get",
        query={"external_userid": external_userid},
    )
    if data.get("errcode", 0) != 0:
        return {}
    for fu in data.get("follow_user", []):
        if fu.get("userid") == userid:
            return fu
    return {}


def get_contact_full(userid, external_userid):
    """一次取回客户本人信息（external）+ 该成员与客户的跟进关系（follow）。"""
    data = api(
        "externalcontact/get",
        query={"external_userid": external_userid},
    )
    if data.get("errcode", 0) != 0:
        return {}
    fu = {}
    for f in data.get("follow_user", []):
        if f.get("userid") == userid:
            fu = f
            break
    return {"external": data.get("external_contact", {}) or {}, "follow": fu}


def fmt_time(ts):
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(int(ts)))
    except (TypeError, ValueError):
        return ""


def fmt_profile(p):
    """对外属性 → 一行可读文本（文本/网页/小程序）。"""
    if not isinstance(p, dict):
        return ""
    out = []
    for a in p.get("external_attr", []) or []:
        name = a.get("name", "")
        if "text" in a:
            val = a["text"].get("value", "")
        elif "web" in a:
            w = a["web"]
            val = (w.get("title", "") + " " + w.get("url", "")).strip()
        elif "miniprogram" in a:
            m = a["miniprogram"]
            val = (m.get("title", "") + " " + m.get("pagepath", "")).strip()
        else:
            val = ""
        if val:
            out.append(f"{name}:{val}" if name else val)
    return " | ".join(out)


def get_tag_map():
    """企业标签：name -> id，id -> id。"""
    data = api("externalcontact/get_corp_tag_list", payload={})
    mapping = {}
    for group in data.get("tag_group", []):
        for tag in group.get("tag", []):
            tid = tag.get("id")
            name = tag.get("name")
            if tid:
                mapping[tid] = tid
            if name and tid:
                mapping[name] = tid
    return mapping


def mark_tag(userid, external_userid, add_ids, remove_ids):
    payload = {"userid": userid, "external_userid": external_userid}
    if add_ids:
        payload["add_tag"] = add_ids
    if remove_ids:
        payload["remove_tag"] = remove_ids
    return api("externalcontact/mark_tag", payload=payload)


def set_remark(userid, external_userid, remark, description, company):
    payload = {"userid": userid, "external_userid": external_userid}
    if remark:
        payload["remark"] = remark
    if description:
        payload["description"] = description
    if company:
        payload["remark_company"] = company
    return api("externalcontact/remark", payload=payload)


# ---------------------------------------------------------------- 校验


def validate_row(row, tag_map):
    """返回 (错误列表, 解析后的动作)。tag_map 为 None 时把填的值当 tag_id 直接用。"""
    errors = []
    add_raw = split_list(row.get("add_tags"))
    rm_raw = split_list(row.get("remove_tags"))
    remark = (row.get("remark") or "").strip()
    desc = (row.get("description") or "").strip()
    company = (row.get("remark_company") or "").strip()

    if len(remark) > 20:
        errors.append(f"remark 超长 {len(remark)}/20")
    if len(desc) > 150:
        errors.append(f"description 超长 {len(desc)}/150")
    if len(company) > 20:
        errors.append(f"remark_company 超长 {len(company)}/20")

    add_ids, rm_ids = [], []
    for name in add_raw:
        if tag_map is None:
            add_ids.append(name)
            continue
        tid = tag_map.get(name)
        if not tid:
            errors.append(f"找不到标签「{name}」")
        else:
            add_ids.append(tid)
    for name in rm_raw:
        if tag_map is None:
            rm_ids.append(name)
            continue
        tid = tag_map.get(name)
        if not tid:
            errors.append(f"找不到标签「{name}」")
        else:
            rm_ids.append(tid)

    return errors, {
        "add": add_ids,
        "remove": rm_ids,
        "remark": remark,
        "description": desc,
        "company": company,
    }


# ---------------------------------------------------------------- 子命令


def cmd_auth(args):
    users = get_follow_users()
    info(f"凭证可用。配置了客户联系的成员 {len(users)} 人：")
    for uid in users:
        info(f"  - {uid}")
    if not users:
        info("  注意：0 人说明「客户联系 → 使用范围」里还没配置成员，接口会拿不到客户。")


def build_row(uid, ext):
    """拉一个客户的详情，填成一行（供并发调用）。"""
    row = {k: "" for k in CONTACT_FIELDS}
    row["userid"] = uid
    row["external_userid"] = ext
    full = get_contact_full(uid, ext)
    ec = full.get("external", {})
    fu = full.get("follow", {})
    # name=客户昵称；remark=备注；description=描述（三者别再串位）
    row["name"] = ec.get("name") or ""
    row["remark"] = fu.get("remark") or ""
    row["description"] = fu.get("description") or ""
    row["tags"] = ",".join(
        t.get("tag_name", "") for t in fu.get("tags", [])
        if t.get("type", 1) in (1, 3)
    )
    row["personal_tags"] = ",".join(
        t.get("tag_name", "") for t in fu.get("tags", [])
        if t.get("type") == 2
    )
    row["tag_groups"] = ",".join(
        sorted({t.get("group_name", "") for t in fu.get("tags", [])})
    )
    row["corp_name"] = ec.get("corp_name") or ""
    row["corp_full_name"] = ec.get("corp_full_name") or ""
    row["position"] = ec.get("position") or ""
    row["type"] = {1: "微信用户", 2: "企业微信用户"}.get(ec.get("type"), ec.get("type", ""))
    row["gender"] = {0: "未知", 1: "男", 2: "女"}.get(ec.get("gender"), ec.get("gender", ""))
    row["createtime"] = fmt_time(fu.get("createtime"))
    aw = fu.get("add_way")
    row["add_way"] = ADD_WAY.get(aw, aw if aw != "" else "")
    row["state"] = fu.get("state") or ""
    row["oper_userid"] = fu.get("oper_userid") or ""
    row["unionid"] = ec.get("unionid") or ""
    row["external_profile"] = fmt_profile(ec.get("external_profile"))
    # 备注手机号原样导出：管理员核对和名单匹配要用
    row["remark_mobiles"] = ",".join(fu.get("remark_mobiles") or [])
    return row


def cmd_list(args):
    from concurrent.futures import ThreadPoolExecutor

    users = [args.userid] if args.userid else get_follow_users()
    if not users:
        die("没有可用的成员，请先在管理后台配置「客户联系 → 使用范围」")
    fetch_token()  # 提前取 token，避免多线程同时写缓存
    rows = []
    total = 0
    for uid in users:
        ids = list_contacts(uid)
        info(f"{uid}: {len(ids)} 个客户")
        if args.detail and ids:
            with ThreadPoolExecutor(max_workers=args.workers) as ex:
                rows.extend(ex.map(lambda e: build_row(uid, e), ids))
        else:
            for ext in ids:
                row = {k: "" for k in CONTACT_FIELDS}
                row["userid"] = uid
                row["external_userid"] = ext
                rows.append(row)
        total += len(ids)
        time.sleep(args.sleep)
    write_csv(args.out, rows, CONTACT_FIELDS)
    info(f"已写入 {args.out}（{total} 行）")


def cmd_tags(args):
    data = api("externalcontact/get_corp_tag_list", payload={})
    for group in data.get("tag_group", []):
        info(f"[{group.get('group_name')}]  id={group.get('group_id')}")
        for tag in group.get("tag", []):
            info(f"    {tag.get('name')}  id={tag.get('id')}")


def cmd_plan(args):
    rows = read_csv(args.contacts)
    out = []
    for r in rows:
        out.append(
            {
                "userid": r.get("userid", ""),
                "external_userid": r.get("external_userid", ""),
                "name": r.get("name", ""),
                "add_tags": "",
                "remove_tags": "",
                "remark": "",
                "description": "",
                "remark_company": "",
            }
        )
    write_csv(args.out, out, PLAN_FIELDS)
    info(f"已生成 {args.out}（{len(out)} 行）。填好 add_tags / remark 后执行 apply。")


def cmd_apply(args):
    rows = read_csv(args.csv)
    tag_map = None if args.tag_ids else get_tag_map()
    id_to_name = {v: k for k, v in tag_map.items() if k != v} if tag_map else {}
    if tag_map is not None and not tag_map and not args.skip_tag_check:
        info("提示：企业标签库为空，任何 add_tags 都会被判为找不到标签。")

    plan = []
    bad = 0
    for idx, row in enumerate(rows, start=2):
        uid = (row.get("userid") or "").strip()
        ext = (row.get("external_userid") or "").strip()
        if not uid or not ext:
            info(f"第 {idx} 行缺少 userid / external_userid，跳过")
            bad += 1
            continue
        errors, act = validate_row(row, tag_map)
        if errors:
            info(f"第 {idx} 行 {ext}：{'；'.join(errors)}")
            bad += 1
            continue
        if not (act["add"] or act["remove"] or act["remark"] or act["description"] or act["company"]):
            continue
        plan.append((uid, ext, act, (row.get("name") or "").strip()))

    info(f"待执行 {len(plan)} 行，跳过/报错 {bad} 行。")
    if bad and not args.skip_invalid:
        die("存在非法行，已中止（加 --skip-invalid 可跳过它们继续）")
    if not plan:
        return
    if not args.yes:
        info("dry-run：未提交任何修改。确认无误后加 --yes 执行。")
        for uid, ext, act, name in plan[:5]:
            info(f"  示例 {uid}/{ext}: +{act['add']} -{act['remove']} remark={act['remark']!r}")
        if len(plan) > 5:
            info(f"  …另有 {len(plan) - 5} 行")
        return

    ok = fail = 0
    for i, (uid, ext, act, name) in enumerate(plan, start=1):
        bad = False
        if act["add"] or act["remove"]:
            r = mark_tag(uid, ext, act["add"], act["remove"])
            if r.get("errcode", 0) != 0:
                info(f"[{i}/{len(plan)}] tag 失败 {ext}：{r.get('errcode')} {r.get('errmsg')}")
                bad = True
        # 打标签失败也照样试备注：两个动作互不依赖，别因为一个失败就漏掉另一个
        if act["remark"] or act["description"] or act["company"]:
            r = set_remark(uid, ext, act["remark"], act["description"], act["company"])
            if r.get("errcode", 0) != 0:
                info(f"[{i}/{len(plan)}] remark 失败 {ext}：{r.get('errcode')} {r.get('errmsg')}")
                bad = True
        fail += bad
        ok += not bad
        if not bad:
            # 机器可读的逐条回执：控制台据此把「某位客户刚被改成什么样」实时流给用户看。
            # 制表符分隔，避免客户昵称里的标点打乱解析；换行和制表符本身先清掉。
            clean = lambda v: str(v or "").replace("\t", " ").replace("\n", " ").replace("\r", " ")
            add_names = [id_to_name.get(t, t) for t in act["add"]]
            rm_names = [id_to_name.get(t, t) for t in act["remove"]]
            info("\t".join([f"[{i}/{len(plan)}] ok {ext}", clean(name),
                            clean(",".join(add_names)), clean(",".join(rm_names)),
                            clean(act["remark"])]))
        if i % 20 == 0:
            info(f"进度 {i}/{len(plan)}")
        time.sleep(args.sleep)

    info(f"完成：成功 {ok}，失败 {fail}")


def cmd_verify(args):
    rows = read_csv(args.csv)
    tag_map = None if args.tag_ids else get_tag_map()
    id_to_name = {}
    if tag_map:
        id_to_name = {v: k for k, v in tag_map.items() if k != v}
    miss = 0
    for row in rows:
        uid = (row.get("userid") or "").strip()
        ext = (row.get("external_userid") or "").strip()
        if not uid or not ext:
            continue
        fu = get_contact(uid, ext)
        if not fu:
            info(f"{ext}: 拿不到详情（可能不在可见范围）")
            miss += 1
            continue
        have_tags = {t.get("tag_id") for t in fu.get("tags", [])}
        want = set(split_list(row.get("add_tags")))
        want_ids = {tag_map.get(x, x) for x in want}
        lack = want_ids - have_tags
        cur_remark = fu.get("remark") or ""
        cur_desc = fu.get("description") or ""
        problems = []
        if lack:
            problems.append(f"缺标签 {[id_to_name.get(x, x) for x in lack]}")
        if (row.get("remark") or "") and cur_remark != row["remark"].strip():
            problems.append(f"备注不一致（现为 {cur_remark!r}）")
        if (row.get("description") or "") and cur_desc != row["description"].strip():
            problems.append("描述不一致")
        if problems:
            info(f"{ext}: " + "；".join(problems))
            miss += 1
        time.sleep(args.sleep)
    info(f"核对完成，异常 {miss} 条")


# ---------------------------------------------------------------- 入口


def build_parser():
    p = argparse.ArgumentParser(
        prog="wecom_contacts",
        description="企业微信外部联系人批量打标签 / 改备注（仅用官方接口）",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    au = sub.add_parser("auth", help="检查凭证，列出配置了客户联系的成员")
    au.set_defaults(func=cmd_auth)

    lp = sub.add_parser("list", help="拉取存量客户名单")
    lp.add_argument("--userid", help="只拉某个成员，默认全部")
    lp.add_argument("--detail", action="store_true", help="顺带拉每个客户的备注和标签（慢）")
    lp.add_argument("--out", default=str(DATA / "contacts.csv"))
    lp.add_argument("--sleep", type=float, default=0.05)
    lp.add_argument("--workers", type=int, default=8, help="并发拉详情的线程数")
    lp.set_defaults(func=cmd_list)

    tp = sub.add_parser("tags", help="列出企业标签（名字和 id）")
    tp.set_defaults(func=cmd_tags)

    pp = sub.add_parser("plan", help="用名单生成待填写的执行表")
    pp.add_argument("--contacts", default=str(DATA / "contacts.csv"))
    pp.add_argument("--out", default=str(DATA / "plan.csv"))
    pp.set_defaults(func=cmd_plan)

    ap = sub.add_parser("apply", help="执行打标签 / 改备注")
    ap.add_argument("--csv", default=str(DATA / "plan.csv"))
    ap.add_argument("--yes", action="store_true", help="真正提交（默认 dry-run）")
    ap.add_argument("--skip-invalid", action="store_true", help="跳过非法行继续")
    ap.add_argument("--skip-tag-check", action="store_true")
    ap.add_argument("--tag-ids", action="store_true", help="add_tags 里填的已经是 tag_id，不查标签库")
    ap.add_argument("--sleep", type=float, default=0.12)
    ap.set_defaults(func=cmd_apply)

    vp = sub.add_parser("verify", help="回读核对打标和备注结果")
    vp.add_argument("--csv", default=str(DATA / "plan.csv"))
    vp.add_argument("--tag-ids", action="store_true")
    vp.add_argument("--sleep", type=float, default=0.05)
    vp.set_defaults(func=cmd_verify)

    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except KeyboardInterrupt:
        info("\n已中断")
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
