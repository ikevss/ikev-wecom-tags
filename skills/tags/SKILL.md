---
name: tags
description: 管企业微信客户的企业标签库与客户备注（备注、描述、备注公司名）。用户说到「标签库」「有哪些标签」「建个标签」「打标签」「去掉标签」「改备注」「备注公司」「描述」时用。批量打标签、批量改备注的执行不在这里，转 organize。
---

# 标签与备注

> **路径说明（任何 Agent 通用）**：下文命令里的 `${CLAUDE_PLUGIN_ROOT}` 指本技能包根目录（含 `skills/`、`app/`、`scripts/` 的文件夹）。Claude Code 会自动替换；其他 Agent 请把它换成本仓库的绝对路径再执行——本文件在 `<根目录>/skills/<技能名>/SKILL.md`，往上两级就是根目录；用 `python scripts/install_skills.py --target <技能目录>` 安装的副本里，已经写好了绝对路径。

管企业标签库的查询与新建，以及客户备注字段的规则；批量执行由 organize 技能负责。

## 现在能做 / 还不能做

| 能力 | 状态 | 说明 |
|---|---|---|
| 查企业标签库 | 已实现 | 在用户当前文件夹运行 `python "${CLAUDE_PLUGIN_ROOT}/scripts/wecom_read.py" tags`（加 `--json` 给 AI 读）；也兼容旧命令 `wecom_contacts.py tags` |
| 建企业标签 | 已实现 | 经本机控制台新建，全公司可见 |
| 批量打标签 / 移除标签 | 已实现 | 由 organize 的执行器做，批量请转到 organize；单个客户走确认单 `mark_tag` |
| 批量改备注 / 描述 / 备注公司名 | 已实现 | 由 organize 的执行器做，批量请转到 organize；单个客户走确认单 `remark` |
| 改企业标签（改名） | 已实现 | 确认单 `tag_edit`：`{"id": "标签或标签组ID", "name": "新名字"}` |
| 删企业标签 / 标签组 | 已实现 | 确认单 `tag_delete`：`{"tag_id": [...]}` 或 `{"group_id": [...]}`；删标签会从客户身上一并移除 |
| 建企业标签（单独建） | 已实现 | 确认单 `tag_create`：`{"group_name": "组名", "tags": ["标签1", "标签2"]}`；批量整理里的建标签仍在方案页 |
| 备注手机号 | 未实现 | 这个版本没有工具 |
| 备注图片 | 未实现 | 这个版本没有工具 |
| 个人标签（成员自建） | 未实现 | 接口层面就改不了，也筛不了 |

上表标「未实现」的：这个版本没有工具，不要现写脚本冒充产品能力。用户要做，先告诉他这是临时方案。

## 写操作（确认单）怎么用（AI 看）

除 organize 的「建标签 → 试跑 → 全量 → 撤销」主链路外，其余写操作一律走**确认单**，两步：

1. 生成确认单（只落盘，不碰企微）：
   `python "${CLAUDE_PLUGIN_ROOT}/app/console.py" write-ask <类型> --data '<JSON>' --note '给用户看的一句话'`
   返回 `id`、`title`、`lines`（确认单上显示的内容）。控制台在跑会自动打开网页「确认单」页。
2. 告诉用户去网页「确认单」页看一眼，点「确认执行」或「取消」。**你不要代点，也不许自己调 `/api/writes/confirm`。**
3. 用户点了之后，用 `python "${CLAUDE_PLUGIN_ROOT}/app/console.py" writes` 看结果（`status`：pending / running / done / failed / cancelled / expired；`result_lines` 是给人看的结果）。确认单 30 分钟内有效。

本技能能用的类型：`tag_create`、`tag_edit`、`tag_delete`、`mark_tag`、`remark`。

## 实战验证过的坑

- `externalcontact/get_corp_tag_list` 实测返回 18 组 100 个标签；`mark_tag` 只认企业标签的 tag_id，成员自建的个人标签接口改不了，名单里 89 条带个人标签的记录只能只读不动。
- 新建的标签组全公司可见，会出现在所有人的客户端里；删标签组（`del_corp_tag`）会连带把已打在该组标签上的客户标签一并移除。
- `externalcontact/remark` 的长度上限：`remark` 最多 20 字符、`description` 最多 150 字符、`remark_company` 最多 20 字符且仅对方是微信用户时有效；五个字段不能同时为空。
- `externalcontact/get` 回读不到备注图片和备注公司（`follow_user` 实际返回字段里没有），写完只能让员工去客户端肉眼看。
- 备注等于昵称等于没写：2703 条里有 1575 条（58%）备注与昵称相同。
- 微信客户拿不到公司和职位：2614 条是微信用户（96%），有公司简称的只有 88 条、有职位的 27 条，所以「公司简称-职位」这类备注规则只覆盖到 27 条。
- 一个成员对同一客户最多 3000 个标签；应用只能编辑可见范围内成员添加的企业客户备注。
- 写操作是异步的，回读核对前建议等 1–2 秒（未验证）。

## 接口对照（AI 自己看，用户不关心）

| 能力 | 接口 | 读/写 | 验证情况 |
|---|---|---|---|
| 查企业标签库 | `externalcontact/get_corp_tag_list` | 读 | 实测通过，18 组 100 个 |
| 建企业标签组/标签 | `externalcontact/add_corp_tag` | 写 | 实测通过；返回的 `tag_group` 是单个对象不是数组 |
| 改企业标签 | `externalcontact/edit_corp_tag` | 写 | 文档核对（2026-12-17）：官方名是 `edit_corp_tag` 不是 `update_corp_tag`；参数 `id` + `name`；只能改本应用建的标签 |
| 删企业标签组 | `externalcontact/del_corp_tag` | 写 | 实测通过；文档核对参数 `tag_id` / `group_id` 数组 |
| 打/移除企业标签 | `externalcontact/mark_tag` | 写 | 打 5 条实测通过；移除动作未单独验证 |
| 改备注/描述/备注公司 | `externalcontact/remark` | 写 | 只实测过 `remark`（5 条全成功），`description` 与 `remark_company` 的写入未实测 |
| 备注手机号 | `externalcontact/remark` 的 `remark_mobiles` | 写 | 文档确认覆盖式、清空传 `[""]`，写入未实测 |
| 备注图片 | `externalcontact/remark` 的 `remark_pic_mediaid` | 写 | 实测返回 ok，但回读不到、客户端是否显示未确认，已放弃 |
| 个人标签 | 无 | — | 接口改不了也筛不了 |

## 边界

- 单个客户的标签和备注规则在这里；批量执行一律转 organize。
- 备注手机号、备注图片属于客户个人信息，资料里明确提醒不要外发、不要进 git。
- 备注图片的永久素材权限（`material/add_material` 报 `48002 api forbidden`）在资料里没有解决，不要承诺能做。
