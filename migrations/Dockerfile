FROM golang:1.24.4-alpine AS goose
RUN CGO_ENABLED=0 go install -ldflags='-s -w' github.com/pressly/goose/v3/cmd/goose@v3.24.3
FROM pgvector/pgvector:pg16
COPY --from=goose /go/bin/goose /usr/local/bin/goose
COPY migrations /migrations
USER postgres
ENTRYPOINT ["sh", "/migrations/migrate.sh"]
