#!/usr/bin/env bash
# Tries the installer on a clean, throwaway virtual machine:
#
#   scripts/vm-test.sh [--keep] [--with PACKAGE]... IMAGE SCENARIO
#
#   IMAGE      ubuntu-24.04, ubuntu-26.04, debian-12 or debian-13 (amd64)
#   SCENARIO   a scenario of scripts/vm_test_driver.py, such as install
#   --keep     leaves the machine running at the end, and says how to enter and stop it
#   --with     first installs a system package that this image lacks and other computers may have
#
# The machine is made from the distribution's official cloud image, compared with its published
# checksum, and installs the commit that is checked out here. That needs no public release: the script
# makes one in a scratch copy, as version 0.4.0, and puts it in the machine. The rest (system packages,
# Python libraries) comes from the internet.
#
# The machine cannot reach this computer or its local network: QEMU runs in a network namespace of its
# own, made by pasta, with a filter. No step here needs sudo or changes this computer.
#
# Everything is kept in VM_TEST_DIR (/media/storage/teamai-vm); the results of a run are in its folder
# runs/. The machine's disk is deleted at the end. Run at most two at a time: each takes 4 GB of memory.
#
# Needs qemu-system-x86, qemu-utils, cloud-image-utils, passt, nftables, openssl, and Node for the release.
set -euo pipefail

STORE="${VM_TEST_DIR:-/media/storage/teamai-vm}"
VERSION=0.4.0
MEMORY_MB=4096 PROCESSORS=4 DISK=20G
RELEASE_HOST=release.test # only the machine knows it: its own loopback
FETCH=(curl -fsSL --proto '=https' --proto-redir '=https' --retry 3)

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(dirname "$HERE")"

say() { printf '== %s\n' "$*"; }
die() { printf 'vm-test: %s\n' "$*" >&2; exit 1; }
usage() { sed -n '2,/^set -/{/^set -/d;s/^# \{0,1\}//;p}' "${BASH_SOURCE[0]}"; }

# --- the image ---

# Sets BASE to the image file, after comparing it with the checksum its publisher shows now.
get_image() {
  local folder file tool sums sum
  case "$1" in
    ubuntu-24.04 | ubuntu-26.04)
      folder="https://cloud-images.ubuntu.com/releases/${1#ubuntu-}/release"
      file="$1-server-cloudimg-amd64.img" tool=sha256sum sums=SHA256SUMS ;;
    debian-12) folder=https://cloud.debian.org/images/cloud/bookworm/latest file=debian-12-generic-amd64.qcow2 tool=sha512sum sums=SHA512SUMS ;;
    debian-13) folder=https://cloud.debian.org/images/cloud/trixie/latest file=debian-13-generic-amd64.qcow2 tool=sha512sum sums=SHA512SUMS ;;
    *) die "unknown image: $1" ;;
  esac
  sum="$("${FETCH[@]}" "$folder/$sums" | awk -v file="$file" '{ sub(/^\*/, "", $2) } $2 == file { print $1 }')"
  [[ "$sum" =~ ^[0-9a-f]{64,128}$ ]] || die "no published checksum for $file"
  BASE="$STORE/images/$1-${sum:0:12}.qcow2"
  if [ ! -f "$BASE" ]; then
    say "Downloading $folder/$file"
    "${FETCH[@]}" -C - -o "$BASE.part" "$folder/$file" # goes on where an earlier try stopped
    mv -- "$BASE.part" "$BASE"
  fi
  if ! printf '%s  %s\n' "$sum" "$BASE" | "$tool" -c --status -; then
    rm -f -- "$BASE"
    die "$file does not match its published checksum, so it was deleted"
  fi
  say "Image $file matches $folder/$sums (${sum:0:16}...)"
}

# --- the release ---

