#!/usr/bin/env bash
# Starlink fleet monitoring: setup wizard.
#
#   sudo ./wizard.sh
#
# Asks a few questions, then installs and connects everything:
#   1. This Pi watches a dish AND keeps the fleet database (one site, or trying it out)
#   2. This Pi watches a dish and reports to a receiver somewhere else (a field site)
#   3. This machine is the central receiver only (a server)
#
# Run it again at any time to change settings; your previous answers are the defaults.
# Test without changing anything:  sudo DRY_RUN=1 ./wizard.sh
set -euo pipefail

WIZARD_VERSION="1.0.0"
HERE="$(cd "$(dirname "$0")" && pwd)"
DRY_RUN="${DRY_RUN:-0}"
LOG="${LOG:-/var/log/starlink-setup.log}"
ANSWERS="${ANSWERS:-/etc/starlink-setup/answers.env}"
AGENT_CONF=/etc/starlink-agent/config.toml
TOKENS=/etc/starlink-receiver/tokens.txt
RECEIVER_UNIT=/etc/systemd/system/starlink-receiver.service
DASH_PW_FILE=/etc/starlink-receiver/dashboard.pw
KEEP_DIR=/opt/starlink-setup
DISH_TARGET="192.168.100.1:9200"
TITLE="Starlink fleet setup"

# ---------------------------------------------------------------- answers (defaults)
MODE="" SITE="" REGION="" DISH_NAME="" INTERVAL="60" RECEIVER_URL="" TOKEN=""
LISTEN="local" FIREWALL="no" USE_TAILSCALE="no" TS_AUTHKEY="" READONLY="no" WIFI_SSID=""
LOCATION="" GPS="no"
AUTO_UPDATE="no" GH_TOKEN=""   # software updates; the token is never saved in the answers file
UPDATE_TOKEN=/etc/starlink-update/token   # fixed "lat, lon" for the map, and whether a USB GPS is plugged in
DASHBOARD="yes" DASH_PW=""   # the password itself is never saved, only its hash

# ---------------------------------------------------------------- output + UI

if [[ "$DRY_RUN" == 1 ]]; then LOG="${LOG_DRY:-/tmp/starlink-setup-dry.log}"; fi
log() { printf '%s %s\n' "$(date -u +%FT%TZ)" "$*" >>"$LOG"; }

run() {  # run a command, logging it; in DRY_RUN only log it
  log "+ $*"
  if [[ "$DRY_RUN" == 1 ]]; then echo "  [dry run] $*" >&2; return 0; fi
  "$@" >>"$LOG" 2>&1
}

UNATTENDED=0 UNATTENDED_FILE=""
if [[ "${1:-}" == "--unattended" ]]; then UNATTENDED=1 UNATTENDED_FILE="${2:-}"; fi

TUI=0
if [[ $UNATTENDED == 0 && -z "${NO_TUI:-}" ]] && command -v whiptail >/dev/null && [[ -t 0 && -t 1 ]]; then TUI=1; fi
H=20 W=72

ui_msg() {  # title text
  if [[ $TUI == 1 ]]; then whiptail --title "$1" --msgbox "$2" $H $W
  else printf '\n== %s ==\n%b\n' "$1" "$2" >&2; read -r -p "Press Enter to continue " _ || true; fi
}

ui_info() {  # title text   (no wait)
  if [[ $TUI == 1 ]]; then whiptail --title "$1" --infobox "$2" 10 $W
  else printf '\n-- %s: %b\n' "$1" "$2" >&2; fi
}

ui_yesno() {  # title text [default: yes|no] -> exit status
  local def="${3:-yes}"
  if [[ $TUI == 1 ]]; then
    if [[ $def == no ]]; then whiptail --title "$1" --defaultno --yesno "$2" $H $W; else whiptail --title "$1" --yesno "$2" $H $W; fi
    return
  fi
  local a
  printf '\n== %s ==\n%b\n' "$1" "$2" >&2
  read -r -p "[$( [[ $def == yes ]] && echo Y/n || echo y/N )] " a || a=""
  a="${a:-$def}"
  [[ "${a,,}" == y* ]]
}

ui_input() {  # title text default -> prints answer
  if [[ $TUI == 1 ]]; then whiptail --title "$1" --inputbox "$2" $H $W "$3" 3>&1 1>&2 2>&3; return; fi
  local a
  printf '\n== %s ==\n%b\n' "$1" "$2" >&2
  read -r -p "[${3}] " a || a=""
  printf '%s' "${a:-$3}"
}

ui_password() {  # title text -> prints answer
  if [[ $TUI == 1 ]]; then whiptail --title "$1" --passwordbox "$2" $H $W 3>&1 1>&2 2>&3; return; fi
  local a
  printf '\n== %s ==\n%b\n' "$1" "$2" >&2
  read -r -s -p "> " a || a=""; echo >&2
  printf '%s' "$a"
}

