#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat >&2 <<'USAGE'
Usage:
  agent.sh start <slug> "task prompt"
  agent.sh report <slug> <main-pane> "short result"
USAGE
  exit 2
}

fail() {
  printf 'agent.sh: %s\n' "$*" >&2
  exit 1
}

validate_slug() {
  [[ "$1" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,40}$ ]] || fail "invalid slug: $1"
}

report_result() {
  [[ $# -eq 4 ]] || usage
  local slug="$2"
  local main_pane="$3"
  local result="$4"
  local worker_target="=subagent-$slug"
  validate_slug "$slug"
  [[ -n "$main_pane" ]] || fail 'main pane must not be empty'
  [[ -n "$result" ]] || fail 'result must not be empty'
  [[ "$result" != *$'\n'* && "$result" != *$'\r'* ]] || fail 'result must be one line'
  command -v tmux >/dev/null 2>&1 || fail 'tmux is not installed'
  tmux display-message -p -t "$main_pane" '#{session_name}' >/dev/null 2>&1 || fail "main pane not found: $main_pane"
  tmux send-keys -l -t "$main_pane" "SUBAGENT-DONE $slug: $result"
  tmux send-keys -t "$main_pane" Enter
  if tmux has-session -t "$worker_target" 2>/dev/null; then
    tmux kill-session -t "$worker_target"
  fi
  printf 'Reported completion for %s.\n' "$slug"
}

start_worker() {
  [[ $# -eq 3 ]] || usage
  local slug="$2"
  local task_prompt="$3"
  validate_slug "$slug"
  [[ -n "$task_prompt" ]] || fail 'task prompt must not be empty'
  command -v tmux >/dev/null 2>&1 || fail 'tmux is not installed'
  local freehand_path
  freehand_path="$(command -v freehand)" || fail 'freehand command was not found'
  [[ -n "${TMUX_PANE:-}" ]] || fail 'run this command from the main tmux session'

  local main_session main_pane project_dir worker_session worker_target worker_pane script_dir script_path
  main_pane="$TMUX_PANE"
  main_session="$(tmux display-message -p -t "$TMUX_PANE" '#{session_name}')" || fail 'cannot identify the main tmux session'
  [[ -n "$main_session" ]] || fail 'cannot identify the main tmux session'
  project_dir="$(pwd -P)"
  worker_session="subagent-$slug"
  worker_target="=$worker_session"
  worker_pane="$worker_target:0.0"
  tmux has-session -t "$worker_target" 2>/dev/null && fail "worker session already exists: $worker_session"

  script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
  script_path="$script_dir/$(basename -- "${BASH_SOURCE[0]}")"
  local report_command payload buffer_name
  printf -v report_command 'bash %q report %q %q "SHORT_RESULT"' "$script_path" "$slug" "$main_pane"
  payload="$task_prompt

After completing the task, report a brief one-line result by running this command, replacing SHORT_RESULT with the result (without embedded double quotes):
$report_command
This sends SUBAGENT-DONE $slug: <result> to the main Freehand session."

  tmux new-session -d -s "$worker_session" -c "$project_dir" "$freehand_path" || fail "could not create worker session: $worker_session"
  local ready=0 attempt=0 trust_confirmed=0 pane pane_path
  while (( attempt < 100 )); do
    pane="$(tmux capture-pane -pt "$worker_pane" -p 2>/dev/null || true)"
    if [[ "$pane" == *'Ask anything'* ]]; then
      ready=1
      break
    fi
    if [[ "$pane" == *'Do you trust the files in this folder?'* ]] && (( trust_confirmed == 0 )); then
      pane_path="$(tmux display-message -t "$worker_pane" -p '#{pane_current_path}' 2>/dev/null || true)"
      if [[ "$pane_path" == "$project_dir" ]]; then
        tmux send-keys -t "$worker_pane" Enter
        trust_confirmed=1
      else
        tmux kill-session -t "$worker_target" 2>/dev/null || true
        fail "Freehand asked to trust an unexpected path: $pane_path"
      fi
    fi
    attempt=$((attempt + 1))
    sleep 0.2
  done

  if (( ready == 0 )); then
    printf 'Freehand input did not become ready in %s. Pane contents:\n' "$worker_session" >&2
    tmux capture-pane -pt "$worker_pane" -p >&2 2>/dev/null || true
    tmux kill-session -t "$worker_target" 2>/dev/null || true
    fail 'timed out waiting for Freehand input'
  fi

  buffer_name="agent-prompt-$slug"
  if ! printf '%s' "$payload" | tmux load-buffer -b "$buffer_name" -; then
    tmux kill-session -t "$worker_target" 2>/dev/null || true
    fail 'could not load the prompt into a tmux buffer'
  fi
  if ! tmux paste-buffer -d -b "$buffer_name" -t "$worker_pane"; then
    tmux delete-buffer -b "$buffer_name" 2>/dev/null || true
    tmux kill-session -t "$worker_target" 2>/dev/null || true
    fail 'could not paste the prompt into the worker pane'
  fi
  if ! tmux send-keys -t "$worker_pane" Enter; then
    tmux kill-session -t "$worker_target" 2>/dev/null || true
    fail 'could not submit the worker prompt'
  fi
  printf 'SUBAGENT-STARTED %s\n' "$slug"
}

case "${1:-}" in
  start) start_worker "$@" ;;
  report) report_result "$@" ;;
  *) usage ;;
esac
