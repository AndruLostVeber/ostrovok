-- Слияние анонима с аккаунтом: поздние события старого user_id перенаправляются.
-- +goose Up
CREATE TABLE memory.user_aliases (from_id text PRIMARY KEY, to_id text NOT NULL REFERENCES memory.users(id) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now(), CHECK (from_id <> to_id));
CREATE INDEX user_aliases_to ON memory.user_aliases(to_id);

-- +goose Down
DROP TABLE memory.user_aliases;
