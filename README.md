# Agent State Migration

跨设备 / 跨 agent 的状态迁移工具:把 Hermes、Claude Code、Codex、OpenCode、Cursor、Windsurf 等主流 coding agent 的**记忆、技能、项目规则、配置(脱敏)、会话历史(可选)**打包成一个 zip,传到另一台电脑,让目标 agent 直接学习并恢复到之前的对话状态。**API 密钥永不打包**,恢复后重新配置。

Cross-device / cross-agent state migration: pack memories, skills, project rules, sanitized configs and (optionally) sessions from Hermes, Claude Code, Codex, OpenCode, Cursor, Windsurf and other mainstream coding agents into one zip; restore on another machine so the agent "learns" and picks up where you left off. **API keys are never packed** — reconfigure after restore.

## 它能干什么 / What it does

换电脑、换系统、或换 agent 时,不用从头调教——一键把旧机器的"agent 人格"搬过去:

- **打包记忆**:Hermes 的 `MEMORY.md` / `USER.md` / `SOUL.md`、Claude Code 的 `CLAUDE.md` + `rules/` + 自动记忆、Codex / OpenCode 的 `AGENTS.md`、Windsurf 的 `memories/`、Aider 的 `CONVENTIONS.md`——agent 记住的你、你的偏好、环境细节,全部带走。
- **打包技能**:所有已安装的 skills(含资源文件、脚本、references)进包;多个 agent 手动复制了同一批技能时**自动去重**(按 SKILL.md 的 sha256),恢复时按归属只写回对应 agent。
- **打包项目规则**:项目里的 `AGENTS.md` / `CLAUDE.md` / `.cursorrules` / `.windsurf/rules` / `copilot-instructions` 等文档规范一并带走,新机器上 agent 打开项目就懂规矩。
- **打包配置(脱敏)**:`config.yaml`、`settings.json`、`mcp.json`、`opencode.json` 等配置进包,但所有 `api_key` / `token` / `password` / `secret` 值自动替换为 `<REDACTED-BY-PACK>` 占位符——**密钥永不离开旧机器**。
- **打包会话(可选)**:`--with-sessions` 导出脱敏后的会话历史(Hermes 走官方 `hermes sessions export --redact`,Claude Code / Codex 直接收集 jsonl),新机器上 `--resume` 接续上一轮对话。
- **一键恢复**:`restore_state.py` 在目标机器自动探测已安装的 agent,把记忆/技能/规则写回各自标准目录,`--dry-run` 先看计划,`--force` 覆盖,`--with-configs` / `--with-sessions` 按需开启。
- **安全设计**:文件名黑名单(`.env` / `auth.json` / `*.pem` / `*.key` 等整个文件不打包)+ 内容级红act(键名模式 + 裸密钥串 `sk-*` / `ghp_*` / `AIza*` / JWT 等)+ zip-slip 防护,包可放心走网盘/U盘传输。
- **零依赖**:纯 Python 标准库,Windows / macOS / Linux 通用,`python scripts/pack_state.py` 直接跑。

## 支持的主流 agent / Supported agents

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

## 快速开始 / Quick start

```bash
# 源机器:打包(记忆+技能+规则+配置脱敏)
python scripts/pack_state.py -o ~/agent-state-pack.zip

# 带上会话历史(恢复到"上一轮对话"的关键,已脱敏)
python scripts/pack_state.py -o ~/agent-state-pack.zip --with-sessions

# 先看本机有哪些 agent
python scripts/pack_state.py --list-agents
```

把 zip 传到目标机器(不含密钥,可放心传输),然后:

```bash
# 目标机器:自动恢复(自动探测已装 agent)
python restore_state.py ~/agent-state-pack.zip --target hermes,claude,cursor

# 先看计划不执行
python restore_state.py ~/agent-state-pack.zip --dry-run

# 覆盖已存在项 / 连同配置、会话一起恢复
python restore_state.py ~/agent-state-pack.zip --target claude --force --with-configs --with-sessions
```

**恢复后必须重新配置密钥**(`hermes setup` / `claude auth login` / `codex login` 等),包内所有密钥已替换为 `<REDACTED-BY-PACK>` 占位符。

