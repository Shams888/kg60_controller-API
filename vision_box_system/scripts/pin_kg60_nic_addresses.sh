#!/usr/bin/env bash
# Make the two KG60 host addresses survive a reboot, by fixing the layer that
# actually decides them: /etc/netplan.
#
# WHY THIS EXISTS. On this host NetworkManager is fed by netplan. Every NM
# profile is rendered to /etc/netplan/90-NM-<uuid>.yaml, and the keyfile NM
# reads lives in /run/NetworkManager/system-connections/ -- wiped and rebuilt
# from that yaml at every boot. Two consequences, both of which were hit here:
#
#   * `nmcli con mod ... connection.autoconnect no` does not stick. Netplan
#     re-applies the profile at boot and it can take the NIC back.
#   * `nmcli con delete` removes only the /run keyfile. The 90-NM-<uuid>.yaml
#     stays, so the profile REAPPEARS at the next boot with its old address.
#
# AND THE ONE THAT ACTUALLY BIT US: /etc/netplan/50-cloud-init.yaml pinned
# eno1np0 to 192.168.10.50/24 under `renderer: networkd` -- systemd-networkd,
# not NetworkManager at all. Nothing done with nmcli could ever hold, because
# netplan re-applied that file on every boot. cloud-init also regenerates the
# file, so it is removed AND cloud-init's network management is disabled.
#
# So instead of arguing with nmcli, this moves every competing netplan file out
# of the way and leaves ONE authoritative file that owns the KG60 NICs.
#
# Dry run (prints what it would do, changes nothing):
#     sudo bash scripts/pin_kg60_nic_addresses.sh
# Apply:
#     sudo bash scripts/pin_kg60_nic_addresses.sh --apply
#
# Competing files are MOVED to a timestamped backup directory, never deleted, so
# the change is reversible: move them back and reboot.
#
# This does NOT run `netplan apply` -- that reconfigures every interface and
# would bounce the nine camera NICs mid-run. Reboot when the line is idle, or
# run `sudo netplan apply` yourself.
set -euo pipefail

# "<nic>:<host address/prefix>:<NM profile name>" for each KG60 board. Must
# match ip: in config/kg60_vision_box.yaml (192.168.21.200) and
# config/kg60_plc.yaml (192.168.11.200) -- same subnet, different host octet.
KG60_LINKS="${KG60_LINKS:-eno1np0:192.168.21.50/24:kg60-1 eno2np1:192.168.11.50/24:kg60-2}"

NETPLAN_DIR="/etc/netplan"
OWN_FILE="${NETPLAN_DIR}/99-kg60-links.yaml"
BACKUP_DIR="/var/backups/kg60-netplan-$(date +%Y%m%d-%H%M%S)"
CLOUD_INIT_DROPIN="/etc/cloud/cloud.cfg.d/99-disable-network-config.cfg"

APPLY=0
for arg in "$@"; do
  case "${arg}" in
    --apply) APPLY=1 ;;
    *) echo "Unknown argument: ${arg}" >&2; exit 1 ;;
  esac
done

if [[ "${EUID}" -ne 0 ]]; then
  echo "Run with sudo." >&2
  exit 1
fi

run() {
  if [[ "${APPLY}" -eq 1 ]]; then
    "$@"
  else
    echo "    would run: $*"
  fi
}

kg60_nics=()
for link in ${KG60_LINKS}; do
  kg60_nics+=("${link%%:*}")
done

is_kg60_nic() {
  local n
  for n in "${kg60_nics[@]}"; do
    [[ "$1" == "${n}" ]] && return 0
  done
  return 1
}

# Every string a netplan file might use to name this NIC, one per line. The
# kernel name is NOT enough: these cards carry an altname (eno1np0 is also
# enp3s0f0np0) and an older NM profile can be pinned to that instead, which is
# how two files silently claimed the same NIC without both mentioning "eno1np0".
# `ethtool -P` is the permanent MAC, which differs from the current one whenever
# anything has overridden it.
nic_tokens() {
  local nic="$1" mac perm alt
  echo "${nic}"
  ip -o link show "${nic}" 2>/dev/null \
    | grep -o 'altname [A-Za-z0-9_.:-]*' | awk '{print $2}'
  mac="$(cat "/sys/class/net/${nic}/address" 2>/dev/null || true)"
  [[ -n "${mac}" ]] && echo "${mac}"
  if command -v ethtool >/dev/null 2>&1; then
    perm="$(ethtool -P "${nic}" 2>/dev/null | awk '{print $NF}' || true)"
    if [[ -n "${perm}" && "${perm}" != "00:00:00:00:00:00" && "${perm}" != "${mac}" ]]; then
      echo "${perm}"
    fi
  fi
}

