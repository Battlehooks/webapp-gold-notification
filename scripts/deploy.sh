#!/usr/bin/env bash
# Deploy origin/main (or one specific commit of it) on the VPS.
#
# Runs ON the VPS. Two ways in:
#   - GitHub Actions: the deploy SSH key is pinned in authorized_keys to this script
#     (command="bash .../scripts/deploy.sh",restrict ...), and the workflow passes the
#     commit SHA as the SSH "command", which arrives here as $SSH_ORIGINAL_COMMAND.
#   - By hand:  bash scripts/deploy.sh [<sha>]      (DRY_RUN=1 prints the plan only)
#
# What it does: fast-forward the checkout, work out which services the diff touches,
# tag their current images as rollback-<utc timestamp>, rebuild only those, wait for
# health, then check the public site. If anything after the image swap fails, the old
# images and the old commit are put back and the script exits non-zero.
#
# The whole script lives inside main() and ends with `main; exit`, because the
# fast-forward below rewrites this very file while bash is running it.

set -Eeuo pipefail

REPO_DIR=${REPO_DIR:-$HOME/webapp-gold-notification}
export SITE_ADDRESS=${SITE_ADDRESS:-"gold.battlehooks.web.id, 43-133-145-183.sslip.io"}
HEALTH_TIMEOUT=${HEALTH_TIMEOUT:-120}

log() { printf 'deploy: %s\n' "$*"; }
die() { printf 'deploy: ERROR: %s\n' "$*" >&2; exit 1; }

# Services whose containers must be rebuilt for the diff $1..$2, one per line.
changed_services() {
  local -A want=()
  local f s
  while IFS= read -r f; do
    case $f in
      *.md | */tests/* | services/agent/* | scripts/* | .github/* | deploy/*) ;;
      docker-compose.yml | docker-compose.vps.yml)
        for s in market-data insight notification frontend; do want[$s]=1; done ;;
      services/market-data/*) want[market-data]=1 ;;
      services/insight/*) want[insight]=1 ;;
      services/notification/*) want[notification]=1 ;;
      frontend/*) want[frontend]=1 ;;
    esac
  done < <(git diff --name-only "$1" "$2")
  for s in market-data insight notification frontend; do
    [[ -n ${want[$s]:-} ]] && printf '%s\n' "$s"
  done
  return 0
}

# Host port a service's /health is published on (the frontend has none; it is covered
# by the public-site check).
health_url() {
  case $1 in
    market-data) echo http://127.0.0.1:8001/health ;;
    insight) echo http://127.0.0.1:8002/health ;;
    notification) echo http://127.0.0.1:3000/health ;;
  esac
}

wait_healthy() { # services...
  local deadline=$((SECONDS + HEALTH_TIMEOUT)) s url
  for s in "$@"; do
    url=$(health_url "$s")
    [[ -z $url ]] && continue
    until curl -fsS -m 5 -o /dev/null "$url"; do
      ((SECONDS < deadline)) || { log "$s did not become healthy at $url"; return 1; }
      sleep 3
    done
    log "$s healthy"
  done
}

check_public() {
  local host=${SITE_ADDRESS%%,*}
  curl -fsS -m 15 -o /dev/null --resolve "$host:443:127.0.0.1" "https://$host/" &&
    curl -fsS -m 15 -o /dev/null --resolve "$host:443:127.0.0.1" "https://$host/api/market-data/health" &&
    log "public site and /api/market-data/health OK via https://$host"
}

main() {
  local target=${1:-${SSH_ORIGINAL_COMMAND:-}}
  [[ -z $target || $target =~ ^[0-9a-f]{40}$ ]] || die "argument must be empty or a full 40-char commit sha"

  cd "$REPO_DIR"
  exec 9>/tmp/gold-deploy.lock
  flock -n 9 || die "another deploy is already running"

  [[ -f .env ]] || die "$REPO_DIR/.env is missing; compose would silently drop every credential"
  [[ $(git rev-parse --abbrev-ref HEAD) == main ]] || die "checkout is not on main (is it still on a hotfix branch?)"
  [[ -z $(git status --porcelain --untracked-files=no) ]] || die "tracked files are modified on the VPS; refusing to overwrite"

  git fetch --quiet origin main
  local old new
  old=$(git rev-parse HEAD)
  new=${target:-$(git rev-parse origin/main)}
  git cat-file -e "$new^{commit}" 2>/dev/null || die "commit $new is not in the fetched history"
  git merge-base --is-ancestor "$new" origin/main || die "commit $new is not on origin/main"

  if [[ $old == "$new" ]] || git merge-base --is-ancestor "$new" "$old"; then
    log "VPS already at or past ${new:0:7}; nothing to do"
    return 0
  fi
  git merge-base --is-ancestor "$old" "$new" || die "history diverged: ${old:0:7} is not an ancestor of ${new:0:7}"

  local services=()
  mapfile -t services < <(changed_services "$old" "$new")
  log "${old:0:7} -> ${new:0:7}; rebuilding: ${services[*]:-(none)}"
  local files
  files=$(git diff --name-only "$old" "$new")
  if grep -qx 'deploy/Caddyfile' <<<"$files"; then
    log "NOTE: deploy/Caddyfile changed; Caddy is not restarted automatically, do it by hand"
  fi

  if [[ -n ${DRY_RUN:-} ]]; then
    log "DRY_RUN set; stopping before any change"
    return 0
  fi

  git merge --ff-only --quiet "$new"
  if ((${#services[@]} == 0)); then
    log "no service code changed; checkout updated, containers untouched"
    return 0
  fi

  local compose=(docker compose -f docker-compose.yml -f docker-compose.vps.yml)
  local stamp project s cid
  stamp=$(date -u +%Y%m%d-%H%M)
  declare -A prev_image=()
  for s in "${services[@]}"; do
    cid=$("${compose[@]}" ps -q "$s")
    [[ -n $cid ]] || continue
    project=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$cid")
    prev_image[$s]=$(docker inspect -f '{{.Image}}' "$cid")
    docker tag "${prev_image[$s]}" "$project-$s:rollback-$stamp"
    log "tagged $project-$s:rollback-$stamp"
  done

  rollback() {
    log "FAILED; rolling back to ${old:0:7}"
    git reset --hard --quiet "$old"
    for s in "${!prev_image[@]}"; do
      docker tag "${prev_image[$s]}" "$project-$s:latest"
    done
    # Never call `up` with an empty service list: that would start everything.
    if ((${#prev_image[@]} > 0)); then
      "${compose[@]}" up -d --no-deps --no-build --force-recreate "${!prev_image[@]}" || true
    fi
    exit 1
  }

  "${compose[@]}" up -d --build --no-deps "${services[@]}" || rollback
  wait_healthy "${services[@]}" || rollback
  sleep 5
  check_public || rollback
  log "deployed ${new:0:7}"
}

[[ -n ${DEPLOY_SOURCE_ONLY:-} ]] || { main "$@"; exit; }
