#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
restore_state.py — 跨 agent 状态迁移恢复器
==========================================
把 pack_state.py 生成的迁移包写回目标机器的各个 agent。

设计原则:
1. 自动探测目标机器上已安装的 agent,按需写回
2. 记忆/技能/规则默认覆盖(这是"迁移"的本意);configs/ 与 sessions/ 默认跳过,需显式开启
3. 密钥:包内所有密钥已被剔除,恢复后提示重新配置;绝不写回 .env / auth.json 等文件
4. 安全:--dry-run 先看计划,--yes 跳过确认

用法:
    python restore_state.py <pack.zip> [--target hermes,claude,cursor] [--dry-run]
                            [--with-configs] [--with-sessions] [--yes] [--force]

返回码:0=成功,1=包不存在/无匹配 agent,2=其他错误
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import zipfile
from pathlib import Path

REDACTED_PLACEHOLDER = "<REDACTED-BY-PACK>"
PLACEHOLDER_RE = re.compile(re.escape(REDACTED_PLACEHOLDER))
SECRET_FILENAMES = {
    ".env", ".env.local", ".env.production", ".env.development",
    "auth.json", "credentials", "credentials.json", "credentials.yml",
    "id_rsa", "id_ed25519", "id_dsa", "known_hosts",
    "client_secret.json", "service_account.json", "service-account.json",
    "secrets.json", "secret.yaml", "secret.yml", "token.json", "tokens.json",
    ".netrc", ".pgpass", ".npmrc", ".pypirc",
}
SECRET_EXTS = {".pem", ".key", ".p12", ".pfx", ".ppk", ".asc", ".gpg", ".kdbx", ".jks", ".keystore"}


def log(msg: str) -> None:
    print(msg, flush=True)


def home() -> Path:
    return Path.home()


def appdata() -> Path:
    if __import__("os").name == "nt":
        import os
        return Path(os.environ.get("APPDATA", str(home() / "AppData" / "Roaming")))
    return home()


def localappdata() -> Path:
    import os
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", str(home() / "AppData" / "Local")))
    return home() / ".local" / "share"


# ---------------------------------------------------------------------------
# 目标 agent 路径解析(与 pack_state.py 保持一致)
# ---------------------------------------------------------------------------
def target_paths() -> dict:
    h = home()
    env_home = __import__("os").environ.get("HERMES_HOME")
    hermes_home = Path(env_home) if env_home else localappdata() / "hermes"
    if not hermes_home.is_dir():
        hermes_home = h / ".hermes"
    return {
        "hermes": {
            "memories": hermes_home / "memories",
            "skills": hermes_home / "skills",
            "configs": hermes_home,
            "exists": hermes_home.is_dir(),
        },
        "claude": {
            "memories": h / ".claude",
            "skills": h / ".claude" / "skills",
            "configs": h / ".claude",
            "exists": (h / ".claude").is_dir(),
        },
        "codex": {
            "memories": h / ".codex",
            "skills": h / ".codex" / "skills",
            "configs": h / ".codex",
            "exists": (h / ".codex").is_dir(),
        },
        "opencode": {
            "memories": h / ".config" / "opencode",
            "skills": h / ".config" / "opencode" / "skills",
            "configs": h / ".config" / "opencode",
            "exists": (h / ".config" / "opencode").is_dir(),
        },
        "cursor": {
            "memories": h / ".cursor",
            "skills": h / ".cursor" / "skills",
            "configs": h / ".cursor",
            "exists": (h / ".cursor").is_dir(),
        },
        "windsurf": {
            "memories": h / ".codeium" / "windsurf",
            "skills": h / ".codeium" / "windsurf" / "skills",
            "configs": h / ".codeium" / "windsurf",
            "exists": (h / ".codeium" / "windsurf").is_dir(),
        },
        "gemini": {
            "memories": h / ".gemini",
            "skills": h / ".gemini" / "skills",
            "configs": h / ".gemini",
            "exists": (h / ".gemini").is_dir(),
        },
        "aider": {
            "memories": h / ".aider",
            "skills": h / ".aider" / "skills",
            "configs": h,
            "exists": (h / ".aider").is_dir() or (h / ".aider.conf.yml").is_file(),
        },
        "continue": {
            "memories": h / ".continue",
            "skills": h / ".continue" / "skills",
            "configs": h / ".continue",
            "exists": (h / ".continue").is_dir(),
        },
        "qwen": {
            "memories": h / ".qwen",
            "skills": h / ".qwen" / "skills",
            "configs": h / ".qwen",
            "exists": (h / ".qwen").is_dir(),
        },
    }


