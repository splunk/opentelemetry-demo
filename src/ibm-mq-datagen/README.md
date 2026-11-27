# IBM MQ datagen overlay

Optional stitch group `ibm-mq`. This is **not** SecureApp and **not** a
replacement for shop Kafka. Checkout/accounting stay on Kafka. This overlay
runs IBM MQ Advanced for Developers (`QM1` + `QM2`) so Splunk Observability
can scrape `ibm.mq.*`.

Apply **in addition to** the main astronomy-shop YAML:

```bash
kubectl apply -f kubernetes/splunk-astronomy-shop-<version>-ibm-mq.yaml
```

In Observability Cloud: **Dashboards → IBM MQ**. Filter
`ibm.mq.queue.manager=QM1` or `QM2`.

## Local `.env` → shop env

The standalone k3d pack used a `.env`. For the shop overlay those three
required values are already cluster env/secrets — do not add a `.env`.

| Standalone `.env` | Shop overlay |
| --- | --- |
| `SPLUNK_REALM` | `workshop-secret` key `realm` (shop collector already has this) |
| `SPLUNK_ACCESS_TOKEN` | `workshop-secret` key `access_token` |
| `ACCEPT_IBM_MQ_LICENSE=1` | Queue-manager env `LICENSE=accept` in the YAML. Applying the overlay is the license accept. Review [IBM MQ Advanced for Developers](https://www.ibm.com/support/customer/csol/terms/?id=L-HYIR-DWM5U2). |

The monitor exports OTLP HTTP to the **shop node collector**
(`NODE_IP:4318`). There is no second collector and no `SPLUNK_*` on the MQ
pods themselves.

IBM MQ image is **linux/amd64 only**.

## Passwords (`FORCE_NEW_MQ_PASSWORDS`)

Standalone deploy auto-generated passwords and reused the Secret on
rebuild unless `FORCE_NEW_MQ_PASSWORDS=1`.

Shop overlay uses Secret `ibm-mq-credentials` with **stable demo values**
(`passw0rd` / `passw0rd`) so apply/rebuild does not rotate them — same as
`FORCE_NEW_MQ_PASSWORDS` unset/false.

Rotate (same as `FORCE_NEW_MQ_PASSWORDS=1`):

```bash
kubectl delete secret ibm-mq-credentials
# put new keys, then:
kubectl rollout restart deploy/ibm-mq deploy/ibm-mq-qm2 deploy/ibm-mq-monitor deploy/ibm-mq-loadgen
```

Read current (console `admin` user):

```bash
kubectl get secret ibm-mq-credentials -o jsonpath='{.data.mqAdminPassword}' | base64 --decode; echo
kubectl get secret ibm-mq-credentials -o jsonpath='{.data.mqAppPassword}' | base64 --decode; echo
```

Later we can move these keys onto `workshop-secret` like other shop
credentials. Do not copy `fsGroup: 0` from the MQ pods onto other workloads.

## Queue / loadgen settings (as tested)

| Setting | Value |
| --- | --- |
| Queue managers | QM1, QM2 |
| Monitor threads | 4 |
| Max active channels | 200 |
| PUT / GET | 5 put, 3 get, every 15s, on `DEV.QUEUE.1` |
| Drain | every 8 cycles (~2 min), max 200 messages, queues `DEV.QUEUE.1/2/3` |

## MQ web console

```bash
kubectl port-forward svc/ibm-mq 9443:9443 1414:1414
# QM2: kubectl port-forward svc/ibm-mq-qm2 9444:9443 1415:1414
```

Open `https://localhost:9443/ibmmq/console` (self-signed cert). User
`admin`; password from `ibm-mq-credentials` as above.
