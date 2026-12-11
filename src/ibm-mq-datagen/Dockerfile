# Builds OpenTelemetry Java contrib ibm-mq-metrics (ibm.mq.*).
# Fetches pinned contrib SHA during docker build (see scripts/fetch-ibm-mq-metrics.sh).

FROM eclipse-temurin:21-jdk-jammy@sha256:4b1a74fbffbe6b4e7b6f0171a472478282fb463790a51edf10e465d578f22b69 AS build

RUN apt-get update && apt-get install -y --no-install-recommends git python3 ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /src
# CI docker context is the repo root (prod-build-images.yml context: .).
COPY src/ibm-mq-datagen/scripts/fetch-ibm-mq-metrics.sh /tmp/fetch-ibm-mq-metrics.sh
# Clone into a subdirectory. fetch-ibm-mq-metrics.sh does `rm -rf $CONTRIB_SRC`
# on first checkout; that must not be WORKDIR or later `./gradlew` is gone.
ENV CONTRIB_SRC=/src/contrib
RUN chmod +x /tmp/fetch-ibm-mq-metrics.sh && /tmp/fetch-ibm-mq-metrics.sh \
    && cd "$CONTRIB_SRC" \
    && chmod +x ./gradlew \
    && ./gradlew --no-daemon :ibm-mq-metrics:shadowJar -x test -PdisableErrorProne=true \
    && jar="$(find ibm-mq-metrics/build/libs -name '*-all.jar' | head -n1)" \
    && test -n "$jar" \
    && cp "$jar" /tmp/ibm-mq-metrics-all.jar \
    && find /root/.gradle/caches -name 'com.ibm.mq.allclient-*.jar' | head -n1 | xargs -I{} cp {} /tmp/com.ibm.mq.allclient.jar

FROM eclipse-temurin:21-jre-jammy@sha256:1eac8b8fee11ca7d6725a48bc5d41992ed1561504ebae25490d2d062847e8269

RUN apt-get update \
    && apt-get install -y --no-install-recommends gettext-base \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10001 mqmon \
    && useradd --system --uid 10001 --gid mqmon --home /app --shell /usr/sbin/nologin admin \
    && mkdir -p /app/logs \
    && chown -R 10001:10001 /app

WORKDIR /app

COPY --from=build --chown=10001:10001 /tmp/ibm-mq-metrics-all.jar /app/ibm-mq-metrics-all.jar
COPY --from=build --chown=10001:10001 /tmp/com.ibm.mq.allclient.jar /app/com.ibm.mq.allclient.jar
COPY --chown=10001:10001 src/ibm-mq-datagen/docker-entrypoint.sh /app/docker-entrypoint.sh
COPY --chown=10001:10001 src/ibm-mq-datagen/config/monitor-config.yml.template /app/config.yml.template

RUN chmod 0755 /app/docker-entrypoint.sh

USER 10001:10001

ENTRYPOINT ["/app/docker-entrypoint.sh"]
