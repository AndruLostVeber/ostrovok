import {
  AlertTriangle, BedDouble, CalendarDays, Car, Check, ChevronDown, CircleCheck, CreditCard, Moon, Plane, PlaneTakeoff,
  ShoppingBag, SlidersHorizontal, Sun, Users, Wallet, Waves, X,
} from "lucide-react";
import { type ReactNode, useEffect, useState } from "react";
import type { Prefs } from "../../hooks/usePrefs";
import type { Trip } from "../../hooks/useTrip";
import { clock, day, hours, LABELS, plural, rub } from "../../lib/format";
import { type Season, SEASON_NAMES, tripSeason } from "../../lib/season";
import { budgetLabel, chosenDestination, originName, TRIP_TYPE_NAMES, whenLabel, whoLabel } from "../../lib/summary";
import type { BundleCard, PostPurchaseKind, Stage, TripState } from "../../types";
import { BookingLinks } from "../blocks/BundleComparison";
import { BriefEditor } from "./BriefEditor";
import { SeasonScene } from "./SeasonScene";

// add_transfer есть в API, но трансферы уже входят в каждый пакет — кнопку не показываем
const AFTER_PURCHASE: { kind: PostPurchaseKind; label: string }[] = [
  { kind: "early_checkin", label: "Ранний заезд" },
  { kind: "change_dates", label: "Сменить даты" },
];

const STAGES: { id: Stage; label: string }[] = [
  { id: "brief", label: "Условия" }, { id: "destinations", label: "Направление" }, { id: "options", label: "Варианты" },
  { id: "cart", label: "Корзина" }, { id: "ordered", label: "Оформлено" },
];

const tempTone = (t: number) => (t >= 27 ? "hot" : t >= 24 ? "warm" : t >= 20 ? "mild" : "cool");

type Props = { t: Trip; prefs: Prefs; onClose: () => void; onApplied: () => void };

/** Правая панель: сначала пустая, по ходу диалога собирает главное — куда, когда, кто едет, итоговый вариант. */
export function PlanPanel({ t, prefs, onClose, onApplied }: Props) {
  const trip = t.trip;
  const userWrote = t.messages.some((m) => m.role === "user");
  const bundle = t.order?.bundle ?? t.cart?.bundle ?? null;
  const empty = !trip || !userWrote;
  const season = empty ? null : tripSeason(trip, bundle);
  return (
    <aside className={`plan${season ? ` plan--season plan--${season}` : ""}`} aria-label="Поездка">
      <div className="plan__head">
        {!empty && <h2>Поездка</h2>}
        <button type="button" className="icon-btn" onClick={onClose} aria-label="Скрыть панель поездки"><X size={18} /></button>
      </div>

      {empty ? <p className="plan-empty">Здесь скоро что-то появится</p> : (
        <>
          <Progress stage={trip.stage} />
          <Where trip={trip} season={season} />
          <Facts trip={trip} bundle={bundle} />
          {t.order ? <OrderCard t={t} /> : t.cart?.bundle ? <CartCard t={t} defaultName={prefs.name} />
            : trip.bundles.length ? <ChooseHint bundles={trip.bundles} /> : null}
          <details className="plan__edit">
            <summary><SlidersHorizontal size={16} /> Изменить условия <ChevronDown size={16} className="chev" /></summary>
            <BriefEditor brief={trip.brief} busy={!!t.pending || trip.stage === "ordered"}
              onApply={(patch) => { t.updateBrief(patch); onApplied(); /* на телефоне показываем результат в чате */ }} />
          </details>
        </>
      )}
    </aside>
  );
}

function Progress({ stage }: { stage: Stage }) {
  const at = STAGES.findIndex((s) => s.id === stage);
  return (
    <div className="progress" aria-label={`Шаг ${at + 1} из ${STAGES.length}: ${STAGES[at].label}`}>
      <span className="progress__bar">{STAGES.map((s, i) => <i key={s.id} className={i <= at ? "done" : ""} />)}</span>
      <small>{STAGES[at].label}</small>
    </div>
  );
}

/** Куда: выбранное направление карточкой с погодой, иначе — что известно на этот момент.
 * Когда понятен месяц, карточка рисует сезон поездки: солнце и пляж, снег, весну или осень. */
function Where({ trip, season }: { trip: TripState; season: Season | null }) {
  const d = chosenDestination(trip);
  const scene = season && <SeasonScene season={season} />;
  const themed = season ? `where where--scene where--${season}` : null;
  if (d) {
    return (
      <section className={themed ?? `where tone-${tempTone(d.climate.sea_c ?? d.climate.air_max_c)}`}>
        {scene}
        <small>Куда{season && ` · ${SEASON_NAMES[season].toLowerCase()}`}</small>
        <h3>{d.city}</h3>
        <span className="where__country">{d.country}</span>
        <span className="where__meta">
          {d.climate.sea_c !== null && <span title="Средняя температура воды"><Waves size={15} /> {Math.round(d.climate.sea_c)}°</span>}
          <span title="Средний дневной максимум воздуха"><Sun size={15} /> {Math.round(d.climate.air_max_c)}°</span>
          {d.travel && <span><Plane size={15} /> {hours(d.travel.hours)}</span>}
        </span>
      </section>
    );
  }
  const b = trip.brief;
  const guess = b.wanted_destination ?? b.destination_scope ?? b.place_guess;
  return (
    <section className={themed ?? "where where--pending"}>
      {scene}
      <small>Куда{season && ` · ${SEASON_NAMES[season].toLowerCase()}`}</small>
      {trip.destinations.length ? (
        <>
          <h3>Выбираем из {trip.destinations.length}</h3>
          <span className="where__cands">{trip.destinations.map((x) => <span key={x.destination_id}>{x.city}</span>)}</span>
        </>
      ) : (
        <>
          <h3>{guess ? guess[0].toUpperCase() + guess.slice(1) : "Пока не выбрано"}</h3>
          <span className="where__country">{TRIP_TYPE_NAMES[b.trip_type]}</span>
        </>
      )}
    </section>
  );
}

