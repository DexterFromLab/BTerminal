#!/usr/bin/env bash
# vm_provision.sh — create & bootstrap BTerminal agent VMs in VirtualBox (host side).
#
# Creates lightweight Ubuntu Server 24.04 VMs (unattended install, XFCE added
# post-install) with BTerminal deployed from the host working tree. Designed for
# the multi-agent Comms setup: bt-agent-1 (hub) + bt-agent-2/3 (clients).
#
# Usage:
#   ./tools/vm_provision.sh create <N>     # createvm + unattended install, boots headless
#   ./tools/vm_provision.sh wait <N>       # block until SSH on the VM answers, print IP
#   ./tools/vm_provision.sh bootstrap <N>  # XFCE + deps + rsync repo + ./install.sh --headless
#   ./tools/vm_provision.sh ip <N>         # print guest IP (needs Guest Additions)
#   ./tools/vm_provision.sh sshconfig <N>  # add/refresh `Host btN` entry in ~/.ssh/config
#   ./tools/vm_provision.sh sync <N>       # rsync working tree (incl. .git) to the VM
#   ./tools/vm_provision.sh clone <S> <D>  # full clone of bootstrapped VM S into VM D (no re-download)
#   ./tools/vm_provision.sh gui <N>        # restart VM with the GUI frontend (shared clipboard needs it)
#   ./tools/vm_provision.sh image <S>      # build golden image bt-agent-base (+ snapshot golden + OVA) from VM S
#   ./tools/vm_provision.sh new <N>        # create bt-agent-N from the golden image (no download, ~3 min)
#   ./tools/vm_provision.sh status         # list bt-agent-* VMs with state + IP
#   ./tools/vm_provision.sh destroy <N>    # poweroff + unregister + delete files (asks)
#
# Requires: VirtualBox >= 7.0 (unattended Ubuntu autoinstall), ISO in $BT_VM_ISO,
#           host SSH key ~/.ssh/id_ed25519.pub, bridged NIC $BT_VM_BRIDGE.
#
# Guest defaults: user `agent`, password `agent` (LAN test VMs), passwordless sudo,
# hostname bt-agent-N, 4 GB RAM, 2 vCPU, 40 GB dynamic disk, bridged network.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TEMPLATE="$REPO_ROOT/tools/vm_agent_user_data.yaml"

BT_VM_ISO="${BT_VM_ISO:-$HOME/Downloads/ubuntu-24.04.4-live-server-amd64.iso}"
BT_VM_BRIDGE="${BT_VM_BRIDGE:-wlp5s0}"
BT_VM_MEM="${BT_VM_MEM:-4096}"
BT_VM_CPUS="${BT_VM_CPUS:-2}"
BT_VM_DISK_MB="${BT_VM_DISK_MB:-40960}"
BT_VM_USER="${BT_VM_USER:-agent}"
BT_VM_PASS="${BT_VM_PASS:-agent}"
BT_VM_PUBKEY="${BT_VM_PUBKEY:-$HOME/.ssh/id_ed25519.pub}"
BT_VM_REMOTE_PATH="/home/$BT_VM_USER/BTerminal"

VM_DIR="$(VBoxManage list systemproperties | sed -n 's/^Default machine folder: *//p')"

log()  { printf '[vm_provision] %s\n' "$*"; }
die()  { printf '[vm_provision] ERROR: %s\n' "$*" >&2; exit 1; }
name_of() { printf 'bt-agent-%s' "$1"; }
ssh_alias_of() { printf 'bt%s' "$1"; }

require_n() { [[ "${1:-}" =~ ^[0-9]+$ ]] || die "expected VM number, got '${1:-}'"; }

vm_exists() { VBoxManage showvminfo "$1" >/dev/null 2>&1; }

vm_mac() {
    VBoxManage showvminfo "$1" --machinereadable 2>/dev/null \
        | sed -n 's/^macaddress1="\(.*\)"/\1/p' | sed 's/\(..\)/\1:/g; s/:$//' | tr 'A-F' 'a-f'
}

