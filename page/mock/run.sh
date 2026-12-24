#!/usr/bin/env bash
# Run the agent-fleet progress page on the mock server (server.ts) and check in headless Chrome what it shows, from sending a request until the display updates.
#   run.sh                 run all scenes, split into groups and in parallel (results: result.json and shots/ in agent-fleet-mock-check/ under the temp folder; change with AGENT_FLEET_MOCK_DIR)
#   run.sh --only <name>   only scenes whose name contains it. A single scene also runs on its own
#   run.sh --group <name>  only scenes of that group
#   run.sh --list          list groups and scenes
#   the other options (--jobs, --shots, --repeat, --keep) are described at the top of check.ts
#   run.sh serve [--port N] run only the mock server, to try it by hand in a browser
# The mock runs the real agent-fleet command in a test folder of its own, with shell-command workers and a stand-in for the artifact runtime (runtime.ts): it needs no other skill and calls no model.
# Needs Node.js 24 or later and uv (the agent-fleet command starts through it). Build the page first (npm ci && npm run build in page/). playwright-core is a devDependency of page/. Chrome can be set with CHROME
set -euo pipefail
major="$(node -p 'process.versions.node.split(".")[0]' 2>/dev/null || echo 0)"
if [ "$major" -lt 24 ]; then
  echo "The mock checks need Node.js 24 or later, which runs the .ts files in this folder directly (found: $(node --version 2>/dev/null || echo none))" >&2
  exit 1
fi
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ "${1:-}" = serve ]; then
  shift
  exec node "$here/server.ts" "$@"
fi
exec node "$here/check.ts" "$@"
