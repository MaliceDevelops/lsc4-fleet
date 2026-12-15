#!/bin/bash
# Linux's start.cmd (billy 12-15): the same window as on Windows: the banner, the page links and a feed of what the program
# does; Ctrl+C or closing it stops every agent and the dashboard. start.command does the steps.
cd "$(dirname "$0")" || exit 1
# Double-clicked in a file manager (Run), it has no window yet: it opens itself in a terminal first, as start.cmd's opens.
if [ ! -t 1 ]; then
  for t in "x-terminal-emulator -e" "gnome-terminal --" "konsole -e" "xfce4-terminal -x" "kitty" "alacritty -e" "foot" "xterm -e"; do
    command -v "${t%% *}" >/dev/null && exec $t bash "$PWD/$(basename "$0")"
  done
fi
exec bash start.command
