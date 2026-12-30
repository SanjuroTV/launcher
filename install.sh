#!/bin/bash
# Sets up Sanjuro on a Linux computer or a Mac:
#
#   /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/SanjuroTV/launcher/master/install.sh)"
#
# It asks where the videos are, shows what it's about to do, and changes nothing before Y is pressed. Then it installs Docker if it's
# missing (on Linux), makes a folder with compose.yaml and .env, and starts Sanjuro. Run again, it changes those settings.
#
#   SANJURO_DIR    the folder for the two files, instead of ~/sanjuro
#   SANJURO_FROM   where compose.yaml comes from, to try a change to it
#   SANJURO_ROOT   where /mnt, /media, /Volumes and so on are looked for, for the tests
#
# It has to run on macOS's bash, which is 3.2: no associative arrays, no ${x,,}, and an empty array counts as unset.

set -u

FROM=${SANJURO_FROM:-https://raw.githubusercontent.com/SanjuroTV/launcher/master}
PROJECT=${COMPOSE_PROJECT_NAME:-sanjuro} # compose.yaml's name
OURS='image: ghcr.io/sanjurotv/sanjuro:'
ROOT=${SANJURO_ROOT:-}
WAIT=${SANJURO_WAIT:-300} # seconds for Sanjuro to be installed and answer
LOOK=5                    # seconds to look for videos

MEDIA="" ZONE="" PORT="" COUNT="" DIR="" TEMP="" SYSTEM="" DOCKER="" SUDO="" AGAIN="" NOTE="" WHY_PORT=""

# --- Talking -----------------------------------------------------------------------------------------------------------------------

BOLD="" GREEN="" RED="" PLAIN=""
if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then
  BOLD=$'\033[1m' GREEN=$'\033[32m' RED=$'\033[31m' PLAIN=$'\033[0m'
fi

say() { printf '%s\n' "$*"; }
title() { printf '\n%s%s%s\n' "$BOLD" "$*" "$PLAIN"; }
good() { printf '%s✓%s %s\n' "$GREEN" "$PLAIN" "$*"; }
fail() {
  printf '\n%s%s%s\n' "$RED" "$1" "$PLAIN" >&2
  shift
  [ $# -eq 0 ] || printf '%s\n' "$@" >&2
  exit 1
}
leave() {
  printf '\n%s\n' "${1:-Nothing was changed.}"
  exit 0
}

# One key, in upper case, into KEY.
key() {
  IFS= read -rsn1 KEY || leave
  KEY=$(printf '%s' "$KEY" | tr '[:lower:]' '[:upper:]')
}
# A line, into LINE, with the keys and Tab of a shell.
ask() {
  IFS= read -r -e -p "$1" LINE || leave
}

# --- Folders with videos -----------------------------------------------------------------------------------------------------------

# The files Sanjuro takes for videos, for `find`. Hidden ones aren't looked at, and links aren't followed, as when it scans.
videos_in() {
  find "$1/" -name '.?*' -prune -o -type f \( -iname '*.mp4' -o -iname '*.m4v' -o -iname '*.mov' -o -iname '*.webm' -o -iname '*.mkv' \
    -o -iname '*.avi' -o -iname '*.wmv' -o -iname '*.flv' -o -iname '*.mpg' -o -iname '*.mpeg' -o -iname '*.ts' -o -iname '*.m2ts' \
    -o -iname '*.ogv' -o -iname '*.3gp' \) -print 2>/dev/null
}

# "838 videos", from how many there are and whether that's all of them.
in_words() {
  local n=$1 text
  text=$(printf '%s' "$n" | awk '{ s = $0; while (length(s) > 3) { out = "," substr(s, length(s) - 2) out; s = substr(s, 1, length(s) - 3) } print s out }')
  if [ "$2" = all ]; then
    [ "$n" = 1 ] && printf '1 video' || printf '%s videos' "$text"
  elif [ "$n" = 0 ]; then
    printf 'not counted yet'
  else
    printf 'more than %s videos' "$text"
  fi
}

# Counts the videos in the folders given, all at the same time and for a few seconds at most: into FOUND (numbers) and FULLY
# ("all", or "part" where there wasn't time).
count_videos() {
  local i=0 folder pid busy tries=$((LOOK * 5))
  local pids
  pids=() FOUND=() FULLY=()
  for folder in "$@"; do
    videos_in "$folder" >"$TEMP/found.$i" &
    pids[i]=$!
    i=$((i + 1))
  done
  while [ "$tries" -gt 0 ]; do
    busy=""
    for pid in "${pids[@]}"; do kill -0 "$pid" 2>/dev/null && busy=yes; done
    [ -n "$busy" ] || break
    sleep 0.2
    tries=$((tries - 1))
  done
  i=0
  for pid in "${pids[@]}"; do
    FULLY[i]=all
    kill "$pid" 2>/dev/null && FULLY[i]=part
    wait "$pid" 2>/dev/null
    FOUND[i]=$(wc -l <"$TEMP/found.$i" | tr -d ' ')
    rm -f "$TEMP/found.$i"
    i=$((i + 1))
  done
}

# Where videos usually are, into PLACES: the user's own folder for them, and drives.
usual_places() {
  local place me
  me=$(id -un)
  PLACES=()
  for place in "$HOME/Videos" "$HOME/Movies" "$ROOT"/Volumes/* "$ROOT"/mnt/* "$ROOT"/media/* "$ROOT/media/$me"/* "$ROOT/run/media/$me"/* "$ROOT"/srv/*; do
    case ${place##*/} in
      # Backups, and /media/<user>, which holds that user's drives: they're looked at one by one.
      TimeMachine* | "Time Machine"* | com.apple.* | "$me") continue ;;
    esac
    [ -d "$place" ] && [ ! -L "$place" ] && [ -r "$place" ] && PLACES[${#PLACES[@]}]=$place
  done
}

# What was typed, as a folder's whole path in CHOSEN: `~` and quotes are fine, and so is a folder dragged here, with its `\ `.
folder_from() {
  local typed=$1
  typed=$(printf '%s' "$typed" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')
  case $typed in
    \'*\' | \"*\") typed=${typed:1:${#typed}-2} ;;
  esac
  # shellcheck disable=SC2088 # as it was typed
  case $typed in
    "~") typed=$HOME ;;
    "~/"*) typed=$HOME/${typed:2} ;;
  esac
  [ -d "$typed" ] || typed=$(printf '%s' "$typed" | sed 's/\\\(.\)/\1/g')
  [ -n "$typed" ] && [ -d "$typed" ] || return 1
  CHOSEN=$(cd "$typed" 2>/dev/null && pwd)
  [ -n "$CHOSEN" ] || CHOSEN=$typed # it's there, but this user can't open it: Sanjuro's check says so
}

# Into MEDIA and COUNT.
choose_videos() {
  local i n places counts
  title "Where are your videos?"
  usual_places
  places=() counts=()
  if [ ${#PLACES[@]} -gt 0 ]; then
    say "Looking for them…"
    count_videos "${PLACES[@]}"
    i=0
    while [ $i -lt ${#PLACES[@]} ] && [ ${#places[@]} -lt 8 ]; do
      if [ "${FOUND[i]}" -gt 0 ]; then
        places[${#places[@]}]=${PLACES[i]}
        counts[${#counts[@]}]=$(in_words "${FOUND[i]}" "${FULLY[i]}")
      fi
      i=$((i + 1))
    done
  fi
  n=${#places[@]}
  i=0
  while [ $i -lt "$n" ]; do
    printf '  %d) %s  (%s)\n' $((i + 1)) "${places[i]}" "${counts[i]}"
    i=$((i + 1))
  done
  if [ "$n" -gt 0 ]; then
    say "Type a number, or another folder’s path."
  else
    say "Type the folder’s path, or drag the folder here."
  fi
  while :; do
    ask "> "
    [ -n "$LINE" ] || continue
    case $LINE in
      [1-9]) if [ "$LINE" -le "$n" ]; then
        MEDIA=${places[LINE - 1]} COUNT=${counts[LINE - 1]}
        return
      fi ;;
    esac
    if ! folder_from "$LINE"; then
      say "There’s no folder at that path. Try again."
      continue
    fi
    count_videos "$CHOSEN"
    if [ "${FOUND[0]}" = 0 ] && [ "${FULLY[0]}" = all ] && [ -r "$CHOSEN" ]; then
      say "There are no videos in that folder yet. Press Y to use it anyway, or any other key to choose another."
      key
      [ "$KEY" = Y ] || continue
    fi
    MEDIA=$CHOSEN COUNT=$(in_words "${FOUND[0]}" "${FULLY[0]}")
    [ -r "$CHOSEN" ] || COUNT="not counted yet"
    return
  done
}

# --- The time zone and the port ----------------------------------------------------------------------------------------------------

ZONES=/usr/share/zoneinfo

detect_zone() {
  local link
  link=$(readlink /etc/localtime 2>/dev/null)
  case $link in
    */zoneinfo/*) ZONE=${link##*/zoneinfo/} ;;
    *) [ -r /etc/timezone ] && ZONE=$(head -n 1 /etc/timezone) ;;
  esac
  ZONE=${ZONE#posix/}
  is_zone "$ZONE" || ZONE=UTC NOTE="This computer doesn’t say which time zone it’s in."
  case $ZONE in Etc/UTC | Etc/UCT | UCT | Zulu | Universal) ZONE=UTC ;; esac
}

is_zone() { [[ $1 =~ ^[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+)*$ ]]; }

zone_names() {
  echo UTC
  cat "$ZONES/zone1970.tab" "$ZONES/zone.tab" 2>/dev/null | awk -F '\t' '!/^#/ && NF > 2 { print $3 }' | sort -u
}

choose_zone() {
  local names found n
  names=$(zone_names)
  title "Which time zone are you in?"
  say "Type part of its name, such as a large city. Leave it empty for $ZONE."
  while :; do
    ask "> "
    [ -n "$LINE" ] || return
    if [ "$names" = UTC ]; then # this computer has no list of them
      is_zone "$LINE" && ZONE=$LINE && NOTE="" && return
      say "It has to look like Europe/Paris. Try again."
      continue
    fi
    LINE=${LINE// /_}
    found=$(printf '%s\n' "$names" | grep -ixF -- "$LINE" || printf '%s\n' "$names" | grep -iF -- "$LINE")
    if [ -z "$found" ]; then
      say "There’s no time zone with that in its name. Try the largest city nearby."
      continue
    fi
    n=$(printf '%s\n' "$found" | wc -l | tr -d ' ')
    if [ "$n" -gt 9 ]; then
      say "$n time zones have that in their names. Type a bit more."
      continue
    fi
    if [ "$n" -gt 1 ]; then
      printf '%s\n' "$found" | awk '{ printf "  %d) %s\n", NR, $0 }'
      say "Press a number, or any other key to type again."
      key
      case $KEY in [1-9]) [ "$KEY" -le "$n" ] || continue ;; *) continue ;; esac
      found=$(printf '%s\n' "$found" | sed -n "${KEY}p")
    fi
    ZONE=$found NOTE=""
    return
  done
}

taken() { (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }

detect_port() {
  PORT=8080
  while taken "$PORT" && [ "$PORT" -lt 8099 ]; do PORT=$((PORT + 1)); done
  [ "$PORT" = 8080 ] || WHY_PORT=" (something else uses 8080)"
}

choose_port() {
  title "Which port should Sanjuro be on?"
  say "A number from 1024 to 65535. Leave it empty for $PORT."
  while :; do
    ask "> "
    [ -n "$LINE" ] && [ "$LINE" != "$PORT" ] || return
    if ! [[ $LINE =~ ^[1-9][0-9]{3,4}$ ]] || [ "$LINE" -lt 1024 ] || [ "$LINE" -gt 65535 ]; then
      say "That isn’t a number from 1024 to 65535."
    elif taken "$LINE"; then
      say "Something else on this computer uses $LINE. Try another."
    else
      PORT=$LINE WHY_PORT=""
      return
    fi
  done
}

# --- .env --------------------------------------------------------------------------------------------------------------------------

# A value as compose reads it back unchanged, whatever is in it.
quoted() {
  case $1 in
    *\'*) printf '"%s"' "$(printf '%s' "$1" | sed -e 's/[\\"$]/\\&/g')" ;;
    *) printf "'%s'" "$1" ;;
  esac
}

from_env() {
  local value
  value=$(sed -n "s/^$1=//p" "$DIR/.env" 2>/dev/null | tail -n 1)
  case $value in
    \'*\') value=${value:1:${#value}-2} ;;
    \"*\") value=$(printf '%s' "${value:1:${#value}-2}" | sed 's/\\\(.\)/\1/g') ;;
    *) value=$(printf '%s' "$value" | sed -e 's/[[:space:]]#.*$//' -e 's/[[:space:]]*$//') ;;
  esac
  printf '%s' "$value"
}

# The three settings, in place of the ones that are there. Everything else in the file stays.
save_env() {
  { [ ! -f "$DIR/.env" ] || grep -vE '^(SANJURO_MEDIA|SANJURO_PORT|TZ)=' "$DIR/.env"; } >"$TEMP/env"
  {
    printf 'SANJURO_MEDIA=%s\n' "$(quoted "$MEDIA")"
    printf 'SANJURO_PORT=%s\n' "$PORT"
    printf 'TZ=%s\n' "$ZONE"
  } >>"$TEMP/env"
  cat "$TEMP/env" >"$DIR/.env" || fail "$DIR/.env couldn’t be saved."
}

# --- Docker ------------------------------------------------------------------------------------------------------------------------

# Into DOCKER: "ready", "stopped", "missing" or "old" (without compose). SUDO is "yes" when it's only for administrators.
look_at_docker() {
  local answer
  if ! command -v docker >/dev/null 2>&1; then
    DOCKER=missing
    [ "$SYSTEM" = Darwin ] && [ -d /Applications/Docker.app ] && DOCKER=stopped
    return
  fi
  if ! docker compose version >/dev/null 2>&1; then
    DOCKER=old
  elif answer=$(docker ps -q 2>&1); then
    DOCKER=ready
  else
    case $answer in
      *"permission denied"*) DOCKER=ready SUDO=yes ;;
      *) DOCKER=stopped ;;
    esac
  fi
}

as_admin() {
  if [ "$(id -u)" = 0 ]; then
    "$@"
  elif command -v sudo >/dev/null 2>&1; then
    sudo "$@"
  else
    fail "This needs an administrator, and there’s no sudo on this computer." "Run it again as root."
  fi
}

# `with_env NAME=value … docker …`, as an administrator when Docker needs that.
with_env() {
  if [ -n "$SUDO" ]; then as_admin env "$@"; else env "$@"; fi
}

# Compose with the folder's own settings: what this shell has under the same names would come before them.
compose() {
  with_env -u TZ -u SANJURO_MEDIA -u SANJURO_PORT docker compose --project-directory "$DIR" -f "$DIR/compose.yaml" -p "$PROJECT" "$@"
}

wait_for_docker() {
  local tries=$1
  while [ "$tries" -gt 0 ]; do
    look_at_docker
    [ "$DOCKER" = ready ] && return
    sleep 2
    tries=$((tries - 1))
  done
  return 1
}

get_docker() {
  if [ "$SYSTEM" = Darwin ]; then
    while [ "$DOCKER" = missing ]; do
      title "Docker isn’t on this Mac yet"
      say "Install Docker Desktop from https://docs.docker.com/desktop/setup/install/mac-install/ and open it."
      say "Press any key once it’s running, or N to exit."
      key
      [ "$KEY" != N ] || leave
      look_at_docker
    done
  elif [ "$DOCKER" = missing ]; then
    title "Installing Docker…"
    say "This is Docker’s own installer, from https://get.docker.com. It may ask for your password."
    curl -fsSL https://get.docker.com -o "$TEMP/docker.sh" || fail "Docker’s installer couldn’t be downloaded." "Is this computer connected to the internet?"
    as_admin sh "$TEMP/docker.sh" || fail "Docker couldn’t be installed." "What went wrong is above. https://docs.docker.com/engine/install/ says how to install it yourself. Then run this again."
    look_at_docker
  fi
  if [ "$DOCKER" = stopped ]; then
    say "Starting Docker…"
    if [ "$SYSTEM" = Darwin ]; then
      open -a Docker 2>/dev/null
    else # with systemd, or without
      as_admin systemctl enable --now docker >/dev/null 2>&1 || as_admin service docker start >/dev/null 2>&1
    fi
    wait_for_docker 60 || fail "Docker is installed, but it isn’t running." "Start it, then run this again."
  fi
  [ "$DOCKER" = ready ] || too_old
  good "Docker is ready"
}

too_old() {
  fail "This computer’s Docker doesn’t have Compose, which Sanjuro needs." \
    "https://docs.docker.com/compose/install/linux/ says how to add it. Then run this again."
}

# A Sanjuro that was set up from another folder has the same name and data: starting this one would take its place.
look_for_another() {
  local other
  other=$(with_env docker ps -a --filter "label=com.docker.compose.project=$PROJECT" --format '{{.Label "com.docker.compose.project.working_dir"}}' | head -n 1)
  [ -n "$other" ] && [ "$other" != "$DIR" ] || return 0
  fail "This computer already has a Sanjuro, set up from $other." "Nothing was changed. If it was set up with this command, change it with SANJURO_DIR=$(printf '%q' "$other") in front of the command."
}

# --- What it does ------------------------------------------------------------------------------------------------------------------

summary() {
  if [ -n "$AGAIN" ]; then title "Sanjuro is already set up here:"; else title "Ready to set up Sanjuro:"; fi
  printf '\n  Videos      %s (%s)\n' "$MEDIA" "$COUNT"
  printf '  Time zone   %s\n' "$ZONE"
  printf '  Port        %s%s\n' "$PORT" "$WHY_PORT"
  printf '  Folder      %s\n' "$DIR"
  [ "$DOCKER" != missing ] || printf '  Installs    %s\n' "Sanjuro and Docker, which isn’t on this computer yet"
  [ -z "$NOTE" ] || printf '\n%s\n' "$NOTE"
  if [ -n "$AGAIN" ]; then
    printf '\nPress %sY%s to save and restart it, or %sN%s to exit.\n' "$BOLD" "$PLAIN" "$BOLD" "$PLAIN"
  else
    printf '\nPress %sY%s to start, or %sN%s to exit.\n' "$BOLD" "$PLAIN" "$BOLD" "$PLAIN"
  fi
  printf 'To change something first: %sV%s for videos, %sT%s for time zone, %sP%s for port.\n' "$BOLD" "$PLAIN" "$BOLD" "$PLAIN" "$BOLD" "$PLAIN"
}

settle() {
  summary
  while :; do
    key
    case $KEY in
      Y) return ;;
      N) leave ;;
      V) choose_videos ;;
      T) choose_zone ;;
      P) choose_port ;;
      *) continue ;;
    esac
    summary
  done
}

