FROM docker.io/duckdb/duckdb:2.0.1@sha256:81200e5c153c6380ddf187f39e1a55b13a2dbf4bcf4a552f54c9fb2d2d4945cf AS official

FROM docker.io/library/python:3.14-slim@sha256:22eafb370920ad8b429e0aec3fff433e0669968519f5d60469d83729c138b28b AS relay
WORKDIR /opt/duckdb-ui
COPY infra/duckdb-ui/relay.py .
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 65532:65532
ENTRYPOINT ["python", "relay.py"]

FROM relay AS engine
USER 0:0
COPY --from=official /duckdb /usr/local/bin/duckdb
COPY infra/duckdb-ui/fetch.py infra/duckdb-ui/start.py ./
RUN mkdir -p /opt/extensions /state/.duckdb /data && chown -R 65532:65532 /state && \
    python fetch.py
RUN --network=none HOME=/state duckdb -init /dev/null -batch -bail -c \
    "SET extension_directory='/opt/extensions'; INSTALL '/tmp/ui.duckdb_extension'; LOAD ui; SELECT version();" && \
    rm /tmp/ui.duckdb_extension && chown -R 65532:65532 /state
ENV HOME=/state
USER 65532:65532
ENTRYPOINT ["python", "start.py"]
