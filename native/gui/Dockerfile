FROM docker.io/library/python:3.14-slim@sha256:22eafb370920ad8b429e0aec3fff433e0669968519f5d60469d83729c138b28b AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.7@sha256:96f40d3904aad8d0bd010539001d36c8e2188b981e1334471a90c4a1d93bb490 /uv /usr/local/bin/uv

# 変換ワーカーと同じ公開CAの受け渡しを使い、依存をハッシュで検証する。
ENV UV_SYSTEM_CERTS=true UV_PYTHON_DOWNLOADS=never
COPY --chmod=644 infra/proxy/uv_sync.py /tmp/uv_sync.py
COPY infra/proxy/install_ca.py /tmp/install_ca.py
COPY native/gui/requirements.lock /tmp/requirements.lock
# 公開CAのハッシュをビルドキャッシュの入力とする。認証値は含めない。
ARG CORPORATE_CA_SHA256
RUN --mount=type=secret,id=corporate-ca,required=false \
    --mount=type=secret,id=python-index-config,target=/run/secrets/uv.toml,required=false \
    --mount=type=secret,id=python-index-auth,target=/run/secrets/pypi.netrc,required=false \
    python /tmp/install_ca.py --ca-file /run/secrets/corporate-ca \
        --expected-sha256 "${CORPORATE_CA_SHA256}" \
    && python /tmp/uv_sync.py /tmp/requirements.lock /opt/venv

FROM docker.io/library/python:3.14-slim@sha256:22eafb370920ad8b429e0aec3fff433e0669968519f5d60469d83729c138b28b
# 実行時の依存はビルドで確定済み。標準環境のpipと同梱wheelを除いておく。
RUN --network=none python -m pip --disable-pip-version-check uninstall --yes pip \
    && rm -rf /usr/local/lib/python3.14/ensurepip
COPY --from=build /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
COPY --from=build /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH" \
    HOME=/tmp \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    STREAMLIT_SERVER_HEADLESS=true \
    STREAMLIT_SERVER_ADDRESS=0.0.0.0 \
    STREAMLIT_SERVER_FILE_WATCHER_TYPE=none \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false
WORKDIR /opt/lakehouse-view
COPY --chmod=644 contracts/native/data-products.json ./data-products.json
COPY --chmod=644 native/gui/app.py native/gui/duckdb_gold.py ./
COPY --chmod=644 native/gui/theme.toml ./.streamlit/config.toml
RUN chmod 755 .streamlit
USER 10001:10001
CMD ["sh", "-c", "exec streamlit run app.py --browser.serverAddress \"$LAKEHOUSE_BROWSER_HOST\""]
