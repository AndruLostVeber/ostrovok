import {
  AlertTriangle, BedDouble, CableCar, Car, Check, ChevronDown, Globe, MapPin, Minus, Plane, PlaneLanding, PlaneTakeoff,
  RotateCcw, ShoppingBag, Star, TrainFront, Utensils, Waves,
} from "lucide-react";
import type { ReactNode } from "react";
import { clock, day, decimal, duration, LABELS, MEALS, plural, ratingLabel, rub } from "../../lib/format";
import type { BundleCard, BundleItem, ConnectionCheck } from "../../types";

type Props = {
  items: BundleCard[]; active: boolean; selectedId?: string | null; onSelect: (id: string) => void; onOpenCart?: () => void;
};

// проверки, которые относятся к прилёту, и те, что к отъезду, — показываем их на своём месте таймлайна
const ARRIVAL_CHECKS = new Set(["arrival_vs_checkin", "night_arrival"]);

export function BundleComparison({ items, active, selectedId, onSelect, onOpenCart }: Props) {
  return (
    <div className="bundles">
      {items.map((b) => (
        <Bundle key={b.bundle_id} b={b} active={active} chosen={selectedId === b.bundle_id} onSelect={onSelect} onOpenCart={onOpenCart} />
      ))}
    </div>
  );
}

type BundleProps = { b: BundleCard; active: boolean; chosen: boolean; onSelect: (id: string) => void; onOpenCart?: () => void };

function Bundle({ b, active, chosen, onSelect, onOpenCart }: BundleProps) {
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

      <Explain icon={<Check size={14} />} title="Почему" lines={b.explanation.why} tone="ok" collapsed />
      <Explain icon={<Minus size={14} />} title="Чем пожертвовали" lines={b.explanation.tradeoffs} tone="muted" />
      <Explain icon={<AlertTriangle size={14} />} title="Риски" lines={risks} tone="warn" />

      <BookingLinks bundle={b} />

      {active && (
        <button type="button" className={`btn ${b.label === "balanced" ? "btn--primary" : "btn--secondary"} bundle__cta`}
          onClick={() => onSelect(b.bundle_id)}>
          Выбрать за {rub(b.total_rub)}
        </button>
      )}
      {chosen && onOpenCart && (
        <button type="button" className="btn btn--cart bundle__cta" onClick={onOpenCart}>
          <ShoppingBag size={16} /> Перейти в корзину
        </button>
      )}
    </article>
  );
}

/** Ссылка ведёт на конкретный билет (?t=… от Travelpayouts), а не на поиск по дате. */
const ticketLink = (url: string) => /[?&]t=/.test(url);

type LinkButton = { key: string; url: string; label: string; icon: ReactNode; title?: string; credit?: string; follow?: boolean };

/** Всё, из чего собран пакет, — кнопками на сайты: билеты на Aviasales, номер на Островке, сайт отеля, карта. */
export function BookingLinks({ bundle }: { bundle: BundleCard }) {
  const links: LinkButton[] = [];
  for (const i of bundle.items) {
    const d = i.details ?? {};
    if ((i.kind === "outbound" || i.kind === "return") && d.booking_url) {
      const exact = ticketLink(d.booking_url);
      links.push({
        key: i.kind, url: d.booking_url, label: `${exact ? "Билет" : "Билеты"} ${i.kind === "outbound" ? "туда" : "обратно"}`,
        icon: i.kind === "outbound" ? <PlaneTakeoff size={15} /> : <PlaneLanding size={15} />,
        title: exact ? "Этот билет на Aviasales" : "Билеты на эту дату на Aviasales",
      });
    }
    if (i.kind === "hotel") {
      if (d.booking_url) links.push({ key: "room", url: d.booking_url, label: "Номер на Островке", icon: <BedDouble size={15} /> });
      if (d.website) {
        links.push({ key: "site", url: d.website.startsWith("http") ? d.website : `https://${d.website}`, label: "Сайт отеля",
          icon: <Globe size={15} />, follow: true });
      }
      if (d.osm_url) {
        links.push({ key: "map", url: d.osm_url, label: "На карте", icon: <MapPin size={15} />, credit: "© OSM", follow: true,
          title: "Данные об отеле © участники OpenStreetMap, ODbL" });
      }
    }
  }
  if (!links.length) return null;
  // сначала дорога туда и обратно, потом всё про отель
  const order = ["outbound", "return", "room", "site", "map"];
  links.sort((a, b) => order.indexOf(a.key) - order.indexOf(b.key));
  return (
    <div className="link-buttons">
      {links.map((l) => (
        <a key={l.key} className="link-btn" href={l.url} target="_blank" rel={l.follow ? "noreferrer" : "noreferrer nofollow"} title={l.title}>
          {l.icon}{l.label}{l.credit && <small>{l.credit}</small>}
        </a>
      ))}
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
      </small>
      {(real || calendar) && (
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
        </div>
      </div>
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

/** Раздел объяснения; collapsed — свёрнут по умолчанию и раскрывается по клику на заголовок. */
function Explain({ icon, title, lines: raw, tone, collapsed }: { icon: ReactNode; title: string; lines: string[]; tone: string; collapsed?: boolean }) {
  // пустые строки от агента не рисуем — иначе остаётся заголовок с одиноким значком
  const lines = raw.filter((l) => l.trim());
  if (!lines.length) return null;
  const list = <ul>{lines.map((l) => <li key={l}>{icon}<span>{l}</span></li>)}</ul>;
  if (collapsed) {
    return (
      <details className={`explain explain--${tone} explain--fold`}>
        <summary><h4>{title}</h4><ChevronDown size={14} className="chev" /></summary>
        {list}
      </details>
    );
  }
  return (
    <section className={`explain explain--${tone}`}>
      <h4>{title}</h4>
      {list}
    </section>
  );
}
