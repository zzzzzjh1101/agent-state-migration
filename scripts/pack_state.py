#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
pack_state.py — 跨 agent 状态迁移打包器(统一中间格式)
=====================================================
把主流 coding agent 的「记忆 / 技能 / 项目规则 / 配置(脱敏) / 会话(可选)」
打包成一个自包含的 zip,传到另一台机器后用 restore_state.py 或 RESTORE.md 恢复。

设计原则:
1. 统一中间格式:不管来源 agent 的存储格式如何,统一归入
   memories/ skills/ rules/ configs/ sessions/ 六大目录 + manifest.json
2. 密钥永不打包:文件名黑名单 + 内容正则红act,双重保险
3. skills 去重:多个 agent 手动复制了同一批 skills,按 SKILL.md 的 sha256 去重
4. 零第三方依赖:仅标准库,Python 3.9+ 可跑

用法:
    python pack_state.py [-o out.zip] [--with-sessions] [--max-session-mb 50]
                         [--project-dir DIR ...] [--include-hermes] [--quiet]

返回码:0=成功,1=无任何 agent 可打包,2=其他错误
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------
PACK_FORMAT_VERSION = "1.0"
SKILL_MARKER = "SKILL.md"

# 密钥类文件名黑名单(整个文件直接不打包)
SECRET_FILENAMES = {
    ".env", ".env.local", ".env.production", ".env.development",
    "auth.json", "credentials", "credentials.json", "credentials.yml",
    "id_rsa", "id_ed25519", "id_dsa", "known_hosts",
    "client_secret.json", "service_account.json", "service-account.json",
    "secrets.json", "secret.yaml", "secret.yml", "token.json", "tokens.json",
    "wp-config.php", ".netrc", ".pgpass", ".npmrc", ".pypirc",
}
SECRET_SUBSTR = ("secret", "credential", "credential", "token", "apikey", "api_key", "api-key")
SECRET_EXTS = {".pem", ".key", ".p12", ".pfx", ".ppk", ".asc", ".gpg", ".kdbx", ".jks", ".keystore"}

# 内容级红act:键名模式 → 把值替换为 <REDACTED>
# 兼容 YAML/TOML 的 `key: value`、`key = value` 与 JSON 的 `"key": "value"`(键名带引号)
REDACT_KEY_PATTERNS = [
    re.compile(r'(?i)\b(api[_-]?key|apikey|token|access[_-]?token|refresh[_-]?token|client[_-]?secret|'
               r'secret[_-]?key|secret|password|passwd|authorization|bearer|private[_-]?key|'
               r'signing[_-]?key|encryption[_-]?key|webhook[_-]?secret|session[_-]?token)'
               r'(\s*["\']?\s*[:=]\s*["\']?)([^"\'\s,;}]{6,})(["\']?)'),
]
# 值级红act:裸密钥串(不管键名)
REDACT_VALUE_PATTERNS = [
    re.compile(r'sk-[A-Za-z0-9_\-]{12,}'),
    re.compile(r'gh[pousr]_[A-Za-z0-9_]{20,}'),
    re.compile(r'AIza[0-9A-Za-z_\-]{20,}'),
    re.compile(r'AKIA[0-9A-Z]{16}'),
    re.compile(r'xox[baprs]-[0-9A-Za-z\-]{10,}'),
    re.compile(r'eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}'),  # JWT
    re.compile(r'Bearer\s+[A-Za-z0-9_\-\.]{16,}', re.I),
    re.compile(r'(?i)(api[_-]?key|token)\s*=\s*["\'][^"\']{8,}["\']'),
]

# 可打包的配置文件(内容红act),按 agent 分类
CONFIG_FILES = {
    "claude": ["settings.json", "settings.local.json"],
    "codex": ["config.toml"],
    "cursor": ["mcp.json"],
    "windsurf": ["mcp_config.json"],
    "opencode": ["opencode.json"],
    "gemini": ["settings.json"],
    "continue": ["config.json"],
}

CONFIG_REDACT_NAMES = ("settings.json", "config.toml", "config.json", "mcp.json", "mcp_config.json", "opencode.json", "agenthub.json", "auth.json")

# 会话导出大小上限
DEFAULT_MAX_SESSION_MB = 50
REDACTED_PLACEHOLDER = "<REDACTED-BY-PACK>"


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------
def log(msg: str, quiet: bool = False) -> None:
    if not quiet:
        print(msg, flush=True)


