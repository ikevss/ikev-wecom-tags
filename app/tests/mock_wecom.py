#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
假的「企业微信接口」，只给验收测试用。

不联网、不碰真实数据。按官方接口的返回格式，模拟一台有 3 个员工、60 个客户的企业，
支持：取 token、列员工、分页列客户、读客户详情、读/建企业标签、打标签、改备注。
可以指定某一步先返回一次限流错误，用来验证重试。
"""

import json
import random
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

ACCESS_TOKEN = "mock-access-token"
CORP_ID = "wwtest0000000001"
SECRET = "test-secret-not-real"
PAGE = 25  # 每页故意小一点，让分页逻辑真的跑到
EMPTY_MEMBERS = ["kong"]  # 在使用范围里、但名下没有客户的员工


def seed(n=60):
    """生成原始形态的客户数据（接口返回的就是这种结构）。"""
    rnd = random.Random(7)
    members = ["zhangsan", "lisi", "wangwu"]
    ways = [1, 2, 3, 4, 24, 202, 0]  # 最后一种是「未知来源」，规则会跳过
    out = []
    for i in range(n):
        uid = members[0] if i < 36 else (members[1] if i < 52 else members[2])
        out.append({
            "userid": uid,
            "external_userid": f"wo_test_{i:04d}",
            "name": "=1+1 测试客户07" if i == 7 else f"测试客户{i:02d}",  # 昵称是对方能改的，测一下公式注入
            "add_way": ways[i % len(ways)],
            "createtime": 1700000000 + i * 86400,
            "corp_name": f"测试公司{i % 5}" if i % 10 == 0 else "",
            "tags": ["A股"] if i % 6 == 0 else [],
            "personal_tags": ["不群发"] if i and i % 13 == 0 else [],
            "remark": "",
        })
    return out


class Store:
    def __init__(self, raw):
        self.lock = threading.RLock()
        self.raw = raw
        self.contacts = {}
        self.follows = {}
        for c in raw:
            eid = c["external_userid"]
            self.contacts[eid] = {
                "external_userid": eid, "name": c["name"], "type": 1,
                "corp_name": c["corp_name"], "corp_full_name": "", "position": "",
                "gender": 0, "unionid": "", "external_profile": {},
            }
            self.follows[eid] = {c["userid"]: {
                "userid": c["userid"], "remark": c["remark"], "description": "",
                "createtime": c["createtime"], "add_way": c["add_way"], "state": "",
                "oper_userid": c["userid"], "remark_mobiles": ["13800000000"],
                "tags": [{"tag_id": "et_a", "tag_name": "A股", "type": 1, "group_name": "客户"}
                         if t == "A股" else
                         {"tag_id": f"pt_{t}", "tag_name": t, "type": 2, "group_name": "个人"}
                         for t in c["tags"] + c["personal_tags"]],
            }}
        self.groups = [{"group_id": "et_group_1", "group_name": "客户",
                        "tag": [{"id": "et_a", "name": "A股"}]}]
        self.fail_once = {}   # 接口名 → 还要失败几次
        # 接口名 → {"code": 错误码, "after": 先成功几次再一直失败}
        self.fail_always = {}
        self.calls = {}       # 接口名 → 被调用次数
        # 通讯录里的员工姓名（给人看的）；userid 是机器字段
        self.member_names = {"zhangsan": "张三", "lisi": "李四", "wangwu": "王五", "kong": "孔空"}
        # 只读查询用到的假数据。数字刻意和真实企业不同，避免测试结果被当成真实数字。
        self.departments = [
            {"id": 1, "name": "公司", "parentid": 0},
            {"id": 2, "name": "销售部", "parentid": 1},
        ]
        self.users = [
            {"userid": "zhangsan", "name": "张三", "department": [2], "position": "", "telephone": "021-5555-0001"},
            {"userid": "lisi", "name": "李四", "department": [2], "position": "经理", "telephone": "021-5555-0002"},
            {"userid": "wangwu", "name": "王五", "department": [2], "position": "", "telephone": "021-5555-0003"},
            {"userid": "kong", "name": "孔空", "department": [1], "position": "", "telephone": "021-5555-0004"},
        ]
        self.chat_groups = [
            {"chat_id": "wr_group_1", "name": "测试群A", "owner": "zhangsan", "create_time": 1700100000,
             "member_list": [
                 {"userid": "zhangsan", "type": 1, "join_time": 1700100000, "join_scene": 1},
                 {"userid": "wo_test_0000", "type": 2, "join_time": 1700100000, "join_scene": 1},
                 {"userid": "wo_test_0001", "type": 2, "join_time": 1700100000, "join_scene": 1},
                 {"userid": "wo_test_0002", "type": 2, "join_time": 1700100000, "join_scene": 1},
             ]},
            {"chat_id": "wr_group_2", "name": "测试群B", "owner": "lisi", "create_time": 1700100100,
             "member_list": [
                 {"userid": "lisi", "type": 1, "join_time": 1700100100, "join_scene": 1},
                 {"userid": "wo_test_0000", "type": 2, "join_time": 1700100100, "join_scene": 1},
                 {"userid": "wo_test_0003", "type": 2, "join_time": 1700100100, "join_scene": 1},
             ]},
            {"chat_id": "wr_group_3", "name": "测试群C", "owner": "wangwu", "create_time": 1700100200,
             "member_list": [
                 {"userid": "wangwu", "type": 1, "join_time": 1700100200, "join_scene": 1},
                 {"userid": "wo_test_0004", "type": 2, "join_time": 1700100200, "join_scene": 1},
             ]},
        ]
        self.unassigned = [
            {"handover_userid": "lisi", "external_userid": "wo_test_0010", "dimission_time": 1700200000},
            {"handover_userid": "lisi", "external_userid": "wo_test_0011", "dimission_time": 1700200001},
            {"handover_userid": "wangwu", "external_userid": "wo_test_0012", "dimission_time": 1700200002},
        ]
        self.transfers = {"wo_test_0001": [
            {"handover_userid": "lisi", "takeover_userid": "wangwu",
             "transfer_time": 1700300000, "transfer_status": 2, "last_transfer_time": 1700300000}]}
        self.group_msgs = [{"msgid": "msg_001", "creator": "zhangsan", "create_time": 1700400000,
                            "create_type": 0, "chat_type": 0}]
        self.group_tasks = {"msg_001": [
            {"userid": "zhangsan", "status": 2, "send_time": 1700400100},
            {"userid": "lisi", "status": 0, "send_time": 0}]}
        self.group_sends = {
            ("msg_001", "zhangsan"): [{"external_userid": "wo_test_0000", "userid": "zhangsan",
                                       "status": 1, "send_time": 1700400100}],
            ("msg_001", "lisi"): [],
        }
        self.moments = [
            {"moment_id": "mo_1", "creator": "zhangsan", "create_time": 1700500000},
            {"moment_id": "mo_2", "creator": "lisi", "create_time": 1700500100},
        ]
        self.strategies = [{"strategy_id": "st_1", "strategy_name": "测试策略",
                            "create_time": 1700600000, "admin_list": []}]
        self.contact_ways = [{"config_id": "cw_1", "remark": "测试活码", "type": 1,
                              "scene": "1", "state": "渠道A", "skip_verify": False}]
        # 写能力（确认单）用到的假数据
        self.cancelled = []          # 被停止的群发 msgid
        self.moment_jobs = {}        # jobid → 朋友圈任务
        self.welcome_templates = []  # 群欢迎语素材
        self.behavior = {
            "zhangsan": [
                {"stat_time": 1700000000, "chat_cnt": 8, "message_cnt": 19, "reply_percentage": 100.0,
                 "avg_reply_time": 30, "negative_feedback_cnt": 0, "new_apply_cnt": 3, "new_contact_cnt": 2},
                {"stat_time": 1700086400, "chat_cnt": 2, "message_cnt": 5, "reply_percentage": 80.0,
                 "avg_reply_time": 45, "negative_feedback_cnt": 0, "new_apply_cnt": 1, "new_contact_cnt": 1},
            ],
            "lisi": [
                {"stat_time": 1700000000, "chat_cnt": 4, "message_cnt": 9, "reply_percentage": 50.0,
                 "avg_reply_time": 60, "negative_feedback_cnt": 0, "new_apply_cnt": 0, "new_contact_cnt": 0},
            ],
        }

    def tag_name(self, tid):
        for g in self.groups:
            for t in g["tag"]:
                if t["id"] == tid:
                    return t["name"], g["group_name"]
        return None, None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.route({})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.route(json.loads(self.rfile.read(n) or b"{}"))

    def route(self, body):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        name = u.path.rsplit("/", 1)[-1]
        st = self.server.store
        with st.lock:
            st.calls[name] = st.calls.get(name, 0) + 1
            if st.fail_once.get(name):
                st.fail_once[name] -= 1
                return self._json({"errcode": 45033, "errmsg": "api freq out of limit"})
            fa = st.fail_always.get(name)
            if fa and st.calls[name] > fa.get("after", 0):
                return self._json({"errcode": fa["code"], "errmsg": "mock failure"})

            if name == "gettoken":
                if q.get("corpid") == CORP_ID and q.get("corpsecret") == SECRET:
                    return self._json({"errcode": 0, "access_token": ACCESS_TOKEN, "expires_in": 7200})
                if q.get("corpid") != CORP_ID:
                    return self._json({"errcode": 40013, "errmsg": "invalid corpid, from ip: 203.0.113.7"})
                return self._json({"errcode": 40001, "errmsg": "invalid credential, from ip: 203.0.113.7"})
            if q.get("access_token") != ACCESS_TOKEN:
                return self._json({"errcode": 40014, "errmsg": "invalid access_token"})

            if name == "get_follow_user_list":
                users = sorted({c["userid"] for c in st.raw} | set(EMPTY_MEMBERS))
                # 和官方一致：follow_user 是 userid 字符串数组
                return self._json({"errcode": 0, "follow_user": users})

            if u.path.endswith("/department/list"):
                return self._json({"errcode": 0, "department": st.departments})

            if u.path.endswith("/user/list"):
                return self._json({"errcode": 0, "userlist": [
                    {"userid": x["userid"], "name": x["name"], "department": x["department"],
                     "position": x["position"], "telephone": x["telephone"]} for x in st.users]})

            if u.path.endswith("/user/get"):
                uid = q.get("userid") or body.get("userid")
                u1 = next((x for x in st.users if x["userid"] == uid), None)
                if not u1:
                    return self._json({"errcode": 60111, "errmsg": "userid not found"})
                return self._json({"errcode": 0, **u1})

            if u.path.endswith("/externalcontact/list"):
                uid = q.get("userid")
                if uid in EMPTY_MEMBERS:
                    return self._json({"errcode": 84061, "errmsg": "no external contact"})
                ids = [c["external_userid"] for c in st.raw if c["userid"] == uid]
                start = int(q.get("cursor") or 0)
                page = ids[start:start + PAGE]
                nxt = str(start + PAGE) if start + PAGE < len(ids) else ""
                return self._json({"errcode": 0, "external_userid": page, "next_cursor": nxt})

            if u.path.endswith("/externalcontact/get"):
                eid = q.get("external_userid")
                if eid not in st.contacts:
                    return self._json({"errcode": 84061, "errmsg": "not exist"})
                # 真实企微读不到备注公司名（实测 follow_user 里没有这个字段），假接口同样隐藏，
                # 才能测出「撤销把读不到的字段当成空、清掉原值」这类问题
                hide = {"remark_company", "remark_corp_name"}
                return self._json({"errcode": 0, "external_contact": st.contacts[eid],
                                   "follow_user": [{k: v for k, v in fu.items() if k not in hide}
                                                   for fu in st.follows[eid].values()]})

            if name == "get_corp_tag_list":
                return self._json({"errcode": 0, "tag_group": st.groups})

            if u.path.endswith("/externalcontact/groupchat/list"):
                if not body.get("limit"):
                    return self._json({"errcode": 40058, "errmsg": "missing field `limit`"})
                lim = min(int(body.get("limit") or 100), 100)
                start = int(body.get("cursor") or 0)
                page = st.chat_groups[start:start + lim]
                nxt = str(start + lim) if start + lim < len(st.chat_groups) else ""
                return self._json({"errcode": 0, "group_chat_list": [
                    {"chat_id": g["chat_id"], "status": 0} for g in page], "next_cursor": nxt})

            if u.path.endswith("/externalcontact/groupchat/get"):
                if not body.get("chat_id"):
                    return self._json({"errcode": 40058, "errmsg": "missing chat_id"})
                g = next((x for x in st.chat_groups if x["chat_id"] == body["chat_id"]), None)
                if not g:
                    return self._json({"errcode": 40050, "errmsg": "chat not exist"})
                members = []
                for m in g["member_list"]:
                    mm = dict(m)
                    if body.get("need_name") and m["type"] == 2:
                        c = st.contacts.get(m["userid"])
                        mm["name"] = c["name"] if c else ""
                    members.append(mm)
                return self._json({"errcode": 0, "chat_info": {
                    "chat_id": g["chat_id"], "name": g["name"], "owner": g["owner"],
                    "create_time": g["create_time"], "member_list": members,
                    "admin_list": [], "member_version": "1"}})

            if u.path.endswith("/externalcontact/get_unassigned_list"):
                pid = int(body.get("page_id") or 0)
                psz = min(int(body.get("page_size") or 100), 100)
                page = st.unassigned[pid * psz:(pid + 1) * psz]
                return self._json({"errcode": 0, "info": page,
                                   "is_last": (pid + 1) * psz >= len(st.unassigned)})

            if u.path.endswith("/externalcontact/get_transfer_result"):
                eid = body.get("external_userid")
                if not eid:
                    return self._json({"errcode": 40058, "errmsg": "missing field `external_userid`"})
                return self._json({"errcode": 0, "customer": st.transfers.get(eid, [])})

            if u.path.endswith("/externalcontact/get_groupmsg_list_v2"):
                if body.get("chat_type") not in ("single", "group"):
                    return self._json({"errcode": 86214, "errmsg": "invalid chat type"})
                return self._json({"errcode": 0, "group_msg_list": st.group_msgs, "next_cursor": ""})

            if u.path.endswith("/externalcontact/get_groupmsg_task"):
                mid = body.get("msgid")
                if not mid:
                    return self._json({"errcode": 41046, "errmsg": "missing group msg id"})
                tasks = st.group_tasks.get(mid)
                if tasks is None:
                    return self._json({"errcode": 41047, "errmsg": "invalid group msg id"})
                return self._json({"errcode": 0, "task_list": tasks, "next_cursor": ""})

            if u.path.endswith("/externalcontact/get_groupmsg_send_result"):
                if "msgid" not in body:
                    return self._json({"errcode": 41046, "errmsg": "missing group msg id"})
                if "userid" not in body:
                    return self._json({"errcode": 40003, "errmsg": "invalid userid"})
                key = (body["msgid"], body["userid"])
                sends = st.group_sends.get(key)
                if sends is None:
                    return self._json({"errcode": 41047, "errmsg": "invalid group msg id"})
                return self._json({"errcode": 0, "send_list": sends, "next_cursor": ""})

            if u.path.endswith("/externalcontact/get_moment_list"):
                if not body.get("start_time") or not body.get("end_time"):
                    return self._json({"errcode": 600018, "errmsg": "invalid start endtime"})
                return self._json({"errcode": 0, "moment_list": st.moments, "next_cursor": ""})

            if u.path.endswith("/externalcontact/moment_strategy/list"):
                return self._json({"errcode": 0, "strategy": st.strategies})

            if u.path.endswith("/externalcontact/list_contact_way"):
                return self._json({"errcode": 0, "contact_way": st.contact_ways})

            if u.path.endswith("/externalcontact/get_user_behavior_data"):
                if not body.get("userid") or not body.get("start_time") or not body.get("end_time"):
                    return self._json({"errcode": 40058, "errmsg": "missing field"})
                if int(body["end_time"]) - int(body["start_time"]) >= 30 * 86400:
                    return self._json({"errcode": 600018, "errmsg": "invalid start endtime"})
                return self._json({"errcode": 0, "behavior_data": st.behavior.get(body["userid"], [])})

            if u.path.endswith("/agent/get"):
                if q.get("agentid") != "1000023":
                    return self._json({"errcode": 40056, "errmsg": "invalid agentid"})
                return self._json({"errcode": 0, "name": "测试应用", "agentid": 1000023})

            if u.path.endswith("/group_welcome_template/add"):
                if not (body.get("text") or {}).get("content") and not any(
                        body.get(k) for k in ("image", "link", "miniprogram", "file", "video")):
                    return self._json({"errcode": 40058, "errmsg": "missing text or attachment"})
                tid = f"gw_{len(st.welcome_templates) + 1}"
                tpl = {"template_id": tid, "text": body.get("text") or {},
                       **{k: body[k] for k in ("image", "link", "miniprogram", "file", "video")
                          if k in body}}
                st.welcome_templates.append(tpl)
                return self._json({"errcode": 0, "template_id": tid})

            if u.path.endswith("/group_welcome_template/edit"):
                tpl = next((x for x in st.welcome_templates
                            if x["template_id"] == body.get("template_id")), None)
                if not tpl:
                    return self._json({"errcode": 40037, "errmsg": "invalid template_id"})
                if "text" in body:
                    tpl["text"] = body["text"]
                return self._json({"errcode": 0})

            if u.path.endswith("/group_welcome_template/del"):
                if not any(x["template_id"] == body.get("template_id") for x in st.welcome_templates):
                    return self._json({"errcode": 40037, "errmsg": "invalid template_id"})
                st.welcome_templates = [x for x in st.welcome_templates
                                        if x["template_id"] != body.get("template_id")]
                return self._json({"errcode": 0})

            if u.path.endswith("/groupchat/onjob_transfer"):
                ho, tk = body.get("handover_userid"), body.get("takeover_userid")
                ids = body.get("chat_id_list") or []
                if not ho or not tk or not ids:
                    return self._json({"errcode": 40058, "errmsg": "missing field"})
                for g in st.chat_groups:
                    if g["chat_id"] in ids:
                        if g["owner"] != ho:
                            return self._json({"errcode": 40058, "errmsg": "not owner"})
                        g["owner"] = tk
                return self._json({"errcode": 0, "errmsg": "ok"})

            if name == "edit_corp_tag":
                tid = body.get("id")
                for g in st.groups:
                    if g["group_id"] == tid:
                        if body.get("name"):
                            g["group_name"] = body["name"]
                        return self._json({"errcode": 0})
                    for t in g["tag"]:
                        if t["id"] == tid:
                            if body.get("name"):
                                t["name"] = body["name"]
                            return self._json({"errcode": 0})
                return self._json({"errcode": 40058, "errmsg": "invalid tagid"})

            if name == "del_corp_tag":
                tids = set(body.get("tag_id") or [])
                gids = set(body.get("group_id") or [])
                if not tids and not gids:
                    return self._json({"errcode": 40058, "errmsg": "missing tag_id or group_id"})
                st.groups = [g for g in st.groups if g["group_id"] not in gids]
                for g in st.groups:
                    g["tag"] = [t for t in g["tag"] if t["id"] not in tids]
                st.groups = [g for g in st.groups if g["tag"]]
                return self._json({"errcode": 0})

            if name == "transfer_customer":
                ho, tk = body.get("handover_userid"), body.get("takeover_userid")
                if not ho or not tk:
                    return self._json({"errcode": 40058, "errmsg": "missing handover_userid or takeover_userid"})
                if ho == tk:
                    return self._json({"errcode": 40058, "errmsg": "handover equals takeover"})
                cust = []
                for eid in body.get("external_userid") or []:
                    if eid in st.follows and ho in st.follows[eid]:
                        st.follows[eid][tk] = st.follows[eid].pop(ho)
                        st.transfers.setdefault(eid, []).append(
                            {"handover_userid": ho, "takeover_userid": tk,
                             "transfer_time": int(time.time()), "transfer_status": 1})
                        cust.append({"external_userid": eid, "errcode": 0})
                    else:
                        cust.append({"external_userid": eid, "errcode": 84061})
                return self._json({"errcode": 0, "customer": cust})

            if name == "add_msg_template":
                ext = body.get("external_userid") or []
                if not ext and not body.get("tag_filter"):
                    return self._json({"errcode": 40058, "errmsg": "missing external_userid or tag_filter"})
                mid = f"msg_{len(st.group_msgs) + 1:03d}"
                sender = body.get("sender") or "zhangsan"
                st.group_msgs.append({"msgid": mid, "creator": sender, "create_time": int(time.time()),
                                      "create_type": 0, "chat_type": 0,
                                      "content": (body.get("text") or {}).get("content", "")})
                st.group_tasks[mid] = [{"userid": sender, "status": 0, "send_time": 0}]
                st.group_sends[(mid, sender)] = []
                return self._json({"errcode": 0, "msgid": mid, "fail_list": []})

            if name == "cancel_groupmsg_send":
                mid = body.get("msgid")
                if not mid:
                    return self._json({"errcode": 40058, "errmsg": "missing msgid"})
                if mid not in {m["msgid"] for m in st.group_msgs}:
                    return self._json({"errcode": 41047, "errmsg": "invalid msgid"})
                if mid not in st.cancelled:
                    st.cancelled.append(mid)
                return self._json({"errcode": 0})

            if name == "add_moment_task":
                if not (body.get("text") or {}).get("content") and not body.get("attachments"):
                    return self._json({"errcode": 40058, "errmsg": "missing text or attachments"})
                jid = f"job_{len(st.moment_jobs) + 1}"
                mid = "mo_new" if not st.moment_jobs else f"mo_{len(st.moments) + 1}"
                st.moment_jobs[jid] = {"status": 1, "type": "add_moment_task", "moment_id": mid,
                                       "text": (body.get("text") or {}).get("content", "")}
                st.moments.append({"moment_id": mid, "creator": "zhangsan", "create_time": int(time.time())})
                return self._json({"errcode": 0, "jobid": jid})

            if name == "get_moment_task_result":
                jid = q.get("jobid") or body.get("jobid")
                if not jid:
                    return self._json({"errcode": 41026, "errmsg": "jobid missing"})
                job = st.moment_jobs.get(jid)
                if not job:
                    return self._json({"errcode": 41026, "errmsg": "invalid jobid"})
                return self._json({"errcode": 0, "status": job["status"], "type": job["type"],
                                   "result": {"moment_id": job["moment_id"]},
                                   "invalid_sender_list": {"user_list": [], "department_list": []}})

            if name == "add_contact_way":
                if body.get("type") not in (1, 2) or body.get("scene") not in (1, 2):
                    return self._json({"errcode": 40058, "errmsg": "invalid type or scene"})
                if not (body.get("user") or body.get("party")):
                    return self._json({"errcode": 40058, "errmsg": "missing user"})
                cid = f"cw_{len(st.contact_ways) + 1}"
                st.contact_ways.append({"config_id": cid, "remark": body.get("remark", ""),
                                        "type": body.get("type"), "scene": body.get("scene"),
                                        "state": body.get("state", ""),
                                        "skip_verify": body.get("skip_verify", True),
                                        "user": body.get("user") or []})
                return self._json({"errcode": 0, "config_id": cid,
                                   "qr_code": "https://example.invalid/qr/" + cid})

            if name == "update_contact_way":
                cid = body.get("config_id")
                cw = next((x for x in st.contact_ways if x["config_id"] == cid), None)
                if not cw:
                    return self._json({"errcode": 40058, "errmsg": "invalid config_id"})
                for k in ("remark", "state", "skip_verify", "user", "type", "scene"):
                    if k in body:
                        cw[k] = body[k]
                return self._json({"errcode": 0})

            if name == "del_contact_way":
                cid = body.get("config_id")
                if not any(x["config_id"] == cid for x in st.contact_ways):
                    return self._json({"errcode": 40058, "errmsg": "invalid config_id"})
                st.contact_ways = [x for x in st.contact_ways if x["config_id"] != cid]
                return self._json({"errcode": 0})

            if name == "add_corp_tag":
                gid, gname = body.get("group_id"), body.get("group_name")
                g = next((x for x in st.groups if x["group_id"] == gid or x["group_name"] == gname), None)
                if not g:
                    g = {"group_id": f"et_group_{len(st.groups) + 1}", "group_name": gname, "tag": []}
                    st.groups.append(g)
                have = {t["name"] for t in g["tag"]}
                for t in body.get("tag", []):
                    if t["name"] not in have:
                        g["tag"].append({"id": f"et_{len(g['tag'])}_{g['group_id']}", "name": t["name"]})
                return self._json({"errcode": 0, "tag_group": g})

            if name == "mark_tag":
                fu = st.follows.get(body.get("external_userid"), {}).get(body.get("userid"))
                if not fu:
                    return self._json({"errcode": 84061, "errmsg": "not exist"})
                for tid in body.get("remove_tag", []):
                    fu["tags"] = [t for t in fu["tags"] if t["tag_id"] != tid]
                have = {t["tag_id"] for t in fu["tags"]}
                for tid in body.get("add_tag", []):
                    tn, gn = st.tag_name(tid)
                    if not tn:
                        return self._json({"errcode": 40058, "errmsg": "invalid tagid"})
                    if tid not in have:
                        fu["tags"].append({"tag_id": tid, "tag_name": tn, "type": 1, "group_name": gn})
                return self._json({"errcode": 0})

            if name == "remark":
                fu = st.follows.get(body.get("external_userid"), {}).get(body.get("userid"))
                if not fu:
                    return self._json({"errcode": 84061, "errmsg": "not exist"})
                if len(body.get("remark", "")) > 20 or len(body.get("description", "")) > 150:
                    return self._json({"errcode": 40058, "errmsg": "invalid remark length"})
                for k in ("remark", "description", "remark_company"):
                    if k in body:   # 传空串就是清空
                        fu[k] = body[k]
                return self._json({"errcode": 0})

        return self._json({"errcode": 404, "errmsg": f"unknown api {name}"})


def make_server(raw=None, port=0):
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    srv.store = Store(raw if raw is not None else seed())
    return srv


if __name__ == "__main__":
    s = make_server(port=8799)
    print(f"假的企微接口已启动：http://127.0.0.1:{s.server_address[1]}")
    s.serve_forever()
