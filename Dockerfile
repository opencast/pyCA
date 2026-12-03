# The base image tag is written out in full (no ARG) so that Dependabot can
# update it. Keep both stages on the same tag.
FROM python:3.15-slim-trixie AS build

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      gcc \
      libc6-dev \
      libcurl4-openssl-dev \
      libpq-dev \
      libssl-dev \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /usr/local/src
COPY . .
# Build pycurl against Debian's libcurl instead of the copy bundled in its
# wheel, so that libcurl receives security updates through the base image.
RUN python -m venv /opt/pyca \
 && /opt/pyca/bin/pip install --no-cache-dir --no-binary pycurl \
      . \
      gunicorn \
      psycopg2


FROM python:3.15-slim-trixie
LABEL org.opencontainers.image.title="pyCA" \
      org.opencontainers.image.description="Opencast Capture Agent" \
      org.opencontainers.image.source="https://github.com/opencast/pyCA" \
      org.opencontainers.image.licenses="LGPL-3.0-only"

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ffmpeg \
      libcurl4t64 \
      libpq5 \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --system --gid 800 pyca \
 && useradd --system --uid 800 --gid pyca --groups audio,video \
      --home-dir /var/lib/pyca --create-home pyca

COPY --from=build /opt/pyca /opt/pyca
ENV PATH=/opt/pyca/bin:$PATH

COPY etc/pyca.conf etc/gunicorn.conf.py /etc/pyca/
RUN echo 'bind = "0.0.0.0:8000"' >> /etc/pyca/gunicorn.conf.py

WORKDIR /var/lib/pyca
USER pyca
VOLUME [ "/var/lib/pyca" ]
EXPOSE 8000

ENTRYPOINT [ "pyca" ]
