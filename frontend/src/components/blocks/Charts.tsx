import { hours, LABELS, plural, rub } from "../../lib/format";
import type { BundleCard, BundleItem, DestinationCard } from "../../types";

// Цвета частей цены проверены валидатором палитры: различимы при дальтонизме и на белом фоне (≥ 3:1).
const PARTS: { key: string; label: string; kinds: BundleItem["kind"][] }[] = [
  { key: "road", label: "Дорога", kinds: ["outbound", "return"] },
  { key: "transfer", label: "Трансферы", kinds: ["transfer_in", "transfer_out"] },
  { key: "hotel", label: "Отель", kinds: ["hotel"] },
];

const pct = (part: number, total: number) => `${Math.round((part / total) * 100)}%`;

/** Направления одной шкалой цены: сразу видно, что дороже и что теплее. */
export function DestinationChart({ items, selectedId, nights }: { items: DestinationCard[]; selectedId?: string | null; nights?: number | null }) {
  if (items.length < 2) return null;
  const max = Math.max(...items.map((d) => d.price_from_rub));
  return (
    <figure className="card chart">
      <figcaption className="chart__head">
        <h4>Сравнение направлений</h4>
        <small>цена от, на всех{nights ? ` за ${nights} ${plural(nights, "ночь", "ночи", "ночей")}` : ""}</small>
      </figcaption>
      <ul className="bars">
        {items.map((d) => {
          const temps = [d.climate.sea_c !== null ? `вода ${Math.round(d.climate.sea_c)}°` : null, `воздух ${Math.round(d.climate.air_max_c)}°`]
            .filter(Boolean).join(" · ");
          const tip = `${d.city}: от ${rub(d.price_from_rub)} · ${temps}${d.travel ? ` · ${hours(d.travel.hours)} в пути` : ""}`;
          return (
            <li key={d.destination_id} className={selectedId === d.destination_id ? "is-chosen" : ""}>
              <span className="bars__label">{d.city}<small>{temps}</small></span>
              <span className="bars__track">
                <i className="bars__seg bars__seg--brand" style={{ width: `${(d.price_from_rub / max) * 100}%` }}
                  data-tip={tip} tabIndex={0} aria-label={tip} />
              </span>
              <span className="bars__value">{rub(d.price_from_rub)}</span>
            </li>
          );
        })}
      </ul>
    </figure>
  );
}

/** Из чего складывается цена каждого пакета — одна шкала на все три. */
export function BundleChart({ items, selectedId }: { items: BundleCard[]; selectedId?: string | null }) {
  if (items.length < 2) return null;
  const max = Math.max(...items.map((b) => b.total_rub));
  const sums = items.map((b) => PARTS.map((p) => b.items.filter((i) => p.kinds.includes(i.kind)).reduce((s, i) => s + i.price_rub, 0)));
  const present = PARTS.filter((_, k) => sums.some((row) => row[k] > 0));
  return (
    <figure className="card chart">
      <figcaption className="chart__head">
        <h4>Из чего складывается цена</h4>
        <span className="legend">
          {present.map((p) => <span key={p.key}><i className={`swatch swatch--${p.key}`} />{p.label}</span>)}
        </span>
      </figcaption>
      <ul className="bars">
        {items.map((b, n) => (
          <li key={b.bundle_id} className={selectedId === b.bundle_id ? "is-chosen" : ""}>
            <span className="bars__label">{LABELS[b.label]}<small>{b.items.find((i) => i.kind === "hotel")?.title ?? b.title}</small></span>
            <span className="bars__track" style={{ width: `${(b.total_rub / max) * 100}%` }}>
              {PARTS.map((p, k) => {
                const v = sums[n][k];
                if (!v) return null;
                const tip = `${p.label}: ${rub(v)} · ${pct(v, b.total_rub)}`;
                return <i key={p.key} className={`bars__seg bars__seg--${p.key}`} style={{ flexGrow: v }} data-tip={tip} tabIndex={0} aria-label={tip} />;
              })}
            </span>
            <span className="bars__value">{rub(b.total_rub)}</span>
          </li>
        ))}
      </ul>
    </figure>
  );
}
