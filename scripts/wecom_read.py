#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
只读查询：把企业微信里能读的数据一句话问出来。

只调用只读接口（get / list），不建、不改、不删、不发。
凭证和 wecom_contacts.py 用同一份：环境变量 WECOM_CORP_ID / WECOM_SECRET_EXTERNAL_CONTACT，
没有就读 数据/config.json。Secret 不会出现在任何输出里。

用法（AI 在后台跑，加 --json 输出机器可读结果）：
    python scripts/wecom_read.py tags --json
    python scripts/wecom_read.py members --json
    python scripts/wecom_read.py groups [--chat-id CHAT_ID] --json
    python scripts/wecom_read.py unassigned --json
    python scripts/wecom_read.py transfer --customer EXTERNAL_USERID --json
    python scripts/wecom_read.py send-list [--days 29] --json
    python scripts/wecom_read.py send-result --msgid MSGID --json
    python scripts/wecom_read.py moments [--days 7] --json
    python scripts/wecom_read.py moment-strategies --json
    python scripts/wecom_read.py contact-ways --json
    python scripts/wecom_read.py behavior [--days 7] [--userid UID] --json
    python scripts/wecom_read.py agent --agentid AGENTID --json
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOME = Path(os.environ["WECOM_HOME"]).resolve() if os.environ.get("WECOM_HOME") else Path.cwd().resolve()
DATA = HOME / "数据"

sys.path.insert(0, str(HERE))

ERR_TEXT = {
    40001: "Secret 不对，去「应用管理 → 自建 → 应用」重新查看 Secret。",
    40013: "企业ID 不对。",
    40003: "企业ID 不存在，检查是否复制完整。",
    40014: "登录凭证失效，重试一次即可。",
    41001: "Secret 没填或填错了。",
    42001: "登录凭证过期，重试一次即可。",
    45009: "调用太频繁，等一分钟再试。",
    45033: "调用太频繁，工具会自动放慢。",
    48002: "这个 Secret 没有客户联系的权限。",
    60011: "应用没权限：自建应用没加进「可调用接口的应用」，或这个员工不在可见范围。",
    60020: "这台电脑的网络地址不在「可信 IP」里。",
    84061: "这个员工名下没有客户（正常）。",
    40096: "客户ID 无效，可能客户已删除好友。",
    84067: "这个客户已经不是该员工的好友了。",
}


def err_text(code):
    return ERR_TEXT.get(code, f"企业微信返回错误 {code}")


def _load_creds():
    """环境变量优先；没有就读本机 数据/config.json（和网页连接的凭证是同一份）。"""
    corp = os.environ.get("WECOM_CORP_ID", "").strip()
    sec = os.environ.get("WECOM_SECRET_EXTERNAL_CONTACT", "").strip()
    if corp and sec:
        return corp, sec
    try:
        cfg = json.loads((DATA / "config.json").read_text(encoding="utf-8"))
    except Exception:
        cfg = {}
    corp = corp or (cfg.get("corp_id") or "").strip()
    sec = sec or (cfg.get("secret") or "").strip()
    if not corp or not sec:
        fail("还没连接企业微信：先在网页上完成连接（运行 python app/console.py start 打开网页），或者告诉我用哪个企业的凭证。")
    return corp, sec


def fail(msg, code=1):
    print(msg, file=sys.stderr)
    sys.exit(code)


def _wc():
    os.environ.setdefault("WECOM_CORP_ID", "")
    corp, sec = _load_creds()
    os.environ["WECOM_CORP_ID"] = corp
    os.environ["WECOM_SECRET_EXTERNAL_CONTACT"] = sec
    import wecom_contacts as W

    def _die(msg, code=1):
        raise RuntimeError(msg)

    W.die = _die
    return W


def _api(W, path, payload=None, query=None):
    """调接口；errcode 非 0 直接抛出带人话的异常。"""
    try:
        d = W.api(path, payload=payload, query=query)
    except SystemExit:
        raise RuntimeError("请求失败（凭证或网络问题）")
    code = d.get("errcode", 0)
    if code:
        raise RuntimeError(f"{err_text(code)}（错误码 {code}）")
    return d