vm_ip() {
    # 1) Guest Additions property (instant when GA is installed)
    local name="$1" raw mac subnet ip
    raw="$(VBoxManage guestproperty get "$name" "/VirtualBox/GuestInfo/Net/0/V4/IP" 2>/dev/null || true)"
    case "$raw" in
        Value:*) printf '%s\n' "${raw#Value: }"; return 0 ;;
    esac
    # 2) ARP fallback: ping-sweep the bridge's /24 so the neighbour table
    #    fills, then look the VM's MAC up. Works without Guest Additions.
    mac="$(vm_mac "$name")"
    [[ -n "$mac" ]] || return 1
    ip="$(ip neigh | awk -v m="$mac" '$0 ~ m {print $1; exit}')"
    if [[ -z "$ip" ]]; then
        subnet="$(ip -4 addr show "$BT_VM_BRIDGE" | awk '/inet /{print $2}' | head -1 | cut -d/ -f1 | cut -d. -f1-3)"
        [[ -n "$subnet" ]] || return 1
        for i in $(seq 1 254); do ping -c1 -W1 "$subnet.$i" >/dev/null 2>&1 & done; wait
        ip="$(ip neigh | awk -v m="$mac" '$0 ~ m {print $1; exit}')"
    fi
    [[ -n "$ip" ]] && printf '%s\n' "$ip"
}

ssh_opts() {
    printf '%s' "-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=5"
}

cmd_create() {
    require_n "$1"; local n="$1" name; name="$(name_of "$n")"
    [[ -f "$BT_VM_ISO" ]] || die "ISO not found: $BT_VM_ISO"
    [[ -f "$BT_VM_PUBKEY" ]] || die "public key not found: $BT_VM_PUBKEY"
    vm_exists "$name" && die "VM '$name' already exists (use destroy first)"

    log "creating $name (${BT_VM_MEM} MB, ${BT_VM_CPUS} vCPU, ${BT_VM_DISK_MB} MB disk, bridged $BT_VM_BRIDGE)"
    VBoxManage createvm --name "$name" --ostype Ubuntu_64 --register >/dev/null
    VBoxManage modifyvm "$name" \
        --memory "$BT_VM_MEM" --cpus "$BT_VM_CPUS" --vram 32 \
        --graphicscontroller vmsvga \
        --nic1 bridged --bridgeadapter1 "$BT_VM_BRIDGE" \
        --audio-driver none --usb-ohci off \
        --boot1 disk --boot2 dvd --boot3 none --boot4 none \
        --clipboard-mode bidirectional --drag-and-drop bidirectional --rtc-use-utc on \
        --description "BTerminal agent VM $n (Comms). Created by tools/vm_provision.sh"

    local vmdir="$VM_DIR/$name"
    VBoxManage createmedium disk --filename "$vmdir/$name.vdi" --size "$BT_VM_DISK_MB" --format VDI >/dev/null
    VBoxManage storagectl "$name" --name SATA --add sata --controller IntelAhci --portcount 2 --bootable on
    VBoxManage storageattach "$name" --storagectl SATA --port 0 --device 0 --type hdd --medium "$vmdir/$name.vdi"
    VBoxManage storagectl "$name" --name IDE --add ide --controller PIIX4

    # Render the autoinstall template with the host public key.
    local rendered="$vmdir/user_data.yaml" pubkey
    pubkey="$(cat "$BT_VM_PUBKEY")"
    sed "s|@@BT_SSH_PUBKEY@@|$pubkey|" "$TEMPLATE" > "$rendered"

    log "configuring unattended install from $(basename "$BT_VM_ISO")"
    VBoxManage unattended install "$name" \
        --iso="$BT_VM_ISO" \
        --user="$BT_VM_USER" --user-password="$BT_VM_PASS" --full-user-name="BT Agent $n" \
        --hostname="$name.lan" --locale=en_US --country=PL --time-zone=Europe/Warsaw \
        "$( [[ "${BT_VM_ADDITIONS:-1}" == "1" ]] && echo --install-additions || echo --no-install-additions )" \
        --script-template="$rendered" \
        --package-selection-adjustment=minimal

    # Unattended reconfigures boot order to favour the DVD; restore disk-first so
    # the post-install reboot lands in the installed system, not the installer.
    VBoxManage modifyvm "$name" --boot1 disk --boot2 dvd --boot3 none --boot4 none

    log "starting $name headless — installation takes ~10-15 min"
    VBoxManage startvm "$name" --type headless >/dev/null
}