# Run in the container, as the user Sanjuro runs as: "closed" when it can't open the folder, else how many files and folders in it
# it can't read, as far as it gets in 10 seconds.
READS='
import os, sys, time
top, until, bad = "/app/media", time.monotonic() + 10, 0
try:
    os.listdir(top)
except OSError:
    sys.exit(print("closed"))
def count(error):
    global bad
    bad += 1
for folder, _, files in os.walk(top, onerror=count):
    bad += sum(not os.access(os.path.join(folder, name), os.R_OK) for name in files if not name.startswith("."))
    if time.monotonic() > until:
        break
print(bad)
'

# Whether Sanjuro can read MEDIA, before anything is saved. If it can't, it's this person who says what to do.
check_reading() {
  local answer command
  while :; do
    if ! answer=$(with_env -u TZ SANJURO_MEDIA="$MEDIA" SANJURO_PORT="$PORT" docker compose --project-directory "$DIR" -f "$DIR/compose.yaml" \
      -p "$PROJECT" run --rm --no-deps -T --entrypoint python sanjuro -I -c "$READS" 2>"$TEMP/error" </dev/null); then
      cat "$TEMP/error" >&2
      fail "Docker couldn’t give Sanjuro that folder." "What went wrong is above. If this is a Mac, Docker’s settings say which folders it may share."
    fi
    answer=$(printf '%s\n' "$answer" | tail -n 1 | tr -d '\r')
    if [ "$answer" = 0 ]; then
      good "Sanjuro can read your videos"
      return
    fi
    if [ "$answer" = closed ]; then
      title "Sanjuro isn’t allowed to open $MEDIA"
    else
      title "Sanjuro isn’t allowed to read everything in $MEDIA"
      say "It can’t read $answer of the files and folders in it."
    fi
    say "It runs as a user of its own, for safety, and this folder is only for some of this computer’s users."
    command="chmod -R o+rX $(printf '%q' "$MEDIA")"
    printf '\nPress %sR%s to let everyone who uses this computer read it, but not change it. This runs:\n  %s\n' "$BOLD" "$PLAIN" "$command"
    printf 'Press %sV%s to choose another folder' "$BOLD" "$PLAIN"
    [ "$answer" = closed ] || printf ', %sC%s to continue without those' "$BOLD" "$PLAIN"
    printf ', or %sN%s to exit.\n' "$BOLD" "$PLAIN"
    while :; do
      key
      case $KEY in
        R)
          chmod -R o+rX "$MEDIA" 2>/dev/null || as_admin chmod -R o+rX "$MEDIA" || say "That didn’t work for all of it."
          break
          ;;
        V)
          choose_videos
          break
          ;;
        C) [ "$answer" = closed ] || return 0 ;;
        N) leave "Sanjuro wasn’t started." ;;
      esac
    done
  done
}

