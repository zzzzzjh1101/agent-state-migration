#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""hermes-verify-agent-migration.py — agent-state-migration skill 的 ad-hoc 回归验证。

在隔离的 tempfile 目录构造模拟 agent 环境(含密钥文件、跨 agent 共享技能、
Hermes 嵌套技能结构、项目规则),验证:
  A. pack_state.py:收集 → 去重 → 脱敏 → manifest
  B. restore_state.py:按归属恢复 → 密钥占位符 → 文件写回 → dry-run 无副作用
不触碰真实用户目录。运行: python hermes-verify-agent-migration.py
"""
import json
import shutil
import sys
import tempfile
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SKILL_DIR))
import pack_state
import restore_state

FAKE_KEY = "sk-REAL1234567890abcdef0123456789"
FAKE_TOKEN = "sk-abcdef1234567890abcdef"          # 标准 sk- 前缀 → 值级模式
FAKE_CUSTOM = "zz-custom-secret-value-1234567890"  # 自定义前缀 → 仅键名模式
results = []


def check(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, bool(cond)))
    mark = "PASS" if cond else "FAIL"
    print(f"  [{mark}] {name}" + (f" — {detail}" if detail and not cond else ""))


def w(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def build_fake_home(base: Path) -> None:
    # --- Hermes:嵌套 skills/<category>/<skill>/,含 .env 密钥文件 ---
    w(base / "hermes" / "memories" / "MEMORY.md", f"# Memory\nprefer tabs\napi_key: {FAKE_KEY}\n")
    w(base / "hermes" / "memories" / "USER.md", "# User\nname: tester\n")
    w(base / "hermes" / "SOUL.md", "# Soul\nbe concise\n")
    w(base / "hermes" / "skills" / "ai-video" / "shared-skill" / "SKILL.md",
      f"# shared-skill\n\nUse when testing.\n\n## Steps\n1. run `tool --key {FAKE_TOKEN}`\n")
    w(base / "hermes" / "skills" / "ai-video" / "shared-skill" / "scripts" / "run.py", f"TOKEN = '{FAKE_TOKEN}'\n")
    w(base / "hermes" / "skills" / "research" / "hermes-only" / "SKILL.md", "# hermes-only\n\nHermes 独有技能。\n")
    w(base / "hermes" / "config.yaml", f"model:\n  api_key: {FAKE_KEY}\n  name: deepseek\n")
    w(base / "hermes" / ".env", f"ANTHROPIC_API_KEY={FAKE_KEY}\n")  # 必须被剔除

    # --- Claude Code:平铺 skills/,共享技能副本 + 独有技能 + JSON 键名带引号 ---
    w(base / "claude" / "CLAUDE.md", "# Claude Memory\n2-space indent\n")
    w(base / "claude" / "skills" / "shared-skill" / "SKILL.md",
      f"# shared-skill\n\nUse when testing.\n\n## Steps\n1. run `tool --key {FAKE_TOKEN}`\n")  # 同内容 → 去重
    w(base / "claude" / "skills" / "claude-only" / "SKILL.md", "# claude-only\n\nClaude 独有技能。\n")
    w(base / "claude" / "settings.json", json.dumps({"apiKey": FAKE_KEY, "model": "opus"}))
    w(base / "claude" / "auth.json", json.dumps({"oauth": FAKE_KEY}))  # 必须被剔除

    # --- Cursor:共享技能 + 规则 + mcp(JSON 键名带引号含 token) ---
    w(base / "cursor" / "skills" / "shared-skill" / "SKILL.md",
      f"# shared-skill\n\nUse when testing.\n\n## Steps\n1. run `tool --key {FAKE_TOKEN}`\n")
    w(base / "cursor" / "rules" / "ui.md", "# UI Rules\nuse dark theme\n")
    w(base / "cursor" / "mcp.json", json.dumps({"mcpServers": {"srv": {"env": {"TOKEN": FAKE_CUSTOM}}}}))

    # --- 项目级规则 ---
    w(base / "proj-demo" / "AGENTS.md", "# Project Rules\npytest only\n")
    w(base / "proj-demo" / ".cursor" / "rules" / "frontend.md", "# Frontend\nReact\n")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="hermes-verify-agent-migration-"))
    print(f"临时工作目录: {tmp}")
    try:
        # ========== A. 打包方向 ==========
        print("\n[A] 打包方向 pack_state.py")
        home_base = tmp / "home"
        build_fake_home(home_base)
        work = tmp / "pack-work"
        work.mkdir()

        agents = {
            "hermes": {"home": home_base / "hermes", "found": True},
            "claude": {"home": home_base / "claude", "found": True},
            "cursor": {"home": home_base / "cursor", "appdata": home_base / "cursor-app", "found": True},
        }
        for name, info in agents.items():
            pack_state.COLLECTORS[name](info, work, quiet=True)
        pack_state.collect_project_rules([home_base / "proj-demo"], work, quiet=True)
        skill_map = pack_state.dedupe_skills(work, quiet=True)

        check("共享技能去重为一份", skill_map.get("shared-skill", {}).get("agents") == ["claude", "cursor", "hermes"],
              f"归属={skill_map.get('shared-skill')}")
        check("Hermes 嵌套技能识别", "hermes-only" in skill_map and skill_map["hermes-only"]["agents"] == ["hermes"],
              f"keys 含 hermes-only: {'hermes-only' in skill_map}")
        check("Claude 独有技能保留", "claude-only" in skill_map and skill_map["claude-only"]["agents"] == ["claude"],
              f"claude-only={skill_map.get('claude-only')}")
        all_files = [str(p.relative_to(work)) for p in work.rglob("*") if p.is_file()]
        leaked = [f for f in all_files if ".env" in f or "auth.json" in f]
        check("密钥文件(.env/auth.json)未进包", not leaked, f"泄漏={leaked}")
        leaked_content = []
        for p in work.rglob("*"):
            if p.is_file() and p.suffix.lower() in (".md", ".json", ".yaml", ".yml", ".py", ".toml"):
                try:
                    text = p.read_text(encoding="utf-8")
                    if any(fk in text for fk in (FAKE_KEY, FAKE_TOKEN, FAKE_CUSTOM)):
                        leaked_content.append(str(p.relative_to(work)))
                except UnicodeDecodeError:
                    pass
        check("内容级密钥零残留(值级+JSON 键名)", not leaked_content, f"残留={leaked_content}")
        check("技能资源文件带出(并集)", (work / "skills" / "shared-skill" / "scripts" / "run.py").is_file())
        check("Hermes 记忆收集", (work / "memories" / "hermes" / "MEMORY.md").is_file()
              and (work / "memories" / "hermes" / "USER.md").is_file())
        check("项目规则收集", (work / "rules" / "proj-demo" / "AGENTS.md").is_file()
              and (work / "rules" / "proj-demo" / ".cursor" / "rules" / "frontend.md").is_file())
        check("manifest 归属记录", skill_map.get("shared-skill", {}).get("agents") == ["claude", "cursor", "hermes"])
        mem = (work / "memories" / "hermes" / "MEMORY.md").read_text(encoding="utf-8")
        check("记忆文件已脱敏(占位符)", "REDACTED-BY-PACK" in mem, f"内容={mem[:80]!r}")

        # ========== B. 恢复方向 ==========
        print("\n[B] 恢复方向 restore_state.py")
        fake_manifest = {"skills": skill_map, "agents": {a: {"home": str(i["home"])} for a, i in agents.items()}}
        target = tmp / "target"
        fake_paths = {
            "hermes": {"memories": target / "hermes" / "memories", "skills": target / "hermes" / "skills",
                       "configs": target / "hermes", "exists": True},
            "claude": {"memories": target / "claude", "skills": target / "claude" / "skills",
                       "configs": target / "claude", "exists": True},
            "cursor": {"memories": target / "cursor", "skills": target / "cursor" / "skills",
                       "configs": target / "cursor", "exists": True},
        }
        copied_claude = restore_state.restore_skills(work, "claude", fake_paths["claude"], dry_run=False, force=True,
                                                     manifest=fake_manifest)
        check("claude 归属过滤", "claude-only" in copied_claude and "hermes-only" not in copied_claude,
              f"claude 收到={copied_claude}")
        copied_hermes = restore_state.restore_skills(work, "hermes", fake_paths["hermes"], dry_run=False, force=True,
                                                     manifest=fake_manifest)
        check("hermes 归属过滤", "hermes-only" in copied_hermes and "claude-only" not in copied_hermes,
              f"hermes 收到={copied_hermes}")
        restore_state.restore_memories(work, "hermes", fake_paths["hermes"], dry_run=False, force=True)
        restored_mem = (target / "hermes" / "memories" / "MEMORY.md").read_text(encoding="utf-8")
        check("记忆写回且脱敏", "REDACTED-BY-PACK" in restored_mem and FAKE_KEY not in restored_mem,
              f"内容={restored_mem[:80]!r}")
        check("技能完整写回(含资源文件)", (target / "claude" / "skills" / "shared-skill" / "scripts" / "run.py").is_file())
        before = set(str(p) for p in (target / "cursor").rglob("*")) if (target / "cursor").exists() else set()
        restore_state.restore_skills(work, "cursor", fake_paths["cursor"], dry_run=True, force=True, manifest=fake_manifest)
        after = set(str(p) for p in (target / "cursor").rglob("*")) if (target / "cursor").exists() else set()
        check("dry-run 不写盘", before == after)

        failed = [n for n, ok in results if not ok]
        print(f"\n{'='*50}\n结果: {len(results) - len(failed)}/{len(results)} 通过")
        if failed:
            print(f"失败项: {failed}")
            return 1
        print("全部通过 ✓ (ad-hoc 验证,非正式测试套件)")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        print(f"已清理临时目录: {tmp}")


if __name__ == "__main__":
    sys.exit(main())
