---
name: agent-state-migration
description: "Use when 跨设备迁移 agent 状态:把 Hermes / Claude Code / Codex / OpenCode / Cursor / Windsurf 等主流 agent 的记忆、技能、项目规则打包传到他台电脑,让新 agent 直接学习并接续对话。API 密钥自动剔除,恢复后重新配置。"
version: 1.0.0
author: Hermes Agent
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [migration, backup, skills, memory, claude-code, codex, opencode, cursor, windsurf, multi-agent]
    related_skills: [hermes-agent, claude-code, codex, opencode]
---

# Agent 状态迁移(跨设备 / 跨 agent)

把一台机器上所有主流 coding agent 的**记忆、技能、项目规则、配置(脱敏)、会话历史(可选)**打包成一个 zip,传到另一台电脑,让目标 agent 直接学习并恢复到之前的对话状态。**API 密钥永不打包**,恢复后重新配置。

## 适用场景

- 换电脑/换系统,想在新机器上让 agent "还是原来那个我"
- 把 A 机器的 Hermes 记忆和技能搬到 B 机器
- 同一批技能(如 hyperframes 系列)在 claude/cursor/opencode 各复制了一份,迁移时自动去重,恢复时按目标 agent 各写一份

## 支持的主流 agent

| agent | 配置目录(跨平台) | 打包内容 |
|---|---|---|
| Hermes | `$HERMES_HOME` 或 `%LOCALAPPDATA%\hermes` / `~/.hermes` | MEMORY.md / USER.md / SOUL.md、skills、config.yaml(脱敏)、会话(CLI 导出) |
| Claude Code | `~/.claude` | CLAUDE.md、rules/、auto-memory、skills、commands/、agents/、settings(脱敏) |
| Codex | `~/.codex` | AGENTS.md、prompts/、skills、config.toml(脱敏) |
| OpenCode | `~/.config/opencode` | AGENTS.md、skills、agents/、commands/、opencode.json(脱敏) |
| Cursor | `~/.cursor` | rules/、skills、mcp.json(脱敏) |
| Windsurf | `~/.codeium/windsurf` | skills、memories/、rules/、mcp_config.json(脱敏) |
| Gemini CLI | `~/.gemini` | GEMINI.md、skills、settings.json(脱敏) |
| Aider | `~/.aider` + `~/.aider.conf.yml` | CONVENTIONS.md、配置(脱敏) |
| Continue | `~/.continue` | config.json(脱敏)、skills |
| Qwen Code | `~/.qwen` | skills |

> 未安装的 agent 自动跳过;`--list-agents` 可先看本机探测结果。

## 统一迁移包格式

```
agent-state-pack-<日期>.zip
├── manifest.json       # 元数据:来源机器、时间、各 agent 清单、技能归属(哪些 agent 共享)
├── RESTORE.md          # 自动生成的恢复指南(含逐 agent 手动恢复步骤)
├── memories/           # 各 agent 的记忆文件(按 agent 分子目录)
│   ├── hermes/  claude/  codex/  opencode/  cursor/  windsurf/  gemini/  aider/
├── skills/             # 技能,按 (技能名 + SKILL.md sha256) 去重后的平铺目录
│   └── <skill-name>/SKILL.md + 资源文件
├── rules/              # 项目级规则(AGENTS.md / CLAUDE.md / .cursorrules / copilot-instructions)
│   └── <项目名>/...
├── configs/            # 配置(已脱敏,密钥处为 <REDACTED-BY-PACK>)
│   └── <agent>/settings.json 等
├── commands/           # 自定义 slash 命令
├── agents/             # 自定义 subagents
└── sessions/           # 会话历史(已脱敏,仅 --with-sessions 时导出)
```

## 使用流程

### 1. 源机器打包

```bash
# 基本打包(记忆+技能+规则+配置脱敏)
python scripts/pack_state.py -o ~/agent-state-pack.zip

# 带上会话历史(恢复到"上一轮对话"的关键,已脱敏)
python scripts/pack_state.py -o ~/agent-state-pack.zip --with-sessions

# 额外收集项目级规则(可重复,把项目里的 AGENTS.md/CLAUDE.md 一起带走)
python scripts/pack_state.py -o ~/agent-state-pack.zip --project-dir ~/my-project

# 先看本机有哪些 agent
python scripts/pack_state.py --list-agents
```

### 2. 传输

zip 通过任何方式传到他台电脑(U盘 / 网盘 / scp 均可)。**包内不含任何密钥**,可放心传输。

### 3. 目标机器恢复

```bash
# 自动恢复(自动探测目标机已装的 agent,把记忆/技能/规则写回)
python restore_state.py ~/agent-state-pack.zip --target hermes,claude,cursor

# 先看计划不执行
python restore_state.py ~/agent-state-pack.zip --dry-run

# 覆盖已存在的技能/记忆(默认跳过已存在项)
python restore_state.py ~/agent-state-pack.zip --target claude --force

# 连同配置/会话一起恢复(配置含机器特定内容,慎用)
python restore_state.py ~/agent-state-pack.zip --target claude --with-configs --with-sessions
```

### 4. 重新配置密钥(必做)

打包时所有密钥被剔除为 `<REDACTED-BY-PACK>` 占位符。恢复后:

- **Hermes**: `hermes setup` 或编辑 `.env`(在 `$HERMES_HOME` 下)
- **Claude Code**: `claude auth login` 或设置 `ANTHROPIC_API_KEY`
- **Codex**: `codex login` 或设置 `OPENAI_API_KEY`
- **OpenCode**: `opencode auth login`
- 检查 `configs/` 与 `memories/` 中所有 `<REDACTED-BY-PACK>` 占位符并替换