wait_for_sanjuro() {
  local until=$((SECONDS + WAIT)) status
  while [ $SECONDS -lt $until ]; do
    status=$(curl -s -o /dev/null -D "$TEMP/head" -w '%{http_code}' --max-time 5 "http://127.0.0.1:$PORT/up" 2>/dev/null)
    [ "$status" = 200 ] && return
    grep -qi '^x-sanjuro-launcher: *stuck' "$TEMP/head" 2>/dev/null && return 1
    sleep 1
  done
  return 1
}

# This computer's address on its network, if it has one.
own_address() {
  if [ "$SYSTEM" = Darwin ]; then
    ipconfig getifaddr "$(route -n get default 2>/dev/null | awk '/interface:/ { print $2 }')" 2>/dev/null
  else
    ip -4 route get 192.0.2.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -n 1
  fi
}

finish() {
  local address
  address=$(own_address)
  title "Sanjuro is ready: http://localhost:$PORT"
  [ -z "$address" ] || say "From your other devices: http://$address:$PORT"
  case $(curl -s -o /dev/null -w '%{redirect_url}' --max-time 5 "http://127.0.0.1:$PORT/" 2>/dev/null) in
    */welcome*) say "Open it now to create the admin account: until you do, anyone on your network could." ;;
  esac
  printf '\nTo change the folder with your videos, the time zone or the port, run the same command again.\n'
}