def is_secret_file(name: str) -> bool:
    """按文件名判断是否整个跳过(密钥文件)。"""
    base = Path(name).name
    if base in SECRET_FILENAMES:
        return True
    ext = Path(base).suffix.lower()
    if ext in SECRET_EXTS:
        return True
    low = base.lower()
    if any(s in low for s in ("secret", "credential")):
        return True
    if low.startswith(".env") or ".env." in low:
        return True
    return False


def redact_text(text: str) -> str:
    """内容级红act:把看起来像密钥的值替换为占位符。"""
    for pat in REDACT_KEY_PATTERNS:
        text = pat.sub(lambda m: m.group(1) + m.group(2) + REDACTED_PLACEHOLDER + m.group(4), text)
    for pat in REDACT_VALUE_PATTERNS:
        text = pat.sub(REDACTED_PLACEHOLDER, text)
    return text


def redact_file(src: Path, dst: Path) -> bool:
    """复制文件并对文本内容做红act。二进制文件原样复制。返回是否成功。"""
    try:
        raw = src.read_bytes()
    except OSError:
        return False
    # 判定文本:尝试 UTF-8 解码,失败则当作二进制
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            shutil.copyfile(src, dst)
            return True
    out = redact_text(text)
    dst.write_text(out, encoding="utf-8")
    return True


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
    except OSError:
        pass
    return h.hexdigest()


def home() -> Path:
    return Path.home()


def appdata() -> Path:
    if os.name == "nt":
        return Path(os.environ.get("APPDATA", str(home() / "AppData" / "Roaming")))
    return home()


def localappdata() -> Path:
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", str(home() / "AppData" / "Local")))
    return home() / ".local" / "share"


# ---------------------------------------------------------------------------
# Agent 探测与收集
# ---------------------------------------------------------------------------
def _collect_dir(src: Path, dst_root: Path, sub: str, quiet: bool) -> list[str]:
    """复制 src 目录下所有非密钥文件到 dst_root/sub/。返回收集到的相对路径列表。"""
    copied = []
    if not src.is_dir():
        return copied
    for p in sorted(src.rglob("*")):
        if p.is_dir():
            continue
        rel = p.relative_to(src)
        if is_secret_file(p.name) or any(part.startswith(".git") for part in rel.parts):
            continue
        if any(part in (".git", "node_modules", "__pycache__", ".hub", ".usage.json") for part in rel.parts):
            continue
        dst = dst_root / sub / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            if redact_file(p, dst):
                copied.append(str(rel))
        except OSError:
            continue
    log(f"  [{src.name}] {len(copied)} 文件", quiet)
    return copied


def _collect_file(src: Path, dst_root: Path, sub: str, quiet: bool) -> bool:
    """复制单个文件(红act)到 dst_root/sub/<原名>。"""
    if not src.is_file():
        return False
    if is_secret_file(src.name):
        return False
    dst = dst_root / sub / src.name
    dst.parent.mkdir(parents=True, exist_ok=True)
    ok = redact_file(src, dst)
    if ok:
        log(f"  [{src.name}] 已收集", quiet)
    return ok


def _collect_glob_files(glob_pattern: Path, dst_root: Path, sub: str, quiet: bool) -> int:
    n = 0
    for p in sorted(glob_pattern.parent.glob(glob_pattern.name)):
        if _collect_file(p, dst_root, sub, quiet):
            n += 1
    return n


def detect_hermes(roots: dict) -> dict | None:
    """Hermes: $HERMES_HOME 或 %LOCALAPPDATA%/hermes 或 ~/.hermes"""
    env_home = os.environ.get("HERMES_HOME")
    candidates = []
    if env_home:
        candidates.append(Path(env_home))
    candidates.append(localappdata() / "hermes")
    candidates.append(home() / ".hermes")
    for c in candidates:
        if (c / "config.yaml").is_file() or (c / "memories").is_dir():
            return {"home": c, "found": True}
    return {"home": candidates[0], "found": False}


