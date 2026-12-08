#!/bin/sh
# The sandbox network for Sibyl's computer mode: containers get the internet and nothing local.
#   sh sandbox-net.sh up     create the docker network and the firewall rules (safe to repeat)
#   sh sandbox-net.sh down   remove the rules
#   sh sandbox-net.sh test   prove it: a container must NOT reach this machine's gateway or LAN address
# Needs root, docker and iptables. Sibyl itself repeats the test (a real connection attempt) before it starts any container.
#
# VPN egress (optional): with SIBYL_EGRESS=wg0 every packet from the sandbox (and from Sibyl's own
# fetches, which bind to SIBYL_EGRESS_ADDR) leaves through that WireGuard tunnel, so a page only ever
# sees the far end's address. The kill switch lives here, not in the tunnel's config: route table 78
# keeps a blackhole default and the firewall refuses any other way out, so a tunnel that is down
# means no internet, never the home address. The tunnel only adds "default dev wg0 table 78".
set -eu
EGRESS=${SIBYL_EGRESS:-}
EGRESS_ADDR=${SIBYL_EGRESS_ADDR:-}
TABLE=78
NET=sibyl-sandbox
BR=sibyl-sbx
SUBNET=172.30.77.0/24
BLOCK="0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16 172.16.0.0/12 192.0.0.0/24 192.168.0.0/16 198.18.0.0/15 224.0.0.0/4 240.0.0.0/4"

rules() {  # $1 = -C (check) / -I (insert) / -D (delete)
  op=$1
  for r in $BLOCK; do
    iptables $op DOCKER-USER -i $BR -d $r -j REJECT 2>/dev/null || return 1   # leaving for a private range
  done
  iptables $op DOCKER-USER -i $BR -o $BR -j DROP 2>/dev/null || return 1      # containers don't talk to each other
  iptables $op INPUT -i $BR -j REJECT 2>/dev/null || return 1                 # nor to this machine itself (Sibyl's web UI, other bots)
  if [ -n "$EGRESS" ]; then
    iptables $op DOCKER-USER -i $BR ! -o $EGRESS -j REJECT 2>/dev/null || return 1   # the tunnel is the only way out
    # TCP segments must fit the tunnel both ways (Chromium's big TLS hello hung every page without the -i one)
    iptables -t mangle $op FORWARD -o $EGRESS -p tcp --tcp-flags SYN,RST SYN -j TCPMSS --set-mss 1360 2>/dev/null || return 1
    iptables -t mangle $op FORWARD -i $EGRESS -p tcp --tcp-flags SYN,RST SYN -j TCPMSS --set-mss 1360 2>/dev/null || return 1
  fi
}

routes_up() {
  [ -n "$EGRESS" ] || return 0
  ip route replace blackhole default table $TABLE metric 32000
  ip rule show | grep -q "from $SUBNET lookup $TABLE" || ip rule add from $SUBNET lookup $TABLE pref 100
  if [ -n "$EGRESS_ADDR" ]; then
    ip rule show | grep -q "from $EGRESS_ADDR lookup $TABLE" || ip rule add from $EGRESS_ADDR lookup $TABLE pref 101
  fi
}

routes_down() {
  while ip rule del from $SUBNET lookup $TABLE 2>/dev/null; do :; done
  [ -z "$EGRESS_ADDR" ] || while ip rule del from $EGRESS_ADDR lookup $TABLE 2>/dev/null; do :; done
  ip route flush table $TABLE 2>/dev/null || true
}

case "${1:-up}" in
  up)
    docker network inspect $NET >/dev/null 2>&1 || docker network create --driver bridge --subnet $SUBNET \
      -o com.docker.network.bridge.name=$BR -o com.docker.network.bridge.enable_icc=false $NET
    iptables -N DOCKER-USER 2>/dev/null || true
    # the subnet is inside 172.16.0.0/12, so the 172.16 rule also covers the gateway
    while ! rules -C; do rules -I || { echo "iptables failed (in an LXC container it needs nesting, and the iptables modules loaded on the host)"; exit 1; }; done
    routes_up
    echo "sandbox network is up${EGRESS:+ (internet only through $EGRESS)}"; ;;
  down) while rules -C; do rules -D; done; routes_down; docker network rm $NET 2>/dev/null || true ;;
  test)
    gw=$(docker network inspect $NET --format '{{(index .IPAM.Config 0).Gateway}}')
    lan=$(ip -4 route get 203.0.113.1 | sed -n 's/.* src \([0-9.]*\).*/\1/p')
    python3 -m http.server 18710 --bind 0.0.0.0 >/dev/null 2>&1 & srv=$!
    sleep 1; bad=0
    for host in $gw $lan 192.168.1.1; do
      if docker run --rm --network $NET --user 1000:1000 --cap-drop ALL sibyl-sandbox bash -c "timeout 4 bash -c 'echo > /dev/tcp/$host/18710'" 2>/dev/null; then
        echo "FAIL: a container reached $host"; bad=1
      else echo "ok: $host is blocked"; fi
    done
    docker run --rm --network $NET --user 1000:1000 --cap-drop ALL sibyl-sandbox curl -fsS -m 8 -o /dev/null https://example.com && echo "ok: the internet works" || { echo "FAIL: no internet"; bad=1; }
    kill $srv; exit $bad ;;
  *) echo "usage: $0 up|down|test"; exit 2 ;;
esac