### 5. 会话接续(恢复到上一轮对话)

- **Hermes**: 包内 `sessions/hermes/hermes-sessions.jsonl` 是官方 `hermes sessions export --redact` 的产物,目标机 `hermes --resume <id>` 可续聊;或把 jsonl 内容喂给 agent 作为上下文"学习"。
- **Claude Code**: `sessions/claude/*.jsonl` 复制回 `~/.claude/projects/`,`claude --resume` 续聊。
- **Codex**: `sessions/codex/*.jsonl` 复制回 `~/.codex/sessions/`,`codex --resume` 续聊。
- **通用最可靠做法**:把 `memories/` 内容(即记忆文件)喂给目标 agent 让它"学习"后再开新会话——记忆是浓缩后的状态,比原始会话更利于接续。

## 密钥剔除规则(安全设计)

1. **文件名黑名单**:`.env`、`auth.json`、`credentials*`、`id_rsa`/`id_ed25519`、`*.pem`/`*.key`/`*.p12`/`*.pfx`、`token.json`、`secrets.json`、`.npmrc`/`.pypirc`/`.netrc`/`.pgpass` 等**整个文件不打包**。
2. **内容级红act**:所有配置/文档文件逐字符扫描,`api_key`/`token`/`secret`/`password`/`authorization`/`bearer` 等键的值替换为 `<REDACTED-BY-PACK>`;裸密钥串(`sk-*`、`ghp_*`、`AIza*`、`AKIA*`、JWT、`xox*`)同样替换。
3. **环境变量名引用保留**:如 `api_key_env: ZHIPU_API_KEY` 只引用环境变量名,不泄漏值,保留(恢复后需配置同名环境变量)。

## 技能去重逻辑

多个 agent(如 claude/cursor/opencode)常手动复制同一批技能目录。打包时:

1. 各 agent 技能先进独立暂存区 `_raw/<agent>/skills/`,互不覆盖
2. 递归扫描所有含 `SKILL.md` 的目录(兼容 Hermes 的 `skills/<category>/<skill>/` 嵌套结构)
3. 按 (技能名, SKILL.md sha256) 去重:内容相同的多个副本合并为一份,manifest 记录归属的全部 agent
4. 同名不同内容时保留多份,重名追加 `-<hash前8位>` 后缀
5. 恢复时按 manifest 归属把技能写回每个目标 agent 的 skills 目录

## 脚本参数速查

### pack_state.py

| 参数 | 说明 |
|---|---|
| `-o, --output` | 输出 zip 路径(默认 `./agent-state-pack-<日期>.zip`) |
| `--with-sessions` | 导出会话历史(脱敏;Hermes 走官方 CLI,claude/codex 直接复制 jsonl) |
| `--max-session-mb N` | 会话大小上限(默认 50MB) |
| `--project-dir DIR` | 额外收集项目级规则,可重复 |
| `--include-hermes` | 即使未探测到也强制打包 Hermes 默认路径 |
| `--list-agents` | 只列出探测结果不打包 |
| `--quiet` | 静默模式 |

### restore_state.py

| 参数 | 说明 |
|---|---|
| `--target a,b,c` | 目标 agent 列表(默认:自动探测包内 agent 在目标机已安装的) |
| `--dry-run` | 只打印计划,不写文件 |
| `--with-configs` | 同时恢复配置(含机器特定路径,慎用) |
| `--with-sessions` | 同时恢复会话历史 |
| `--yes / -y` | 跳过确认 |
| `--force / -f` | 覆盖已存在的记忆/技能 |

## 注意事项与坑

1. **恢复前备份目标机现有状态**:`restore --force` 会覆盖同名记忆/技能,建议先 `hermes backup` 或手动备份 `~/.claude` 等目录。
2. **配置含机器特定内容**:`configs/` 里的 MCP 命令路径、端口、代理地址可能因机器而异,恢复后务必人工检查。
3. **Hermes 会话在 SQLite 里**:`state.db` 不直接打包(体积大且含敏感信息),统一用 `hermes sessions export --redact` 导出 jsonl。
4. **zip slip 防护**:restore 脚本解压时校验所有路径,拒绝 `../` 越界条目。
5. **Windows 路径**:脚本用 `Path` 处理,支持 Windows/Linux/macOS;Hermes home 在 Windows 是 `%LOCALAPPDATA%\hermes`(不是 `~/.hermes`)。
6. **恢复后重启 agent**:Claude Code / Cursor 需重启(或新开会话)才能加载新技能;Hermes 新会话自动加载。
7. **技能文档里的示例密钥也被替换**:这是保守策略,防止示例值恰好是真实格式;恢复后技能文档中 `<REDACTED-BY-PACK>` 只是示例占位,不影响功能。
8. **跨 agent 格式差异**:Hermes 的记忆(MEMORY.md/USER.md)与 Claude 的 CLAUDE.md、Codex 的 AGENTS.md 是不同格式,迁移包保留各自原始格式;真正"让 A 的记忆被 B 学会"需要目标 agent 侧读文件(本包已把内容喂到对应位置,agent 启动即加载)。

## 验证

改过脚本后跑回归(ad-hoc 验证,隔离临时目录,不触碰真实用户目录):

```bash
python scripts/verify.py        # 15 项断言:去重/归属/密钥剔除/脱敏/dry-run
```

打包后自查(可选但推荐):

```bash
unzip -l agent-state-pack.zip | grep -iE '\.env|auth\.json|\.pem|\.key'   # 应无输出
unzip -p agent-state-pack.zip manifest.json | python -m json.tool        # 结构可读
unzip -p agent-state-pack.zip RESTORE.md | head -30                      # 恢复指南已生成
```