def detect_agents() -> dict:
    """探测本机所有主流 agent,返回 {agent_name: {home, found, extra}}。"""
    h = home()
    ap = appdata()
    lap = localappdata()
    agents: dict = {}

    hermes_info = detect_hermes({})
    agents["hermes"] = hermes_info

    # Claude Code: ~/.claude (跨平台一致)
    agents["claude"] = {"home": h / ".claude", "found": (h / ".claude").is_dir()}

    # OpenAI Codex: ~/.codex
    agents["codex"] = {"home": h / ".codex", "found": (h / ".codex").is_dir()}

    # OpenCode: 配置在 ~/.config/opencode (win: %USERPROFILE%\.config\opencode),
    #           数据(会话 db)在 ~/.local/share/opencode
    cfg = h / ".config" / "opencode"
    agents["opencode"] = {
        "home": cfg,
        "data": lap / "opencode",
        "found": cfg.is_dir() or (lap / "opencode").is_dir(),
    }

    # Cursor: 配置 ~/.cursor (win 同), 应用数据 %APPDATA%/Cursor
    agents["cursor"] = {
        "home": h / ".cursor",
        "appdata": ap / "Cursor",
        "found": (h / ".cursor").is_dir() or (ap / "Cursor").is_dir(),
    }

    # Windsurf: ~/.codeium/windsurf
    agents["windsurf"] = {"home": h / ".codeium" / "windsurf", "found": (h / ".codeium" / "windsurf").is_dir()}

    # Gemini CLI: ~/.gemini
    agents["gemini"] = {"home": h / ".gemini", "found": (h / ".gemini").is_dir()}

    # Aider: ~/.aider.conf.yml + ~/.aider
    agents["aider"] = {
        "home": h / ".aider",
        "conf": h / ".aider.conf.yml",
        "found": (h / ".aider").is_dir() or (h / ".aider.conf.yml").is_file(),
    }

    # Continue: ~/.continue
    agents["continue"] = {"home": h / ".continue", "found": (h / ".continue").is_dir()}

    # Qwen Code: ~/.qwen
    agents["qwen"] = {"home": h / ".qwen", "found": (h / ".qwen").is_dir()}

    return agents


# ---------------------------------------------------------------------------
# 各 agent 的记忆/技能/规则收集逻辑
# ---------------------------------------------------------------------------
def collect_hermes(info: dict, root: Path, quiet: bool) -> list[str]:
    copied = []
    h = info["home"]
    # 记忆(核心)
    for name in ("MEMORY.md", "USER.md", "SOUL.md", "AGENTS.md"):
        p = h / "memories" / name
        if p.is_file():
            _collect_file(p, root, "memories/hermes", quiet)
            copied.append(f"memories/hermes/{name}")
        elif (h / name).is_file():
            _collect_file(h / name, root, "memories/hermes", quiet)
            copied.append(f"memories/hermes/{name}")
    # 技能 → 独立暂存区(去重阶段统一处理)
    n = _collect_dir(h / "skills", root, "_raw/hermes/skills", quiet)
    copied.append(f"_raw/hermes/skills/*({n} files)")
    # 配置(脱敏)
    for name in ("config.yaml",):
        p = h / name
        if p.is_file():
            _collect_file(p, root, "configs/hermes", quiet)
            copied.append(f"configs/hermes/{name}")
    return copied


def collect_claude(info: dict, root: Path, quiet: bool) -> list[str]:
    copied = []
    h = info["home"]
    # 全局记忆
    for name in ("CLAUDE.md",):
        p = h / name
        if p.is_file():
            _collect_file(p, root, "memories/claude", quiet)
            copied.append(f"memories/claude/{name}")
    # 用户规则
    _collect_dir(h / "rules", root, "memories/claude/rules", quiet)
    # 自动记忆(项目学习笔记)
    for m in sorted((h / "projects").glob("*/memory/*.md")) if (h / "projects").is_dir() else []:
        if is_secret_file(m.name):
            continue
        dst = root / "memories" / "claude" / "auto-memory" / m.parent.parent.name / m.name
        dst.parent.mkdir(parents=True, exist_ok=True)
        redact_file(m, dst)
        copied.append(str(dst.relative_to(root)))
    # 技能 → 独立暂存区
    n = _collect_dir(h / "skills", root, "_raw/claude/skills", quiet)
    copied.append(f"_raw/claude/skills/*({n} files)")
    # 自定义 slash 命令
    _collect_dir(h / "commands", root, "commands/claude", quiet)
    # 自定义 subagents
    _collect_dir(h / "agents", root, "agents/claude", quiet)
    # 配置(脱敏)
    for name in ("settings.json", "settings.local.json"):
        p = h / name
        if p.is_file():
            _collect_file(p, root, "configs/claude", quiet)
            copied.append(f"configs/claude/{name}")
    return copied


def collect_codex(info: dict, root: Path, quiet: bool) -> list[str]:
    copied = []
    h = info["home"]
    for name in ("AGENTS.md",):
        p = h / name
        if p.is_file():
            _collect_file(p, root, "memories/codex", quiet)
            copied.append(f"memories/codex/{name}")
    # 自定义提示词 (custom prompts)
    _collect_dir(h / "prompts", root, "prompts/codex", quiet)
    n = _collect_dir(h / "skills", root, "_raw/codex/skills", quiet)
    copied.append(f"_raw/codex/skills/*({n} files)")
    p = h / "config.toml"
    if p.is_file():
        _collect_file(p, root, "configs/codex", quiet)
        copied.append("configs/codex/config.toml")
    return copied


