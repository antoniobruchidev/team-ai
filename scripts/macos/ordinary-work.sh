#!/bin/bash
# Ordinary work of an agent, for test-operator.sh on a throwaway Mac: run as the Operator, under its profile. One line
# per try: "works NAME" or "fails NAME: WHY". WHO@localhost takes the key ~/.ssh/work, for git over ssh.
export PATH="$1:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin" TERM=dumb HOMEBREW_NO_AUTO_UPDATE=1 PY="$2" WHO="$3"
export GIT_SSH_COMMAND='ssh -i ~/.ssh/work -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null'
cd ~ && rm -rf ordinary && mkdir ordinary && cd ordinary || exit 1
try() { # try NAME TEXT COMMAND: works when the command ends well and says TEXT
  local said
  if said="$(/usr/bin/perl -e 'alarm 300; exec @ARGV' /bin/bash -c "$3" 2>&1)" && [[ "$said" == *"$2"* ]]; then echo "works $1"; else echo "fails $1: $(echo "$said" | tail -3 | tr '\n' '|' | cut -c1-300)"; fi
}
try node "v" "node --version"
try npm-native-build "{ a: 1 }" "mkdir n && cd n && npm init -y >/dev/null && npm install --build-from-source better-sqlite3 && test -e node_modules/better-sqlite3/build/Release/better_sqlite3.node && node -e 'console.log(new (require(\"better-sqlite3\"))(\":memory:\").prepare(\"select 1 a\").get())'"
try pip-c-extension "built" "\"\$PY\" -m venv v && v/bin/pip install -q --no-binary :all: markupsafe && v/bin/python -c 'import markupsafe._speedups; print(\"built\")'"
try make-and-clang "ran" "printf 'int main(void){return 0;}' >a.c; printf 'a: a.c\n\tclang -g -o a a.c\n' >Makefile; make && ./a && echo ran"
if command -v brew >/dev/null; then try brew-reading "HOMEBREW_PREFIX" "brew --version && brew list --versions && brew config"; fi
try git-over-ssh "refs/heads/pushed" "git clone -q ssh://\$WHO@localhost/tmp/ordinary.git g; cd g && git -c user.name=x -c user.email=x@x commit -q --allow-empty -m x && git push -q -f origin HEAD:refs/heads/pushed && git ls-remote origin"
mkdir p; cat >p/page.js <<'J'
const { chromium } = require('playwright');
(async () => { const b = await chromium.launch(JSON.parse(process.argv[2])); const p = await b.newPage(); await p.goto('https://example.com'); await p.screenshot({ path: 'x.png' }); console.log(await p.title()); await b.close(); })().catch(e => { console.log(String(e).slice(0, 300)); process.exit(1); });
J
try playwright-install "installed" "cd p && npm init -y >/dev/null && npm install playwright >/dev/null && npx playwright install chromium && echo installed"
try chromium-by-playwright "Example Domain" "cd p && node page.js '{}'"
try chromium-with-its-own-sandbox "Example Domain" "cd p && node page.js '{\"chromiumSandbox\":true}'"
try swift-package-init "" "mkdir s && cd s && swift package init --type executable --name s"
try swift-build "omplete" "cd s && swift build"
try swift-build-without-its-sandbox "omplete" "cd s && swift build --disable-sandbox"
cd ~ && rm -rf ordinary