def _member_names():
    """userid → 姓名。来自 数据/member_names.json；没有就返回空。"""
    try:
        m = json.loads((DATA / "member_names.json").read_text(encoding="utf-8"))
    except Exception:
        m = {}
    return {uid: (v or {}).get("name") or uid for uid, v in m.items()}


def _name(uid, names=None):
    if not uid:
        return ""
    names = names if names is not None else _member_names()
    return names.get(uid) or uid


def _fmt(ts, fmt="%Y-%m-%d %H:%M"):
    try:
        return time.strftime(fmt, time.localtime(int(ts)))
    except (TypeError, ValueError, OSError):
        return ""


# ---------------------------------------------------------------- 各只读能力


def cmd_tags(W, args):
    """企业标签库：组、组内标签。"""
    d = _api(W, "externalcontact/get_corp_tag_list", payload={})
    groups = []
    for g in d.get("tag_group", []) or []:
        tags = [{"name": t.get("name", ""), "id": t.get("id", "")} for t in g.get("tag", []) or []]
        groups.append({"name": g.get("group_name", ""), "id": g.get("group_id", ""),
                       "tags": tags, "n": len(tags)})
    return {"total_groups": len(groups), "total_tags": sum(g["n"] for g in groups), "groups": groups}


def cmd_members(W, args):
    """员工姓名、部门、职位。绝不带出办公电话。"""
    depts = {}
    try:
        dd = _api(W, "department/list")
        for x in dd.get("department", []) or []:
            depts[x.get("id")] = x.get("name", "")
    except Exception:
        depts = {}
    d = _api(W, "user/list", query={"department_id": 1, "fetch_child": 1})
    out = []
    for u in d.get("userlist", []) or []:
        out.append({
            "userid": u.get("userid", ""),
            "name": u.get("name", "") or u.get("userid", ""),
            "departments": [depts.get(i) or str(i) for i in (u.get("department") or [])],
            "position": u.get("position", ""),
        })
    return {"total": len(out), "departments": [{"id": k, "name": v} for k, v in depts.items()],
            "members": out}


def _group_detail(W, chat_id, names):
    d = _api(W, "externalcontact/groupchat/get", payload={"chat_id": chat_id, "need_name": 1})
    info = d.get("chat_info", {}) or {}
    members = info.get("member_list", []) or []
    internal, external = [], []
    for m in members:
        uid = m.get("userid", "")
        item = {"userid": uid, "type": m.get("type"), "name": m.get("name", "") or _name(uid, names)}
        if m.get("type") == 2:
            external.append(item)
        else:
            internal.append(item)
    return {
        "chat_id": chat_id,
        "name": info.get("name", "") or "",
        "owner": _name(info.get("owner", ""), names),
        "create_time": _fmt(info.get("create_time")),
        "members": len(members),
        "internal": internal,
        "external": external,
    }


def cmd_groups(W, args):
    """客户群：列表 + 每个群的外部客户；或单个群成员。"""
    names = _member_names()
    if args.chat_id:
        return _group_detail(W, args.chat_id, names)
    ids, cursor = [], ""
    while True:
        body = {"limit": 100}
        if cursor:
            body["cursor"] = cursor
        d = _api(W, "externalcontact/groupchat/list", payload=body)
        ids += [x.get("chat_id") for x in d.get("group_chat_list", []) or [] if x.get("chat_id")]
        cursor = d.get("next_cursor", "") or ""
        if not cursor:
            break
    groups, ext_all = [], set()
    for cid in ids:
        try:
            g = _group_detail(W, cid, names)
        except Exception as e:
            groups.append({"chat_id": cid, "error": str(e)})
            continue
        ext_ids = [x["userid"] for x in g["external"]]
        ext_all.update(ext_ids)
        groups.append({"chat_id": cid, "name": g["name"], "owner": g["owner"],
                       "create_time": g["create_time"], "members": g["members"],
                       "external": len(ext_ids)})
    return {"total": len(groups), "external_unique": len(ext_all), "groups": groups}