# Sets RELEASE to a folder with what GitHub and the site would serve for version 0.4.0 of this commit.
make_release() {
  local commit work served
  commit="$(git -C "$REPO" rev-parse HEAD)"
  RELEASE="$STORE/release/${commit:0:12}"
  if [ -f "$RELEASE/done" ]; then say "Release of ${commit:0:12}, made earlier"; return 0; fi
  say "Making a release of ${commit:0:12} in a scratch copy"
  work="$RELEASE.work"
  rm -rf -- "$RELEASE" "$work"
  mkdir -p "$RELEASE"
  git clone -q --no-hardlinks "$REPO" "$work"
  git -C "$work" checkout -q --detach "$commit"
  git -C "$work" tag -l | xargs -r git -C "$work" tag -d >/dev/null
  sed -i "s/^version = \".*\"\$/version = \"$VERSION\"/" "$work/backend/pyproject.toml"
  sed -i "0,/^  \"version\": \".*\"/s//  \"version\": \"$VERSION\"/" "$work/frontend/package.json"
  local as=(git -C "$work" -c user.name=tester -c user.email=tester@example.com -c commit.gpgsign=false -c tag.gpgsign=false)
  if ! git -C "$work" diff --quiet; then "${as[@]}" commit -qam "scratch: version $VERSION"; fi
  "${as[@]}" tag -am "scratch" "v$VERSION"
  "$work/scripts/build-release.sh" "$VERSION" >"$RELEASE/build.log" 2>&1 ||
    die "the release could not be built: $RELEASE/build.log"

  # The program's folder on the web server is the version, as in GitHub's download addresses.
  served="$RELEASE/served"
  mkdir -p "$served/v$VERSION"
  mv -- "$work"/dist-release/teamai-frontend-* "$served/v$VERSION/"
  git clone -q --bare --depth 1 --branch "v$VERSION" "file://$work" "$RELEASE/team-ai.git" 2>/dev/null
  # Only the two addresses of the web pages change; git's is turned to the local copy by insteadOf.
  sed "s|\"\$SOURCE/releases/download/|\"https://$RELEASE_HOST:8443/|" "$work/scripts/install.sh" >"$served/teamai.sh"
  diff -u "$work/scripts/install.sh" "$served/teamai.sh" >"$RELEASE/install.sh.diff" || true
  [ "$(grep -c '^+[^+]' "$RELEASE/install.sh.diff")" = 2 ] || die "install.sh no longer has the two addresses this expects"
  openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj "/CN=$RELEASE_HOST" -addext "subjectAltName=DNS:$RELEASE_HOST" \
    -keyout "$RELEASE/key.pem" -out "$RELEASE/cert.pem" 2>/dev/null
  rm -rf -- "$work"
  touch "$RELEASE/done"
}

# --- the machine ---

free_port() { python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])'; }

write_seed() {
  local password="$RUN/password" # of this machine only
  openssl rand -hex 12 >"$password"
  ssh-keygen -q -t ed25519 -N "" -C vm-test -f "$RUN/key"
  cat >"$RUN/user-data" <<EOF
#cloud-config
hostname: clean
disable_root: false
ssh_pwauth: false
users:
  - name: root
    ssh_authorized_keys: ["$(cat "$RUN/key.pub")"]
  - name: tester
    groups: [sudo]
    shell: /bin/bash
    lock_passwd: false
    passwd: "$(openssl passwd -6 -in "$password")"
    ssh_authorized_keys: ["$(cat "$RUN/key.pub")"]
EOF
  cloud-localds "$RUN/seed.iso" "$RUN/user-data"
}

# QEMU's user network hands the machine's connections to the network namespace it runs in. There,
# loopback is empty, and the filter drops what goes to private, link-local and Tailscale addresses, such
# as this computer's own. Name lookups go to 10.77.0.1, where pasta passes them on.
IN_NAMESPACE='
set -euo pipefail
nft -f - <<RULES
table inet fence {
  chain out {
    type filter hook output priority 0; policy accept;
    oifname "lo" accept
    ip daddr 10.77.0.1 udp dport 53 accept
    ip daddr 10.77.0.1 tcp dport 53 accept
    ip daddr { 0.0.0.0/8, 10.0.0.0/8, 100.64.0.0/10, 169.254.0.0/16, 172.16.0.0/12, 192.168.0.0/16, 224.0.0.0/3 } counter reject
    meta nfproto ipv6 counter reject
  }
}
RULES
mount --bind "$RUN/resolv.conf" "$(readlink -f /etc/resolv.conf)"
exec qemu-system-x86_64 -name teamai-vm-test -enable-kvm -cpu host -smp "$PROCESSORS" -m "$MEMORY_MB" \
  -drive "file=$RUN/disk.qcow2,if=virtio,discard=unmap" -drive "file=$RUN/seed.iso,if=virtio,format=raw,readonly=on" \
  -netdev "user,id=net,ipv6=off,hostfwd=tcp:127.0.0.1:$PORT-:22" -device virtio-net-pci,netdev=net \
  -device virtio-rng-pci -display none -monitor none -serial "file:$RUN/serial.log"
