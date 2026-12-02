#!/usr/bin/env bash
# ====== Code Summary ======
# Prepares a THROWAWAY checkout to run the dev-cpu compose stack (compose/compose.dev-cpu.yml):
#   - materialises every services/<service>/<file>.example the compose files read (env files and
#     the seaweedfs s3_config.json, mode 644) — placeholder values, nothing secret;
#   - turns authentication ON in services/docforge/.env with the given root token, so the stack is
#     exercised through its real authenticated path;
#   - creates the host HuggingFace cache the dev overlay binds into the worker, owned by the
#     worker's non-root user (uid 10001), which could not write a root-owned directory Docker
#     would create on its own.
# It refuses to run on a checkout that already holds one of these files: it never edits a local
# configuration.
#
# Usage: scripts/ci/prepare_stack.sh   (from the repository root)
# Environment: DOCFORGE_TOKEN (required) — the root API token the stack will accept.
# Exit codes: 0 prepared, 1 failure, 2 invalid usage or an existing configuration.

set -Eeuo pipefail

# ====== Imports ======
# shellcheck source=lib/log.sh
source "$(dirname "$0")/lib/log.sh"

# ====== Constants ======
# The files the dev-cpu scenario reads (compose.base.yml env_file entries and the s3 config mount).
readonly STACK_FILES=(
  services/docforge/.env
  services/docforge/postgres.env
  services/docforge/s3_config.json
  services/bge_server/.env
  services/paddle_server/.env
  services/mcp/.env
  services/mineru_server/.env
  services/dots_ocr_server/.env
)
readonly APP_ENV="services/docforge/.env"
# The worker image's non-root user (src/docforge/worker/Dockerfile: useradd --uid 10001).
readonly WORKER_UID=10001

# ====== Private Functions ======

# Copy each file's committed .example next to it, readable by the containers (mode 644).
_materialise_examples() {
  local file
  for file in "${STACK_FILES[@]}"; do
    install -m 0644 "${file}.example" "${file}"
  done
}

# Turn authentication on: compose's env_file keeps the LAST value of a repeated key.
# Arguments:
#   $1 - the root token
_enable_auth() {
  printf '\n# prepare_stack.sh: authentication on\nAUTH_ENABLED=true\nAUTH_ROOT_TOKEN=%s\n' "$1" \
    >>"${APP_ENV}"
}

# Create the host HuggingFace cache the worker binds, owned by the worker's user.
# Arguments:
#   $1 - the cache directory
_prepare_hf_cache() {
  mkdir -p "$1"
  sudo chown -R "${WORKER_UID}:${WORKER_UID}" "$1"
}

# ====== Main ======
main() {
  # 1. Validate: a token, a repository root, and no configuration to overwrite.
  local token="${DOCFORGE_TOKEN:-}"
  if [[ -z "${token}" ]]; then
    log_error "DOCFORGE_TOKEN is unset"
    exit 2
  fi
  if [[ ! -f compose/compose.dev-cpu.yml ]]; then
    log_error "run from the repository root"
    exit 2
  fi
  local file
  for file in "${STACK_FILES[@]}"; do
    if [[ -e "${file}" ]]; then
      log_error "${file} already exists: this script only prepares a throwaway checkout"
      exit 2
    fi
  done
  log_start "prepare_stack (files=${#STACK_FILES[@]})"

  # 2. Configuration files, authentication, model cache.
  _materialise_examples
  _enable_auth "${token}"
  _prepare_hf_cache "${HOME}/.cache/huggingface"
  log_end "prepare_stack (auth=on, hf_cache=${HOME}/.cache/huggingface)"
}

trap 'log_error "Failed (line=${LINENO}, command=${BASH_COMMAND})"' ERR
main "$@"
