#!/usr/bin/env bash
# Owner only: send one announcement to every subscriber (owner, 28.11). The running bot picks it up
# within about a minute and sends it like any other message, so it is cleaned from the chats after ~2 days.
# Run as root:  bash /opt/svitlo/deploy/broadcast.sh   then paste the text, press Enter, then Ctrl+D.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "Run as root"; exit 1; }
folder=/var/lib/svitlo/state
echo "Paste the message, then press Enter and Ctrl+D:"
text=$(cat)
[ -n "${text//[[:space:]]/}" ] || { echo "Empty message: nothing sent"; exit 1; }
printf '%s\n' "----- preview -----" "$text" "-------------------"
read -rp "Send this to every subscriber? Type yes: " ok </dev/tty
[ "$ok" = yes ] || { echo "Cancelled: nothing sent"; exit 1; }
tmp=$(mktemp "$folder/.broadcast.XXXXXX")
printf '%s\n' "$text" > "$tmp"
chown svitlo:svitlo "$tmp" && chmod 600 "$tmp"
mv "$tmp" "$folder/broadcast.txt"
echo "Queued: the bot sends it within about a minute."
echo "Check:  journalctl -u svitlo-bot --since '2 min ago' --no-pager | grep broadcast"
