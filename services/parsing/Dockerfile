FROM python:3.12.15-slim-bookworm AS common
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY libs/requirements.txt ./common-requirements.txt
RUN python -m venv /opt/venv && /opt/venv/bin/pip install -r common-requirements.txt
FROM common AS build
COPY services/parsing/requirements.txt ./requirements.txt
RUN /opt/venv/bin/pip install -r requirements.txt
FROM python:3.12.15-slim-bookworm
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/app/libs:/app/services/parsing DATA_DIR=/app/data
RUN useradd --uid 10001 --no-create-home app
COPY --from=build /opt/venv /opt/venv
WORKDIR /app
COPY libs ./libs
COPY api ./api
COPY scripts/generate_proto.py ./scripts/generate_proto.py
RUN python scripts/generate_proto.py && printf '#!/bin/sh\nexec python -m common.health_probe "$@"\n' > /usr/local/bin/grpc_health_probe && chmod +x /usr/local/bin/grpc_health_probe
COPY services/parsing ./services/parsing
COPY services/guards/policy.yaml ./services/guards/policy.yaml
COPY data ./data
RUN chown -R app ./data
USER app
CMD ["python", "-m", "travel_mcp.grpc_server"]