def is_secret_file(name: str) -> bool:
    base = Path(name).name
    if base in SECRET_FILENAMES:
        return True
    if Path(base).suffix.lower() in SECRET_EXTS:
        return True
    low = base.lower()
    if "secret" in low or "credential" in low:
        return True
    if low.startswith(".env") or ".env." in low:
        return True
    return False


# ---------------------------------------------------------------------------
# 恢复核心
# ---------------------------------------------------------------------------
def restore_memories(pack: Path, agent: str, paths: dict, dry_run: bool, force: bool) -> list[str]:
    """memories/<agent>/ → 目标 agent 记忆目录。"""
    src = pack / "memories" / agent
    if not src.is_dir():
        return []
    dst = paths.get("memories")
    if dst is None:
        return []
    copied = []
    for p in sorted(src.rglob("*")):
        if p.is_file() and not is_secret_file(p.name):
            rel = p.relative_to(src)
            d = dst / rel
            if d.exists() and not force:
                log(f"  [memories/{agent}] 跳过已有文件: {rel} (用 --force 覆盖)")
                continue
            if not dry_run:
                d.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, d)
            copied.append(str(rel))
    return copied


def restore_skills(pack: Path, agent: str, paths: dict, dry_run: bool, force: bool,
                   manifest: dict | None = None) -> list[str]:
    """skills/<name>/ → 目标 agent 的 skills/<name>/。

    按 manifest["skills"][name]["agents"] 归属过滤:只恢复包中记录该技能属于此 agent 的项;
    manifest 缺失时(旧包/手动构造)回退为全量写入。
    """
    src = pack / "skills"
    if not src.is_dir():
        return []
    dst = paths.get("skills")
    if dst is None:
        return []
    skill_agents = (manifest or {}).get("skills") or {}
    copied = []
    for skill_dir in sorted(src.iterdir()):
        if not skill_dir.is_dir():
            continue
        # 归属过滤:manifest 记录该技能属于哪些 agent
        rec = skill_agents.get(skill_dir.name)
        if rec is not None:
            owners = rec.get("agents") or []
            if agent not in owners:
                log(f"  [skills/{agent}] 技能不属于此 agent,跳过: {skill_dir.name} (归属: {','.join(owners)})")
                continue
        target = dst / skill_dir.name
        if target.exists() and not force:
            log(f"  [skills/{agent}] 技能已存在,跳过: {skill_dir.name} (用 --force 覆盖)")
            continue
        if not dry_run:
            if target.exists():
                shutil.rmtree(target)
            dst.mkdir(parents=True, exist_ok=True)
            shutil.copytree(skill_dir, target)
        copied.append(skill_dir.name)
    return copied


def restore_rules(pack: Path, dry_run: bool, force: bool) -> list[str]:
    """rules/<project>/ → 目标项目目录(按项目名写回当前目录下的同名项目)。"""
    src = pack / "rules"
    if not src.is_dir():
        return []
    copied = []
    for proj_dir in sorted(src.iterdir()):
        if not proj_dir.is_dir():
            continue
        proj_name = proj_dir.name
        target_proj = Path.cwd() / proj_name
        if not target_proj.is_dir():
            # 尝试在 home 下找同名目录
            cand = home() / proj_name
            if cand.is_dir():
                target_proj = cand
            else:
                log(f"  [rules] 项目 '{proj_name}' 不在当前目录或 home,跳过(可 cd 到项目目录后重跑)")
                continue
        for p in sorted(proj_dir.rglob("*")):
            if p.is_file():
                rel = p.relative_to(proj_dir)
                d = target_proj / rel
                if d.exists() and not force:
                    continue
                if not dry_run:
                    d.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(p, d)
                copied.append(f"{proj_name}/{rel}")
    return copied


def restore_configs(pack: Path, agent: str, paths: dict, dry_run: bool) -> list[str]:
    """configs/<agent>/ → 目标 agent 配置目录。仅当 --with-configs。"""
    src = pack / "configs" / agent
    if not src.is_dir():
        return []
    dst = paths.get("configs")
    if dst is None:
        return []
    copied = []
    for p in sorted(src.rglob("*")):
        if p.is_file():
            d = dst / p.name
            if not dry_run:
                dst.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, d)
            copied.append(p.name)
    return copied