def collect_opencode(info: dict, root: Path, quiet: bool) -> list[str]:
    copied = []
    h = info["home"]
    if h.is_dir():
        for name in ("AGENTS.md",):
            p = h / name
            if p.is_file():
                _collect_file(p, root, "memories/opencode", quiet)
                copied.append(f"memories/opencode/{name}")
        n = _collect_dir(h / "skills", root, "_raw/opencode/skills", quiet)
        copied.append(f"_raw/opencode/skills/*({n} files)")
        _collect_dir(h / "agents", root, "agents/opencode", quiet)
        _collect_dir(h / "commands", root, "commands/opencode", quiet)
        p = h / "opencode.json"
        if p.is_file():
            _collect_file(p, root, "configs/opencode", quiet)
            copied.append("configs/opencode/opencode.json")
    return copied


def collect_cursor(info: dict, root: Path, quiet: bool) -> list[str]:
    copied = []
    h = info["home"]
    if h.is_dir():
        _collect_dir(h / "rules", root, "memories/cursor/rules", quiet)
        n = _collect_dir(h / "skills", root, "_raw/cursor/skills", quiet)
        copied.append(f"_raw/cursor/skills/*({n} files)")
        p = h / "mcp.json"
        if p.is_file():
            _collect_file(p, root, "configs/cursor", quiet)
            copied.append("configs/cursor/mcp.json")
    # Cursor 的项目级规则(AppData 里的 workspaceStorage 太杂,跳过)
    return copied


def collect_windsurf(info: dict, root: Path, quiet: bool) -> list[str]:
    copied = []
    h = info["home"]
    if h.is_dir():
        n = _collect_dir(h / "skills", root, "_raw/windsurf/skills", quiet)
        copied.append(f"_raw/windsurf/skills/*({n} files)")
        _collect_dir(h / "memories", root, "memories/windsurf", quiet)
        _collect_dir(h / "rules", root, "memories/windsurf/rules", quiet)
        p = h / "mcp_config.json"
        if p.is_file():
            _collect_file(p, root, "configs/windsurf", quiet)
            copied.append("configs/windsurf/mcp_config.json")
    return copied


def collect_gemini(info: dict, root: Path, quiet: bool) -> list[str]:
    copied = []
    h = info["home"]
    if h.is_dir():
        for name in ("GEMINI.md", "gemini.md"):
            p = h / name
            if p.is_file():
                _collect_file(p, root, "memories/gemini", quiet)
                copied.append(f"memories/gemini/{name}")
        n = _collect_dir(h / "skills", root, "_raw/gemini/skills", quiet)
        copied.append(f"_raw/gemini/skills/*({n} files)")
        p = h / "settings.json"
        if p.is_file():
            _collect_file(p, root, "configs/gemini", quiet)
            copied.append("configs/gemini/settings.json")
    return copied


def collect_aider(info: dict, root: Path, quiet: bool) -> list[str]:
    copied = []
    conf = info.get("conf")
    if conf and conf.is_file():
        _collect_file(conf, root, "configs/aider", quiet)
        copied.append("configs/aider/.aider.conf.yml")
    h = info["home"]
    if h.is_dir():
        for name in ("CONVENTIONS.md", "conventions.md"):
            p = h / name
            if p.is_file():
                _collect_file(p, root, "memories/aider", quiet)
                copied.append(f"memories/aider/{name}")
    return copied


def collect_continue(info: dict, root: Path, quiet: bool) -> list[str]:
    copied = []
    h = info["home"]
    if h.is_dir():
        p = h / "config.json"
        if p.is_file():
            _collect_file(p, root, "configs/continue", quiet)
            copied.append("configs/continue/config.json")
        n = _collect_dir(h / "skills", root, "_raw/continue/skills", quiet)
        copied.append(f"_raw/continue/skills/*({n} files)")
    return copied


def collect_qwen(info: dict, root: Path, quiet: bool) -> list[str]:
    copied = []
    h = info["home"]
    if h.is_dir():
        n = _collect_dir(h / "skills", root, "_raw/qwen/skills", quiet)
        copied.append(f"_raw/qwen/skills/*({n} files)")
    return copied


COLLECTORS = {
    "hermes": collect_hermes,
    "claude": collect_claude,
    "codex": collect_codex,
    "opencode": collect_opencode,
    "cursor": collect_cursor,
    "windsurf": collect_windsurf,
    "gemini": collect_gemini,
    "aider": collect_aider,
    "continue": collect_continue,
    "qwen": collect_qwen,
}