function Facts({ trip, bundle }: { trip: TripState; bundle: BundleCard | null }) {
  const b = trip.brief;
  const assumed = (k: string) => b.assumptions.includes(k);
  const rows: { icon: ReactNode; label: string; value: string | null; assumed?: boolean }[] = [
    { icon: <CalendarDays size={18} />, label: "Когда", value: whenLabel(trip, bundle), assumed: !bundle && assumed("date_from") },
    { icon: <Moon size={18} />, label: "Сколько", value: b.nights ? `${b.nights} ${plural(b.nights, "ночь", "ночи", "ночей")}` : null, assumed: assumed("nights") },
    { icon: <Users size={18} />, label: "Кто едет", value: whoLabel(trip), assumed: assumed("adults") },
    {
      icon: <PlaneTakeoff size={18} />, label: "Откуда",
      value: b.transport === "none" ? "Дорога своя" : originName(b.origin_city), assumed: assumed("origin_city"),
    },
    { icon: <Wallet size={18} />, label: "Бюджет", value: budgetLabel(trip), assumed: assumed("budget_rub") },
  ];
  return (
    <ul className="facts">
      {rows.map((r) => (
        <li key={r.label} className={`${r.value ? "" : "is-unknown"}${r.assumed && r.value ? " is-assumed" : ""}`}>
          {r.icon}
          <small>{r.label}{r.assumed && r.value && <em title="Агент принял сам — поправьте в «Изменить условия»">по умолчанию</em>}</small>
          <b>{r.value ?? "уточняется"}</b>
        </li>
      ))}
    </ul>
  );
}

function ChooseHint({ bundles }: { bundles: BundleCard[] }) {
  const prices = bundles.map((x) => x.total_rub);
  return (
    <section className="choose">
      <b>Осталось выбрать вариант</b>
      <span>{bundles.length} {plural(bundles.length, "пакет", "пакета", "пакетов")} в чате: {bundles.map((x) => LABELS[x.label].toLowerCase()).join(", ")}</span>
      <span className="choose__range">{rub(Math.min(...prices))} — {rub(Math.max(...prices))}</span>
    </section>
  );
}

function Itinerary({ bundle }: { bundle: BundleCard }) {
  const out = bundle.items.find((i) => i.kind === "outbound");
  const hotel = bundle.items.find((i) => i.kind === "hotel");
  const back = bundle.items.find((i) => i.kind === "return");
  return (
    <ul className="itinerary">
      {out && <li><Plane size={14} /> {day(out.start_at)}, {clock(out.start_at)} → {clock(out.end_at)}</li>}
      {hotel && <li><BedDouble size={14} /> {hotel.title}</li>}
      {out ? <li><Car size={14} /> Трансферы туда и обратно</li> : <li><Car size={14} /> Дорога — своя</li>}
      {back && <li><Plane size={14} className="flip" /> {day(back.start_at)}, {clock(back.start_at)} → {clock(back.end_at)}</li>}
    </ul>
  );
}

function CartCard({ t, defaultName }: { t: Trip; defaultName: string }) {
  const cart = t.cart!;
  const [name, setName] = useState(defaultName);
  useEffect(() => setName((n) => n || defaultName), [defaultName]);
  return (
    <section className="plan__section cart">
      <h3><ShoppingBag size={16} /> Итоговый вариант</h3>
      <div className="cart__total"><span>{cart.bundle!.title}</span><b>{rub(cart.total_rub)}</b></div>
      <Itinerary bundle={cart.bundle!} />
      <BookingLinks bundle={cart.bundle!} />
      <div className="cart__checks">
        {cart.checks.map((c) => (
          <span key={c.code} className={`check check--${c.status}`}>
            {c.status === "ok" ? <Check size={13} /> : <AlertTriangle size={13} />} {c.message}
          </span>
        ))}
      </div>
      <form className="pay" onSubmit={(e) => { e.preventDefault(); t.pay(name.trim() || "Путешественник"); }}>
        <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Имя для брони (необязательно)" aria-label="Имя для брони" />
        <button type="submit" className="btn btn--primary" disabled={!cart.ready || !!t.pending}>
          <CreditCard size={16} /> Оплатить {rub(cart.total_rub)}
        </button>
        {!cart.ready && <small className="err">Состыковки не прошли проверку — выберите другой вариант.</small>}
      </form>
    </section>
  );
}

function OrderCard({ t }: { t: Trip }) {
  const order = t.order!;
  return (
    <section className="plan__section order">
      <div className="order__ok"><CircleCheck size={22} /> <div><b>Поездка оформлена</b><small>{rub(order.total_rub)}</small></div></div>
      <Itinerary bundle={order.bundle} />
      <h4>Что ещё можно сделать</h4>
      <div className="after">
        {AFTER_PURCHASE.map((a) => (
          <button key={a.kind} type="button" className="chip-btn" onClick={() => t.requestAfterPurchase(a.kind)}>{a.label}</button>
        ))}
      </div>
      {order.requests.map((r) => (
        <div key={r.id} className="notice notice--info"><span>{r.agent_note}</span></div>
      ))}
      <button type="button" className="link" onClick={t.newTrip}>Спланировать новую поездку</button>
    </section>
  );
}
