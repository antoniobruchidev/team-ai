#!/usr/bin/env bash
# Tries the installer on a clean, throwaway virtual machine:
#
#   scripts/vm-test.sh [--keep] [--downloads] [--with PACKAGE]... IMAGE SCENARIO...
#
#   IMAGE      ubuntu-24.04, ubuntu-26.04, debian-12 or debian-13 (amd64)
#   SCENARIO   one or more scenarios of scripts/vm_test_driver.py, such as install; they follow each other on
#              the same machine
#   --keep     leaves the machine running at the end, and says how to enter and stop it
#   --downloads  gives the machine what pip and apt downloaded in an earlier run with this option and image, for a
#              slow line. Both still compare it with their checksums. Such a machine is not clean
#   --with     first installs a system package that this image lacks and other computers may have
#
# The machine is made from the distribution's official cloud image, compared with its published
# checksum, and installs the commit that is checked out here. That needs no public release: the script
# makes them in a scratch copy and puts them in the machine: this commit as version 0.4.0, the same with a few
# changes as 0.4.1, and as 0.4.2 one that spoils its data and does not start. The rest (system packages, Python
# libraries) comes from the internet.
#
# The machine cannot reach this computer or its local network: QEMU runs in a network namespace of its
# own, made by pasta, with a filter. No step here needs sudo or changes this computer.
#
# VM_TEST_OUTBOUND="INTERFACE ADDRESS", such as "wlan9 192.0.2.7", sends the machine's connections and the
# image's download out through that interface of this computer, from that address of its own, when it has a
# faster one than the default. The filter is the same.
#
# Everything is kept in VM_TEST_DIR (/media/storage/teamai-vm); the results of a run are in its folder
# runs/. The machine's disk is deleted at the end. Each run takes 4 GB of memory.
#
# Needs qemu-system-x86, qemu-utils, cloud-image-utils, passt, nftables, openssl, and Node for the release.
set -euo pipefail

STORE="${VM_TEST_DIR:-/media/storage/teamai-vm}"
VERSION=0.4.0 NEWER=0.4.1 BROKEN=0.4.2
MEMORY_MB=4096 PROCESSORS=4 DISK=20G
RELEASE_HOST=release.test # only the machine knows it: its own loopback
FETCH=(curl -fsSL --proto '=https' --proto-redir '=https' --retry 3)
OUTBOUND=() # for pasta
if [ -n "${VM_TEST_OUTBOUND:-}" ]; then
  read -r interface address <<<"$VM_TEST_OUTBOUND"
  OUTBOUND=(--outbound-if4 "$interface" --outbound "$address")
  FETCH+=(--interface "ifhost!$interface!$address")
fi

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

# In the scratch copy: names VERSION in the three places that do, and makes the commit and its tag.
commit_version() { # commit_version WORK VERSION
  local as=(git -C "$1" -c user.name=tester -c user.email=tester@example.com -c commit.gpgsign=false -c tag.gpgsign=false)
  sed -i "s/^VERSION=\".*\"\$/VERSION=\"$2\"/" "$1/scripts/install.sh"
  sed -i "s/^version = \".*\"\$/version = \"$2\"/" "$1/backend/pyproject.toml"
  sed -i "0,/^  \"version\": \".*\"/s//  \"version\": \"$2\"/" "$1/frontend/package.json"
  if ! git -C "$1" diff --quiet; then "${as[@]}" commit -qam "scratch: version $2"; fi
  "${as[@]}" tag -am "scratch" "v$2"
}

# What a newer release could bring: a model, another price, and another setup of the Operator's user.
change_release() {
  python3 - "$1" <<'PY'
import re, sys
from pathlib import Path
models = Path(sys.argv[1], "config/models.yaml")
text, count = re.subn(r"(- id: claude-opus-5-5\n    provider: anthropic\n    input_per_m: )[\d.]+", r"\g<1>4.44", models.read_text())
assert count == 1 and text.count("\nmodels:\n") == 1
models.write_text(text.replace("\nmodels:\n", "\nmodels:\n  - id: new-in-this-release\n    provider: anthropic\n    input_per_m: 1.00\n    output_per_m: 2.00\n"))
script = Path(sys.argv[1], "scripts/setup-operator-user.sh")
first, rest = script.read_text().split("\n", 1)
script.write_text(f"{first}\necho 'scratch: the setup script of the newer release'\n{rest}")
PY
}

