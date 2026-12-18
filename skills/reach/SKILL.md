---
name: reach
description: 管企业微信客户群发消息与客户朋友圈。用户说到「群发」「给客户发消息」「群发结果」「撤回群发」「历史群发」「朋友圈」「发朋友圈」「朋友圈策略」「欢迎语」时用。
---

# 群发、朋友圈

> **路径说明（任何 Agent 通用）**：下文命令里的 `${CLAUDE_PLUGIN_ROOT}` 指本技能包根目录（含 `skills/`、`app/`、`scripts/` 的文件夹）。Claude Code 会自动替换；其他 Agent 请把它换成本仓库的绝对路径再执行——本文件在 `<根目录>/skills/<技能名>/SKILL.md`，往上两级就是根目录；用 `python scripts/install_skills.py --target <技能目录>` 安装的副本里，已经写好了绝对路径。

管客户群发消息的建任务与查结果，以及客户朋友圈的读取规则。

## 现在能做 / 还不能做

| 能力 | 状态 | 说明 |
|---|---|---|
| 建客户群发任务 | 已实现 | 确认单 `send_group_msg`：`{"external_userid": [...], "sender": "员工ID", "text": {"content": "..."}}`（或 `tag_filter`）；**只建任务**，员工要在客户端点确认才发 |
| 查群发发送结果 / 成员执行情况 | 已实现 | `python "${CLAUDE_PLUGIN_ROOT}/scripts/wecom_read.py" send-result --msgid <群发ID> --json`（只读；同时给出每位成员发没发、发给谁成没成） |
| 撤回群发 | 已实现 | 确认单 `cancel_groupmsg`：`{"msgid": "..."}`；**只能停止还在发送中的群发**，已发给客户的撤不回 |
| 查历史群发列表 | 已实现 | `python "${CLAUDE_PLUGIN_ROOT}/scripts/wecom_read.py" send-list --days 30 --json`（只读；时间跨度最多 30 天；`--chat-type single` 客户 / `group` 客户群） |
| 读客户朋友圈列表 | 已实现 | `python "${CLAUDE_PLUGIN_ROOT}/scripts/wecom_read.py" moments --days 7 --json`（只读；必须给时间范围） |
| 读朋友圈策略 | 已实现 | `python "${CLAUDE_PLUGIN_ROOT}/scripts/wecom_read.py" moment-strategies --json`（只读） |
| 建朋友圈群发任务 | 已实现 | 确认单 `add_moment_task`：`{"text": {"content": "..."}, "visible_range": {"sender_list": {"user_list": [...]}}}`；返回 `jobid` |
| 查朋友圈任务结果 | 已实现 | `python "${CLAUDE_PLUGIN_ROOT}/scripts/wecom_read.py" moment-result --jobid <jobid> --json`（只读；拿到 `moment_id`） |
| 个人欢迎语 | 未实现 | `send_welcome_msg` 要的 `welcome_code` 只在「添加企业客户」回调事件里有、20 秒内有效；本产品不接回调，做不了 |

标「未实现」的：这个版本没有工具，不要现写脚本冒充产品能力。用户要做，先告诉他这是临时方案。

## 写操作（确认单）怎么用（AI 看）

除 organize 的「建标签 → 试跑 → 全量 → 撤销」主链路外，其余写操作一律走**确认单**，两步：

1. 生成确认单（只落盘，不碰企微）：
   `python "${CLAUDE_PLUGIN_ROOT}/app/console.py" write-ask <类型> --data '<JSON>' --note '给用户看的一句话'`
   返回 `id`、`title`、`lines`（确认单上显示的内容）。控制台在跑会自动打开网页「确认单」页。
2. 告诉用户去网页「确认单」页看一眼，点「确认执行」或「取消」。**你不要代点，也不许自己调 `/api/writes/confirm`。**
3. 用户点了之后，用 `python "${CLAUDE_PLUGIN_ROOT}/app/console.py" writes` 看结果。确认单 30 分钟内有效。

本技能能用的类型：`send_group_msg`、`cancel_groupmsg`、`add_moment_task`。
群欢迎语素材在 groups 技能；个人欢迎语做不了（见上）。

## 只读查询怎么用（AI 看）

