# shellcheck shell=bash
# ====== Code Summary ======
# Narrated logs of the CI scripts (scripts/ci/*.sh): one line per event on stderr, so stdout stays
# free for data. `log_start` / `log_end` frame an operation, with its key=value details.
# Sourced, never executed.

if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
  echo "lib/log.sh is a library: source it" >&2
  exit 2
fi
[[ -n "${_CI_LOG_LOADED:-}" ]] && return 0
readonly _CI_LOG_LOADED=1

# ====== Public Functions ======

# Log one line at a level, prefixed with the calling script's name.
# Arguments:
#   $1 - level (INFO, ERROR)
#   $@ - message
log_line() {
  local level="$1"
  shift
  printf '%s [%s] %s: %s\n' "$(date -u +%H:%M:%S)" "${level}" "$(basename "$0")" "$*" >&2
}

log_info() { log_line INFO "$@"; }
log_error() { log_line ERROR "$@"; }
log_start() { log_line INFO "START $*"; }
log_end() { log_line INFO "END $*"; }
