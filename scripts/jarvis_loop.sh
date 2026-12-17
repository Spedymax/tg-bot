#!/bin/bash
# Jarvis self-improve loop — MODE B (propose-only).
# Deterministic I/O here; `claude -p` is used ONLY for analysis (text in, text out, no tools).
# Scheduled by launchd (com.spedymax.jarvis-loop) at 13:00 daily.
set -uo pipefail

REPO="/Users/mso/PycharmProjects/tg-bot"
CLAUDE="/Users/mso/.local/bin/claude"
PY="/Library/Frameworks/Python.framework/Versions/3.13/bin/python3"
# Reach the server via CloudFlare Access (ssh.spedymax.org, headless service token in
# ~/.ssh/cf-env via the ProxyCommand in ~/.ssh/config) — NOT the LAN IP. The LAN path only
# worked when this Mac happened to be on the home network at 13:00; off-LAN it timed out and
# the empty result was silently mistaken for "no new messages" (see connectivity guard below).
SSH="ssh -i $HOME/.ssh/mac-max -o ConnectTimeout=30 -o BatchMode=yes spedymax@ssh.spedymax.org"
LOG="$REPO/docs/loop/decisions.md"
RUNLOG="$REPO/.omc/loop-run.log"
cd "$REPO" || exit 1
umask 077
mkdir -p "$REPO/.omc" || exit 1
# Read the last tracked decision once, then keep analysis local to this Mac.
HISTORY="$REPO/.omc/loop-decisions.log"
if [ -s "$HISTORY" ]; then LOG="$HISTORY"; fi
ts() { date "+%F %T"; }
echo "[$(ts)] loop start" >> "$RUNLOG"

# 0. connectivity guard — a failed SSH (server down, CF Access hiccup, etc.) must NOT be
#    mistaken for "no new messages". Verify the server is reachable BEFORE trusting an empty
#    query result; perl alarm hard-bounds a hung handshake (macOS has no `timeout`).
if ! perl -e 'alarm 50; exec @ARGV' $SSH "true" 2>>"$RUNLOG"; then
  echo "[$(ts)] server UNREACHABLE (ssh/CF Access failed) — aborting, NOT a quiet cycle" >> "$RUNLOG"
  exit 1
fi

# 1. pull messages SINCE the current persona was deployed — so the loop only ever judges
#    the CURRENT bot (no stale pre-fix behavior). Capped at 7 days so a long-stable persona
#    doesn't drag in months of history.
CUTOFF=$($SSH "export LC_ALL=C; echo '123' | sudo -S -u postgres psql -d server-tg-pisunchik -t -A -c \"SELECT created_at FROM prompt_versions ORDER BY created_at DESC LIMIT 1;\"" 2>/dev/null | grep -vi 'locale\|\[sudo\]' | sed -n '1s/^ *//p')
# NOTE: take the MOST RECENT messages of the window (inner DESC LIMIT), then re-sort
#       chronologically for the analyst. A plain `ASC LIMIT 400` kept the OLDEST 400 and
#       silently dropped the freshest tail once the window grew past the cap — exactly where
#       the bot's recent behavior lives — making busy cycles report "0 bot replies".
DATA=$($SSH "export LC_ALL=C; echo '123' | sudo -S -u postgres psql -d server-tg-pisunchik -t -A -F'|' -c \"SELECT name, line FROM (SELECT m.timestamp AS ts, m.name AS name, CASE WHEN r.message_id IS NOT NULL THEN '[↩ '||COALESCE(r.name,'?')||': '||left(r.message_text,60)||'] '||m.message_text ELSE m.message_text END AS line FROM messages m LEFT JOIN messages r ON m.chat_id = r.chat_id AND m.reply_to_message_id = r.message_id WHERE m.chat_id = -1001294162183 AND m.timestamp >= GREATEST((SELECT created_at FROM prompt_versions ORDER BY created_at DESC LIMIT 1), NOW() - INTERVAL '7 days') ORDER BY m.timestamp DESC LIMIT 600) sub ORDER BY ts ASC;\"" 2>/dev/null | grep -vi 'locale\|\[sudo\]')
if [ -z "$DATA" ]; then
  echo "[$(ts)] no messages since persona deploy ($CUTOFF), quiet cycle, skip" >> "$RUNLOG"; exit 0
fi

# 2. previous decision-log entry, the live persona and the queue of unapplied proposals (state)
PREV=$(awk '/^## /{c++} c==1{print} c==2{exit}' "$LOG")
PERSONA=$($SSH "export LC_ALL=C; echo '123' | sudo -S -u postgres psql -d server-tg-pisunchik -t -A -c \"SELECT content FROM prompt_versions ORDER BY created_at DESC LIMIT 1;\"" 2>/dev/null | grep -vi 'locale\|\[sudo\]')
QUEUE=$($SSH "cat /home/spedymax/tg-bot/data/loop_pending_fix.txt 2>/dev/null")

# 3. analyze (claude as pure analyst — no tools)
REPORT=$(printf '%s\n\n=== CURRENT PERSONA (live, from the DB) ===\n%s\n\n=== QUEUED PROPOSALS (not applied yet; do not propose these again) ===\n%s\n\n=== PREVIOUS DECISION ===\n%s\n\n=== MESSAGES SINCE CURRENT PERSONA DEPLOY (%s) — chronological, name|text; Jarvis=bot. A leading [↩ NAME: ...] marks what that message is replying to — use it to judge whether consecutive Jarvis lines answer DIFFERENT messages (not a double-reply). EVERY Jarvis reply below is the CURRENT persona, so anything wrong here is current behavior (not stale). ===\n%s\n' \
  "$(cat "$REPO/docs/loop/analysis-prompt.md")" "$PERSONA" "${QUEUE:-none}" "$PREV" "$CUTOFF" "$DATA" \
  | "$CLAUDE" -p --model sonnet 2>>"$RUNLOG")