'

start_machine() {
  local dns
  qemu-img create -q -f qcow2 -F qcow2 -b "$BASE" "$RUN/disk.qcow2" "$DISK"
  write_seed
  printf 'nameserver 10.77.0.1\n' >"$RUN/resolv.conf"
  dns="$(awk '$1 == "nameserver" && $2 ~ /^[0-9.]+$/ { print $2; exit }' /etc/resolv.conf)"
  [ -n "$dns" ] || die "this computer has no IPv4 name server in /etc/resolv.conf"
  PORT="$(free_port)"
  export RUN PORT PROCESSORS MEMORY_MB
  # Its own process group, so that cleaning up ends pasta and QEMU together and nothing else.
  setsid pasta --foreground --quiet --ipv4-only --config-net --no-map-gw --host-lo-to-ns-lo \
    --address 10.77.0.2 --netmask 24 --gateway 10.77.0.1 --dns-forward 10.77.0.1 --dns-host "$dns" \
    --tcp-ports "127.0.0.1/$PORT" --udp-ports none --tcp-ns none --udp-ns none \
    -- bash -c "$IN_NAMESPACE" >"$RUN/machine.log" 2>&1 </dev/null &
  MACHINE=$!
  say "Machine started: process $MACHINE, SSH on 127.0.0.1:$PORT"
}

ssh_options() {
  printf '%s\n' -i "$RUN/key" -o IdentitiesOnly=yes -o IdentityAgent=none -o StrictHostKeyChecking=accept-new \
    -o "UserKnownHostsFile=$RUN/known_hosts" -o LogLevel=ERROR -o ConnectTimeout=5 -o ServerAliveInterval=15
}

as_root() { ssh -F none "${OPTIONS[@]}" -p "$PORT" -o BatchMode=yes root@127.0.0.1 "$@"; }

wait_for_machine() {
  local tries
  mapfile -t OPTIONS < <(ssh_options)
  for ((tries = 0; tries < 90; tries++)); do
    kill -0 "$MACHINE" 2>/dev/null || die "the machine stopped: $RUN/machine.log"
    if as_root true 2>/dev/null; then
      as_root 'cloud-init status --wait' >"$RUN/cloud-init.txt" 2>&1 || true # 2 = done, with warnings
      grep -q 'status: done' "$RUN/cloud-init.txt" || die "cloud-init failed: $RUN/cloud-init.txt"
      return 0
    fi
    sleep 2
  done
  die "the machine did not answer: $RUN/serial.log"
}

# Stops the run when the machine can reach a service of this computer, by any of its addresses.
check_fence() {
  local port answer=""
  for port in 7440 7390; do
    if (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then answer="$answer $port"; fi
  done
  if [ "$answer" = " 7440 7390" ]; then
    say "Listening on this computer now, to compare with:$answer"
  else
    say "Listening on this computer now, to compare with:${answer:- nothing}. For a port that is not in this list,
   'not reachable' in fence.txt proves nothing: start something on it here for a real comparison."
  fi
  as_root bash -s >"$RUN/fence.txt" <<EOF
for address in 10.0.2.2 $(hostname -I | tr ' ' '\n' | grep -v : | xargs); do
  for port in 7440 7390; do
    if timeout 5 bash -c "exec 3<>/dev/tcp/\$address/\$port" 2>/dev/null; then echo "\$address:\$port ANSWERS"
    else echo "\$address:\$port not reachable"; fi &
  done
done
wait
EOF
  [ "$(grep -c 'not reachable' "$RUN/fence.txt")" -ge 2 ] && ! grep -q ANSWERS "$RUN/fence.txt" ||
    die "the machine reaches a service of this computer: $RUN/fence.txt"
  as_root 'curl -fsS -o /dev/null https://pypi.org/ || python3 -c "import urllib.request as u; u.urlopen(\"https://pypi.org/\")"' ||
    die "the machine does not reach the internet"
  say "The machine reaches the internet, but none of this computer's addresses ($RUN/fence.txt)"
}

# The release goes in the machine, served by the machine itself over HTTPS.
give_release() {
  tar -C "$RELEASE" -c served team-ai.git cert.pem key.pem | as_root 'mkdir -p /srv/release && tar -x --no-same-owner -C /srv/release'
  as_root bash -s <<EOF
set -euo pipefail
echo "127.0.0.1 $RELEASE_HOST" >>/etc/hosts
install -m 644 /srv/release/cert.pem /usr/local/share/ca-certificates/vm-test.crt
update-ca-certificates >/dev/null 2>&1
chown -R tester: /srv/release/team-ai.git
chmod 600 /srv/release/key.pem
cat >/srv/release/serve.py <<'PY'
import functools, http.server, ssl
handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory="/srv/release/served")
server = http.server.ThreadingHTTPServer(("127.0.0.1", 8443), handler)
context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain("/srv/release/cert.pem", "/srv/release/key.pem")
server.socket = context.wrap_socket(server.socket, server_side=True)
server.serve_forever()
PY
cat >/etc/systemd/system/vm-test-release.service <<'UNIT'
[Service]
ExecStart=/usr/bin/python3 /srv/release/serve.py
[Install]
WantedBy=multi-user.target
UNIT
systemctl enable -q --now vm-test-release
printf '[url "file:///srv/release/team-ai.git"]\n\tinsteadOf = https://github.com/antoniobruchidev/team-ai.git\n' >/home/tester/.gitconfig
chown tester: /home/tester/.gitconfig
EOF
}

