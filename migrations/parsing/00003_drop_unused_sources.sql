-- Календарь Aviasales и регионы Островка удалены вместе с их парсерами.

-- +goose Up
DROP TABLE parsing.price_calendar, parsing.hotel_region;

-- +goose Down
CREATE TABLE parsing.price_calendar (
    source text, origin text, destination text, period text, day date, price_rub bigint NOT NULL,
    fetched_at timestamptz NOT NULL, PRIMARY KEY(source,origin,destination,period,day));
CREATE TABLE parsing.hotel_region (
    destination_id text PRIMARY KEY, region jsonb, fetched_at timestamptz NOT NULL);
