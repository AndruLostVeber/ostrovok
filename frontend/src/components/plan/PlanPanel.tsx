import { AlertTriangle, BedDouble, Car, Check, CircleCheck, CreditCard, Plane, ShoppingBag, SlidersHorizontal, X } from "lucide-react";
import { useState } from "react";
import type { Trip } from "../../hooks/useTrip";
import { clock, day, rub } from "../../lib/format";
import type { BundleCard, PostPurchaseKind } from "../../types";
import { BookingLinks } from "../blocks/BundleComparison";
import { BriefEditor } from "./BriefEditor";

// add_transfer есть в API, но трансферы уже входят в каждый пакет — кнопку не показываем
const AFTER_PURCHASE: { kind: PostPurchaseKind; label: string }[] = [
  { kind: "early_checkin", label: "Ранний заезд" },
  { kind: "change_dates", label: "Сменить даты" },
];

export function PlanPanel({ t, onClose }: { t: Trip; onClose?: () => void }) {
  const brief = t.trip?.brief;
  const hasBrief = !!brief && (brief.month || brief.origin_city || brief.trip_type !== "any" || brief.children_ages.length);
  return (
    <aside className="plan" aria-label="План поездки">
      <div className="plan__head">
        <h2>План поездки</h2>
        {onClose && <button type="button" className="icon-btn" onClick={onClose} aria-label="Закрыть план"><X size={18} /></button>}
      </div>

      {t.order ? <OrderCard t={t} /> : t.cart?.bundle ? <CartCard t={t} /> : null}

      <section className="plan__section">
        <h3><SlidersHorizontal size={16} /> Условия</h3>
        {hasBrief && brief ? (
          <>
            <p className="hint">Пунктиром — то, что агент принял сам. Поправьте и пересоберите план.</p>
            <BriefEditor brief={brief} busy={!!t.pending || t.trip?.stage === "ordered"}
              onApply={(patch) => { t.updateBrief(patch); onClose?.(); /* на телефоне показываем результат в чате */ }} />
          </>
        ) : (
          <p className="hint">Опишите поездку в чате — здесь появятся условия, которые понял агент.</p>
        )}
      </section>
    </aside>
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

function CartCard({ t }: { t: Trip }) {
  const cart = t.cart!;
  const [name, setName] = useState("");
  return (
    <section className="plan__section cart">
      <h3><ShoppingBag size={16} /> Корзина</h3>
      <div className="cart__total"><span>{cart.bundle!.title}</span><b>{rub(cart.total_rub)}</b></div>
      <Itinerary bundle={cart.bundle!} />
      <BookingLinks bundle={cart.bundle!} sessionId={t.sessionId} />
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
        <small>Оплата имитируется — деньги не списываются.</small>
        {!cart.ready && <small className="err">Состыковки не прошли проверку — выберите другой вариант.</small>}
      </form>
    </section>
  );
}

function OrderCard({ t }: { t: Trip }) {
  const order = t.order!;
  return (
    <section className="plan__section order">
      <div className="order__ok"><CircleCheck size={22} /> <div><b>Поездка оформлена</b><small>Заказ {order.order_id} · {rub(order.total_rub)}</small></div></div>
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
