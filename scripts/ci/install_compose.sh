#!/usr/bin/env bash
# ====== Code Summary ======
# Installs a pinned Docker Compose CLI plugin for the current user, from the official release
# binary, verified by its SHA-256 before it is made executable, then checks that `docker compose`
# now resolves to that exact version and prints it. The user plugin directory
# (~/.docker/cli-plugins) wins over the system one, so the runner's preinstalled Compose is shadowed.
#
# Why: the compose scenarios rely on `include:` merging two files that declare the same services
# (compose/compose.dev-cpu.yml). Compose v5 merges them; the v2 line preinstalled on GitHub's
# ubuntu runners (2.38) refuses with "services.<name> conflicts with imported resource" (#218).
#
# Usage: scripts/ci/install_compose.sh VERSION SHA256
#   VERSION  a docker/compose release tag, e.g. v5.6.1
#   SHA256   the SHA-256 of that release's docker-compose-linux-x86_64 asset
# Exit codes: 0 installed and verified, 1 download/checksum/version failure, 2 invalid usage.

set -Eeuo pipefail

# ====== Imports ======
# shellcheck source=lib/log.sh
source "$(dirname "$0")/lib/log.sh"

# ====== Constants ======
readonly RELEASE_URL="https://github.com/docker/compose/releases/download"
readonly ASSET="docker-compose-linux-x86_64"
readonly PLUGIN_DIR="${HOME}/.docker/cli-plugins"

# ====== Main ======
main() {
  # 1. Validate the arguments before touching anything.
  if [[ $# -ne 2 || ! "$1" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ || ! "$2" =~ ^[0-9a-f]{64}$ ]]; then
    log_error "usage: install_compose.sh vX.Y.Z <sha256 of ${ASSET}>"
    exit 2
  fi
  local version="$1" sha256="$2"
  log_start "install_compose (version=${version}, asset=${ASSET})"

  # 2. Download to a temporary file and verify it before it can ever run.
  local download
  download="$(mktemp)"
  curl --fail --silent --show-error --location --retry 3 \
    --output "${download}" "${RELEASE_URL}/${version}/${ASSET}"
  if ! echo "${sha256}  ${download}" | sha256sum --check --status; then
    log_error "checksum mismatch for ${ASSET} ${version}: refusing to install it"
    rm -f "${download}"
    exit 1
  fi

  # 3. Install it as the user's compose plugin.
  mkdir -p "${PLUGIN_DIR}"
  install -m 0755 "${download}" "${PLUGIN_DIR}/docker-compose"
  rm -f "${download}"

  # 4. Prove `docker compose` is now that exact version (a shadowing failure would be silent).
  local installed
  installed="$(docker compose version --short)"
  if [[ "${installed#v}" != "${version#v}" ]]; then
    log_error "docker compose reports ${installed}, expected ${version}"
    exit 1
  fi
  docker compose version
  log_end "install_compose (version=${installed})"
}

trap 'log_error "Failed (line=${LINENO}, command=${BASH_COMMAND})"' ERR
main "$@"
