#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
install_dir="${MGR_INSTALL_DIR:-$HOME/.local/bin}"

mkdir -p "$install_dir"

# Install the launcher, notification helper, and project initializer together.
commands=(mgr-herdr mgr-hc mgr-sup mgr-notify mgr-init)

check_command() {
  local name="$1"
  local source_cmd="$script_dir/$name"
  local target="$install_dir/$name"
  local current

  if [ ! -f "$source_cmd" ]; then
    printf 'install-mgr: source command not found: %s\n' "$source_cmd" >&2
    exit 1
  fi

  if [ -L "$target" ]; then
    current="$(readlink "$target")"
    if [ "$current" = "$source_cmd" ]; then
      return 0
    fi
    printf 'Refusing to replace existing symlink: %s -> %s\n' "$target" "$current" >&2
    exit 1
  fi

  if [ -e "$target" ]; then
    printf 'Refusing to replace existing path: %s\n' "$target" >&2
    exit 1
  fi
}

install_command() {
  local name="$1"
  local source_cmd="$script_dir/$name"
  local target="$install_dir/$name"
  local current

  chmod +x "$source_cmd"

  if [ -L "$target" ]; then
    current="$(readlink "$target")"
    if [ "$current" = "$source_cmd" ]; then
      printf '%s already linked: %s -> %s\n' "$name" "$target" "$source_cmd"
      return 0
    fi
  fi

  ln -s "$source_cmd" "$target"
  printf '%s linked: %s -> %s\n' "$name" "$target" "$source_cmd"
}

for command_name in "${commands[@]}"; do
  check_command "$command_name"
done

for command_name in "${commands[@]}"; do
  install_command "$command_name"
done

case ":$PATH:" in
  *":$install_dir:"*) ;;
  *)
    printf 'Note: %s is not on PATH. Add it to your shell profile to run installed mgr tools from anywhere.\n' "$install_dir"
    ;;
esac
