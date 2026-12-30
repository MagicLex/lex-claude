"""git pre-push hook, written by `lc team on`: stops a push to main that brings a doc entry over its
docLimits cap. It reads the pushed commit and not the working tree, so it holds for any script that
ends in a push. An entry that stands on main already stops nobody else."""
import json
import sys

from team import git_text, over_cap

ZERO = "0" * 40


def main():
    bad = []
    for line in sys.stdin:
        _, sha, ref, old = line.split()
        if ref != "refs/heads/main" or sha == ZERO:
            continue
        for rel, cap in sorted((json.loads(git_text(sha, ".claude/team.json") or "{}").get("docLimits") or {}).items()):
            before = {(size, head) for _, size, head in over_cap(git_text(old, rel), cap)} if old != ZERO else set()
            bad += [f"{rel}:{n}: {size} > {cap} characters: {head[:70]}"
                    for n, size, head in over_cap(git_text(sha, rel), cap) if (size, head) not in before]
    if bad:
        print("\n".join(["pre-push: nothing was pushed. Shorten each entry (lc team doc-limits), amend and push again. git push --no-verify passes one push:", *bad]), file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
