#!/usr/bin/env bash
# vm-ci.sh: deploy the staging and prod checkouts on this VM from origin.
#
#   vm-ci.sh poll                   check both branches, run the pipeline for what changed
#                                   (called by deploy/vm-ci.timer)
#   vm-ci.sh run <staging|prod> [--dry-run]
#   vm-ci.sh status                 last tried/deployed sha and the tail of the newest log
#
# Runs on the VPS only. One pipeline at a time across both environments (flock).
# Everything lives in functions and the file ends by calling main and exiting, so a
# `git merge` / `git reset` of this checkout can rewrite the file while it runs.

set -Eeuo pipefail
shopt -s nullglob inherit_errexit

STAGING_PROJECT=webapp-gold-staging
PROD_PROJECT=webapp-gold-notification
SERVICES_ALL=(market-data insight notification frontend)
STATE_DIR=${STATE_DIR:-$HOME/.vm-ci}
LOCK_FILE=${VM_CI_LOCK:-/tmp/gold-ci.lock}
HEALTH_TIMEOUT=${HEALTH_TIMEOUT:-120}
# One image build at a time: the VM has ~3.6 GB RAM shared with the live services, and a
# parallel pip/pandas + vite build can get them OOM-killed.
export COMPOSE_PARALLEL_LIMIT=1

# Per-environment settings, filled by load_env_config.
CI_ENV=""
CI_BRANCH=""
CI_DIR=""
CI_PROJECT=""
CI_COMPOSE_FILES=()
CI_PORT_MARKET=""
CI_PORT_INSIGHT=""
CI_PORT_NOTIFY=""
CI_PUBLIC_HOST=""

# Filled by a pipeline run.
OLD_SHA=""
NEW_SHA=""
SERVICES=()
PREV_SVC=()
PREV_IMG=()
NOPREV_SVC=()
SWAP_CADDY=0
PIPELINE_RC=0
RUN_LOG=""

ci_log() { printf 'ci[%s]: %s\n' "${CI_ENV:-poll}" "$*"; }
ci_die() {
  ci_log "ERROR: $*" >&2
  exit 1
}

usage() {
  printf '%s\n' "usage: vm-ci.sh poll | run <staging|prod> [--dry-run] | status" >&2
}

dir_for_env() {
  case $1 in
    staging) printf '%s\n' "${VM_CI_STAGING_DIR:-$HOME/webapp-gold-staging}" ;;
    prod) printf '%s\n' "${VM_CI_PROD_DIR:-$HOME/webapp-gold-notification}" ;;
  esac
}

# Sets the CI_* globals for one environment. Exports the compose variables that the
# compose files require, so they are set before every compose call.
load_env_config() {
  case $1 in
    staging)
      CI_ENV=staging
      CI_BRANCH=${VM_CI_STAGING_BRANCH:-staging}
      CI_DIR=$(dir_for_env staging)
      CI_PROJECT=$STAGING_PROJECT
      CI_COMPOSE_FILES=(docker-compose.yml docker-compose.staging.yml)
      CI_PORT_MARKET=18001
      CI_PORT_INSIGHT=18002
      CI_PORT_NOTIFY=13000
      CI_PUBLIC_HOST=""
      export STAGING_BIND=${STAGING_BIND:-100.104.236.79}
      export STAGING_ORIGIN=${STAGING_ORIGIN:-http://$STAGING_BIND:8080}
      ;;
    prod)
      CI_ENV=prod
      CI_BRANCH=${VM_CI_PROD_BRANCH:-main}
      CI_DIR=$(dir_for_env prod)
      CI_PROJECT=$PROD_PROJECT
      CI_COMPOSE_FILES=(docker-compose.yml docker-compose.vps.yml)
      CI_PORT_MARKET=8001
      CI_PORT_INSIGHT=8002
      CI_PORT_NOTIFY=3000
      export SITE_ADDRESS=${SITE_ADDRESS:-"gold.battlehooks.web.id, 43-133-145-183.sslip.io"}
      CI_PUBLIC_HOST=${SITE_ADDRESS%%,*}
      CI_PUBLIC_HOST=${CI_PUBLIC_HOST//[[:space:]]/}
      # SITE_ADDRESS may list several hosts for Caddy; the account API takes one origin.
      export PUBLIC_ORIGIN=${PUBLIC_ORIGIN:-https://$CI_PUBLIC_HOST}
      ;;
    *) ci_die "unknown environment '$1' (expected staging or prod)" ;;
  esac
}