if [ -z "$REPORT" ]; then echo "[$(ts)] empty report, abort" >> "$RUNLOG"; exit 1; fi

# Only a well-formed proposal can reach the manual approval queue.
if ! printf '%s\n' "$REPORT" | "$PY" "$REPO/scripts/validate_jarvis_report.py"; then
  echo "[$(ts)] invalid report, keeping existing queue" >> "$RUNLOG"
  exit 1
fi

# 4. split LOG / DIGEST / FIX sections
LOGBODY=$(printf '%s' "$REPORT" | awk '/^=== LOG ===/{f=1;next} /^=== DIGEST ===/{f=0} f')
DIGEST=$(printf '%s' "$REPORT" | awk '/^=== DIGEST ===/{f=1;next} /^=== FIX ===/{f=0} f')
FIX=$(printf '%s' "$REPORT" | awk '/^=== FIX ===/{f=1;next} f' | sed '/^[[:space:]]*none[[:space:]]*$/d')
[ -z "$DIGEST" ] && DIGEST="Петля: цикл прошёл (детали в логе)."

# 4.5. queue: keep unapplied proposals for 7 days instead of overwriting one slot every cycle
MERGED=$(QUEUE="$QUEUE" FIX="$FIX" "$PY" - <<'PYEOF'
import datetime, os, re
today = datetime.date.today()
def day(s):
    try:
        return datetime.date.fromisoformat(s)
    except ValueError:
        return today
items = []
for block in re.split(r"^---\s*$", os.environ["QUEUE"], flags=re.M):
    lines = block.strip().splitlines()
    if not lines:
        continue
    d = lines[0][1:].strip() if lines[0].startswith("#") else ""
    body = "\n".join(lines[1:] if d else lines).strip()
    if body and (today - day(d)).days < 7:
        items.append((day(d).isoformat(), body))
fix = os.environ["FIX"].strip()
if fix and all(b != fix for _, b in items):
    items.append((today.isoformat(), fix))
print("\n---\n".join(f"# {d}\n{b}" for d, b in items))
PYEOF
)
if [ -n "$MERGED" ]; then
  LIST=$(printf '%s\n' "$MERGED" | awk '/^# [0-9]/{n++; getline; printf "%d) %s\n", n, substr($0, 1, 160)}')
  DIGEST=$(printf '%s\n\nОчередь правок:\n%s\nответь «ок» — применю все, «ок 2» — только №2' "$DIGEST" "$LIST")
fi

if [ -n "${DRY_RUN:-}" ]; then
  printf '=== REPORT ===\n%s\n\n=== QUEUE AFTER MERGE ===\n%s\n\n=== DIGEST ===\n%s\n' "$REPORT" "$MERGED" "$DIGEST"
  exit 0
fi

# 5. prepend a decision-log entry (newest on top, right after the first '---')
ENTRY=$(printf '## %s — auto cycle (propose mode)\n%s\n\n---\n' "$(date +%F)" "$LOGBODY")
ENTRY="$ENTRY" "$PY" - "$HISTORY" <<'PYEOF' || exit 1
import os, sys, tempfile
from pathlib import Path
path = Path(sys.argv[1])
previous = path.read_text(encoding="utf-8") if path.exists() else ""
with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as out:
    out.write(os.environ["ENTRY"] + "\n\n" + previous)
os.replace(out.name, path)
PYEOF

# 6.5. proposal queue → the file the bot's «ок»-handler reads (prompt_handlers.loop_fix_approve)
if [ -n "$MERGED" ]; then
  printf '%s\n' "$MERGED" | $SSH "mkdir -p /home/spedymax/tg-bot/data && cat > /home/spedymax/tg-bot/data/loop_pending_fix.txt" 2>>"$RUNLOG" \
    && echo "[$(ts)] proposal queue shipped to server" >> "$RUNLOG"
else
  $SSH "rm -f /home/spedymax/tg-bot/data/loop_pending_fix.txt" 2>>"$RUNLOG"
fi

# 7. notify Max (DM via Jarvis token on the server). Digest goes via a file to avoid
#    any shell-escaping of its content (backticks, quotes, $).
printf '%s' "$DIGEST" > /tmp/loop_digest.txt
scp -i "$HOME/.ssh/mac-max" -o ConnectTimeout=30 -o BatchMode=yes /tmp/loop_digest.txt spedymax@ssh.spedymax.org:/tmp/loop_digest.txt >/dev/null 2>&1
$SSH "cd /home/spedymax/tg-bot; TOKEN=\$(grep '^TELEGRAM_BOT_TOKEN=' .env | cut -d= -f2- | tr -d '\"'\"'\"' \r'); curl -s \"https://api.telegram.org/bot\$TOKEN/sendMessage\" -d chat_id=741542965 --data-urlencode 'text@/tmp/loop_digest.txt' -o /dev/null -w 'tg %{http_code}\n'" >> "$RUNLOG" 2>&1

echo "[$(ts)] loop done" >> "$RUNLOG"
