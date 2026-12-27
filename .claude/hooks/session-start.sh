#!/bin/bash
# Prepares a Claude Code cloud session: dependencies, Docker, database.
if [ "${CLAUDE_CODE_REMOTE:-}" != "true" ]; then
  exit 0
fi

set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.." || exit 1

log=/tmp/gurtbot-session-start.log
docker_log=/tmp/dockerd.log
failures=""

fail() {
  failures+="${failures:+; }$1"
}

running() {
  # Skips zombies: a killed daemon can stay listed for a while.
  pgrep -x --runstates D,R,S "$1"
}

start_docker() {
  docker info && return

  if ! running dockerd; then
    # An abrupt stop leaves these behind. dockerd fails to start if an unrelated
    # process now has a recorded ID.
    rm -f /var/run/docker.pid
    running containerd || rm -f /var/run/docker/containerd/containerd.pid
    # Not `service docker start`: it needs a higher open-file limit than cloud
    # containers allow. setsid keeps the daemon alive after this hook exits.
    setsid dockerd >"$docker_log" 2>&1 </dev/null &
  fi

  local deadline=$((SECONDS + 30))
  until docker info; do
    sleep 0.5
    running dockerd && [ "$SECONDS" -lt "$deadline" ] || return 1
  done
}

# Only the final message may reach stdout, because Claude Code parses it as JSON.
# The time limits add up to less than the hook's own 10 minutes, after which
# Claude Code would discard that message.
: >"$log"
timeout 180 uv sync --locked >>"$log" 2>&1 || fail "'uv sync --locked' failed (see $log)"

if start_docker >>"$log" 2>&1; then
  timeout 300 docker compose up -d --wait db >>"$log" 2>&1 ||
    fail "'docker compose up -d --wait db' failed (see $log)"
else
  fail "dockerd did not become ready, so the database was not started (see $docker_log)"
fi

if [ -n "$failures" ]; then
  message="Session setup incomplete: $failures"
  # systemMessage is shown to the user, additionalContext to Claude.
  printf '{"systemMessage": "%s", "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "%s"}}\n' \
    "$message" "$message"
  exit 1
fi
