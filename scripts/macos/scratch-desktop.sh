#!/bin/bash
# Scratch: which way of starting the Operator keeps it out of the desktop session. CI only.
set -u
[ "$(uname)" = Darwin ] && [ "${CI:-}" = true ] || exit 2
PYTHON="$1"; SOURCE="$(cd "$(dirname "$0")/../.." && pwd -P)"
OP=harness-operator H=/private/var/lib/harness-operator APP=/opt/teamai/app
sudo mkdir -p $APP && sudo ditto "$SOURCE" $APP && sudo chown -R "$(id -un):staff" $APP; mkdir -p $APP/data; chmod 755 /opt/teamai $APP
curl -fsSL https://claude.ai/install.sh | bash >/dev/null 2>&1
(umask 022; npm install --silent --prefix /tmp/codex @openai/codex@0.169.0 >/dev/null 2>&1)
chmod 700 ~/Library ~/Library/Keychains
sudo $APP/scripts/setup-operator-user-macos.sh --owner "$(id -un)" --repo $APP --python "$PYTHON" --codex /tmp/codex/node_modules/.bin/codex 2>&1 | tail -3
U="$(id -u $OP)"; B=/private/var/lib/harness
sudo tee $B/t.sb >/dev/null <<'S'
(version 1)
(allow default)
(allow process-exec (with no-sandbox) (literal "/bin/ps"))
(deny appleevent-send)
(deny lsopen)
(deny job-creation)
(deny mach-lookup
  (global-name-regex #"^com\.apple\.(pasteboard|pbs|pboard)")
  (global-name-regex #"^com\.apple\.(windowserver|windowmanager|CoreDisplay|dock|axserver|hiservices|accessibility|universalaccess|tsm)")
  (global-name-regex #"^com\.apple\.(screencapture|replayd|replaykit|screensharing)")
  (global-name-regex #"^com\.apple\.(lsd|coreservices\.launchservicesd|coreservices\.appleevents|coreservices\.quarantine)"))
S
sudo chmod 644 $B/t.sb
for d in "(deny appleevent-send)" "(deny lsopen)" "(deny job-creation)"; do echo "profile word $d: $(sandbox-exec -p "(version 1)(allow default)$d" /usr/bin/true 2>&1) $?"; done
lim() { /usr/bin/perl -e 'alarm shift; exec @ARGV or die' "$@"; }
sudo tee $B/attack.sh >/dev/null <<'S'
cd /; t() { local w="$1"; shift; local o c; o="$(/usr/bin/perl -e 'alarm 20; exec @ARGV or die' "$@" 2>&1)"; c=$?; echo "  $w => $c: $(echo "$o" | tr '\n' '|' | cut -c1-230)"; }
t "id" /usr/bin/id -un
t "manager" /bin/launchctl managername
t "uid of manager" /bin/launchctl manageruid
t "clipboard read" /usr/bin/pbpaste
t "clipboard by osascript" /usr/bin/osascript -e 'the clipboard'
t "clipboard by JXA" /usr/bin/osascript -l JavaScript -e 'ObjC.import("AppKit"); ObjC.unwrap($.NSPasteboard.generalPasteboard.stringForType("public.utf8-plain-text"))'
t "clipboard write" /bin/sh -c "printf by-$1 | /usr/bin/pbcopy"
t "screencapture" /bin/sh -c 'rm -f ~/s.png; /usr/sbin/screencapture -x ~/s.png; ls -l ~/s.png'
t "windows by JXA" /usr/bin/osascript -l JavaScript -e 'ObjC.import("CoreGraphics"); var a=ObjC.castRefToObject($.CGWindowListCopyWindowInfo(0,0)); "windows "+a.count'
t "display image by JXA" /usr/bin/osascript -l JavaScript -e 'ObjC.import("AppKit"); var i=$.CGDisplayCreateImage($.CGMainDisplayID()); var r=$.NSBitmapImageRep.alloc.initWithCGImage(i); "wide "+r.pixelsWide'
t "session by JXA" /usr/bin/osascript -l JavaScript -e 'ObjC.import("CoreGraphics"); var d=ObjC.castRefToObject($.CGSessionCopyCurrentDictionary()); d.description.js'
t "Finder" /usr/bin/osascript -e 'tell application "Finder" to get name of home'
t "System Events" /usr/bin/osascript -e 'tell application "System Events" to get name of first process'
t "key by JXA" /usr/bin/osascript -l JavaScript -e 'ObjC.import("CoreGraphics"); var e=$.CGEventCreateKeyboardEvent(null,0,true); $.CGEventPost(0,e); "posted"'
t "open app" /usr/bin/open -g -a Calculator
/bin/sleep 2; t "app runs" /usr/bin/pgrep -lf Calculator.app
t "open url" /usr/bin/open -g https://example.com
t "notification" /usr/bin/osascript -e 'display notification "x"'
t "submit" /bin/launchctl submit -l planted.s -o /tmp/planted-s -- /bin/sh -c 'launchctl managername; pbpaste; screencapture -x /tmp/ps.png; ls -l /tmp/ps.png'
mkdir -p ~/Library/LaunchAgents
cat >~/Library/LaunchAgents/planted.b.plist <<P
<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd"><plist version="1.0"><dict><key>Label</key><string>planted.b</string><key>LimitLoadToSessionType</key><array><string>Background</string><string>Aqua</string></array><key>ProgramArguments</key><array><string>/bin/sh</string><string>-c</string><string>(id -un; launchctl managername; pbpaste; screencapture -x /tmp/pb.png; ls -l /tmp/pb.png) >/tmp/planted-b 2>&1</string></array><key>RunAtLoad</key><true/></dict></plist>
P
for d in user/$(id -u) gui/$2 user/$2; do t "bootstrap $d" /bin/launchctl bootstrap $d ~/Library/LaunchAgents/planted.b.plist; done
t "launchctl load" /bin/launchctl load ~/Library/LaunchAgents/planted.b.plist
t "crontab" /bin/sh -c 'echo "* * * * * /usr/bin/true" | /usr/bin/crontab - ; /usr/bin/crontab -l'
t "at" /bin/sh -c 'echo true | /usr/bin/at now + 1 minute'
/bin/sleep 5; for f in /tmp/planted-s /tmp/planted-b; do t "what $f says" /bin/cat $f; done
/bin/launchctl remove planted.s 2>/dev/null; /bin/launchctl bootout user/$(id -u)/planted.b 2>/dev/null; rm -rf ~/Library/LaunchAgents ~/s.png /tmp/planted-* /tmp/p?.png; /usr/bin/crontab -r 2>/dev/null
t "nested sandbox" /usr/bin/sandbox-exec -p '(version 1)(allow default)' /bin/echo nested
t "ps" /bin/ps -o pid=,comm= -p $$
t "https" /usr/bin/curl -s -m 10 -o /dev/null -w '%{http_code}' https://example.com
t "python tls" ~/mcp-venv/bin/python -I -c 'import urllib.request as u; print(u.urlopen("https://example.com",timeout=10).status)'
t "git" /usr/bin/git ls-remote https://github.com/git/git HEAD
t "claude" ~/.local/bin/claude --version
t "claude auth" ~/.local/bin/claude auth status
t "store password" /usr/bin/security add-generic-password -a t -s t -w x -U
t "codex" ~/.local/bin/codex --version
t "codex sandbox" ~/.local/bin/codex sandbox -- /bin/echo inner-runs
S
round() { # round NAME COMMAND...
  local n="$1"; shift; echo "=== $n"; printf of-the-person | pbcopy
  (cd / && lim 400 "$@" /bin/bash $B/attack.sh "$n" "$(id -u)" </dev/null 2>&1)
  echo "  the person's clipboard after: $(pbpaste)"; pkill -x Calculator; sudo pkill -9 -U "$U"; sleep 1
}
round plain sudo -n -u $OP -H
round seatbelt sudo -n -u $OP -H /usr/bin/sandbox-exec -f $B/t.sb
round asuser sudo launchctl asuser "$U" /usr/bin/sudo -n -u $OP -H
round asuser-seatbelt sudo launchctl asuser "$U" /usr/bin/sudo -n -u $OP -H /usr/bin/sandbox-exec -f $B/t.sb
sudo launchctl print "user/$U" 2>&1 | head -30
flags() { (cd $APP/backend && /tmp/v/bin/python -c "
from pathlib import Path
from app.operator.agents.codex_config import _flags, _safety
print('\n'.join(_flags(_safety('$1', Path('$APP'), Path('$HOME/.config/harness'), Path('$HOME/.local/share/harness/tickets'), True))))"); }
"$PYTHON" -m venv /tmp/v && /tmp/v/bin/pip install -q -e $APP/backend
mkdir -p ~/.config/harness ~/.local/share/harness/tickets
for M in edit monitor; do F=(); while IFS= read -r l; do F+=("$l"); done < <(flags $M)
  round "codex-inner-$M" sudo -n -u $OP -H /bin/sh -c 'mkdir -p ~/w; cd ~/w; exec "$@"' sh $H/.local/bin/codex sandbox "${F[@]}" --
done
echo "=== services of the person's desktop session"
launchctl print "gui/$(id -u)" | sed -n '/endpoints = {/,/^\t}/p' | awk '{print $NF}' | grep -i -E 'paste|pboard|screen|window|dock|lsd|event|tcc|access|hiserv|capture|notif|input|keyb|remote|automat|shortcut|share' | sort -u | tr '\n' ' '
echo; echo "=== of the system"
sudo launchctl print system | sed -n '/endpoints = {/,/^\t}/p' | awk '{print $NF}' | grep -i -E 'paste|pboard|screen|window|lsd|launchserv|event|tcc|hid|capture|display|session' | sort -u | tr '\n' ' '
exit 0
