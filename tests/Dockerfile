FROM golang:1.24.4-alpine AS goose
RUN CGO_ENABLED=0 go install -ldflags='-s -w' github.com/pressly/goose/v3/cmd/goose@v3.24.3
FROM python:3.12.15-slim-bookworm
COPY --from=goose /go/bin/goose /usr/local/bin/goose
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /deps
COPY libs/requirements.txt libs/requirements.txt
COPY services/agent/requirements*.txt services/agent/
COPY services/parsing/requirements.txt services/parsing/
COPY services/gateway/requirements.txt services/gateway/
COPY services/llm/requirements.txt services/llm/
COPY services/memory/requirements.txt services/memory/
COPY services/guards/requirements.txt services/guards/
COPY requirements-dev.txt .
RUN pip install -r requirements-dev.txt
WORKDIR /repo