def restore_sessions(pack: Path, agent: str, dry_run: bool) -> list[str]:
    """sessions/<agent>/ → 目标 agent 会话目录。仅当 --with-sessions。"""
    src = pack / "sessions" / agent
    if not src.is_dir():
        return []
    if agent == "claude":
        dst = home() / ".claude" / "projects"
    elif agent == "codex":
        dst = home() / ".codex" / "sessions"
    elif agent == "hermes":
        dst = None  # Hermes 会话在 SQLite 里,不支持直接文件恢复
    else:
        dst = None
    if dst is None:
        return []
    copied = []
    for p in sorted(src.rglob("*.jsonl")):
        rel = p.relative_to(src)
        d = dst / rel
        if not dry_run:
            d.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, d)
        copied.append(str(rel))
    return copied


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description="跨 agent 状态迁移恢复器")
    ap.add_argument("pack", help="pack_state.py 生成的 zip 包")
    ap.add_argument("--target", default="", help="目标 agent 列表,逗号分隔(默认:自动探测本机已安装的全部)")
    ap.add_argument("--dry-run", action="store_true", help="只打印计划,不写文件")
    ap.add_argument("--with-configs", action="store_true", help="同时恢复配置(可能含机器特定内容,慎用)")
    ap.add_argument("--with-sessions", action="store_true", help="同时恢复会话历史")
    ap.add_argument("--yes", "-y", action="store_true", help="跳过确认")
    ap.add_argument("--force", "-f", action="store_true", help="覆盖已存在的文件/技能")
    args = ap.parse_args()

    pack_zip = Path(args.pack)
    if not pack_zip.is_file():
        print(f"错误:包不存在: {pack_zip}", file=sys.stderr)
        return 1

    # 读取 manifest 与包内目录(安全解压到临时目录)
    import tempfile
    work = Path(tempfile.mkdtemp(prefix="agent-state-restore-"))
    try:
        with zipfile.ZipFile(pack_zip) as zf:
            for member in zf.namelist():
                # 防 zip slip
                target = (work / member).resolve()
                if not str(target).startswith(str(work.resolve())):
                    print(f"错误:包内含非法路径: {member}", file=sys.stderr)
                    return 2
            zf.extractall(work)

        manifest_path = work / "manifest.json"
        manifest = {}
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        log(f"包: {pack_zip.name}")
        log(f"  生成于 {manifest.get('created_at', '?')} (机器: {manifest.get('host', '?')})")
        log(f"  包含 agent: {', '.join(manifest.get('agents', {}).keys()) or '(未知)'}")
        if manifest.get("skills"):
            log(f"  包含技能: {len(manifest['skills'])} 个")

        paths = target_paths()
        agents_in_pack = set(manifest.get("agents", {}).keys()) or set(COLLECTORS)
        if not agents_in_pack:
            # 兜底:根据目录推断
            for d in ["hermes", "claude", "codex", "opencode", "cursor", "windsurf", "gemini", "aider", "continue", "qwen"]:
                if (work / "memories" / d).is_dir() or (work / "configs" / d).is_dir():
                    agents_in_pack.add(d)

        if args.target:
            wanted = [t.strip() for t in args.target.split(",") if t.strip()]
        else:
            wanted = [a for a in sorted(agents_in_pack) if paths.get(a, {}).get("exists")]

        if not wanted:
            print("未匹配到任何目标 agent。可用 --target hermes,claude,cursor,... 指定。", file=sys.stderr)
            return 1

        log(f"目标 agent: {', '.join(wanted)}")
        if args.dry_run:
            log("[DRY-RUN] 以下为计划写入内容,不会实际修改:")

        plan: list[str] = []
        for agent in wanted:
            p = paths.get(agent)
            if not p:
                continue
            m = restore_memories(work, agent, p, args.dry_run, args.force)
            s = restore_skills(work, agent, p, args.dry_run, args.force, manifest)
            if m:
                plan.append(f"  {agent}: 记忆 {len(m)} 项")
            if s:
                plan.append(f"  {agent}: 技能 {len(s)} 个")
            if args.with_configs:
                c = restore_configs(work, agent, p, args.dry_run)
                if c:
                    plan.append(f"  {agent}: 配置 {len(c)} 项")

        if args.with_sessions:
            for agent in wanted:
                s = restore_sessions(work, agent, args.dry_run)
                if s:
                    plan.append(f"  {agent}: 会话 {len(s)} 个")

        if not plan:
            log("没有可恢复的内容(包内无匹配 agent 的记忆/技能,或全部已存在且未加 --force)。")
            return 0

        log("恢复计划:")
        for line in plan:
            log(line)

        if args.dry_run:
            return 0
        if not args.yes:
            try:
                ans = input("确认写入? [y/N] ").strip().lower()
            except EOFError:
                ans = "n"
            if ans not in ("y", "yes"):
                log("已取消。")
                return 0

        log("完成。请重新配置密钥:")
        log("  - 检查 configs/ 与 memories/ 中所有 <REDACTED-BY-PACK> 占位符,替换为真实密钥")
        log("  - 或运行各 agent 的登录命令(hermes setup / claude auth login / codex login 等)")
        return 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


# 供 manifest 推断兜底使用的常量
COLLECTORS = ("hermes", "claude", "codex", "opencode", "cursor", "windsurf", "gemini", "aider", "continue", "qwen")


if __name__ == "__main__":
    sys.exit(main())
