import { AlertTriangle, BedDouble, Car, Check, CircleCheck, Minus, Plane, Star, TrainFront } from "lucide-react";
import type { ReactNode } from "react";
import { clock, day, duration, LABELS, MEALS, rub } from "../../lib/format";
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
        <small>{b.title} · на всех: дорога, трансферы, отель</small>
      </header>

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
  const route = d.stops
    ? `пересадка${d.via ? ` в ${d.via === "IST" ? "Стамбуле" : d.via}` : ""}${d.layover_min ? `, ждать ${duration(d.layover_min)}` : ""}`
    : "без пересадок";
  return (
    <Row icon={train ? <TrainFront size={16} /> : <Plane size={16} />} price={item.price_rub}>
      <b>{item.kind === "outbound" ? "Туда" : "Обратно"} · {day(item.start_at)}</b>
      <span>{clock(item.start_at)} → {clock(item.end_at)} · {duration(d.duration_min)}</span>
      <small>{route}{train ? "" : d.baggage ? " · с багажом" : " · без багажа"}</small>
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

function Hotel({ item }: { item: BundleItem }) {
  const d = item.details ?? {};
  const name = item.title.replace(/\s*\d★$/, "");
  return (
    <Row icon={<BedDouble size={16} />} price={item.price_rub}>
      <b>{name} <span className="stars" aria-label={`${d.stars} звезды`}>{Array.from({ length: d.stars ?? 0 }, (_, i) => <Star key={i} size={11} />)}</span></b>
      <span>{d.room} · {MEALS[d.meal ?? ""] ?? d.meal}{d.rating ? ` · рейтинг ${d.rating}` : ""}</span>
      <small>
        {day(item.start_at)} – {day(item.end_at)}
        {d.to_beach_m != null ? ` · до пляжа ${d.to_beach_m} м` : ""}
        {d.cancellation === "free" ? ` · бесплатная отмена до ${day(d.free_cancel_until ?? undefined)}` : " · невозвратный"}
      </small>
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
