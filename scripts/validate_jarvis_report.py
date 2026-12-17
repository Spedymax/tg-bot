"""Reject malformed loop output before the queue or local journal is changed."""
import re
import sys


def valid(report):
    parts = re.split(r"^=== (LOG|DIGEST|FIX) ===$", report.strip(), flags=re.M)
    if len(parts) != 7 or parts[0] or parts[1::2] != ["LOG", "DIGEST", "FIX"]:
        return False
    log, digest, fix = (part.strip() for part in parts[2::2])
    if not log or not digest or not fix or len(digest) > 2000 or len(fix) > 1200:
        return False
    if re.search(r"^\s*(?:---|===|# |\x60{3})", fix, flags=re.M):
        return False
    lines = fix.splitlines()
    if any(line.startswith(("REPLACE:", "WITH:")) for line in lines):
        return (len(lines) == 2 and lines[0].startswith("REPLACE: ")
                and bool(lines[0][9:].strip()) and lines[1].startswith("WITH:"))
    return fix == "none" or all(line.strip() and line.strip() != "none" for line in lines)


if __name__ == "__main__":
    sys.exit(0 if valid(sys.stdin.read()) else 1)
