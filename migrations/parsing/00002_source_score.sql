-- +goose Up
CREATE TABLE parsing.source_score (
    source text NOT NULL, kind text NOT NULL, success_rate double precision NOT NULL,
    completeness double precision NOT NULL, coverage double precision NOT NULL,
    price_accuracy double precision NOT NULL, p50_latency double precision NOT NULL,
    score double precision NOT NULL, samples integer NOT NULL,
    calculated_at timestamptz NOT NULL, PRIMARY KEY(source,kind));
ALTER TABLE parsing.offer DROP CONSTRAINT offer_kind_check;
ALTER TABLE parsing.offer ADD CONSTRAINT offer_kind_check CHECK
  (kind IN ('flight','train','hotel','transfer','activity','catalog'));

-- +goose Down
DELETE FROM parsing.offer WHERE kind='catalog';
ALTER TABLE parsing.offer DROP CONSTRAINT offer_kind_check;
ALTER TABLE parsing.offer ADD CONSTRAINT offer_kind_check CHECK (kind IN ('flight','train','hotel','transfer','activity'));
DROP TABLE parsing.source_score;
