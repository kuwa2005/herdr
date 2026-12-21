#!/usr/bin/env bash
# herdr-safe-update.sh: build this checkout, install it into ~/.local/bin and
# hand the live panes over to the new server, in one guarded step.
#
#   scripts/herdr-safe-update.sh [--dry-run] [--yes] [--bin-dir DIR]
#
# Steps
#   a. preflight: which origin/master commit this checkout is, the server's
#      live_handoff capability, the number of panes
#   b. cargo build --release --locked (CARGO_TARGET_DIR is honored)
#   c. back up herdr, herdr-turns, herdr_agent_turns.py (and the turns
#      constraints file) in the bin dir as *.<installed version>.bak
#   d. install the new files
#   e. herdr server live-handoff --import-exe <bin>/herdr --expected-version <new>
#   f. postflight: the server runs the new version, no pane was lost
#   g. on a failure after c: restore the backups (and, when the new server
#      already took over, hand off back to the restored binary), then report
#
# --dry-run runs only the read-only preflight and prints what each step would
# do. Without --yes every step asks first (answer y to go on). Exit codes:
# 0 updated (or dry run), 1 failed and rolled back, 2 refused before changing
# anything, 3 failed and the rollback did not fully succeed (read the output).
#
# Environment: CARGO (default cargo), CARGO_TARGET_DIR, HERDR_SAFE_UPDATE_TTY
# (where to read answers from; default /dev/tty).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BIN_DIR="${HOME}/.local/bin"
DRY_RUN=0
ASSUME_YES=0
CARGO="${CARGO:-cargo}"
TTY="${HERDR_SAFE_UPDATE_TTY:-/dev/tty}"

