#!/usr/bin/env bash
# Runs the Awin bot on the server as two separate instances: test and live.
# Each has its own Discord token, server, database and container. See docs/SERVER.md.
set -euo pipefail

BASE="${BASE:-/opt/awin-affiliate-bot}"
REPO="$BASE/repo"
# Optional settings of this server: OTHER_ENV_FILES, WAIT_FOR_REPO, AWIN_EXCLUDED_PARTNERS and
# AWIN_ENGLISH_PARTNERS. They stay out of the repository. See docs/SERVER.md.
if [[ -f "$BASE/local.conf" ]]; then
  # shellcheck source=/dev/null
  . "$BASE/local.conf"
fi
# Env files of other bots. Two running bots must never share a Discord token.
OTHER_ENV_FILES="${OTHER_ENV_FILES:-}"
# A public GitHub repository, such as owner/name, whose running workflows delay a build here.
WAIT_FOR_REPO="${WAIT_FOR_REPO:-}"
export AWIN_EXCLUDED_PARTNERS="${AWIN_EXCLUDED_PARTNERS:-}" AWIN_ENGLISH_PARTNERS="${AWIN_ENGLISH_PARTNERS:-}"
BOT_ACCOUNT="${BOT_ACCOUNT:-awin-bot}"
MIN_FREE_MB=700
INSTALLED="${INSTALLED:-/usr/local/bin/awin-bot}"

say() { printf '\n%s\n' "$*"; }
die() { printf '\nSTOPP: %s\n' "$*" >&2; exit 1; }
usage() {
  echo "Benutzung: awin-bot test|live setup | update | start | stop | logs | status"
  echo "           awin-bot test update <branch>"
  exit 1
}

# Prints one value from an env file. Never let a token from here reach the terminal.
env_value() {
  [[ -f "$1" ]] || return 0
  sed -n "s/^[[:space:]]*$2[[:space:]]*=//p" "$1" | tail -n 1 | tr -d "\"' \r"
}

# The bot runs with an account of its own that cannot log in. The system picks a free ID.
ensure_account() {
  if ! id "$BOT_ACCOUNT" >/dev/null 2>&1; then
    useradd --system --user-group --no-create-home --home-dir /nonexistent \
      --shell "$(command -v nologin || echo /sbin/nologin)" "$BOT_ACCOUNT"
  fi
}

compose() {
  id "$BOT_ACCOUNT" >/dev/null 2>&1 || die "Das Konto $BOT_ACCOUNT fehlt. Starte: awin-bot $INSTANCE setup"
  BOT_USER="$(id -u "$BOT_ACCOUNT"):$(id -g "$BOT_ACCOUNT")" docker compose -p "awin-affiliate-$INSTANCE" \
    --project-directory "$DIR" -f "$DIR/compose.yaml" "$@"
}

require_setup() {
  [[ -f "$ENV_FILE" ]] || die "Noch nicht eingerichtet. Starte: awin-bot $INSTANCE setup"
}

check_token() {
  local file
  for file in "$BASE/$OTHER/.env" $OTHER_ENV_FILES; do
    if [[ "$1" == "$(env_value "$file" DISCORD_TOKEN)" ]]; then
      die "Dieser Discord-Token gehört schon zu einem anderen Bot ($file). Nichts wurde gestartet."
    fi
  done
}

