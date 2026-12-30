#!/usr/bin/env bash
# One command from a bare machine to a working harness of your own.
#
#   curl -fsSL https://raw.githubusercontent.com/Babon-Innovations-b-v/babon-harness/main/.claude/scripts/setup.sh | bash -s -- my-company
#   bash .claude/scripts/setup.sh          the same, inside a clone
#   bash .claude/scripts/setup.sh --check  only report what is missing, change nothing
#
# Installs what is missing (git, curl, python3, gh, uv, node, sox, Claude Code), logs you in to
# GitHub, makes your own private copy, then runs .claude/scripts/bootstrap.sh and
# setup-github.py. Safe to re-run: every step skips what is already there.
# Linux (apt), macOS (Homebrew) and WSL2 are covered.
set -euo pipefail

UPSTREAM="Babon-Innovations-b-v/babon-harness"
# Ubuntu 24.04 ships gh 2.45, which fails on every `gh issue view` since GitHub dropped classic projects.
GH_MIN="2.70.0"
CHECK=0
TARGET=""
for arg in "$@"; do
  case "$arg" in
    --check) CHECK=1 ;;
    -*) echo "unknown option: $arg" >&2; exit 2 ;;
    *) TARGET="$arg" ;;
  esac
done

say()  { printf '%s\n' "$*"; }
step() { printf '\n==> %s\n' "$*"; }
have() { command -v "$1" >/dev/null 2>&1; }
fail() { printf 'setup: %s\n' "$*" >&2; exit 1; }

# Exported, because the copy this script hands over to already sees the changed PATH.
export NEW_TERMINAL="${NEW_TERMINAL:-0}"
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) NEW_TERMINAL=1 ;; esac
export PATH="$HOME/.local/bin:$PATH"

# --- 1. What this machine is and lacks -------------------------------------
OS="$(uname -s)"
SUDO=""
[ "$(id -u)" -eq 0 ] || SUDO="sudo"
case "$OS" in
  Linux)  have apt-get || fail "only apt-based Linux is automated. Install git, curl, python3 (3.12+), gh, uv, node and Claude Code by hand, then run: bash .claude/scripts/bootstrap.sh" ;;
  Darwin) have brew || fail "Homebrew is needed on macOS: https://brew.sh" ;;
  *)      fail "unsupported system: $OS (on Windows, run this inside WSL2)" ;;
esac

py_ok() { python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)' 2>/dev/null; }
gh_ok() {
  local version
  version="$(gh --version 2>/dev/null | sed -n '1s/^gh version \([0-9.]*\).*/\1/p')"
  [ -n "$version" ] && [ "$(printf '%s\n' "$GH_MIN" "$version" | sort -V | head -n 1)" = "$GH_MIN" ]
}

if [ "$CHECK" -eq 1 ]; then
  missing=""
  tools="git curl python3 gh uv node npx claude"
  [ "$OS" = "Darwin" ] || tools="$tools sox"
  for tool in $tools; do have "$tool" || missing="$missing $tool"; done
  if [ -n "$missing" ]; then say "missing:$missing"; else say "tools: all present"; fi
  if have python3 && ! py_ok; then say "python3: $(python3 --version 2>&1), the harness needs 3.12+"; fi
  if have gh && ! gh_ok; then say "gh: older than $GH_MIN, setup.sh installs the current one"; fi
  exit 0
fi

# Install only what is missing: asking apt for npm next to a Node from nodesource is a conflict.
install_packages() {
  local packages=()
  have git || packages+=(git)
  have curl || packages+=(curl)
  if [ "$OS" = "Linux" ]; then
    [ -e /etc/ssl/certs/ca-certificates.crt ] || packages+=(ca-certificates)
    have python3 || packages+=(python3)
    have node || packages+=(nodejs)
    have npx || packages+=(npm)
    # Claude Code's voice input records through sox; on WSL2 the sound arrives over pulse.
    have sox || packages+=(sox libsox-fmt-pulse)
    [ "${#packages[@]}" -gt 0 ] || return 0
    $SUDO apt-get update
    $SUDO apt-get install -y --no-install-recommends "${packages[@]}"
  else
    py_ok || packages+=(python)
    have node || packages+=(node)
    gh_ok || packages+=(gh)
    [ "${#packages[@]}" -gt 0 ] || return 0
    brew install "${packages[@]}"
  fi
}

# The release binary, without sudo, into ~/.local/bin.
install_gh() {
  local arch tag tmp
  case "$(uname -m)" in
    x86_64) arch=amd64 ;;
    aarch64|arm64) arch=arm64 ;;
    *) fail "no gh build known for $(uname -m): https://cli.github.com" ;;
  esac
  tag="$(curl -fsSLI -o /dev/null -w '%{url_effective}' https://github.com/cli/cli/releases/latest)"
  tag="${tag##*/v}"
  tmp="$(mktemp -d)"
  curl -fsSL "https://github.com/cli/cli/releases/download/v$tag/gh_${tag}_linux_$arch.tar.gz" | tar -xz --no-same-owner -C "$tmp"
  mkdir -p "$HOME/.local/bin"
  install -m 755 "$tmp/gh_${tag}_linux_$arch/bin/gh" "$HOME/.local/bin/gh"
  rm -rf "${tmp:?}"
}

