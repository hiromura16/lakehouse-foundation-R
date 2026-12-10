# Debeziumは公式配布のlinux/amd64 manifest digestを固定する。
FROM eclipse-temurin:21.0.13.1_2-jre-ubi9-minimal@sha256:fa0a977a72b614d76ac4b73c740e87d3fa59ab325d98bd25b35f5dfb31a4e7b9 AS jre
FROM scratch AS fedora_updates
ADD --checksum=sha256:5713c5b5a25953f9846a52cd63846aee418745906d3bf5b5e91105848f0688ed https://kojipkgs.fedoraproject.org/packages/java-25-openjdk/25.0.5.1.2/1.1.fc44/data/signed/6d9f90a6/x86_64/java-25-openjdk-25.0.5.1.2-1.1.fc44.x86_64.rpm /rpms/
ADD --checksum=sha256:c92fd5cbe09f5e19f864491ef5c4945efce8914425bafe6aa09e10d44d162b02 https://kojipkgs.fedoraproject.org/packages/java-25-openjdk/25.0.5.1.2/1.1.fc44/data/signed/6d9f90a6/x86_64/java-25-openjdk-crypto-adapter-25.0.5.1.2-1.1.fc44.x86_64.rpm /rpms/
ADD --checksum=sha256:2bd6f1adbe89eb169cb0018325297e180217a793b17e76e2e1b577446b5f0768 https://kojipkgs.fedoraproject.org/packages/java-25-openjdk/25.0.5.1.2/1.1.fc44/data/signed/6d9f90a6/x86_64/java-25-openjdk-headless-25.0.5.1.2-1.1.fc44.x86_64.rpm /rpms/
ADD --checksum=sha256:26d7e9a5f88c9b62128af0b217f17b88ecc8c92214cabfa240c5223fed50b0f3 https://kojipkgs.fedoraproject.org/packages/krb5/1.22.3/1.fc44/data/signed/6d9f90a6/x86_64/krb5-libs-1.22.3-1.fc44.x86_64.rpm /rpms/
ADD --checksum=sha256:b196dd25575eb9a3bfb44c23ebe7a287fe2d8cb74cabdc20f44b0ad1d5aaaa71 https://kojipkgs.fedoraproject.org/packages/gpgme/2.0.1/6.fc44/data/signed/6d9f90a6/x86_64/gpgme-2.0.1-6.fc44.x86_64.rpm /rpms/
ADD --checksum=sha256:8b4d85b0771265f29253d38ed4fb868b24360e77fa59de34d5335ae57beb2210 https://kojipkgs.fedoraproject.org/packages/gpgme/2.0.1/6.fc44/data/signed/6d9f90a6/x86_64/gpgmepp-2.0.1-6.fc44.x86_64.rpm /rpms/
# curl/libcurlは署名確認済みの-16だけを最終版とし、固定した上流の-14だけを元版とする。
# それ以外の版は、既存の厳密なRPM照合で停止する。
ADD --checksum=sha256:1d0177c83a4d0e59ca479050b57a459564db51f021b5d1a3c113921341a08d7e https://kojipkgs.fedoraproject.org/packages/curl/8.18.0/16.fc44/data/signed/6d9f90a6/x86_64/curl-8.18.0-16.fc44.x86_64.rpm /rpms/
ADD --checksum=sha256:789f817c59ddd078a68dd3d2bbbc53a45602fc883fd057023d5b3277a1246bf8 https://kojipkgs.fedoraproject.org/packages/curl/8.18.0/16.fc44/data/signed/6d9f90a6/x86_64/libcurl-8.18.0-16.fc44.x86_64.rpm /rpms/
# -16のlibcurlが要求する依存も同じ署名・固定ハッシュで照合する。
ADD --checksum=sha256:8bd2d56f439e93258ea923a0f2074b900acebb51eefaf63dd9d0c53897e1a75b https://kojipkgs.fedoraproject.org/packages/nghttp3/1.19.0/1.fc44/data/signed/6d9f90a6/x86_64/libnghttp3-1.19.0-1.fc44.x86_64.rpm /rpms/
FROM quay.io/debezium/connect:3.6.4.Final@sha256:cecf42220fa266a1e61352d64f21fb90f993982bd7245692c434cda7b8a4e35d
# JSON ConverterとSQL Server Connectorを残し、使用しない配布単位だけを除く。
# 特定JARの差し替えは行わず、Kafka Connectの実行環境を維持する。
USER root
RUN --network=none --mount=type=bind,from=fedora_updates,source=/rpms,target=/tmp/fedora-rpms \
    --mount=type=bind,source=verify-fedora-rpms.sh,target=/tmp/verify-fedora-rpms.sh \
    --mount=type=bind,source=fedora-rpms.lock,target=/tmp/fedora-rpms.lock \
    sh /tmp/verify-fedora-rpms.sh apply /tmp/fedora-rpms.lock /tmp/fedora-rpms
RUN set -eux; \
    test -d /kafka/connect/debezium-connector-sqlserver; \
    rm -rf /kafka/connect/debezium-connector-oracle /kafka/external_libs/apicurio
USER kafka
COPY --from=jre /opt/java/openjdk /opt/connect-java
ENV JAVA_HOME=/opt/connect-java JAVA_VERSION=jdk-21.0.13.1+2 PATH=/opt/connect-java/bin:${PATH}
RUN --network=none --mount=type=bind,source=verify-fedora-rpms.sh,target=/tmp/verify-fedora-rpms.sh \
    --mount=type=bind,source=fedora-rpms.lock,target=/tmp/fedora-rpms.lock \
    sh /tmp/verify-fedora-rpms.sh check /tmp/fedora-rpms.lock \
    && test "$(id -un)" = kafka \
    && test "$(command -v java)" = /opt/connect-java/bin/java \
    && java -version
