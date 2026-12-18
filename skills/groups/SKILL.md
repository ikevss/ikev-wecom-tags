---
name: groups
description: 管企业微信客户群、离职未分配客户、在职继承。用户说到「客户群」「群里有哪些客户」「哪些客户在群里」「离职员工名下客户」「未分配」「认领」「继承」「转给谁」时用。
---

# 客户群、离职未分配、继承

> **路径说明（任何 Agent 通用）**：下文命令里的 `${CLAUDE_PLUGIN_ROOT}` 指本技能包根目录（含 `skills/`、`app/`、`scripts/` 的文件夹）。Claude Code 会自动替换；其他 Agent 请把它换成本仓库的绝对路径再执行——本文件在 `<根目录>/skills/<技能名>/SKILL.md`，往上两级就是根目录；用 `python scripts/install_skills.py --target <技能目录>` 安装的副本里，已经写好了绝对路径。

管客户群的读取、离职未分配客户的读取，以及客户继承的读接口规则。

## 现在能做 / 还不能做

| 能力 | 状态 | 说明 |
|---|---|---|
| 拉客户群列表 | 已实现 | `python "${CLAUDE_PLUGIN_ROOT}/scripts/wecom_read.py" groups --json`（只读；游标自动翻页，返回每个群的人数、群主、外部客户数） |
| 拉群成员 / 反查哪些客户在群里 | 已实现 | `python "${CLAUDE_PLUGIN_ROOT}/scripts/wecom_read.py" groups --chat-id <群ID> --json`（只读；外部客户带名字） |
| 离职未分配客户名单 | 已实现 | `python "${CLAUDE_PLUGIN_ROOT}/scripts/wecom_read.py" unassigned --json`（只读；页码自动翻页） |
| 认领离职未分配客户 | 未实现 | 资料里没有实测过认领接口 |
| 在职继承（把客户或客户群转给另一员工） | 已实现 | 确认单 `transfer_customer`（客户）/ `transfer_group_chat`（客户群）；目标员工必须由用户点名 |
| 查继承结果 | 已实现 | `python "${CLAUDE_PLUGIN_ROOT}/scripts/wecom_read.py" transfer --customer <客户ID> --json`（只读；**必须带客户ID**，不带会报错说明原因） |
| 群欢迎语 | 已实现 | 确认单 `group_welcome_add` / `group_welcome_edit` / `group_welcome_del`（入群欢迎语素材） |

标「未实现」的：这个版本没有工具，不要现写脚本冒充产品能力。用户要做，先告诉他这是临时方案。

## 写操作（确认单）怎么用（AI 看）

除 organize 的「建标签 → 试跑 → 全量 → 撤销」主链路外，其余写操作一律走**确认单**，两步：

1. 生成确认单（只落盘，不碰企微）：
   `python "${CLAUDE_PLUGIN_ROOT}/app/console.py" write-ask <类型> --data '<JSON>' --note '给用户看的一句话'`
   返回 `id`、`title`、`lines`（确认单上显示的内容）。控制台在跑会自动打开网页「确认单」页。
2. 告诉用户去网页「确认单」页看一眼，点「确认执行」或「取消」。**你不要代点，也不许自己调 `/api/writes/confirm`。**
3. 用户点了之后，用 `python "${CLAUDE_PLUGIN_ROOT}/app/console.py" writes` 看结果。确认单 30 分钟内有效。

本技能能用的类型：`transfer_customer`、`transfer_group_chat`、`group_welcome_add`、`group_welcome_edit`、`group_welcome_del`。

- `transfer_customer`：`{"handover_userid": "...", "takeover_userid": "...", "external_userid": ["..."], "transfer_success_msg": "可选"}`
- `transfer_group_chat`：`{"handover_userid": "...", "takeover_userid": "...", "chat_id_list": ["..."]}`
- `group_welcome_add`：`{"text": {"content": "..."}}`（可加 image / link / miniprogram / file / video）；返回 `template_id`
- `group_welcome_edit` / `group_welcome_del`：`{"template_id": "..."}`（edit 再带要改的内容）

## 只读查询怎么用（AI 看）

- 全部走 `scripts/wecom_read.py`，只调只读接口，不建、不改、不删、不发。加 `--json` 输出机器可读结果；不加是给人看的简表。
- 员工姓名来自 `数据/member_names.json`（连接和盘点时自动同步），查不到就退回 userid。
- 客户群只到「群 → 成员」这一层，读不到聊天记录。群内外部客户里有一部分不在客户名单里，这是实测存在的现象，不要当成错误。
- 用户说「哪些客户在群里」时，先跑 `groups` 拿每群的外部客户数，再按需要跑 `groups --chat-id` 看具体成员。

## 实战验证过的坑

- `externalcontact/groupchat/list` 和 `groupchat/get` 的参数必须放 JSON body，放 query 会报 `40058 missing field limit`。
- `groupchat/list` 是游标分页：`limit=100` 一页返回 100 个群且 `next_cursor` 有值，必须翻页才能拿全。
- `groupchat/get` 的 `member_list` 里 `type=2` 才是外部联系人；实测 451 个客户群、群内 1958 个不同外部客户，其中 864 个在客户名单里（占 34%）。
- 群内 1958 个外部联系人里有 1094 个在客户名单里找不到，原因未查明（未验证）。
- `externalcontact/get_unassigned_list` 用页码分页（`page_id` / `page_size`），不是游标；实测 `page_id=0`、`page_size=100` 返回 100 条，`next_cursor` 为空。
- `externalcontact/get_transfer_result` 必须传 `external_userid`，传 `handover_userid` + `takeover_userid` 会报 `40058 missing field external_userid`。
- 群欢迎语只有 `group_welcome_template/get` 路径存在（传假 id 报 `40037 invalid template_id`），`group_welcome_template/list` 是 404。

## 接口对照（AI 自己看，用户不关心）

| 能力 | 接口 | 读/写 | 验证情况 |
|---|---|---|---|
| 客户群列表 | `externalcontact/groupchat/list` | 读 | 实测通过，游标分页 |
| 客户群详情与成员 | `externalcontact/groupchat/get` | 读 | 实测通过，传 `chat_id` + `need_name=1` |
| 离职未分配客户 | `externalcontact/get_unassigned_list` | 读 | 实测通过，100 条，返回 `handover_userid` / `external_userid` |
| 查继承结果 | `externalcontact/get_transfer_result` | 读 | 实测通过，必须传 `external_userid` |
| 在职继承客户 | `externalcontact/transfer_customer` | 写 | 文档核对（2026-12-17）：`handover_userid` + `takeover_userid` + `external_userid` 数组，返回逐个客户的 errcode；90 天内每位客户最多转 2 次 |
| 在职继承客户群 | `externalcontact/groupchat/onjob_transfer` | 写 | 文档核对：路径是 `groupchat/onjob_transfer`（不是 `transfer_group_chat`）；参数 `chat_id_list` + `handover_userid` + `takeover_userid` |
| 群欢迎语 | `externalcontact/group_welcome_template/add · edit · get · del` | 写 / 读 | 文档核对：`template_id` 由 add 返回；素材库最多 100 条；`list` 是 404 |

## 边界

- 客户群只到「群 → 成员」这一层；群内聊天记录、群公告等资料里没有涉及。
- 继承要转给谁必须由用户点名，资料里目标人选未定。
- 认领离职未分配客户的接口名资料里没有给，不要猜。
- 会话内容存档是产品红线，不碰。
