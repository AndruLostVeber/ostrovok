import { AlertTriangle, Car, ChevronDown, CloudRain, Plane, Sun, TrainFront, Waves } from "lucide-react";
import { useState } from "react";
import { hours, plural, rub, visaLabel } from "../../lib/format";
import type { DestinationCard, Rejected } from "../../types";

type Props = {
  items: DestinationCard[]; rejected?: Rejected[]; active: boolean; selectedId?: string | null;
  nights?: number | null; onSelect: (id: string) => void;
};

const tempTone = (t: number) => (t >= 27 ? "hot" : t >= 24 ? "warm" : t >= 20 ? "mild" : "cool");

export function DestinationCards({ items, rejected, active, selectedId, nights, onSelect }: Props) {
  const [showRejected, setShowRejected] = useState(false);
  return (
    <div className="dest">
      <div className="dest__grid">
        {items.map((d) => {
          const visa = visaLabel(d.visa);
          const chosen = selectedId === d.destination_id;
          return (
            <article key={d.destination_id} className={`card dest-card${chosen ? " is-chosen" : ""}`}>
              <header className={`dest-card__climate tone-${tempTone(d.climate.sea_c ?? d.climate.air_max_c)}`}>
                <div className="dest-card__place">
                  <h3>{d.city}</h3>
                  <span>{d.country}</span>
                </div>
                <div className="dest-card__temps">
                  {d.climate.sea_c !== null && (
                    <span title="Средняя температура воды"><Waves size={16} /> {Math.round(d.climate.sea_c)}°</span>
                  )}
                  <span title="Средний дневной максимум воздуха"><Sun size={16} /> {Math.round(d.climate.air_max_c)}°</span>
                  <span title="Дней с осадками в месяц"><CloudRain size={16} /> {Math.round(d.climate.rainy_days)}</span>
                </div>
              </header>
              <div className="dest-card__body">
                <div className="dest-card__facts">
                  {d.travel ? (
                    <span>
                      {d.travel.mode === "train" ? <TrainFront size={15} /> : <Plane size={15} />}
                      {hours(d.travel.hours)} · {d.travel.stops ? `${d.travel.stops} ${plural(d.travel.stops, "пересадка", "пересадки", "пересадок")}` : "прямой"}
                    </span>
                  ) : <span><Car size={15} /> дорога своя</span>}
                  <span className={`badge badge--${visa.tone}`}>{visa.text}</span>
                </div>
                <ul className="why">
                  {d.why.map((w) => <li key={w}>{w}</li>)}
                </ul>
                {d.warnings?.map((w) => (
                  <div key={w} className="warn-line"><AlertTriangle size={14} /> {w}</div>
                ))}
                <div className="dest-card__footer">
                  <div className="price">
                    <small>ориентир{nights ? ` за ${nights} ${plural(nights, "ночь", "ночи", "ночей")}` : ""}</small>
                    <b>от {rub(d.price_from_rub)}</b>
                  </div>
                  {active && (
                    <button type="button" className="btn btn--primary" onClick={() => onSelect(d.destination_id)}>
                      Показать варианты
                    </button>
                  )}
                  {chosen && !active && <span className="badge badge--brand">Выбрано</span>}
                </div>
              </div>
            </article>
          );
        })}
      </div>
      {!!rejected?.length && (
        <div className="rejected">
          <button type="button" className="link" onClick={() => setShowRejected((v) => !v)} aria-expanded={showRejected}>
            Почему не другие направления ({rejected.length}) <ChevronDown size={14} className={showRejected ? "rot" : ""} />
          </button>
          {showRejected && (
            <ul>
              {rejected.map((r) => <li key={r.destination_id}><b>{r.city}</b> — {r.reason}</li>)}
            </ul>
          )}
        </div>
      )}
      <p className="source">
        Погода — средние за этот месяц по Open-Meteo, 2023–2025. Отели — OpenStreetMap, цены и наличие — демо;
        перелёты и трансферы — синтетика, кроме помеченных цен из кэша Travelpayouts.
      </p>
    </div>
  );
}
