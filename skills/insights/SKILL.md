---
name: insights
description: 管企业微信员工行为数据、渠道活码、员工姓名与部门、应用信息。用户说到「员工活跃度」「回复率」「行为数据」「渠道活码」「活码」「渠道来源」「员工姓名」「部门」「应用信息」时用。
---

# 员工行为数据、渠道活码、员工姓名部门、应用信息

> **路径说明（任何 Agent 通用）**：下文命令里的 `${CLAUDE_PLUGIN_ROOT}` 指本技能包根目录（含 `skills/`、`app/`、`scripts/` 的文件夹）。Claude Code 会自动替换；其他 Agent 请把它换成本仓库的绝对路径再执行——本文件在 `<根目录>/skills/<技能名>/SKILL.md`，往上两级就是根目录；用 `python scripts/install_skills.py --target <技能目录>` 安装的副本里，已经写好了绝对路径。

管员工维度的数据读取规则，以及渠道活码和应用信息的已知边界。

## 现在能做 / 还不能做

| 能力 | 状态 | 说明 |
|---|---|---|
| 员工姓名 / 部门 | 已实现 | 盘点时自动同步，页面上显示中文姓名；也可用 `python "${CLAUDE_PLUGIN_ROOT}/scripts/wecom_read.py" members --json` 现查 |
| 员工行为数据（聊天次数、消息数、回复率等） | 已实现 | `python "${CLAUDE_PLUGIN_ROOT}/scripts/wecom_read.py" behavior --days 7 --json`（只读；按员工汇总，**不能给客户分层**；跨度最多 29 天） |
| 渠道活码列表 | 已实现 | `python "${CLAUDE_PLUGIN_ROOT}/scripts/wecom_read.py" contact-ways --json`（只读；后台手建的活码读不到） |
| 渠道活码建 / 改 / 删 | 已实现 | 确认单 `add_contact_way` / `update_contact_way` / `del_contact_way` |
| 客户身上的渠道来源 | 未实现 | 资料里只在客户明细的 `state` 字段见过 |
| 应用信息（自建应用详情） | 已实现（接口未验证） | `python "${CLAUDE_PLUGIN_ROOT}/scripts/wecom_read.py" agent --agentid <应用ID> --json`；`agent/get` 文档已核对（GET，query 带 agentid），但在真实企业里还没读到过结果，第一次用若报错就如实说没验证过 |

标「未实现」的：这个版本没有工具，不要现写脚本冒充产品能力。用户要做，先告诉他这是临时方案。

## 写操作（确认单）怎么用（AI 看）

除 organize 的「建标签 → 试跑 → 全量 → 撤销」主链路外，其余写操作一律走**确认单**，两步：

1. 生成确认单（只落盘，不碰企微）：
   `python "${CLAUDE_PLUGIN_ROOT}/app/console.py" write-ask <类型> --data '<JSON>' --note '给用户看的一句话'`
   返回 `id`、`title`、`lines`（确认单上显示的内容）。控制台在跑会自动打开网页「确认单」页。
2. 告诉用户去网页「确认单」页看一眼，点「确认执行」或「取消」。**你不要代点，也不许自己调 `/api/writes/confirm`。**
3. 用户点了之后，用 `python "${CLAUDE_PLUGIN_ROOT}/app/console.py" writes` 看结果。确认单 30 分钟内有效。

本技能能用的类型：`add_contact_way`、`update_contact_way`、`del_contact_way`。

- `add_contact_way`：`{"type": 1|2, "scene": 1|2, "user": ["员工ID"], "state": "渠道标识", "remark": "备注"}`；返回 `config_id` 和二维码链接（config_id 要留好，后面改/删都靠它）
- `update_contact_way`：`{"config_id": "...", "remark": "..."}`（至少改一项）
- `del_contact_way`：`{"config_id": "..."}`

## 只读查询怎么用（AI 看）

- 全部走 `scripts/wecom_read.py`，只读。加 `--json` 给 AI 读。
- 员工办公电话（`telephone`）不进输出，不要问用户要。
- 行为数据只给「员工」排队，不要说成客户分层；`avg_reply_time` 的单位资料没查证，报数时别带单位。
- 渠道活码列表只读得到通过接口建的；返回空不代表没有活码（后台手建的读不到），但客户明细的 `state` 字段里有渠道 ID（盘点数据里能看）。

## 实战验证过的坑

- `externalcontact/get_user_behavior_data` 是按员工汇总的，不是按客户：某员工名下 1698 个客户拿到的是同一组数字（只有 2 种取值组合），只能给员工排活跃度，不能给客户分层。
- 时间跨度必须小于 30 天：实测 29 天可用，30 天起报 `600018 invalid start endtime`；官方文档写的「30 天」与实测不符。返回按天一个点。
- 同一员工偶尔出现 2 种取值（如 1698 个客户里 1634 个同一组、64 个全 0），原因未查明（未验证）；`avg_reply_time` 的单位推测是秒（未验证），`negative_feedback_cnt` 的业务含义未查证。
- 渠道活码列表的正确接口是 `externalcontact/list_contact_way`；猜的 `contact_way/list`、`get_contact_way_list` 都是 404。实测返回空数组。
- 活码是后台手建的：525 个客户带渠道 ID，其中 503 个来自同一个渠道 ID；客户明细里的 `state` 字段就是这个渠道 ID。
- 客户联系用的同一个 access_token 就能调通讯录接口（`user/get` / `user/list` / `department/list`），不需要另换 token；但 `user/batchget` 是 404（猜错名）。
- `user/get` 会带出员工本人的办公电话 `telephone`，不是客户手机号，写名单时不要带上。

## 接口对照（AI 自己看，用户不关心）

| 能力 | 接口 | 读/写 | 验证情况 |
|---|---|---|---|
| 员工姓名/部门/职位 | `user/get` | 读 | 实测通过 |
| 部门成员列表 | `user/list` | 读 | 探测可读 |
| 部门列表 | `department/list` | 读 | 探测可读 |
| 员工行为数据 | `externalcontact/get_user_behavior_data` | 读 | 实测通过，POST body，跨度必须小于 30 天 |
| 渠道活码列表 | `externalcontact/list_contact_way` | 读 | 实测返回空数组 |
| 渠道活码详情 | `externalcontact/get_contact_way` | 读 | 路径存在，需真 config_id，未取到数据 |
| 渠道活码建/改/删 | `add_contact_way` / `update_contact_way` / `del_contact_way` | 写 | 文档核对（2026-12-17）：add 要 `type`(1 单人/2 多人) + `scene`(1 小程序/2 二维码) + `user`/`party`，返回 `config_id` + `qr_code`；update/del 要 `config_id` |
| 应用信息 | `agent/get` | 读 | 文档核对：GET，query 带 `agentid`；真实企业未实测 |

## 边界

- 行为数据只能给员工排队，不能给客户分层。
- 活码列表只读得到「通过接口建的」；后台手建的活码读不到，接口返回空。
- 应用信息未验证，不要凭印象报后台菜单名。
- 员工办公电话等个人信息不要写进名单。