# Shared clipboard / drag-and-drop only work when the VM runs with the GUI
# frontend. A headless VM that is later "Shown" from the Manager attaches a
# separate window but the clipboard stays disconnected. Use this after
# bootstrap for machines you interact with.
cmd_gui() {
    require_n "$1"; local name; name="$(name_of "$1")"
    local state
    state="$(VBoxManage showvminfo "$name" --machinereadable | sed -n 's/^VMState="\(.*\)"/\1/p')"
    if [[ "$state" == "running" ]]; then
        log "saving state of $name to switch it to the GUI frontend"
        VBoxManage controlvm "$name" savestate >/dev/null
    fi
    VBoxManage startvm "$name" --type gui >/dev/null
    log "$name started with the GUI frontend (clipboard + drag-and-drop active)"
}

cmd_ip() {
    require_n "$1"; local name; name="$(name_of "$1")"
    vm_ip "$name" || die "$name: no guest IP yet (Guest Additions not up?)"
}

cmd_wait() {
    require_n "$1"; local n="$1" name ip deadline
    name="$(name_of "$n")"
    deadline=$(( $(date +%s) + ${BT_VM_WAIT_SEC:-2400} ))
    log "waiting for $name: guest IP + SSH (timeout ${BT_VM_WAIT_SEC:-2400}s)"
    while (( $(date +%s) < deadline )); do
        if ip="$(vm_ip "$name")"; then
            # shellcheck disable=SC2046
            if ssh $(ssh_opts) -o BatchMode=yes "$BT_VM_USER@$ip" true 2>/dev/null; then
                log "$name is up at $ip"
                printf '%s\n' "$ip"
                return 0
            fi
        fi
        sleep 15
    done
    die "$name did not come up in time"
}

cmd_sshconfig() {
    require_n "$1"; local n="$1" name ip alias cfg
    name="$(name_of "$n")"; alias="$(ssh_alias_of "$n")"; cfg="$HOME/.ssh/config"
    ip="$(vm_ip "$name")" || die "$name has no IP yet"
    touch "$cfg"
    # Drop a previous block for this alias (Host line through next blank line).
    python3 - "$cfg" "$alias" <<'PY'
import re, sys
path, alias = sys.argv[1], sys.argv[2]
text = open(path).read()
text = re.sub(rf'(?ms)^Host {re.escape(alias)}\n.*?(?:\n\n|\Z)', '', text)
open(path, 'w').write(text.rstrip('\n') + '\n' if text.strip() else '')
PY
    cat >> "$cfg" <<EOF

Host $alias
    HostName $ip
    User $BT_VM_USER
    StrictHostKeyChecking no
    UserKnownHostsFile /dev/null
    LogLevel ERROR
EOF
    log "ssh alias '$alias' -> $BT_VM_USER@$ip"
}

cmd_sync() {
    require_n "$1"; local alias; alias="$(ssh_alias_of "$1")"
    log "rsync $REPO_ROOT/ -> $alias:$BT_VM_REMOTE_PATH/ (with .git)"
    rsync -az --delete \
        --exclude='__pycache__/' --exclude='.pytest_cache/' \
        --exclude='copied_images/' --exclude='node_modules/' \
        --exclude='tauri_ui/' \
        --include='smoke-logs/' --include='smoke-logs/release-qa/***' --exclude='smoke-logs/**' \
        --exclude='*.bak' --exclude='*.tmp' --exclude='*.log' \
        "$REPO_ROOT/" "$alias:$BT_VM_REMOTE_PATH/"
}

