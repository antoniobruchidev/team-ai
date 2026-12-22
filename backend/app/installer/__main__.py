import os
import sys

from .cli import main

if __name__ == "__main__":
    if os.geteuid() == 0:
        sys.exit("Run this as your normal user, not as root. It asks before each step that needs sudo.")
    os.umask(0o022)  # the Operator's user must be able to read the program; private files set their own mode
    sys.exit(main(sys.argv[1:]))
