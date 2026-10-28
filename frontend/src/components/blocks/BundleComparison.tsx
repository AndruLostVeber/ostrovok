import {
  AlertTriangle, BedDouble, CableCar, Car, Check, CircleCheck, ExternalLink, MapPin, Minus, Plane, RotateCcw, Star,
  Link2, TrainFront, Utensils, Waves,
} from "lucide-react";
import { useState, type ReactNode } from "react";
import { cartLink } from "../../hooks/useTrip";
import { clock, day, decimal, duration, LABELS, MEALS, plural, ratingLabel, rub } from "../../lib/format";
import type { BundleCard, BundleItem, ConnectionCheck } from "../../types";

type Props = { items: BundleCard[]; active: boolean; selectedId?: string | null; onSelect: (id: string) => void };

// проверки, которые относятся к прилёту, и те, что к отъезду, — показываем их на своём месте таймлайна
const ARRIVAL_CHECKS = new Set(["arrival_vs_checkin", "night_arrival"]);

export function BundleComparison({ items, active, selectedId, onSelect }: Props) {
  return (
    <div className="bundles">
      {items.map((b) => (
        <Bundle key={b.bundle_id} b={b} active={active} chosen={selectedId === b.bundle_id} onSelect={onSelect} />
      ))}
    </div>
  );
}

function Bundle({ b, active, chosen, onSelect }: { b: BundleCard; active: boolean; chosen: boolean; onSelect: (id: string) => void }) {
  const arrival = b.checks.filter((c) => ARRIVAL_CHECKS.has(c.code));
  const departure = b.checks.filter((c) => !ARRIVAL_CHECKS.has(c.code));
  // предупреждения состыковок уже стоят на таймлайне — в «Рисках» их не повторяем
  const shown = new Set(b.checks.map((c) => c.message));
  const risks = b.explanation.risks.filter((r) => !shown.has(r));
  const byKind = Object.fromEntries(b.items.map((i) => [i.kind, i])) as Partial<Record<BundleItem["kind"], BundleItem>>;
  return (
    <article className={`card bundle bundle--${b.label}${chosen ? " is-chosen" : ""}`}>
      <header className="bundle__head">
        <span className={`badge badge--${b.label}`}>{LABELS[b.label]}</span>
        {b.label === "balanced" && <span className="bundle__pick">Советуем</span>}
        <div className="bundle__total">{rub(b.total_rub)}</div>
        <small>{b.title} · на всех: {byKind.outbound ? "дорога, трансферы, отель" : "только проживание"}</small>
      </header>

      {byKind.hotel && <HotelCard item={byKind.hotel} />}

      <ol className="timeline">
        {byKind.outbound && <Segment item={byKind.outbound} />}
        {byKind.transfer_in && <Transfer item={byKind.transfer_in} />}
        <Checks checks={arrival} />
        {byKind.hotel && <Hotel item={byKind.hotel} />}
        <Checks checks={departure} />
        {byKind.transfer_out && <Transfer item={byKind.transfer_out} />}
        {byKind.return && <Segment item={byKind.return} />}
      </ol>

      <Explain icon={<Check size={14} />} title="Почему" lines={b.explanation.why} tone="ok" />
      <Explain icon={<Minus size={14} />} title="Чем пожертвовали" lines={b.explanation.tradeoffs} tone="muted" />
      <Explain icon={<AlertTriangle size={14} />} title="Риски" lines={risks} tone="warn" />

      <BookingLinks bundle={b} withCart={active || chosen} />

      {active && (
        <button type="button" className={`btn ${b.label === "balanced" ? "btn--primary" : "btn--secondary"} bundle__cta`}
          onClick={() => onSelect(b.bundle_id)}>
          Выбрать за {rub(b.total_rub)}
        </button>
      )}
      {chosen && <div className="bundle__chosen"><CircleCheck size={16} /> В корзине</div>}
    </article>
  );
}

/** Ссылка ведёт на конкретный билет (?t=… от Travelpayouts), а не на поиск по дате. */
const ticketLink = (url: string) => /[?&]t=/.test(url);

/** Всё, из чего собран пакет, — ссылками на сайты (билеты на Aviasales, номер на Островке)
 * и ссылка на готовую корзину в приложении: откроет поездку с этим пакетом в корзине. */