- 全部走 `scripts/wecom_read.py`，只读，不建、不改、不删、不发。加 `--json` 给 AI 读。
- 群发结果的状态文字：成员任务 `0 未发送 / 2 已发送`；单个客户的发送结果 `0 未发送 / 1 已发送 / 2 客户已不是好友 / 3 客户已收到其他群发`。状态数字没见过的，原文写「未知状态 N」，不要猜含义。
- 历史群发列表一次最多查 30 天（跨度超过 1 个月企微拒绝），--days 超过 30 脚本会直接拦下。
- 朋友圈列表必须给起止时间，不给企微报 600018；脚本默认查最近 7 天。

## 实战验证过的坑

- `externalcontact/add_msg_template` 只建任务，不会直接发出去，成员必须在企业微信客户端点确认才发送，自带一道人工闸。
- 群发不支持按个人标签筛选：`tag_filter` 只认企业标签 tag_id；指定 `external_userid` 列表（最多 1 万）后 `tag_filter` 就不生效，两者互斥。
- 群发文案不支持插入昵称变量，只能是统一一句话；`text.content` 纯文本最多 4000 字节，最多同时 9 个附件。
- 频次上限是每客户每月「当月天数」条，且只推给最后跟该客户聊过天的成员；上限可在企业微信客户端「群发助手 → 设置群发规则」里调成每周 7 条或每天 1 条。
- 发送成员必须在自建应用可见范围内。
- 查结果 `get_groupmsg_send_result` 必须 POST body 且同时带 `msgid` + `userid` + `limit`：参数放 query 报 `41046 missing group msg id`，只带 msgid 报 `40003 invalid userid`。
- 群群发没有 `add_groupmsg_template`（404），要走 `add_msg_template` + `chat_type=group`。
- `get_moment_list` 必须传 `start_time` / `end_time` / `limit`，不传时间报 `600018 invalid start endtime`；`get_moment_task_result` 的参数名是 `jobid` 不是 `moment_id`（传错报 `41026 jobid missing`）。
- 朋友圈策略列表是 `moment_strategy/list`，不是 `moment_strategy/get`（后者要 `strategy_id`）。
- 状态码 `send_list[].status=1`、`task_list[].status=2` 的官方含义未查证（未验证）。

## 接口对照（AI 自己看，用户不关心）

| 能力 | 接口 | 读/写 | 验证情况 |
|---|---|---|---|
| 建群发任务 | `externalcontact/add_msg_template` | 写 | 实测跑通，2/2 发送成功 |
| 查群发发送结果 | `externalcontact/get_groupmsg_send_result` | 读 | 实测通过，POST body + `msgid` + `userid` + `limit` |
| 查成员执行情况 | `externalcontact/get_groupmsg_task` | 读 | 实测通过，POST body |
| 查群发任务列表 | `externalcontact/get_groupmsg_list_v2` | 读 | 实测返回 ok，列表为空 |
| 撤回群发 | `externalcontact/cancel_groupmsg_send` | 写 | 文档核对（2026-12-17）：body 只有 `msgid`；只能停止发送中的群发，已发给客户的撤不回 |
| 朋友圈列表 | `externalcontact/get_moment_list` | 读 | 实测通过 |
| 朋友圈策略列表 | `externalcontact/moment_strategy/list` | 读 | 实测返回空 |
| 建朋友圈群发 | `externalcontact/add_moment_task` | 写 | 文档核对：`text` / `attachments` / `visible_range`（sender_list + external_contact_list.tag_list）/ `start_time` / `end_time`；返回 `jobid` |
| 查朋友圈任务结果 | `externalcontact/get_moment_task_result` | 读 | 文档核对：GET，参数 `jobid`；返回 `status`、`result.moment_id`、`invalid_sender_list` |
| 个人欢迎语 | `externalcontact/send_welcome_msg` | 写 | 文档核对：要回调事件里的 `welcome_code`，20 秒内有效，本产品做不了 |
| 群欢迎语 | `externalcontact/group_welcome_template/add · edit · get · del` | 写 / 读 | 见 groups 技能 |

## 边界

- 资料里只实测过「指定 2 个客户 + 纯文本」的最小群发；附件、按标签筛选、群群发都没实测。
- 群发频次上限的实际触发没测过。
- 欢迎语整体未验证：个人欢迎语没找到路径，群欢迎语只确认路径存在（见 groups）。
- 会话内容存档是产品红线，不碰。
