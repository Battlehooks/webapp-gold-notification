#!/usr/bin/env bash
# backup-db.sh: daily pg_dump of the production schemas, verified before it is kept.
#
#   backup-db.sh run              dump, verify and keep the newest dumps in BACKUP_DIR
#   backup-db.sh verify [file]    restore a dump into a throwaway container and count rows
#   backup-db.sh status           age of the newest dump and free disk; exit 1 when stale
#
# Runs on the VPS host, which has Docker but no Postgres client, so every tool runs in a
# postgres:<major>-alpine container. The database URL comes from BACKUP_ENV_FILE and never
# goes into an argv: docker receives only PG* variable names (-e PGHOST), and the values
# reach it through the environment of the docker CLI. Everything lives in functions and
# the file ends by calling main and exiting, so a deploy can rewrite it while it runs.
# Tests can source it with BACKUP_DB_SOURCE_ONLY=1.

set -Eeuo pipefail
shopt -s nullglob inherit_errexit

BACKUP_ENV_FILE=${BACKUP_ENV_FILE:-$HOME/webapp-gold-notification/.env}
BACKUP_DIR=${BACKUP_DIR:-$HOME/backups/webapp-gold}
BACKUP_KEEP_DAYS=${BACKUP_KEEP_DAYS:-14}
BACKUP_MIN_FREE_KB=${BACKUP_MIN_FREE_KB:-3145728}
BACKUP_LOCK_WAIT=${BACKUP_LOCK_WAIT:-600}
BACKUP_PROBE_MAJOR=${BACKUP_PROBE_MAJOR:-17}

REQUIRED_SCHEMAS=(market_data insight notification)
OPTIONAL_SCHEMAS=(agent)

# Script state. No name here may start with PG: unset_pg_env removes every PG* variable.
CONTAINER=""
BG_PID=""
COUNTER=0
TMP_FILE=""
TMP_FILES=()
DUMP_NAMES=()
EXPECTED=()
ENV_FLAGS=()
SERVER_MAJOR=""
SERVER_IMAGE=""
DUMP_TMP=""
DUMP_NAME=""
DUMP_SIZE=0
FREE_KB=0
EPOCH=0
PCT_OUT=""
DB_URL=""
DB_URL_DECODED=""
DB_RAW_USER=""
DB_USER=""
DB_RAW_PASSWORD=""
DB_PASSWORD=""
DB_RAW_HOST=""
DB_HOST=""
DB_PORT=""
DB_NAME=""

backup_log() { printf 'backup-db: %s\n' "$*" >&2; }
backup_die() {
  backup_log "ERROR: $*"
  exit 1
}

usage() {
  printf '%s\n' "usage: backup-db.sh run | verify [file] | status" >&2
}

# ---- cleanup -------------------------------------------------------------------------

on_exit() {
  local rc=$? f
  trap - EXIT
  trap '' INT TERM
  if [[ -n $BG_PID ]]; then
    kill "$BG_PID" 2>/dev/null || true
    # Remove first: the docker CLI only exits once its container has stopped.
    remove_container
    wait "$BG_PID" 2>/dev/null || true
    BG_PID=""
  fi
  remove_container
  for f in "${TMP_FILES[@]}"; do
    rm -f -- "$f"
  done
  exit "$rc"
}

# ---- process and container helpers ---------------------------------------------------

# Synchronous docker call with the lock fd closed for the child.
dsync() { docker "$@" 9>&-; }

# Runs "$@" with the given stdin, stdout and stderr files, waits, returns its status.
# Backgrounded so that a TERM or INT trap fires at once; BG_PID lets on_exit kill it.
run_bg() {
  local in=$1 out=$2 err=$3 rc=0
  shift 3
  "$@" <"$in" >"$out" 2>"$err" 9>&- &
  BG_PID=$!
  wait "$BG_PID" || rc=$?
  BG_PID=""
  return "$rc"
}

pause_brief() {
  sleep 1 9>&- &
  BG_PID=$!
  wait "$BG_PID" || true
  BG_PID=""
}

