# ikev企微客户标签助手（wecom-crm）· 任意 Agent 的入口

这个文件夹是一个企业微信客户整理技能包：6 个技能（`skills/*/SKILL.md`）+ 本机控制台 + 脚本。
Claude Code 里它是插件；**其他 Agent（Codex、Gemini CLI、DSH、WorkBuddy、TRAE、Cursor…）读到本文件也能直接用**。

## 用户说「帮我整理企微客户」「批量打标签」之类的话时

1. 先读 `skills/organize/SKILL.md`，照它做。
2. 还没连上企业微信 → 读 `skills/connect/SKILL.md`。
3. 只做只读查询（标签库、客户群、群发结果…）→ 看 `skills/tags/`、`skills/groups/`、`skills/reach/`、`skills/insights/`。

## 路径约定

命令里的 `${CLAUDE_PLUGIN_ROOT}` 指本文件夹（技能包根目录，含 `skills/`、`app/`、`scripts/`）。
Claude Code 会自动替换；其他 Agent 请直接换成本文件夹的绝对路径再执行，例如：

```
python "<本文件夹>/app/console.py" status
```

## 先看进度，再往下走

```
python "<本文件夹>/app/console.py" status
```

返回 JSON：`stage` 走到哪了，`url` 是网页地址（没在跑就是 null），还有数据摘要。**不要跳过这一步直接跑别的命令。**

## 两条硬约束（任何 Agent 都要守）

1. **手机号不进对话**：`数据/contacts.csv`、审核清单等带手机号的文件，不许直接读出来，也不要写进报告或对话。
2. **写操作只能用户在网页上点确认**：建标签、打标签、改备注、撤销、确认单执行，AI 自己不许发起。

Claude Code 里另有 `hooks/guard.py` 自动拦；其他 Agent 没有钩子，请自己守住上面两条（同样的规则也写在每个技能开头的「铁律」里）。