cmd_bootstrap() {
    require_n "$1"; local n="$1" alias; alias="$(ssh_alias_of "$n")"
    cmd_sshconfig "$n"
    log "installing XFCE + BTerminal build/test deps on $alias (several minutes)"
    ssh "$alias" 'bash -s' <<'EOF'
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
# Heal an interrupted dpkg run (e.g. installer late-command aborted mid-apt).
sudo -n dpkg --configure -a || true
sudo -n apt-get -f install -y -q || true
sudo -n apt-get update -q
sudo -n apt-get install -y -q --no-install-recommends \
    xubuntu-core lightdm lightdm-gtk-greeter xterm \
    git git-lfs curl rsync ca-certificates gettext \
    python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-vte-2.91 \
    python3-pip python3-pytest python3-httpx python3-rich python3-pil \
    xvfb xdotool wmctrl x11-utils python3-pyatspi at-spi2-core \
    gnome-screenshot imagemagick sqlite3 fonts-noto-color-emoji \
    xclip xsel ristretto python3-venv pipx
# Autologin agent user into XFCE so BTerminal can be driven on the VM display.
sudo -n install -d /etc/lightdm/lightdm.conf.d
printf '[Seat:*]\nautologin-user=%s\nautologin-user-timeout=0\nuser-session=xubuntu\n' "$USER" \
    | sudo -n tee /etc/lightdm/lightdm.conf.d/50-bt-autologin.conf >/dev/null
sudo -n systemctl set-default graphical.target
# Never suspend/blank: agents run unattended.
mkdir -p ~/.config/autostart
printf '[Desktop Entry]\nType=Application\nName=no-dpms\nExec=sh -c "xset s off; xset -dpms"\n' > ~/.config/autostart/no-dpms.desktop
# Browsers for agents: Firefox (snap) to look at things, Playwright Chromium to drive them.
command -v firefox >/dev/null || sudo -n snap install firefox >/dev/null 2>&1 || true
python3 -m pipx ensurepath >/dev/null 2>&1 || true
export PATH="$HOME/.local/bin:$PATH"
pipx install playwright >/dev/null 2>&1 || true
command -v playwright >/dev/null && playwright install --with-deps chromium >/dev/null 2>&1 || true
python3 -m pip install --user --break-system-packages playwright >/dev/null 2>&1 || true
echo "[bootstrap] packages OK"
EOF
    cmd_sync "$n"
    # --selected none: skip opt-in extras (LaTeX, meld, pandoc…) — agents
    # only need the core (GTK/VTE, Node, claude CLI, bundled tools).
    log "running ./install.sh --headless --selected none on $alias"
    ssh "$alias" "cd '$BT_VM_REMOTE_PATH' && ./install.sh --headless --selected none" || log "install.sh returned non-zero — check output above"
    log "rebooting $alias into XFCE"
    ssh "$alias" 'sudo -n reboot' || true
}

cmd_clone() {
    # clone <SRC_N> <DST_N>: full clone of a bootstrapped VM (no re-download),
    # new MAC, then hostname / machine-id / ssh host keys regenerated in-guest.
    require_n "$1"; require_n "$2"
    local src dst alias
    src="$(name_of "$1")"; dst="$(name_of "$2")"; alias="$(ssh_alias_of "$2")"
    vm_exists "$src" || die "no such VM: $src"
    vm_exists "$dst" && die "VM '$dst' already exists"
    local state
    state="$(VBoxManage showvminfo "$src" --machinereadable | sed -n 's/^VMState="\(.*\)"/\1/p')"
    if [[ "$state" != "poweroff" ]]; then
        log "shutting down $src for a consistent clone"
        ssh "$(ssh_alias_of "$1")" 'sudo -n poweroff' >/dev/null 2>&1 || VBoxManage controlvm "$src" acpipowerbutton
        for _ in $(seq 1 60); do
            state="$(VBoxManage showvminfo "$src" --machinereadable | sed -n 's/^VMState="\(.*\)"/\1/p')"
            [[ "$state" == "poweroff" ]] && break
            sleep 2
        done
        [[ "$state" == "poweroff" ]] || die "$src did not power off"
    fi
    log "cloning $src -> $dst (full clone, new MAC)"
    VBoxManage clonevm "$src" --name "$dst" --register --mode machine >/dev/null
    VBoxManage modifyvm "$dst" --mac-address1 auto \
        --description "BTerminal agent VM $2 (Comms). Cloned from $src by tools/vm_provision.sh"
    VBoxManage startvm "$src" --type headless >/dev/null
    VBoxManage startvm "$dst" --type headless >/dev/null
    log "waiting for $dst to boot (same hostname as $src until fixed)"
    local ip
    ip="$(BT_VM_WAIT_SEC=600 cmd_wait "$2" | tail -1)"
    cmd_sshconfig "$2"
    log "regenerating identity on $alias: hostname=$dst, machine-id, ssh host keys"
    ssh "$alias" "sudo -n hostnamectl set-hostname '$dst' && \
        sudo -n sed -i 's/$src/$dst/g' /etc/hosts && \
        sudo -n rm -f /etc/machine-id /var/lib/dbus/machine-id && sudo -n systemd-machine-id-setup && \
        sudo -n rm -f /etc/ssh/ssh_host_* && sudo -n dpkg-reconfigure -f noninteractive openssh-server >/dev/null 2>&1 && \
        sudo -n reboot" || true
    log "$dst cloned; it reboots with hostname $dst"
}