# A release that imports well, so that only its start can show what is wrong. Before it fails it changes what
# is stored, as a real one might.
break_release() {
  python3 - "$1" <<'PY'
import sys
from pathlib import Path
main = Path(sys.argv[1], "backend/app/main.py")
start = "    settings = app.state.settings\n    box = await sandbox_mod.start_sandbox(settings)"
text = main.read_text()
assert text.count(start) == 1
main.write_text(text.replace(start, """    settings = app.state.settings
    for folder in (settings.data_dir, settings.tokens_dir):
        (folder / "written-by-the-broken-release").write_text("x")
    for file in (settings.data_dir / "workflows").glob("*.json"):
        file.write_text("{}")
    raise RuntimeError("scratch: this release does not start")
    box = await sandbox_mod.start_sandbox(settings)"""))
PY
}

# Sets RELEASE to a folder with what GitHub and the site would serve for the three versions.
make_release() {
  local commit work served version name
  commit="$(git -C "$REPO" rev-parse HEAD)"
  # Also named after this script, which makes the changes in the later two.
  RELEASE="$STORE/release/${commit:0:12}-$(sha256sum "${BASH_SOURCE[0]}" | cut -c1-6)"
  if [ -f "$RELEASE/done" ]; then say "Releases of ${commit:0:12}, made earlier"; return 0; fi
  say "Making releases of ${commit:0:12} in a scratch copy"
  work="$RELEASE.work"
  rm -rf -- "$RELEASE" "$work"
  mkdir -p "$RELEASE"
  git clone -q --no-hardlinks "$REPO" "$work"
  git -C "$work" checkout -q --detach "$commit"
  git -C "$work" tag -l | xargs -r git -C "$work" tag -d >/dev/null
  commit_version "$work" "$VERSION"
  "$work/scripts/build-release.sh" "$VERSION" >"$RELEASE/build.log" 2>&1 ||
    die "the release could not be built: $RELEASE/build.log"
  change_release "$work"
  commit_version "$work" "$NEWER"
  break_release "$work"
  commit_version "$work" "$BROKEN"

  # The program's folder on the web server is the version, as in GitHub's download addresses. The web pages
  # are the same in all three.
  served="$RELEASE/served"
  git init -q --bare "$RELEASE/team-ai.git"
  for version in "$VERSION" "$NEWER" "$BROKEN"; do
    mkdir -p "$served/v$version"
    name="teamai-frontend-$version.tar.gz"
    cp -- "$work/dist-release/teamai-frontend-$VERSION.tar.gz" "$served/v$version/$name"
    (cd "$served/v$version" && sha256sum "$name" >"$name.sha256")
    git -C "$RELEASE/team-ai.git" fetch -q --depth 1 "file://$work" "refs/tags/v$version:refs/tags/v$version"
    # Only the two addresses of the web pages change; git's is turned to the local copy by insteadOf.
    git -C "$work" show "v$version:scripts/install.sh" >"$RELEASE/install.sh"
    sed "s|\"\$SOURCE/releases/download/|\"https://$RELEASE_HOST:8443/|" "$RELEASE/install.sh" >"$served/v$version/teamai.sh"
    diff -u "$RELEASE/install.sh" "$served/v$version/teamai.sh" >"$RELEASE/install.sh.diff" || true
    [ "$(grep -c '^+[^+]' "$RELEASE/install.sh.diff")" = 2 ] || die "install.sh no longer has the two addresses this expects"
  done
  cp -- "$served/v$VERSION/teamai.sh" "$served/teamai.sh" # what the site has now; a scenario changes it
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
# The driver cuts the power with a file named `cut`, and gives it back with one named `on`.
while :; do
  qemu-system-x86_64 -name teamai-vm-test -enable-kvm -cpu host -smp "$PROCESSORS" -m "$MEMORY_MB" \
  -drive "file=$RUN/disk.qcow2,if=virtio,discard=unmap" -drive "file=$RUN/seed.iso,if=virtio,format=raw,readonly=on" \
  -netdev "user,id=net,ipv6=off,hostfwd=tcp:127.0.0.1:$PORT-:22" -device virtio-net-pci,netdev=net \
  -device virtio-rng-pci -display none -monitor none \
  -chardev "file,id=serial,path=$RUN/serial.log,append=on" -serial chardev:serial &
  machine=$!
  while kill -0 "$machine" 2>/dev/null; do
    if [ -e "$RUN/cut" ]; then rm -f "$RUN/cut"; kill -KILL "$machine"; fi
    sleep 0.1
  done
  wait "$machine" || echo "QEMU ended with $?"
  touch "$RUN/off"
  until [ -e "$RUN/on" ]; do sleep 0.2; done
  rm -f "$RUN/on" "$RUN/off"
done
'

start_machine() {
  local dns
  qemu-img create -q -f qcow2 -F qcow2 -b "$BASE" "$RUN/disk.qcow2" "$DISK"
  write_seed
  printf 'nameserver 10.77.0.1\n' >"$RUN/resolv.conf"
  local servers=/etc/resolv.conf
  # That often names systemd-resolved on this computer's loopback, which another interface does not lead to.
  if [ ${#OUTBOUND[@]} -gt 0 ] && [ -r /run/systemd/resolve/resolv.conf ]; then servers=/run/systemd/resolve/resolv.conf; fi
  dns="$(awk '$1 == "nameserver" && $2 ~ /^[0-9.]+$/ { print $2; exit }' "$servers")"
  [ -n "$dns" ] || die "this computer has no IPv4 name server in $servers"
  PORT="$(free_port)"
  export RUN PORT PROCESSORS MEMORY_MB
  # Its own process group, so that cleaning up ends pasta and QEMU together and nothing else.
  setsid pasta --foreground --quiet --ipv4-only --config-net --no-map-gw --host-lo-to-ns-lo \
    --address 10.77.0.2 --netmask 24 --gateway 10.77.0.1 --dns-forward 10.77.0.1 --dns-host "$dns" \
    "${OUTBOUND[@]}" --tcp-ports "127.0.0.1/$PORT" --udp-ports none --tcp-ns none --udp-ns none \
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
    kill -0 "$MACHINE" 2>/dev/null && [ ! -e "$RUN/off" ] || die "the machine stopped: $RUN/machine.log"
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

# pip's own cache of what it downloaded, and apt's, by image, because the versions differ.
give_downloads() {
  local cache="$STORE/downloads/$1.tar" packages="$STORE/downloads/$1-apt.tar"
  echo "NOT A CLEAN MACHINE: pip and apt have the downloads of an earlier run" >>"$RUN/checks.txt"
  if [ -f "$cache" ]; then
    as_root 'install -d -o tester -g tester -m 700 /home/tester/.cache && tar -C /home/tester/.cache -x --no-same-owner &&
      chown -R tester: /home/tester/.cache/pip' <"$cache"
  else say "No downloads of pip from an earlier run yet"; fi
  if [ -f "$packages" ]; then as_root 'mkdir -p /var/cache/apt/archives && tar -C /var/cache/apt/archives -x --no-same-owner' <"$packages"
  else say "No downloads of apt from an earlier run yet"; fi
}

keep_download() { # keep_download FILE COMMAND: what the command in the machine prints, unless it was kept before
  if [ -f "$1" ]; then return 0; fi
  mkdir -p "$STORE/downloads"
  if as_root "$2" >"$1.$$"; then mv -- "$1.$$" "$1"; else rm -f -- "$1.$$"; fi
}

take_downloads() {
  keep_download "$STORE/downloads/$1.tar" '[ -d /home/tester/.cache/pip ] && tar -C /home/tester/.cache -c pip'
  # Not those of a system upgrade, which are hundreds of megabytes.
  keep_download "$STORE/downloads/$1-apt.tar" 'cd /var/cache/apt/archives && ls *.deb >/dev/null &&
    [ "$(du -sm . | cut -f1)" -lt 200 ] && tar -c *.deb'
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
  local extra=() downloads=no status=0
  while :; do
    case "${1:-}" in
      --keep) KEEP=yes; shift ;;
      --downloads) downloads=yes; shift ;;
      --with) [ $# -ge 2 ] || die "--with needs a package"; extra+=("$2"); shift 2 ;;
      *) break ;;
    esac
  done
  if [ $# -lt 2 ]; then usage >&2; exit 2; fi
  local tool image="$1"
  shift
  for tool in qemu-system-x86_64 qemu-img cloud-localds pasta nft openssl; do
    command -v "$tool" >/dev/null || die "$tool is missing; see the top of this script"
  done
  python3 "$HERE/vm_test_driver.py" --check "$@" || exit 2
  mkdir -p "$STORE"/{images,release,runs,tmp}
  export TMPDIR="$STORE/tmp"

  exec 8>"$STORE/lock" # two runs at once make the image and the release once
  flock 8
  get_image "$image"
  make_release
  exec 8>&-

  RUN="$(mktemp -d "$STORE/runs/$(date +%m%d-%H%M%S)-$image-$1.XXXX")"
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
  if [ "$downloads" = yes ]; then give_downloads "$image"; fi
  give_release
  ssh_options >"$RUN/ssh_options"
  python3 "$HERE/vm_test_driver.py" "$@" --image "$image" --run "$RUN" --port "$PORT" \
    --url "https://$RELEASE_HOST:8443/teamai.sh" || status=$?
  if [ "$downloads" = yes ]; then take_downloads "$image"; fi
  return "$status"
}

main "$@"