# ERE alternation of the tokens above, anchored so a token cannot match inside a
# longer name (eno1np0 must not match eno1np01).
nic_regex() {
  local nic="$1" alt
  alt="$(nic_tokens "${nic}" | sed 's/[.[\*^$()+?{|]/\\&/g' | paste -sd'|' -)"
  printf '(^|[^[:alnum:]_-])(%s)([^[:alnum:]_-]|$)' "${alt}"
}

# Every other physical NIC on the box. A netplan file that mentions one of these
# is configuring something else (a camera NIC, wifi) and is left alone.
other_nics=()
for path in /sys/class/net/*; do
  nic="$(basename "${path}")"
  [[ -e "${path}/device" ]] || continue
  is_kg60_nic "${nic}" && continue
  other_nics+=("${nic}")
done

# The device ids a netplan file declares, across every device type. Used to be
# sure a file configures nothing but KG60 NICs before it is moved aside.
netplan_ids() {
  /usr/bin/python3 - "$1" <<'PYEOF' 2>/dev/null
import sys, yaml
try:
    with open(sys.argv[1]) as fh:
        doc = yaml.safe_load(fh) or {}
except Exception:
    sys.exit(1)
net = (doc or {}).get("network") or {}
if not isinstance(net, dict):
    sys.exit(1)
for kind in ("ethernets", "vlans", "bonds", "bridges", "wifis", "tunnels", "modems"):
    section = net.get(kind) or {}
    if isinstance(section, dict):
        for name in section:
            print(name)
PYEOF
}

echo "KG60 NICs:  ${kg60_nics[*]}"
echo "Other NICs: ${other_nics[*]}"
echo

for link in ${KG60_LINKS}; do
  nic="${link%%:*}"
  if [[ ! -e "/sys/class/net/${nic}" ]]; then
    echo "ERROR: ${nic} does not exist on this host. Check KG60_LINKS." >&2
    exit 1
  fi
done

echo "=== 1. netplan files that claim a KG60 NIC ==="
declare -a to_move=()
for f in "${NETPLAN_DIR}"/*.yaml; do
  [[ -e "${f}" ]] || continue
  [[ "${f}" == "${OWN_FILE}" ]] && continue

  claims=""
  for link in ${KG60_LINKS}; do
    nic="${link%%:*}"
    if grep -qiE "$(nic_regex "${nic}")" "${f}"; then
      claims="${claims} ${nic}"
    fi
  done
  [[ -n "${claims}" ]] || continue

  # Refuse to move a file that also configures a camera or wifi NIC.
  foreign=""
  for nic in "${other_nics[@]}"; do
    if grep -qiE "$(nic_regex "${nic}")" "${f}"; then
      foreign="${foreign} ${nic}"
    fi
  done
  if [[ -n "${foreign}" ]]; then
    echo "  SKIP $(basename "${f}") -- claims${claims} but also${foreign}; edit by hand"
    continue
  fi

  # Only move a file whose every declared device is a KG60 NIC. This is what
  # lets 50-cloud-init.yaml be moved when it holds nothing but eno1np0, while
  # still refusing to touch a file that carries unrelated config.
  if ! ids="$(netplan_ids "${f}")"; then
    echo "  SKIP $(basename "${f}") -- claims${claims} but will not parse; check by hand"
    continue
  fi
  extra=""
  while read -r id; do
    [[ -n "${id}" ]] || continue
    is_kg60_nic "${id}" || extra="${extra} ${id}"
  done <<< "${ids}"
  if [[ -n "${extra}" ]]; then
    echo "  SKIP $(basename "${f}") -- claims${claims} but also declares${extra}; edit by hand"
    continue
  fi

  echo "  move $(basename "${f}") -- claims${claims}, declares only KG60 NICs"
  to_move+=("${f}")
done
[[ ${#to_move[@]} -gt 0 ]] || echo "  (none)"

# A NIC that several NM profiles claim, yet no netplan file mentions, means the
# scan is blind to however those files name it -- exactly the failure this
# script exists to fix. Say so instead of reporting a clean run.
for link in ${KG60_LINKS}; do
  nic="${link%%:*}"
  n_profiles=0
  while read -r u; do
    [[ -n "${u}" ]] || continue
    [[ "$(nmcli -g connection.interface-name con show uuid "${u}" 2>/dev/null)" == "${nic}" ]] \
      && n_profiles=$(( n_profiles + 1 ))
  done < <(nmcli -g UUID con show 2>/dev/null || true)
  n_files=0
  for f in "${to_move[@]-}"; do
    [[ -n "${f}" ]] || continue
    grep -qiE "$(nic_regex "${nic}")" "${f}" && n_files=$(( n_files + 1 ))
  done
  if [[ "${n_profiles}" -gt 1 && "${n_files}" -eq 0 ]]; then
    echo
    echo "  WARNING: ${n_profiles} NetworkManager profiles claim ${nic}, but no netplan"
    echo "           file here was matched for it. They will come back at the next boot."
    echo "           Tokens searched: $(nic_tokens "${nic}" | paste -sd' ' -)"
    echo "           Find the real files with:"
    echo "             sudo grep -l -iE '$(nic_regex "${nic}")' /etc/netplan/*.yaml"
  fi
done

echo
echo "=== 2. back up and move them out of ${NETPLAN_DIR} ==="
if [[ ${#to_move[@]} -gt 0 ]]; then
  run mkdir -p "${BACKUP_DIR}"
  for f in "${to_move[@]}"; do
    echo "  ${f} -> ${BACKUP_DIR}/"
    run mv "${f}" "${BACKUP_DIR}/"
  done
  echo "  restore with: sudo mv ${BACKUP_DIR}/*.yaml ${NETPLAN_DIR}/ && sudo netplan apply"

  # cloud-init rewrites its netplan file on boot, so moving it is not enough.
  moved_cloud_init=0
  for f in "${to_move[@]}"; do
    [[ "$(basename "${f}")" == 50-cloud-init.yaml ]] && moved_cloud_init=1
  done
  if [[ "${moved_cloud_init}" -eq 1 ]]; then
    echo
    echo "  50-cloud-init.yaml was moved; disabling cloud-init network management"
    echo "  so it is not regenerated: ${CLOUD_INIT_DROPIN}"
    if [[ "${APPLY}" -eq 1 ]]; then
      mkdir -p "$(dirname "${CLOUD_INIT_DROPIN}")"
      printf 'network: {config: disabled}\n' > "${CLOUD_INIT_DROPIN}"
      chmod 644 "${CLOUD_INIT_DROPIN}"
      echo "  written"
    else
      echo "    would write: ${CLOUD_INIT_DROPIN}  ->  network: {config: disabled}"
    fi
  fi
else
  echo "  nothing to move"
fi

echo
echo "=== 3. write ${OWN_FILE} ==="
tmp="$(mktemp)"
{
  echo "# Managed by scripts/pin_kg60_nic_addresses.sh -- do not edit by hand."
  echo "#"
  echo "# The single owner of the KG60 host addresses. Anything else in this"
  echo "# directory that claims these NICs was moved aside; see /var/backups/."
  echo "network:"
  echo "  version: 2"
  echo "  renderer: NetworkManager"
  echo "  ethernets:"
  for link in ${KG60_LINKS}; do
    nic="${link%%:*}"
    rest="${link#*:}"
    host_cidr="${rest%%:*}"
    con_name="${rest##*:}"
    mac="$(cat "/sys/class/net/${nic}/address")"
    echo "    ${nic}:"
    echo "      match:"
    echo "        macaddress: \"${mac}\""
    echo "      set-name: \"${nic}\""
    echo "      dhcp4: false"
    echo "      dhcp6: false"
    echo "      link-local: []"
    echo "      addresses: [\"${host_cidr}\"]"
    echo "      networkmanager:"
    echo "        name: \"${con_name}\""
    echo "        passthrough:"
    echo "          connection.autoconnect: \"true\""
    echo "          connection.autoconnect-priority: \"100\""
    echo "          ipv4.never-default: \"true\""
    echo "          ipv6.method: \"ignore\""
  done
} > "${tmp}"

echo "--- proposed ${OWN_FILE} ---"
sed 's/^/  /' "${tmp}"
echo "--- end ---"

if [[ "${APPLY}" -eq 1 ]]; then
  install -m 600 -o root -g root "${tmp}" "${OWN_FILE}"
  echo "  written, mode 600"
else
  echo "    would write: ${OWN_FILE} (mode 600)"
fi
rm -f "${tmp}"

echo
echo "=== 4. validate ==="
if [[ "${APPLY}" -eq 1 ]]; then
  if netplan generate; then
    echo "  netplan generate OK"
  else
    echo "  netplan generate FAILED -- restore from ${BACKUP_DIR} before rebooting" >&2
    exit 1
  fi
else
  echo "  (dry run; netplan generate not run)"
fi

echo
if [[ "${APPLY}" -eq 1 ]]; then
  cat <<'NOTE'
Applied. NOT activated yet -- `netplan apply` would bounce every camera NIC.

When the line is idle, either reboot or run:
    sudo netplan apply

Then confirm:
    ip -4 -o addr show dev eno1np0    # expect only the address above
    ip -4 -o addr show dev eno2np1
    nmcli -t -f NAME,UUID,DEVICE,ACTIVE con show | grep kg60
NOTE
else
  echo "Dry run only. Re-run with --apply to make the changes."
fi