export function BookingLinks({ bundle, sessionId, withCart = true }: { bundle: BundleCard; sessionId?: string; withCart?: boolean }) {
  const [copied, setCopied] = useState(false);
  const links = bundle.items.filter((i) => i.details?.booking_url).map((i) => ({
    url: i.details!.booking_url!,
    label: i.kind === "hotel" ? "Номер на Островке"
      : `${ticketLink(i.details!.booking_url!) ? "Билет" : "Билеты на дату"} ${i.kind === "outbound" ? "туда" : "обратно"}`,
  }));
  // у старых пакетов в истории чата корзины уже нет — ссылку даём только на актуальные
  const cart = withCart ? cartLink(bundle.bundle_id, sessionId) : null;
  if (!links.length && !cart) return null;
  const copy = () => {
    if (!cart) return;
    navigator.clipboard?.writeText(cart).then(() => setCopied(true), () => window.prompt("Ссылка на корзину", cart));
  };
  return (
    <div className="booking-links">
      {links.map((l) => (
        <a key={l.label} href={l.url} target="_blank" rel="noreferrer nofollow">{l.label} <ExternalLink size={12} /></a>
      ))}
      {cart && (
        <a href={cart} onClick={(e) => { e.preventDefault(); copy(); }} title={cart}>
          <Link2 size={13} /> {copied ? "Ссылка скопирована" : "Ссылка на корзину"}
        </a>
      )}
    </div>
  );
}

function Row({ icon, children, price }: { icon: ReactNode; children: ReactNode; price?: number }) {
  return (
    <li className="timeline__row">
      <span className="timeline__icon">{icon}</span>
      <div className="timeline__main">{children}</div>
      {price !== undefined && <span className="timeline__price">{rub(price)}</span>}
    </li>
  );
}

function Segment({ item }: { item: BundleItem }) {
  const d = item.details ?? {};
  const train = d.mode === "train";
  const real = d.source === "aviasales";
  const calendar = d.source === "aviasales_calendar";
  const exact = calendar && !d.price_note?.startsWith("оценка");
  const route = d.stops
    ? `пересадка${d.via ? ` в ${d.via === "IST" ? "Стамбуле" : d.via}` : ""}${d.layover_min ? `, ждать ${duration(d.layover_min)}` : ""}`
    : "без пересадок";
  return (
    <Row icon={train ? <TrainFront size={16} /> : <Plane size={16} />} price={item.price_rub}>
      <b>{item.kind === "outbound" ? "Туда" : "Обратно"} · {day(item.start_at)}</b>
      <span>{clock(item.start_at)} → {clock(item.end_at)} · {duration(d.duration_min)}</span>
      <small>
        {real && d.carrier ? `${d.carrier} · ` : ""}{route}
        {train || real || calendar ? "" : d.baggage ? " · с багажом" : " · без багажа"}
        {calendar ? " · время — ориентир" : ""}
      </small>
      {(real || calendar || d.booking_url) && (
        <span className="segment__source">
          {real && (
            <span className="segment__real" title={d.found_at ? `Цена найдена ${day(d.found_at)}` : undefined}>
              настоящая цена
            </span>
          )}
          {calendar && (
            <span className={exact ? "segment__real" : "segment__real segment__real--estimate"} title={d.price_note}>
              {exact ? "цена Aviasales" : "оценка по Aviasales"}
            </span>
          )}
          {d.booking_url && (
            <a href={d.booking_url} target="_blank" rel="noreferrer nofollow"
              title={ticketLink(d.booking_url) ? undefined : "Конкретный билет известен только для рейсов Travelpayouts — здесь поиск на эту дату"}>
              {ticketLink(d.booking_url) ? "Этот билет на Aviasales" : "Билеты на эту дату"} <ExternalLink size={12} />
            </a>
          )}
        </span>
      )}
    </Row>
  );
}

function Transfer({ item }: { item: BundleItem }) {
  return (
    <Row icon={<Car size={16} />} price={item.price_rub}>
      <span>{item.title.replace("(taxi)", "— такси").replace("(shuttle)", "— шаттл")} · {duration(item.details?.duration_min)}</span>
    </Row>
  );
}

const hotelName = (item: BundleItem) => item.title.replace(/\s*\d★$/, "");

function Stars({ n }: { n?: number }) {
  if (!n) return null;
  return (
    <span className="stars" aria-label={`${n} ${plural(n, "звезда", "звезды", "звёзд")}`}>
      {Array.from({ length: n }, (_, i) => <Star key={i} size={12} />)}
    </span>
  );
}

const KINDS: Record<string, string> = {
  hotel: "Отель", resort: "Курортный отель", apartment: "Апартаменты", guest_house: "Гостевой дом",
  hostel: "Хостел", motel: "Мотель", chalet: "Шале",
};