ui_menu() {  # title text default tag item [tag item...] -> prints tag
  local title="$1" text="$2" def="$3"; shift 3
  if [[ $TUI == 1 ]]; then
    whiptail --title "$title" --default-item "$def" --menu "$text" $H $W 6 "$@" 3>&1 1>&2 2>&3; return
  fi
  printf '\n== %s ==\n%b\n' "$title" "$text" >&2
  local tags=() i=1 a
  while [[ $# -gt 0 ]]; do printf '  %d) %s\n' "$i" "$2" >&2; tags+=("$1"); shift 2; i=$((i + 1)); done
  local defn=1; for j in "${!tags[@]}"; do [[ "${tags[$j]}" == "$def" ]] && defn=$((j + 1)); done
  read -r -p "Choose 1-${#tags[@]} [$defn] " a || a=""
  a="${a:-$defn}"
  [[ "$a" =~ ^[0-9]+$ ]] && (( a >= 1 && a <= ${#tags[@]} )) || return 1
  printf '%s' "${tags[$((a - 1))]}"
}

if [[ $UNATTENDED == 1 ]]; then
  # First-boot mode: no questions. Messages go to the log and stderr; yes/no takes its default.
  ui_msg() { log "[$1] $2"; printf '%s: %b\n' "$1" "$2" >&2; }
  ui_info() { log "[$1] $2"; }
  ui_yesno() { log "[$1] $2 -> ${3:-yes}"; [[ "${3:-yes}" == yes ]]; }
  ui_input() { printf '%s' "$3"; }
  ui_password() { return 1; }
  ui_menu() { printf '%s' "$3"; }
fi

abort() { ui_msg "$TITLE" "Setup stopped. Nothing else was changed.${1:+\n\n$1}"; exit 1; }

# ---------------------------------------------------------------- checks

dish_reachable() { [[ "$DRY_RUN" == 1 && -n "${DRY_DISH:-}" ]] && return "$DRY_DISH"; timeout 3 bash -c "</dev/tcp/${DISH_TARGET%:*}/${DISH_TARGET#*:}" 2>/dev/null; }
have_internet() { [[ "$DRY_RUN" == 1 ]] && return 0; curl -fsS -m 8 -o /dev/null https://pypi.org/simple/pip/; }
have_wheels() { compgen -G "$HERE/wheels/starlink_grpc_core-*.whl" >/dev/null; }
on_wifi_ssh() { [[ -n "${SSH_CONNECTION:-}" ]] && command -v nmcli >/dev/null && grep -q '^wifi:connected' <<<"$(nmcli -t -f TYPE,STATE dev 2>/dev/null)"; }
receiver_base() { printf '%s' "${RECEIVER_URL%/v1/readings}"; }

test_receiver() {  # url token -> 0 ok, prints reason on failure
  local code
  [[ "$DRY_RUN" == 1 ]] && return 0
  code="$(curl -sS -m 10 -o /dev/null -w '%{http_code}' -X POST -H "Authorization: Bearer $2" \
          -H 'Content-Type: application/json' --data '{"agent":{"agent_id":"setup-wizard"},"readings":[]}' "$1" 2>/dev/null)" || code="000"
  case "$code" in
    200) return 0 ;;
    401) echo "The receiver answered, but did not accept the token." ;;
    000) echo "Could not connect to the receiver at that address." ;;
    *)   echo "The receiver answered with HTTP $code." ;;
  esac
  return 1
}

# ---------------------------------------------------------------- questions

load_answers() {
  if [[ -f "$ANSWERS" ]]; then
    # shellcheck disable=SC1090
    source "$ANSWERS"
    log "loaded previous answers from $ANSWERS"
  fi
}

save_answers() {
  [[ "$DRY_RUN" == 1 ]] && { log "would save answers"; return; }
  install -d -m 700 "$(dirname "$ANSWERS")"
  (
    umask 077   # in a subshell, so files installed later keep normal permissions
    for v in MODE SITE REGION DISH_NAME INTERVAL RECEIVER_URL TOKEN LISTEN FIREWALL USE_TAILSCALE READONLY WIFI_SSID DASHBOARD LOCATION GPS AUTO_UPDATE; do
      printf '%s=%q\n' "$v" "${!v}"
    done >"$ANSWERS"
  )
}

q_welcome() {
  ui_msg "$TITLE" "This wizard sets up Starlink monitoring on this machine.\n\nIt asks a few questions, then installs everything, connects it and checks that it works. It takes about 5 minutes.\n\nYou can run it again later to change any answer.\n\nPress Cancel or Esc at any question to stop without changes."
}

q_mode() {
  MODE="$(ui_menu "What is this machine for?" "Choose how this machine fits into your fleet:" "${MODE:-all}" \
    all "This Pi watches a dish and keeps the fleet data (one site / trying it out)" \
    agent "This Pi watches a dish and reports to a receiver elsewhere (field site)" \
    receiver "This machine is the central receiver only (server)")" || abort
}

q_site() {
  while :; do
    SITE="$(ui_input "Site name" "Name of this site, as it will appear on the dashboard.\n\nExamples: Home, Denver HQ, North Pump Station" "${SITE:-Home}")" || abort
    [[ -n "${SITE// }" ]] && break
    ui_msg "Site name" "The site name can't be empty."
  done
  REGION="$(ui_input "Region" "Region or group for this site, used by the dashboard's filter.\n\nExamples: West, Central, East. Leave blank for none." "${REGION:-}")" || abort
  while :; do
    DISH_NAME="$(ui_input "Dish name" "A short name for the dish this Pi watches.\n\nExamples: Gen2, Mini, Roof dish" "${DISH_NAME:-Gen2}")" || abort
    [[ -n "${DISH_NAME// }" ]] && break
  done
  while :; do
    INTERVAL="$(ui_input "Reading interval" "How often to read the dish, in seconds (10 to 3600).\n\n60 is a good default. Shorter intervals use slightly more data." "${INTERVAL:-60}")" || abort
    [[ "$INTERVAL" =~ ^[0-9]+$ ]] && (( INTERVAL >= 10 && INTERVAL <= 3600 )) && break
    ui_msg "Reading interval" "Enter a whole number between 10 and 3600."
  done
}

parse_location() {  # "39.7392, -104.9903" (or with spaces, or N/S/E/W) -> prints "lat lon"; fails if not valid
  python3 - "$1" <<'EOF2'
import re, sys
m = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*°?\s*([NSns])?\s*[,;\s]\s*(-?\d+(?:\.\d+)?)\s*°?\s*([EWew])?\s*", sys.argv[1])
if not m:
    sys.exit(1)
lat = float(m[1]) * (-1 if (m[2] or "").upper() == "S" else 1)
lon = float(m[3]) * (-1 if (m[4] or "").upper() == "W" else 1)
if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
    sys.exit(1)
print(f"{lat:.6f} {lon:.6f}")
EOF2
}

gps_plugged_in() { compgen -G "/dev/serial/by-id/*[Gg][Pp][Ss]*" >/dev/null || compgen -G "/dev/serial/by-id/*u-blox*" >/dev/null; }

q_location() {
  while :; do
    LOCATION="$(ui_input "Site location (optional)" "Where is this site? Used to place it on the dashboard's map when the dish doesn't share its own GPS position.\n\nEnter latitude, longitude, for example: 39.7392, -104.9903\n(In Google Maps, right-click the spot and click the numbers to copy them.)\n\nLeave blank to skip. You can also click the map in the dashboard later." "${LOCATION:-}")" || abort
    [[ -z "${LOCATION// }" ]] && { LOCATION=""; break; }
    parse_location "$LOCATION" >/dev/null && break
    ui_msg "Site location" "That isn't a latitude and longitude. Example: 39.7392, -104.9903"
  done
  local def="${GPS:-no}"
  gps_plugged_in && def=yes
  if ui_yesno "USB GPS receiver" "Is a USB GPS receiver plugged into this Pi?\n\nUseful for vehicles and trailers, or when the dish doesn't share its position. It's used before the fixed location above.$(gps_plugged_in && printf '\n\nOne looks to be plugged in now.')" "$def"; then
    GPS=yes
  else
    GPS=no
  fi
}

q_dish_network() {
  while ! dish_reachable; do
    local choice
    choice="$(ui_menu "Dish not found" "This Pi can't reach a Starlink dish at $DISH_TARGET.\n\nThe Pi must be on the Starlink router's network (or the Mini's Wi-Fi)." retry \
      wifi "Connect this Pi to a Wi-Fi network now" \
      retry "Check again (after plugging in Ethernet or powering the dish)" \
      skip "Continue anyway (the agent will keep trying)")" || abort
    case "$choice" in
      wifi) connect_wifi ;;
      retry) ui_info "Dish" "Checking for the dish..."; sleep 2 ;;
      skip) return ;;
    esac
  done
  ui_info "Dish" "Found a Starlink dish at $DISH_TARGET."
  sleep 1
}

