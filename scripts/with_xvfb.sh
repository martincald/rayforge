#!/usr/bin/env bash
# Runs a command on a private headless X display (Linux), for example
#   scripts/with_xvfb.sh pixi run bench
# Needs Xvfb: `pixi global install xorg-xvfb-server`.
#
# GTK renders in software with its Cairo renderer, at scale 2 on a
# 2560 x 1600 screen (the M1's pixel work). The GL renderer is not
# available: with EGL on, GTK 4.22 from conda-forge segfaults realizing
# a window on Xvfb with the system's Mesa, and it has no GL without EGL.
set -euo pipefail

XVFB=$(command -v Xvfb || echo "$HOME/.pixi/bin/Xvfb")
if [ ! -x "$XVFB" ]; then
    echo "Xvfb not found: pixi global install xorg-xvfb-server" >&2
    exit 1
fi
[ $# -gt 0 ] || { echo "usage: $0 COMMAND [ARGS...]" >&2; exit 2; }

fifo_dir=$(mktemp -d)
mkfifo "$fifo_dir/display"
exec 3<>"$fifo_dir/display"
"$XVFB" -displayfd 3 -screen 0 2560x1600x24 -nolisten tcp \
    -xkbdir /usr/share/X11/xkb >"$fifo_dir/log" 2>&1 &
xvfb_pid=$!
trap 'kill "$xvfb_pid" 2>/dev/null || true; rm -rf "$fifo_dir"' EXIT

if ! read -r -t 20 number <&3; then
    cat "$fifo_dir/log" >&2
    echo "Xvfb did not start." >&2
    exit 1
fi

unset WAYLAND_DISPLAY
export DISPLAY=":$number" GDK_BACKEND=x11 GDK_SCALE=2
export GDK_DISABLE=egl,vulkan GSK_RENDERER=cairo
"$@"