## 安全设计 / Security

1. **文件名黑名单**:`.env`、`auth.json`、`credentials*`、`id_rsa`、`*.pem`、`*.key`、`*.p12`、`token.json`、`secrets.json`、`.npmrc`/`.pypirc`/`.netrc`/`.pgpass` 等整个文件不打包
2. **内容级红act**:`api_key`/`token`/`secret`/`password`/`authorization`/`bearer` 等键的值,以及裸密钥串(`sk-*`、`ghp_*`、`AIza*`、`AKIA*`、JWT、`xox*`)全部替换为占位符
3. **环境变量名引用保留**(如 `api_key_env: ZHIPU_API_KEY`),恢复后配置同名环境变量即可
4. **zip slip 防护**:恢复器解压时校验所有路径,拒绝 `../` 越界条目

## 技能去重 / Skill dedupe

多个 agent 常手动复制同一批技能(如 hyperframes 系列)。打包时按 (技能名, SKILL.md sha256) 去重,多个 agent 的副本合并为一份并记录归属;同名不同内容保留多份(加 hash 后缀)。恢复时按 manifest 归属只写回该技能所属的 agent,互不污染。

## 验证 / Verify

```bash
python scripts/verify.py   # 15 项 ad-hoc 回归:去重/归属/密钥剔除/脱敏/dry-run
```

## 安装为 Hermes skill / Install as a Hermes skill

```bash
# 添加为受信任源(tap)后安装
hermes skills tap add zzzzzjh1101/agent-state-migration
hermes skills install zzzzzjh1101/agent-state-migration

# 或直接用 SKILL.md 直链
hermes skills install https://raw.githubusercontent.com/zzzzzjh1101/agent-state-migration/main/skills/agent-state-migration/SKILL.md

# 或克隆到 skills 目录(Hermes 启动时自动识别 SKILL.md)
git clone --depth 1 https://github.com/zzzzzjh1101/agent-state-migration.git \
  ~/.hermes/skills/autonomous-ai-agents/agent-state-migration
```

> **注意**:该 skill 的本质是读取/迁移 agent 记忆与配置文件(AGENTS.md、CLAUDE.md 等),
> 会被 Hermes 的社区技能安全扫描(`skills_guard`)判定为 `persistence` 类风险而拦截自动安装。
> 这是安全机制的保守策略,非仓库问题。克隆到 skills 目录(上面的 git clone 方式)或
> 手动放置均可正常使用;本机开发环境不受影响。

## 反馈 Bug / 提建议 / 提问 / Feedback

用的时候遇到问题?非常欢迎反馈——每一条 issue 都会认真看:

- **🐛 报 bug**:点 [New Issue](https://github.com/zzzzzjh1101/agent-state-migration/issues/new/choose) 选「Bug 反馈」,按模板填(带上操作系统、Python 版本、报错输出,**记得打码 API key**)
- **✨ 提功能**:选「功能建议」,说说你想要什么、什么场景下用
- **💬 提问求助**:不确定是不是 bug?去 [Discussions 讨论区](https://github.com/zzzzzjh1101/agent-state-migration/discussions) 问,回复更快
- **⭐ 求支持**:觉得有用的话给个 star,就是最大的鼓励

## 脚本参数 / Script reference

| pack_state.py | 说明 |
|---|---|
| `-o, --output` | 输出 zip 路径 |
| `--with-sessions` | 导出会话历史(脱敏) |
| `--max-session-mb N` | 会话大小上限(默认 50MB) |
| `--project-dir DIR` | 额外收集项目级规则(AGENTS.md 等),可重复 |
| `--include-hermes` | 强制扫描 Hermes 默认路径 |
| `--list-agents` | 只列出探测结果 |

| restore_state.py | 说明 |
|---|---|
| `--target a,b,c` | 目标 agent 列表(默认:自动探测) |
| `--dry-run` | 只打印计划 |
| `--with-configs` | 同时恢复配置(含机器特定路径,慎用) |
| `--with-sessions` | 同时恢复会话历史 |
| `--yes / -y` | 跳过确认 |
| `--force / -f` | 覆盖已存在项 |

## License

MIT
