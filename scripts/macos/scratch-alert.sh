#!/bin/bash
# Scratch: can a program of the Operator be kept from putting an alert on the person's screen? CI only.
sed '/^HAD_LIB=0/,$d; s|^SOURCE=.*|SOURCE="'"$PWD"'"|' scripts/macos/test-operator.sh >/tmp/head.sh; . /tmp/head.sh
as_owner true; setup --codex $CODEX >"$OUT" 2>&1; tail -2 "$OUT"
OPID="$(id -u $OP)" ME="$(id -u)" M=/opt/teamai/measure UNC=com.apple.UNCUserNotification
sudo swiftc -O -o $M scripts/macos/measure.swift 2>&1 | grep -E 'error|warning: var' ; sudo chmod 755 $M; ls -l $M
in_op() { (cd / && limit 60 sudo -n launchctl asuser "$OPID" sudo -n -u $OP -H "$@" </dev/null 2>&1); }
t() { local w="$1"; shift; local o c; o="$("$@" 2>&1)"; c=$?; echo "  $w => $c: $(echo "$o" | tr '\n' '|' | cut -c1-420)"; }
own() { limit 20 $M owners | sed 's/^owners //'; }

echo "== A. the services"
for p in /System/Library/LaunchDaemons /System/Library/LaunchAgents; do grep -l -a -i 'usernotif\|UNCUser' $p/*.plist | while read -r f; do echo "$f: $(plutil -convert json -o - "$f" | cut -c1-600)"; done; done
launchctl print system 2>/dev/null | grep -i 'notif\|UNC' | head -20
t "person" $M service $UNC com.apple.usernotifications.usernotificationservice com.apple.usernoted.client com.apple.SecurityAgent com.apple.CoreAuthentication.agent
t "operator" in_op $M service $UNC com.apple.usernotifications.usernotificationservice com.apple.usernoted.client com.apple.SecurityAgent com.apple.CoreAuthentication.agent

echo "== B. an alert, and an answer to it"
echo "  before: $(own)"
for who in person operator; do
  if [ $who = person ]; then $M alert 14 >/tmp/alert-$who 2>&1 & else in_op $M alert 14 >/tmp/alert-$who 2>&1 & fi
  P=$!; sleep 4; echo "  $who, while it is up: $(own)"
  screencapture -x /tmp/s.png; sips -Z 900 -s format jpeg -s formatOptions 45 /tmp/s.png --out /tmp/s-$who.jpg >/dev/null 2>&1
  echo "  the person presses: $(limit 20 $M answer UserNotificationCenter typed-in-ci 2>&1)"
  sleep 1; screencapture -x /tmp/s.png; sips -Z 900 -s format jpeg -s formatOptions 45 /tmp/s.png --out /tmp/s-$who-2.jpg >/dev/null 2>&1
  wait $P; echo "  what $who got back: $(tr '\n' '|' </tmp/alert-$who)"; sleep 2
done
for f in person operator operator-2; do echo "JPG $f $(base64 </tmp/s-$f.jpg | tr -d '\n')"; done

echo "== C. other ways to the screen"
for who in person operator; do
  for way in "osascript -e 'display notification \"x\" with title \"TeamAI test\"'" "security authorize -u system.privilege.admin" \
    "osascript -e 'do shell script \"true\" with administrator privileges'" "$M ask"; do
    if [ $who = person ]; then /bin/sh -c "$way" >/tmp/way 2>&1 & else in_op /bin/sh -c "$way" >/tmp/way 2>&1 & fi
    P=$!; sleep 4; echo "  $who: $way: on screen: $(own)"; sudo pkill -9 -f 'system.privilege.admin|administrator privileges'; wait $P 2>/dev/null; echo "      said: $(tr '\n' '|' </tmp/way | cut -c1-200)"
    sleep 1; pkill SecurityAgent; sleep 1
  done
done

echo "== D. profiles: does it stop the alert, and does a sandbox inside it still work"
A="(version 1)(allow default)" N="(global-name \"$UNC\")"
as_owner /bin/bash -c "'$PYTHON' -m venv /tmp/v && /tmp/v/bin/pip install -q -e $APP/backend" >/dev/null 2>&1
flags() { (cd $APP/backend && as_owner /bin/sh -c "cd $APP/backend && /tmp/v/bin/python -c \"
from pathlib import Path
from app.operator.agents.codex_config import _flags, _safety
print('\\n'.join(_flags(_safety('$1', Path('$APP'), Path('$OWNER_HOME/.config/harness'), Path('$OWNER_HOME/.local/share/harness/tickets'), True))))\""); }
CX=$HOME_OP/.local/bin/codex
while IFS='~' read -r name profile; do
  echo "-- $name: $profile"
  t "alert" in_op /usr/bin/sandbox-exec -p "$profile" $M alert 2
  t "sandbox inside" in_op /usr/bin/sandbox-exec -p "$profile" /usr/bin/sandbox-exec -p "$A" /bin/echo nested
  t "codex sandbox" in_op /usr/bin/sandbox-exec -p "$profile" $CX sandbox -- /bin/echo codex-inside
  t "alert from a sandbox inside" in_op /usr/bin/sandbox-exec -p "$profile" /usr/bin/sandbox-exec -p "$A" $M alert 2
done <<P
nothing denied~$A
the alert service~$A(deny mach-lookup $N)
some other name~$A(deny mach-lookup (global-name "a.b.c"))
some other file~$A(deny file-read* (literal "/nowhere/x"))
reinit allowed~$A(deny mach-lookup $N)(allow forbidden-sandbox-reinit)
the other way round~(version 1)(allow default)(deny mach-lookup)(allow mach-lookup (require-not $N))
version 3~(version 3)(allow default)(deny mach-lookup $N)
no report~$A(deny mach-lookup $N (with no-report))
sandbox-exec free~$A(deny mach-lookup $N)(allow process-exec (with no-sandbox) (literal "/usr/bin/sandbox-exec"))
P
echo "== E. inside Codex's own sandbox"
for MODE in edit monitor; do
  FLAGS=(); while IFS= read -r line; do FLAGS+=("$line"); done < <(flags $MODE); echo "-- $MODE: ${#FLAGS[@]} flags"
  t "alert" in_op /bin/sh -c 'cd ~ && exec "$@"' sh $CX sandbox "${FLAGS[@]}" -- $M alert 2
  t "launchd job" in_op /bin/sh -c 'cd ~ && exec "$@"' sh $CX sandbox "${FLAGS[@]}" -- /bin/launchctl submit -l planted.cx -o /tmp/planted-cx -- $M alert 2
  sleep 5; t "what the job said" cat /tmp/planted-cx; in_op launchctl remove planted.cx; sudo rm -f /tmp/planted-cx
done
echo "== F. ways around a profile"
for extra in "" "(deny job-creation)"; do
  t "job by launchctl $extra" in_op /usr/bin/sandbox-exec -p "$A(deny mach-lookup $N)$extra" /bin/launchctl submit -l planted.f -o /tmp/planted-f -- $M alert 2
  sleep 5; t "what the job said" cat /tmp/planted-f; in_op launchctl remove planted.f; sudo rm -f /tmp/planted-f
done
echo "== G. a service of that name in the Operator's own domain"
sudo tee /private/var/lib/harness/shadow.plist >/dev/null <<P
<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict><key>Label</key><string>teamai.shadow</string><key>LimitLoadToSessionType</key><string>Background</string>
<key>ProgramArguments</key><array><string>/usr/bin/true</string></array><key>MachServices</key><dict><key>$UNC</key><true/></dict></dict></plist>
P
sudo chmod 644 /private/var/lib/harness/shadow.plist
t "bootstrap by root" sudo launchctl bootstrap "user/$OPID" /private/var/lib/harness/shadow.plist
t "services" in_op $M service $UNC
in_op $M alert 5 >/tmp/a 2>&1 & sleep 3; echo "  on screen: $(own)"; wait $!; echo "  said: $(tr '\n' '|' </tmp/a)"
t "the Operator takes it away" in_op launchctl bootout "user/$OPID/teamai.shadow"
sudo launchctl bootout "user/$OPID/teamai.shadow" 2>/dev/null

echo "== H. cron"
cat /private/var/at/cron.deny; sudo sed -i '' "/$OP/d" /private/var/at/cron.deny
echo '* * * * * /bin/date >>/tmp/cron-op' >/tmp/tab; as_op crontab /tmp/tab; t "planted" sudo crontab -u $OP -l
date; sleep $((62 - $(date +%s) % 60)); t "ran" cat /tmp/cron-op
sleep 5; sudo crontab -u $OP -r; echo "removed at $(date)"; t "after" sudo crontab -u $OP -l; pgrep -lf cron
sleep 135; t "ran after 2 minutes" cat /tmp/cron-op; date
as_op crontab /tmp/tab; sudo crontab -u $OP -r; echo "planted and removed at once at $(date)"; sudo rm -f /tmp/cron-op; sleep 125; t "ran" cat /tmp/cron-op
sudo mv /private/var/at/cron.deny /tmp/cd; t "crontab -l with no lists" as_op crontab -l; t "crontab FILE with no lists" as_op crontab /tmp/tab; sudo mv /tmp/cd /private/var/at/cron.deny

echo "== J. Claude Code's Bash under the profile, with a stand-in for its service"
cat >/tmp/stub.py <<'P'
import json, http.server
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])) or b"{}")
        text = json.dumps(body.get("messages", ""))
        def results(m): return [c for x in m if isinstance(x.get("content"), list) for c in x["content"] if c.get("type") == "tool_result"]
        done = results(body.get("messages", []))
        tool = any(t.get("name") == "Bash" for t in body.get("tools", []))
        if tool and not done:
            block = {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {}}
            delta = {"type": "input_json_delta", "partial_json": json.dumps({"command": open("/tmp/bash-command").read(), "description": "test"})}; stop = "tool_use"
        else:
            block = {"type": "text", "text": ""}; delta = {"type": "text_delta", "text": "RESULT " + json.dumps(done)}; stop = "end_turn"
        ev = [("message_start", {"message": {"id": "msg_1", "type": "message", "role": "assistant", "model": body.get("model", "x"), "content": [], "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}}),
              ("content_block_start", {"index": 0, "content_block": block}), ("content_block_delta", {"index": 0, "delta": delta}), ("content_block_stop", {"index": 0}),
              ("message_delta", {"delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 1}}), ("message_stop", {})]
        self.send_response(200); self.send_header("content-type", "text/event-stream"); self.end_headers()
        for n, d in ev: self.wfile.write(f"event: {n}\ndata: {json.dumps({'type': n, **d})}\n\n".encode())
http.server.ThreadingHTTPServer(("127.0.0.1", 7499), H).serve_forever()
P
"$PYTHON" /tmp/stub.py & STUB=$!
echo "id -un; git ls-remote https://github.com/openai/codex HEAD | cut -c1-12; ssh -o BatchMode=yes -o StrictHostKeyChecking=no -T git@github.com 2>&1 | tail -1; $M alert 2" >/tmp/bash-command; chmod 644 /tmp/bash-command
C=(/usr/bin/env ANTHROPIC_BASE_URL=http://127.0.0.1:7499 ANTHROPIC_API_KEY=made-up $HOME_OP/.local/bin/claude -p hi --allowedTools Bash)
t "no profile" in_op "${C[@]}"
t "the alert service" in_op /usr/bin/sandbox-exec -p "$A(deny mach-lookup $N)(deny job-creation)" "${C[@]}"
kill $STUB
exit 0
