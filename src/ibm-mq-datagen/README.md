# IBM MQ datagen overlay (v1)

Optional stitch group `ibm-mq`. This is **not** SecureApp and **not** a
replacement for shop Kafka. Checkout/accounting stay on Kafka. This overlay
runs IBM MQ Advanced for Developers (`QM1` + `QM2`) so Splunk Observability
can scrape `ibm.mq.*`.

Apply **in addition to** an existing Astronomy Shop cluster, same namespace.

## Deploy (v1)

From the repo root, on a cluster that already has the shop:

```bash
kubectl apply -f src/ibm-mq-datagen/
```

That applies QM1, QM2, loadgen, and the metrics monitor. IBM MQ is
**linux/amd64 only** and often takes 1–3 minutes to become Ready.

```bash
kubectl get pods -l 'app.kubernetes.io/part-of=splunk-opentelemetry-demo' | grep ibm-mq
```

QM1 / QM2 / loadgen use public images (`icr.io/ibm-messaging/mq`,
`curlimages/curl`) and should come up on their own.

The monitor image is `ghcr.io/splunk/opentelemetry-demo/otel-ibm-mq-monitor:2.0.9`.
That tag does not exist until a test-release builds it. Console and loadgen
still work without it; **Dashboards → IBM MQ** needs the monitor.

## Passwords (hardcoded v1)

IBM MQ Developers demo defaults — same on every apply:

| User | Password | Used for |
| --- | --- | --- |
| `admin` | `passw0rd` | Web console, monitor PCF (`DEV.ADMIN.SVRCONN`) |
| `app` | `passw0rd` | REST PUT/GET loadgen |

Very basic on purpose. Later we can move them onto `workshop-secret`.

`LICENSE=accept` on the queue-manager pods is the IBM Developers license
accept (`ACCEPT_IBM_MQ_LICENSE=1` in the standalone pack). Review
[IBM MQ Advanced for Developers](https://www.ibm.com/support/customer/csol/terms/?id=L-HYIR-DWM5U2).

Splunk realm/token stay on the existing shop `workshop-secret`. The monitor
exports OTLP HTTP to the **shop node collector** (`NODE_IP:4318`).

## MQ web console

```bash
kubectl port-forward svc/ibm-mq 9443:9443 1414:1414
# QM2: kubectl port-forward svc/ibm-mq-qm2 9444:9443 1415:1414
```

Open `https://localhost:9443/ibmmq/console` (self-signed cert).

User `admin` / password `passw0rd`.

REST PUT (expect HTTP `201`):

```bash
curl -k -i -X POST \
  'https://localhost:9443/ibmmq/rest/v3/messaging/qmgr/QM1/queue/DEV.QUEUE.1/message' \
  -u 'app:passw0rd' \
  -H 'ibm-mq-rest-csrf-token: blank' \
  -H 'Content-Type: text/plain;charset=utf-8' \
  --data 'hello from curl'
```

## Queue / loadgen settings (as tested)

| Setting | Value |
| --- | --- |
| Queue managers | QM1, QM2 |
| Monitor threads | 4 |
| Max active channels | 200 |
| PUT / GET | 5 put, 3 get, every 15s, on `DEV.QUEUE.1` |
| Drain | every 8 cycles (~2 min), max 200 messages, queues `DEV.QUEUE.1/2/3` |

## Metrics

In Observability Cloud: **Dashboards → IBM MQ**. Filter
`ibm.mq.queue.manager=QM1` or `QM2`.

Wait about a minute after the monitor is Ready (scrape every 20s).

| Metric | What it proves |
| --- | --- |
| `ibm.mq.heartbeat` | Monitor connected (`1` = success) |
| `ibm.mq.queue.depth` | Depth of `DEV.QUEUE.*` |
| `ibm.mq.message.enq.count` | Puts are landing |
| `ibm.mq.message.deq.count` | Gets are happening |

## Remove

```bash
kubectl delete -f src/ibm-mq-datagen/
```
