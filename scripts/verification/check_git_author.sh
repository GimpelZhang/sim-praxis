#!/usr/bin/env bash
# 校验指定提交范围内每条 commit 的 author 与 trailer（评审 L5-02，2026-11-28）。
# 用法：bash scripts/verification/check_git_author.sh [<range>]
#   缺省 range=@{u}..HEAD；无上游时回退 origin/main..HEAD（再退 HEAD~10..HEAD / HEAD）。
# 逐条断言 %an <%ae> == 期望 author，且 %B 含 "Co-Authored-By: Claude Code" 行；
# 任一违规打印 offending sha 并非零退出。
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
expected="Junchuan Zhang <zjunchuan@gmail.com>"

range="${1:-}"
if [ -z "$range" ]; then
  if git rev-parse --abbrev-ref --symbolic-full-name '@{u}' >/dev/null 2>&1; then
    range='@{u}..HEAD'
  elif git rev-parse --verify -q 'origin/main' >/dev/null 2>&1; then
    # 当前分支无上游时，以 origin/main 为基线（预推送语义：只查尚未上远端的提交）。
    # 这比任意 HEAD~10 窗口更贴合「pre-push 门」，也避免把已上远端的旧提交反复报警。
    range='origin/main..HEAD'
  elif git rev-parse --verify -q 'HEAD~10' >/dev/null 2>&1; then
    range='HEAD~10..HEAD'
  elif git rev-parse --verify -q 'HEAD~1' >/dev/null 2>&1; then
    # 末级兜底只查 tip，绝不以 range='HEAD' 扫全历史（评审 R2 #4：会把旧漂移提交算进来）。
    range='HEAD~1..HEAD'
  else
    # 单提交仓：HEAD 即唯一 tip，rev-list 不会扫出更早历史。
    range='HEAD'
  fi
  echo "[author] 未指定范围，使用 $range"
fi

fail=0
offenders=()
while IFS= read -r sha; do
  [ -z "$sha" ] && continue
  an_ae=$(git log -1 --format='%an <%ae>' "$sha")
  body=$(git log -1 --format='%B' "$sha")
  bad=0
  if [ "$an_ae" != "$expected" ]; then
    echo "[author FAIL] $sha author='$an_ae' != '$expected'" >&2
    bad=1
  fi
  if ! printf '%s\n' "$body" | grep -q '^Co-Authored-By: Claude Code'; then
    echo "[author FAIL] $sha 缺 trailer 'Co-Authored-By: Claude Code'" >&2
    bad=1
  fi
  [ "$bad" -eq 0 ] || { fail=1; offenders+=("$sha"); }
done < <(git rev-list "$range")

if [ "$fail" -ne 0 ]; then
  echo "[author FAIL] 范围 $range 内 ${#offenders[@]} 条不合规：${offenders[*]}" >&2
  exit 1
fi
echo "[author OK] $range（全部 commit author+trailer 合规）"
