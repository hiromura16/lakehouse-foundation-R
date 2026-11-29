# 収集器と試験ランタイムを、それぞれ不変イメージから取得する。
FROM docker.io/library/telegraf:1.40.4@sha256:ed12bf60e0d634c48d403ed02ae8b67fb3f885cbd939c4d4ba7ea05c05a4741a AS telegraf
FROM docker.io/library/python:3.14-slim@sha256:22eafb370920ad8b429e0aec3fff433e0669968519f5d60469d83729c138b28b
COPY --from=telegraf /usr/bin/telegraf /usr/local/bin/telegraf
COPY --chmod=644 rtu_fixture.py telegraf-reference.toml /opt/fixture/
RUN chmod 0755 /opt/fixture
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 GOMAXPROCS=1
USER 10001:10001
ENTRYPOINT ["python", "/opt/fixture/rtu_fixture.py"]