# ---------------------------------------------------------------------------
# 项目级规则收集(AGENTS.md / CLAUDE.md / .cursorrules 等)
# ---------------------------------------------------------------------------
PROJECT_RULE_NAMES = ("AGENTS.md", "CLAUDE.md", "GEMINI.md", ".cursorrules")
PROJECT_RULE_DIRS = (".cursor/rules", ".windsurf/rules", ".claude/rules", ".github/instructions", ".github/copilot-instructions.md")


def collect_project_rules(project_dirs: list[Path], root: Path, quiet: bool) -> list[str]:
    copied = []
    for proj in project_dirs:
        proj = proj.expanduser().resolve()
        if not proj.is_dir():
            continue
        proj_name = proj.name or "project"
        dst_dir = root / "rules" / proj_name
        for name in PROJECT_RULE_NAMES:
            p = proj / name
            if p.is_file() and not is_secret_file(p.name):
                dst = dst_dir / name
                dst.parent.mkdir(parents=True, exist_ok=True)
                redact_file(p, dst)
                copied.append(str(dst.relative_to(root)))
        # 规则子目录
        for sub in (".cursor/rules", ".windsurf/rules", ".claude/rules", ".github/instructions"):
            d = proj / sub
            if d.is_dir():
                for p in sorted(d.rglob("*")):
                    if p.is_file() and not is_secret_file(p.name):
                        dst = dst_dir / sub / p.relative_to(d)
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        redact_file(p, dst)
                        copied.append(str(dst.relative_to(root)))
        # copilot-instructions.md
        p = proj / ".github" / "copilot-instructions.md"
        if p.is_file():
            dst = dst_dir / ".github" / "copilot-instructions.md"
            dst.parent.mkdir(parents=True, exist_ok=True)
            redact_file(p, dst)
            copied.append(str(dst.relative_to(root)))
    if copied:
        log(f"  [项目规则] {len(copied)} 文件", quiet)
    return copied


# ---------------------------------------------------------------------------
# 会话导出(可选,脱敏)
# ---------------------------------------------------------------------------
def export_sessions(agents: dict, root: Path, max_mb: int, quiet: bool) -> list[str]:
    copied = []
    budget = max_mb * 1024 * 1024
    used = 0

    # Hermes: 用官方 CLI 导出(带 --redact),jsonl 输出目标是单文件
    hermes_info = agents.get("hermes", {})
    if hermes_info.get("found"):
        try:
            out_dir = root / "sessions" / "hermes"
            out_dir.mkdir(parents=True, exist_ok=True)
            out_file = out_dir / "hermes-sessions.jsonl"
            r = subprocess.run(
                ["hermes", "sessions", "export", "--format", "jsonl", "--redact",
                 "--newer-than", "180d", "-y", str(out_file)],
                capture_output=True, text=True, timeout=600,
            )
            if r.returncode == 0 and out_file.is_file():
                n_sessions = out_file.read_text(encoding="utf-8", errors="ignore").count("\n")
                log(f"  [hermes sessions] 导出 {n_sessions} 个会话", quiet)
                copied.append("sessions/hermes/hermes-sessions.jsonl")
                used += out_file.stat().st_size
            else:
                log(f"  [hermes sessions] 导出失败(跳过): {r.stderr.strip()[:120]}", quiet)
        except (OSError, subprocess.TimeoutExpired) as e:
            log(f"  [hermes sessions] 导出异常(跳过): {e}", quiet)

    # Claude Code: ~/.claude/projects/*/*.jsonl,逐个红act
    claude_h = agents.get("claude", {}).get("home")
    if claude_h and (claude_h / "projects").is_dir():
        dst_dir = root / "sessions" / "claude"
        dst_dir.mkdir(parents=True, exist_ok=True)
        n = 0
        for p in sorted((claude_h / "projects").glob("*/*.jsonl")):
            if p.stat().st_size > 5 * 1024 * 1024 or used > budget:
                continue
            dst = dst_dir / p.parent.name[:16] / p.name
            dst.parent.mkdir(parents=True, exist_ok=True)
            if redact_file(p, dst):
                n += 1
                used += dst.stat().st_size
        if n:
            log(f"  [claude sessions] {n} 个会话", quiet)
            copied.append(f"sessions/claude/*({n} jsonl)")

    # Codex: ~/.codex/sessions/*.jsonl
    codex_h = agents.get("codex", {}).get("home")
    if codex_h and (codex_h / "sessions").is_dir():
        dst_dir = root / "sessions" / "codex"
        dst_dir.mkdir(parents=True, exist_ok=True)
        n = 0
        for p in sorted((codex_h / "sessions").glob("*.jsonl")):
            if p.stat().st_size > 5 * 1024 * 1024 or used > budget:
                continue
            dst = dst_dir / p.name
            if redact_file(p, dst):
                n += 1
                used += dst.stat().st_size
        if n:
            log(f"  [codex sessions] {n} 个会话", quiet)
            copied.append(f"sessions/codex/*({n} jsonl)")

    return copied


