-- Надёжный приём outbox до реализации производных STM/LTM.

-- +goose Up
CREATE TABLE memory.inbox(event_id text PRIMARY KEY,topic text NOT NULL,payload jsonb NOT NULL,received_at timestamptz NOT NULL DEFAULT now());

-- +goose Down
DROP TABLE memory.inbox;
