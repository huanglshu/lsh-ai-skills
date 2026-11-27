---
name: teambition-importer
description: >
  将 Markdown 需求拆分表批量导入 Teambition，创建需求及其子任务。支持离线
  预览、项目/分类/迭代校验、人员字段解析和显式 --apply 写入。触发条件：用户
  要求从 Markdown、需求清单或拆解表批量创建 Teambition 需求和任务，或提到
  需求导入模板、批量创建需求、需求子任务导入。单条任务管理使用 teambition-mcp。
triggers: [
  "teambition 导入", "批量创建需求", "批量创建任务", "需求导入模板",
  "需求子任务导入", "Markdown 创建 Teambition 需求"
]
dependencies: python>=3.10, httpx>=0.24.0, mcp[cli]>=1.0.0
version: 1.0.0
---

# Teambition Importer

把 Markdown 拆解表转换为 Teambition 需求和子任务。该 Skill 专注批量导入；
登录、项目和单条任务管理由相邻的 `teambition-mcp` Skill 提供。

## 前置条件

1. 安装依赖：`pip install httpx "mcp[cli]"`。
2. 准备同级的 `teambition-mcp` Skill。账号密码可在 MCP 客户端的 `env` 中配置
   `TB_EMAIL` 和 `TB_PASSWORD`；直接运行导入脚本时，也可改用该 Skill 的 `.env`。

默认从当前 Skill 同级的 `teambition-mcp/scripts/teambition_mcp_server.py`
加载服务。Skills 位于其他位置时，可通过 `--mcp-skill-dir` 或环境变量
`TB_MCP_SKILL_DIR` 指定 `teambition-mcp` 技能目录或服务脚本路径。

不要把真实账号、密码、Cookie 或包含敏感信息的项目配置写入 Markdown、
命令历史、日志或 Git。

## 安全导入流程

1. 读取实际需求文档和 [导入模板](references/Teambition需求及其任务导入模板.md)。
   模板只是格式示例，不应把示例内容当成待创建需求。
2. 使用 [操作说明](references/通用批量需求创建.md) 离线预览。
3. 核对项目、需求分类、迭代、人员、标题、子任务和验收内容。
4. 只有用户明确要求创建时才追加 `--apply`；否则停在本地预览。
5. 遇到项目、分类、迭代、人员或字段未唯一匹配时停止并请求补充，不猜测 ID，
   也不改用其他项目或分类。

## 按名称预览

在 Skill 根目录执行：

```powershell
python scripts/create_requirements_from_markdown.py `
  --document 拆解.md `
  --project-name 项目名称 `
  --category 需求分类名称 `
  --title 需求标题
```

表格中的项目名称、需求分类和迭代名称优先于全局参数。可用多次 `--title`
选择多个需求；省略时处理整份文档。预览模式不会登录或连接 Teambition。

确认预览后，在用户明确授权远程创建时追加 `--apply`。

## 使用显式项目配置

已核实项目技术 ID 时，可传入项目配置：

```powershell
python scripts/create_requirements_from_markdown.py `
  --document 拆解.md `
  --config 项目配置.json `
  --project-id 项目ID `
  --title 需求标题
```

配置格式和字段校验规则见 [通用批量需求创建](references/通用批量需求创建.md)。
执行前会查询目标项目的已有任务，检查标题、备注、迭代和字段冲突；已有需求只补建
缺少的子任务，最后回读校验。

## 非默认 MCP 位置

```powershell
python scripts/create_requirements_from_markdown.py `
  --document 拆解.md `
  --project-name 项目名称 `
  --category 需求分类名称 `
  --mcp-skill-dir D:\skills\teambition-mcp
```

也可设置 `TB_MCP_SKILL_DIR`。显式参数优先于环境变量；均未提供时使用相邻目录。

## 执行边界

- 默认只做本地预览，不产生 Teambition 远程变更。
- 只有 `--apply` 会登录、查询目标项目并创建缺失内容。
- 脚本不会自动添加默认参与者。
- 人员取值依次使用表格行、显式全局参数、项目配置和项目默认规则。
- 并发操作或网络超时可能造成远程状态不确定；失败后先按已输出 ID 核对现状，
  不要假定自动回滚。
