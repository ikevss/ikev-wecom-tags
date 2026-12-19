#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
端到端验收测试。

对着一个假的企微接口（mock_wecom.py），把「连接 → 盘点 → 方案 → 建标签 → 试跑 → 全量 → 对账 → 撤销」
整条链路真实跑一遍。网页和后端走的是和正式环境同一套代码。

不联网、不碰真实企业微信、不碰真实客户数据：整个项目复制到临时目录里跑，跑完即删。

用法：
    python app/tests/e2e.py                  # 只跑测试
    python app/tests/e2e.py --shots 演示     # 顺便在每个节点用无头浏览器截图
"""

import argparse
import csv
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from collections import Counter
from http.server import ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent          # 代码/wecom-crm/app/tests
PLUGIN = HERE.parent.parent                      # 代码/wecom-crm
CODE = PLUGIN.parent                             # 代码
ROOT = CODE.parent                               # 工作区根
DATA = ROOT / "数据"
sys.path.insert(0, str(HERE))
import mock_wecom  # noqa: E402

TOKEN = "e2e-token"
RESULTS = []
BODIES = []
SHOTS = None
BASE = ""
ENV = None

BUILTIN_RULE = {
    "name": "添加来源", "field": "add_way", "skip_values": ["未知来源"],
    "map": {"扫描二维码": "来源-活码", "搜索手机号": "来源-手机号", "名片分享": "来源-名片",
            "群聊": "来源-群聊", "视频号添加": "来源-视频号", "接受微信好友申请": "来源-客户主动",
            "管理员/负责人分配": "来源-分配", "内部成员共享": "来源-内部共享"},
}


SECTION = ""


def section(name):
    global SECTION
    SECTION = name
    print("\n[" + name + "]", flush=True)


def check(name, ok, detail=""):
    RESULTS.append({"group": SECTION, "name": name, "ok": bool(ok), "detail": str(detail)})
    print(("  通过  " if ok else "  失败  ") + name + (f"  —— {detail}" if detail and not ok else ""),
          flush=True)


def call(path, body=None, token=TOKEN, host=None):
    h = {"Content-Type": "application/json"}
    if token:
        h["X-Token"] = token
    if host:
        h["Host"] = host
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, headers=h,
                                 method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read().decode("utf-8")
            BODIES.append(raw)
            return r.status, json.loads(raw)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8")
        BODIES.append(raw)
        return e.code, json.loads(raw) if raw else {}


def wait_job(timeout=300):
    t0 = time.time()
    while time.time() - t0 < timeout:
        _, j = call("/api/job")
        if j["status"] != "running":
            return j
        time.sleep(0.3)
    raise TimeoutError("任务超时")


def sh(box, *args, stdin=None):
    return subprocess.run([sys.executable] + [str(a) for a in args], cwd=box, env=ENV,
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          stdin=stdin)


def find_browser():
    for p in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
              "/usr/bin/google-chrome", "/usr/bin/chromium"):
        if Path(p).exists():
            return p
    return None


def shot(view, name, height):
    if not SHOTS:
        return
    b = find_browser()
    if not b:
        print("  没找到浏览器，跳过截图")
        return
    out = Path(SHOTS) / f"{name}.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    prof = tempfile.mkdtemp(prefix="shot_")
    url = f"{BASE}/?o={time.time_ns()}#t={TOKEN}&v={view}"
    subprocess.run([b, "--headless=new", "--disable-gpu", "--no-first-run", "--hide-scrollbars",
                    "--mute-audio", f"--user-data-dir={prof}", f"--window-size=1280,{height}",
                    "--virtual-time-budget=8000", f"--screenshot={out}", url],
                   capture_output=True, timeout=120)
    shutil.rmtree(prof, ignore_errors=True)
    print("  截图 " + (out.name if out.exists() else f"{name}.png 失败"))


def write_xlsx(path, rows):
    cols = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    body = ""
    for ri, r in enumerate(rows, start=1):
        cells = "".join(f'<c r="{cols[ci]}{ri}" t="inlineStr"><is><t>{v}</t></is></c>'
                        for ci, v in enumerate(r))
        body += f'<row r="{ri}">{cells}</row>'
    sheet = ('<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/'
             'spreadsheetml/2006/main"><sheetData>' + body + "</sheetData></worksheet>")
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml", sheet)


def make_sandbox():
    box = Path(tempfile.mkdtemp(prefix="wecom_e2e_"))
    (box / "数据").mkdir()
    for d in ("app", "scripts", "hooks"):
        shutil.copytree(PLUGIN / d, box / "代码" / "wecom-crm" / d,
                        ignore=shutil.ignore_patterns("__pycache__", "tests"))
    src = box / "数据" / "规则" / "src"
    if (DATA / "规则" / "src").is_dir():   # 用户的规则属于用户数据，跟着数据目录走
        shutil.copytree(DATA / "规则" / "src", src, ignore=shutil.ignore_patterns("__pycache__"))
    src.mkdir(parents=True, exist_ok=True)
    return box


def store_tags(store):
    return {eid: {uid: sorted(t["tag_id"] for t in fu["tags"]) for uid, fu in d.items()}
            for eid, d in store.follows.items()}


def file_hash(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def run(box):
    global BASE
    mock = mock_wecom.make_server()
    threading.Thread(target=mock.serve_forever, daemon=True).start()
    os.environ["WECOM_API_BASE"] = f"http://127.0.0.1:{mock.server_address[1]}/cgi-bin"
    ENV["WECOM_API_BASE"] = os.environ["WECOM_API_BASE"]   # 子进程也走假接口，不能碰真实企微
    os.environ.pop("WECOM_CORP_ID", None)
    os.environ.pop("WECOM_SECRET_EXTERNAL_CONTACT", None)
    os.environ["WECOM_HOME"] = str(box)   # 数据目录：代码不再按自己的位置推算，改由环境变量告诉
    ENV["WECOM_HOME"] = str(box)

    spec = importlib.util.spec_from_file_location("console_e2e", box / "代码" / "wecom-crm" / "app" / "console.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.TOKEN = TOKEN
    mod.public_ip = lambda: "203.0.113.7"   # 测试里不联网查 IP
    srv = ThreadingHTTPServer(("127.0.0.1", 0), mod.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    BASE = f"http://127.0.0.1:{srv.server_address[1]}"

    raw = mock.store.raw
    st = mock.store
    KEEP_EID = "wo_test_0001"   # 这位客户在企微里原本就有备注公司名，接口读不出来；撤销绝不能把它清掉
    for _fu in st.follows[KEEP_EID].values():
        _fu["remark_company"] = "原有公司"
    add = mod.wc().ADD_WAY
    total = len(raw)
    ex_ids = {c["external_userid"] for c in raw
              if any(mod.SIGNAL.search(t) for t in c["personal_tags"])}

    section("安全与拦截")
    check("没令牌不能调接口", call("/api/state", token=None)[0] == 401)
    check("令牌不对不能调接口", call("/api/state", token="wrong-token")[0] == 401)
    check("伪造来源地址被拒", call("/api/state", host="evil.example.com")[0] == 403)
    check("没连接时不能盘点", call("/api/pull", {})[0] == 400)
    check("没连接时不能执行", call("/api/run", {"kind": "pilot", "confirm": "yes"})[0] == 400)
    check("没连接时不能撤销", call("/api/rollback", {"confirm": "yes"})[0] == 400)

    section("连接与检测")
    s, r = call("/api/connect", {"corp_id": mock_wecom.CORP_ID, "secret": "wrong-secret"})
    check("Secret 填错时明确指出是 Secret 的问题",
          s == 200 and not r["ok"] and r["checks"][0]["fix"] == "secret", r["checks"][0]["title"])
    shot("connect", "01-connect-fail", 1600)
    s, r = call("/api/connect", {"corp_id": "not-a-corp-id", "secret": "x"})
    check("企业ID 格式不对时不让往下走", not r["ok"] and r["checks"][0]["fix"] == "corp_id")
    s, _ = call("/api/gate", {"waiting": True, "who": "张工" * 20})
    gw = call("/api/state")[1]["facts"].get("gate_wait") or {}
    check("第 0 关：记下「在等技术同事」，称呼截到 20 字", s == 200 and gw.get("who") == "张工" * 10, gw)
    call("/api/gate", {"waiting": False})
    check("第 0 关：点「他弄好了」后清掉", "gate_wait" not in call("/api/state")[1]["facts"])
    call("/api/gate", {"waiting": True, "who": "张工"})
    s, r = call("/api/connect", {"corp_id": mock_wecom.CORP_ID, "secret": mock_wecom.SECRET})
    scope = next((c for c in r["checks"] if c["key"] == "scope"), {})
    check("连接成功，所有检测项通过", r["ok"] and all(c["ok"] is not False for c in r["checks"]))
    check("第 0 关：连上之后提醒自动消失", "gate_wait" not in call("/api/state")[1]["facts"])
    check("检测出 4 位员工（其中 1 位没有客户）、60 位客户",
          len(scope.get("members", [])) == 4 and scope.get("total") == total, scope.get("title"))
    check("规则包按真实企业ID重新加密", r["repacked"] >= 1 and (box / "数据" / "规则" / "来源.pack").exists())
    check("页面能自动拿到这台电脑的地址", call("/api/ip")[1]["ip"] == "203.0.113.7")
    check("连接后同步到员工姓名", (box / "数据" / "member_names.json").exists())
    check("企微自己看到的地址优先（凭证错时也能从报错里读到）",
          mod.wecom_seen_ip(mock_wecom.CORP_ID, "wrong") == "203.0.113.7"
          and mod.wecom_seen_ip("not-a-corp-id") == "")
    check("repack 命令可用", "已重新加密 1 个规则包" in sh(box, box / "代码" / "wecom-crm" / "app" / "console.py", "repack").stdout)
    shot("connect", "02-connect-ok", 1800)

    section("盘点")
    call("/api/pull", {})
    j = wait_job()
    check("读到全部 60 条客户记录", j["status"] == "done" and j["result"]["rows"] == total, j.get("msg"))
    rows = list(csv.DictReader((box / "数据" / "contacts.csv").open(encoding="utf-8-sig", newline="")))
    check("备注手机号原样保留在导出文件里", all((r.get("备注手机号") or "") == "13800000000" for r in rows))
    check("以等号开头的昵称被转义，Excel 不会当公式执行",
          any(r["客户昵称"].startswith("'=1+1") for r in rows))
    _, o = call("/api/overview")
    exp_members = Counter(c["userid"] for c in raw)
    check("按员工统计正确", {m["userid"]: m["n"] for m in o["members"]} == dict(exp_members))
    check("员工显示的是姓名，不是 userid", all(m["name"] != m["userid"] for m in o["members"]),
          o["members"][:2])
    rest = Counter(add[c["add_way"]] for c in raw)
    ok = sum(x["n"] for x in o["sources"]) == total
    for x in o["sources"]:
        if x["name"] == "其他来源":
            ok = ok and x["n"] == sum(rest.values())
        else:
            ok = ok and rest.get(x["name"]) == x["n"]
            rest.pop(x["name"], None)
    check("按添加来源统计正确", ok)
    check("客户数按人去重", o["customers"] == total)
    check("已有标签的人数统计正确", o["tagged"] == sum(1 for c in raw if c["tags"])
          and o["untagged"] == total - o["tagged"])
    check("个人标签能识别出来", any(t["name"] == "不群发" and t["n"] == len(ex_ids) for t in o["ptags"]))
    before = store_tags(st)

    h0 = file_hash(box / "数据" / "contacts.csv")
    st.fail_always["list"] = {"code": 60011, "after": 0}
    call("/api/pull", {})
    j = wait_job()
    check("有员工读不出来时整个盘点停下", j["status"] == "failed" and "60011" not in (j.get("msg") or ""),
          j.get("msg"))
    check("盘点失败时旧文件一个字节都没动", file_hash(box / "数据" / "contacts.csv") == h0)
    st.fail_always.clear()
    st.fail_always["get"] = {"code": 40096, "after": 5}
    call("/api/pull", {})
    j = wait_job()
    check("有客户资料读不到时整个盘点停下", j["status"] == "failed", j.get("msg"))
    check("这次也没动旧文件", file_hash(box / "数据" / "contacts.csv") == h0)
    st.fail_always.clear()

    # 脚本层单独拉名单（wecom_contacts.py list）口径必须和控制台一致：
    # 成员读失败就报错退出、不写残缺文件；名下没客户（84061）属于正常
    wc = box / "代码" / "wecom-crm" / "scripts" / "wecom_contacts.py"
    tl = box / "数据" / "t_list.csv"
    st.fail_always["list"] = {"code": 60011, "after": 0}
    p = sh(box, wc, "list", "--out", "数据/t_list.csv", "--sleep", "0")
    check("脚本层拉名单：有成员读不出来时报错退出，不写残缺文件",
          p.returncode != 0 and "读取员工" in (p.stdout + p.stderr) and not tl.exists(),
          (p.stdout + p.stderr)[-200:])
    st.fail_always.clear()
    p = sh(box, wc, "list", "--out", "数据/t_list.csv", "--sleep", "0")
    check("脚本层拉名单：全部读成功时写出完整名单（没客户的成员不算失败）",
          p.returncode == 0 and tl.exists()
          and len(list(csv.DictReader(tl.open(encoding="utf-8-sig", newline="")))) == total,
          (p.stdout + p.stderr)[-200:])
    tl.unlink(missing_ok=True)
    shot("overview", "03-overview", 1900)

    section("生成方案（脚本层）")
    rule = json.loads((box / "数据" / "规则" / "src" / "来源.json").read_text(encoding="utf-8-sig"))
    covered = sum(1 for c in raw if add[c["add_way"]] in rule["map"])
    covered_ex = sum(1 for c in raw if add[c["add_way"]] in rule["map"] and c["external_userid"] not in ex_ids)
    pr = box / "代码" / "wecom-crm" / "scripts" / "plan_rule.py"
    t = box / "数据" / "t_rule.json"

    def rule_run(obj, out="数据/t_plan.csv", extra=()):
        t.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        (box / out).unlink(missing_ok=True)
        return sh(box, pr, "--contacts", "数据/contacts.csv", "--rules", "数据/t_rule.json", "--out", out, *extra)

    p = rule_run(dict(rule, field="添加来源"))
    check("规则里写中文列名也认", p.returncode == 0 and "计划：%d 行" % covered in p.stdout, p.stderr[-160:])
    p = rule_run(dict(rule, field="不存在的列"))
    check("列名写错时直接报错，不会闷声产出空方案", p.returncode == 2 and "不存在" in p.stderr)
    p = rule_run(dict(rule, remark_template="{客户身高}"))
    check("备注模板里有不认识的占位符时停下，不写计划",
          p.returncode == 2 and not (box / "数据" / "t_plan.csv").exists(), p.stderr[-160:])
    p = rule_run(dict(rule, map={}, skip_values=[]))
    check("一条都没匹配上时返回失败", p.returncode == 1 and "空的" in p.stderr)
    p = rule_run(dict(rule, remark_template="{corp_name}"))
    check("备注模板能正确填入公司名", p.returncode == 0 and "备注被截断: 0" in p.stdout)

    p = sh(box, pr, "--contacts", "数据/contacts.csv", "--rules", "数据/规则/来源.pack", "--out", "数据/plan.csv")
    check("用加密规则包生成方案", p.returncode == 0 and "加密包" in p.stdout, p.stderr[-160:])
    src = box / "数据" / "规则" / "src" / "来源.json"
    os.utime(src, (time.time() + 10, time.time() + 10))   # 明文比包新
    p = sh(box, pr, "--contacts", "数据/contacts.csv", "--rules", "数据/规则/来源.pack", "--out", "数据/t_plan.csv")
    check("明文规则改过后，自动用明文而不是旧加密包", p.returncode == 0 and "比加密包新" in p.stdout)
    sh(box, box / "代码" / "wecom-crm" / "app" / "console.py", "use-plan", "plan.csv")
    outside = box / "outside_plan.csv"
    outside.write_text("客户昵称\n张三\n", encoding="utf-8")
    p = sh(box, box / "代码" / "wecom-crm" / "app" / "console.py", "use-plan", "../outside_plan.csv")
    check("use-plan 不接受 数据/ 以外的文件（../ 穿不出去）", p.returncode != 0,
          (p.stdout + p.stderr)[-160:])
    check("use-plan 被拒后方案文件没被改掉", call("/api/state")[1]["facts"].get("plan_file") == "plan.csv")
    sh(box, box / "代码" / "wecom-crm" / "app" / "console.py", "use-plan", "plan.csv")   # 没被拒时复位，别连带后面的用例
    outside.unlink()

    _, pl = call("/api/plan")
    check("方案覆盖数正确", pl["rows"] == covered_ex, f"{pl['rows']} / {covered_ex}")
    check("自动跳过带「别打扰」个人标签的客户", pl["excluded"]["n"] == covered - covered_ex,
          pl["excluded"])
    used = {rule["map"][add[c["add_way"]]] for c in raw if add[c["add_way"]] in rule["map"]}
    check("找出全部待建的标签", sorted(pl["missing_tags"]) == sorted(used), len(pl["missing_tags"]))
    check("标签核对是联网状态", pl["tag_check"] == "ok")
    _, pr_rows = call("/api/plan/rows?offset=0&limit=50")
    check("方案明细能分页读出",
          pr_rows["total"] == covered_ex and len(pr_rows["rows"]) == min(50, covered_ex))
    r0 = pr_rows["rows"][0]
    check("方案明细里员工显示姓名", r0["member_name"] == mock.store.member_names[r0["member"]],
          f"{r0['member_name']} / {r0['member']}")
    _, pr_q = call("/api/plan/rows?q=%E6%B5%8B%E8%AF%95%E5%AE%A2%E6%88%B701&offset=0&limit=50")
    check("方案明细能按客户名搜索", pr_q["total"] == 1 and pr_q["rows"][0]["name"] == "测试客户01",
          pr_q["total"])
    exp = urllib.request.urlopen(urllib.request.Request(BASE + "/api/plan/export",
                                                        headers={"X-Token": TOKEN}), timeout=30)
    head = exp.read().decode("utf-8-sig").splitlines()[0]
    check("导出的 CSV：人看字段在前，成员/客户ID 在最后",
          head == "员工姓名,客户昵称,要打的企业标签,要移除的标签,备注,描述,备注公司名,成员,客户ID", head)
    shot("plan", "04-plan", 2500)

    section("勾选范围")
    call("/api/scope", {"members": ["lisi"]})
    _, one = call("/api/plan")
    want = sum(1 for c in raw if c["userid"] == "lisi" and add[c["add_way"]] in rule["map"]
               and c["external_userid"] not in ex_ids)
    check("只整理选中的员工时人数正确", one["rows"] == want, f"{one['rows']} / {want}")
    call("/api/scope", {"members": []})
    check("一个都不选时方案是空的", call("/api/plan")[1]["rows"] == 0)
    s, r = call("/api/run", {"kind": "pilot", "confirm": "yes"})
    check("一个都不选时不能执行", s == 400 and "空的" in r.get("error", ""), r.get("error"))
    call("/api/scope", {"members": sorted(exp_members)})
    check("全选后恢复全部", call("/api/plan")[1]["rows"] == covered_ex)

    call("/api/skip_dnd", {"skip": False})
    _, allp = call("/api/plan")
    check("关掉「跳过别打扰」后他们回到方案", allp["rows"] == covered and allp["skip_dnd"] is False,
          f"{allp['rows']} / {covered}")
    call("/api/skip_dnd", {"skip": True})
    check("再打开就恢复默认跳过", call("/api/plan")[1]["rows"] == covered_ex)

    section("执行前的拦截")
    check("没在网页确认不能执行", call("/api/run", {"kind": "pilot"})[0] == 400)
    s, r = call("/api/run", {"kind": "full", "confirm": "yes"})
    check("没试跑不能全量", s == 400 and "试跑" in r.get("error", ""), r.get("error"))
    s, r = call("/api/create_tags", {"names": pl["missing_tags"]})
    check("没在网页确认不能建标签", s == 400)

    section("建标签")
    call("/api/create_tags", {"names": pl["missing_tags"], "confirm": "yes"})
    j = wait_job()
    check("一键建好全部缺失标签",
          j["status"] == "done" and len(j["result"]["made"]) == len(pl["missing_tags"])
          and not j["result"]["failed"], j.get("msg"))
    check("建完后方案里不再缺标签", call("/api/plan")[1]["missing_tags"] == [])

    def pilot():
        call("/api/run", {"kind": "pilot", "confirm": "yes"})
        return wait_job()

    section("试跑 10 条（故意让接口先限流一次）")
    st.fail_once["mark_tag"] = 1
    j = pilot()
    r = j["result"]
    check("10 条全部成功", j["status"] == "done" and r["ok"] == 10 and r["fail"] == 0, j.get("msg"))
    live = j.get("live") or []
    check("试跑产生 10 条实时流水且显示中文标签名",
          len(live) == 10
          and all(x.get("seq") and x.get("name") and x.get("add")
                  and not any(str(t).startswith("et_") for t in x["add"]) for x in live),
          live[:2])
    check("遇到限流自动重试", st.calls.get("mark_tag", 0) >= 11, st.calls.get("mark_tag"))
    check("回读核对无异常", r["verify"]["bad"] == 0 and r["verify"]["unread"] == 0)
    picked = mod._pick_pilot(mod.scoped_plan(), 10)
    tags = {(p["userid"], p["add_tags"]) for p in picked}
    check("试跑覆盖了 10 组不同的「员工 × 标签」", len(picked) == 10 and len(tags) == 10)
    check("全量闸门已打开", call("/api/plan")[1]["full_gate"]["ok"])
    shot("plan", "05-pilot", 2500)

    call("/api/scope", {"members": ["lisi"]})
    s, r = call("/api/run", {"kind": "full", "confirm": "yes"})
    check("试跑后改了范围，必须重新试跑", s == 400 and "改过" in r.get("error", ""), r.get("error"))
    call("/api/scope", {"members": sorted(exp_members)})

    call("/api/skip_dnd", {"skip": False})
    s, r = call("/api/run", {"kind": "full", "confirm": "yes"})
    check("试跑后改了「跳过别打扰」开关，也必须重新试跑", s == 400 and "改过" in r.get("error", ""), r.get("error"))
    call("/api/skip_dnd", {"skip": True})

    st.fail_always["mark_tag"] = {"code": 40058, "after": 0}
    j = pilot()
    check("试跑有失败时全量闸门关闭",
          j["result"]["fail"] == 10 and call("/api/run", {"kind": "full", "confirm": "yes"})[0] == 400)
    st.fail_always.clear()

    st.fail_always["get"] = {"code": 40096, "after": st.calls.get("get", 0) + 15}
    j = pilot()
    check("回读被限流时如实记为「没能回读」，不冒充核对通过",
          j["result"]["ok"] == 10 and j["result"]["verify"]["unread"] == 5
          and j["result"]["verify"]["bad"] == 5, j["result"]["verify"])
    check("有没能回读的，全量闸门也关闭",
          call("/api/run", {"kind": "full", "confirm": "yes"})[0] == 400)
    st.fail_always.clear()

    calls = st.calls.get("mark_tag", 0)
    st.fail_always["get_corp_tag_list"] = {"code": 40014, "after": st.calls.get("get_corp_tag_list", 0) + 1}
    st.fail_always["gettoken"] = {"code": 40001, "after": 0}
    j = pilot()
    check("写入进程中途死掉时，任务失败并保留原因",
          j["status"] == "failed" and "执行中途出错" in (j.get("msg") or ""), j.get("msg"))
    check("写入进程死掉时一条数据都没写", st.calls.get("mark_tag", 0) == calls)
    st.fail_always.clear()

    j = pilot()
    check("修好之后重新试跑成功", j["status"] == "done" and j["result"]["ok"] == 10 and j["result"]["fail"] == 0)

    section("全量、对账、撤销")
    call("/api/run", {"kind": "full", "confirm": "yes"})
    j = wait_job()
    r = j["result"]
    check("全量全部成功", j["status"] == "done" and r["ok"] == covered_ex and r["fail"] == 0
          and r["invalid"] == 0, j.get("msg"))
    full_live = j.get("live") or []
    check("全量实时流水封顶且末尾序号、标签名正确",
          len(full_live) == min(covered_ex, mod.LIVE_MAX)
          and full_live[-1]["seq"] == covered_ex
          and all(x.get("add") and not any(str(t).startswith("et_") for t in x["add"]) for x in full_live),
          (len(full_live), full_live[-1] if full_live else None))
    check("全量回读核对无异常", r["verify"]["bad"] == 0 and r["verify"]["unread"] == 0
          and r["verify"]["checked"] == covered_ex)
    _, rep = call("/api/report")
    check("成果页账目对得上",
          rep["run"]["ok"] == covered_ex and rep["customers"] == total and rep["covered"] == covered_ex
          and rep["excluded"] == covered - covered_ex and rep["not_covered"] == total - covered
          and not rep["categories"], {k: rep[k] for k in ("customers", "covered", "excluded", "not_covered")})
    sv = rep.get("save") or {}
    check("成果页返回省时计算字段",
          sv.get("per_customer") == 90
          and sv.get("manual_seconds") == covered_ex * 90
          and sv.get("actual_seconds") == rep["run"]["seconds"]
          and sv.get("saved_seconds") == max(0, covered_ex * 90 - rep["run"]["seconds"]),
          sv)
    check("成果页提供撤销入口", rep["rollback"]["available"])
    shot("report", "06-report", 2300)

    touched = store_tags(st).get(KEEP_EID) != before.get(KEEP_EID)
    call("/api/rollback", {"confirm": "yes"})
    j = wait_job()
    now_tags = store_tags(st)
    diff = [eid for eid in before if before[eid] != now_tags.get(eid)]
    check("撤销成功，全部恢复原样",
          j["status"] == "done" and j["result"]["restored"] == covered_ex and j["result"]["bad"] == 0,
          json.dumps(j.get("result"), ensure_ascii=False) + " 差异客户: " + str(diff[:5]))
    check("撤销后企微里的标签确实回到执行前", not diff,
          str([(eid, before[eid], now_tags.get(eid)) for eid in diff[:2]]))
    check("撤销后不再显示撤销入口", not call("/api/report")[1]["rollback"]["available"])
    kept = [fu.get("remark_company") for fu in st.follows[KEEP_EID].values()]
    check("撤销读不到的备注公司名时，不动它（不当成空去清掉原值）",
          touched and kept == ["原有公司"], (touched, kept))

    section("名单匹配（脚本层）")
    rows_local = [["公司名", "分类"], ["测试公司0", "重点"], ["华泰证券", "重点"],
                  ["测试客户01", "观察"], ["测试客户", "观察"]]
    with (box / "数据" / "名单.csv").open("w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows(rows_local)
    with (box / "数据" / "名单_gbk.csv").open("w", encoding="gbk", newline="") as f:
        csv.writer(f).writerows(rows_local)
    write_xlsx(box / "数据" / "名单.xlsx", rows_local)
    ml = box / "代码" / "wecom-crm" / "scripts" / "match_local.py"
    p = sh(box, ml, "--contacts", "数据/contacts.csv", "--local", "数据/名单.csv", "--batch",
           "--key-col", "公司名", "--tag-col", "分类", "--out", "数据/plan_match.csv")
    check("公司名精确匹配 + 昵称完全相同才算可信",
          p.returncode == 0 and "可信匹配，去重后影响企微客户 7 个" in p.stdout, p.stdout[-200:] + p.stderr[-200:])
    pend = list(csv.DictReader((box / "数据" / "plan_match_待确认.csv").open(encoding="utf-8-sig", newline="")))
    check("只在昵称里像的单独进「待确认」，不进计划",
          "没有进计划" in p.stdout and len(pend) == 1 and pend[0]["客户昵称"].startswith("测试客户")
          and pend[0]["匹配方式"] == "昵称包含", len(pend))
    check("公司名不会误匹配到不相干的昵称上", "未匹配: 1" in p.stdout)
    m = list(csv.DictReader((box / "数据" / "plan_match.csv").open(encoding="utf-8-sig", newline="")))
    check("计划里带匹配方式和来源行，能审计",
          len(m) == 7 and all(x["匹配方式"] and x["来源行"] for x in m))
    p = sh(box, ml, "--contacts", "数据/contacts.csv", "--local", "数据/名单_gbk.csv", "--batch",
           "--key-col", "公司名", "--tag-col", "分类", "--out", "数据/t_match.csv")
    check("Excel 默认导出的 GBK 编码能读", p.returncode == 0, p.stderr[-160:])
    p = sh(box, ml, "--contacts", "数据/contacts.csv", "--local", "数据/名单.xlsx", "--batch",
           "--key-col", "公司名", "--tag-col", "分类", "--out", "数据/t_match.csv")
    check("直接读 .xlsx，不用先另存为 CSV", p.returncode == 0
          and "可信匹配，去重后影响企微客户 7 个" in p.stdout, p.stderr[-160:])
    p = sh(box, ml, "--contacts", "数据/contacts.csv", "--local", "数据/名单.csv", stdin=subprocess.DEVNULL)
    check("后台运行缺参数时以失败退出，不会假装成功", p.returncode == 2)

    section("只读查询（脚本层）")
    rd = box / "代码" / "wecom-crm" / "scripts" / "wecom_read.py"

    def rj(*args):
        p = sh(box, rd, *args, "--json")
        try:
            return p, json.loads(p.stdout)
        except Exception:
            return p, None

    p, d = rj("tags")
    check("只读：企业标签库",
          p.returncode == 0 and d and d.get("total_groups") >= 1
          and any(t["name"] == "A股" for g in d["groups"] for t in g["tags"])
          and any(g["name"] == "客户" for g in d["groups"]), (p.stdout + p.stderr)[-200:])
    p, d = rj("members")
    check("只读：员工姓名、部门、职位",
          p.returncode == 0 and d and len(d["members"]) == 4
          and any(m["name"] == "李四" and "销售部" in m["departments"] and m["position"] == "经理"
                  for m in d["members"]), (p.stdout + p.stderr)[-200:])
    p2 = sh(box, rd, "members")
    check("只读：员工办公电话不进输出", p2.returncode == 0 and "021-5555" not in p2.stdout, p2.stdout[-200:])
    p, d = rj("groups")
    check("只读：客户群列表与外部客户去重统计",
          p.returncode == 0 and d and d.get("total") == 3 and d.get("external_unique") == 5
          and any(g["name"] == "测试群A" and g["owner"] == "张三" and g["members"] == 4 and g["external"] == 3
                  for g in d["groups"]), (p.stdout + p.stderr)[-300:])
    p, d = rj("groups", "--chat-id", "wr_group_1")
    check("只读：单个群的成员（外部客户带名字）",
          p.returncode == 0 and d and d.get("name") == "测试群A"
          and sorted(x.get("name", "") for x in d["external"]) == ["测试客户00", "测试客户01", "测试客户02"],
          (p.stdout + p.stderr)[-300:])
    p, d = rj("unassigned")
    check("只读：离职未分配客户",
          p.returncode == 0 and d and d.get("total") == 3
          and sum(1 for x in d["items"] if x.get("handover") == "李四") == 2, (p.stdout + p.stderr)[-300:])
    p, d = rj("transfer", "--customer", "wo_test_0001")
    check("只读：查继承结果（要传客户ID）",
          p.returncode == 0 and d and d.get("total") == 1
          and d["items"][0].get("from") == "李四" and d["items"][0].get("to") == "王五",
          (p.stdout + p.stderr)[-300:])
    p = sh(box, rd, "transfer")
    check("只读：查继承结果不带客户ID时明确报错", p.returncode == 2 and "external_userid" in (p.stderr + p.stdout),
          (p.stdout + p.stderr)[-200:])
    p, d = rj("send-list")
    check("只读：历史群发列表", p.returncode == 0 and d and d.get("total") == 1
          and d["items"][0].get("msgid") == "msg_001", (p.stdout + p.stderr)[-300:])
    p, d = rj("send-result", "--msgid", "msg_001")
    check("只读：群发成员执行情况与发送明细",
          p.returncode == 0 and d and len(d.get("tasks")) == 2
          and any(x["name"] == "张三" and x["status_text"] == "已发送" for x in d["tasks"])
          and any(x["name"] == "李四" and x["status_text"] == "未发送" for x in d["tasks"])
          and d.get("sends", {}).get("zhangsan", [{}])[0].get("status_text") == "已发送",
          (p.stdout + p.stderr)[-400:])
    p, d = rj("moments", "--days", "7")
    check("只读：客户朋友圈列表", p.returncode == 0 and d and d.get("total") == 2
          and any(x.get("creator") == "张三" for x in d["items"]), (p.stdout + p.stderr)[-300:])
    p, d = rj("moment-strategies")
    check("只读：朋友圈策略列表", p.returncode == 0 and d and d.get("total") == 1
          and d["items"][0].get("strategy_name") == "测试策略", (p.stdout + p.stderr)[-300:])
    p, d = rj("contact-ways")
    check("只读：渠道活码列表", p.returncode == 0 and d and d.get("total") == 1
          and d["items"][0].get("remark") == "测试活码", (p.stdout + p.stderr)[-300:])
    p, d = rj("behavior", "--days", "7")
    check("只读：员工行为数据按员工汇总",
          p.returncode == 0 and d and any(u["name"] == "张三" and u["chat_cnt"] == 10 and u["message_cnt"] == 24
                                          for u in d.get("users", [])), (p.stdout + p.stderr)[-400:])
    p = sh(box, rd, "behavior", "--days", "30")
    check("只读：行为数据跨度到 30 天被拦下并说明原因",
          p.returncode == 2 and "29" in (p.stdout + p.stderr), (p.stdout + p.stderr)[-200:])
    p, d = rj("agent", "--agentid", "1000023")
    check("只读：应用信息（agentid）", p.returncode == 0 and d and d.get("name") == "测试应用",
          (p.stdout + p.stderr)[-300:])
    p = sh(box, rd, "agent")
    check("只读：没有 agentid 时说清去哪拿", p.returncode == 2 and "agentid" in (p.stdout + p.stderr).lower(),
          (p.stdout + p.stderr)[-200:])
    # 只读脚本绝不能把 Secret 打出来
    allout = ""
    for a in (("tags",), ("members",), ("groups",), ("unassigned",), ("send-list",),
              ("send-result", "--msgid", "msg_001"), ("moments",), ("contact-ways",), ("behavior",)):
        allout += sh(box, rd, *a).stdout
    check("只读：任何输出都不含 Secret", mock_wecom.SECRET not in allout, allout[:200])

    section("写能力与确认单")
    cs = box / "代码" / "wecom-crm" / "app" / "console.py"

    def wj(*args):
        p = sh(box, cs, *args)
        try:
            return p, json.loads(p.stdout)
        except Exception:
            return p, None

    def ticket(kind, data, note=""):
        args = ["write-ask", kind, "--data", json.dumps(data, ensure_ascii=False)]
        if note:
            args += ["--note", note]
        return wj(*args)

    def run_ticket(kind, data, note=""):
        p, d = ticket(kind, data, note)
        if p.returncode != 0 or not d:
            return p, d, None
        call("/api/writes/confirm", {"id": d["id"], "confirm": "yes"})
        return p, d, wait_job()

    def ticket_state(tid):
        _, w = call("/api/writes")
        return next((x for x in w.get("tickets", []) if x["id"] == tid), None)

    # 生成确认单本身不碰企微
    n0 = st.calls.get("mark_tag", 0)
    p, d = ticket("mark_tag", {"userid": "zhangsan", "external_userid": "wo_test_0002",
                               "add_tag": ["et_a"]}, "给测试客户02打上 A股")
    check("确认单：能生成，且生成时不调用企微写接口",
          p.returncode == 0 and d and d.get("id") and st.calls.get("mark_tag", 0) == n0,
          (p.stdout + p.stderr)[-300:])
    tid = d["id"] if d else ""
    t0 = ticket_state(tid)
    check("确认单：出现在待确认列表，带人话说明",
          bool(t0) and t0["status"] == "pending" and t0["title"] and t0.get("lines")
          and "测试客户02" in " ".join(t0["lines"]), t0)
    check("确认单：没点确认前，企微里什么也没变",
          all(not any(x["tag_id"] == "et_a" for x in fu["tags"])
              for fu in st.follows["wo_test_0002"].values())
          and st.calls.get("mark_tag", 0) == n0)
    check("确认单：不传 confirm=yes 不放行",
          call("/api/writes/confirm", {"id": tid})[0] == 400)
    check("确认单：没令牌不能确认",
          call("/api/writes/confirm", {"id": tid, "confirm": "yes"}, token=None)[0] == 401)
    s, r = call("/api/writes/confirm", {"id": tid, "confirm": "yes"})
    j = wait_job()
    check("确认单：点确认后才执行，并成功", s == 200 and j["status"] == "done", (j.get("msg"), r))
    t1 = ticket_state(tid)
    check("确认单：执行后状态为完成，留下结果说明",
          bool(t1) and t1["status"] == "done" and t1.get("result_lines"), t1)
    check("确认单：写入真的生效（客户打上了 A股）",
          any(x["tag_id"] == "et_a" for x in st.follows["wo_test_0002"]["zhangsan"]["tags"]))

    # 取消
    p, d2 = ticket("remark", {"userid": "zhangsan", "external_userid": "wo_test_0002",
                              "remark": "不该写入"})
    s, _ = call("/api/writes/cancel", {"id": d2["id"]})
    check("确认单：取消后不会执行",
          s == 200 and ticket_state(d2["id"])["status"] == "cancelled"
          and st.follows["wo_test_0002"]["zhangsan"].get("remark", "") != "不该写入")
    check("确认单：取消过的确认单不能再确认",
          call("/api/writes/confirm", {"id": d2["id"], "confirm": "yes"})[0] == 400)

    # 过期
    p, d3 = ticket("remark", {"userid": "zhangsan", "external_userid": "wo_test_0002",
                              "remark": "过期测试"})
    wf = box / "数据" / ".wecom_writes.json"
    raw = json.loads(wf.read_text(encoding="utf-8"))
    for x in raw["tickets"]:
        if x["id"] == d3["id"]:
            x["created_ts"] = time.time() - 3600 * 24
    wf.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    s, r = call("/api/writes/confirm", {"id": d3["id"], "confirm": "yes"})
    check("确认单：过期的不执行，要求重新生成", s == 400 and "过期" in r.get("error", ""), r)

    # 写能力 1：企业标签 建 / 改 / 删
    p, d, j = run_ticket("tag_create", {"group_name": "确认单测试组", "tags": ["临时A", "临时B"]})
    g = next((x for x in st.groups if x["group_name"] == "确认单测试组"), None)
    check("写能力：建企业标签（确认单）",
          bool(j) and j["status"] == "done" and g and len(g["tag"]) == 2,
          (p.stdout + p.stderr)[-300:])
    tid_new = g["tag"][0]["id"] if g and g["tag"] else ""
    p, d, j = run_ticket("tag_edit", {"id": tid_new, "name": "临时A改"})
    check("写能力：改企业标签名（确认单）",
          bool(j) and j["status"] == "done" and g and g["tag"][0]["name"] == "临时A改",
          (p.stdout + p.stderr)[-300:])
    p, d, j = run_ticket("tag_delete", {"tag_id": [tid_new]})
    check("写能力：删企业标签（确认单）",
          bool(j) and j["status"] == "done" and g and all(t["id"] != tid_new for t in g["tag"]),
          (p.stdout + p.stderr)[-300:])

    # 写能力 2：打标签 / 移除标签
    p, d, j = run_ticket("mark_tag", {"userid": "zhangsan", "external_userid": "wo_test_0003",
                                      "add_tag": ["et_a"]})
    check("写能力：给客户打标签（确认单）",
          bool(j) and j["status"] == "done"
          and any(x["tag_id"] == "et_a" for x in st.follows["wo_test_0003"]["zhangsan"]["tags"]))
    p, d, j = run_ticket("mark_tag", {"userid": "zhangsan", "external_userid": "wo_test_0003",
                                      "remove_tag": ["et_a"]})
    check("写能力：移除客户标签（确认单）",
          bool(j) and j["status"] == "done"
          and not any(x["tag_id"] == "et_a" for x in st.follows["wo_test_0003"]["zhangsan"]["tags"]))

    # 写能力 3：改备注 / 描述
    p, d, j = run_ticket("remark", {"userid": "zhangsan", "external_userid": "wo_test_0003",
                                    "remark": "重点客户", "description": "确认单写入"})
    fu = st.follows["wo_test_0003"]["zhangsan"]
    check("写能力：改备注 / 描述（确认单）",
          bool(j) and j["status"] == "done" and fu.get("remark") == "重点客户"
          and fu.get("description") == "确认单写入")

    # 写能力 4：在职继承（客户 + 客户群）
    p, d, j = run_ticket("transfer_customer", {"handover_userid": "zhangsan", "takeover_userid": "lisi",
                                               "external_userid": ["wo_test_0004"]})
    check("写能力：在职继承客户（确认单）",
          bool(j) and j["status"] == "done" and "lisi" in st.follows["wo_test_0004"]
          and "zhangsan" not in st.follows["wo_test_0004"], (p.stdout + p.stderr)[-300:])
    p, d, j = run_ticket("transfer_group_chat", {"handover_userid": "wangwu", "takeover_userid": "zhangsan",
                                                 "chat_id_list": ["wr_group_3"]})
    grp = next(x for x in st.chat_groups if x["chat_id"] == "wr_group_3")
    check("写能力：在职继承客户群（确认单）",
          bool(j) and j["status"] == "done" and grp["owner"] == "zhangsan",
          (p.stdout + p.stderr)[-300:])

    # 写能力 5 / 6：群发消息、取消群发
    p, d, j = run_ticket("send_group_msg", {"external_userid": ["wo_test_0000"], "sender": "zhangsan",
                                            "text": {"content": "确认单测试群发"}})
    new_msg = next((m for m in st.group_msgs if m.get("content") == "确认单测试群发"), None)
    check("写能力：建客户群发任务（确认单）",
          bool(j) and j["status"] == "done" and new_msg, (p.stdout + p.stderr)[-300:])
    if new_msg:
        p, d, j = run_ticket("cancel_groupmsg", {"msgid": new_msg["msgid"]})
        check("写能力：取消群发（确认单）",
              bool(j) and j["status"] == "done" and new_msg["msgid"] in st.cancelled,
              (p.stdout + p.stderr)[-300:])

    # 写能力 7：朋友圈群发 + 查任务结果（只读）
    p, d, j = run_ticket("add_moment_task", {
        "text": {"content": "确认单朋友圈"},
        "visible_range": {"sender_list": {"user_list": ["zhangsan"]}}})
    check("写能力：建朋友圈群发任务（确认单）",
          bool(j) and j["status"] == "done" and len(st.moment_jobs) == 1,
          (p.stdout + p.stderr)[-300:])
    p, d = rj("moment-result", "--jobid", "job_1")
    check("只读：查朋友圈任务结果",
          p.returncode == 0 and d and d.get("status") == 1 and d.get("moment_id") == "mo_new",
          (p.stdout + p.stderr)[-300:])

    # 写能力 8：渠道活码 建 / 改 / 删
    p, d, j = run_ticket("add_contact_way", {"type": 1, "scene": 2, "remark": "确认单活码",
                                             "state": "渠道B", "user": ["zhangsan"], "skip_verify": True})
    cw = next((x for x in st.contact_ways if x.get("remark") == "确认单活码"), None)
    check("写能力：建渠道活码（确认单）",
          bool(j) and j["status"] == "done" and cw, (p.stdout + p.stderr)[-300:])
    if cw:
        p, d, j = run_ticket("update_contact_way", {"config_id": cw["config_id"], "remark": "确认单活码改"})
        check("写能力：改渠道活码（确认单）",
              bool(j) and j["status"] == "done" and cw["remark"] == "确认单活码改",
              (p.stdout + p.stderr)[-300:])
        p, d, j = run_ticket("del_contact_way", {"config_id": cw["config_id"]})
        check("写能力：删渠道活码（确认单）",
              bool(j) and j["status"] == "done"
              and all(x["config_id"] != cw["config_id"] for x in st.contact_ways),
              (p.stdout + p.stderr)[-300:])

    # 写能力 9：群欢迎语 建 / 改 / 删
    p, d, j = run_ticket("group_welcome_add", {"text": {"content": "欢迎入群"}})
    gw = st.welcome_templates[0] if st.welcome_templates else None
    check("写能力：建群欢迎语（确认单）",
          bool(j) and j["status"] == "done" and gw and gw["text"]["content"] == "欢迎入群",
          (p.stdout + p.stderr)[-300:])
    if gw:
        p, d, j = run_ticket("group_welcome_edit", {"template_id": gw["template_id"],
                                                    "text": {"content": "欢迎入群改"}})
        check("写能力：改群欢迎语（确认单）",
              bool(j) and j["status"] == "done" and gw["text"]["content"] == "欢迎入群改",
              (p.stdout + p.stderr)[-300:])
        p, d, j = run_ticket("group_welcome_del", {"template_id": gw["template_id"]})
        check("写能力：删群欢迎语（确认单）",
              bool(j) and j["status"] == "done" and not st.welcome_templates,
              (p.stdout + p.stderr)[-300:])

    # 失败要如实记
    p, d, j = run_ticket("mark_tag", {"userid": "zhangsan", "external_userid": "wo_test_0003",
                                      "add_tag": ["et_nope"]})
    tf = ticket_state(d["id"]) if d else None
    check("确认单：写入失败时如实记为失败并说明原因",
          bool(j) and j["status"] == "failed" and tf and tf["status"] == "failed" and tf.get("error"),
          (j, tf))

    # 非法输入
    p, _ = wj("write-ask", "no_such_kind", "--data", "{}")
    check("确认单：不认识的写操作被拒", p.returncode == 2)
    p, _ = wj("write-ask", "transfer_customer", "--data",
              json.dumps({"handover_userid": "zhangsan"}))
    check("确认单：缺必填字段被拒并说清缺什么",
          p.returncode == 2 and "takeover_userid" in (p.stderr + p.stdout),
          (p.stdout + p.stderr)[-200:])
    p, _ = wj("write-ask", "remark", "--data",
              json.dumps({"userid": "zhangsan", "external_userid": "wo_test_0003", "remark": "x" * 21}))
    check("确认单：备注超过 20 字在生成确认单时就被拦下",
          p.returncode == 2 and "20" in (p.stderr + p.stdout), (p.stdout + p.stderr)[-200:])
    check("确认单：确认单里不回传 Secret",
          all(mock_wecom.SECRET not in json.dumps(x, ensure_ascii=False)
              for x in call("/api/writes")[1].get("tickets", [])))

    # 护栏：AI 不能自己确认写操作
    guard = box / "代码" / "wecom-crm" / "hooks" / "guard.py"

    def hook_tool(tool, inp):
        payload = json.dumps({"hook_event_name": "PreToolUse", "tool_name": tool,
                              "tool_input": inp, "cwd": str(box)})
        r = subprocess.run([sys.executable, str(guard)], input=payload, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", env=ENV)
        return r.stdout

    def hook(cmd):
        return hook_tool("Bash", {"command": cmd})

    def hook_reason(out):
        try:
            return json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"]
        except Exception:
            return ""

    out = hook('curl -X POST http://127.0.0.1:8765/api/writes/confirm -H "X-Token: x" -d "{}"')
    check("护栏：AI 直接调确认接口会被拦", "deny" in out, out[:200])
    out = hook('python -c "import console; console.task_write_ticket(\'x\')"')
    check("护栏：AI 直接调写入函数会被拦", "deny" in out, out[:200])
    out = hook('python app/console.py write-ask remark --data "{}"')
    check("护栏：生成确认单（还没写）不拦", out.strip() == "", out[:200])
    out = hook('node -e "fetch(\'http://127.0.0.1:8765/api/run\', {method: \'POST\'})"')
    check("护栏：node -e 里发请求调写入接口也会被拦", "deny" in out, out[:200])
    out = hook("node -e \"fetch('https://qyapi.weixin.qq.com/cgi-bin/gettoken')\"")
    check("护栏：node -e 里直连企业微信接口也会被拦", "deny" in out, out[:200])
    tokfile = box / "数据" / ".console.json"
    tokfile.write_text('{"port": 1, "token": "abc"}', encoding="utf-8")
    out = hook("cat 数据/.console.json")
    check("护栏：cat 控制台令牌文件会被拦", "deny" in out and "令牌" in hook_reason(out), out[:200])
    out = hook_tool("Read", {"file_path": str(tokfile)})
    check("护栏：Read 控制台令牌文件会被拦", "deny" in out and "令牌" in hook_reason(out), out[:200])
    tokfile.unlink()
    tmpcsv = box / "数据" / "导出名单.csv.tmp"
    tmpcsv.write_text("客户昵称,手机号\n测试,13800000000\n", encoding="utf-8")
    out = hook("cat 数据/导出名单.csv.tmp")
    check("护栏：cat 带手机号的 .csv.tmp 临时文件会被拦", "deny" in out, out[:200])
    tmpcsv.unlink()

    section("收尾")
    (box / "数据" / "logs").mkdir(exist_ok=True)
    (box / "数据" / "logs" / "运行中.json").write_text(json.dumps(
        {"kind": "full", "at": "2026-01-01 00:00:00", "pid": 999999}), encoding="utf-8")
    mod.INTERRUPTED.clear()
    mod.load_interrupted()
    check("控制台被关掉后重启，会提示上次没跑完", call("/api/state")[1]["summary"]["interrupted"] is not None)
    _, stt = call("/api/state")
    check("进度停在成果阶段", stt["summary"]["stage"] == "report")
    check("任何接口都没回传 Secret", all(mock_wecom.SECRET not in b for b in BODIES))
    html = urllib.request.urlopen(BASE + "/", timeout=10).read().decode("utf-8")
    check("网页包含体验三件套节点（三关预演、实时流水、省时卡）",
          'id="gates"' in html and 'id="run-live"' in html and 'id="r-save"' in html)
    check("网页有确认单页", 'id="v-confirm"' in html and 'id="writes"' in html and 'data-v="confirm"' in html)
    check("网页有品牌页脚（品牌 + GitHub 引导）",
          'class="pfoot"' in html and 'id="pf-star"' in html and '点个 Star' in html and 'id="pf-issues"' in html)
    check("品牌名进了页面和接口（ikev企微客户标签助手）", "ikev企微客户标签助手" in html and stt.get("brand", {}).get("product") == "ikev企微客户标签助手")
    check("网页不加载任何外部资源",
          not re.search(r'<script[^>]+src=|<link[^>]+href=|@import|<img[^>]+src="http', html))
    check("网页不含 emoji", not re.search(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", html))
    check("连接页不放常见问题清单和长说明（手把手引导在对话里）",
          "卡住了？" not in html and "<img" not in html and "data-where" not in html)

    srv.shutdown()
    mock.shutdown()


def main():
    global SHOTS, ENV
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", default="", help="截图输出目录")
    ap.add_argument("--keep", action="store_true", help="保留临时目录，便于排查")
    args = ap.parse_args()
    SHOTS = str(Path(args.shots).resolve()) if args.shots else None   # 必须先转绝对路径
    ENV = dict(os.environ, PYTHONIOENCODING="utf-8")

    real = DATA / "contacts.csv"
    before = (real.stat().st_mtime_ns, real.stat().st_size) if real.exists() else None
    box = make_sandbox()
    t0 = time.time()
    try:
        run(box)
    finally:
        if not args.keep:
            shutil.rmtree(box, ignore_errors=True)
    after = (real.stat().st_mtime_ns, real.stat().st_size) if real.exists() else None
    check("真实客户数据没被碰过", before == after)

    passed = sum(1 for x in RESULTS if x["ok"])
    print(f"\n{passed}/{len(RESULTS)} 项通过，用时 {time.time() - t0:.1f} 秒")
    out = DATA / "_test" / "e2e_result.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps({"passed": passed, "total": len(RESULTS), "seconds": round(time.time() - t0, 1),
                               "results": RESULTS}, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
