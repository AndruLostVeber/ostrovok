# Контекст сборки — корень репозитория: серверу нужны data/seed и data/climate.json
FROM python:3.12.15-slim-bookworm AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
COPY mcp/requirements.txt .
RUN /opt/venv/bin/pip install -r requirements.txt

FROM python:3.12.15-slim-bookworm
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DATA_DIR=/app/data
RUN useradd --uid 10001 --no-create-home app
COPY --from=build /opt/venv /opt/venv
WORKDIR /app
COPY mcp/travel_mcp ./travel_mcp
COPY data/seed ./data/seed
COPY data/climate.json ./data/climate.json
COPY data/hotels ./data/hotels
COPY data/flights ./data/flights
# БД рейсов собирается из JSON при старте — каталогу нужна запись
RUN chown -R app ./data
USER app
EXPOSE 8002
CMD ["python", "-m", "travel_mcp.server"]