# ---------------------------------------------------------------------------
# skills 去重 + manifest 生成
# ---------------------------------------------------------------------------
def dedupe_skills(root: Path, quiet: bool) -> dict:
    """把 _raw/<agent>/skills/ 下各 agent 的技能按 (技能名, SKILL.md sha256) 去重。

    支持嵌套结构(如 hermes 的 skills/<category>/<skill>/ 与 skills/<skill>/ 并存)。
    归一化为 skills/<name>/ 平铺结构;manifest 记录该技能在哪些 agent 存在。
    同一技能名不同内容(hash 不同)时保留两者,重名追加 -<hash8> 后缀。
    """
    raw_root = root / "_raw"
    if not raw_root.is_dir():
        return {}

    by_key: dict[tuple, dict] = {}  # (name, hash) -> record
    order: list[tuple] = []

    # 递归查找所有含 SKILL.md 的技能目录
    for agent_dir in sorted(raw_root.iterdir()):
        if not agent_dir.is_dir():
            continue
        agent_tag = agent_dir.name
        skills_base = agent_dir / "skills"
        if not skills_base.is_dir():
            continue
        for sm in sorted(skills_base.rglob("SKILL.md")):
            # 技能目录 = SKILL.md 所在目录;若上层是 category(hermes 结构)则 skill 名用 SKILL.md 所在目录名
            skill_dir = sm.parent
            name = skill_dir.name
            h = sha256_of(sm)
            key = (name, h)
            if key not in by_key:
                by_key[key] = {"name": name, "hash": h, "agents": set(), "dirs": []}
                order.append(key)
            by_key[key]["agents"].add(agent_tag)
            by_key[key]["dirs"].append(skill_dir)

    if not order:
        return {}

    # 归一化到 skills/<name>/;同名不同 hash 时加后缀。
    # 同一技能在多个 agent 的副本:资源文件取并集(先到者优先,不覆盖)。
    out_root = root / "skills"
    out_root.mkdir(parents=True, exist_ok=True)
    name_counts: dict[str, int] = {}
    result: dict[str, list[str]] = {}
    for key in order:
        rec = by_key[key]
        n = name_counts.get(rec["name"], 0)
        name_counts[rec["name"]] = n + 1
        out_name = rec["name"] if n == 0 else f"{rec['name']}__{rec['hash'][:8]}"
        dst_dir = out_root / out_name
        dst_dir.mkdir(parents=True, exist_ok=True)
        for src_dir in rec["dirs"]:
            for p in sorted(src_dir.rglob("*")):
                if p.is_dir():
                    continue
                rel = p.relative_to(src_dir)
                if is_secret_file(p.name) or ".git" in rel.parts or "__pycache__" in rel.parts:
                    continue
                dst = dst_dir / rel
                if dst.exists():  # 资源并集:先到者优先
                    continue
                dst.parent.mkdir(parents=True, exist_ok=True)
                redact_file(p, dst)
        result[out_name] = {"agents": sorted(rec["agents"])}
        log(f"  [skill] {out_name} (agents: {','.join(sorted(rec['agents']))})", quiet)

    # 清理暂存区
    shutil.rmtree(raw_root, ignore_errors=True)
    return result