def cmd_unassigned(W, args):
    """离职未分配客户（页码分页）。"""
    names = _member_names()
    out, page_id = [], 0
    while True:
        d = _api(W, "externalcontact/get_unassigned_list",
                 payload={"page_id": page_id, "page_size": 100})
        info = d.get("info", []) or []
        for x in info:
            hu = x.get("handover_userid", "")
            out.append({"handover": _name(hu, names), "handover_userid": hu,
                        "external_userid": x.get("external_userid", ""),
                        "dimission_time": _fmt(x.get("dimission_time"))})
        if d.get("is_last") or not info or len(info) < 100:
            break
        page_id += 1
        if page_id > 200:   # 最多 2 万条，防止接口异常时死循环
            break
    return {"total": len(out), "items": out}


def cmd_transfer(W, args):
    """查继承结果。必须传客户ID（传交接双方会被企微拒）。"""
    if not args.customer:
        fail("查继承结果必须带 --customer <客户ID>（external_userid）。"
             "只给客户ID 时企微才认，传交接双方会被拒。", 2)
    names = _member_names()
    d = _api(W, "externalcontact/get_transfer_result",
             payload={"external_userid": args.customer})
    items = []
    for x in d.get("customer", []) or []:
        hu, tu = x.get("handover_userid", ""), x.get("takeover_userid", "")
        items.append({"from": _name(hu, names), "from_userid": hu,
                      "to": _name(tu, names), "to_userid": tu,
                      "status": x.get("transfer_status", x.get("status")),
                      "transfer_time": _fmt(x.get("transfer_time", x.get("last_transfer_time")))})
    return {"customer": args.customer, "total": len(items), "items": items}


def cmd_send_list(W, args):
    """历史群发列表（get_groupmsg_list_v2）。时间跨度不能超过 1 个月。"""
    if args.days > 30:
        fail("群发列表一次最多查 1 个月（30 天）内的记录，请把 --days 调到 30 以内。", 2)
    names = _member_names()
    end = int(time.time())
    start = end - args.days * 86400
    out, cursor = [], ""
    while True:
        body = {"chat_type": args.chat_type, "start_time": start, "end_time": end,
                "limit": 100}
        if cursor:
            body["cursor"] = cursor
        d = _api(W, "externalcontact/get_groupmsg_list_v2", payload=body)
        for x in d.get("group_msg_list", []) or []:
            c = x.get("creator", "")
            out.append({"msgid": x.get("msgid", ""), "creator": _name(c, names),
                        "creator_userid": c, "create_time": _fmt(x.get("create_time")),
                        "create_type": x.get("create_type"),
                        "chat_type": x.get("chat_type")})
        cursor = d.get("next_cursor", "") or ""
        if not cursor:
            break
    return {"days": args.days, "total": len(out), "items": out}


TASK_STATUS = {0: "未发送", 2: "已发送"}
SEND_STATUS = {0: "未发送", 1: "已发送", 2: "客户已不是好友，发送失败",
               3: "客户已收到其他群发消息，发送失败"}


def _status_text(table, code):
    if code in table:
        return table[code]
    return f"未知状态 {code}" if code is not None else ""


def cmd_send_result(W, args):
    """群发执行结果：哪个员工发了没发（get_groupmsg_task）+ 发给谁成没成（get_groupmsg_send_result）。
    参数必须放 body：msgid + userid + limit。"""
    if not args.msgid:
        fail("查群发结果必须带 --msgid <群发ID>，先跑 send-list 看有哪些群发。", 2)
    names = _member_names()
    d = _api(W, "externalcontact/get_groupmsg_task",
             payload={"msgid": args.msgid, "limit": 100})
    tasks = []
    for t in d.get("task_list", []) or []:
        uid = t.get("userid", "")
        tasks.append({"userid": uid, "name": _name(uid, names),
                      "status": t.get("status"),
                      "status_text": _status_text(TASK_STATUS, t.get("status")),
                      "send_time": _fmt(t.get("send_time"))})
    sends = {}
    for t in tasks:
        uid = t["userid"]
        body = {"msgid": args.msgid, "userid": uid, "limit": 100}
        sd = _api(W, "externalcontact/get_groupmsg_send_result", payload=body)
        sends[uid] = [{"external_userid": s.get("external_userid", ""),
                       "status": s.get("status"),
                       "status_text": _status_text(SEND_STATUS, s.get("status")),
                       "send_time": _fmt(s.get("send_time"))}
                      for s in sd.get("send_list", []) or []]
    return {"msgid": args.msgid, "tasks": tasks, "sends": sends}