# docker compose for the current environment, always with an explicit project name and
# from the checkout directory. Niced so builds do not starve the services.
ci_compose() {
  local -a files=()
  local f
  for f in "${CI_COMPOSE_FILES[@]}"; do files+=(-f "$f"); done
  (cd -- "$CI_DIR" && nice -n 10 docker compose -p "$CI_PROJECT" "${files[@]}" "$@")
}

# ---- pure helpers (no side effects, testable by sourcing) ----------------------------

# Changed paths on stdin -> services to rebuild, one per line, in canonical order.
classify_paths() { # env
  local env=$1 f s
  local -A want=()
  while IFS= read -r f; do
    case $f in
      *.md | */tests/* | services/agent/* | scripts/* | .github/* | deploy/*) ;;
      docker-compose.yml)
        for s in "${SERVICES_ALL[@]}"; do want[$s]=1; done
        ;;
      docker-compose.vps.yml)
        if [[ $env == prod ]]; then
          for s in "${SERVICES_ALL[@]}"; do want[$s]=1; done
        fi
        ;;
      docker-compose.staging.yml)
        if [[ $env == staging ]]; then
          for s in "${SERVICES_ALL[@]}"; do want[$s]=1; done
        fi
        ;;
      services/market-data/*) want[market-data]=1 ;;
      services/insight/*) want[insight]=1 ;;
      services/notification/*) want[notification]=1 ;;
      frontend/*) want[frontend]=1 ;;
    esac
  done
  for s in "${SERVICES_ALL[@]}"; do
    if [[ -n ${want[$s]:-} ]]; then printf '%s\n' "$s"; fi
  done
  return 0
}

# Rendered compose config on stdin -> the DB_SCHEMA values, one per line.
schema_values() {
  sed -n -E 's/^[[:space:]]*(-[[:space:]]*)?DB_SCHEMA[:=][[:space:]]*//p' |
    tr -d "\"'" | sed -E 's/[[:space:]]+$//'
}