# ── golden image ──────────────────────────────────────────────────────────────
BASE_VM="${BT_VM_BASE:-bt-agent-base}"
BASE_OVA="${BT_VM_OVA:-$VM_DIR/$BASE_VM.ova}"

_vm_state() { VBoxManage showvminfo "$1" --machinereadable | sed -n 's/^VMState="\(.*\)"/\1/p'; }

_wait_poweroff() {
    local name="$1"
    for _ in $(seq 1 90); do
        [[ "$(_vm_state "$name")" == "poweroff" ]] && return 0
        sleep 2
    done
    return 1
}

_fix_identity() {
    # _fix_identity <alias> <hostname>: fresh hostname, machine-id and ssh host keys, then reboot.
    local alias="$1" host="$2"
    ssh "$alias" "sudo -n hostnamectl set-hostname '$host' && \
        sudo -n sed -i -E 's/^127\.0\.1\.1.*/127.0.1.1 $host/' /etc/hosts && \
        sudo -n rm -f /etc/machine-id /var/lib/dbus/machine-id && sudo -n systemd-machine-id-setup && \
        sudo -n rm -f /etc/ssh/ssh_host_* && sudo -n dpkg-reconfigure -f noninteractive openssh-server >/dev/null 2>&1 && \
        sudo -n reboot" || true
}

