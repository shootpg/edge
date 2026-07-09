#!/bin/sh
set -eu

BOARD_HOST="${BOARD_HOST:-192.0.2.10}"
BOARD_USER="${BOARD_USER:-root}"
SSH_KNOWN_HOSTS="${SSH_KNOWN_HOSTS:-/tmp/2k0300-app-layer-known_hosts}"
LAN_IP="${LAN_IP:-192.0.2.1}"
LAN_NETMASK="${LAN_NETMASK:-255.255.255.0}"
LAN_DHCP_START="${LAN_DHCP_START:-100}"
LAN_DHCP_LIMIT="${LAN_DHCP_LIMIT:-150}"
LAN_DHCP_LEASETIME="${LAN_DHCP_LEASETIME:-12h}"
SSH_OPTS="-o UserKnownHostsFile=${SSH_KNOWN_HOSTS} -o StrictHostKeyChecking=no"

ssh ${SSH_OPTS} "${BOARD_USER}@${BOARD_HOST}" sh -s -- \
	"${LAN_IP}" "${LAN_NETMASK}" "${LAN_DHCP_START}" "${LAN_DHCP_LIMIT}" "${LAN_DHCP_LEASETIME}" <<'REMOTE'
set -eu

LAN_IP="$1"
LAN_NETMASK="$2"
LAN_DHCP_START="$3"
LAN_DHCP_LIMIT="$4"
LAN_DHCP_LEASETIME="$5"
TAG="app-router-nat-$(date +%Y%m%d-%H%M%S)"
BACKUP_DIR="/root/app-layer-backups/${TAG}"
DISABLED_HOTPLUG_DIR="/etc/hotplug.d/net.disabled/${TAG}"

mkdir -p "${BACKUP_DIR}" "${DISABLED_HOTPLUG_DIR}"
cp -a /etc/config/network /etc/config/dhcp /etc/config/firewall /etc/config/wireless "${BACKUP_DIR}/"
uci export network > "${BACKUP_DIR}/network.uci"
uci export dhcp > "${BACKUP_DIR}/dhcp.uci"
uci export firewall > "${BACKUP_DIR}/firewall.uci"
uci export wireless > "${BACKUP_DIR}/wireless.uci"
ip -br addr > "${BACKUP_DIR}/ip-before.txt" || true
bridge link > "${BACKUP_DIR}/bridge-before.txt" 2>/dev/null || true

for script in \
	/etc/hotplug.d/net/97-2k0300-v160-br-lan-create \
	/etc/hotplug.d/net/98-2k0300-v152-dumb-ap-bridge
do
	if [ -e "${script}" ]; then
		mv "${script}" "${DISABLED_HOTPLUG_DIR}/"
	fi
done

while uci -q get network.@device[0] >/dev/null; do
	uci -q delete network.@device[0] || break
done

uci -q batch <<EOF
set network.brlan=device
set network.brlan.name='br-lan'
set network.brlan.type='bridge'
set network.brlan.bridge_empty='1'
set network.lan=interface
set network.lan.device='br-lan'
set network.lan.proto='static'
set network.lan.ipaddr='${LAN_IP}'
set network.lan.netmask='${LAN_NETMASK}'
delete network.lan6
delete network.lan_rescue
set network.wan=interface
set network.wan.device='eth0'
set network.wan.proto='dhcp'
set network.wan6=interface
set network.wan6.device='eth0'
set network.wan6.proto='dhcpv6'
set wireless.default_radio0.network='lan'
commit network
commit wireless
EOF

uci -q batch <<EOF
set dhcp.lan=dhcp
set dhcp.lan.interface='lan'
set dhcp.lan.start='${LAN_DHCP_START}'
set dhcp.lan.limit='${LAN_DHCP_LIMIT}'
set dhcp.lan.leasetime='${LAN_DHCP_LEASETIME}'
set dhcp.lan.dhcpv4='server'
set dhcp.lan.dhcpv6='disabled'
set dhcp.lan.ra='disabled'
delete dhcp.lan.ignore
set dhcp.wan=dhcp
set dhcp.wan.interface='wan'
set dhcp.wan.ignore='1'
commit dhcp
EOF

uci -q batch <<'EOF'
set firewall.@zone[0].name='lan'
set firewall.@zone[0].network='lan'
set firewall.@zone[0].input='ACCEPT'
set firewall.@zone[0].output='ACCEPT'
set firewall.@zone[0].forward='ACCEPT'
set firewall.@zone[1].name='wan'
set firewall.@zone[1].network='wan wan6'
set firewall.@zone[1].input='REJECT'
set firewall.@zone[1].output='ACCEPT'
set firewall.@zone[1].forward='DROP'
set firewall.@zone[1].masq='1'
set firewall.@zone[1].mtu_fix='1'
set firewall.edge_dev_mgmt=rule
set firewall.edge_dev_mgmt.name='Allow-Edge-Dev-Mgmt-WAN'
set firewall.edge_dev_mgmt.src='wan'
set firewall.edge_dev_mgmt.proto='tcp'
set firewall.edge_dev_mgmt.dest_port='22 80 443'
set firewall.edge_dev_mgmt.target='ACCEPT'
set firewall.edge_dev_mgmt.family='ipv4'
commit firewall
EOF

cat > "${BACKUP_DIR}/README.txt" <<EOF
${TAG}

Switched app-layer development baseline from dumb AP bridge to router/NAT:
- WAN: eth0 DHCP
- LAN: WiFi/AP br-lan ${LAN_IP}/24
- DHCP: enabled on LAN, start ${LAN_DHCP_START}, limit ${LAN_DHCP_LIMIT}
- NAT: lan -> wan via firewall4 masquerade
- Dev management: WAN TCP ports 22/80/443 allowed so SSH/LuCI remain reachable from the upstream lab network

Moved dumb-AP hotplug helpers to:
${DISABLED_HOTPLUG_DIR}
EOF

sync
echo "${BACKUP_DIR}"

(
	sleep 2
	/etc/init.d/network restart
	/etc/init.d/dnsmasq restart
	/etc/init.d/odhcpd restart 2>/dev/null || true
	/etc/init.d/firewall restart
	wifi reload 2>/dev/null || true
) >/tmp/app-router-nat-apply.log 2>&1 &
REMOTE
