---
name: codex-to-jetbrains-air-mcp
description: Sync or adapt MCP servers from Codex's config.toml to JetBrains AI Air's user-level mcp.json. Use when a user asks to copy, convert, or reconcile MCP servers between Codex and IntelliJ IDEA Air.
---

# Codex 到 JetBrains AI Air 的 MCP 配置

把 Codex 用户配置中的 MCP 服务同步到 JetBrains AI Air（Air in IDEs）的用户级 `mcp.json`。Windows 默认目标是 `%USERPROFILE%\.jetbrains\mcp\mcp.json`，例如 `C:\Users\huang\.jetbrains\mcp\mcp.json`；macOS/Linux 对应 `~/.jetbrains/mcp/mcp.json`。Codex 源文件通常是 `$CODEX_HOME/config.toml`，未设置 `CODEX_HOME` 时是 `~/.codex/config.toml`。只处理 `[mcp_servers]` 条目。

开始转换前，查看 [JetBrains 官方 MCP 配置说明](https://www.jetbrains.com/help/air/air-in-ides-extend-agent-capabilities.html#external-mcp-servers)；设置页说明见 [Air in IDEs settings](https://www.jetbrains.com/help/air/air-in-ides-settings.html#mcp-servers)。Air 使用 `mcpServers` JSON 结构，支持 `stdio` 本地进程和 HTTP 远程服务器，不支持 SSE。Air Teams 云任务的仓库级 `.mcp.json` 是另一种配置目标，不要混用。

## 转换规则

- 将 Codex 的 `command`、`args`、`env` 映射到对应的 stdio MCP server；将远程 `url` 映射为 HTTP server。对 JetBrains 文档未说明的 Codex 专有字段（例如超时选项）不要猜测复制。
- Codex 的 `http_headers` 对应目标配置中的 `headers`。对于 `bearer_token_env_var`、`env_http_headers` 等依赖环境变量的字段，先确认 Air 当前支持的表达方式；不要假设 `${VARIABLE}` 插值有效，也不要擅自读取环境变量后把密钥写成明文。无法安全等价转换时，保留原目标条目并向用户说明需要手动处理的字段。
- 跳过明确禁用的 Codex 服务。SSE 服务无法直接同步；报告名称及原因，不要静默改成 HTTP。
- `env` 和 HTTP `headers` 可能包含凭据。用户明确要求同步时，只把必要值写入本机用户级目标文件；不要在回复、日志或差异摘要中显示值。不要把目标文件提交到仓库或上传到 Air Teams。

## 同步流程

1. 读取 Codex 源条目和目标 `mcp.json`；目标不存在时，按 `{"mcpServers": {}}` 初始化。若目标 JSON 无效，先报告问题，不覆盖原文件。
2. 保留目标中的其他服务器与顶层字段。相同名称且配置相同的条目不重复写入；同名但配置不同的条目先给出脱敏差异并询问用户，再决定是否覆盖。
3. 合并可安全转换的条目并写回目标文件。不要更改其他 MCP 配置文件，也不要启动服务器或执行远程登录。
4. 重新解析目标 JSON，确认 `mcpServers` 有效且原有条目仍在。告知新增、跳过、冲突及需手工处理的服务名称，不显示凭据。提示用户在 IDE 的 `Settings | AI | Air | MCP Servers` 点击 Reload；新服务会对后续 agent session 生效，是否启用由设置页控制。
