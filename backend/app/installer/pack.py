"""Copies the Operator's files into a tar file on standard output, without its sign-ins. A program of its own, with the
standard library only: uninstall.py starts it on a Mac as the Operator's user, because the Mac's tar cannot write each
hard link as a file, which makes every repo whole without the others:

    python3 -I pack.py /private/var/lib/harness operator repos -- /private/var/lib/harness-operator .claude/projects"""
import os
import sys
import tarfile


def is_login(name: str) -> bool:
    """Codex keeps its sign-in in one place, Claude Code's may be anywhere in its folder."""
    *folders, last = name.split("/")
    return last == "auth.json" and folders[-1:] == [".codex"] or last == ".credentials.json" and ".claude" in folders


class _Forgets(dict):
    """tarfile's memory of files with several names."""

    def __setitem__(self, key, value) -> None:
        pass


def pack(groups: list[list[str]], target) -> None:
    """Each group is a folder and names in it."""
    with tarfile.open(fileobj=target, mode="w|", format=tarfile.PAX_FORMAT) as tar:
        tar.inodes = _Forgets()
        for folder, *names in groups:
            for name in names:
                tar.add(os.path.join(folder, name), arcname=name, filter=lambda member: None if is_login(member.name) else member)
                tar.members.clear()


def main() -> int:
    groups: list[list[str]] = [[]]
    for word in sys.argv[1:]:
        if word == "--":
            groups.append([])
        else:
            groups[-1].append(word)
    try:
        pack([group for group in groups if group], sys.stdout.buffer)
        sys.stdout.buffer.flush()
        return 0
    except (OSError, tarfile.TarError) as error:
        print(str(error).encode("ascii", "backslashreplace").decode(), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
