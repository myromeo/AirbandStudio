#!/bin/sh
# Usage: supervise.sh WATCHED COMMAND [ARGS...]
# Waits for the file WATCHED, runs COMMAND, and restarts it when the file changes or it exits.
# This lets the control plane apply changes without access to the Docker socket.
set -u

config=$1
shift
child=
delay=1

stop_child() {
    [ -n "$child" ] && kill -TERM "$child" 2>/dev/null && wait "$child" 2>/dev/null
    child=
}
trap 'stop_child; exit 0' TERM INT

checksum() { sha256sum "$config" 2>/dev/null | cut -d' ' -f1; }

while true; do
    while [ ! -s "$config" ]; do sleep 1; done
    running=$(checksum)
    "$@" &
    child=$!
    started=$(date +%s)
    while kill -0 "$child" 2>/dev/null; do
        [ "$(checksum)" != "$running" ] && break
        sleep 2 &
        wait $!
    done
    if kill -0 "$child" 2>/dev/null; then
        echo "supervise: $config changed, restarting"
        stop_child
        delay=1
        continue
    fi
    wait "$child"
    echo "supervise: command exited with status $?"
    child=
    # Back off when it keeps failing quickly, for example with no dongle attached.
    if [ $(($(date +%s) - started)) -gt 60 ]; then delay=1; fi
    sleep "$delay" &
    wait $!
    delay=$((delay * 2))
    [ "$delay" -gt 30 ] && delay=30
done
