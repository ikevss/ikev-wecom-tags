#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""写操作确认单的规则表。

流程分两步，写不写由用户在网页上说了算：
1. AI 调 `console.py write-ask <kind> --data '{...}' --note '...'`：
   只校验参数、生成一张确认单（落盘），不调企业微信接口。
2. 用户在本机网页「确认单」页看过内容，点「确认执行」：
   控制台才真正调用企业微信写接口，把结果写回确认单。

每种写操作在这里登记：调哪个接口、哪些字段必填、给用户看的人话说明、不可逆提醒。
参数名来自企业微信官方文档（2026-12-17 核对）；除已实测过的（建标签 / 打标签 / 改备注 / 群发），
其余接口第一次在真实企业里用时仍要留意返回码。
"""

import json


def _need(payload, *fields):
    for f in fields:
        if not str(payload.get(f) or "").strip():
            raise ValueError(f"缺少必填字段 {f}")


def _member(ctx, uid):
    try:
        return ctx["member"](uid) or uid
    except Exception:
        return uid or ""


def _contact_name(ctx, eid):
    try:
        c = ctx["contact"](eid) or {}
    except Exception:
        c = {}
    return c.get("name") or eid


def _short(text, n=80):
    text = str(text or "")
    return text[:n] + ("…" if len(text) > n else "")


# ---------------------------------------------------------------- 标签

def _v_tag_create(p):
    tags = p.get("tags")
    if not isinstance(tags, list) or not [t for t in tags if str(t).strip()]:
        raise ValueError('tags 必须是非空数组，例如 ["高意向"]')
    if not str(p.get("group_name") or "").strip() and not str(p.get("group_id") or "").strip():
        raise ValueError("需要 group_name（标签组名）或 group_id")


def _d_tag_create(p, ctx):
    return ["标签组：" + (p.get("group_name") or p.get("group_id") or ""),
            "新建标签：" + "、".join(str(t).strip() for t in p["tags"]) + f"（共 {len(p['tags'])} 个）"]


def _a_tag_create(p):
    out = {"tag": [{"name": str(t).strip()} for t in p["tags"]]}
    if p.get("group_id"):
        out["group_id"] = p["group_id"]
    else:
        out["group_name"] = str(p["group_name"]).strip()
    return out


def _v_tag_edit(p):
    _need(p, "id", "name")


def _d_tag_edit(p, ctx):
    lines = [f"要改的标签/标签组 ID：{p['id']}", f"新名字：{p['name']}"]
    if p.get("order") is not None:
        lines.append(f"次序值：{p['order']}")
    return lines


def _a_tag_edit(p):
    out = {"id": p["id"], "name": p["name"]}
    if p.get("order") is not None:
        out["order"] = p["order"]
    return out


def _v_tag_delete(p):
    if not (p.get("tag_id") or p.get("group_id")):
        raise ValueError("tag_id 和 group_id 至少要有一个（都是数组）")


def _d_tag_delete(p, ctx):
    lines = []
    if p.get("tag_id"):
        lines.append(f"删除标签（{len(p['tag_id'])} 个）：" + "、".join(p["tag_id"][:20]))
    if p.get("group_id"):
        lines.append(f"删除标签组（{len(p['group_id'])} 个）：" + "、".join(p["group_id"][:20]))
    return lines


# ---------------------------------------------------------------- 打标签 / 改备注

def _v_mark_tag(p):
    _need(p, "userid", "external_userid")
    if not (p.get("add_tag") or p.get("remove_tag")):
        raise ValueError("add_tag 和 remove_tag 至少要有一个（企业标签 tag_id 数组）")


def _d_mark_tag(p, ctx):
    lines = [f"客户：{_contact_name(ctx, p['external_userid'])}",
             f"跟进员工：{_member(ctx, p['userid'])}"]
    if p.get("add_tag"):
        lines.append("打上标签（ID）：" + "、".join(p["add_tag"]))
    if p.get("remove_tag"):
        lines.append("移除标签（ID）：" + "、".join(p["remove_tag"]))
    return lines


def _v_remark(p):
    _need(p, "userid", "external_userid")
    if not any(k in p for k in ("remark", "description", "remark_company")):
        raise ValueError("remark / description / remark_company 至少要给一个")
    if len(str(p.get("remark") or "")) > 20:
        raise ValueError("remark 最多 20 个字")
    if len(str(p.get("description") or "")) > 150:
        raise ValueError("description 最多 150 个字")
    if len(str(p.get("remark_company") or "")) > 20:
        raise ValueError("remark_company 最多 20 个字")


def _d_remark(p, ctx):
    lines = [f"客户：{_contact_name(ctx, p['external_userid'])}",
             f"跟进员工：{_member(ctx, p['userid'])}"]
    for k, label in (("remark", "备注"), ("description", "描述"), ("remark_company", "备注公司名")):
        if k in p:
            lines.append(f"{label} → {p[k] if str(p[k]) else '（清空）'}")
    return lines


# ---------------------------------------------------------------- 在职继承

def _v_transfer_customer(p):
    _need(p, "handover_userid", "takeover_userid")
    if p["handover_userid"] == p["takeover_userid"]:
        raise ValueError("原跟进人和接替人不能是同一个人")
    ids = p.get("external_userid")
    if not isinstance(ids, list) or not ids:
        raise ValueError("external_userid 必须是非空数组（客户ID列表）")


def _d_transfer_customer(p, ctx):
    names = [_contact_name(ctx, e) for e in p["external_userid"]]
    lines = [f"原跟进人：{_member(ctx, p['handover_userid'])}",
             f"接替人：{_member(ctx, p['takeover_userid'])}",
             f"客户（{len(names)} 位）：" + "、".join(names[:10]) + ("…" if len(names) > 10 else "")]
    if p.get("transfer_success_msg"):
        lines.append("转接成功后发给客户的话：" + str(p["transfer_success_msg"]))
    return lines


def _a_transfer_customer(p):
    out = {"handover_userid": p["handover_userid"], "takeover_userid": p["takeover_userid"],
           "external_userid": list(p["external_userid"])}
    if p.get("transfer_success_msg"):
        out["transfer_success_msg"] = p["transfer_success_msg"]
    return out


def _v_transfer_group_chat(p):
    _need(p, "handover_userid", "takeover_userid")
    if p["handover_userid"] == p["takeover_userid"]:
        raise ValueError("原群主和新群主不能是同一个人")
    ids = p.get("chat_id_list")
    if not isinstance(ids, list) or not ids:
        raise ValueError("chat_id_list 必须是非空数组（客户群ID列表）")


def _d_transfer_group_chat(p, ctx):
    return [f"原群主：{_member(ctx, p['handover_userid'])}",
            f"新群主：{_member(ctx, p['takeover_userid'])}",
            f"客户群（{len(p['chat_id_list'])} 个）：" + "、".join(p["chat_id_list"][:10])
            + ("…" if len(p["chat_id_list"]) > 10 else "")]


def _a_transfer_group_chat(p):
    out = {"handover_userid": p["handover_userid"], "takeover_userid": p["takeover_userid"],
           "chat_id_list": list(p["chat_id_list"])}
    if p.get("transfer_success_msg"):
        out["transfer_success_msg"] = p["transfer_success_msg"]
    return out


# ---------------------------------------------------------------- 群发 / 朋友圈

def _v_send_group_msg(p):
    if p.get("chat_type", "single") not in ("single", "group"):
        raise ValueError("chat_type 只能是 single（发给客户）或 group（发给客户群）")
    if not (p.get("external_userid") or p.get("tag_filter")):
        raise ValueError("需要 external_userid（客户ID数组）或 tag_filter（企业标签筛选）")
    text = (p.get("text") or {}).get("content")
    if not text and not p.get("attachments"):
        raise ValueError("text.content 和 attachments 至少要有一个")
    if text and len(str(text).encode("utf-8")) > 4000:
        raise ValueError("text.content 最多 4000 字节")


def _d_send_group_msg(p, ctx):
    lines = ["类型：" + ("发给客户" if p.get("chat_type", "single") == "single" else "发给客户群")]
    ext = p.get("external_userid") or []
    if ext:
        names = [_contact_name(ctx, e) for e in ext]
        lines.append(f"客户（{len(names)} 位）：" + "、".join(names[:10]) + ("…" if len(names) > 10 else ""))
    if p.get("tag_filter"):
        lines.append("按企业标签筛选：" + json.dumps(p["tag_filter"], ensure_ascii=False))
    if p.get("sender"):
        lines.append("发送成员：" + _member(ctx, p["sender"]))
    text = (p.get("text") or {}).get("content") or ""
    if text:
        lines.append("文案：" + _short(text))
    return lines


def _a_send_group_msg(p):
    out = {"chat_type": p.get("chat_type", "single")}
    for k in ("external_userid", "tag_filter", "sender", "text", "attachments"):
        if p.get(k):
            out[k] = p[k]
    return out


def _v_cancel_groupmsg(p):
    _need(p, "msgid")


def _d_cancel_groupmsg(p, ctx):
    return ["要停止的群发 ID：" + p["msgid"]]


def _v_add_moment_task(p):
    text = (p.get("text") or {}).get("content")
    if not text and not p.get("attachments"):
        raise ValueError("text.content 和 attachments 至少要有一个")
    if p.get("start_time") and p.get("end_time") and int(p["start_time"]) >= int(p["end_time"]):
        raise ValueError("start_time 必须早于 end_time")


def _d_add_moment_task(p, ctx):
    text = (p.get("text") or {}).get("content") or ""
    lines = ["文案：" + (_short(text) if text else "（只有附件）")]
    vr = p.get("visible_range") or {}
    sl = vr.get("sender_list") or {}
    if sl.get("user_list"):
        lines.append("发表成员：" + "、".join(_member(ctx, u) for u in sl["user_list"]))
    if sl.get("department_list"):
        lines.append("发表部门 ID：" + "、".join(str(x) for x in sl["department_list"]))
    el = vr.get("external_contact_list") or {}
    if el.get("tag_list"):
        lines.append("可见客户标签：" + "、".join(str(t.get("tag_id", "")) for t in el["tag_list"]))
    if not vr:
        lines.append("可见范围：应用可见范围内的全部成员和他们的客户")
    if p.get("start_time") or p.get("end_time"):
        lines.append(f"时间范围：{p.get('start_time', '')} – {p.get('end_time', '')}")
    return lines


def _a_add_moment_task(p):
    return {k: p[k] for k in ("text", "attachments", "visible_range", "start_time", "end_time")
            if p.get(k)}


# ---------------------------------------------------------------- 渠道活码

def _v_add_contact_way(p):
    if p.get("type") not in (1, 2):
        raise ValueError("type 只能是 1（单人）或 2（多人）")
    if p.get("scene") not in (1, 2):
        raise ValueError("scene 只能是 1（小程序）或 2（二维码）")
    if not (p.get("user") or p.get("party")):
        raise ValueError("user（成员 userid 数组）和 party（部门 ID 数组）至少要有一个")


def _d_add_contact_way(p, ctx):
    lines = ["类型：" + ("单人" if p["type"] == 1 else "多人"),
             "场景：" + ("小程序" if p["scene"] == 1 else "二维码")]
    if p.get("user"):
        lines.append("使用成员：" + "、".join(_member(ctx, u) for u in p["user"]))
    if p.get("party"):
        lines.append("使用部门 ID：" + "、".join(str(x) for x in p["party"]))
    if p.get("state"):
        lines.append("渠道标识 state：" + str(p["state"]))
    if p.get("remark"):
        lines.append("备注：" + str(p["remark"]))
    if p.get("skip_verify") is False:
        lines.append("加好友需要验证")
    return lines


def _a_add_contact_way(p):
    return {k: p[k] for k in ("type", "scene", "style", "remark", "skip_verify", "state",
                              "user", "party", "is_temp", "expires_in", "chat_expires_in",
                              "unionid", "conclusions") if k in p}


def _v_update_contact_way(p):
    _need(p, "config_id")
    if not any(k in p for k in ("remark", "skip_verify", "state", "user", "party")):
        raise ValueError("update_contact_way 至少改一项：remark / skip_verify / state / user / party")


def _d_update_contact_way(p, ctx):
    lines = [f"活码 config_id：{p['config_id']}"]
    for k in ("remark", "state", "skip_verify", "user", "party"):
        if k in p:
            lines.append(f"{k} → {json.dumps(p[k], ensure_ascii=False)}")
    return lines


def _v_del_contact_way(p):
    _need(p, "config_id")


def _d_del_contact_way(p, ctx):
    return [f"要删除的活码 config_id：{p['config_id']}"]


# ---------------------------------------------------------------- 群欢迎语

def _v_group_welcome(p):
    text = (p.get("text") or {}).get("content")
    if not text and not any(p.get(k) for k in ("image", "link", "miniprogram", "file", "video")):
        raise ValueError("text.content 和附件（image / link / miniprogram / file / video）至少要有一个")


def _d_group_welcome(p, ctx):
    text = (p.get("text") or {}).get("content") or ""
    lines = ["欢迎语：" + (_short(text) if text else "（只有附件）")]
    for k, label in (("image", "图片"), ("link", "链接"), ("miniprogram", "小程序"),
                     ("file", "文件"), ("video", "视频")):
        if p.get(k):
            lines.append("带" + label)
    if p.get("template_id"):
        lines.append(f"template_id：{p['template_id']}")
    return lines


def _a_group_welcome(p):
    return {k: p[k] for k in ("template_id", "text", "image", "link", "miniprogram",
                              "file", "video", "agentid", "notify") if k in p}


def _v_group_welcome_edit(p):
    _need(p, "template_id")


def _v_group_welcome_del(p):
    _need(p, "template_id")


# ---------------------------------------------------------------- 登记表

def _spec(title, api, validate, describe, api_payload=None, warn=""):
    return {"title": title, "api": api, "validate": validate, "describe": describe,
            "api_payload": api_payload or (lambda p: p), "warn": warn}


KINDS = {
    "tag_create": _spec(
        "新建企业标签", "externalcontact/add_corp_tag", _v_tag_create, _d_tag_create, _a_tag_create,
        "新建的标签组全公司可见，会出现在所有员工的客户端里。"),
    "tag_edit": _spec(
        "改企业标签名", "externalcontact/edit_corp_tag", _v_tag_edit, _d_tag_edit, _a_tag_edit,
        "只能改本应用建的标签/标签组；改后的名字不能和同组里已有的重名。"),
    "tag_delete": _spec(
        "删除企业标签", "externalcontact/del_corp_tag", _v_tag_delete, _d_tag_delete, None,
        "删标签会把已打在客户身上的这个标签一并移除；标签组下所有标签都删掉时，标签组自动消失。"),
    "mark_tag": _spec(
        "给客户打标签 / 移除标签", "externalcontact/mark_tag", _v_mark_tag, _d_mark_tag, None,
        "只能操作企业标签（tag_id）；员工自建的个人标签接口改不了。一个客户最多 3000 个标签。"),
    "remark": _spec(
        "改客户备注", "externalcontact/remark", _v_remark, _d_remark, None,
        "备注最多 20 字、描述最多 150 字、备注公司名最多 20 字；备注公司名只对微信用户有效，且回读不到。"),
    "transfer_customer": _spec(
        "在职继承：把客户转给另一位员工", "externalcontact/transfer_customer",
        _v_transfer_customer, _d_transfer_customer, _a_transfer_customer,
        "转接后客户会从原员工名下消失。接替人必须已激活企业微信并实名；90 天内每位客户最多转 2 次。"),
    "transfer_group_chat": _spec(
        "在职继承：把客户群转给另一位员工", "externalcontact/groupchat/onjob_transfer",
        _v_transfer_group_chat, _d_transfer_group_chat, _a_transfer_group_chat,
        "原群主必须是在职员工；新群主需具备客户联系权限。"),
    "send_group_msg": _spec(
        "建客户群发任务", "externalcontact/add_msg_template", _v_send_group_msg, _d_send_group_msg,
        _a_send_group_msg,
        "只建任务，员工要在企业微信客户端里点确认才会真正发给客户；每位客户每月上限 = 当月天数；"
        "文案不能带昵称变量。"),
    "cancel_groupmsg": _spec(
        "停止群发", "externalcontact/cancel_groupmsg_send", _v_cancel_groupmsg, _d_cancel_groupmsg,
        None,
        "只能停止还在发送中的群发；已经发给客户的消息撤不回。"),
    "add_moment_task": _spec(
        "建朋友圈群发任务", "externalcontact/add_moment_task", _v_add_moment_task,
        _d_add_moment_task, _a_add_moment_task,
        "异步创建：提交后拿到 jobid，要用 jobid 查结果才有朋友圈 ID；成员要在企业微信客户端里点发表才算发出。"),
    "add_contact_way": _spec(
        "新建渠道活码", "externalcontact/add_contact_way", _v_add_contact_way, _d_add_contact_way,
        _a_add_contact_way,
        "每个企业最多 50 万个「联系我」；接口返回的 config_id 要留好，丢了就不能改或删。"),
    "update_contact_way": _spec(
        "改渠道活码", "externalcontact/update_contact_way", _v_update_contact_way,
        _d_update_contact_way, None,
        "只能改通过接口建的活码；后台手建的活码读不到也改不了。"),
    "del_contact_way": _spec(
        "删渠道活码", "externalcontact/del_contact_way", _v_del_contact_way, _d_del_contact_way,
        None,
        "删掉后这个二维码就失效了，已经加了客户的记录不受影响。"),
    "group_welcome_add": _spec(
        "新建群欢迎语", "externalcontact/group_welcome_template/add", _v_group_welcome,
        _d_group_welcome, _a_group_welcome,
        "素材库最多 100 条；建好后还要在客户群「加入群聊」配置里选用才会生效。"),
    "group_welcome_edit": _spec(
        "改群欢迎语", "externalcontact/group_welcome_template/edit", _v_group_welcome_edit,
        _d_group_welcome, _a_group_welcome,
        "只能改本应用建的素材。"),
    "group_welcome_del": _spec(
        "删群欢迎语", "externalcontact/group_welcome_template/del", _v_group_welcome_del,
        _d_group_welcome, None,
        "删掉后，正在使用这条欢迎语的群聊配置会失效。"),
}


# ---------------------------------------------------------------- 执行结果

def judge(kind, payload, data):
    """把接口返回翻成 (是否算成功, 给用户看的结果行)。"""
    if kind == "transfer_customer":
        cust = data.get("customer") or []
        ok = [c for c in cust if not c.get("errcode")]
        bad = [c for c in cust if c.get("errcode")]
        lines = [f"转接成功 {len(ok)} 位" + (f"，失败 {len(bad)} 位" if bad else "")]
        lines += [f"{c.get('external_userid')} 失败：错误码 {c.get('errcode')}" for c in bad[:20]]
        return bool(ok) or not bad, lines
    if kind == "send_group_msg":
        return True, [f"群发任务已创建，msgid：{data.get('msgid', '')}"]
    if kind == "add_moment_task":
        return True, [f"朋友圈任务已提交，jobid：{data.get('jobid', '')}（用 jobid 查结果）"]
    if kind == "add_contact_way":
        lines = [f"活码已创建，config_id：{data.get('config_id', '')}"]
        if data.get("qr_code"):
            lines.append(f"二维码链接：{data['qr_code']}")
        return True, lines
    if kind == "group_welcome_add":
        return True, [f"群欢迎语已创建，template_id：{data.get('template_id', '')}"]
    if kind == "tag_create":
        tg = data.get("tag_group") or []
        groups = tg if isinstance(tg, list) else [tg]   # 官方返回的是单个对象，不是数组
        made = [t.get("name", "") for g in groups if isinstance(g, dict)
                for t in g.get("tag") or []]
        return True, ["已新建标签：" + "、".join(made) if made else "已新建"]
    return True, ["已执行完成"]