step "Tools"
install_packages
py_ok || fail "python3 is $(python3 --version 2>&1) but the harness needs 3.12+. On Ubuntu that means 24.04 or newer."
if [ "$OS" = "Linux" ] && ! gh_ok; then install_gh; fi
have uv || curl -LsSf https://astral.sh/uv/install.sh | sh
have claude || curl -fsSL https://claude.ai/install.sh | bash
hash -r

# ~/.local/bin is where gh, uv and Claude Code land; make it permanent, once.
case "${SHELL:-}" in */zsh) RC="$HOME/.zshrc" ;; *) RC="$HOME/.bashrc" ;; esac
if ! grep -qs '\.local/bin' "$RC"; then
  # shellcheck disable=SC2016  # the $HOME is meant to stay literal in the rc file
  printf '\nexport PATH="$HOME/.local/bin:$PATH"\n' >> "$RC"
fi
for tool in git curl python3 gh uv node npx claude; do
  have "$tool" || fail "$tool is still missing after the install. Install it by hand and re-run."
  say "$tool: ok"
done

# --- 2. The repository, when run through curl ------------------------------
# Piped to bash there is no script file, so there is no repo yet: clone it, then hand over
# to the copy in it, with the terminal as input instead of the pipe.
SRC="${BASH_SOURCE[0]:-}"
if [ -z "$SRC" ] || [ ! -f "$(dirname "$SRC")/bootstrap.sh" ]; then
  dir="${TARGET:-my-company}"
  [ -d "$dir/.git" ] || git clone "https://github.com/$UPSTREAM.git" "$dir"
  if [ ! -t 0 ] && ( : </dev/tty ) 2>/dev/null; then exec bash "$dir/.claude/scripts/setup.sh" </dev/tty; fi
  exec bash "$dir/.claude/scripts/setup.sh"
fi
REPO="$(cd "$(dirname "$SRC")/../.." && pwd)"
cd "$REPO"

# --- 3. GitHub login -------------------------------------------------------
# A plain `gh auth login` lacks two permissions: `project` for the board, and `workflow`,
# without which GitHub refuses a push that contains .github/workflows.
step "GitHub"
has_scopes() {
  local scopes
  scopes="$(gh auth status 2>&1 | sed -n 's/.*Token scopes: //p')"
  # A token that lists no scopes (fine-grained, or from the environment) cannot be judged here.
  [ -z "$scopes" ] || { [[ "$scopes" == *"'project'"* ]] && [[ "$scopes" == *"'workflow'"* ]]; }
}
if ! gh auth status >/dev/null 2>&1; then
  [ -t 0 ] || fail "not logged in to GitHub, and there is no terminal to log in from. Run: bash $REPO/.claude/scripts/setup.sh"
  gh auth login --hostname github.com --git-protocol https --web --scopes project,workflow
elif ! has_scopes; then
  [ -t 0 ] || fail "your GitHub login lacks two permissions. Run: gh auth refresh -h github.com -s project,workflow"
  say "Your GitHub login lacks the permission to make a board or push workflows; adding it:"
  gh auth refresh --hostname github.com --scopes project,workflow
fi
gh auth setup-git --hostname github.com
LOGIN="$(gh api user --jq .login)"
say "gh: logged in as $LOGIN"
if [ -z "$(git config user.name || true)" ]; then git config user.name "$LOGIN"; fi
if [ -z "$(git config user.email || true)" ]; then
  git config user.email "$(gh api user --jq '"\(.id)+\(.login)@users.noreply.github.com"')"
fi

# --- 4. Your own private copy ----------------------------------------------
# Private, because your notes and minutes land in it. `set-default` because gh otherwise
# picks the `upstream` remote, and the labels and board would be aimed at the harness itself.
step "Your own copy"
case "$(git config --get remote.origin.url || true)" in
  *"$UPSTREAM"|*"$UPSTREAM".git)
    name="$(basename "$REPO")"
    [ -t 0 ] || fail "making your private copy needs a yes from you. Run: bash $REPO/.claude/scripts/setup.sh"
    read -r -p "Create the private repository $LOGIN/$name on GitHub? [Y/n] " answer
    case "$answer" in
      [nN]*) say "Stopped: nothing was created. Re-run bash .claude/scripts/setup.sh when you want it."; exit 0 ;;
    esac
    gh repo create "$LOGIN/$name" --private
    git remote rename origin upstream
    git remote add origin "https://github.com/$LOGIN/$name.git"
    ;;
esac
slug="$(git config --get remote.origin.url | sed -E 's#^.*github\.com[:/]##; s#\.git$##')"
gh repo set-default "$slug"
git push -u origin HEAD
say "origin: $slug"

# --- 5. The repo's own setup -----------------------------------------------
step "Harness"
bash .claude/scripts/bootstrap.sh
step "Labels and board"
python3 .claude/scripts/setup-github.py --board
if ! git diff --quiet -- .claude/project.json; then
  git commit -q -m "setup: name this repository, its owner and its board" -- .claude/project.json
  git push
fi

step "Done"
if [ "$NEW_TERMINAL" -eq 1 ]; then say "Open a new terminal first, so it finds the new tools. Then:"; fi
say "  cd $REPO"
say "  claude"
say "Describe your first piece of work, or say: set up my harness"