def cmd_moments(W, args):
    """客户朋友圈列表（get_moment_list）。必须传起止时间。"""
    names = _member_names()
    end = int(time.time())
    start = end - args.days * 86400
    out, cursor = [], ""
    while True:
        body = {"start_time": start, "end_time": end, "limit": 100}
        if cursor:
            body["cursor"] = cursor
        d = _api(W, "externalcontact/get_moment_list", payload=body)
        for x in d.get("moment_list", []) or []:
            c = x.get("creator", "")
            out.append({"moment_id": x.get("moment_id", ""), "creator": _name(c, names),
                        "creator_userid": c, "create_time": _fmt(x.get("create_time"))})
        cursor = d.get("next_cursor", "") or ""
        if not cursor:
            break
    return {"days": args.days, "total": len(out), "items": out}


def cmd_moment_strategies(W, args):
    """朋友圈策略列表（moment_strategy/list，不是 get）。"""
    d = _api(W, "externalcontact/moment_strategy/list", payload={})
    items = []
    for x in d.get("strategy", []) or []:
        items.append({"strategy_id": x.get("strategy_id", ""),
                      "strategy_name": x.get("strategy_name", ""),
                      "create_time": _fmt(x.get("create_time"))})
    return {"total": len(items), "items": items}


def cmd_contact_ways(W, args):
    """渠道活码列表（list_contact_way）。后台手建的活码这里读不到。"""
    d = _api(W, "externalcontact/list_contact_way")
    items = []
    for x in d.get("contact_way", []) or []:
        items.append({"config_id": x.get("config_id", ""), "remark": x.get("remark", ""),
                      "type": x.get("type"), "state": x.get("state", ""),
                      "scene": x.get("scene", ""), "skip_verify": x.get("skip_verify"),
                      "create_time": _fmt(x.get("create_time"))})
    return {"total": len(items), "items": items}


def cmd_behavior(W, args):
    """员工行为数据（get_user_behavior_data）。按员工汇总，不能给客户分层；跨度必须小于 30 天。"""
    if args.days < 1 or args.days > 29:
        fail("员工行为数据的时间跨度必须小于 30 天（实测最多 29 天；填 30 天企微报 600018）。请把 --days 调到 1–29。", 2)
    names = _member_names()
    if args.userid:
        uids = [args.userid]
    else:
        try:
            d = _api(W, "externalcontact/get_follow_user_list")
            uids = [x.get("userid") if isinstance(x, dict) else x for x in d.get("follow_user", []) or []]
            uids = [u for u in uids if u]
        except Exception:
            d = _api(W, "user/list", query={"department_id": 1, "fetch_child": 1})
            uids = [x.get("userid") for x in d.get("userlist", []) or [] if x.get("userid")]
    end = int(time.time())
    start = end - args.days * 86400
    users = []
    for uid in uids:
        bd = _api(W, "externalcontact/get_user_behavior_data",
                  payload={"userid": uid, "start_time": start, "end_time": end})
        rows = bd.get("behavior_data", []) or []
        chat = sum(int(r.get("chat_cnt") or 0) for r in rows)
        msg = sum(int(r.get("message_cnt") or 0) for r in rows)
        new_c = sum(int(r.get("new_contact_cnt") or 0) for r in rows)
        new_a = sum(int(r.get("new_apply_cnt") or 0) for r in rows)
        neg = sum(int(r.get("negative_feedback_cnt") or 0) for r in rows)
        rep = [float(r.get("reply_percentage") or 0) for r in rows]
        avg_rep = [float(r.get("avg_reply_time") or 0) for r in rows]
        users.append({"userid": uid, "name": _name(uid, names), "points": len(rows),
                      "chat_cnt": chat, "message_cnt": msg,
                      "reply_percentage": round(sum(rep) / len(rep), 1) if rep else 0.0,
                      "avg_reply_time": round(sum(avg_rep) / len(avg_rep), 1) if avg_rep else 0.0,
                      "new_contact_cnt": new_c, "new_apply_cnt": new_a,
                      "negative_feedback_cnt": neg})
    users.sort(key=lambda x: (-x["chat_cnt"], -x["message_cnt"]))
    return {"days": args.days, "users": users}