# The first part of a Discord token is the encoded application ID.
application_id() {
  local part="${1%%.*}"
  while (( ${#part} % 4 )); do part+="="; done
  printf '%s' "$part" | tr '_-' '/+' | base64 -d 2>/dev/null | tr -cd '0-9'
}

ask_secret() {
  local value
  read -r -s -p "$1 (Eingabe bleibt unsichtbar): " value || die "Eingabe abgebrochen."
  echo >&2
  printf '%s' "${value//[[:space:]]/}"
}

write_config() {
  local guild_id discord_token awin_token
  ensure_account
  read -r -p "Server-ID des Discord-Servers: " guild_id || die "Eingabe abgebrochen."
  guild_id="${guild_id//[[:space:]]/}"
  [[ "$guild_id" =~ ^[0-9]{17,20}$ ]] || die "Das ist keine Server-ID (17 bis 20 Ziffern). Nichts wurde gespeichert."
  if [[ "$guild_id" == "$(env_value "$BASE/$OTHER/.env" DISCORD_GUILD_ID)" ]]; then
    die "Test und Live brauchen verschiedene Discord-Server. Nichts wurde gespeichert."
  fi
  discord_token="$(ask_secret "Discord-Token")"
  [[ "$discord_token" =~ ^[A-Za-z0-9._-]{50,}$ && "$(application_id "$discord_token")" =~ ^[0-9]{17,20}$ ]] \
    || die "Das sieht nicht nach einem Discord-Bot-Token aus. Nichts wurde gespeichert."
  check_token "$discord_token"
  awin_token="$(ask_secret "Awin-Token")"
  [[ "$awin_token" =~ ^[A-Za-z0-9._~+/=-]{20,}$ ]] \
    || die "Das sieht nicht nach einem Awin-Token aus. Nichts wurde gespeichert."

  install -d -m 700 "$DIR"
  install -d -m 700 -o "$BOT_ACCOUNT" -g "$BOT_ACCOUNT" "$DIR/data" "$DIR/backups"
  # Written in one step: this file marks the setup as complete.
  (
    umask 077
    printf 'DISCORD_TOKEN=%s\nDISCORD_GUILD_ID=%s\nAWIN_ACCESS_TOKEN=%s\n' \
      "$discord_token" "$guild_id" "$awin_token" > "$ENV_FILE.new"
  )
  mv "$ENV_FILE.new" "$ENV_FILE"
}

# Asks GitHub whether a workflow of WAIT_FOR_REPO runs, because it may deploy to this server.
# Tests count too, which only means a short wait.
check_release() {
  local running answer page="https://github.com/$WAIT_FOR_REPO/actions"
  [[ -n "$WAIT_FOR_REPO" ]] || return 0
  running="$(curl -fsS --max-time 10 "https://api.github.com/repos/$WAIT_FOR_REPO/actions/runs?status=in_progress&per_page=1" 2>/dev/null \
    | sed -n 's/^.*"total_count": *\([0-9][0-9]*\).*$/\1/p' | head -n 1)" || running=""
  if [[ "$running" == 0 ]]; then return; fi
  if [[ -n "$running" ]]; then
    die "Bei $WAIT_FOR_REPO läuft gerade ein Release oder ein Test. Nichts wurde geändert. Bitte in ein paar Minuten nochmal starten. Stand: $page"
  fi
  say "GitHub hat nicht geantwortet. Bitte selbst nachsehen: $page"
  read -r -p "Dreht sich dort bei einem Eintrag ein gelber Kreis? [j/N] " answer || die "Eingabe abgebrochen."
  if [[ "$answer" == [jJyY]* ]]; then die "Dann bitte warten, bis er grün ist. Nichts wurde geändert."; fi
}

# Other services run on the same server, so only one at a time and with enough free memory.
before_build() {
  local free
  exec 9> "$BASE/build.lock"
  flock -n 9 || die "Es läuft schon ein Update des Awin-Bots. Bitte warten, bis es fertig ist."
  free="$(awk '/^MemAvailable:/ {print int($2 / 1024)}' /proc/meminfo)"
  (( free >= MIN_FREE_MB )) || die "Nur $free MB Arbeitsspeicher frei, für den Bau sollen es $MIN_FREE_MB sein. Nichts wurde geändert."
  check_release
}

deploy() {
  local branch="$1" commit started logs
  before_build
  check_token "$(env_value "$ENV_FILE" DISCORD_TOKEN)"
  say "Hole Stand: $branch"
  git -C "$REPO" fetch --quiet origin "$branch" || die "Branch $branch nicht gefunden oder kein GitHub-Zugang."
  commit="$(git -C "$REPO" rev-parse --short FETCH_HEAD)"
  say "Baue Version $commit (kann ein paar Minuten dauern)"
  # Built from the commit itself, so no local file can get into the image.
  git -C "$REPO" archive "$commit" | docker build --quiet -t "awin-affiliate-bot:$INSTANCE" - >/dev/null \
    || die "Der Bau ist fehlgeschlagen. Die bisherige Version läuft unverändert weiter."
  git -C "$REPO" show "$commit:compose.yaml" > "$DIR/compose.yaml"
  if [[ "$branch" == main ]]; then
    # Takes effect with the next command. The new file replaces the old one in one step.
    git -C "$REPO" show "$commit:scripts/awin-bot.sh" > "$INSTALLED.new"
    chmod 755 "$INSTALLED.new"
    mv "$INSTALLED.new" "$INSTALLED"
  fi
  started="$(date +%s)"
  compose up -d --force-recreate bot
  printf '%s %s\n' "$branch" "$commit" > "$DIR/version"
  for _ in $(seq 1 30); do
    logs="$(compose logs --since "$started" bot 2>/dev/null || true)"
    if [[ "$logs" == *"Bot is ready."* ]]; then
      # Replaced images would fill the disk. Only those of this bot are removed.
      docker image prune -f --filter label=app=awin-affiliate-bot >/dev/null || true
      say "FERTIG: Der Bot ($INSTANCE) läuft mit Version $commit. Öffne in Discord /awin."
      return
    fi
    sleep 2
  done
  compose logs --tail=20 bot
  die "Der Bot meldet sich nicht als bereit. Ist er auf dem Discord-Server, und stimmen Token und Server-ID? Neu eingeben: awin-bot $INSTANCE setup"
}

cmd_setup() {
  local answer=n
  if [[ -f "$ENV_FILE" ]]; then
    read -r -p "Es sind schon Zugangsdaten eingetragen. Behalten? [J/n] " answer || die "Eingabe abgebrochen."
  fi
  if [[ "$answer" == [nN]* ]]; then write_config; fi
  # View Channel, Send Messages and Embed Links.
  say "Öffne diesen Link im Browser und füge den Bot zum Discord-Server hinzu:"
  echo "https://discord.com/oauth2/authorize?client_id=$(application_id "$(env_value "$ENV_FILE" DISCORD_TOKEN)")&guild_id=$(env_value "$ENV_FILE" DISCORD_GUILD_ID)&disable_guild_select=true&integration_type=0&scope=bot+applications.commands&permissions=19456"
  read -r -p "Ist der Bot auf dem Server? Dann Enter drücken. " answer || die "Eingabe abgebrochen."
  deploy main
}

cmd_update() {
  local branch="${1:-main}"
  if [[ "$INSTANCE" == live && "$branch" != main ]]; then die "Live bekommt nur den Stand von main."; fi
  require_setup
  deploy "$branch"
}

INSTANCE="${1:-}"
case "$INSTANCE" in
  # Limited restarts: a crash loop could use up the daily login limit of Discord.
  test) OTHER="live"; RESTART="on-failure:3" ;;
  live) OTHER="test"; RESTART="unless-stopped" ;;
  *) usage ;;
esac
# compose.yaml reads both.
export INSTANCE RESTART
DIR="$BASE/$INSTANCE"
ENV_FILE="$DIR/.env"

[[ "$EUID" == 0 ]] || die "Bitte als root starten (sudo awin-bot ...)."
[[ -d "$REPO/.git" ]] || die "Der Code fehlt unter $REPO. Siehe docs/SERVER.md, Schritt 2."
case "${2:-}" in
  setup) cmd_setup ;;
  update) cmd_update "${3:-}" ;;
  start) require_setup; check_token "$(env_value "$ENV_FILE" DISCORD_TOKEN)"; compose up -d bot ;;
  stop) require_setup; compose stop bot ;;
  logs) require_setup; compose logs --tail=50 bot ;;
  status) require_setup; echo "Stand: $(cat "$DIR/version" 2>/dev/null || echo unbekannt)"; compose ps ;;
  *) usage ;;
esac
