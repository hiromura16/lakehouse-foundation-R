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
COPY infra/duckdb-ui/start.py ./
# 公式coreの名前解決を固定CLIに委ね、展開後の署名付きbytesを照合する。
RUN mkdir -p /opt/extensions /state/.duckdb /data && chown -R 65532:65532 /state && \
    HOME=/state /usr/local/bin/duckdb -init /dev/null -batch -bail \
    -c "SET extension_directory='/opt/extensions';" \
    -c "SET allow_community_extensions=false; SET allow_unsigned_extensions=false;" \
    -c "SET autoinstall_known_extensions=false; SET autoload_known_extensions=false;" \
    -c "INSTALL ui FROM core;" && \
    printf '%s  %s\n' \
    0312222117b062a9122fb47dc42580c6adf260d4b102537f918d1fd0ddc9fa88 \
    /opt/extensions/v2.0.1/linux_amd64/ui.duckdb_extension | sha256sum --check --strict
# 取得から分離して、署名を必須にした状態で同じローカルbytesだけをロードする。
RUN --network=none HOME=/state /usr/local/bin/duckdb -init /dev/null -batch -bail \
    -c "SET extension_directory='/opt/extensions';" \
    -c "SET allow_community_extensions=false; SET allow_unsigned_extensions=false;" \
    -c "SET autoinstall_known_extensions=false; SET autoload_known_extensions=false;" \
    -c "LOAD ui; SELECT version();" && chown -R 65532:65532 /state
ENV HOME=/state
USER 65532:65532
ENTRYPOINT ["python", "start.py"]
