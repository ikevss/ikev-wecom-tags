#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ikev企微客户标签助手 · 本机控制台

用户不直接运行它。由 AI 在后台启动，自动打开浏览器：
    python 代码/wecom-crm/app/console.py start          # 启动并打开网页（已在跑就只打开）
    python 代码/wecom-crm/app/console.py open [视图]    # 打开指定页：connect / overview / plan / report
    python 代码/wecom-crm/app/console.py status         # 给 AI 读的进度摘要（JSON，不含 Secret）
    python 代码/wecom-crm/app/console.py use-plan 文件  # 告诉网页「方案」页读哪个计划文件（--clear 清空）
    python 代码/wecom-crm/app/console.py repack         # 改过 数据/规则/src/ 的规则后，重新加密
    python 代码/wecom-crm/app/console.py stop           # 关掉控制台（正在写入的一并停掉）

设计约束：
- 只监听 127.0.0.1；所有接口要带启动时生成的随机令牌，别的网页调不动。
- Secret 只在网页里输入，存本机 数据/config.json，任何接口都不回传明文。
- 备注手机号随客户资料一起导出（管理员核对、名单匹配要用），但不在网页、日志和对话里打印。
- 写操作（建标签、打标签、改备注、撤销）只能由用户在网页上点确认触发。
- 任何一步失败都整体停下，绝不用残缺数据覆盖旧文件。
"""

import csv
import hmac
import io
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
import webbrowser
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

APP = Path(__file__).resolve().parent          # 代码/wecom-crm/app
# 数据所在：环境变量 WECOM_HOME 有值就用它，否则用当前工作目录
HOME = Path(os.environ["WECOM_HOME"]).resolve() if os.environ.get("WECOM_HOME") else Path.cwd().resolve()
SCRIPTS = APP.parent / "scripts"               # 代码/wecom-crm/scripts
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))
import writes as WR  # noqa: E402  写操作确认单的规则表（app/writes.py）
WEB = APP / "web"
DATA = HOME / "数据"                           # 客户名单、方案、状态、凭证、日志都在这
RULES = DATA / "规则"                          # 用户的业务分类，属于用户数据，不随插件走
DATA.mkdir(exist_ok=True)
LOGS = DATA / "logs"
STATE_FILE = DATA / ".wecom_wizard_state.json"
CONFIG_FILE = DATA / "config.json"
RUNTIME_FILE = DATA / ".console.json"
RUNNING_FILE = LOGS / "运行中.json"
WRITES_FILE = DATA / ".wecom_writes.json"      # 写操作确认单（只有落盘，没点确认不碰企微）
WRITE_TTL = 30 * 60                            # 确认单 30 分钟内有效
BRAND_FILE = APP / "brand.json"
CSV_CONTACTS = DATA / "contacts.csv"
WECOM = SCRIPTS / "wecom_contacts.py"
API_BASE = os.environ.get("WECOM_API_BASE", "https://qyapi.weixin.qq.com/cgi-bin")
# 只用国内的 IP 查询服务。企微的服务器在国内，走国内线路；海外服务查到的是另一条线路的出口地址，
# 2026-12-15 在用户机器上实测：海外服务报 142.249.39.132，企微和国内服务看到的都是 202.105.108.203。
IP_SERVICES = ("https://myip.ipip.net/json", "https://ip.3322.net", "https://ddns.oray.com/checkip")

# 员工个人标签里带这些词的客户，方案里一律不动（接口改不了个人标签，但别给他们打营销标签）
SIGNAL = re.compile(r"删|离职|不群发|勿扰|黑名单|投诉|求职|拉黑")
# 导出给 Excel 看的列：内容是别人能改的，防止以 = + - @ 开头被 Excel 当公式执行
DISPLAY_FIELDS = ("name", "remark", "description", "corp_name", "corp_full_name", "position",
                  "external_profile", "tags", "personal_tags", "tag_groups")

# 员工姓名：通讯录接口落盘在 数据/member_names.json（userid → 姓名/部门/职位）。
# 网页和导出只给人看姓名；userid（拼音）是机器字段，一律靠后放。
MEMBER_NAMES_FILE = DATA / "member_names.json"
_NAME_CACHE = {"mtime": None, "map": {}}


def load_member_names(force=False):
    try:
        st = MEMBER_NAMES_FILE.stat()
    except OSError:
        return {}
    if not force and _NAME_CACHE["mtime"] == st.st_mtime_ns:
        return _NAME_CACHE["map"]
    try:
        m = json.loads(MEMBER_NAMES_FILE.read_text(encoding="utf-8"))
    except Exception:
        m = {}
    _NAME_CACHE["mtime"], _NAME_CACHE["map"] = st.st_mtime_ns, m
    return m


def member_name(uid):
    """给人看的员工姓名；通讯录里查不到就退回 userid。"""
    n = load_member_names().get(uid or "")
    return (n or {}).get("name") or uid or ""


def refresh_member_names():
    """从通讯录接口同步员工姓名并落盘。失败不影响主流程（显示退回 userid）。"""
    cfg = load_config()
    if not (cfg["corp_id"] and cfg["secret"]):
        return False
    try:
        tok = _get(f"{API_BASE}/gettoken?" + urllib.parse.urlencode(
            {"corpid": cfg["corp_id"], "corpsecret": cfg["secret"]}))
        access = tok["access_token"]
        d = _get(f"{API_BASE}/user/list?" + urllib.parse.urlencode(
            {"access_token": access, "department_id": 1, "fetch_child": 1}))
        if d.get("errcode"):
            return False
        m = {}
        for u in d.get("userlist", []):
            if u.get("userid"):
                m[u["userid"]] = {"name": u.get("name", ""),
                                  "dept": u.get("department") or [],
                                  "title": u.get("position", "")}
        if not m:
            return False
        MEMBER_NAMES_FILE.write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
        load_member_names(force=True)
        return True
    except Exception:
        return False

sys.path.insert(0, str(SCRIPTS))
os.chdir(HOME)

ERR_TEXT = {
    40001: "Secret 不对。去「客户联系 → 权限配置 → API」重新复制一遍。",
    40013: "企业ID 不对。去「我的企业 → 企业信息」最下方复制，ww 开头。",
    40003: "企业ID 不存在，检查是否复制完整。",
    40014: "登录凭证失效，重试一次即可。",
    41001: "Secret 没填或填错了。",
    42001: "登录凭证过期，重试一次即可。",
    45009: "调用太频繁，等一分钟再试。",
    45033: "调用太频繁，工具会自动放慢。",
    48002: "这个 Secret 没有客户联系的权限，确认复制的是「客户联系」里的 Secret。",
    60011: "应用没权限：自建应用没加进「可调用接口的应用」，或这个员工不在可见范围。",
    60020: "这台电脑的网络地址不在「可信 IP」里。",
    84061: "这个员工名下没有客户，正常。",
    40058: "标签名不对，或用了员工自己的个人标签。",
    40096: "客户ID 无效，可能客户已删除好友。",
    84067: "这个客户已经不是该员工的好友了。",
}


def err_text(code):
    try:
        return ERR_TEXT.get(int(code), f"企业微信返回错误 {code}")
    except (TypeError, ValueError):
        return str(code)


# ---------------------------------------------------------------- 状态

_lock = threading.RLock()
INTERRUPTED = {}   # 上一次执行没正常结束（控制台被关掉）


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(path, obj):
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def load_config():
    cfg = read_json(CONFIG_FILE, {})
    return {
        "corp_id": (os.environ.get("WECOM_CORP_ID") or cfg.get("corp_id") or "").strip(),
        "secret": (os.environ.get("WECOM_SECRET_EXTERNAL_CONTACT") or cfg.get("secret") or "").strip(),
    }


def save_config(corp_id, secret):
    write_json(CONFIG_FILE, {"corp_id": corp_id, "secret": secret})


def state():
    st = read_json(STATE_FILE, {"version": 1, "current": None, "accounts": {}})
    cid = load_config()["corp_id"] or "_unspecified"
    st["current"] = cid
    acc = st.setdefault("accounts", {}).setdefault(cid, {"steps": {}, "facts": {}})
    # 旧版本没有企业ID时记在 _unspecified 下。拿到真企业ID后并过来，只并一次。
    old = st["accounts"].get("_unspecified")
    if cid != "_unspecified" and old and not acc.get("migrated"):
        acc["steps"].update(old.get("steps", {}))
        for k, v in old.get("facts", {}).items():
            acc["facts"].setdefault(k, v)
        acc["migrated"] = True
    return st, acc


def update(fn):
    with _lock:
        st, acc = state()
        fn(acc)
        write_json(STATE_FILE, st)
        return acc


def mask(s):
    return (s[:4] + "…" + s[-3:]) if len(s) > 8 else ("已填写" if s else "")


def xl(v):
    """Excel 会把 = + - @ 开头的单元格当公式执行。客户昵称是对方能改的，导出时加个前缀挡一下。"""
    v = str(v or "")
    return "'" + v if v[:1] in ("=", "+", "-", "@", "\t", "\r") else v


# ---------------------------------------------------------------- 企业微信

def _get(url, payload=None, timeout=15):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"},
                                 method="POST" if body else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def public_ip():
    """这台电脑在公网上的地址。打开网页时自动查一次，只发一个请求，不带任何数据。
    三个国内服务并行问，谁先答用谁，全都不通就返回空。"""
    def one(u):
        try:
            req = urllib.request.Request(u, headers={"User-Agent": "curl/8"})
            txt = urllib.request.urlopen(req, timeout=5).read().decode("utf-8", "replace")
            m = re.search(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b", txt)
            return m.group(1) if m else ""
        except Exception:
            return ""

    with ThreadPoolExecutor(max_workers=len(IP_SERVICES)) as ex:
        for ip in ex.map(one, IP_SERVICES):
            if ip:
                return ip
    return ""


def wecom_seen_ip(corp_id, secret=""):
    """企业微信自己看到的这台电脑的地址。调一次 gettoken 探测，只读。
    不管凭证对不对，错误信息里都带 from ip；这是最准的，比任何 IP 查询服务都准。"""
    if not corp_id.startswith("ww"):
        return ""
    try:
        r = _get(f"{API_BASE}/gettoken?" + urllib.parse.urlencode(
            {"corpid": corp_id, "corpsecret": secret or "probe"}))
    except Exception:
        return ""
    m = re.search(r"from ip:\s*([0-9a-fA-F.:]+)", str(r.get("errmsg", "")))
    return m.group(1) if m else ""


def wc():
    """加载 wecom_contacts，并把凭证塞进环境变量（它只认环境变量）。"""
    cfg = load_config()
    os.environ["WECOM_CORP_ID"] = cfg["corp_id"]
    os.environ["WECOM_SECRET_EXTERNAL_CONTACT"] = cfg["secret"]
    import wecom_contacts

    def _die(msg, code=1):  # 原脚本出错会直接退出进程，这里改成抛异常，网页能看到原因
        raise RuntimeError(msg)

    def _strict_full(userid, external_userid):  # 读详情失败必须报错，不能悄悄返回空白
        d = wecom_contacts.api("externalcontact/get", query={"external_userid": external_userid})
        code = d.get("errcode", 0)
        if code:
            raise RuntimeError("读取客户资料失败：" + err_text(code))
        fu = next((f for f in d.get("follow_user", []) if f.get("userid") == userid), {})
        return {"external": d.get("external_contact", {}) or {}, "follow": fu}

    wecom_contacts.die = _die
    wecom_contacts.get_contact_full = _strict_full
    return wecom_contacts


def _list_all(w, uid):
    """严格列出某员工名下全部客户。接口报错就抛异常，不静默跳过——否则会用残缺数据覆盖旧文件。"""
    ids, cursor = [], ""
    while True:
        q = {"userid": uid}
        if cursor:
            q["cursor"] = cursor
        d = w.api("externalcontact/list", query=q)
        code = d.get("errcode", 0)
        if code == 84061:  # 该员工名下没有客户，正常
            return ids
        if code:
            raise RuntimeError(f"读取员工 {uid} 的客户失败：{err_text(code)}")
        ids += d.get("external_userid", [])
        cursor = d.get("next_cursor", "")
        if not cursor:
            return ids


def _read_follow(w, uid, ext):
    """回读某员工与客户的关系。限频由 w.api 自己退避重试；真读不到就带回错误码，不当成「没问题」。"""
    d = w.api("externalcontact/get", query={"external_userid": ext})
    code = d.get("errcode", 0)
    if code == 0:
        return next((f for f in d.get("follow_user", []) if f.get("userid") == uid), None)
    return {"_err": code}


def diagnose(corp_id, secret):
    """逐项检测，返回每项的通过情况和下一步该做什么。不靠用户自己勾选。"""
    checks = []

    def add(key, ok, title, detail="", fix=None, extra=None):
        checks.append({"key": key, "ok": ok, "title": title, "detail": detail,
                       "fix": fix, **(extra or {})})

    if not corp_id.startswith("ww"):
        add("creds", False, "企业ID 格式不对", "企业ID 以 ww 开头，一般 18 位。", "corp_id")
        return checks
    try:
        tok = _get(f"{API_BASE}/gettoken?" + urllib.parse.urlencode(
            {"corpid": corp_id, "corpsecret": secret}))
    except Exception as e:
        add("net", False, "连不上企业微信", f"网络问题：{e}", "network")
        return checks
    if tok.get("errcode"):
        code = tok["errcode"]
        add("creds", False, "企业ID 或 Secret 不对", err_text(code),
            "corp_id" if code in (40013, 40003) else "secret")
        return checks
    add("creds", True, "企业ID 和 Secret 正确")
    access = tok["access_token"]

    r = _get(f"{API_BASE}/externalcontact/get_follow_user_list?access_token={access}")
    code = r.get("errcode", 0)
    if code == 60020:
        m = re.search(r"from ip:\s*([0-9a-fA-F.:]+)", r.get("errmsg", ""))
        add("ip", False, "需要把这台电脑加进「可信 IP」", err_text(code), "ip",
            {"ip": m.group(1) if m else ""})
        return checks
    add("ip", True, "可信 IP 已配置")
    if code in (48002, 60011):
        add("app", False, "应用还没拿到客户联系权限", err_text(code), "app")
        return checks
    if code:
        add("app", False, "接口返回异常", err_text(code), None)
        return checks
    add("app", True, "应用已授权")

    members = r.get("follow_user", [])
    if not members:
        add("scope", False, "「客户联系使用范围」里还没有员工", "没有员工，就拉不到任何客户。", "scope")
        return checks

    counts = []
    for m in members:
        uid = m.get("userid") if isinstance(m, dict) else m
        if not uid:
            continue
        n, cursor = 0, ""
        while True:
            q = {"access_token": access, "userid": uid}
            if cursor:
                q["cursor"] = cursor
            d = _get(f"{API_BASE}/externalcontact/list?" + urllib.parse.urlencode(q))
            if d.get("errcode") == 84061:   # 该员工名下没有客户，正常
                break
            if d.get("errcode"):
                n = -1
                break
            n += len(d.get("external_userid", []))
            cursor = d.get("next_cursor", "")
            if not cursor:
                break
        counts.append({"userid": uid, "n": n})
    broken = [c["userid"] for c in counts if c["n"] < 0]
    counts = sorted((c for c in counts if c["n"] >= 0), key=lambda x: -x["n"])
    total = sum(c["n"] for c in counts)
    if broken:
        add("scope", False, f"有 {len(broken)} 位员工的客户读不出来",
            "通常是这些员工不在自建应用的「可见范围」里：" + "、".join(broken[:5]), "visible")
        return checks
    add("scope", True, f"找到 {len(members)} 位员工，共 {total:,} 位客户", "",
        None, {"members": counts, "total": total})
    if total <= 100:
        # 不阻断：小公司本来就可能只有几十位客户。只有员工读不出来（上面的 broken）才真的说明范围有问题。
        add("visible", None, "客户不到 100 位，数一下对不对",
            "两种可能：企业本来就这么多客户；或者企业还没认证（上限 100 位）、自建应用可见范围太窄。"
            "跟你在企业微信手机端看到的客户数比一下，差很多就先别往下跑。")
    else:
        add("visible", None, "数一下对不对",
            "跟你在企业微信手机端看到的客户数比一下。差很多，说明有员工不在使用范围。")
    return checks


def repack_rules(corp_id):
    """把本机规则明文按真实企业ID重新加密。"""
    src = RULES / "src"
    if not src.exists():
        return 0
    import rulepack
    n = 0
    for f in src.glob("*.json"):
        try:
            rulepack.save_pack(json.loads(f.read_text(encoding="utf-8-sig")),
                               str(RULES / (f.stem + ".pack")), corp_id)
            n += 1
        except Exception:
            pass
    return n


# ---------------------------------------------------------------- 数据视图

def read_rows(path):
    w = wc()
    return w.read_csv(path) if Path(path).exists() else []


def top(counter, k=6, rest_name="其他"):
    items = sorted(counter.items(), key=lambda x: -x[1])
    head = items[:k]
    rest = sum(v for _, v in items[k:])
    out = [{"name": n or "（空）", "n": v} for n, v in head]
    if rest:
        out.append({"name": rest_name, "n": rest})
    return out


def overview():
    rows = read_rows(CSV_CONTACTS)
    if not rows:
        return None
    w = wc()
    total = len(rows)
    members = Counter(r.get("userid", "") for r in rows)
    kinds = Counter(r.get("type", "") or "未知" for r in rows)
    sources = Counter(r.get("add_way", "") or "未知来源" for r in rows)
    etags, ptags = Counter(), Counter()
    tagged = remarked = with_corp = remark_is_name = 0
    for r in rows:
        et = w.split_list(r.get("tags"))
        pt = w.split_list(r.get("personal_tags"))
        etags.update(et)
        ptags.update(pt)
        tagged += bool(et)
        rk = (r.get("remark") or "").strip()
        remarked += bool(rk)
        remark_is_name += bool(rk) and rk == (r.get("name") or "").strip()
        with_corp += bool((r.get("corp_name") or r.get("corp_full_name") or "").strip())
    years = Counter((r.get("createtime") or "")[:4] or "未知" for r in rows)
    return {
        "total": total,
        "customers": len({r.get("external_userid") for r in rows if r.get("external_userid")}),
        "updated": time.strftime("%Y-%m-%d %H:%M", time.localtime(CSV_CONTACTS.stat().st_mtime)),
        "members": [{"name": member_name(n), "userid": n, "n": v}
                     for n, v in members.most_common()],
        "kinds": top(kinds, 3),
        "sources": top(sources, 6, "其他来源"),
        "years": sorted(({"name": k, "n": v} for k, v in years.items()), key=lambda x: x["name"]),
        "tagged": tagged, "untagged": total - tagged, "remarked": remarked,
        "remark_is_name": remark_is_name, "with_corp": with_corp,
        "etags": top(etags, 8, "其余标签"), "ptags": top(ptags, 8, "其余标签"),
    }


def overview_brief():
    o = overview() or {}
    return {k: o.get(k) for k in ("total", "customers", "tagged", "remarked")}


def plan_file():
    _, acc = state()
    p = acc.get("facts", {}).get("plan_file") or "plan.csv"
    return (DATA / p) if not Path(p).is_absolute() else Path(p)


def plan_sig():
    """方案文件的指纹。方案或勾选范围变了，就必须重新试跑。"""
    pf = plan_file()
    if not pf.exists():
        return None
    st = pf.stat()
    _, acc = state()
    return [pf.name, st.st_mtime_ns, st.st_size, acc.get("facts", {}).get("scope_members"),
            acc.get("facts", {}).get("skip_dnd", True)]


def excluded_ids():
    """员工个人标签里带「别打扰」信号的客户，方案里一律不动。返回 {客户ID: [命中的标签]}。"""
    out = {}
    for r in read_rows(CSV_CONTACTS):
        hits = [t.strip() for t in (r.get("personal_tags") or "").replace("，", ",").split(",")
                if SIGNAL.search(t)]
        if hits and r.get("external_userid"):
            out[r["external_userid"]] = hits
    return out


def _has_action(w, r):
    return bool(w.split_list(r.get("add_tags")) or w.split_list(r.get("remove_tags"))
                or (r.get("remark") or "").strip() or (r.get("description") or "").strip()
                or (r.get("remark_company") or "").strip())


def scoped_plan(with_excluded=False):
    rows = read_rows(plan_file())
    _, acc = state()
    scope = acc.get("facts", {}).get("scope_members")
    if scope is not None:   # None = 全部；[] = 一个都没选（那就真的一个都没有）
        rows = [r for r in rows if r.get("userid") in scope]
    w = wc()
    rows = [r for r in rows if _has_action(w, r)]
    if not with_excluded and skip_dnd():
        ex = excluded_ids()
        rows = [r for r in rows if r.get("external_userid") not in ex]
    return rows


def skip_dnd():
    """要不要跳过节带「别打扰」个人标签的客户。默认跳，网页上能关。"""
    _, acc = state()
    return acc.get("facts", {}).get("skip_dnd", True)


def plan_summary(check_tags=True):
    pf = plan_file()
    if not pf.exists():
        return None
    w = wc()
    all_rows = scoped_plan(with_excluded=True)
    ex = excluded_ids()
    excl = [r for r in all_rows if r.get("external_userid") in ex]
    rows = ([r for r in all_rows if r.get("external_userid") not in ex] if skip_dnd() else all_rows)
    tags, excl_tags = Counter(), Counter()
    remark_n = too_long = 0
    for r in rows:
        tags.update(w.split_list(r.get("add_tags")))
        tags.update(w.split_list(r.get("remove_tags")))
        if (r.get("remark") or "").strip():
            remark_n += 1
        if (len((r.get("remark") or "").strip()) > 20 or len((r.get("description") or "").strip()) > 150
                or len((r.get("remark_company") or "").strip()) > 20):
            too_long += 1
    for r in excl:
        excl_tags.update(ex.get(r.get("external_userid"), []))
    missing, tag_check = [], "ok"
    if check_tags and tags:
        try:
            have = w.get_tag_map()
            missing = [t for t in tags if t not in have]
        except BaseException:
            tag_check = "offline"  # 连不上，不能假装标签都在
    members = Counter(r.get("userid", "") for r in rows)
    return {
        "file": pf.name, "rows": len(rows), "remark_rows": remark_n, "too_long": too_long,
        "tags": [{"name": n, "n": v} for n, v in tags.most_common()],
        "members": [{"name": member_name(n), "userid": n, "n": v}
                     for n, v in members.most_common()],
        "missing_tags": missing, "tag_check": tag_check,
        "excluded": {"n": len(excl), "tags": [{"name": n, "n": v} for n, v in excl_tags.most_common()]},
        "skip_dnd": skip_dnd(),
        "scope": _scope(),   # None = 全部员工；[] = 一个都没选
        "full_gate": dict(zip(("ok", "why"), pilot_gate())),
    }


def _scope():
    _, acc = state()
    return acc.get("facts", {}).get("scope_members")


def pilot_gate():
    """全量前的闸门：试跑必须零失败、零异常，而且试跑的就是现在这份方案。"""
    _, acc = state()
    p = acc.get("facts", {}).get("run_pilot") or {}
    if not p.get("ok"):
        return False, "请先试跑 10 位"
    if p.get("fail") or (p.get("verify") or {}).get("bad"):
        return False, "试跑有失败或核对异常，先处理完再全量"
    if p.get("plan_sig") != plan_sig():
        return False, "方案在试跑之后改过了，需要重新试跑"
    return True, ""


# ---------------------------------------------------------------- 后台任务

JOB = {"kind": None, "status": "idle", "done": 0, "total": 0, "msg": "", "result": None,
       "live": []}

# 全量执行时，「刚改好的客户」实时流水。只留最近这些条：用户要的是「看得见在变好」，
# 不是完整日志——完整结果在成果页和 数据/logs/ 里。
LIVE_MAX = 60
# 手工在企微后台逐个客户打标签 + 改备注，边找边改，按每位 1.5 分钟算是保守估计。
MANUAL_SECONDS = 90


def push_live(item):
    with _lock:
        live = JOB.setdefault("live", [])
        live.append(item)
        if len(live) > LIVE_MAX:
            del live[:-LIVE_MAX]


def _job_snapshot(include_result=False):
    keys = (("kind", "status", "done", "total", "msg", "result")
            if include_result else ("kind", "status", "done", "total", "msg"))
    with _lock:
        out = {k: JOB.get(k) for k in keys}
        out["live"] = list(JOB.get("live") or ())
        return out


def job_start(kind, fn, *args):
    with _lock:
        if JOB["status"] == "running":
            return False
        JOB.update(kind=kind, status="running", done=0, total=0, msg="准备中…",
                   result=None, started=time.time(), live=[])
        LOGS.mkdir(exist_ok=True)
        write_json(RUNNING_FILE, {"kind": kind, "at": now(), "pid": os.getpid()})
    INTERRUPTED.clear()

    def run():
        try:
            JOB["result"] = fn(*args)
            JOB["status"] = "done"
        except BaseException as e:
            JOB["status"] = "failed"
            text = str(e)
            m = re.match(r"获取 access_token 失败：(\d{5})", text)
            JOB["msg"] = err_text(m.group(1)) if m else (text or "出错了")
            LOGS.mkdir(exist_ok=True)
            with (LOGS / "控制台错误.log").open("a", encoding="utf-8") as f:
                f.write("\n=== %s %s ===\n%s" % (now(), JOB["kind"], traceback.format_exc()))
        finally:
            RUNNING_FILE.unlink(missing_ok=True)
            JOB["ended"] = time.time()

    threading.Thread(target=run, daemon=True).start()
    return True


def task_pull():
    w = wc()
    w.fetch_token()
    refresh_member_names()   # 顺便把员工姓名同步下来，方案页和导出给人看的是姓名
    JOB["msg"] = "正在读取员工名单…"
    members = w.get_follow_users()
    pairs = []
    for m in members:
        uid = m.get("userid") if isinstance(m, dict) else m
        if not uid:
            continue
        JOB["msg"] = f"正在清点 {uid} 的客户…"
        pairs += [(uid, e) for e in _list_all(w, uid)]
    if not pairs:
        raise RuntimeError("没有读到任何客户。请确认「客户联系使用范围」里有员工，"
                           "且自建应用的可见范围覆盖了他们。")
    JOB["total"] = len(pairs)
    JOB["msg"] = "正在读取每位客户的资料…"

    def one(p):
        try:
            r = w.build_row(*p)
        except RuntimeError:
            time.sleep(2)
            r = w.build_row(*p)  # 再失败就抛出去：整个盘点停下，旧文件不动
        for k in DISPLAY_FIELDS:
            r[k] = xl(r.get(k, ""))
        # 备注手机号原样保留：管理员核对和名单匹配要用，不许在这里抹掉
        JOB["done"] += 1
        return r

    with ThreadPoolExecutor(max_workers=8) as ex:
        rows = list(ex.map(one, pairs))
    tmp = DATA / "contacts.csv.tmp"
    w.write_csv(tmp, rows, w.CONTACT_FIELDS)
    os.replace(tmp, CSV_CONTACTS)

    def save(acc):
        acc["steps"]["list"] = {"done": True, "at": now()}
        acc["facts"]["contacts_rows"] = len(rows)
        acc["facts"]["contacts_before"] = overview_brief()
    update(save)
    return {"rows": len(rows), "members": len(members)}


def task_create_tags(names):
    w = wc()
    data = w.api("externalcontact/get_corp_tag_list", payload={})
    groups = {g.get("group_name"): g.get("group_id") for g in data.get("tag_group", [])}
    by_group = {}
    for n in names:
        g = n.split("-", 1)[0] if "-" in n else "AI 整理"
        by_group.setdefault(g, []).append(n)
    made, failed = [], []
    JOB["total"] = len(by_group)
    for g, tags in by_group.items():
        payload = {"tag": [{"name": t} for t in tags]}
        if groups.get(g):
            payload["group_id"] = groups[g]
        else:
            payload["group_name"] = g
        r = w.api("externalcontact/add_corp_tag", payload=payload)
        if r.get("errcode", 0) == 0:
            made += tags
        else:
            failed.append({"group": g, "code": r.get("errcode"), "text": err_text(r.get("errcode"))})
        JOB["done"] += 1
    return {"made": made, "failed": failed}


def _write_run_csv(rows, name):
    w = wc()
    path = DATA / name
    w.write_csv(path, rows, w.PLAN_FIELDS)
    return path


def _apply(path):
    """调用 wecom_contacts apply --yes，逐行解析进度和失败。"""
    cfg = load_config()
    env = dict(os.environ, WECOM_CORP_ID=cfg["corp_id"],
               WECOM_SECRET_EXTERNAL_CONTACT=cfg["secret"], PYTHONIOENCODING="utf-8")
    p = subprocess.Popen([sys.executable, str(WECOM), "apply", "--csv", str(path), "--yes",
                          "--skip-invalid"], cwd=str(HOME), env=env, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    # 记下子进程号：控制台被关掉时，stop 要把它一起停掉，否则它会继续往企微写
    write_json(RUNNING_FILE, {"kind": JOB["kind"], "at": now(), "pid": os.getpid(), "child": p.pid})
    res = {"ok": 0, "fail": 0, "invalid": 0, "failures": [], "invalid_rows": []}
    seen, finished, reason = {}, False, ""
    for line in p.stdout:
        line = line.strip()
        if m := re.match(r"待执行 (\d+) 行，跳过/报错 (\d+) 行", line):
            JOB["total"] = int(m.group(1))
            res["invalid"] = int(m.group(2))
        elif m := re.match(r"进度 (\d+)/(\d+)", line):
            JOB["done"] = int(m.group(1))
        elif m := re.match(r"\[(\d+)/(\d+)\] ok (\S+)(?:\t(.*))?$", line):
            # 逐条回执：让页面能一条条显示「哪位客户刚被改成什么样」。
            seq = int(m.group(1))
            JOB["done"] = seq
            f = (m.group(4) or "").split("\t")
            get = lambda i: f[i] if len(f) > i else ""
            push_live({"seq": seq, "ext": m.group(3), "name": get(0),
                       "add": [x for x in get(1).split(",") if x],
                       "remove": [x for x in get(2).split(",") if x],
                       "remark": get(3)})
        elif m := re.match(r"\[(\d+)/(\d+)\] (tag|remark) 失败 (\S+)：(-?\d+)", line):
            JOB["done"] = int(m.group(1))
            ext = m.group(4)
            if ext in seen:   # 同一个客户两个动作都失败，只算一个客户
                seen[ext]["what"] += "+" + m.group(3)
            else:
                seen[ext] = {"external_userid": ext, "what": m.group(3), "code": int(m.group(5))}
                res["failures"].append(seen[ext])
        elif m := re.match(r"第 (\d+) 行 (\S+)：(.*)", line):
            res["invalid_rows"].append({"line": int(m.group(1)), "why": m.group(3)})
        elif m := re.match(r"完成：成功 (\d+)，失败 (\d+)", line):
            res["ok"], res["fail"] = int(m.group(1)), int(m.group(2))
            JOB["done"] = JOB["total"]
            finished = True
        elif line.startswith("[FAIL]"):
            reason = line[6:].strip()
    p.wait()
    if not finished:   # 写入进程中途死了。不能当成「成功 0 失败 0」糊弄过去
        res["aborted"] = reason or "写入进程异常退出"
    return res


def _verify(rows):
    w = wc()
    tag_map = w.get_tag_map()
    JOB["msg"] = "正在逐个回读核对…"
    JOB["done"], JOB["total"] = 0, len(rows)

    def one(r):
        uid, ext = r.get("userid"), r.get("external_userid")
        if not uid or not ext:
            JOB["done"] += 1
            return "计划缺成员或客户ID"
        fu = _read_follow(w, uid, ext)
        JOB["done"] += 1
        if fu is None:
            return "已不是该员工的好友"
        if "_err" in fu:
            return "读不到：" + err_text(fu["_err"])
        have = {t.get("tag_id") for t in fu.get("tags", [])}
        want = {tag_map.get(x, x) for x in w.split_list(r.get("add_tags"))}
        drop = {tag_map.get(x, x) for x in w.split_list(r.get("remove_tags"))}
        if want - have:
            return "缺标签"
        if drop & have:
            return "标签没移除"
        if (r.get("remark") or "").strip() and (fu.get("remark") or "") != r["remark"].strip():
            return "备注不一致"
        return None

    with ThreadPoolExecutor(max_workers=4) as ex:
        out = list(ex.map(one, rows))
    why = Counter(x for x in out if x)
    unread = sum(v for k, v in why.items() if k.startswith(("读不到", "已不是")))
    return {"checked": len(rows), "bad": sum(why.values()), "unread": unread, "why": dict(why)}


def _snapshot(kind, rows):
    """写入前把每位客户现在的标签和备注记下来，存成回滚文件。"""
    w = wc()
    tag_map = w.get_tag_map()
    JOB["msg"] = "正在记录修改前的状态，以便随时撤销…"
    JOB["done"], JOB["total"] = 0, len(rows)

    def one(r):
        fu = _read_follow(w, r["userid"], r["external_userid"])
        JOB["done"] += 1
        if fu is None or "_err" in fu:
            raise RuntimeError("没能读到修改前的状态，已停止，没有做任何修改")
        have = {t.get("tag_id") for t in fu.get("tags", [])}
        want = {tag_map.get(x, x) for x in w.split_list(r.get("add_tags"))}
        drop = {tag_map.get(x, x) for x in w.split_list(r.get("remove_tags"))}
        # 备注公司名：官方读接口常常根本不返回这个字段（读字段叫 remark_corp_name，实测 follow_user 里没有）。
        # 读不到就不能假装原来是空的——撤销时传空串会把客户原有的备注公司名清掉。
        ckey = next((k for k in ("remark_company", "remark_corp_name") if k in fu), None)
        return {"userid": r["userid"], "external_userid": r["external_userid"],
                "name": r.get("name", ""),
                "tags": [t.get("tag_id") for t in fu.get("tags", [])],
                "remark": fu.get("remark") or "", "description": fu.get("description") or "",
                "company_known": ckey is not None,
                "company": (fu.get(ckey) or "") if ckey else "",
                "company_written": bool((r.get("remark_company") or "").strip()),
                "will_add": sorted(want - have), "will_remove": sorted(drop & have)}

    with ThreadPoolExecutor(max_workers=4) as ex:
        snap = list(ex.map(one, rows))
    LOGS.mkdir(exist_ok=True)
    f = LOGS / ("回滚_%s_%s.json" % (kind, time.strftime("%Y%m%d_%H%M%S")))
    write_json(f, {"at": now(), "kind": kind, "rows": snap})
    return f


def _pick_pilot(rows, n=10):
    """分层抽样：尽量覆盖不同的「员工 × 标签」组合。只取前 10 行的话，等于只测了一个人。"""
    w = wc()
    picked, seen = [], set()
    for r in rows:
        first = (w.split_list(r.get("add_tags")) or [""])[0]
        key = (r.get("userid", ""), first)
        if key in seen:
            continue
        seen.add(key)
        picked.append(r)
        if len(picked) == n:
            return picked
    for r in rows:   # 组合不够就按顺序补齐
        if len(picked) == n:
            break
        if r not in picked:
            picked.append(r)
    return picked


def task_run(kind):
    rows = scoped_plan()
    if kind == "pilot":
        rows = _pick_pilot(rows, 10)
    if not rows:
        raise RuntimeError("没有可执行的客户")
    t0 = time.time()
    sig = plan_sig()
    snap = _snapshot(kind, rows)
    JOB["done"] = 0
    JOB["msg"] = "正在写入企业微信…"
    path = _write_run_csv(rows, "plan_pilot.csv" if kind == "pilot" else "plan_run.csv")
    res = _apply(path)
    res["verify"] = {"checked": 0, "bad": 0, "unread": 0, "why": {}}
    if not res.get("aborted"):
        res["verify"] = _verify(rows)
    res.update(rows=len(rows), seconds=int(time.time() - t0), at=now(), plan_sig=sig,
               rollback_file=str(snap.relative_to(HOME)))
    if res["failures"] or res["invalid_rows"]:
        LOGS.mkdir(exist_ok=True)
        f = LOGS / ("失败清单_%s.csv" % time.strftime("%Y%m%d_%H%M%S"))
        with f.open("w", encoding="utf-8-sig", newline="") as fh:
            wr = csv.writer(fh)
            wr.writerow(["客户ID", "环节", "错误码", "原因"])
            for x in res["failures"]:
                wr.writerow([x["external_userid"], x["what"], x["code"], err_text(x["code"])])
            for x in res["invalid_rows"]:
                wr.writerow([f"计划第{x['line']}行", "校验", "", x["why"]])
        res["fail_file"] = str(f.relative_to(HOME))

    def save(acc):
        acc["steps"][kind] = {"done": not res["fail"] and res["ok"] > 0 and not res.get("aborted"),
                              "at": now()}
        acc["facts"]["run_" + kind] = res
        acc["facts"].setdefault("rollback_files", []).append(res["rollback_file"])
        acc["facts"].pop("rollback_done", None)
    update(save)
    if res.get("aborted"):
        raise RuntimeError("执行中途出错，已停下：" + res["aborted"] + "。已经改过的客户可以在成果页撤销。")
    return res


def task_rollback():
    """按回滚文件把客户恢复成执行前的样子。"""
    _, acc = state()
    files = [f for f in (acc.get("facts", {}).get("rollback_files") or []) if (HOME / f).exists()]
    if not files:
        raise RuntimeError("没有可撤销的记录")
    snaps = [read_json(HOME / f, {}).get("rows", []) for f in files]   # 按执行先后
    rows = [r for snap in reversed(snaps) for r in snap]   # 最近的先撤
    expected = {}   # 最早那次执行前的状态，才是「原样」。同一客户出现多次时保留最早的
    for snap in snaps:
        for r in snap:
            expected.setdefault((r["userid"], r["external_userid"]), r)
    w = wc()
    JOB["msg"] = "正在撤销…"
    JOB["done"], JOB["total"] = 0, len(rows)
    ok = bad = 0
    for r in rows:
        base = {"userid": r["userid"], "external_userid": r["external_userid"]}
        err = 0
        if r.get("will_add") or r.get("will_remove"):
            payload = dict(base)
            if r.get("will_remove"):
                payload["add_tag"] = r["will_remove"]
            if r.get("will_add"):
                payload["remove_tag"] = r["will_add"]
            err = w.api("externalcontact/mark_tag", payload=payload).get("errcode", 0)
        if not err:
            # 备注、描述显式传回去（原来是空的也传空）。备注公司名只在快照里读得到时才传：
            # 读不到的字段不能当成「原来是空」，否则会清掉客户原有的值
            full = dict(base, remark=r["remark"], description=r["description"])
            if r.get("company_known"):
                full["remark_company"] = r["company"]
            err = w.api("externalcontact/remark", payload=full).get("errcode", 0)
            if err:   # 传空值被拒，就退一步只恢复非空的
                part = {k: v for k, v in full.items() if k in base or v}
                err = w.api("externalcontact/remark", payload=part).get("errcode", 0)
        bad += bool(err)
        ok += not err
        JOB["done"] += 1
        time.sleep(0.12)

    JOB["msg"] = "正在核对是否恢复原样…"
    JOB["done"] = 0

    def same(r):
        fu = _read_follow(w, r["userid"], r["external_userid"])
        JOB["done"] += 1
        if fu is None or "_err" in fu:
            return False
        return ({t.get("tag_id") for t in fu.get("tags", [])} == set(r["tags"])
                and (fu.get("remark") or "") == r["remark"]
                and (fu.get("description") or "") == r["description"]
                and (not r.get("company_known")
                     or (fu.get("remark_company") or fu.get("remark_corp_name") or "") == r["company"]))

    with ThreadPoolExecutor(max_workers=4) as ex:
        restored = sum(ex.map(same, expected.values()))
    # 方案写过备注公司名、但执行前读不到它原来是什么：这些客户的备注公司名恢复不了，如实报出来
    cust_lost = sum(1 for r in expected.values() if r.get("company_written") and not r.get("company_known"))
    res = {"ok": ok, "bad": bad, "rows": len(rows), "customers": len(expected),
           "restored": restored, "company_unrestorable": cust_lost, "at": now()}

    def save(a):
        a["facts"]["rollback_files"] = []
        a["facts"]["rollback_done"] = res
    update(save)
    return res


# ---------------------------------------------------------------- 写操作确认单
# 除了「整理」这条主链路（建标签 / 试跑 / 全量 / 撤销），其余写操作都走确认单：
# AI 只生成一张单子（落盘，不碰企微）；用户在本机网页「确认单」页点「确认执行」才真的写。

def _tickets():
    d = read_json(WRITES_FILE, {"tickets": []})
    return d.get("tickets") or []


def _save_tickets(ts):
    write_json(WRITES_FILE, {"tickets": ts[-60:]})


def _ticket_view(t):
    """给网页和 AI 看的确认单：pending 超过 30 分钟算过期，不执行。"""
    t = dict(t)
    if t.get("status") == "pending" and time.time() - float(t.get("created_ts") or 0) > WRITE_TTL:
        t["status"] = "expired"
    return t


def _ticket_ctx():
    rows = {}
    if CSV_CONTACTS.exists():
        for r in read_rows(CSV_CONTACTS):
            eid = r.get("external_userid")
            if eid and eid not in rows:
                rows[eid] = r
    return {"member": member_name, "contact": rows.get}


def build_write_ticket(kind, data, note=""):
    spec = WR.KINDS.get(kind)
    if not spec:
        raise ValueError(f"不认识的写操作 {kind}；可用：{'、'.join(WR.KINDS)}")
    if not isinstance(data, dict):
        raise ValueError("--data 必须是 JSON 对象")
    spec["validate"](data)
    lines = spec["describe"](data, _ticket_ctx())
    t = {"id": "w_" + time.strftime("%Y%m%d_%H%M%S") + "_" + secrets.token_hex(2),
         "kind": kind, "title": spec["title"], "note": str(note or "")[:200],
         "lines": lines, "warn": spec.get("warn", ""), "payload": data,
         "status": "pending", "created_at": now(), "created_ts": time.time(),
         "decided_at": None, "result_lines": [], "error": ""}
    with _lock:
        ts = _tickets()
        ts.append(t)
        _save_tickets(ts)
    return t


def _set_ticket(tid, **kw):
    with _lock:
        ts = _tickets()
        x = next((y for y in ts if y["id"] == tid), None)
        if x:
            x.update(kw)
            _save_tickets(ts)
        return x


def task_write_ticket(tid):
    """用户在网页上点了确认之后才跑：调一次企业微信写接口，把结果写回确认单。"""
    with _lock:
        ts = _tickets()
        t = next((x for x in ts if x["id"] == tid), None)
        if not t:
            raise RuntimeError("确认单不存在")
        if t["status"] != "pending":
            raise RuntimeError("这张确认单已经处理过了")
        t["status"] = "running"
        t["decided_at"] = now()
        _save_tickets(ts)
    spec = WR.KINDS[t["kind"]]
    JOB["msg"] = "正在写入企业微信…"
    try:
        w = wc()
        w.fetch_token()
        d = w.api(spec["api"], payload=spec["api_payload"](t["payload"]))
        code = d.get("errcode", 0)
        if code:
            raise RuntimeError(f"{err_text(code)}（错误码 {code}）")
        ok, lines = WR.judge(t["kind"], t["payload"], d)
        keep = {k: v for k, v in d.items() if k not in ("errcode", "errmsg")}
        _set_ticket(tid, status="done" if ok else "failed", result_lines=lines,
                    result=keep, error="" if ok else (lines[0] if lines else "写入失败"))
        if not ok:
            raise RuntimeError(lines[0] if lines else "写入失败")
        return {"kind": t["kind"], "lines": lines, "data": keep}
    except BaseException as e:
        with _lock:
            ts = _tickets()
            x = next((y for y in ts if y["id"] == tid), None)
            if x and x["status"] == "running":
                x["status"] = "failed"
                x["error"] = str(e)
                if not x.get("result_lines"):
                    x["result_lines"] = [str(e)]
                _save_tickets(ts)
        raise


def report():
    _, acc = state()
    f = acc.get("facts", {})
    run = f.get("run_full")
    if not run:
        return None
    cats = Counter(x["code"] for x in run.get("failures", []))
    customers = len({r.get("external_userid") for r in read_rows(CSV_CONTACTS)
                     if r.get("external_userid")})
    ex = excluded_ids()
    allp = scoped_plan(with_excluded=True)
    planned_all = {r.get("external_userid") for r in allp if r.get("external_userid")}
    planned = {e for e in planned_all if e not in ex}
    files = f.get("rollback_files") or []
    # 同样的活手工干要多久。用「真改成功的条数」算，不用计划条数——不虚报。
    manual = int(run.get("ok") or 0) * MANUAL_SECONDS
    actual = int(run.get("seconds") or 0)
    return {
        "run": run,
        "save": {"manual_seconds": manual, "actual_seconds": actual,
                 "per_customer": MANUAL_SECONDS,
                 "saved_seconds": max(0, manual - actual)},
        "categories": [{"code": c, "n": n, "text": err_text(c)} for c, n in cats.most_common()],
        "before": f.get("contacts_before") or {},
        "customers": customers,
        "covered": len(planned),
        "excluded": len(planned_all - planned),
        "not_covered": max(0, customers - len(planned_all)),
        "rollback": {"available": bool(files) and not f.get("rollback_done"),
                     "done": f.get("rollback_done")},
    }


# ---------------------------------------------------------------- 给 AI 的摘要

def summary():
    cfg = load_config()
    _, acc = state()
    f = acc.get("facts", {})
    rt = read_json(RUNTIME_FILE, {})
    stage = "connect"
    if f.get("connected"):
        stage = "overview"
    if CSV_CONTACTS.exists():
        stage = "classify"
    if plan_file().exists():
        stage = "plan"
    if f.get("run_full"):
        stage = "report"
    o = overview() if CSV_CONTACTS.exists() else None
    return {
        "stage": stage,
        "url": rt.get("url"),
        "corp_id": mask(cfg["corp_id"]),
        "connected": bool(f.get("connected")),
        "last_check": f.get("last_check"),
        "interrupted": INTERRUPTED or None,
        "gate_wait": f.get("gate_wait"),
        "contacts": o and {k: o[k] for k in ("total", "customers", "tagged", "untagged",
                                             "remark_is_name", "with_corp", "updated")},
        "members": o and o["members"][:8],
        "sources": o and o["sources"],
        "personal_tags": o and o["ptags"],
        "enterprise_tags": o and o["etags"],
        "scope_members": f.get("scope_members"),
        "plan_file": plan_file().name if plan_file().exists() else None,
        "pilot": f.get("run_pilot") and {k: f["run_pilot"].get(k)
                                         for k in ("ok", "fail", "invalid", "verify")},
        "full": f.get("run_full") and {k: f["run_full"].get(k)
                                       for k in ("ok", "fail", "invalid", "verify", "aborted")},
        "rollback": f.get("rollback_done"),
        "pending_writes": sum(1 for t in _tickets() if _ticket_view(t).get("status") == "pending"),
        "job": _job_snapshot(include_result=False),
    }


# ---------------------------------------------------------------- HTTP

TOKEN = ""
PORT = 0


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _guard(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost"):
            self._send(403, {"error": "forbidden"})
            return False
        if self.path.startswith("/api/") and not hmac.compare_digest(
                (self.headers.get("X-Token") or "").encode("utf-8"), TOKEN.encode("utf-8")):
            self._send(401, {"error": "令牌不对，请从 AI 给的链接重新打开"})
            return False
        return True

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        try:
            return json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
        except Exception:
            return {}

    def do_GET(self):
        if not self._guard():
            return
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            return self._send(200, (WEB / "index.html").read_bytes(), "text/html; charset=utf-8")
        if path == "/api/state":
            cfg = load_config()
            _, acc = state()
            return self._send(200, {
                "brand": read_json(BRAND_FILE, {}),
                "corp_id": cfg["corp_id"], "has_secret": bool(cfg["secret"]),
                "facts": {k: v for k, v in acc.get("facts", {}).items()},
                "summary": summary(),
            })
        if path == "/api/overview":
            return self._send(200, overview() or {})
        if path == "/api/plan":
            return self._send(200, plan_summary() or {})
        if path == "/api/plan/rows":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            q = (qs.get("q", [""])[0] or "").strip().lower()
            try:
                off = max(0, int(qs.get("offset", ["0"])[0] or 0))
                lim = min(200, max(1, int(qs.get("limit", ["50"])[0] or 50)))
            except ValueError:
                off, lim = 0, 50
            rows = scoped_plan()
            if q:
                rows = [r for r in rows if q in " ".join(
                    (r.get("name", ""), r.get("userid", ""), r.get("add_tags", ""),
                     r.get("remark", ""), r.get("description", ""))).lower()]
            page = rows[off:off + lim]
            return self._send(200, {"total": len(rows), "rows": [
                {"name": r.get("name", ""), "member": r.get("userid", ""),
                 "member_name": member_name(r.get("userid", "")),
                 "tags": r.get("add_tags", ""), "remove": r.get("remove_tags", ""),
                 "remark": r.get("remark", ""), "description": r.get("description", "")}
                for r in page]})
        if path == "/api/plan/export":
            buf = io.StringIO()
            # 前面是给人看的（员工姓名、客户昵称、标签、备注）；成员/客户ID 是机器字段，放最后。
            wr = csv.DictWriter(buf, fieldnames=["员工姓名", "客户昵称", "要打的企业标签", "要移除的标签",
                                                 "备注", "描述", "备注公司名", "成员", "客户ID"])
            wr.writeheader()
            for r in scoped_plan():
                wr.writerow({"员工姓名": member_name(r.get("userid", "")),
                             "客户昵称": r.get("name", ""),
                             "要打的企业标签": r.get("add_tags", ""),
                             "要移除的标签": r.get("remove_tags", ""),
                             "备注": r.get("remark", ""),
                             "描述": r.get("description", ""),
                             "备注公司名": r.get("remark_company", ""),
                             "成员": r.get("userid", ""),
                             "客户ID": r.get("external_userid", "")})
            return self._send(200, buf.getvalue().encode("utf-8-sig"), "text/csv; charset=utf-8")
        if path == "/api/report":
            return self._send(200, report() or {})
        if path == "/api/job":
            return self._send(200, _job_snapshot(include_result=True))
        if path == "/api/writes":
            ts = [_ticket_view(t) for t in reversed(_tickets()[-30:])]
            return self._send(200, {"tickets": ts, "ttl_seconds": WRITE_TTL})
        if path == "/api/ip":
            cfg = load_config()
            seen = wecom_seen_ip(cfg["corp_id"], cfg["secret"])
            return self._send(200, {"ip": seen or public_ip(), "source": "wecom" if seen else "service"})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._guard():
            return
        b = self._body()
        path = self.path.split("?")[0]
        cfg = load_config()

        if path == "/api/connect":
            cid = (b.get("corp_id") or cfg["corp_id"]).strip()
            sec = (b.get("secret") or "").strip() or cfg["secret"]
            checks = diagnose(cid, sec)
            creds_ok = any(c["key"] == "creds" and c["ok"] for c in checks)
            if creds_ok:
                save_config(cid, sec)
                refresh_member_names()
            all_ok = all(c["ok"] is not False for c in checks) and any(c["key"] == "scope" for c in checks)
            repacked = repack_rules(cid) if all_ok else 0

            def save(acc):
                acc["facts"]["last_check"] = now()
                acc["facts"]["connected"] = all_ok
                for c in checks:
                    if c["key"] == "scope" and c["ok"]:
                        acc["facts"]["members_live"] = c["members"]
                        acc["facts"]["total_live"] = c["total"]
                if all_ok:
                    for k in ("cert", "scope", "app", "app_visible", "ip", "creds", "auth"):
                        acc["steps"][k] = {"done": True, "at": now()}
                    acc["facts"].pop("gate_wait", None)   # 第 0 关过了，不用再提醒
            update(save)
            return self._send(200, {"checks": checks, "ok": all_ok, "repacked": repacked})

        if path == "/api/gate":
            # 第 0 关（可信 IP 的前置条件）要等技术同事，用户可能离开几小时。记下来，下次打开页面提醒。
            if b.get("waiting"):
                who = str(b.get("who") or "").strip()[:20]
                update(lambda acc: acc["facts"].__setitem__("gate_wait", {"at": now(), "who": who}))
            else:
                update(lambda acc: acc["facts"].pop("gate_wait", None))
            return self._send(200, {"ok": True})

        if path == "/api/scope":
            members = [m for m in (b.get("members") or []) if isinstance(m, str)]
            update(lambda acc: acc["facts"].__setitem__("scope_members", members))
            return self._send(200, {"ok": True})

        if path == "/api/skip_dnd":
            skip = bool(b.get("skip"))
            update(lambda acc: acc["facts"].__setitem__("skip_dnd", skip))
            return self._send(200, {"ok": True, "skip_dnd": skip})

        if path == "/api/pull":
            if not (cfg["corp_id"] and cfg["secret"]):
                return self._send(400, {"error": "先连接企业微信"})
            return self._send(200, {"started": job_start("pull", task_pull)})

        if path == "/api/create_tags":
            if b.get("confirm") != "yes":
                return self._send(400, {"error": "需要在网页上确认"})
            ps = plan_summary() or {}
            names = [t for t in (b.get("names") or []) if t in ps.get("missing_tags", [])]
            if not names:
                return self._send(400, {"error": "没有需要新建的标签"})
            return self._send(200, {"started": job_start("tags", task_create_tags, names)})

        if path == "/api/run":
            kind = b.get("kind")
            if kind not in ("pilot", "full") or b.get("confirm") != "yes":
                return self._send(400, {"error": "需要在网页上确认"})
            if not (cfg["corp_id"] and cfg["secret"]):
                return self._send(400, {"error": "先连接企业微信"})
            if not scoped_plan():
                return self._send(400, {"error": "方案是空的，没有可执行的客户"})
            if kind == "full":
                ok, why = pilot_gate()
                if not ok:
                    return self._send(400, {"error": why})
            return self._send(200, {"started": job_start(kind, task_run, kind)})

        if path == "/api/rollback":
            if b.get("confirm") != "yes":
                return self._send(400, {"error": "需要在网页上确认"})
            _, acc = state()
            if not (acc.get("facts", {}).get("rollback_files") or []):
                return self._send(400, {"error": "没有可撤销的记录"})
            return self._send(200, {"started": job_start("rollback", task_rollback)})

        if path == "/api/writes/confirm":
            if b.get("confirm") != "yes":
                return self._send(400, {"error": "需要在网页上确认"})
            tid = str(b.get("id") or "")
            t = next((x for x in _tickets() if x["id"] == tid), None)
            if not t:
                return self._send(404, {"error": "确认单不存在"})
            if t.get("status") != "pending":
                return self._send(400, {"error": "这张确认单已经处理过了"})
            if time.time() - float(t.get("created_ts") or 0) > WRITE_TTL:
                return self._send(400, {"error": "确认单已过期，请让 AI 重新生成"})
            if not (cfg["corp_id"] and cfg["secret"]):
                return self._send(400, {"error": "先连接企业微信"})
            return self._send(200, {"started": job_start("write", task_write_ticket, tid)})

        if path == "/api/writes/cancel":
            tid = str(b.get("id") or "")
            with _lock:
                ts = _tickets()
                t = next((x for x in ts if x["id"] == tid), None)
                if not t:
                    return self._send(404, {"error": "确认单不存在"})
                if t.get("status") != "pending":
                    return self._send(400, {"error": "这张确认单已经处理过了"})
                t["status"] = "cancelled"
                t["decided_at"] = now()
                _save_tickets(ts)
            return self._send(200, {"ok": True})

        self._send(404, {"error": "not found"})


def free_port(start=8765):
    for p in range(start, start + 50):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    raise RuntimeError("没有可用端口")


def alive():
    rt = read_json(RUNTIME_FILE, {})
    if not rt.get("port"):
        return None
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{rt['port']}/api/job",
                                     headers={"X-Token": rt.get("token", "")})
        urllib.request.urlopen(req, timeout=1.5).read()
        return rt
    except Exception:
        return None


def open_view(rt, view=""):
    # 带个时间戳：只改 # 后面的内容浏览器不会重新加载页面
    url = rt["url"].replace("/#", f"/?o={int(time.time())}#") + (f"&v={view}" if view else "")
    webbrowser.open(url)
    print(url)


def load_interrupted():
    """上次执行到一半控制台被关掉了？把记录留下来告诉用户，别装没事。"""
    old = read_json(RUNNING_FILE, {})
    if old and old.get("pid") != os.getpid() and not old.get("interrupted"):
        INTERRUPTED.update(old)
        write_json(RUNNING_FILE, {"kind": old.get("kind"), "at": old.get("at"), "interrupted": True})


def serve(open_browser=True):
    global TOKEN, PORT
    rt = alive()
    if rt:
        print("控制台已在运行")
        if open_browser:
            open_view(rt)
        return 0
    load_interrupted()
    TOKEN = secrets.token_urlsafe(16)
    PORT = free_port()
    url = f"http://127.0.0.1:{PORT}/#t={TOKEN}"
    write_json(RUNTIME_FILE, {"port": PORT, "token": TOKEN, "pid": os.getpid(), "url": url,
                              "started": now()})
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"控制台已启动：{url}", flush=True)
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        RUNTIME_FILE.unlink(missing_ok=True)
    return 0


def _kill(pid):
    try:
        os.kill(int(pid), 9)
    except (OSError, ValueError, TypeError):
        pass


def main(argv):
    cmd = argv[0] if argv else "start"
    if cmd == "start":
        return serve(open_browser="--no-open" not in argv)
    if cmd == "open":
        rt = alive()
        if not rt:
            print("控制台没在运行，先执行 start")
            return 1
        open_view(rt, argv[1] if len(argv) > 1 else "")
        return 0
    if cmd == "status":
        s = summary()
        if not alive():
            s["url"] = None
            s["job"] = None
        print(json.dumps(s, ensure_ascii=False, indent=1))
        return 0
    if cmd == "use-plan":
        if len(argv) > 1 and argv[1] == "--clear":
            update(lambda acc: acc["facts"].pop("plan_file", None))
            print("方案页已清空")
            return 0
        inside = False
        if len(argv) > 1:
            try:
                pf = (DATA / argv[1]).resolve()
                inside = pf.is_file() and pf.is_relative_to(DATA.resolve())   # 只认 数据/ 里的文件，../ 穿不出去
            except (OSError, ValueError):
                inside = False
        if not inside:
            print("用法：use-plan <计划文件>（文件要在 数据/ 里） 或 use-plan --clear")
            return 1
        update(lambda acc: acc["facts"].__setitem__("plan_file", argv[1]))
        print(f"方案页将读取 {argv[1]}")
        return 0
    if cmd == "write-ask":
        if len(argv) < 2:
            print("用法：write-ask <类型> --data '<JSON>' [--note '给用户看的一句话']")
            return 2
        kind = argv[1]
        data_s, note, i = "{}", "", 2
        while i < len(argv):
            if argv[i] == "--data" and i + 1 < len(argv):
                data_s = argv[i + 1]
                i += 2
            elif argv[i] == "--note" and i + 1 < len(argv):
                note = argv[i + 1]
                i += 2
            else:
                i += 1
        try:
            data = json.loads(data_s)
            t = build_write_ticket(kind, data, note)
        except Exception as e:
            print(str(e), file=sys.stderr)
            return 2
        rt = alive()
        if rt:
            open_view(rt, "confirm")
        print(json.dumps({"id": t["id"], "kind": t["kind"], "title": t["title"], "note": t["note"],
                          "lines": t["lines"], "warn": t["warn"], "url": rt["url"] if rt else None},
                         ensure_ascii=False, indent=1))
        return 0
    if cmd == "writes":
        print(json.dumps({"tickets": [_ticket_view(t) for t in reversed(_tickets()[-20:])]},
                         ensure_ascii=False, indent=1))
        return 0
    if cmd == "repack":
        cid = load_config()["corp_id"]
        if not cid:
            print("还没连接企业微信，没有企业ID可用来加密")
            return 1
        print(f"已重新加密 {repack_rules(cid)} 个规则包")
        return 0
    if cmd == "stop":
        rt = read_json(RUNTIME_FILE, {})
        marker = read_json(RUNNING_FILE, {})
        if marker.get("child"):
            _kill(marker["child"])   # 正在写入的子进程，不杀会继续往企微写
        if rt.get("pid") and alive():   # 先确认这个 pid 真的是控制台，免得误杀别的程序
            _kill(rt["pid"])
        RUNTIME_FILE.unlink(missing_ok=True)
        print("已停止")
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
