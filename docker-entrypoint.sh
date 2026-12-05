#!/bin/sh
# Startet die App als unprivilegierter Benutzer "app".
# Als root gestartet (Standard): Datenverzeichnis übernehmen – auch Volumes aus älteren Versionen,
# in denen die App noch als root lief – und dann die Rechte abgeben.
set -e
if [ "$(id -u)" = "0" ]; then
    mkdir -p /app/instance
    chown -R app:app /app/instance
    exec setpriv --reuid=app --regid=app --init-groups -- "$@"
fi
exec "$@"