clean_up() {
  local status=$?
  trap - EXIT
  trap '' INT TERM HUP
  if [ -n "${MACHINE:-}" ]; then
    if [ "$KEEP" = yes ] && kill -0 "$MACHINE" 2>/dev/null; then
      say "The machine is still running. To enter it (root also works; tester's password is in $RUN/password):"
      printf '  ssh -F none -i %s -o UserKnownHostsFile=%s -p %s tester@127.0.0.1\n' "$RUN/key" "$RUN/known_hosts" "$PORT"
      say "To stop and delete it: kill -- -$MACHINE; rm -f $RUN/{disk.qcow2,seed.iso,key,password}"
      exit "$status"
    fi
    kill -- "-$MACHINE" 2>/dev/null || true
    wait "$MACHINE" 2>/dev/null || true
  fi
  if [ -n "${RUN:-}" ]; then
    rm -f -- "$RUN"/{disk.qcow2,seed.iso,user-data,key,key.pub,known_hosts,password,resolv.conf}
    say "The machine is gone. Results: $RUN"
  fi
  exit "$status"
}

main() {
  KEEP=no
  local extra=()
  while :; do
    case "${1:-}" in
      --keep) KEEP=yes; shift ;;
      --with) [ $# -ge 2 ] || die "--with needs a package"; extra+=("$2"); shift 2 ;;
      *) break ;;
    esac
  done
  if [ $# -ne 2 ]; then usage >&2; exit 2; fi
  local tool image="$1" scenario="$2"
  for tool in qemu-system-x86_64 qemu-img cloud-localds pasta nft openssl; do
    command -v "$tool" >/dev/null || die "$tool is missing; see the top of this script"
  done
  python3 "$HERE/vm_test_driver.py" --check "$scenario" || exit 2
  mkdir -p "$STORE"/{images,release,runs,tmp}
  export TMPDIR="$STORE/tmp"

  exec 8>"$STORE/lock" # two runs at once make the image and the release once
  flock 8
  get_image "$image"
  make_release
  exec 8>&-

  RUN="$(mktemp -d "$STORE/runs/$(date +%m%d-%H%M%S)-$image-$scenario.XXXX")"
  trap clean_up EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM HUP
  start_machine
  wait_for_machine
  check_fence
  if [ ${#extra[@]} -gt 0 ]; then
    say "Not a clean machine: installing ${extra[*]} first"
    as_root "apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y ${extra[*]@Q}" >"$RUN/with.txt" 2>&1 ||
      die "the extra packages could not be installed: $RUN/with.txt"
    echo "NOT A CLEAN MACHINE: installed first: ${extra[*]}" >>"$RUN/checks.txt"
  fi
  give_release
  ssh_options >"$RUN/ssh_options"
  python3 "$HERE/vm_test_driver.py" "$scenario" --image "$image" --run "$RUN" --port "$PORT" \
    --url "https://$RELEASE_HOST:8443/teamai.sh"
}

main "$@"