connect_wifi() {
  if ! command -v nmcli >/dev/null; then ui_msg "Wi-Fi" "NetworkManager (nmcli) isn't available. Connect Wi-Fi with raspi-config, then choose Check again."; return; fi
  if on_wifi_ssh && ! ui_yesno "Wi-Fi" "You're connected over SSH through Wi-Fi. Switching networks will drop this session, and the wizard will stop.\n\nIf that happens, join your computer to the new network, log in again and rerun the wizard.\n\nContinue?" no; then return; fi
  ui_info "Wi-Fi" "Scanning for networks..."
  local args=() ssid pw
  while IFS= read -r ssid; do
    [[ -n "$ssid" ]] && args+=("$ssid" "")
  done < <(nmcli -t -f SSID dev wifi list --rescan yes 2>/dev/null | sed 's/\\:/:/g' | sort -u | head -15)
  if [[ ${#args[@]} -eq 0 ]]; then ui_msg "Wi-Fi" "No Wi-Fi networks found."; return; fi
  ssid="$(ui_menu "Wi-Fi" "Choose the Starlink network:" "${WIFI_SSID:-}" "${args[@]}")" || return
  pw="$(ui_password "Wi-Fi" "Password for \"$ssid\" (leave blank if it has none):")" || return
  ui_info "Wi-Fi" "Connecting to $ssid..."
  if [[ -n "$pw" ]]; then run nmcli dev wifi connect "$ssid" password "$pw" || { ui_msg "Wi-Fi" "Could not connect to $ssid. Check the password."; return; }
  else run nmcli dev wifi connect "$ssid" || { ui_msg "Wi-Fi" "Could not connect to $ssid."; return; }; fi
  WIFI_SSID="$ssid"
  sleep 3
}

q_receiver_target() {
  while :; do
    RECEIVER_URL="$(ui_input "Receiver address" "Address of the central receiver this Pi reports to.\n\nWith Tailscale: http://<receiver's Tailscale name>:8080/v1/readings\nWith HTTPS:     https://fleet.example.com/v1/readings" "${RECEIVER_URL:-http://receiver:8080/v1/readings}")" || abort
    [[ "$RECEIVER_URL" == */v1/readings ]] || RECEIVER_URL="${RECEIVER_URL%/}/v1/readings"
    TOKEN="$(ui_input "Receiver token" "The agent token from the receiver.\n\nOn the receiver it's in /etc/starlink-receiver/tokens.txt, and the receiver's wizard showed it at the end." "${TOKEN:-}")" || abort
    local why
    ui_info "Receiver" "Checking the receiver..."
    if why="$(test_receiver "$RECEIVER_URL" "$TOKEN")"; then
      ui_info "Receiver" "The receiver accepted the token."; sleep 1; return
    fi
    if [[ "$USE_TAILSCALE" == yes ]] && ! tailscale_ready; then
      why="$why\n\nTailscale isn't connected yet; the address may work once it is."
    fi
    if ui_yesno "Receiver" "$why\n\nCheck: the address, the token, and that this Pi can reach the receiver.\n\nTry again? (No continues anyway; the agent queues readings until the receiver is reachable.)"; then continue; fi
    return
  done
}

q_listen() {
  LISTEN="$(ui_menu "How agents reach this receiver" "Field Pis send readings to this machine. How will they reach it?" "${LISTEN:-tailscale}" \
    tailscale "Over Tailscale (recommended: private, no public address needed)" \
    public "On a public address, with HTTPS added in front (Caddy or nginx)" \
    local "Only from this machine (one Pi doing everything)")" || abort
  FIREWALL=no
  if [[ "$LISTEN" == tailscale ]]; then
    if ui_yesno "Firewall" "Turn on the firewall (ufw) so port 8080 is reachable only over Tailscale?\n\nSSH stays open. Recommended on a cloud server." yes; then FIREWALL=yes; fi
  fi
}

q_dashboard() {
  [[ "$MODE" == agent ]] && { DASHBOARD=no; return; }
  local text
  if [[ "$MODE" == all ]]; then
    text="Open the fleet dashboard in a web browser on phones and computers on this network?\n\nIt shows every dish's status, history, map, outages and activity, and asks for a password.\n\nChoose No to keep the receiver reachable from this Pi only."
  else
    text="Turn on the fleet dashboard?\n\nIt's served on port 8080 to the same devices that can reach this receiver (over Tailscale, or behind your HTTPS proxy), and asks for a password."
  fi
  if ui_yesno "Web dashboard" "$text" "${DASHBOARD:-yes}"; then DASHBOARD=yes; else DASHBOARD=no; fi
  [[ "$MODE" == all ]] && { if [[ $DASHBOARD == yes ]]; then LISTEN=lan; else LISTEN=local; fi; }
  DASH_PW=""
  [[ $DASHBOARD == yes ]] || return 0
  if [[ -s "$DASH_PW_FILE" ]] && ui_yesno "Dashboard password" "Keep the current dashboard password?" yes; then return 0; fi
  local a b
  while :; do
    a="$(ui_password "Dashboard password" "Choose a password for the dashboard (at least 8 characters).\n\nYou'll sign in with the user name admin.")" || abort
    if [[ ${#a} -lt 8 ]]; then ui_msg "Dashboard password" "Use at least 8 characters."; continue; fi
    b="$(ui_password "Dashboard password" "Type the password again.")" || abort
    [[ "$a" == "$b" ]] && break
    ui_msg "Dashboard password" "The passwords didn't match. Try again."
  done
  DASH_PW="$a"
}

dashboard_urls() {  # prints the addresses people can open
  local port=8080 ip host
  if [[ "$LISTEN" == lan ]]; then
    host="$(hostname 2>/dev/null || echo raspberrypi)"
    ip="$(hostname -I 2>/dev/null | awk '{print $1}')"
    printf '  http://%s.local:%s/\n' "$host" "$port"
    [[ -n "$ip" ]] && printf '  http://%s:%s/\n' "$ip" "$port"
  elif [[ "$LISTEN" == tailscale ]]; then
    local ph="<this machine's Tailscale name>"
    printf '  http://%s:%s/  (over Tailscale)\n' "${1:-$ph}" "$port"
  elif [[ "$LISTEN" == public ]]; then
    printf '  https://<your domain>/\n'
  else
    printf '  http://127.0.0.1:%s/  (on this machine only)\n' "$port"
  fi
}

q_tailscale() {
  local def=no
  [[ "$MODE" == agent || "$LISTEN" == tailscale ]] && def=yes
  [[ "$USE_TAILSCALE" == yes ]] && def=yes
  if ui_yesno "Tailscale" "Install Tailscale?\n\nTailscale lets you log in to this machine remotely, through Starlink's NAT, and connects field Pis to the receiver privately. It's free for small fleets.\n\nYou'll need a Tailscale account." "$def"; then
    USE_TAILSCALE=yes
    TS_AUTHKEY="$(ui_password "Tailscale" "Paste a Tailscale auth key (tskey-...) to connect without a browser.\n\nLeave blank to sign in with a link instead.")" || abort
  else
    USE_TAILSCALE=no
    if [[ "$LISTEN" == tailscale ]]; then
      ui_msg "Tailscale" "You chose Tailscale for agents to reach this receiver. Install and connect Tailscale yourself before adding field Pis."
    fi
  fi
}

q_updates() {
  if ui_yesno "Software updates" "Install new releases from GitHub automatically?\n\nThis Pi checks GitHub once a day either way. With automatic updates on, it installs a new release by itself and rolls back if the services don't come back. With them off, the dashboard's Admin page shows the update and you install it with one click.\n\nRead-only SD cards can't take updates until read-only mode is turned off." "${AUTO_UPDATE:-no}"; then
    AUTO_UPDATE=yes
  else
    AUTO_UPDATE=no
  fi
  local have=""
  [[ -s "$UPDATE_TOKEN" ]] && have="\n\nA token is already saved. Leave blank to keep it."
  GH_TOKEN="$(ui_password "GitHub access" "The project's GitHub repository is private, so this Pi needs a read-only access token to see its releases.\n\nOn github.com: Settings, Developer settings, Fine-grained tokens, Generate new token. Pick only this repository, and under Repository permissions set Contents to Read-only.\n\nPaste it here, or leave blank to add it later on the Admin page.$have")" || abort
}

q_readonly() {
  [[ "$MODE" == receiver ]] && { READONLY=no; return; }
  if ui_yesno "Read-only SD card" "Make the SD card read-only?\n\nRecommended for a Pi left unattended at a site: it protects the card from sudden power loss.\n\nTrade-offs: readings queued during a link outage are lost if power also fails, and changing settings later means turning it off first (run this wizard again).\n\nNeeds a reboot at the end." "${READONLY:-no}"; then
    READONLY=yes
  else
    READONLY=no
  fi
}

q_confirm() {
  local s="Ready to install:\n\n"
  case "$MODE" in
    all) s+="  Role:      Agent and receiver on this Pi\n" ;;
    agent) s+="  Role:      Agent, reporting to a receiver elsewhere\n  Receiver:  $RECEIVER_URL\n" ;;
    receiver) s+="  Role:      Central receiver only\n  Agents via: $LISTEN\n" ;;
  esac
  if [[ "$MODE" != agent ]]; then
    if [[ "$DASHBOARD" == yes ]]; then
      s+="  Dashboard: on$( [[ "$LISTEN" == lan ]] && echo ", open to this network" || true)\n"
    else s+="  Dashboard: off\n"; fi
  fi
  if [[ "$MODE" != receiver ]]; then
    s+="  Site:      $SITE${REGION:+ ($REGION)}\n  Dish:      $DISH_NAME, read every ${INTERVAL}s\n"
    s+="  Location:  ${LOCATION:-from the dish}$( [[ "$GPS" == yes ]] && echo ", USB GPS first" || true)\n"
    s+="  Read-only: $READONLY\n"
  fi
  s+="  Tailscale: $USE_TAILSCALE\n"
  s+="  Updates:   $( [[ "$AUTO_UPDATE" == yes ]] && echo automatic || echo "from the Admin page")\n\nInstall now?"
  ui_yesno "Confirm" "$s" || abort
}

# ---------------------------------------------------------------- install steps

STEP=0 STEPS=0
progress() { STEP=$((STEP + 1)); ui_info "Installing ($STEP of $STEPS)" "$1\n\nDetails are written to $LOG"; log "== $1"; }

keep_package() {  # keep a copy so the wizard can be rerun and export-csv stays available
  if [[ "$HERE" != "$KEEP_DIR" ]]; then
    run install -d -m 755 "$KEEP_DIR"
    run cp -R "$HERE/." "$KEEP_DIR/"
  fi
  run install -m 755 "$HERE/export-csv.sh" /usr/local/bin/starlink-export
}

install_receiver() {
  run "$HERE/receiver/install.sh"
  local host=127.0.0.1
  [[ "$LISTEN" == tailscale || "$LISTEN" == public || "$LISTEN" == lan ]] && host=0.0.0.0
  run sed -i -E "s/--host [0-9.]+/--host $host/" "$RECEIVER_UNIT"
  set_dashboard_password
  run systemctl daemon-reload
  run systemctl restart starlink-receiver
  if [[ "$FIREWALL" == yes ]]; then
    run apt-get install -y -qq ufw
    run ufw allow OpenSSH
    run ufw allow in on tailscale0
    run ufw --force enable
  fi
  if [[ "$DRY_RUN" == 1 ]]; then TOKEN="${TOKEN:-dry-run-token}"; else TOKEN="$(awk '!/^#/ && NF {print; exit}' "$TOKENS")"; fi
}

set_dashboard_password() {
  if [[ "$DASHBOARD" != yes ]]; then run rm -f "$DASH_PW_FILE"; return; fi
  [[ -n "$DASH_PW" ]] || return 0   # keeping the current password
  log "+ write dashboard password hash to $DASH_PW_FILE"
  [[ "$DRY_RUN" == 1 ]] && return 0
  local hash
  hash="$(printf '%s\n' "$DASH_PW" | python3 /opt/starlink-receiver/starlink_receiver.py hash-password)" || { log "hash-password failed"; return 1; }
  ( umask 027; printf '%s\n' "$hash" >"$DASH_PW_FILE" )
  chown root:starlink-receiver "$DASH_PW_FILE"
  chmod 640 "$DASH_PW_FILE"
  rm -f /etc/starlink-setup/dashboard-password   # a password made at first boot is no longer the current one
}

install_gps() {  # gpsd finds most USB GPS receivers by itself
  if ! command -v gpsd >/dev/null; then
    if have_internet; then
      run apt-get install -y -qq gpsd
    else
      log "no internet: can't install gpsd, so the USB GPS won't be used until it's installed"
      return 0
    fi
  fi
  if [[ "$DRY_RUN" != 1 && -f /etc/default/gpsd ]]; then
    sed -i 's/^USBAUTO=.*/USBAUTO="true"/; s/^GPSD_OPTIONS=.*/GPSD_OPTIONS="-n"/' /etc/default/gpsd
  fi
  run systemctl enable --now gpsd.socket
  run systemctl restart gpsd
}

install_updater() {
  if [[ -n "$GH_TOKEN" ]]; then
    if [[ "$DRY_RUN" == 1 ]]; then log "would save the GitHub token"
    else install -d -m 700 /etc/starlink-update; (umask 077; printf '%s\n' "$GH_TOKEN" >"$UPDATE_TOKEN"); fi
  fi
  if [[ "$DRY_RUN" != 1 && ! -f /etc/starlink-update/config.toml ]]; then
    install -d -m 700 /etc/starlink-update
    install -m 600 "$HERE/updater/config.example.toml" /etc/starlink-update/config.toml
  fi
  run sed -i -E "s/^auto_install = .*/auto_install = $( [[ "$AUTO_UPDATE" == yes ]] && echo true || echo false )/" /etc/starlink-update/config.toml
  run "$HERE/updater/install.sh"
}

install_agent() {
  run "$HERE/agent/install.sh"
  [[ "$GPS" == yes ]] && install_gps
  write_agent_config
  run systemctl enable starlink-agent
  run systemctl restart starlink-agent
}

write_agent_config() {
  local url="$RECEIVER_URL"
  [[ "$MODE" == all ]] && url="http://127.0.0.1:8080/v1/readings"
  RECEIVER_URL="$url"
  local tmp; tmp="$(mktemp)"
  local pos=""
  [[ -n "$LOCATION" ]] && pos="$(parse_location "$LOCATION")"
  python3 - "$tmp" "$url" "$TOKEN" "$SITE" "$REGION" "$DISH_NAME" "$INTERVAL" "$READONLY" "$DISH_TARGET" "$pos" "$GPS" <<'EOF'
import json, sys
out, url, token, site, region, dish, interval, readonly, target, pos, gps = sys.argv[1:]
q = json.dumps  # a JSON string is a valid TOML basic string
lines = [
    "# Written by the Starlink setup wizard. Rerun the wizard to change these.",
    f"receiver_url = {q(url)}",
    f"token = {q(token)}",
    f"site = {q(site)}",
    f"region = {q(region)}",
    f"interval_s = {int(interval)}",
    "max_queued = 20000",
]
if readonly != "yes":
    lines.append('spool_path = "/var/lib/starlink-agent/outbox.jsonl"')
if gps == "yes":
    lines.append('gpsd = "127.0.0.1:2947"')
if pos:
    lat, lon = pos.split()
    lines += [f"lat = {float(lat)}", f"lon = {float(lon)}"]
lines += ["", "[[dish]]", f"name = {q(dish)}", f"target = {q(target)}", ""]
open(out, "w").write("\n".join(lines))
EOF
  if [[ "$DRY_RUN" == 1 ]]; then log "config would be:"; sed 's/^token = .*/token = "***"/' "$tmp" >>"$LOG"; cp "$tmp" "${DRY_CONFIG_OUT:-/dev/null}"; rm -f "$tmp"; return; fi
  install -m 640 -o root -g starlink-agent "$tmp" "$AGENT_CONF"
  rm -f "$tmp"
}

tailscale_ready() { command -v tailscale >/dev/null && tailscale status >/dev/null 2>&1; }

install_tailscale() {
  if ! command -v tailscale >/dev/null; then
    if [[ "$DRY_RUN" == 1 ]]; then run sh -c "curl -fsSL https://tailscale.com/install.sh | sh"
    else curl -fsSL https://tailscale.com/install.sh | sh >>"$LOG" 2>&1; fi
  fi
  tailscale_ready && return 0
  if [[ -n "$TS_AUTHKEY" ]]; then
    run tailscale up --ssh --authkey "$TS_AUTHKEY" || ui_msg "Tailscale" "Tailscale couldn't sign in with that key. You can run 'sudo tailscale up --ssh' later."
  else
    [[ $TUI == 1 ]] && clear
    echo "Tailscale: open the link below on any device to add this machine to your Tailscale network."
    echo "(Waiting until you've signed in. Press Ctrl+C to skip.)"
    if [[ "$DRY_RUN" == 1 ]]; then echo "  [dry run] tailscale up --ssh"; else tailscale up --ssh || true; fi
  fi
}

enable_readonly() {
  run install -d /etc/systemd/journald.conf.d
  if [[ "$DRY_RUN" != 1 ]]; then printf '[Journal]\nStorage=volatile\n' >/etc/systemd/journald.conf.d/20-volatile.conf; fi
  if command -v raspi-config >/dev/null || [[ "$DRY_RUN" == 1 ]]; then
    run raspi-config nonint do_overlayfs 0
  else
    ui_msg "Read-only" "raspi-config isn't available on this system, so read-only mode was not turned on."
    READONLY=no
  fi
}

disable_readonly_if_on() {  # settings can't be saved while the overlay is on
  if grep -q ' / overlay' /proc/mounts 2>/dev/null; then
    ui_msg "Read-only mode is on" "This Pi's SD card is read-only, so new settings wouldn't survive a reboot.\n\nThe wizard will turn read-only mode off and reboot. Run the wizard again after the reboot."
    run raspi-config nonint do_overlayfs 1
    [[ "$DRY_RUN" == 1 ]] || reboot
    exit 0
  fi
}

# ---------------------------------------------------------------- verify + finish

DISH_SUMMARY="" RECEIVER_SUMMARY=""

verify() {
  if [[ "$MODE" != receiver ]]; then
    progress "Reading the dish"
    local out
    if [[ "$DRY_RUN" == 1 ]]; then out='"reachable": true'
    else out="$(sudo -u starlink-agent /opt/starlink-agent/venv/bin/python /opt/starlink-agent/starlink_agent.py --config "$AGENT_CONF" --once 2>>"$LOG" || true)"; fi
    if grep -q '"reachable": true' <<<"$out"; then
      DISH_SUMMARY="Dish: answering"
      local id fw lat
      id="$(grep -o '"terminal_id": "[^"]*"' <<<"$out" | cut -d'"' -f4 || true)"
      fw="$(grep -o '"software_version": "[^"]*"' <<<"$out" | cut -d'"' -f4 || true)"
      lat="$(grep -o '"latency_ms": [0-9.]*' <<<"$out" | awk '{printf "%.0f", $2}' || true)"
      [[ -n "$id" ]] && DISH_SUMMARY+="\n  ID: $id"
      [[ -n "$fw" ]] && DISH_SUMMARY+="\n  Firmware: $fw"
      [[ -n "$lat" ]] && DISH_SUMMARY+="\n  Latency: $lat ms"
    else
      DISH_SUMMARY="Dish: NOT answering. Check this Pi is on the Starlink network.\n  The agent keeps trying every ${INTERVAL}s."
    fi
  fi

  if [[ "$MODE" == agent || "$MODE" == all ]]; then
    progress "Waiting for the first reading to reach the receiver"
    local base got=0 i
    base="$(receiver_base)"
    for i in $(seq 1 12); do
      if [[ "$DRY_RUN" == 1 ]]; then got=1; break; fi
      if grep -qF ",$SITE," <<<"$(curl -fsS -m 5 -H "Authorization: Bearer $TOKEN" "$base/v1/terminals.csv" 2>/dev/null)"; then got=1; break; fi
      sleep 5
    done
    if [[ $got == 1 ]]; then RECEIVER_SUMMARY="Receiver: receiving readings from this site"
    else RECEIVER_SUMMARY="Receiver: no reading from this site yet. If the receiver is reachable,\n  readings arrive within ${INTERVAL}s; otherwise they wait in the queue."; fi
  elif [[ "$MODE" == receiver ]]; then
    if [[ "$DRY_RUN" == 1 ]] || curl -fsS -m 5 http://127.0.0.1:8080/healthz >/dev/null 2>&1; then RECEIVER_SUMMARY="Receiver: running"
    else RECEIVER_SUMMARY="Receiver: NOT running. See: journalctl -u starlink-receiver"; fi
  fi
}

finish() {
  local s=""
  [[ -n "$DISH_SUMMARY" ]] && s+="$DISH_SUMMARY\n"
  [[ -n "$RECEIVER_SUMMARY" ]] && s+="$RECEIVER_SUMMARY\n"
  if [[ "$MODE" != agent ]]; then
    local ts_name="" ts_placeholder="<this machine's Tailscale name>"
    tailscale_ready && ts_name="$(tailscale status --json 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))' 2>/dev/null || true)"
    [[ "$MODE" == receiver ]] && s+="\nAgent token (field Pis need this):\n  $TOKEN\n"
    case "$LISTEN" in
      tailscale) s+="Field Pis report to:\n  http://${ts_name:-$ts_placeholder}:8080/v1/readings\n" ;;
      public) s+="Put HTTPS in front of port 8080 (see the guide), then field Pis report to:\n  https://<your domain>/v1/readings\n" ;;
    esac
    if [[ "$DASHBOARD" == yes ]]; then s+="\nDashboard (user admin):\n$(dashboard_urls "$ts_name")\n"; fi
    s+="\nExport dashboard files:  sudo starlink-export ~/fleet-export\n"
  fi
  s+="Logs:  journalctl -u starlink-agent -u starlink-receiver -f\n"
  s+="Change settings:  sudo $KEEP_DIR/wizard.sh"
  ui_msg "Setup complete" "$s"
  if [[ $TUI == 1 ]]; then printf '%b\n' "$s"; fi   # leave it on screen after the dialog closes
  if [[ "$READONLY" == yes && $UNATTENDED == 0 ]]; then
    if ui_yesno "Reboot" "Read-only mode takes effect after a reboot.\n\nReboot now?"; then run reboot; fi
  fi
}

# ---------------------------------------------------------------- main

unattended_answers() {  # read answers from a file (written by the SD card image's first-boot service)
  [[ -f "$UNATTENDED_FILE" ]] || { echo "Usage: wizard.sh --unattended ANSWERS_FILE" >&2; exit 2; }
  # shellcheck disable=SC1090
  source "$UNATTENDED_FILE"
  MODE="${MODE:-all}" DISH_NAME="${DISH_NAME:-Starlink}" INTERVAL="${INTERVAL:-60}" DASHBOARD="${DASHBOARD:-yes}"
  case "$MODE" in all|agent) ;; *) abort "MODE must be all or agent for an unattended install, not '$MODE'." ;; esac
  [[ -n "$SITE" ]] || abort "SITE is empty."
  if ! [[ "$INTERVAL" =~ ^[0-9]+$ ]] || (( INTERVAL < 10 || INTERVAL > 3600 )); then abort "INTERVAL must be 10 to 3600 seconds."; fi
  if [[ -n "${LOCATION// }" ]] && ! parse_location "$LOCATION" >/dev/null; then
    log "ignoring LAT/LON: '$LOCATION' isn't a valid position"; LOCATION=""
  fi
  GPS="${GPS,,}"; [[ "$GPS" == yes ]] || GPS=no
  AUTO_UPDATE="${AUTO_UPDATE,,}"; [[ "$AUTO_UPDATE" == yes ]] || AUTO_UPDATE=no
  if [[ "$MODE" == agent ]]; then
    [[ -n "$RECEIVER_URL" && -n "$TOKEN" ]] || abort "A field Pi (ROLE=agent) needs RECEIVER_URL and TOKEN."
    DASHBOARD=no
  else
    if [[ "$DASHBOARD" == yes ]]; then LISTEN=lan; else LISTEN=local; fi
    [[ "$DASHBOARD" != yes || -n "$DASH_PW" || -s "$DASH_PW_FILE" ]] || abort "The dashboard needs a password."
    [[ -z "$DASH_PW" || ${#DASH_PW} -ge 8 ]] || abort "The dashboard password must be at least 8 characters."
  fi
  USE_TAILSCALE=no
  [[ -n "$TS_AUTHKEY" ]] && USE_TAILSCALE=yes
  if ! have_wheels && ! have_internet; then abort "No internet and no bundled packages: can't install the agent."; fi
  if [[ "$USE_TAILSCALE" == yes ]] && ! have_internet; then
    log "no internet: skipping Tailscale"; USE_TAILSCALE=no
  fi
  log "unattended: mode=$MODE site=$SITE dish=$DISH_NAME dashboard=$DASHBOARD tailscale=$USE_TAILSCALE readonly=$READONLY"
}

main() {
  if [[ $EUID -ne 0 && "$DRY_RUN" != 1 ]]; then echo "Run with sudo:  sudo $0" >&2; exit 1; fi
  mkdir -p "$(dirname "$LOG")"; : >>"$LOG"
  log "wizard $WIZARD_VERSION started (dry run: $DRY_RUN)"
  for f in agent/install.sh receiver/install.sh agent/starlink_agent.py receiver/starlink_receiver.py export-csv.sh; do
    [[ -f "$HERE/$f" ]] || { echo "Missing $HERE/$f: run the wizard from the unpacked package." >&2; exit 1; }
  done
  load_answers

  if [[ $UNATTENDED == 1 ]]; then
    unattended_answers
  else
    q_welcome
    [[ "$DRY_RUN" == 1 ]] || disable_readonly_if_on
    if [[ "$(uname -m)" != aarch64 && "$(uname -m)" != x86_64 ]]; then
      ui_yesno "Operating system" "This system is $(uname -m). The agent needs a 64-bit OS (Raspberry Pi OS 64-bit).\n\nContinue anyway?" no || abort
    fi
    if ! have_internet && ! { [[ "$MODE" != receiver ]] && have_wheels; }; then
      abort "This machine can't reach the internet, which the install needs. Check its network and try again."
    fi

    q_mode
    if [[ "$MODE" != receiver ]]; then q_site; q_location; q_dish_network; fi
    if [[ "$MODE" == receiver ]]; then q_listen; fi
    q_dashboard
    q_tailscale
    if [[ "$MODE" == agent && "$USE_TAILSCALE" == yes ]] && ! tailscale_ready; then
      ui_msg "Tailscale first" "Tailscale will be set up first, so this Pi can reach the receiver to test it."
      install_tailscale
    fi
    [[ "$MODE" == agent ]] && q_receiver_target
    q_updates
    q_readonly
    q_confirm
  fi
  save_answers

  STEPS=2
  [[ "$MODE" != agent ]] && STEPS=$((STEPS + 1))
  [[ "$MODE" != receiver ]] && STEPS=$((STEPS + 2))
  [[ "$USE_TAILSCALE" == yes ]] && STEPS=$((STEPS + 1))
  [[ "$READONLY" == yes ]] && STEPS=$((STEPS + 1))
  [[ "$MODE" == agent || "$MODE" == all ]] && STEPS=$((STEPS + 1))
  STEPS=$((STEPS + 1))   # updater

  progress "Keeping a copy of the setup files in $KEEP_DIR"
  keep_package
  if [[ "$USE_TAILSCALE" == yes ]]; then progress "Setting up Tailscale"; install_tailscale; fi
  if [[ "$MODE" != agent ]]; then progress "Installing the receiver"; install_receiver; fi
  if [[ "$MODE" != receiver ]]; then progress "Installing the agent (this takes a few minutes)"; install_agent; fi
  progress "Setting up software updates"; install_updater
  save_answers
  verify
  if [[ "$READONLY" == yes ]]; then progress "Turning on read-only mode"; enable_readonly; fi
  progress "Done"
  log "wizard finished"
  finish
}

main "$@"