usage() {
  sed -n '2,25p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) DRY_RUN=1 ;;
    --yes|-y) ASSUME_YES=1 ;;
    --bin-dir)
      [[ $# -ge 2 ]] || { echo "--bin-dir needs a directory" >&2; exit 2; }
      BIN_DIR="$2"
      shift
      ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $1 (see --help)" >&2; exit 2 ;;
  esac
  shift
done

TARGET_DIR="${CARGO_TARGET_DIR:-$ROOT/target}"
NEW_BIN="$TARGET_DIR/release/herdr"
HERDR="$BIN_DIR/herdr"
# (source in this checkout, installed name, mode)
FILES=(
  "$NEW_BIN|herdr|755"
  "$ROOT/scripts/herdr-turns|herdr-turns|755"
  "$ROOT/scripts/herdr_agent_turns.py|herdr_agent_turns.py|755"
  "$ROOT/scripts/herdr_turns_constraints.default.md|herdr_turns_constraints.default.md|644"
)

say() { printf '%s\n' "$*"; }
step() { printf '\n== %s\n' "$*"; }
die() { printf 'herdr-safe-update: %s\n' "$*" >&2; exit 2; }

confirm() {
  # confirm "question" → 0 to go on; refuses (exit 2) on no / no terminal.
  if [[ "$ASSUME_YES" == 1 ]]; then
    return 0
  fi
  local answer=""
  if [[ -z "${ANSWER_FD_OPEN:-}" ]]; then
    # Open the answer source once, so each question reads the next line.
    exec 3<"$TTY" || die "cannot read answers from $TTY; rerun with --yes to skip the questions"
    ANSWER_FD_OPEN=1
  fi
  printf '%s [y/N] ' "$1"
  if ! read -r answer <&3; then
    printf '\n'
    die "no answer (no terminal?); rerun with --yes to skip the questions"
  fi
  [[ "$answer" == y || "$answer" == Y || "$answer" == yes ]] || die "stopped at your answer; nothing more was changed"
}

json_field() {
  # json_field <python expression over d> ; reads JSON from stdin.
  python3 -c "import json,sys
try:
    d=json.load(sys.stdin)
    v=$1
except Exception:
    v=None
print('' if v is None else (str(v).lower() if isinstance(v,bool) else v))"
}

bin_version() {
  # "herdr 0.9.26" → 0.9.26 (empty when it cannot run)
  "$1" --version 2>/dev/null | awk 'NR==1{print $2}'
}

server_version() {
  "$HERDR" status --json 2>/dev/null | json_field "d['server']['version']"
}

pane_count() {
  "$HERDR" pane list 2>/dev/null | json_field "len(d['result']['panes'])"
}

# --------------------------------------------------------------------- a
step "a. preflight (read only)"
[[ -x "$HERDR" ]] || die "$HERDR is not an executable herdr"
command -v python3 >/dev/null || die "python3 is required"

head_commit="$(git -C "$ROOT" rev-parse --short HEAD 2>/dev/null || true)"
[[ -n "$head_commit" ]] || die "$ROOT is not a git checkout"
if git -C "$ROOT" rev-parse --verify -q origin/master >/dev/null; then
  master_commit="$(git -C "$ROOT" rev-parse --short origin/master)"
  read -r behind ahead < <(git -C "$ROOT" rev-list --left-right --count origin/master...HEAD)
  if [[ "$behind" == 0 && "$ahead" == 0 ]]; then
    where="at origin/master ($master_commit)"
  else
    where="$ahead commit(s) ahead and $behind behind origin/master ($master_commit; not fetched here)"
  fi
else
  where="origin/master is unknown in this checkout"
fi
dirty="clean"
if [[ -n "$(git -C "$ROOT" status --porcelain --untracked-files=no)" ]]; then
  dirty="has uncommitted changes (they will be built and installed)"
fi
say "checkout:     $ROOT"
say "commit:       $head_commit, $where"
say "work tree:    $dirty"

status_json="$("$HERDR" status --json 2>/dev/null || true)"
[[ -n "$status_json" ]] || die "herdr status --json failed (is the server running?)"
handoff="$(json_field "d['server']['capabilities']['live_handoff']" <<<"$status_json")"
running_version="$(json_field "d['server']['version']" <<<"$status_json")"
installed_version="$(bin_version "$HERDR")"
panes_before="$(pane_count)"
say "server:       version ${running_version:-?}, live_handoff=${handoff:-?}"
say "installed:    $HERDR version ${installed_version:-?}"
say "panes:        ${panes_before:-?}"
[[ "$handoff" == "true" ]] || die "the running server does not offer live_handoff; restart it by hand instead"
[[ -n "$panes_before" ]] || die "cannot count the panes (herdr pane list failed)"
[[ -n "$installed_version" ]] || die "cannot read the installed version ($HERDR --version)"
if [[ -n "$running_version" && "$running_version" != "$installed_version" ]]; then
  say "warning:      the running server ($running_version) is not the installed binary ($installed_version)."
  say "              A rollback restores the installed binary, so the server would come back as"
  say "              $installed_version, not $running_version."
fi

backup_name() {
  # <name>.<installed version>.bak, or with a time suffix when that exists.
  local name="$1" candidate
  candidate="$BIN_DIR/$name.$installed_version.bak"
  if [[ -e "$candidate" ]]; then
    candidate="$BIN_DIR/$name.$installed_version.$(date +%Y%m%d-%H%M%S).bak"
  fi
  printf '%s' "$candidate"
}

if [[ "$DRY_RUN" == 1 ]]; then
  step "dry run: what the update would do (nothing below is run)"
  say "b. (cd $ROOT && $CARGO build --release --locked)   → $NEW_BIN"
  for entry in "${FILES[@]}"; do
    IFS='|' read -r src name mode <<<"$entry"
    if [[ -e "$BIN_DIR/$name" ]]; then
      say "c. back up  $BIN_DIR/$name → $(backup_name "$name")"
    else
      say "c. (no $BIN_DIR/$name yet; nothing to back up)"
    fi
  done
  for entry in "${FILES[@]}"; do
    IFS='|' read -r src name mode <<<"$entry"
    say "d. install  $src → $BIN_DIR/$name (mode $mode)"
  done
  say "e. $HERDR server live-handoff --import-exe $HERDR --expected-version <version of the new build>"
  say "f. check: server version == new version, panes >= $panes_before"
  say "g. on failure: restore the backups; if the new server already took over, hand off back to the restored binary"
  exit 0
fi

# --------------------------------------------------------------------- b
step "b. build"
confirm "build $head_commit with '$CARGO build --release --locked'?"
(cd "$ROOT" && "$CARGO" build --release --locked) || die "the build failed; nothing was changed"
[[ -x "$NEW_BIN" ]] || die "$NEW_BIN was not built; nothing was changed"
new_version="$(bin_version "$NEW_BIN")"
[[ -n "$new_version" ]] || die "cannot read the new version ($NEW_BIN --version); nothing was changed"
say "built:        $NEW_BIN version $new_version"
for entry in "${FILES[@]}"; do
  IFS='|' read -r src name mode <<<"$entry"
  [[ -f "$src" ]] || die "missing $src; nothing was changed"
done

# --------------------------------------------------------------------- c
step "c. back up"
confirm "back up the installed files in $BIN_DIR as *.$installed_version.bak?"
declare -A BACKUP=()
for entry in "${FILES[@]}"; do
  IFS='|' read -r src name mode <<<"$entry"
  if [[ -e "$BIN_DIR/$name" ]]; then
    dest="$(backup_name "$name")"
    cp -p "$BIN_DIR/$name" "$dest"
    BACKUP[$name]="$dest"
    say "backed up    $BIN_DIR/$name → $dest"
  else
    BACKUP[$name]=""
    say "skipped      $BIN_DIR/$name (not installed yet)"
  fi
done

handed_off=0
rollback() {
  # Undo d (and e when the new server already took over). Exit 1 or 3.
  local reason="$1" failed=0
  set +e
  step "g. rollback ($reason)"
  for entry in "${FILES[@]}"; do
    IFS='|' read -r src name mode <<<"$entry"
    local bak="${BACKUP[$name]}"
    if [[ -n "$bak" ]]; then
      if cp -p "$bak" "$BIN_DIR/$name.rollback.tmp" && mv -f "$BIN_DIR/$name.rollback.tmp" "$BIN_DIR/$name"; then
        say "restored     $BIN_DIR/$name ← $bak"
      else
        say "FAILED to restore $BIN_DIR/$name from $bak"
        failed=1
      fi
    else
      if rm -f "$BIN_DIR/$name"; then
        say "removed      $BIN_DIR/$name (it was not installed before)"
      else
        failed=1
      fi
    fi
  done
  local now
  now="$(server_version)"
  if [[ "$handed_off" == 1 || ( -n "$now" && "$now" != "$running_version" ) ]]; then
    local back_version
    back_version="$(bin_version "$HERDR")"
    say "the server runs ${now:-?}; handing off back to $HERDR (${back_version:-?})"
    if [[ -n "$back_version" ]] && "$HERDR" server live-handoff --import-exe "$HERDR" --expected-version "$back_version"; then
      say "handed back  server version $(server_version)"
    else
      say "FAILED to hand off back; the server may still run ${now:-?}. Check 'herdr status --json'."
      failed=1
    fi
  fi
  local panes_now
  panes_now="$(pane_count)"
  say "panes:        before ${panes_before}, now ${panes_now:-?}"
  if [[ "$failed" == 0 ]]; then
    say "result:       rolled back (exit 1)"
    exit 1
  fi
  say "result:       rollback incomplete (exit 3). Backups: ${BACKUP[*]}"
  exit 3
}

# --------------------------------------------------------------------- d
step "d. install"
confirm "install version $new_version into $BIN_DIR?"
trap 'rollback "interrupted"' INT TERM
for entry in "${FILES[@]}"; do
  IFS='|' read -r src name mode <<<"$entry"
  if ! install -m "$mode" "$src" "$BIN_DIR/$name.update.tmp" || ! mv -f "$BIN_DIR/$name.update.tmp" "$BIN_DIR/$name"; then
    rollback "installing $name failed"
  fi
  say "installed    $BIN_DIR/$name"
done
[[ "$(bin_version "$HERDR")" == "$new_version" ]] || rollback "the installed herdr does not report $new_version"

# --------------------------------------------------------------------- e
step "e. live handoff"
if ! (confirm "hand the $panes_before live pane(s) over to a server running $new_version?"); then
  # Installed but not handed off would leave a stale server: undo the install.
  rollback "stopped before the handoff"
fi
if ! "$HERDR" server live-handoff --import-exe "$HERDR" --expected-version "$new_version"; then
  rollback "live-handoff failed"
fi
handed_off=1

# --------------------------------------------------------------------- f
step "f. postflight"
after_version="$(server_version)"
panes_after="$(pane_count)"
say "server:       version ${after_version:-?} (expected $new_version)"
say "panes:        before $panes_before, after ${panes_after:-?}"
[[ "$after_version" == "$new_version" ]] || rollback "the server reports ${after_version:-nothing}, not $new_version"
[[ -n "$panes_after" && "$panes_after" -ge "$panes_before" ]] || rollback "panes went from $panes_before to ${panes_after:-?}"
trap - INT TERM
say ""
say "result:       updated to $new_version (backups: ${BACKUP[*]})"
