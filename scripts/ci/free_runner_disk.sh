#!/usr/bin/env bash
# ====== Code Summary ======
# Frees disk on a GitHub-hosted ubuntu runner (~14 GB free by default) by deleting preinstalled
# toolchains a compose stack never uses (.NET, GHC, Android, Boost, global node modules, the hosted
# tool cache) and the preloaded Docker images. Building and running the whole dev-cpu stack (CPU
# torch and paddle images, BGE-M3 and docling weights) does not fit otherwise.
# Never run it on a machine you keep: it deletes system directories.
#
# Usage: scripts/ci/free_runner_disk.sh
# Environment: AGENT_TOOLSDIRECTORY (set by the runner; default /opt/hostedtoolcache).
# Exit codes: 0 done, 1 failure.

set -Eeuo pipefail

# ====== Imports ======
# shellcheck source=lib/log.sh
source "$(dirname "$0")/lib/log.sh"

# ====== Main ======
main() {
  local toolcache="${AGENT_TOOLSDIRECTORY:-/opt/hostedtoolcache}"
  log_start "free_runner_disk (free_before=$(df --output=avail -h / | tail -1 | tr -d ' '))"

  # 1. Toolchains no step of the stack uses (uv brings its own Python).
  sudo rm -rf /usr/share/dotnet /opt/ghc /usr/local/lib/android /usr/local/share/boost \
    /usr/local/lib/node_modules "${toolcache}"

  # 2. Preloaded images: the stack pulls and builds its own.
  sudo docker image prune --all --force >/dev/null

  log_end "free_runner_disk (free_after=$(df --output=avail -h / | tail -1 | tr -d ' '))"
}

trap 'log_error "Failed (line=${LINENO}, command=${BASH_COMMAND})"' ERR
main "$@"
