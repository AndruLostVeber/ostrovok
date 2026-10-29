-- Аккаунты поверх анонимных пользователей: email, хэш пароля и токены входа.
-- +goose Up
ALTER TABLE gateway.users ADD COLUMN email text, ADD COLUMN password_hash text, ADD COLUMN registered_at timestamptz,
  ADD CONSTRAINT users_account CHECK ((email IS NULL) = (password_hash IS NULL));
CREATE UNIQUE INDEX users_email ON gateway.users(email) WHERE email IS NOT NULL;
CREATE TABLE gateway.auth_tokens(token_hash text PRIMARY KEY,
  user_id text NOT NULL REFERENCES gateway.users(id) ON DELETE CASCADE,
  created_at timestamptz NOT NULL DEFAULT now(), expires_at timestamptz NOT NULL);
CREATE INDEX auth_tokens_user ON gateway.auth_tokens(user_id);
CREATE TABLE gateway.auth_failures(id bigserial PRIMARY KEY, email text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now());
CREATE INDEX auth_failures_email_time ON gateway.auth_failures(email,created_at);

-- +goose Down
DROP TABLE gateway.auth_failures, gateway.auth_tokens;
DROP INDEX gateway.users_email;
ALTER TABLE gateway.users DROP CONSTRAINT users_account, DROP COLUMN registered_at, DROP COLUMN password_hash, DROP COLUMN email;