new_container() { # kind: sets CONTAINER to a fresh unique name
  COUNTER=$((COUNTER + 1))
  CONTAINER="webapp-gold-db-backup-$1-$$-$COUNTER"
}

remove_container() {
  if [[ -n $CONTAINER ]]; then
    dsync rm -fv "$CONTAINER" >/dev/null 2>&1 || true
    CONTAINER=""
  fi
}

new_tmp() { # kind: sets TMP_FILE to a fresh empty file in BACKUP_DIR, removed on exit
  COUNTER=$((COUNTER + 1))
  TMP_FILE="$BACKUP_DIR/.tmp.$1.$$.$COUNTER"
  TMP_FILES+=("$TMP_FILE")
  : >"$TMP_FILE"
}

# PG* variables that are set, as "-e NAME" pairs. Names only: values stay in the env.
pg_env_flags() {
  local v
  ENV_FLAGS=()
  for v in ${!PG@}; do
    ENV_FLAGS+=(-e "$v")
  done
}

unset_pg_env() {
  local v
  for v in ${!PG@}; do
    unset -v "$v"
  done
}

# Container stderr, with every credential value replaced by ***.
show_err() { # file
  redact_stream <"$1" >&2 || true
}

redact_stream() { # stdin -> stdout; longest values first, empty values skipped
  local line v i j tmp
  local -a vals=()
  for v in "$DB_URL" "$DB_URL_DECODED" "$DB_RAW_USER" "$DB_USER" \
    "$DB_RAW_PASSWORD" "$DB_PASSWORD" "$DB_RAW_HOST" "$DB_HOST"; do
    if [[ -n $v ]]; then vals+=("$v"); fi
  done
  for ((i = 0; i < ${#vals[@]}; i++)); do
    for ((j = i + 1; j < ${#vals[@]}; j++)); do
      if ((${#vals[j]} > ${#vals[i]})); then
        tmp=${vals[i]}
        vals[i]=${vals[j]}
        vals[j]=$tmp
      fi
    done
  done
  while IFS= read -r line || [[ -n $line ]]; do
    for v in "${vals[@]}"; do
      line=${line//"$v"/***}
    done
    printf '%s\n' "$line"
  done
}

# ---- configuration -------------------------------------------------------------------

validate_config() {
  local name value
  for name in BACKUP_KEEP_DAYS BACKUP_MIN_FREE_KB BACKUP_LOCK_WAIT BACKUP_PROBE_MAJOR; do
    value=${!name}
    if ! [[ $value =~ ^(0|[1-9][0-9]*)$ ]]; then
      backup_die "$name must be a whole number without leading zeros"
    fi
  done
  if ((BACKUP_KEEP_DAYS < 1 || BACKUP_PROBE_MAJOR < 1)); then
    backup_die "BACKUP_KEEP_DAYS and BACKUP_PROBE_MAJOR must be at least 1"
  fi
  if [[ -z $BACKUP_ENV_FILE || -z $BACKUP_DIR ]]; then
    backup_die "BACKUP_ENV_FILE and BACKUP_DIR must not be empty"
  fi
}

# ---- DATABASE_URL --------------------------------------------------------------------

# Sets DB_URL to the value of the last DATABASE_URL line in BACKUP_ENV_FILE.
read_env_database_url() {
  local line value found=0
  DB_URL=""
  [[ -r $BACKUP_ENV_FILE ]] || backup_die "cannot read BACKUP_ENV_FILE ($BACKUP_ENV_FILE)"
  while IFS= read -r line || [[ -n $line ]]; do
    line=${line%$'\r'}
    line=${line#"${line%%[![:space:]]*}"}
    if [[ $line == export[[:space:]]* ]]; then
      line=${line#export}
      line=${line#"${line%%[![:space:]]*}"}
    fi
    if [[ $line != DATABASE_URL=* ]]; then continue; fi
    value=${line#DATABASE_URL=}
    value=${value#"${value%%[![:space:]]*}"}
    case $value in
      \"*)
        value=${value#\"}
        [[ $value == *\"* ]] || backup_die "DATABASE_URL has an unterminated double quote"
        value=${value%%\"*}
        ;;
      \'*)
        value=${value#\'}
        [[ $value == *\'* ]] || backup_die "DATABASE_URL has an unterminated single quote"
        value=${value%%\'*}
        ;;
      *)
        value=${value%%[[:space:]]#*}
        value=${value%"${value##*[![:space:]]}"}
        ;;
    esac
    found=1
    DB_URL=$value
  done <"$BACKUP_ENV_FILE"
  if ((found == 0)); then backup_die "DATABASE_URL is not set in BACKUP_ENV_FILE"; fi
  if [[ -z $DB_URL ]]; then backup_die "DATABASE_URL is blank in BACKUP_ENV_FILE"; fi
}

# Percent-decodes $1 into PCT_OUT. Returns 1 for a malformed escape or %00. No '+' to space.
pct_decode() {
  local LC_ALL=C s=$1 out="" i=0 n c hex
  n=${#s}
  while ((i < n)); do
    c=${s:i:1}
    if [[ $c == % ]]; then
      hex=${s:i+1:2}
      [[ $hex =~ ^[0-9A-Fa-f]{2}$ ]] || return 1
      [[ $hex != 00 ]] || return 1
      printf -v c "\\x$hex"
      i=$((i + 3))
    else
      i=$((i + 1))
    fi
    out+=$c
  done
  PCT_OUT=$out
}

# set_pg_var NAME VALUE: export NAME when VALUE is non-empty.
set_pg_var() {
  if [[ -n $2 ]]; then
    printf -v "$1" '%s' "$2"
    export "$1"
  fi
}

# Parses a postgres:// or postgresql:// URL: sets DB_* and exports the PG* it implies.
parse_database_url() {
  local url=$1 rest="" scan="" userinfo="" hostport="" after="" query="" pathpart=""
  local raw_user="" raw_pw="" raw_host="" port_raw="" inner="" rem="" pair=""
  local key_raw="" key="" val_raw="" var=""
  case $url in
    postgres://*) rest=${url#postgres://} ;;
    postgresql://*) rest=${url#postgresql://} ;;
    *) backup_die "DATABASE_URL must start with postgres:// or postgresql:// (key=value DSNs are not supported)" ;;
  esac
  pct_decode "$url" || backup_die "DATABASE_URL has an invalid percent-encoding"
  DB_URL_DECODED=$PCT_OUT

  scan=${rest%%[/?]*}
  if [[ $scan == *@* ]]; then
    userinfo=${rest%%@*}
    rest=${rest#*@}
  fi
  hostport=${rest%%[/?]*}
  after=${rest:${#hostport}}
  if [[ $after == *\?* ]]; then
    query=${after#*\?}
    after=${after%%\?*}
  fi
  pathpart=${after#/}

  if [[ $userinfo == *:* ]]; then
    raw_user=${userinfo%%:*}
    raw_pw=${userinfo#*:}
  else
    raw_user=$userinfo
  fi

  case $hostport in
    *,*) backup_die "multiple hosts are not supported in DATABASE_URL" ;;
    \[*)
      inner=${hostport#\[}
      [[ $inner == *\]* ]] || backup_die "DATABASE_URL has an unterminated IPv6 host"
      raw_host=${inner%%\]*}
      inner=${inner#*\]}
      case $inner in
        "") port_raw="" ;;
        :*) port_raw=${inner#:} ;;
        *) backup_die "DATABASE_URL has an invalid host" ;;
      esac
      ;;
    *)
      raw_host=${hostport%%:*}
      port_raw=""
      if [[ $hostport == *:* ]]; then port_raw=${hostport#*:}; fi
      ;;
  esac
  [[ -n $raw_host ]] || backup_die "DATABASE_URL has no host"
  [[ $raw_host != *@* ]] || backup_die "DATABASE_URL has an '@' before the host (percent-encode '@' in the password)"
  [[ -n $raw_user ]] || backup_die "DATABASE_URL has no user"

  DB_PORT=5432
  if [[ -n $port_raw ]]; then
    [[ $port_raw =~ ^[0-9]{1,5}$ ]] || backup_die "DATABASE_URL port is not a number"
    DB_PORT=$((10#$port_raw))
    ((DB_PORT >= 1 && DB_PORT <= 65535)) || backup_die "DATABASE_URL port is out of range"
  fi

  pct_decode "$raw_user" || backup_die "invalid percent-encoding in the user name"
  DB_USER=$PCT_OUT
  pct_decode "$raw_pw" || backup_die "invalid percent-encoding in the password"
  DB_PASSWORD=$PCT_OUT
  pct_decode "$raw_host" || backup_die "invalid percent-encoding in the host"
  DB_HOST=$PCT_OUT
  if [[ -n $pathpart ]]; then
    pct_decode "$pathpart" || backup_die "invalid percent-encoding in the database name"
    DB_NAME=$PCT_OUT
  else
    DB_NAME=$DB_USER
  fi
  DB_RAW_USER=$raw_user
  DB_RAW_PASSWORD=$raw_pw
  DB_RAW_HOST=$raw_host

  set_pg_var PGHOST "$DB_HOST"
  set_pg_var PGPORT "$DB_PORT"
  set_pg_var PGUSER "$DB_USER"
  set_pg_var PGPASSWORD "$DB_PASSWORD"
  set_pg_var PGDATABASE "$DB_NAME"

  rem=$query
  while [[ -n $rem ]]; do
    pair=${rem%%&*}
    if [[ $rem == *'&'* ]]; then rem=${rem#*&}; else rem=""; fi
    if [[ -z $pair ]]; then continue; fi
    key_raw=${pair%%=*}
    val_raw=""
    if [[ $pair == *=* ]]; then val_raw=${pair#*=}; fi
    if pct_decode "$key_raw"; then key=$PCT_OUT; else key="?"; fi
    if [[ ! $key =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]]; then
      backup_die "unrecognised DATABASE_URL parameter"
    fi
    case $key in
      sslmode) var=PGSSLMODE ;;
      channel_binding) var=PGCHANNELBINDING ;;
      application_name) var=PGAPPNAME ;;
      connect_timeout) var=PGCONNECT_TIMEOUT ;;
      options) var=PGOPTIONS ;;
      gssencmode) var=PGGSSENCMODE ;;
      target_session_attrs) var=PGTARGETSESSIONATTRS ;;
      *) backup_die "unsupported DATABASE_URL parameter '$key'" ;;
    esac
    pct_decode "$val_raw" || backup_die "invalid percent-encoding in the '$key' parameter"
    set_pg_var "$var" "$PCT_OUT"
  done
  if [[ -z ${PGCONNECT_TIMEOUT:-} ]]; then set_pg_var PGCONNECT_TIMEOUT 15; fi
}

load_credentials() {
  read_env_database_url
  parse_database_url "$DB_URL"
}

# ---- disk and lock -------------------------------------------------------------------

# Sets FREE_KB for the nearest existing directory at or above $1.
free_kb() {
  local probe=$1 out
  while [[ ! -d $probe ]]; do
    case $probe in
      */*) probe=${probe%/*} ;;
      *) probe=. ;;
    esac
    if [[ -z $probe ]]; then probe=/; fi
  done
  out=$(df -Pk -- "$probe" | awk 'NR == 2 { print $4 }') || backup_die "df failed on $probe"
  [[ $out =~ ^[0-9]+$ ]] || backup_die "could not read the free disk space on $probe"
  FREE_KB=$out
}

check_free_space() { # dir
  free_kb "$1"
  if ((FREE_KB < BACKUP_MIN_FREE_KB)); then
    backup_die "insufficient free space: ${FREE_KB} KB free under $1, BACKUP_MIN_FREE_KB is $BACKUP_MIN_FREE_KB"
  fi
}

# Creates BACKUP_DIR (0700) and takes the exclusive lock on its .lock file.
take_lock() {
  mkdir -p -- "$BACKUP_DIR"
  chmod 700 -- "$BACKUP_DIR"
  exec 9>>"$BACKUP_DIR/.lock"
  if ! flock -w "$BACKUP_LOCK_WAIT" 9; then
    backup_die "could not get the lock on $BACKUP_DIR/.lock within ${BACKUP_LOCK_WAIT}s (another run holds it)"
  fi
}

# Only after the lock: anything left over belongs to a run that died.
cleanup_leftovers() {
  local f id ids
  for f in "$BACKUP_DIR"/.tmp.*; do
    rm -f -- "$f"
  done
  ids=$(dsync ps -aq --filter label=webapp-gold-db-backup=1) || backup_die "docker ps failed (is the daemon running?)"
  for id in $ids; do
    dsync rm -fv "$id" >/dev/null 2>&1 || true
  done
}

# ---- dumping -------------------------------------------------------------------------

# The attached containers use --log-driver none: the default driver would keep a second
# copy of everything on stdout, the dump included, under /var/lib/docker.

ensure_image() { # image: pull it when docker does not have it
  local img=$1 rc=0 out err
  if dsync image inspect "$img" >/dev/null 2>&1; then return 0; fi
  backup_log "pulling $img"
  new_tmp pull-out
  out=$TMP_FILE
  new_tmp pull-err
  err=$TMP_FILE
  run_bg /dev/null "$out" "$err" docker pull "$img" || rc=$?
  if ((rc != 0)); then
    show_err "$err"
    backup_die "could not pull $img (exit $rc)"
  fi
}

has_schema() { # comma-separated list, schema
  [[ ",$1," == *",$2,"* ]]
}

probe_server() {
  local sqlf out err line num schemas s rc=0
  ensure_image "postgres:$BACKUP_PROBE_MAJOR-alpine"
  new_tmp probe-sql
  sqlf=$TMP_FILE
  cat >"$sqlf" <<'SQL'
SELECT current_setting('server_version_num') || '|' ||
       coalesce(string_agg(nspname::text, ',' ORDER BY nspname), '')
FROM pg_namespace
WHERE nspname IN ('market_data', 'insight', 'notification', 'agent');
SQL
  new_tmp probe-out
  out=$TMP_FILE
  new_tmp probe-err
  err=$TMP_FILE
  pg_env_flags
  new_container probe
  run_bg "$sqlf" "$out" "$err" docker run -i --name "$CONTAINER" \
    --label webapp-gold-db-backup=1 --init --memory 256m --log-driver none --cpus 1 \
    "${ENV_FLAGS[@]}" --entrypoint psql "postgres:$BACKUP_PROBE_MAJOR-alpine" \
    -XAtqw -v ON_ERROR_STOP=1 || rc=$?
  remove_container
  if ((rc != 0)); then
    show_err "$err"
    backup_die "server probe failed (exit $rc)"
  fi
  line=""
  read -r line <"$out" || true
  if [[ $line != *'|'* ]]; then backup_die "server probe returned no usable row"; fi
  num=${line%%|*}
  schemas=${line#*|}
  [[ $num =~ ^[0-9]+$ ]] || backup_die "server probe returned an unexpected version"
  SERVER_MAJOR=$((10#$num / 10000))
  ((SERVER_MAJOR >= 1)) || backup_die "server probe returned an unexpected version"
  for s in "${REQUIRED_SCHEMAS[@]}"; do
    has_schema "$schemas" "$s" || backup_die "required schema '$s' is missing from the database"
  done
  EXPECTED=("${REQUIRED_SCHEMAS[@]}")
  for s in "${OPTIONAL_SCHEMAS[@]}"; do
    if has_schema "$schemas" "$s"; then EXPECTED+=("$s"); fi
  done
  SERVER_IMAGE="postgres:$SERVER_MAJOR-alpine"
  backup_log "server major $SERVER_MAJOR; dumping: ${EXPECTED[*]}"
}

dump_schemas() {
  local s err rc=0
  local -a dump_args=()
  for s in "${EXPECTED[@]}"; do dump_args+=(-n "$s"); done
  new_tmp dump
  DUMP_TMP=$TMP_FILE
  new_tmp dump-err
  err=$TMP_FILE
  pg_env_flags
  new_container dump
  run_bg /dev/null "$DUMP_TMP" "$err" docker run --name "$CONTAINER" \
    --label webapp-gold-db-backup=1 --init --memory 512m --log-driver none --cpus 1 \
    "${ENV_FLAGS[@]}" --entrypoint nice "$SERVER_IMAGE" \
    -n 10 pg_dump -w -Fc --strict-names --lock-wait-timeout=60000 "${dump_args[@]}" || rc=$?
  remove_container
  if ((rc != 0)); then
    show_err "$err"
    backup_die "pg_dump failed (exit $rc)"
  fi
  if [[ ! -s $DUMP_TMP ]]; then backup_die "pg_dump wrote nothing"; fi
}

validate_dump() {
  local s list err rc=0
  new_tmp list
  list=$TMP_FILE
  new_tmp list-err
  err=$TMP_FILE
  new_container list
  run_bg "$DUMP_TMP" "$list" "$err" docker run -i --name "$CONTAINER" \
    --label webapp-gold-db-backup=1 --init --memory 512m --log-driver none --cpus 1 --network none \
    --entrypoint pg_restore "$SERVER_IMAGE" --list || rc=$?
  remove_container
  if ((rc != 0)); then
    show_err "$err"
    backup_die "pg_restore --list failed (exit $rc)"
  fi
  for s in "${EXPECTED[@]}"; do
    if ! awk -v s="$s" '$4 == "SCHEMA" && $5 == "-" && $6 == s { found = 1 } END { exit !found }' "$list"; then
      backup_die "dump listing has no schema '$s'"
    fi
  done

  rc=0
  new_tmp fullread-err
  err=$TMP_FILE
  new_container fullread
  run_bg "$DUMP_TMP" /dev/null "$err" docker run -i --name "$CONTAINER" \
    --label webapp-gold-db-backup=1 --init --memory 512m --log-driver none --cpus 1 --network none \
    --entrypoint pg_restore "$SERVER_IMAGE" -f /dev/null || rc=$?
  remove_container
  if ((rc != 0)); then
    show_err "$err"
    backup_die "pg_restore full read failed (exit $rc)"
  fi
}

finalize_dump() {
  local stamp target
  stamp=$(date -u +%Y%m%dT%H%M%SZ) || backup_die "date failed"
  DUMP_NAME="$stamp.dump"
  target="$BACKUP_DIR/$DUMP_NAME"
  chmod 600 -- "$DUMP_TMP"
  if [[ -e $target ]]; then backup_die "refusing to overwrite $DUMP_NAME"; fi
  sync -- "$DUMP_TMP" || backup_die "could not flush the dump to disk"
  mv -- "$DUMP_TMP" "$target" || backup_die "could not move the dump into place"
  printf '%s\n' "$SERVER_MAJOR" >"$BACKUP_DIR/.pg-major"
  chmod 600 -- "$BACKUP_DIR/.pg-major"
  DUMP_SIZE=$(stat -c %s -- "$target")
}

# Lists strictly named dumps in BACKUP_DIR, oldest first, into DUMP_NAMES.
list_dump_names() {
  local LC_ALL=C f name re='^[0-9]{8}T[0-9]{6}Z\.dump$'
  DUMP_NAMES=()
  for f in "$BACKUP_DIR"/*; do
    name=${f##*/}
    if [[ -f $f && $name =~ $re ]]; then DUMP_NAMES+=("$name"); fi
  done
}

# Keeps every file of the newest UTC day and the newest file of each older day, for
# BACKUP_KEEP_DAYS days in all. The file just written ($1) is always kept.
prune_dumps() {
  local protect=$1 i name day prev="" newest="" keep ndays=0
  list_dump_names
  for ((i = ${#DUMP_NAMES[@]} - 1; i >= 0; i--)); do
    name=${DUMP_NAMES[i]}
    day=${name:0:8}
    if [[ $day != "$prev" ]]; then
      prev=$day
      ndays=$((ndays + 1))
      if [[ -z $newest ]]; then newest=$day; fi
      keep=1
      if ((ndays > BACKUP_KEEP_DAYS)); then keep=0; fi
    elif [[ $day == "$newest" ]]; then
      keep=1
    else
      keep=0
    fi
    if [[ $name == "$protect" ]]; then keep=1; fi
    if ((keep == 0)); then
      rm -f -- "$BACKUP_DIR/$name"
      backup_log "pruned $name"
    fi
  done
}

cmd_run() {
  unset_pg_env
  load_credentials
  take_lock
  # Before the disk check: a dead run's partial dump may be what fills the disk.
  cleanup_leftovers
  check_free_space "$BACKUP_DIR"
  probe_server
  ensure_image "$SERVER_IMAGE"
  dump_schemas
  validate_dump
  finalize_dump
  prune_dumps "$DUMP_NAME"
  backup_log "wrote $DUMP_NAME ($DUMP_SIZE bytes; schemas: ${EXPECTED[*]})"
}

# ---- verify --------------------------------------------------------------------------

cmd_verify() { # [file]
  local arg=${1:-} file="" m out err rout rerr cout cerr sqlf rc=0 deadline
  unset_pg_env
  [[ -d $BACKUP_DIR ]] || backup_die "backup directory $BACKUP_DIR does not exist"
  take_lock
  cleanup_leftovers
  check_free_space "$BACKUP_DIR"
  if [[ -z $arg ]]; then
    list_dump_names
    if ((${#DUMP_NAMES[@]} == 0)); then backup_die "no dump in $BACKUP_DIR"; fi
    file="$BACKUP_DIR/${DUMP_NAMES[${#DUMP_NAMES[@]} - 1]}"
  else
    case $arg in
      */*) file=$arg ;;
      *) file="$BACKUP_DIR/$arg" ;;
    esac
  fi
  [[ -f $file ]] || backup_die "no such dump: $file"

  SERVER_MAJOR=$BACKUP_PROBE_MAJOR
  if [[ -f $BACKUP_DIR/.pg-major ]]; then
    m=""
    read -r m <"$BACKUP_DIR/.pg-major" || true
    if [[ $m =~ ^[0-9]+$ ]] && ((10#$m >= 1)); then SERVER_MAJOR=$((10#$m)); fi
  fi
  SERVER_IMAGE="postgres:$SERVER_MAJOR-alpine"
  ensure_image "$SERVER_IMAGE"

  new_tmp verify-out
  out=$TMP_FILE
  new_tmp verify-err
  err=$TMP_FILE
  new_container verify
  run_bg /dev/null "$out" "$err" docker run -d --name "$CONTAINER" \
    --label webapp-gold-db-backup=1 --init --cpus 1 --memory 1g --shm-size 256m \
    --network none -e POSTGRES_HOST_AUTH_METHOD=trust "$SERVER_IMAGE" || rc=$?
  if ((rc != 0)); then
    remove_container
    show_err "$err"
    backup_die "could not start the verify container (exit $rc)"
  fi
  deadline=$((SECONDS + 60))
  until run_bg /dev/null /dev/null /dev/null docker exec "$CONTAINER" \
    pg_isready -h 127.0.0.1 -U postgres -q; do
    if ((SECONDS >= deadline)); then
      remove_container
      backup_die "the verify container did not accept connections within 60s"
    fi
    pause_brief
  done

  new_tmp restore-out
  rout=$TMP_FILE
  new_tmp restore-err
  rerr=$TMP_FILE
  rc=0
  run_bg "$file" "$rout" "$rerr" docker exec -i "$CONTAINER" pg_restore -U postgres -d postgres \
    --no-owner --no-privileges --exit-on-error || rc=$?
  if ((rc != 0)); then
    remove_container
    show_err "$rerr"
    backup_die "pg_restore into the verify container failed (exit $rc)"
  fi

  new_tmp counts-sql
  sqlf=$TMP_FILE
  cat >"$sqlf" <<'SQL'
SELECT format('SELECT %L, count(*) FROM %I.%I', schemaname || '.' || tablename, schemaname, tablename)
FROM pg_tables
WHERE schemaname NOT IN ('pg_catalog', 'information_schema')
ORDER BY schemaname, tablename
\gexec
SQL
  new_tmp counts-out
  cout=$TMP_FILE
  new_tmp counts-err
  cerr=$TMP_FILE
  rc=0
  run_bg "$sqlf" "$cout" "$cerr" docker exec -i "$CONTAINER" \
    psql -XAtq -v ON_ERROR_STOP=1 -U postgres -d postgres || rc=$?
  remove_container
  if ((rc != 0)); then
    show_err "$cerr"
    backup_die "row count query failed (exit $rc)"
  fi
  if [[ ! -s $cout ]]; then backup_die "the restored dump has no tables"; fi
  backup_log "restored ${file##*/} into a throwaway $SERVER_IMAGE container; row counts:"
  awk -F'|' 'NF >= 2 { printf "%-60s %s\n", $1, $2 }' "$cout"
}

# ---- status --------------------------------------------------------------------------

# name -> EPOCH, from the YYYYMMDDTHHMMSSZ.dump name (UTC).
name_epoch() {
  local n=$1 ts
  ts="${n:0:4}-${n:4:2}-${n:6:2} ${n:9:2}:${n:11:2}:${n:13:2}"
  EPOCH=$(date -u -d "$ts" +%s) || return 1
}

cmd_status() {
  local name size now age
  if [[ ! -d $BACKUP_DIR ]]; then
    backup_log "no backup directory at $BACKUP_DIR"
    exit 1
  fi
  list_dump_names
  free_kb "$BACKUP_DIR"
  printf 'directory: %s\n' "$BACKUP_DIR"
  printf 'dumps: %d\n' "${#DUMP_NAMES[@]}"
  for name in "${DUMP_NAMES[@]}"; do
    size=$(stat -c %s -- "$BACKUP_DIR/$name")
    printf '  %s  %s bytes\n' "$name" "$size"
  done
  printf 'free disk: %s KB\n' "$FREE_KB"
  if ((${#DUMP_NAMES[@]} == 0)); then
    backup_log "ERROR: no dump in $BACKUP_DIR"
    exit 1
  fi
  name=${DUMP_NAMES[${#DUMP_NAMES[@]} - 1]}
  if ! name_epoch "$name"; then
    backup_log "ERROR: cannot read the timestamp of $name"
    exit 1
  fi
  now=$(date -u +%s)
  age=$((now - EPOCH))
  printf 'newest: %s, %d hours old\n' "$name" "$((age / 3600))"
  if ((age > 36 * 3600)); then
    backup_log "ERROR: newest dump is older than 36 hours"
    exit 1
  fi
}

# ---- entry point ---------------------------------------------------------------------

main() {
  local cmd=${1:-} argc=$#
  case $cmd in
    run | status)
      if ((argc != 1)); then usage; exit 2; fi
      ;;
    verify)
      if ((argc > 2)); then usage; exit 2; fi
      ;;
    *)
      usage
      exit 2
      ;;
  esac
  umask 077
  trap on_exit EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  validate_config
  case $cmd in
    run) cmd_run ;;
    verify) cmd_verify "${2:-}" ;;
    status) cmd_status ;;
  esac
}

[[ -n ${BACKUP_DB_SOURCE_ONLY:-} ]] || { main "$@"; exit; }
