#!/bin/sh
set -eu

MQ_TARGETS="${MQ_TARGETS:-ibm-mq:9443:QM1 ibm-mq-qm2:9443:QM2}"
MQ_QUEUE="${MQ_QUEUE:-DEV.QUEUE.1}"
MQ_QUEUES="${MQ_QUEUES:-DEV.QUEUE.1 DEV.QUEUE.2 DEV.QUEUE.3}"
MQ_APP_USER="${MQ_APP_USER:-app}"
MQ_APP_PASSWORD_FILE="${MQ_APP_PASSWORD_FILE:-/run/secrets/mqAppPassword}"
NETRC_FILE="${NETRC_FILE:-/tmp/mq.netrc}"
PUT_COUNT="${PUT_COUNT:-5}"
GET_COUNT="${GET_COUNT:-3}"
INTERVAL_SECONDS="${INTERVAL_SECONDS:-15}"
DRAIN_EVERY_CYCLES="${DRAIN_EVERY_CYCLES:-8}"
MAX_DRAIN="${MAX_DRAIN:-200}"

if [ -z "${MQ_APP_PASSWORD:-}" ] && [ -f "$MQ_APP_PASSWORD_FILE" ]; then
  MQ_APP_PASSWORD="$(cat "$MQ_APP_PASSWORD_FILE")"
fi
: "${MQ_APP_PASSWORD:?MQ_APP_PASSWORD or MQ_APP_PASSWORD_FILE is required}"

parse_target() {
  target="$1"
  t_host="${target%%:*}"
  rest="${target#*:}"
  t_port="${rest%%:*}"
  t_qmgr="${rest#*:}"
}

write_netrc() {
  : > "$NETRC_FILE"
  for target in $MQ_TARGETS; do
    parse_target "$target"
    printf 'machine %s login %s password %s\n' "$t_host" "$MQ_APP_USER" "$MQ_APP_PASSWORD" >> "$NETRC_FILE"
  done
  chmod 600 "$NETRC_FILE"
  unset MQ_APP_PASSWORD
}

curl_mq() {
  curl --netrc-file "$NETRC_FILE" -sk "$@"
}

message_url() {
  host="$1"
  port="$2"
  qmgr="$3"
  queue="$4"
  echo "https://${host}:${port}/ibmmq/rest/v3/messaging/qmgr/${qmgr}/queue/${queue}/message"
}

wait_for_rest() {
  host="$1"
  port="$2"
  echo "Waiting for IBM MQ REST API at ${host}:${port}"
  i=0
  while [ "$i" -lt 90 ]; do
    code=$(curl_mq -o /dev/null -w "%{http_code}" \
      "https://${host}:${port}/ibmmq/rest/v2/login" || true)
    if [ "$code" = "200" ]; then
      echo "IBM MQ REST API is ready at ${host}:${port}"
      return 0
    fi
    i=$((i + 1))
    sleep 2
  done
  echo "IBM MQ REST API at ${host}:${port} did not become ready in time" >&2
  return 1
}

put_message() {
  host="$1"
  port="$2"
  qmgr="$3"
  queue="$4"
  body="$5"
  curl_mq -o /tmp/put.body -w "%{http_code}" -X POST "$(message_url "$host" "$port" "$qmgr" "$queue")" \
    -H "ibm-mq-rest-csrf-token: blank" \
    -H "Content-Type: text/plain;charset=utf-8" \
    --data "$body"
}

get_message() {
  host="$1"
  port="$2"
  qmgr="$3"
  queue="$4"
  curl_mq -o /tmp/get.body -w "%{http_code}" -X DELETE "$(message_url "$host" "$port" "$qmgr" "$queue")" \
    -H "ibm-mq-rest-csrf-token: blank"
}

drain_queue() {
  host="$1"
  port="$2"
  qmgr="$3"
  queue="$4"
  got=0
  while [ "$got" -lt "$MAX_DRAIN" ]; do
    code=$(get_message "$host" "$port" "$qmgr" "$queue")
    if [ "$code" = "204" ]; then
      break
    fi
    if [ "$code" != "200" ]; then
      echo "GET failed http=${code} qmgr=${qmgr} queue=${queue}"
      break
    fi
    got=$((got + 1))
  done
  echo "drained qmgr=${qmgr} queue=${queue} got=${got}"
}

write_netrc

for target in $MQ_TARGETS; do
  parse_target "$target"
  wait_for_rest "$t_host" "$t_port"
done

cycle=0
while true; do
  cycle=$((cycle + 1))
  for target in $MQ_TARGETS; do
    parse_target "$target"
    n=1
    while [ "$n" -le "$PUT_COUNT" ]; do
      code=$(put_message "$t_host" "$t_port" "$t_qmgr" "$MQ_QUEUE" "ibmmq-datagen qmgr=${t_qmgr} cycle=${cycle} seq=${n}")
      if [ "$code" != "201" ]; then
        echo "PUT failed http=${code} cycle=${cycle} seq=${n} qmgr=${t_qmgr} queue=${MQ_QUEUE}"
      fi
      n=$((n + 1))
    done

    n=1
    while [ "$n" -le "$GET_COUNT" ]; do
      code=$(get_message "$t_host" "$t_port" "$t_qmgr" "$MQ_QUEUE")
      if [ "$code" != "200" ] && [ "$code" != "204" ]; then
        echo "GET failed http=${code} cycle=${cycle} seq=${n} qmgr=${t_qmgr} queue=${MQ_QUEUE}"
      fi
      n=$((n + 1))
    done

    if [ $((cycle % DRAIN_EVERY_CYCLES)) -eq 0 ]; then
      echo "cycle=${cycle} draining ${t_qmgr} if any messages remain"
      for q in $MQ_QUEUES; do
        drain_queue "$t_host" "$t_port" "$t_qmgr" "$q"
      done
    fi

    echo "cycle=${cycle} qmgr=${t_qmgr} host=${t_host} put=${PUT_COUNT} get=${GET_COUNT} queue=${MQ_QUEUE} drain_every=${DRAIN_EVERY_CYCLES}"
  done
  sleep "$INTERVAL_SECONDS"
done