# Rendered compose config on stdin. Staging: every DB_SCHEMA must end in _staging.
# Prod: none may mention staging. Both need at least one value. Messages go to stderr.
check_schemas() { # env
  local env=$1 text value bad=0
  local -a vals=()
  text=$(cat)
  mapfile -t vals < <(schema_values <<<"$text")
  if ((${#vals[@]} == 0)); then
    ci_log "isolation: no DB_SCHEMA values in the rendered $env config" >&2
    return 1
  fi
  for value in "${vals[@]}"; do
    if [[ $env == staging ]]; then
      if [[ $value != *_staging ]]; then
        ci_log "isolation: staging DB_SCHEMA '$value' does not end in _staging" >&2
        bad=1
      fi
    elif [[ $value == *staging* ]]; then
      ci_log "isolation: prod DB_SCHEMA '$value' mentions staging" >&2
      bad=1
    fi
  done
  if ((bad)); then return 1; fi
  return 0
}

# Rendered compose config on stdin: ACCOUNT_ORIGIN must be one origin. Notification
# crashes at startup on anything else, and so would the rollback.
check_account_origin() {
  local value
  value=$(sed -n -E 's/^[[:space:]]*ACCOUNT_ORIGIN:[[:space:]]*//p' | tr -d "\"'")
  if [[ ! $value =~ ^https?://[A-Za-z0-9.-]+(:[0-9]+)?$ ]]; then
    ci_log "ACCOUNT_ORIGIN '$value' is not a single origin" >&2
    return 1
  fi
}

# Is this git tree in the list of trees that passed staging?
tree_passed_staging() { # tree [file]
  local tree=$1 file=${2:-$STATE_DIR/staging.passed-trees}
  if [[ -z $tree || ! -f $file ]]; then return 1; fi
  grep -qxF -- "$tree" "$file"
}

# ---- state ---------------------------------------------------------------------------

read_state() { # name -> first line of $STATE_DIR/name, or empty
  local line=""
  if [[ -f $STATE_DIR/$1 ]]; then
    IFS= read -r line <"$STATE_DIR/$1" || true
  fi
  printf '%s' "$line"
}

write_state() { # name value
  printf '%s\n' "$2" >"$STATE_DIR/$1"
}

record_passed_tree() { # tree: append, dedupe (keep the newest occurrence), keep 200
  local tree=$1 file="$STATE_DIR/staging.passed-trees"
  {
    if [[ -f $file ]]; then grep -vxF -- "$tree" "$file" || true; fi
    printf '%s\n' "$tree"
  } | tail -n 200 >"$file.tmp"
  mv -f -- "$file.tmp" "$file"
}

short_sha() {
  if [[ -n $1 ]]; then printf '%s' "${1:0:7}"; else printf '-'; fi
}

# ---- logging per run -----------------------------------------------------------------

begin_run_log() { # env: tee all further output to a new per-run log, keep newest 30
  local logdir="$STATE_DIR/logs" logs=() i
  mkdir -p -- "$logdir"
  RUN_LOG="$logdir/$(date -u +%Y%m%dT%H%M%SZ)-$1-$$.log"
  : >"$RUN_LOG"
  logs=("$logdir"/*.log)
  for ((i = 0; i < ${#logs[@]} - 30; i++)); do
    rm -f -- "${logs[i]}"
  done
  exec > >(tee -a -- "$RUN_LOG") 2>&1
}

end_run_log() {
  exec >&- 2>&-
  wait
}

# ---- health and public checks --------------------------------------------------------

health_url() { # service -> loopback /health URL, or empty (frontend has none)
  case $1 in
    market-data) printf 'http://127.0.0.1:%s/health\n' "$CI_PORT_MARKET" ;;
    insight) printf 'http://127.0.0.1:%s/health\n' "$CI_PORT_INSIGHT" ;;
    notification) printf 'http://127.0.0.1:%s/health\n' "$CI_PORT_NOTIFY" ;;
    *) printf '\n' ;;
  esac
}

wait_healthy() { # services...
  local s url deadline
  for s in "$@"; do
    url=$(health_url "$s")
    if [[ -z $url ]]; then continue; fi
    deadline=$((SECONDS + HEALTH_TIMEOUT))
    until curl -fsS -m 5 -o /dev/null "$url"; do
      if ((SECONDS >= deadline)); then
        ci_log "$s did not become healthy at $url within ${HEALTH_TIMEOUT}s"
        return 1
      fi
      sleep 3
    done
    ci_log "$s healthy"
  done
  return 0
}

public_probe() { # path
  if [[ $CI_ENV == staging ]]; then
    curl -fsS -m 15 -o /dev/null "http://$STAGING_BIND:8080$1"
  else
    curl -fsS -m 15 -o /dev/null --resolve "$CI_PUBLIC_HOST:443:127.0.0.1" "https://$CI_PUBLIC_HOST$1"
  fi
}

check_public() {
  if ! public_probe /; then
    ci_log "public check failed: /"
    return 1
  fi
  sleep 5
  if ! public_probe /api/market-data/health; then
    ci_log "public check failed: /api/market-data/health"
    return 1
  fi
  ci_log "public check OK"
  return 0
}

# ---- pipeline ------------------------------------------------------------------------

restore_checkout() {
  git -C "$CI_DIR" reset --hard --quiet "$OLD_SHA" || ci_log "WARNING: could not reset checkout to ${OLD_SHA:0:7}"
}

# Failure before any container was touched: put the checkout back and stop.
fail_before_swap() {
  ci_log "FAILED: $*; restoring checkout to ${OLD_SHA:0:7}; containers untouched"
  restore_checkout
  exit 1
}

# Failure after the swap started: put the old images back, recreate only the services
# that had one, stop the ones that never had a container, restore the checkout, exit 1.
rollback_and_exit() {
  local reason=$1 i svc
  local -a back=()
  ci_log "FAILED: $reason; rolling back to ${OLD_SHA:0:7}"
  for i in "${!PREV_SVC[@]}"; do
    docker tag "${PREV_IMG[i]}" "$CI_PROJECT-${PREV_SVC[i]}:latest" ||
      ci_log "WARNING: could not retag ${PREV_SVC[i]} as latest"
    back+=("${PREV_SVC[i]}")
  done
  if ((SWAP_CADDY)); then back+=(caddy); fi
  # Never call `up` with an empty service list: that would start everything.
  if ((${#back[@]} > 0)); then
    ci_compose up -d --no-deps --no-build --force-recreate "${back[@]}" ||
      ci_log "WARNING: rollback up failed; check the containers by hand"
  fi
  for svc in "${NOPREV_SVC[@]}"; do
    ci_compose stop "$svc" || ci_log "WARNING: could not stop $svc"
  done
  restore_checkout
  ci_log "rolled back; exiting with failure"
  exit 1
}

# Test the freshly built images with throwaway containers. Returns non-zero on failure.
run_tests() {
  local s
  for s in "${SERVICES[@]}"; do
    case $s in
      market-data)
        [[ -d $CI_DIR/services/market-data/tests ]] || { ci_log "no services/market-data/tests"; return 1; }
        ci_log "testing market-data"
        docker run --rm --cpus 1 -m 1g -w /app \
          -v "$CI_DIR/services/market-data/tests:/app/tests:ro" \
          --entrypoint python "$CI_PROJECT-market-data" -m unittest discover -s tests || return 1
        ;;
      insight)
        ci_log "compiling insight"
        docker run --rm --cpus 1 -m 1g -w /app \
          --entrypoint python "$CI_PROJECT-insight" -m compileall -q app || return 1
        ;;
      notification)
        [[ -d $CI_DIR/services/notification/tests ]] || { ci_log "no services/notification/tests"; return 1; }
        ci_log "testing notification"
        docker run --rm --cpus 1 -m 1g -w /app \
          -v "$CI_DIR/services/notification/tests:/app/tests:ro" \
          --entrypoint sh "$CI_PROJECT-notification" -c 'node --test tests/*.test.mjs' || return 1
        ;;
      frontend)
        ci_log "frontend: the build succeeded, nothing further to test"
        ;;
    esac
  done
  return 0
}

# Services with no container at all (first bring-up) are added to the plan.
add_missing_services() {
  local svc cid
  local -A pick=()
  for svc in "${SERVICES[@]}"; do pick[$svc]=1; done
  for svc in "${SERVICES_ALL[@]}"; do
    cid=$(ci_compose ps -a -q "$svc") || ci_die "docker compose ps failed (is the daemon running?)"
    if [[ -z $cid && -z ${pick[$svc]:-} ]]; then
      pick[$svc]=1
      ci_log "$svc has no container yet; adding it (first bring-up)"
    fi
  done
  SERVICES=()
  for svc in "${SERVICES_ALL[@]}"; do
    if [[ -n ${pick[$svc]:-} ]]; then SERVICES+=("$svc"); fi
  done
  return 0
}

guard_isolation() { # env: abort before anything is built or swapped if staging could touch prod
  local env=$1 f declared rendered config resolved_staging resolved_prod
  [[ $STAGING_PROJECT != "$PROD_PROJECT" ]] || ci_die "isolation: staging and prod project names are identical"
  case $env in
    staging) [[ $CI_PROJECT == "$STAGING_PROJECT" ]] || ci_die "isolation: staging run uses project '$CI_PROJECT'" ;;
    prod) [[ $CI_PROJECT == "$PROD_PROJECT" ]] || ci_die "isolation: prod run uses project '$CI_PROJECT'" ;;
  esac

  for f in "${CI_COMPOSE_FILES[@]}"; do
    declared=$(sed -n -E 's/^name:[[:space:]]*//p' "$CI_DIR/$f" | tr -d "\"'" | sed -E 's/[[:space:]]+$//') ||
      ci_die "cannot read $f"
    if [[ -n $declared && $declared != "$CI_PROJECT" ]]; then
      ci_die "isolation: $f declares name '$declared' but the project is '$CI_PROJECT'"
    fi
  done

  config=$(ci_compose config) || ci_die "docker compose config failed for $env (check the compose files and .env)"
  rendered=$(sed -n -E 's/^name:[[:space:]]*//p' <<<"$config" | tr -d "\"'")
  if [[ -n $rendered && $rendered != "$CI_PROJECT" ]]; then
    ci_die "isolation: compose renders project '$rendered', expected '$CI_PROJECT'"
  fi
  if ! check_schemas "$env" <<<"$config"; then
    ci_die "isolation: DB_SCHEMA guard failed for $env; nothing was touched"
  fi

  resolved_staging=$(readlink -f -- "$(dir_for_env staging)")
  resolved_prod=$(readlink -f -- "$(dir_for_env prod)")
  if [[ $resolved_staging == "$resolved_prod" ]]; then
    ci_die "isolation: the staging directory resolves to prod's directory ($resolved_prod)"
  fi
  ci_log "isolation guards passed (project $CI_PROJECT)"
}

finish_ok() {
  local tree
  write_state "$CI_ENV.deployed" "$NEW_SHA"
  if [[ $CI_ENV == staging ]]; then
    tree=$(git -C "$CI_DIR" rev-parse "$NEW_SHA^{tree}") || ci_die "could not read the tree of ${NEW_SHA:0:7}"
    record_passed_tree "$tree"
  fi
  prune_rollback_tags
  ci_log "deployed ${NEW_SHA:0:7}"
}

# Keep the newest 3 rollback-* tags per <project>-<service>.
prune_rollback_tags() {
  local svc line i n
  local -a tags=()
  for svc in "${SERVICES_ALL[@]}"; do
    tags=()
    while IFS= read -r line; do
      if [[ $line == "$CI_PROJECT-$svc:rollback-"* ]]; then tags+=("$line"); fi
    done < <(docker images --format '{{.Repository}}:{{.Tag}}' "$CI_PROJECT-$svc" 2>/dev/null | sort)
    n=${#tags[@]}
    for ((i = 0; i < n - 3; i++)); do
      docker rmi "${tags[i]}" >/dev/null 2>&1 || true
    done
  done
  return 0
}

# Runs with the checkout at NEW_SHA and the services in SERVICES.
swap_and_verify() {
  local stamp svc cid img rollback_ref config up_list=()
  config=$(ci_compose config) || fail_before_swap "docker compose config failed on the new checkout"
  check_account_origin <<<"$config" || fail_before_swap "set PUBLIC_ORIGIN to the public https origin"
  stamp=$(date -u +%Y%m%d-%H%M)
  PREV_SVC=()
  PREV_IMG=()
  NOPREV_SVC=()
  SWAP_CADDY=0

  for svc in "${SERVICES[@]}"; do
    cid=$(ci_compose ps -q "$svc") || fail_before_swap "docker compose ps failed for $svc"
    cid=${cid%%$'\n'*}
    if [[ -z $cid ]]; then
      NOPREV_SVC+=("$svc")
      continue
    fi
    img=$(docker inspect -f '{{.Image}}' "$cid") || fail_before_swap "could not inspect the $svc container"
    rollback_ref=$CI_PROJECT-$svc:rollback-$stamp
    if docker image inspect "$img" >/dev/null 2>&1; then
      docker tag "$img" "$rollback_ref" ||
        fail_before_swap "could not tag the rollback image for $svc"
      ci_log "tagged $rollback_ref"
      PREV_SVC+=("$svc")
      PREV_IMG+=("$rollback_ref")
    elif docker commit "$cid" "$rollback_ref" >/dev/null 2>&1; then
      # A rebuild untags the image a running container started from, and a prune
      # can then delete it. Snapshot the container so the rollback point survives.
      ci_log "snapshotted the running $svc container (its image was pruned)"
      PREV_SVC+=("$svc")
      PREV_IMG+=("$rollback_ref")
    else
      # Both the image and its config are gone. There is nothing to roll back to,
      # but refusing to deploy would leave the service stuck on a lost image.
      ci_log "WARNING: $svc has no rollback point (image pruned, snapshot failed)"
    fi
  done

  up_list=("${SERVICES[@]}")
  if [[ $CI_ENV == staging ]]; then
    up_list+=(caddy)
    SWAP_CADDY=1
  fi
  ci_log "starting: ${up_list[*]}"
  ci_compose up -d --no-build --no-deps "${up_list[@]}" || rollback_and_exit "docker compose up failed"

  wait_healthy "${SERVICES[@]}" || rollback_and_exit "a service did not become healthy"
  sleep 5
  check_public || rollback_and_exit "the public site check failed"
  return 0
}

# One environment, end to end. Exits (via ci_die or fail_before_swap) on any failure.
pipeline() { # env dry_run(0|1)
  local env=$1 dry=$2 f branch dirty files tree
  load_env_config "$env"
  if ((dry)); then ci_log "dry run: nothing will be changed"; fi

  # 1. Preconditions.
  [[ -d $CI_DIR ]] || ci_die "$CI_DIR does not exist"
  [[ -f $CI_DIR/.env ]] || ci_die "$CI_DIR/.env is missing; compose would drop every credential"
  for f in "${CI_COMPOSE_FILES[@]}"; do
    [[ -f $CI_DIR/$f ]] || ci_die "$f is missing in $CI_DIR"
  done
  branch=$(git -C "$CI_DIR" rev-parse --abbrev-ref HEAD) || ci_die "$CI_DIR is not a git checkout"
  [[ $branch == "$CI_BRANCH" ]] || ci_die "checkout is on '$branch', expected '$CI_BRANCH'"
  dirty=$(git -C "$CI_DIR" status --porcelain --untracked-files=no) || ci_die "git status failed in $CI_DIR"
  [[ -z $dirty ]] || ci_die "tracked files are modified in $CI_DIR; refusing to overwrite them"

  # 2. Isolation guards.
  guard_isolation "$env"

  # 3. Fetch and decide.
  git -C "$CI_DIR" fetch --quiet origin "$CI_BRANCH" || ci_die "git fetch origin $CI_BRANCH failed"
  NEW_SHA=$(git -C "$CI_DIR" rev-parse FETCH_HEAD) || ci_die "could not read FETCH_HEAD"
  OLD_SHA=$(git -C "$CI_DIR" rev-parse HEAD) || ci_die "could not read HEAD"
  if ((dry == 0)); then write_state "$env.tried" "$NEW_SHA"; fi
  ci_log "origin/$CI_BRANCH is at ${NEW_SHA:0:7}; checkout is at ${OLD_SHA:0:7}"

  if [[ $NEW_SHA == "$OLD_SHA" ]]; then
    ci_log "nothing to do"
    return 0
  fi
  if [[ $CI_ENV == prod ]] && git -C "$CI_DIR" merge-base --is-ancestor "$NEW_SHA" "$OLD_SHA"; then
    ci_log "nothing to do: ${NEW_SHA:0:7} is behind the checkout"
    return 0
  fi
  if [[ $CI_ENV == prod ]]; then
    git -C "$CI_DIR" merge-base --is-ancestor "$OLD_SHA" "$NEW_SHA" ||
      ci_die "history diverged: ${OLD_SHA:0:7} is not an ancestor of ${NEW_SHA:0:7}; prod only fast-forwards"
  fi

  # 4. Prod promotion gate: the tree must have passed staging.
  if [[ $CI_ENV == prod ]]; then
    tree=$(git -C "$CI_DIR" rev-parse "$NEW_SHA^{tree}") || ci_die "could not read the tree of ${NEW_SHA:0:7}"
    if [[ ${PROD_SKIP_STAGING_GATE:-} == 1 ]]; then
      ci_log "WARNING: PROD_SKIP_STAGING_GATE=1; staging gate skipped for tree ${tree:0:7}"
    elif ! tree_passed_staging "$tree"; then
      ci_die "main's tree has not passed staging; merge staging into main (or set PROD_SKIP_STAGING_GATE=1 to override once)"
    fi
  fi

  # 5. Service detection.
  files=$(git -C "$CI_DIR" diff --name-only "$OLD_SHA" "$NEW_SHA") || ci_die "git diff failed"
  mapfile -t SERVICES < <(classify_paths "$env" <<<"$files")
  if grep -qx 'deploy/Caddyfile' <<<"$files"; then
    ci_log "NOTE: deploy/Caddyfile changed; Caddy is not restarted automatically, restart it by hand if the new config must apply"
  fi
  add_missing_services
  ci_log "services to deploy: ${SERVICES[*]:-none}"

  # 6. Dry run stops here.
  if ((dry)); then
    ci_log "plan: ${OLD_SHA:0:7} -> ${NEW_SHA:0:7}; services: ${SERVICES[*]:-none}; guards passed; dry run, no changes made"
    return 0
  fi

  # 7. Update the checkout.
  if [[ $CI_ENV == prod ]]; then
    git -C "$CI_DIR" merge --ff-only --quiet "$NEW_SHA" || ci_die "fast-forward to ${NEW_SHA:0:7} failed"
  else
    git -C "$CI_DIR" reset --hard --quiet "$NEW_SHA" || ci_die "reset to ${NEW_SHA:0:7} failed"
  fi
  ci_log "checkout is at ${NEW_SHA:0:7}"
  if ((${#SERVICES[@]} == 0)); then
    ci_log "no service code changed; containers untouched"
    finish_ok
    return 0
  fi

  # 8. Build before anything is swapped.
  ci_log "building: ${SERVICES[*]}"
  ci_compose build "${SERVICES[@]}" || fail_before_swap "docker compose build failed"

  # 9. Test the new images.
  run_tests || fail_before_swap "tests failed on the new images"

  # 10. Swap, health, public check; roll back on any failure after this point.
  swap_and_verify

  # 11. Record success and prune.
  finish_ok
  return 0
}

# Runs one pipeline in its own subshell, so a failure exits only that subshell. Sets
# PIPELINE_RC and always returns 0, so the caller (poll) can go on to the next env.
run_pipeline_isolated() { # env dry_run
  set +e
  (
    set -e
    begin_run_log "$1"
    trap end_run_log EXIT
    pipeline "$1" "$2"
  )
  PIPELINE_RC=$?
  set -e
  return 0
}

# ---- commands ------------------------------------------------------------------------

poll_env() { # env: never returns non-zero (poll must go on to the other environment)
  local env=$1 remote tried
  load_env_config "$env"
  if ! remote=$(git -C "$CI_DIR" ls-remote origin "refs/heads/$CI_BRANCH" | awk 'NR == 1 { print $1 }'); then
    ci_log "poll: ls-remote failed; skipping this poll"
    return 0
  fi
  if [[ -z $remote ]]; then
    ci_log "poll: branch $CI_BRANCH not found on origin; skipping"
    return 0
  fi
  tried=$(read_state "$env.tried")
  if [[ $remote == "$tried" ]]; then return 0; fi

  # Recorded before the run, so a failing sha (even one failing a precondition) is not
  # retried on every poll; a new commit or `vm-ci.sh run` is needed.
  write_state "$env.tried" "$remote"
  run_pipeline_isolated "$env" 0
  if ((PIPELINE_RC != 0)); then
    ci_log "poll: run for ${remote:0:7} failed (exit $PIPELINE_RC); not retried until a new commit or a manual run"
  fi
  return 0
}

take_lock() { # fd 9 on the shared lock file; returns 1 if another run holds it
  command -v flock >/dev/null 2>&1 || ci_die "flock(1) not found (install util-linux)"
  exec 9>"$LOCK_FILE"
  flock -n 9
}

cmd_poll() {
  if ! take_lock; then exit 0; fi
  local env
  for env in staging prod; do
    poll_env "$env"
  done
}

cmd_run() { # env [--dry-run]
  local env=${1:-} dry=0 arg
  case $env in
    staging | prod) ;;
    *) usage; exit 2 ;;
  esac
  for arg in "${@:2}"; do
    case $arg in
      --dry-run) dry=1 ;;
      *) usage; exit 2 ;;
    esac
  done
  if ! take_lock; then
    printf 'vm-ci: another run holds %s; not starting\n' "$LOCK_FILE" >&2
    exit 1
  fi
  run_pipeline_isolated "$env" "$dry"
  exit "$PIPELINE_RC"
}

cmd_status() {
  local env log
  local -a logs=()
  for env in staging prod; do
    printf '%s: tried=%s deployed=%s\n' "$env" \
      "$(short_sha "$(read_state "$env.tried")")" \
      "$(short_sha "$(read_state "$env.deployed")")"
    logs=("$STATE_DIR"/logs/*-"$env"-*.log)
    if ((${#logs[@]} == 0)); then
      printf '  no runs logged\n'
      continue
    fi
    log=${logs[${#logs[@]} - 1]}
    printf '  newest log: %s\n' "$log"
    tail -n 5 -- "$log" | sed 's/^/  | /'
  done
}

main() {
  mkdir -p -- "$STATE_DIR"
  case ${1:-} in
    poll) cmd_poll ;;
    run) shift; cmd_run "$@" ;;
    status) cmd_status ;;
    *) usage; exit 2 ;;
  esac
}

[[ -n ${DEPLOY_SOURCE_ONLY:-} ]] || { main "$@"; exit; }
