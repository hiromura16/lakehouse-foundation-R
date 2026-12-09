# linux/amd64専用。最終段には公式イメージとの差分1ファイルだけを置く。
FROM --platform=linux/amd64 docker.io/library/postgres:18.7-alpine3.24@sha256:68e33adb18d9962952f00d5e3b8644305e10e375f98dd652bf6ee6a1836314ba AS build-gosu

ADD --checksum=sha256:7226736c2339719cda28fbf3a54d71aa63bcefe376e98cef00034268dab24840 https://go.dev/dl/go1.27.4.linux-amd64.tar.gz /inputs/go.tar.gz
ADD --checksum=sha256:2b70da8a5480fafedc16bb1fc91b572f064d03df736cbd91a616af2f1b66ab51 https://codeload.github.com/tianon/gosu/tar.gz/29b939aa5bd4dc588af765b8248f6e39150d2565 /inputs/gosu.tar.gz

ENV PATH="/opt/go/bin:$PATH" \
    GOENV=off GOWORK=off GOTOOLCHAIN=local \
    GOPROXY=https://proxy.golang.org GOSUMDB=sum.golang.org \
    GOOS=linux GOARCH=amd64 CGO_ENABLED=0

WORKDIR /source
RUN set -eu; \
    mkdir /opt/go /out; \
    tar -xzf /inputs/go.tar.gz -C /opt/go --strip-components=1; \
    tar -xzf /inputs/gosu.tar.gz -C /source --strip-components=1; \
    test "$(go version)" = "go version go1.27.4 linux/amd64"; \
    go mod download; \
    go mod verify

RUN --network=none set -eu; \
    go build -mod=readonly -trimpath -buildvcs=false \
      -ldflags="-s -w -buildid=" -o /out/gosu .; \
    test "$(/out/gosu --version)" = "1.20 (go1.27.4 on linux/amd64; gc)"; \
    test "$(/out/gosu nobody id -u)" = "$(id -u nobody)"

FROM --platform=linux/amd64 docker.io/library/postgres:18.7-alpine3.24@sha256:68e33adb18d9962952f00d5e3b8644305e10e375f98dd652bf6ee6a1836314ba
COPY --from=build-gosu --chown=0:0 --chmod=0755 /out/gosu /usr/local/bin/gosu
