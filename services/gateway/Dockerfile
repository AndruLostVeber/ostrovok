FROM python:3.12.15-slim-bookworm AS common
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY libs/requirements.txt ./common-requirements.txt
RUN python -m venv /opt/venv && /opt/venv/bin/pip install -r common-requirements.txt
FROM common AS build
COPY services/gateway/requirements.txt ./requirements.txt
RUN /opt/venv/bin/pip install -r requirements.txt
FROM python:3.12.15-slim-bookworm
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/app/libs:/app/services/gateway DATA_DIR=/app/data
RUN useradd --uid 10001 --no-create-home app
COPY --from=build /opt/venv /opt/venv
WORKDIR /app
COPY libs ./libs
COPY api ./api
COPY scripts/generate_proto.py ./scripts/generate_proto.py
RUN python scripts/generate_proto.py && printf '#!/bin/sh\nexec python -m common.health_probe "$@"\n' > /usr/local/bin/grpc_health_probe && chmod +x /usr/local/bin/grpc_health_probe
COPY services/gateway ./services/gateway
RUN mkdir -p /data && chown app /data
ENV DB_PATH=/data/app.db
USER app
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
