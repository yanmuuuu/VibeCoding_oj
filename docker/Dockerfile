ARG UBUNTU_IMAGE=ubuntu:24.04
ARG PYTHON_IMAGE=python:3.12-slim
FROM ${UBUNTU_IMAGE} AS oj
ARG APT_MIRROR
RUN set -eu; if [ -n "$APT_MIRROR" ]; then sed -i -E "s#http://(archive|security).ubuntu.com/ubuntu/?#$APT_MIRROR#g" /etc/apt/sources.list.d/ubuntu.sources; fi; \
    apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends g++ python3 openjdk-17-jdk-headless libseccomp-dev make libmysqlclient-dev libssl-dev libargon2-dev libctemplate-dev zlib1g-dev curl ca-certificates && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY Makefile ./
COPY server/ server/
RUN make -j1 OPTFLAGS="-O1 --param ggc-min-expand=15 --param ggc-min-heapsize=32768" && find server -name '*.o' -delete && mkdir -p logs /tmp/oj && chown 1001:1001 logs /tmp/oj
COPY web/ web/
USER 1001:1001
CMD ["./vibeoj"]

FROM ${PYTHON_IMAGE} AS agent
WORKDIR /app
COPY agent/requirements.txt .
ARG PIP_INDEX_URL
RUN pip install --no-cache-dir -r requirements.txt
COPY agent/app/ app/
COPY agent/sql/ sql/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 1001:1001
CMD ["python","-m","app"]
