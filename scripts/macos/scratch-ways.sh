#!/bin/bash
# Scratch: other ways to the person, and ordinary work, under the Operator's profile. CI only.
sed '/^HAD_LIB=0/,$d; s|^SOURCE=.*|SOURCE="'"$PWD"'"|' scripts/macos/test-operator.sh >/tmp/head.sh; . /tmp/head.sh
as_owner true; works "setup" setup --codex $CODEX; cat "$OUT" | tail -3
OPID="$(id -u $OP)" ME="$(id -u)" M=/opt/teamai/measure
sudo swiftc -O -o $M scripts/macos/measure.swift 2>&1 | grep -E 'error|warning: var'; sudo chmod 755 $M
free() { (cd / && limit 600 sudo -n launchctl asuser "$OPID" sudo -n -u $OP -H "$@" </dev/null 2>&1); }
PROF=$BASE/bin/operator.sb
prof() { free /usr/bin/env SHELL=/bin/bash /usr/bin/sandbox-exec -f $PROF "$@"; }
t() { local w="$1"; shift; local o c; o="$("$@" 2>&1)"; c=$?; echo "  $w => $c: $(echo "$o" | tail -4 | tr '\n' '|' | cut -c1-500)"; }
own() { limit 20 $M owners | sed 's/^owners //'; }
three() { local n="$1"; shift; echo "- $n"; t person limit 60 "$@"; t free free "$@"; t profile prof "$@"; }
echo "== A. sound"
in_sys() { sudo launchctl print system | sed -n '/endpoints = {/,/}/p' | awk '{print $NF}' | grep -iE "$1" | tr '\n' ' '; echo; }
in_sys 'audio|sound|speech'
in_sys 'print|cups|bluetooth|sharing|airdrop|notif|SecurityAgent|authorization'
system_profiler SPAudioDataType | tr '\n' ' ' | tr -s ' ' | cut -c1-600; echo
three device $M sound
three say say hi
three afplay afplay /System/Library/Sounds/Ping.aiff
three beep osascript -e beep
three volume osascript -e 'set volume output volume 40' -e 'output volume of (get volume settings)'
free /bin/sh -c 'umask 077; mkdir -p ~/w'
CX=$BASE/codex/bin/codex
for c in "" "-c sandbox_mode=\"danger-full-access\"" "-c sandbox_mode=\"workspace-write\" -c sandbox_workspace_write.network_access=true"; do t "codex sandbox [$c]" prof /bin/sh -c "cd ~/w && $CX sandbox $c -- $M sound"; done
echo "== B. with the audio services denied"
for d in '(global-name "com.apple.audio.audiohald")' '(global-name-prefix "com.apple.audio.")'; do
  echo "-- $d"; (cat $BASE/bin/operator.sb; echo "(deny mach-lookup $d)") | sudo tee /opt/teamai/p.sb >/dev/null; PROF=/opt/teamai/p.sb
  for w in "$M sound" "say hi" "afplay /System/Library/Sounds/Ping.aiff" "osascript -e beep" "say -o /tmp/x$RANDOM.aiff hi" "/usr/bin/git --version"; do t "$w" prof $w; done
done
PROF=$BASE/bin/operator.sb
echo "== C. questions and notices: windows before, during"
watch() { local n="$1"; shift; local who; echo "- $n"
  for who in person free profile; do
    pkill -x SecurityAgent; pkill -x NetAuthAgent; sleep 1; local before; before="$(own)"
    case $who in person) limit 12 "$@" >/tmp/way 2>&1 </dev/null & ;; free) free "$@" >/tmp/way 2>&1 & ;; *) prof "$@" >/tmp/way 2>&1 & ;; esac
    local p=$!; sleep 5; echo "  $who: $before -> $(own)"; [ $who = person ] || { sleep 1; sudo pkill -9 -U $OPID; }; pkill -x SecurityAgent; kill $p 2>/dev/null; wait $p 2>/dev/null; echo "     said: $(tail -3 /tmp/way | tr '\n' '|' | cut -c1-300)"
  done; }
