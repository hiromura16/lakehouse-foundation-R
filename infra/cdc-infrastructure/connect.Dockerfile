# Debeziumは公式の版タグを使い、取得時のダイジェストはCIで記録する。
FROM eclipse-temurin:21.0.13.1_2-jre-ubi9-minimal@sha256:5c7ee752acfcb8c3eb961eecb8ec4b489ba3a4fd908db01854d90d177f312acd AS jre
FROM quay.io/debezium/connect:3.7.1.Final
# JSON ConverterとSQL Server Connectorを残し、使用しない配布単位だけを除く。
# 特定JARの差し替えは行わず、Kafka Connectの実行環境を維持する。
USER root
RUN set -eux; \
    test -d /kafka/connect/debezium-connector-sqlserver; \
    rm -rf /kafka/connect/debezium-connector-oracle /kafka/external_libs/apicurio
USER kafka
COPY --from=jre /opt/java/openjdk /opt/stage3-java
ENV JAVA_HOME=/opt/stage3-java JAVA_VERSION=jdk-21.0.13.1+2 PATH=/opt/stage3-java/bin:${PATH}
RUN java -version
