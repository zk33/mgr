#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
skill_dir="$(cd "$script_dir/.." && pwd)"

codex_home="${CODEX_HOME:-$HOME/.codex}"
codex_target="$codex_home/skills/mgr"
claude_target="$HOME/.claude/skills/mgr"

install_link() {
  local target="$1"
  local label="$2"
  mkdir -p "$(dirname "$target")"

  if [ -L "$target" ]; then
    local current
    current="$(readlink "$target")"
    if [ "$current" = "$skill_dir" ]; then
      printf '%s already linked: %s -> %s\n' "$label" "$target" "$skill_dir"
      return
    fi
    printf 'Refusing to replace existing %s symlink: %s -> %s\n' "$label" "$target" "$current" >&2
    return 1
  fi

  if [ -e "$target" ]; then
    printf 'Refusing to replace existing %s path: %s\n' "$label" "$target" >&2
    return 1
  fi

  ln -s "$skill_dir" "$target"
  printf '%s linked: %s -> %s\n' "$label" "$target" "$skill_dir"
}

install_link "$codex_target" "Codex"
install_link "$claude_target" "Claude Code"

skill_dir="$(dirname "$skill_dir")/mgr-supervisor"
install_link "$codex_home/skills/mgr-supervisor" "Codex supervisor"
install_link "$HOME/.claude/skills/mgr-supervisor" "Claude Code supervisor"