def cmd_moment_result(W, args):
    """查朋友圈群发任务结果（get_moment_task_result，参数 jobid）。"""
    if not args.jobid:
        fail("查朋友圈任务结果需要 --jobid <任务ID>：建朋友圈群发任务时返回的那个 jobid。", 2)
    d = _api(W, "externalcontact/get_moment_task_result", query={"jobid": args.jobid})
    res = d.get("result") or {}
    return {"jobid": args.jobid, "status": d.get("status"), "type": d.get("type", ""),
            "moment_id": res.get("moment_id", ""),
            "invalid_senders": (d.get("invalid_sender_list") or {}).get("user_list") or []}


def cmd_agent(W, args):
    """应用信息（agent/get）。需要自建应用的 agentid（后台应用页面能看到）。"""
    aid = (args.agentid or os.environ.get("WECOM_AGENT_ID") or "").strip()
    if not aid:
        fail("应用信息需要 --agentid <应用ID>：企业微信后台「应用管理 → 自建 → 应用」页面上的 AgentId 数字。", 2)
    d = _api(W, "agent/get", query={"agentid": aid})
    return {"agentid": d.get("agentid", aid), "name": d.get("name", ""),
            "description": d.get("description", ""), "square_logo_url": d.get("square_logo_url", "")}


# ---------------------------------------------------------------- 入口


def _human(cmd, d):
    say = lambda s: print(s)
    if cmd == "tags":
        for g in d["groups"]:
            say(f"[{g['name']}]  {g['n']} 个标签")
            for t in g["tags"]:
                say(f"  - {t['name']}")
    elif cmd == "members":
        for m in d["members"]:
            dept = "、".join(m["departments"]) or "（未分组）"
            say(f"{m['name']}  {dept}  {m['position']}")
    elif cmd == "groups":
        if "name" in d and "external" in d:
            say(f"{d['name']}：{d['members']} 人，其中外部客户 {len(d['external'])}")
            for x in d["external"]:
                say(f"  - {x['name']}  {x['userid']}")
        else:
            say(f"客户群 {d['total']} 个，群内不同外部客户 {d['external_unique']} 位")
            for g in d.get("groups", [])[:30]:
                say(f"  - {g.get('name') or g.get('chat_id')}  群主 {g.get('owner', '')}  {g.get('members', '')} 人")
    elif cmd == "unassigned":
        say(f"离职未分配客户 {d['total']} 条")
        for x in d["items"][:30]:
            say(f"  - 原跟进 {x['handover']}  {x['external_userid']}")
    elif cmd == "transfer":
        say(f"客户 {d['customer']}：{d['total']} 条继承记录")
        for x in d["items"]:
            say(f"  - {x['from']} → {x['to']}  {x['transfer_time']}")
    elif cmd == "send-list":
        say(f"近 {d['days']} 天群发 {d['total']} 条")
        for x in d["items"]:
            say(f"  - {x['create_time']}  创建人 {x['creator']}  {x['msgid']}")
    elif cmd == "send-result":
        say(f"群发 {d['msgid']}：{len(d['tasks'])} 位成员")
        for t in d["tasks"]:
            say(f"  - {t['name']}：{t['status_text']}  {t['send_time']}")
            for s in d["sends"].get(t["userid"], []):
                say(f"      {s['external_userid']}  {s['status_text']}")
    elif cmd == "moments":
        say(f"近 {d['days']} 天朋友圈 {d['total']} 条")
        for x in d["items"]:
            say(f"  - {x['create_time']}  {x['creator']}")
    elif cmd == "moment-strategies":
        say(f"朋友圈策略 {d['total']} 条")
        for x in d["items"]:
            say(f"  - {x['strategy_name']}")
    elif cmd == "moment-result":
        say(f"朋友圈任务 {d['jobid']}：状态 {d['status']}，朋友圈ID {d['moment_id'] or '（还没有）'}")
    elif cmd == "contact-ways":
        say(f"渠道活码 {d['total']} 个（只有接口建的能读到）")
        for x in d["items"]:
            say(f"  - {x['remark'] or x['config_id']}  渠道 {x['state']}")
    elif cmd == "behavior":
        say(f"近 {d['days']} 天员工行为（按员工汇总，不是按客户）")
        for u in d["users"]:
            say(f"  - {u['name']}：聊 {u['chat_cnt']} 次 / {u['message_cnt']} 条，回复率 {u['reply_percentage']}%")
    elif cmd == "agent":
        say(f"{d['name']}（AgentId {d['agentid']}）")


