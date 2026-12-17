# ikev企微客户标签助手（wecom-crm）

把企业微信里的老客户，理出秩序。

一个 Claude Code 插件：在对话里整理企业微信里的存量客户——连接检测、盘点、分类方案、批量打企业标签和改备注、回读核对、撤销。
只走企业微信官方接口，不托管账号，客户数据留在用户本机。

## 装法

在 Claude Code 里一行装上：

```
/plugin install wecom-crm --marketplace ikevss/ikev-wecom-tags
```

也可以分两步：

```
/plugin marketplace add ikevss/ikev-wecom-tags
/plugin install wecom-crm@ikev-wecom-tags
```

开发时直接从文件夹加载：

```
claude --plugin-dir "代码/wecom-crm"
```

需要 Python 3.10 以上。

## 目录

```
.claude-plugin/plugin.json     清单
.claude-plugin/marketplace.json 单仓库 marketplace 清单（source 指向 ./）
.claude-plugin/icon.png        图标（1024 正方形）
LICENSE                         MIT
skills/connect/                连接与诊断（含第 0 关）
skills/organize/               客户整理（盘点 → 问诊 → 方案 → 执行 → 成果）
skills/tags/                   标签与备注
skills/groups/                 客户群、离职未分配、继承
skills/reach/                  群发、朋友圈
skills/insights/               员工行为数据、渠道活码、员工姓名部门、应用信息
agents/growth-advisor.md       私域营销专家（定分类方案）
hooks/guard.py                 两条硬约束
app/                           本机控制台（console.py）和网页
scripts/                       批量执行器、名单匹配、规则转方案、只读查询（wecom_read.py）
app/writes.py                  写操作确认单的规则表（9 项写能力的接口、校验、人话说明）
assets/引导图/                 10 张打码后的企微后台截图
```

命令：`/wecom-crm:connect`、`/wecom-crm:organize`、`/wecom-crm:tags`、`/wecom-crm:groups`、`/wecom-crm:reach`、`/wecom-crm:insights`。
用户不敲命令也能用——说「帮我整理企微客户」就会自动进 `organize`。

## 两条硬约束（hooks/guard.py）

1. **手机号不进对话。** 带手机号的文件（`contacts.csv`、审核清单）不许 AI 直接读出来。
2. **写操作不许 AI 自己发起。** 建标签、打标签、改备注、撤销、确认单执行只能由用户在本机网页上点确认。

这是护栏，不是安全边界：它拦的是常规写法（直接读文件、跑 `apply --yes`、curl 调接口），绕过去的方法有的是。
规则同时写在 `skills/` 里，两处一致。

## 数据在哪

用户当前文件夹下的 `数据/`：凭证 `config.json`、客户名单 `contacts.csv`、方案 `plan*.csv`、日志 `logs/`。
可以用环境变量 `WECOM_HOME` 换一个位置。凭证只存在本机，任何接口都不回传。

## 不做的事

- **不做本地 MCP 服务器**：MCP 挂载对普通用户太麻烦。能力走技能 + 本机控制台 + 脚本。
- **不做代开发**：定位是「自己让 AI 干」，只走自建应用。

## 许可

MIT，见 [LICENSE](LICENSE)。

## 现状

- `connect`、`organize` 可用，验收测试在 `app/tests/e2e.py`（153 项）。
- 11 项只读能力已接进对话：`scripts/wecom_read.py` 提供 tags / members / groups / unassigned / transfer / send-list / send-result / moments / moment-strategies / moment-result / contact-ways / behavior / agent 子命令，对应 `tags`、`groups`、`reach`、`insights` 四个技能文档里的「已实现」行。
- 写能力：整理链路（建标签、打标签、改备注、撤销）在网页方案页确认；其余 9 项写操作走**确认单**（`app/writes.py` + 网页「确认单」页）——AI 用 `console.py write-ask <类型> --data '<JSON>'` 生成单子（只落盘，不碰企微），用户看过点「确认执行」才写。类型：`tag_create` / `tag_edit` / `tag_delete` / `mark_tag` / `remark` / `transfer_customer` / `transfer_group_chat` / `send_group_msg` / `cancel_groupmsg` / `add_moment_task` / `add_contact_way` / `update_contact_way` / `del_contact_way` / `group_welcome_add` / `group_welcome_edit` / `group_welcome_del`。
- 6 项未验证接口已按官方文档核对参数（2026-12-17），但真实企业里还没实际调过；第一次用若报错，按错误码如实说，不要当已承诺能力。个人欢迎语需要事件回调的 `welcome_code`，本产品做不了。
- 第 0 关（企业可信 IP 的前置条件）是硬门槛，详见 `skills/connect/SKILL.md`。