main() {
  SYSTEM=$(uname -s)
  case $SYSTEM in Linux | Darwin) ;; *) fail "This works on Linux and on a Mac." ;; esac
  case $(uname -m) in x86_64 | amd64 | aarch64 | arm64) ;; *) fail "Sanjuro needs a 64-bit Intel, AMD or ARM computer." ;; esac
  command -v curl >/dev/null 2>&1 || fail "This needs curl. Install it, then run this again."
  # Someone who pipes the script into bash still has a keyboard.
  if [ ! -t 0 ]; then
    (: </dev/tty) 2>/dev/null || fail "This asks a few questions, so it has to run in a terminal."
    exec </dev/tty
  fi
  TEMP=$(mktemp -d) || fail "A temporary folder couldn’t be made."
  trap 'rm -rf "$TEMP"' EXIT
  # Ctrl-C has no trap: bash 3.2 would only get to it once a line had been typed. This one runs then too.

  DIR=${SANJURO_DIR:-$HOME/sanjuro}
  case $DIR in /*) ;; *) DIR=$PWD/$DIR ;; esac
  [ ! -d "$DIR" ] || DIR=$(cd "$DIR" && pwd -P)
  if [ -f "$DIR/compose.yaml" ] && ! grep -qF "$OURS" "$DIR/compose.yaml"; then
    fail "There’s something else in $DIR, or a Sanjuro that was set up another way." "Nothing was changed. To use another folder, put SANJURO_DIR=/another/folder in front of the command."
  fi
  title "This sets up Sanjuro, your own video library, on this computer."
  look_at_docker
  [ "$DOCKER" != old ] || too_old
  # Where Docker needs an administrator, that's looked at after Y, so no password is asked for before.
  [ "$DOCKER" != ready ] || [ -n "$SUDO" ] || look_for_another

  if [ -f "$DIR/compose.yaml" ] && [ -f "$DIR/.env" ]; then
    MEDIA=$(from_env SANJURO_MEDIA) ZONE=$(from_env TZ) PORT=$(from_env SANJURO_PORT)
    MEDIA=${MEDIA:-./media}
    case $MEDIA in /*) ;; *) MEDIA=$DIR/${MEDIA#./} ;; esac
    PORT=${PORT:-8080} ZONE=${ZONE:-UTC} AGAIN=yes
  else
    detect_zone
    detect_port
  fi
  if [ -n "$AGAIN" ] && [ -d "$MEDIA" ]; then
    count_videos "$MEDIA"
    COUNT=$(in_words "${FOUND[0]}" "${FULLY[0]}")
  else
    [ -z "$AGAIN" ] || say "The folder with your videos, $MEDIA, isn’t there any more."
    choose_videos
  fi
  settle

  say ""
  get_docker
  look_for_another
  mkdir -p "$DIR" || fail "The folder $DIR couldn’t be made."
  DIR=$(cd "$DIR" && pwd -P)
  if [ ! -f "$DIR/compose.yaml" ]; then
    if ! curl -fsSL "$FROM/compose.yaml" -o "$TEMP/compose.yaml" || ! grep -qF "$OURS" "$TEMP/compose.yaml"; then
      fail "Sanjuro couldn’t be downloaded." "Is this computer connected to the internet?"
    fi
    cat "$TEMP/compose.yaml" >"$DIR/compose.yaml" || fail "$DIR/compose.yaml couldn’t be saved."
    say "Downloading the Docker image…"
    with_env -u TZ SANJURO_MEDIA="$MEDIA" docker compose --project-directory "$DIR" -f "$DIR/compose.yaml" -p "$PROJECT" pull ||
      fail "The Docker image couldn’t be downloaded." "Is this computer connected to the internet? Then run this again."
  fi
  check_reading
  save_env
  compose up -d || fail "Sanjuro couldn’t be started." "What went wrong is above."
  say "Starting Sanjuro… The first time, this takes a minute or so."
  if ! wait_for_sanjuro; then
    fail "Sanjuro isn’t ready yet." "Open http://localhost:$PORT, which says how it’s going."
  fi
  finish
}

# At the end, so that nothing runs when only a part of this was downloaded.
main "$@"
exit