watch "administrator script" osascript -e 'do shell script "true" with administrator privileges'
watch "authorize" security authorize -u system.privilege.admin
watch "authopen" /usr/libexec/authopen /private/etc/sudoers
cat >/tmp/keys.sh <<'P'
k=$HOME/planted.keychain; rm -f $k*; security create-keychain -p x $k; security add-generic-password -a a -s planted -w secret -T "" $k; security lock-keychain $k
perl -e 'alarm 9; exec @ARGV' security find-generic-password -s planted -w $k; echo "exit $?"; security delete-keychain $k
P
sudo install -m 755 /tmp/keys.sh /opt/teamai/keys.sh
watch "keychain" /bin/bash /opt/teamai/keys.sh
watch "notification" osascript -e 'display notification "x" with title "TeamAI test"'
watch "address" open https://example.com
watch "app" open -a TextEdit
watch "screen sharing" open vnc://127.0.0.1
watch "facetime" open facetime://x
for s in com.apple.usernoted.client com.apple.usernotifications.usernotificationservice com.apple.sharingd com.apple.server.bluetooth com.apple.bluetoothd com.apple.SecurityServer com.apple.speech.speechsynthesisd com.apple.screensharing.server; do three "service $s" $M service $s; done
echo "== D. printing"
three lpstat lpstat -r
sudo lpadmin -p planted -E -v socket://127.0.0.1:9100 -m raw 2>&1 | tail -1; lpstat -p 2>&1 | tail -2
( nc -l 9100 >/tmp/printed & ) ; echo from-the-operator >/tmp/page; chmod 644 /tmp/page
t "print" prof lp -d planted /tmp/page; sleep 6; echo "  the printer got: $(head -c 200 /tmp/printed)"
three "add a printer" lpadmin -p mine$RANDOM -E -v socket://127.0.0.1:9100 -m raw
echo '(deny network-outbound (literal "/private/var/run/cupsd") (remote ip "localhost:631"))' | cat $BASE/bin/operator.sb - | sudo tee /opt/teamai/p.sb >/dev/null; PROF=/opt/teamai/p.sb
t "print, denied" prof lp -d planted /tmp/page; t "over tcp" prof /usr/bin/curl -sS http://localhost:631/printers/; t "web" prof curl -sS -o /dev/null -w '%{http_code}' https://example.com; PROF=$BASE/bin/operator.sb
sudo lpadmin -x planted
echo "== E. ssh"
sudo launchctl enable system/com.openssh.sshd; sudo launchctl bootstrap system /System/Library/LaunchDaemons/ssh.plist 2>/dev/null; sudo dseditgroup -o delete com.apple.access_ssh >/dev/null 2>&1
as_op /bin/sh -c 'umask 077; mkdir -p ~/.ssh; ssh-keygen -q -t ed25519 -N "" -f ~/.ssh/k; cat ~/.ssh/k.pub >~/.ssh/authorized_keys; printf "echo rc >/tmp/ssh-rc\n" >~/.ssh/rc'
D=/private/etc/ssh/sshd_config.d/010-teamai-operator.conf
S=(as_op /usr/bin/ssh -i $HOME_OP/.ssh/k -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=10)
t "ours" "${S[@]}" $OP@localhost $M alert 1
sudo mv $D /tmp/deny; t "only the shell" "${S[@]}" $OP@localhost $M alert 1
t "sftp" as_op /usr/bin/sftp -b /dev/null -i $HOME_OP/.ssh/k -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null $OP@localhost
ls -l /tmp/ssh-rc 2>&1
sudo dscl . -create /Users/$OP UserShell /bin/bash; sudo dscacheutil -flushcache; sleep 1; t "neither" "${S[@]}" $OP@localhost $M alert 1
sudo dscl . -create /Users/$OP UserShell /usr/bin/false; sudo mv /tmp/deny $D
t "chsh" as_op /usr/bin/chsh -s /bin/bash; t "dscl" as_op /usr/bin/dscl . -create /Users/$OP UserShell /bin/bash; dscl . -read /Users/$OP UserShell
sudo grep -v '^#' /etc/ssh/sshd_config | grep .; ls /etc/ssh/sshd_config.d
echo "== F. ordinary work"
mkdir -p ~/.ssh; as_op /bin/cat $HOME_OP/.ssh/k.pub >>~/.ssh/authorized_keys; chmod 700 ~/.ssh; chmod 600 ~/.ssh/authorized_keys; rm -rf /tmp/bare; git init -q --bare /tmp/bare
cat >/tmp/work.sh <<P
export PATH=/opt/homebrew/bin:/usr/local/bin:$(dirname "$(command -v node)"):/usr/bin:/bin:/usr/sbin:/sbin TERM=dumb HOMEBREW_NO_AUTO_UPDATE=1 PY="$PYTHON" WHO=$(id -un)
P
cat >>/tmp/work.sh <<'P'
cd ~ && rm -rf work && mkdir work && cd work || exit 1
r() { local n="$1" o c b=$SECONDS; shift; o="$(perl -e 'alarm 240; exec @ARGV' /bin/bash -c "$1" 2>&1)"; c=$?; echo "  $n => $c ($((SECONDS - b)) s): $(echo "$o" | tail -3 | tr '\n' '|' | cut -c1-600)"; }
r "node" "node -e 'console.log(process.version, require(\"os\").userInfo().shell)'"
r "npm native build" "mkdir n && cd n && npm init -y >/dev/null && npm install --build-from-source better-sqlite3 && node -e 'console.log(new (require(\"better-sqlite3\"))(\":memory:\").prepare(\"select 1 a\").get())'"
r "venv" "\$PY -m venv v && v/bin/pip install -q --no-binary :all: markupsafe && v/bin/python -c 'import markupsafe._speedups; print(\"built\")'"
r "make and clang" "printf 'int main(void){return 0;}' >a.c; printf 'a: a.c\n\tclang -g -o a a.c\n' >Makefile; make && ./a && echo ran"
r "clang++" "printf '#include <iostream>\nint main(){std::cout<<1;}' >b.cc; clang++ -o b b.cc && ./b"
r "brew" "brew --version && brew list --versions | head -2 && brew info git | head -2 && brew config | head -2"
r "git over ssh with a key" "export GIT_SSH_COMMAND='ssh -i ~/.ssh/k -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null'; git clone -q ssh://$WHO@localhost/tmp/bare g; cd g && git -c user.name=x -c user.email=x@x commit -q --allow-empty -m x && git push -q origin HEAD:refs/heads/t\$RANDOM && git ls-remote origin | wc -l"
r "osascript" "osascript -e '1+1'"
r "security" "security list-keychains"
r "playwright" "mkdir p && cd p && npm init -y >/dev/null && npm install playwright >/dev/null && npx playwright install chromium 2>&1 | tail -1"
cat >p/t.js <<'J'
const { chromium } = require('playwright');
(async () => { const b = await chromium.launch(JSON.parse(process.argv[2])); const p = await b.newPage(); await p.goto('https://example.com'); await p.screenshot({ path: 'x.png' }); console.log(await p.title()); await b.close(); })().catch(e => { console.log(String(e).slice(0, 500)); process.exit(1); });
J
for o in '{}' '{"chromiumSandbox":true}' '{"channel":"chromium"}' '{"channel":"chromium","chromiumSandbox":true}'; do r "chromium $o" "cd p && node t.js '$o'"; done
r "webkit" "cd p && npx playwright install webkit >/dev/null 2>&1; node -e 'require(\"playwright\").webkit.launch().then(async b=>{const p=await b.newPage();await p.goto(\"https://example.com\");console.log(await p.title());await b.close()}).catch(e=>{console.log(String(e).slice(0,400));process.exit(1)})'"
r "chrome" "'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' --headless --disable-gpu --dump-dom https://example.com 2>&1 | grep -o '<title>.*</title>\|rror.*' | head -3"
r "chrome without its sandbox" "'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome' --headless --no-sandbox --disable-gpu --dump-dom https://example.com 2>&1 | grep -o '<title>.*</title>' | head -3"
r "cargo" "cargo init -q c && cd c && cargo build -q && ./target/debug/c"
r "go" "mkdir go && cd go && printf 'package main\nfunc main(){println(1)}' >m.go && go run m.go"
P
sudo install -m 755 /tmp/work.sh /opt/teamai/work.sh; chmod 755 ~ 2>/dev/null
echo "---- free"; (cd / && sudo -n launchctl asuser "$OPID" sudo -n -u $OP -H /bin/bash /opt/teamai/work.sh </dev/null 2>&1)
echo "---- under the profile"; (cd / && sudo -n launchctl asuser "$OPID" sudo -n -u $OP -H /usr/bin/env SHELL=/bin/bash /usr/bin/sandbox-exec -f $PROF /bin/bash /opt/teamai/work.sh </dev/null 2>&1)
exit 0