const distance = (m: number) => (m < 1000 ? `${m} м` : `${(m / 1000).toLocaleString("ru-RU", { maximumFractionDigits: 1 })} км`);

/** Карточка отеля в духе выдачи: тип и расположение, звёзды, блок номера с питанием и отменой.
 * Оценку гостей показываем, только если она есть в данных: у отелей из OpenStreetMap её нет. */
function HotelCard({ item }: { item: BundleItem }) {
  const d = item.details ?? {};
  const free = d.cancellation === "free";
  const demo = d.source === "osm";
  const live = d.source === "ostrovok";
  return (
    <section className="hotel">
      <div className="hotel__cover">
        <span className="hotel__kind">{KINDS[d.kind ?? "hotel"] ?? "Отель"}{d.district ? ` · ${d.district}` : ""}</span>
        <div className="hotel__badges">
          {d.to_beach_m != null && <span className="hotel__badge"><Waves size={14} /> до моря {distance(d.to_beach_m)}</span>}
          {d.to_lift_m != null && <span className="hotel__badge"><CableCar size={14} /> подъёмник {distance(d.to_lift_m)}</span>}
        </div>
      </div>
      <div className="hotel__head">
        <div className="hotel__name">
          <b>{hotelName(item)}</b>
          <Stars n={d.stars} />
          {d.address && <small><MapPin size={12} /> {d.address}</small>}
          {d.district_note && <small>{d.district_note}</small>}
        </div>
        {!!d.rating && (
          <div className="rating">
            <div className="rating__text"><b>{ratingLabel(d.rating)}</b></div>
            <span className="rating__flag">{decimal(d.rating)}</span>
          </div>
        )}
      </div>
      <div className="hotel__room">
        <div>
          <b>{d.room}</b>
          <small>{day(item.start_at)} – {day(item.end_at)}</small>
        </div>
        <ul className="hotel__perks">
          <li className={d.meal && d.meal !== "RO" ? "is-good" : ""}><Utensils size={14} /> {MEALS[d.meal ?? ""] ?? d.meal}</li>
          <li className={free ? "is-good" : ""}>
            <RotateCcw size={14} /> {free ? `Беспл. отмена до ${day(d.free_cancel_until ?? undefined)}` : "Невозвратный тариф"}
          </li>
        </ul>
        <div className="hotel__price">
          {demo && <span className="demo" title={d.price_note}>демо-цена</span>}
          {live && <span className="segment__real" title={d.price_note}>цена Островка</span>}
          <b>{rub(item.price_rub)}</b>
          <small>за проживание</small>
        </div>
      </div>
      {(d.website || d.osm_url || d.booking_url) && (
        <div className="hotel__source">
          {d.booking_url && (
            <a href={d.booking_url} target="_blank" rel="noreferrer nofollow">
              Номер на Островке <ExternalLink size={13} />
            </a>
          )}
          {d.website && (
            <a href={d.website.startsWith("http") ? d.website : `https://${d.website}`} target="_blank" rel="noreferrer">
              Сайт отеля <ExternalLink size={13} />
            </a>
          )}
          {d.osm_url && (
            <a href={d.osm_url} target="_blank" rel="noreferrer" title="Данные об отеле © участники OpenStreetMap, ODbL">
              На карте · © OpenStreetMap <ExternalLink size={13} />
            </a>
          )}
        </div>
      )}
    </section>
  );
}

function Hotel({ item }: { item: BundleItem }) {
  const d = item.details ?? {};
  return (
    <Row icon={<BedDouble size={16} />}>
      <b>Заселение {day(item.start_at)} с {d.checkin_time ?? clock(item.start_at)}</b>
      <small>выезд {day(item.end_at)} до {d.checkout_time ?? clock(item.end_at)}</small>
    </Row>
  );
}

function Checks({ checks }: { checks: ConnectionCheck[] }) {
  if (!checks.length) return null;
  return (
    <li className="timeline__checks">
      {checks.map((c) => (
        <span key={c.code} className={`check check--${c.status}`}>
          {c.status === "ok" ? <Check size={13} /> : <AlertTriangle size={13} />} {c.message}
        </span>
      ))}
    </li>
  );
}

function Explain({ icon, title, lines, tone }: { icon: ReactNode; title: string; lines: string[]; tone: string }) {
  if (!lines.length) return null;
  return (
    <section className={`explain explain--${tone}`}>
      <h4>{title}</h4>
      <ul>{lines.map((l) => <li key={l}>{icon}<span>{l}</span></li>)}</ul>
    </section>
  );
}
