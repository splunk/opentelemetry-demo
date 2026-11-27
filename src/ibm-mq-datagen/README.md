# IBM MQ datagen overlay

Optional stitch group `ibm-mq`. This is **not** SecureApp and **not** a
replacement for shop Kafka. Checkout/accounting stay on Kafka. This overlay
runs IBM MQ Advanced for Developers (`QM1` + `QM2`) so Splunk Observability
can scrape `ibm.mq.*` (queue depth, enq/deq, heartbeat).

Apply **in addition to** the main astronomy-shop YAML:

```bash
kubectl apply -f kubernetes/splunk-astronomy-shop-<version>-ibm-mq.yaml
```

Requires accepting the [IBM MQ Advanced for Developers license](https://www.ibm.com/support/customer/csol/terms/?id=L-HYIR-DWM5U2)
(`LICENSE=accept` on the queue-manager pods). The IBM MQ image is **linux/amd64
only**.

Demo credentials live in Secret `ibm-mq-credentials` (`passw0rd`). Rotate and
restart both queue managers if you use this outside a lab.

`ibm-mq-loadgen` PUTs 5 / GETs 3 on `DEV.QUEUE.1` for both queue managers
every 15s (REST on `:9443`) and drains leftover messages every 8 cycles.

Do not copy `fsGroup: 0` from the MQ pods onto other shop workloads.
