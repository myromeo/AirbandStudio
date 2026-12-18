#!/bin/sh
# Runs Icecast and the receiver in the background and the web app in the foreground. The web
# app writes their configuration; supervise starts each one once its file exists and restarts
# it when the file changes. The container stops when the web app does.
set -eu
chown airband:airband /data /run/airband
supervise /run/airband/icecast.xml runuser -u icecast2 -- icecast2 -c /run/airband/icecast.xml &
# The receiver runs as root so it can open the USB dongle. It waits for Icecast first: started
# before it listens, every stream fails once and is retried only some ten seconds later.
supervise /run/airband/engine.restart sh -c '
    for _ in $(seq 60); do
        /venv/bin/python -c "import socket; socket.create_connection((\"127.0.0.1\", 8000), 1)" \
            2>/dev/null && break
        sleep 0.5
    done
    exec rtl_airband -F -e -c /run/airband/rtl_airband.conf' &
exec runuser -u airband -- /venv/bin/python -m airband_control.app
