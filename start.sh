#!/bin/sh
# Startup script: start uvicorn immediately.
# DB wait, schema init, and seed data are handled by the app's background
# startup thread so the health-check port is open from the very first second.
# backend/log_config.json: ordinary lines to the output stream, warnings and errors to the error stream
# (the hosting platform files everything on the error stream as an error).
exec uvicorn backend.main:app \
    --host 0.0.0.0 \
    --port "${PORT:-8000}" \
    --proxy-headers \
    --forwarded-allow-ips="${FORWARDED_ALLOW_IPS:-*}" \
    --timeout-graceful-shutdown "${GRACEFUL_SHUTDOWN_TIMEOUT:-30}" \
    --log-config backend/log_config.json
