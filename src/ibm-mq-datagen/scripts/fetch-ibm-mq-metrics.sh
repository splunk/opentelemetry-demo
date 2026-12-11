#!/usr/bin/env bash
# Clone a sparse checkout of opentelemetry-java-contrib sufficient to
# build :ibm-mq-metrics:shadowJar. Cached under IBM-MQ-datagen/.cache/.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# Docker build sets CONTRIB_SRC=/src so this script can run without the
# IBM-MQ-datagen/.cache layout.
DEST="${CONTRIB_SRC:-${ROOT}/.cache/opentelemetry-java-contrib}"
REPO_URL="${CONTRIB_REPO:-https://github.com/open-telemetry/opentelemetry-java-contrib.git}"
REF="${CONTRIB_REF:-0b8ccbbcbe4266f9b762e37d178eda0aba0a2dfd}"

need() {
  command -v "$1" >/dev/null 2>&1 || {
    echo "Missing required command: $1" >&2
    exit 1
  }
}

need git
need python3

mkdir -p "$(dirname "$DEST")"

# Cone mode keeps every file at the repo root (settings.gradle.kts, gradlew, …).
# Without --cone, `sparse-checkout set` of directories on git < 2.37 dropped
# those files and broke a fresh Linux clone.
configure_sparse_checkout() {
  git -C "$DEST" sparse-checkout init --cone
  git -C "$DEST" sparse-checkout set \
    ibm-mq-metrics \
    dependencyManagement \
    custom-checks \
    buildSrc \
    gradle \
    config \
    buildscripts
}

checkout_contrib() {
  if [[ -d "${DEST}/.git" ]]; then
    echo "Updating ${DEST} (${REF})"
    git -C "$DEST" fetch --depth 1 --filter=blob:none origin "$REF"
    configure_sparse_checkout
    git -C "$DEST" checkout --force FETCH_HEAD
    return
  fi
  echo "Cloning ${REPO_URL} (${REF}) into ${DEST}"
  rm -rf "$DEST"
  mkdir -p "$DEST"
  git -C "$DEST" init
  git -C "$DEST" remote add origin "$REPO_URL"
  git -C "$DEST" fetch --depth 1 --filter=blob:none origin "$REF"
  configure_sparse_checkout
  git -C "$DEST" checkout --force FETCH_HEAD
}

if [[ "${FORCE_CONTRIB_FETCH:-}" != "1" && -d "${DEST}/.git" && "$(git -C "$DEST" rev-parse HEAD 2>/dev/null || true)" == "$REF" ]]; then
  echo "Reusing pinned contrib ${REF:0:7} (set FORCE_CONTRIB_FETCH=1 to refetch)"
  configure_sparse_checkout
else
  checkout_contrib
fi

for f in settings.gradle.kts build.gradle.kts gradle.properties gradlew; do
  if [[ ! -f "${DEST}/${f}" ]]; then
    echo "Sparse checkout is missing ${DEST}/${f}. Set FORCE_CONTRIB_FETCH=1 and retry." >&2
    exit 1
  fi
done

# settings.gradle.kts includes every contrib module. Keep only what this
# datagen needs so a sparse checkout can compile.
python3 - "$DEST/settings.gradle.kts" <<'PY'
from pathlib import Path
import sys

path = Path(sys.argv[1])
keep = {":dependencyManagement", ":ibm-mq-metrics", ":custom-checks"}
out = []
for line in path.read_text().splitlines(True):
    stripped = line.strip()
    if stripped.startswith("include("):
        if any(name in stripped for name in keep):
            out.append(line)
        continue
    out.append(line)
path.write_text("".join(out))
PY

# Skip MQCMD_RESET_Q_STATS unless enq/deq/high-depth metrics are enabled.
# Those PCF commands reset queue statistics on the queue manager.
python3 - "$DEST/ibm-mq-metrics/src/main/java/io/opentelemetry/ibm/mq/metricscollector/QueueMetricsCollector.java" <<'PY'
from pathlib import Path
import sys

path = Path(sys.argv[1])
text = path.read_text()
if "isIbmMqMessageDeqCountEnabled()" in text and "ResetQStatsCmdCollector" in text:
    print("ResetQStats guard already present")
    raise SystemExit(0)

old = """    publishers.add(new InquireQStatusCmdCollector(queueBuddy));
    publishers.add(new ResetQStatsCmdCollector(queueBuddy));
"""
new = """    publishers.add(new InquireQStatusCmdCollector(queueBuddy));
    MetricsConfig metricsConfig = new MetricsConfig(config);
    if (metricsConfig.isIbmMqMessageDeqCountEnabled()
        || metricsConfig.isIbmMqMessageEnqCountEnabled()
        || metricsConfig.isIbmMqHighQueueDepthEnabled()) {
      publishers.add(new ResetQStatsCmdCollector(queueBuddy));
    }
"""
if old not in text:
    raise SystemExit("QueueMetricsCollector.java does not match expected ResetQStats hook")
if "import io.opentelemetry.ibm.mq.metrics.MetricsConfig;" not in text:
    text = text.replace(
        "import io.opentelemetry.ibm.mq.metrics.MetricProducer;\n",
        "import io.opentelemetry.ibm.mq.metrics.MetricProducer;\nimport io.opentelemetry.ibm.mq.metrics.MetricsConfig;\n",
        1,
    )
path.write_text(text.replace(old, new, 1))
print("Patched QueueMetricsCollector to skip MQCMD_RESET_Q_STATS when those metrics are disabled")
PY

echo "IBM MQ metrics source ready at ${DEST}"
