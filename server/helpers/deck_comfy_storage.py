#!/usr/bin/env python3
"""Read aggregate file sizes only. Arguments are trusted LABEL=PATH roots.

No file contents or names leave this helper. Roots may be symlinks; nested
symlinks are excluded. Pass shared model directories explicitly and only once
per physical storage pool. Hard links and overlapping roots are counted once.
"""
import json
import os
import stat
import sys
import time


def measure(arguments, deadline=15):
    seen, groups, complete = set(), [], True
    until = time.monotonic() + deadline
    for argument in arguments:
        label, root = argument.split("=", 1)
        group = {"name": label, "bytes": 0, "files": 0}
        groups.append(group)
        pending = [os.path.realpath(root)]
        while pending:
            if time.monotonic() > until:
                complete = False
                break
            path = pending.pop()
            try:
                info = os.stat(path, follow_symlinks=False)
                key = (info.st_dev, info.st_ino)
                if key in seen or stat.S_ISLNK(info.st_mode) or getattr(os.path, "isjunction", lambda _: False)(path):
                    continue
                seen.add(key)
                if stat.S_ISDIR(info.st_mode):
                    with os.scandir(path) as entries:
                        pending.extend(entry.path for entry in entries)
                elif stat.S_ISREG(info.st_mode):
                    group["bytes"] += info.st_size
                    group["files"] += 1
            except OSError:
                complete = False
    return {"groups": groups, "complete": complete}


if __name__ == "__main__":
    print(json.dumps(measure(sys.argv[1:])))