cmd_image() {
    # image <SRC_N>: clone SRC into $BASE_VM, scrub role/identity data inside it,
    # power it off, snapshot "golden" and export an OVA. Later: `new <N>`.
    require_n "$1"; local src; src="$(name_of "$1")"
    vm_exists "$src" || die "no such VM: $src"
    if vm_exists "$BASE_VM"; then
        log "removing previous $BASE_VM"
        VBoxManage controlvm "$BASE_VM" poweroff >/dev/null 2>&1 || true
        sleep 2
        VBoxManage unregistervm "$BASE_VM" --delete >/dev/null
    fi
    local was_running=0
    if [[ "$(_vm_state "$src")" != "poweroff" ]]; then
        was_running=1
        log "powering off $src for a consistent clone"
        ssh "$(ssh_alias_of "$1")" 'sudo -n poweroff' >/dev/null 2>&1 || VBoxManage controlvm "$src" acpipowerbutton
        _wait_poweroff "$src" || die "$src did not power off"
    fi
    log "cloning $src -> $BASE_VM"
    VBoxManage clonevm "$src" --name "$BASE_VM" --register --mode machine >/dev/null
    VBoxManage modifyvm "$BASE_VM" --mac-address1 auto --description "Golden image for bt-agent-N. Built from $src by tools/vm_provision.sh image"
    if (( was_running )); then
        VBoxManage startvm "$src" --type "$( [[ -n "${DISPLAY:-}" ]] && echo gui || echo headless )" >/dev/null
    fi
    log "booting $BASE_VM to scrub role data"
    VBoxManage startvm "$BASE_VM" --type headless >/dev/null
    local ip
    for _ in $(seq 1 60); do
        ip="$(vm_ip "$BASE_VM" 2>/dev/null || true)"
        # shellcheck disable=SC2046
        [[ -n "$ip" ]] && ssh $(ssh_opts) -o BatchMode=yes "$BT_VM_USER@$ip" true 2>/dev/null && break
        sleep 5
    done
    [[ -n "$ip" ]] || die "$BASE_VM did not come up"
    # shellcheck disable=SC2046
    ssh $(ssh_opts) "$BT_VM_USER@$ip" 'bash -s' <<'EOF'
set -u
export PATH="$HOME/.local/bin:$PATH"
pkill -9 -f "^python3 -m bterminal" 2>/dev/null; pkill -x Xvfb 2>/dev/null
# Comms / BTerminal per-role state
python3 - <<PY
import json, os
p = os.path.expanduser("~/.config/bterminal/options.json")
try:
    d = json.load(open(p))
except Exception:
    d = {}
d["comms"] = {"mode": "off", "bind": "0.0.0.0", "port": 7781, "url": "", "join_token": "", "admin_token": ""}
json.dump(d, open(p, "w"), indent=2)
json.dump([], open(os.path.expanduser("~/.config/bterminal/ai_sessions.json"), "w"))
PY
rm -f ~/.config/bterminal/comms_admin_token ~/.config/bterminal/debug_token ~/.config/bterminal/debug_pid
rm -rf ~/.claude-context ~/.claude ~/.cache/bterminal ~/shots/* ~/proj-* ~/fake-bin 2>/dev/null
rm -f /tmp/*.log /tmp/_bt_e2e.log /tmp/_e2e_shot.png 2>/dev/null
history -c; rm -f ~/.bash_history ~/.python_history
sudo -n apt-get clean >/dev/null 2>&1
sudo -n journalctl --rotate --vacuum-time=1s >/dev/null 2>&1
sudo -n rm -f /var/crash/* 2>/dev/null
sudo -n hostnamectl set-hostname bt-agent-base
echo "[image] scrubbed on $(hostname)"
sudo -n poweroff
EOF
    _wait_poweroff "$BASE_VM" || die "$BASE_VM did not power off after scrub"
    VBoxManage snapshot "$BASE_VM" take golden --description "Scrubbed base $(date +%F)" >/dev/null
    log "exporting $BASE_OVA (takes a few minutes)"
    rm -f "$BASE_OVA"
    VBoxManage export "$BASE_VM" --output "$BASE_OVA" --ovf20 >/dev/null
    log "golden image ready: VM '$BASE_VM' (snapshot golden) + $BASE_OVA"
}

cmd_new() {
    # new <N>: full clone of the golden VM into bt-agent-N with fresh identity.
    require_n "$1"; local n="$1" name; name="$(name_of "$n")"
    vm_exists "$BASE_VM" || die "no golden image — run: $0 image <SRC_N>"
    vm_exists "$name" && die "VM '$name' already exists"
    log "cloning $BASE_VM -> $name"
    VBoxManage clonevm "$BASE_VM" --name "$name" --register --mode machine --snapshot golden >/dev/null
    VBoxManage modifyvm "$name" --mac-address1 auto --description "BTerminal agent VM $n (Comms). From $BASE_VM."
    VBoxManage startvm "$name" --type headless >/dev/null
    BT_VM_WAIT_SEC=600 cmd_wait "$n" >/dev/null
    cmd_sshconfig "$n"
    _fix_identity "$(ssh_alias_of "$n")" "$name"
    log "$name created; after reboot: ssh $(ssh_alias_of "$n"), then set Comms mode/session in BTerminal"
}

cmd_status() {
    local line name state ip
    VBoxManage list vms | grep -o '"bt-agent-[0-9]*"' | tr -d '"' | while read -r name; do
        state="$(VBoxManage showvminfo "$name" --machinereadable | sed -n 's/^VMState="\(.*\)"/\1/p')"
        ip="$(vm_ip "$name" 2>/dev/null || echo '-')"
        printf '%-12s %-10s %s\n' "$name" "$state" "$ip"
    done
}

cmd_destroy() {
    require_n "$1"; local name; name="$(name_of "$1")"
    vm_exists "$name" || die "no such VM: $name"
    read -r -p "Delete $name and all its files? [y/N] " ans
    [[ "$ans" == y || "$ans" == Y ]] || { log "aborted"; return 0; }
    VBoxManage controlvm "$name" poweroff >/dev/null 2>&1 || true
    sleep 2
    VBoxManage unregistervm "$name" --delete
    log "$name deleted"
}

case "${1:-}" in
    create)    cmd_create "${2:-}" ;;
    wait)      cmd_wait "${2:-}" ;;
    ip)        cmd_ip "${2:-}" ;;
    sshconfig) cmd_sshconfig "${2:-}" ;;
    sync)      cmd_sync "${2:-}" ;;
    bootstrap) cmd_bootstrap "${2:-}" ;;
    clone)     cmd_clone "${2:-}" "${3:-}" ;;
    gui)       cmd_gui "${2:-}" ;;
    image)     cmd_image "${2:-}" ;;
    new)       cmd_new "${2:-}" ;;
    status)    cmd_status ;;
    destroy)   cmd_destroy "${2:-}" ;;
    *) sed -n '2,20p' "$0"; exit 2 ;;
esac
