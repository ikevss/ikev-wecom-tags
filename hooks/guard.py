#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本插件的两条硬约束，在 AI 每次动工具之前检查。

1. 手机号不进对话：客户名单、审核清单这类带手机号的文件，AI 不许直接读出来。
2. 写操作不许 AI 自己发起：往企业微信写东西（建标签、打标签、改备注、撤销）
   只能由用户在本机网页上点确认。AI 在命令行里发起的一律拦下。

这是护栏，不是安全边界：它拦的是常规写法（直接读文件、跑 apply --yes、curl 调接口），
绕过去的方法有的是，用户自己也始终有权限绕过。规则同时写在 skills/ 里，两处一致。

输入：Claude Code 从标准输入给一段 JSON（PreToolUse 事件）。
输出：要拦就打印一行 JSON（permissionDecision=deny）；不拦就什么都不打印，退出码 0。
自己出的任何错都吞掉、以退出码 0 结束——护栏坏了不该让整个会话卡住。
"""
import json
import os
import re
import sys

# 表头里出现这些词，就认为这个 CSV 带手机号
PHONE_COL = re.compile(r"手机号|mobile|phone", re.I)
# 名字命中就算敏感（xlsx 读不了表头，靠名字）
SENSITIVE_NAME = re.compile(r"contacts\.csv|审核清单", re.I)
# 会把文件内容打印到屏幕上的命令
DISPLAY_CMDS = re.compile(
    r"(?:^|[|;&(]\s*)(cat|head|tail|grep|egrep|fgrep|awk|sed|cut|less|more|type|strings"
    r"|Get-Content|Select-String)\b", re.I)
# 命令里像文件路径的片段
FILE_LIKE = re.compile(r"[^\s\"'|;&()<>]+\.(?:csv|xlsx)\b", re.I)
# 在命令行里发 HTTP 请求的迹象
HTTP_CLIENT = re.compile(r"curl|wget|Invoke-Web|Invoke-Rest|urllib|requests\.|http\.client", re.I)

# 往企业微信写：这些只有本机控制台（用户点确认后）才会跑，AI 不许自己跑
WRITE = [
    (re.compile(r"wecom_contacts\.py\b[^\n]*\bapply\b[^\n]*--yes"),
     "执行打标签 / 改备注", False),
    (re.compile(r"/api/(?:run|rollback|create_tags|writes/confirm)\b"),
     "调用本机控制台的写入接口", True),
    (re.compile(r"qyapi\.weixin\.qq\.com"),
     "直连企业微信接口", True),
    (re.compile(r"\btask_(?:run|rollback|create_tags|write_ticket)\s*\("),
     "直接调用写入函数", False),
]

# 「直接调用写入函数」只拦 python -c / python << 这样的当场执行，grep 源码里的函数名不算
INLINE_PY = re.compile(r"(?:\bpython[0-9.]*|\bpy)\s+(?:-c\b|<<)", re.I)

WHY_WRITE = ("这一步会往企业微信写数据，AI 不能自己发起。请让用户在本机网页上点确认"
             "（建标签 / 试跑 / 全部执行 / 撤销 / 确认单）。要预演就用不带 --yes 的 dry-run。"
             "生成确认单（console.py write-ask）不算写，可以调。")
WHY_PHONE = ("这个文件里有客户手机号，不能直接读进对话。要统计或抽样，用本机控制台的只读接口"
             "（/api/overview、/api/plan/rows，都不含手机号）；要匹配名单，跑 match_local.py / "
             "plan_rule.py（它们自己读文件，不会把手机号打印出来）。")


def deny(reason):
    sys.stdout.write(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }}))   # 默认只输出 ASCII，不管控制台是什么编码都不会乱
    sys.exit(0)


def is_sensitive(path):
    """这个文件会不会把手机号带进对话。只看表头，不读全文。"""
    try:
        if not os.path.isfile(path):
            return False
        name = os.path.basename(path)
        if SENSITIVE_NAME.search(name):
            return True
        if not name.lower().endswith(".csv"):
            return False
        with open(path, "rb") as f:
            head = f.read(4096)
        text = head.decode("utf-8-sig", "ignore") or head.decode("gb18030", "ignore")
        first = text.splitlines()[0] if text else ""
        return bool(PHONE_COL.search(first))
    except OSError:
        return False


def dir_has_sensitive(path):
    try:
        names = os.listdir(path)
    except OSError:
        return False
    return any(is_sensitive(os.path.join(path, n)) for n in names
               if n.lower().endswith((".csv", ".xlsx")))


def check_phone(tool, inp, cwd):
    def full(p):
        return p if os.path.isabs(p) else os.path.join(cwd, p)

    if tool in ("Read", "Grep"):
        p = inp.get("file_path") or inp.get("path") or ""
        if not p:
            return False
        p = full(p)
        if os.path.isdir(p):
            # 在目录里搜内容，可能把带手机号的那几行搜出来；只报文件名是安全的
            return dir_has_sensitive(p) and inp.get("output_mode", "files_with_matches") != "files_with_matches"
        return is_sensitive(p)
    cmd = inp.get("command") or ""
    if not DISPLAY_CMDS.search(cmd):
        return False
    return any(is_sensitive(full(m)) for m in FILE_LIKE.findall(cmd))


def check_write(tool, inp):
    if tool not in ("Bash", "PowerShell"):
        return ""
    cmd = inp.get("command") or ""
    for pat, what, need_http in WRITE:
        if not pat.search(cmd):
            continue
        if need_http and not HTTP_CLIENT.search(cmd):
            continue   # 只是 grep 源码里的路径名，不是真的发请求
        if what == "直接调用写入函数" and not INLINE_PY.search(cmd):
            continue
        return what
    return ""


def main():
    # 按 UTF-8 读：Windows 上 Python 默认用 GBK 读管道，中文路径会乱码，护栏就漏放了
    raw = sys.stdin.buffer.read()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("gb18030", "replace")   # 个别 Windows 宿主按系统编码发 JSON
    data = json.loads(text)
    if not raw.strip():
        return
    if data.get("hook_event_name") not in (None, "PreToolUse"):
        return
    tool = data.get("tool_name") or ""
    inp = data.get("tool_input") or {}
    cwd = data.get("cwd") or os.getcwd()

    what = check_write(tool, inp)
    if what:
        deny("【写操作被拦下：" + what + "】" + WHY_WRITE)
    if check_phone(tool, inp, cwd):
        deny("【手机号保护】" + WHY_PHONE)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass   # 护栏自己坏了就放行，不要卡住会话
