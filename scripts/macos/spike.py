"""Temporary: can a profile hide whether a file exists, and still run a program through links."""
import os, re, subprocess, sys, tempfile
sys.path.insert(0, "backend")
from app.sandbox.macprofile import links, profile
D = os.path.realpath(tempfile.mkdtemp()); S = os.path.realpath(tempfile.mkdtemp()) + "/secret"; open(S, "w").close()
PY = sys.executable
text, params = profile(marks=["dev.teamai.spike"], reads=[os.path.realpath(sys.base_prefix), os.path.realpath(sys.prefix)], writes=[], scratch=D, seen=links(PY))
defs = [w for k, v in params.items() for w in ("-D", f"{k}={v}")]
meta = re.search(r"\(allow file-read-metadata (.*)\)$", text, re.M)[1]
read = re.search(r"\(allow file-read\* (.*)\)$", text, re.M)[1]
HOME = os.path.expanduser("~")
for name, r in {
    "none": "", "deny only": "(deny file-test-existence)",
    "deny, allow meta, allow read": f"(deny file-test-existence) (allow file-test-existence {meta}) (allow file-test-existence {read})",
    "deny, allow one rule": f"(deny file-test-existence) (allow file-test-existence {meta} {read})",
    "deny, meta again": f"(deny file-test-existence) (allow file-test-existence {meta} {read}) (allow file-read-metadata {meta} {read})",
    "deny not": f"(deny file-test-existence (require-not (require-any {meta} {read})))",
    "deny not, meta again": f"(deny file-test-existence (require-not (require-any {meta} {read}))) (allow file-read-metadata {meta} {read})",
    "deny users": f'(deny file-test-existence (require-all (subpath "/Users") (require-not (require-any {meta} {read}))))',
    "deny secret": f'(deny file-test-existence (literal "{S}"))',
}.items():
    def go(*a): return subprocess.run(["/usr/bin/sandbox-exec", *defs, "-p", text + r, *a], capture_output=True, text=True, cwd=D, env={})
    a = go(PY, "-I", "-c", "import os,sys; print([os.access(p, 0) for p in sys.argv[1:]])", S, HOME + "/Library", "/etc/ssl/cert.pem", "/usr/bin/true")
    print("EXISTS", name, "=>", a.stdout.strip(), a.stderr.strip()[-150:].replace("\n", " "), a.returncode, "cat", go("/bin/cat", "/etc/ssl/cert.pem").returncode, flush=True)