# ---------------------------------------------------------------------------
# RESTORE.md 生成
# ---------------------------------------------------------------------------
def gen_restore_md(agents_packed: list[str], skill_map: dict, secrets_needed: list[str], with_sessions: bool, root: Path) -> None:
    lines = [
        "# 恢复指南 — Agent 状态迁移包",
        "",
        f"> 本包由 pack_state.py 生成,格式版本 {PACK_FORMAT_VERSION}。",
        "> **密钥已全部剔除**,所有 `api_key`/`token`/`password` 等字段已替换为 `<REDACTED-BY-PACK>`,",
        "> 恢复后必须重新配置密钥才能使用。",
        "",
        "## 1. 包内容",
        "",
        "| 目录 | 内容 |",
        "|---|---|",
        "| `memories/` | 各 agent 的记忆文件(MEMORY.md / CLAUDE.md / AGENTS.md / 用户规则 / 自动记忆) |",
        "| `skills/` | 技能(已按 SKILL.md 去重,含全部资源文件) |",
        "| `rules/` | 项目级规则(AGENTS.md / CLAUDE.md / .cursorrules / copilot-instructions 等) |",
        "| `configs/` | 配置(已脱敏,密钥处为占位符) |",
        f"| `sessions/` | 会话历史(已脱敏){'(已导出)' if with_sessions else '(未导出,用 --with-sessions 开启)'} |",
        "",
        "## 2. 快速恢复(推荐)",
        "",
        "```bash",
        "# 在目标机器上,把 zip 解压到任意目录,然后:",
        f"python restore_state.py {root.name}.zip --target hermes,claude,cursor  # 按需选目标 agent",
        "```",
        "",
        "restore_state.py 会自动探测目标机器上已安装的 agent,把记忆/技能/规则写回对应目录。",
        "**配置(configs/)和会话(sessions/)默认不覆盖**,需要手动确认。",
        "",
        "## 3. 手动恢复(逐 agent)",
        "",
    ]
    for agent in agents_packed:
        lines.append(f"### {agent}")
        lines.append("")
        lines.append("```bash")
        if agent == "hermes":
            lines.append("# 记忆:复制到 $HERMES_HOME/memories/ (Windows: %LOCALAPPDATA%\\hermes\\memories\\)")
            lines.append("# 技能:复制到 $HERMES_HOME/skills/  → 运行 hermes skills list 验证")
        elif agent == "claude":
            lines.append("# 记忆:复制到 ~/.claude/CLAUDE.md 与 ~/.claude/rules/")
            lines.append("# 技能:复制到 ~/.claude/skills/  → claude 中自然语言即可调用")
        elif agent == "codex":
            lines.append("# 记忆:复制到 ~/.codex/AGENTS.md")
            lines.append("# 技能:复制到 ~/.codex/skills/  (若目录不存在则创建)")
        elif agent == "opencode":
            lines.append("# 记忆:复制到 ~/.config/opencode/AGENTS.md")
            lines.append("# 技能:复制到 ~/.config/opencode/skills/")
        elif agent == "cursor":
            lines.append("# 规则:复制到 ~/.cursor/rules/")
            lines.append("# 技能:复制到 ~/.cursor/skills/  → 重启 Cursor 生效")
        elif agent == "windsurf":
            lines.append("# 规则:复制到 ~/.codeium/windsurf/rules/")
            lines.append("# 技能:复制到 ~/.codeium/windsurf/skills/")
        elif agent == "gemini":
            lines.append("# 记忆:复制到 ~/.gemini/GEMINI.md")
            lines.append("# 技能:复制到 ~/.gemini/skills/")
        elif agent == "aider":
            lines.append("# 记忆:复制到 ~/.aider/CONVENTIONS.md")
            lines.append("# 配置:复制到 ~/.aider.conf.yml(检查密钥)")
        elif agent == "continue":
            lines.append("# 配置:复制到 ~/.continue/config.json(检查密钥)")
        else:
            lines.append("# 参考 restore_state.py 的映射表")
        lines.append("```")
        lines.append("")

    lines += [
        "## 4. 必须重新配置的密钥",
        "",
        "以下密钥已在打包时剔除,请在目标机器重新配置:",
        "",
    ]
    if secrets_needed:
        for s in secrets_needed:
            lines.append(f"- `{s}`")
    else:
        lines.append("- (打包时未发现命名密钥,但请检查 configs/ 中所有 `<REDACTED-BY-PACK>` 占位符)")
    lines.append("")
    lines += [
        "## 5. 会话恢复(恢复到上一轮对话)",
        "",
        "- **Hermes**: `hermes sessions export` 导出的 jsonl 在 `sessions/hermes/`,可直接 `hermes --resume` 对应的会话 id(需先 `hermes import` 或用 restore 脚本)。",
        "- **Claude Code**: `sessions/claude/` 的 jsonl 复制回 `~/.claude/projects/`,`claude --resume` 即可续聊。",
        "- **Codex**: `sessions/codex/` 的 jsonl 复制回 `~/.codex/sessions/`,`codex --resume` 可续聊。",
        "- **通用**: 会话只是参考文本;更可靠的是把 `memories/` 内容喂给 agent 让它『学习』后再开始新会话。",
        "",
        "## 6. 注意",
        "",
        "- 配置文件(configs/)含机器特定内容(路径、端口、MCP 地址),恢复后务必人工检查。",
        "- MCP 服务器配置中的命令路径可能因机器而异,需调整。",
        "- 打包器不会打包 `.env`、`auth.json`、`*.pem`、`*.key` 等任何密钥文件。",
    ]
    (root / "RESTORE.md").write_text("\n".join(lines), encoding="utf-8")


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description="跨 agent 状态迁移打包器")
    ap.add_argument("-o", "--output", help="输出 zip 路径(默认 ./agent-state-pack-<日期>.zip)")
    ap.add_argument("--with-sessions", action="store_true", help="同时导出会话历史(脱敏)")
    ap.add_argument("--max-session-mb", type=int, default=DEFAULT_MAX_SESSION_MB, help="会话导出大小上限 MB")
    ap.add_argument("--project-dir", action="append", default=[], help="额外收集项目级规则(AGENTS.md 等),可重复")
    ap.add_argument("--include-hermes", action="store_true", help="即使 Hermes 未安装也扫描默认路径")
    ap.add_argument("--quiet", action="store_true", help="静默模式")
    ap.add_argument("--list-agents", action="store_true", help="只列出探测到的 agent,不打包")
    args = ap.parse_args()

    quiet = args.quiet
    agents = detect_agents()

    found = [name for name, info in agents.items() if info.get("found")]
    if args.include_hermes:
        agents["hermes"]["found"] = True
        if "hermes" not in found:
            found.append("hermes")
    if args.list_agents:
        print("探测到的 agent:")
        for name, info in agents.items():
            mark = "✓" if info.get("found") else "—"
            extra = ""
            if name == "opencode" and info.get("found"):
                extra = f"  data={info.get('data')}"
            print(f"  {mark} {name:10s} {info.get('home', '')}{extra}")
        return 0

    if not found:
        print("未探测到任何已安装的 agent(可加 --include-hermes 强制扫描 Hermes)。", file=sys.stderr)
        return 1

    log(f"探测到 agent: {', '.join(sorted(found))}", quiet)

    # 工作目录
    work = Path(tempfile.mkdtemp(prefix="agent-state-pack-"))
    try:
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        out_path = Path(args.output) if args.output else Path(f"agent-state-pack-{stamp}.zip")
        out_path = out_path.resolve()

        manifest = {
            "format_version": PACK_FORMAT_VERSION,
            "created_at": datetime.datetime.now().isoformat(timespec="seconds"),
            "host": platform.node(),
            "os": f"{platform.system()} {platform.release()}",
            "agents": {},
            "skills": {},
            "secrets_redacted": True,
            "sessions_included": args.with_sessions,
        }

        # 1. 收集各 agent
        for name in sorted(found):
            info = agents[name]
            if not info.get("found"):
                continue
            log(f"[{name}] 收集...", quiet)
            try:
                items = COLLECTORS[name](info, work, quiet)
                manifest["agents"][name] = {"home": str(info.get("home", "")), "items": items}
            except Exception as e:  # noqa: BLE001
                log(f"[{name}] 收集失败: {e}", quiet)
                manifest["agents"][name] = {"home": str(info.get("home", "")), "error": str(e)}

        # 2. 项目规则
        if args.project_dir:
            collect_project_rules([Path(d) for d in args.project_dir], work, quiet)

        # 3. 会话(可选)
        if args.with_sessions:
            log("[sessions] 导出(脱敏)...", quiet)
            export_sessions(agents, work, args.max_session_mb, quiet)

        # 4. skills 去重
        log("[skills] 去重...", quiet)
        skill_map = dedupe_skills(work, quiet)
        manifest["skills"] = skill_map

        # 5. 密钥命名清单(用于 RESTORE.md)
        secrets_needed = []
        for ag, cfs in CONFIG_FILES.items():
            for cf in cfs:
                p = work / "configs" / ag / cf
                if p.is_file():
                    secrets_needed.append(f"{ag}:{cf}")

        # 6. RESTORE.md
        gen_restore_md(sorted(found), skill_map, secrets_needed, args.with_sessions, work)

        # 7. manifest.json
        (work / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

        # 8. 打包
        out_path.parent.mkdir(parents=True, exist_ok=True)
        total = 0
        with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for p in sorted(work.rglob("*")):
                if p.is_file():
                    zf.write(p, p.relative_to(work).as_posix())
                    total += 1
        size_mb = out_path.stat().st_size / 1024 / 1024
        log(f"完成: {out_path} ({total} 文件, {size_mb:.1f} MB)", quiet)
        log(f"恢复: 解压后运行 python restore_state.py {out_path.name} --target <agents>", quiet)
        log(f"或阅读包内 RESTORE.md。密钥需重新配置。", quiet)
        return 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
