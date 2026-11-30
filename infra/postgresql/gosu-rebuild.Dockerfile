# PostgreSQL本体・初期化手順・PGDATAを変えない、起動補助バイナリの検証候補。
FROM golang:1.26.11-alpine3.24@sha256:ecb67f987aa1a57794c91d19ade7ae0209f2f0f5496aaef9e6ae85ddf92d02ab AS builder
ENV CGO_ENABLED=0 GOTOOLCHAIN=local
RUN GOBIN=/out go install -trimpath -ldflags='-s -w' \
    github.com/tianon/gosu@29b939aa5bd4dc588af765b8248f6e39150d2565 \
    && go version -m /out/gosu

FROM postgres:18.7-alpine3.24@sha256:0115267ab5a509022df9319c77be365cef335adb71556c75f60f5360ee247e71
COPY --from=builder /out/gosu /usr/local/bin/gosu
RUN gosu --version && gosu postgres true && postgres --version