COMMANDS = {
    "tags": (cmd_tags, "企业标签库"),
    "members": (cmd_members, "员工姓名、部门、职位"),
    "groups": (cmd_groups, "客户群列表与成员（--chat-id 看单个群）"),
    "unassigned": (cmd_unassigned, "离职未分配客户"),
    "transfer": (cmd_transfer, "查继承结果（--customer 必填）"),
    "send-list": (cmd_send_list, "历史群发列表（--days 默认 30，最多 30）"),
    "send-result": (cmd_send_result, "群发执行结果（--msgid 必填）"),
    "moments": (cmd_moments, "客户朋友圈列表（--days 默认 7）"),
    "moment-strategies": (cmd_moment_strategies, "朋友圈策略列表"),
    "moment-result": (cmd_moment_result, "查朋友圈任务结果（--jobid 必填）"),
    "contact-ways": (cmd_contact_ways, "渠道活码列表"),
    "behavior": (cmd_behavior, "员工行为数据（--days 默认 7，最多 29）"),
    "agent": (cmd_agent, "应用信息（--agentid 必填）"),
}


def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    p = argparse.ArgumentParser(prog="wecom_read", description="企业微信只读查询（不会写任何数据）")
    sub = p.add_subparsers(dest="cmd", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="输出 JSON（给 AI 读）")

    def add(name):
        return sub.add_parser(name, parents=[common], help=COMMANDS[name][1])

    add("tags")
    add("members")
    sp = add("groups")
    sp.add_argument("--chat-id", default="", help="只看这个群（chat_id）")
    add("unassigned")
    sp = add("transfer")
    sp.add_argument("--customer", default="", help="客户ID（external_userid），必填")
    sp = add("send-list")
    sp.add_argument("--days", type=int, default=30, help="查最近几天（最多 30）")
    sp.add_argument("--chat-type", default="single", choices=("single", "group"),
                    help="群发类型：single 发给客户（默认），group 发给客户群")
    sp = add("send-result")
    sp.add_argument("--msgid", default="", help="群发ID，必填")
    sp = add("moments")
    sp.add_argument("--days", type=int, default=7, help="查最近几天（默认 7）")
    add("moment-strategies")
    sp = add("moment-result")
    sp.add_argument("--jobid", default="", help="朋友圈群发任务 ID（jobid），必填")
    add("contact-ways")
    sp = add("behavior")
    sp.add_argument("--days", type=int, default=7, help="最近几天（1–29，默认 7）")
    sp.add_argument("--userid", default="", help="只看某位员工")
    sp = add("agent")
    sp.add_argument("--agentid", default="", help="自建应用的 AgentId，必填")

    args = p.parse_args(argv)
    args.func = COMMANDS[args.cmd][0]
    try:
        W = _wc()
        data = args.func(W, args)
    except RuntimeError as e:
        fail(str(e), 1)
    except KeyboardInterrupt:
        return 130
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=1))
    else:
        _human(args.cmd, data)
    return 0


if __name__ == "__main__":
    sys.exit(main())
