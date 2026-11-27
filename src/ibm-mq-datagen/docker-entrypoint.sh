#!/bin/sh
set -eu

TEMPLATE="${CONFIG_TEMPLATE:-/app/config.yml.template}"
CONFIG="${CONFIG_FILE:-/tmp/ibm-mq-monitor-config.yml}"
MQ_ADMIN_PASSWORD_FILE="${MQ_ADMIN_PASSWORD_FILE:-/run/secrets/mqAdminPassword}"

: "${MQ_HOST:?MQ_HOST is required}"
: "${MQ_PORT:?MQ_PORT is required}"
: "${MQ_QMGR_NAME:?MQ_QMGR_NAME is required}"
: "${MQ_HOST_QM2:?MQ_HOST_QM2 is required}"
: "${MQ_PORT_QM2:?MQ_PORT_QM2 is required}"
: "${MQ_QMGR2_NAME:?MQ_QMGR2_NAME is required}"
: "${MQ_CHANNEL:?MQ_CHANNEL is required}"
: "${MQ_ADMIN_USER:?MQ_ADMIN_USER is required}"
: "${OTEL_EXPORTER_OTLP_ENDPOINT:?OTEL_EXPORTER_OTLP_ENDPOINT is required}"

if [ -z "${MQ_ADMIN_PASSWORD:-}" ] && [ -f "$MQ_ADMIN_PASSWORD_FILE" ]; then
  MQ_ADMIN_PASSWORD="$(cat "$MQ_ADMIN_PASSWORD_FILE")"
fi
: "${MQ_ADMIN_PASSWORD:?MQ_ADMIN_PASSWORD or MQ_ADMIN_PASSWORD_FILE is required}"

export MQ_HOST MQ_PORT MQ_QMGR_NAME MQ_HOST_QM2 MQ_PORT_QM2 MQ_QMGR2_NAME
export MQ_CHANNEL MQ_ADMIN_USER MQ_ADMIN_PASSWORD
export OTEL_EXPORTER_OTLP_ENDPOINT
export OTEL_EXPORTER_OTLP_PROTOCOL="${OTEL_EXPORTER_OTLP_PROTOCOL:-http/protobuf}"
export OTEL_METRIC_EXPORT_INTERVAL="${OTEL_METRIC_EXPORT_INTERVAL:-20s}"

envsubst '${MQ_HOST} ${MQ_PORT} ${MQ_QMGR_NAME} ${MQ_HOST_QM2} ${MQ_PORT_QM2} ${MQ_QMGR2_NAME} ${MQ_CHANNEL} ${MQ_ADMIN_USER} ${MQ_ADMIN_PASSWORD} ${OTEL_EXPORTER_OTLP_ENDPOINT} ${OTEL_EXPORTER_OTLP_PROTOCOL} ${OTEL_METRIC_EXPORT_INTERVAL}' \
  < "$TEMPLATE" > "$CONFIG"
chmod 600 "$CONFIG"
unset MQ_ADMIN_PASSWORD

exec java \
  -Dotel.logs.exporter=none \
  -Dotel.traces.exporter=none \
  -cp /app/ibm-mq-metrics-all.jar:/app/com.ibm.mq.allclient.jar \
  io.opentelemetry.ibm.mq.opentelemetry.Main \
  "$CONFIG"
