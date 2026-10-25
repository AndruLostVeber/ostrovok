import { useState } from "react";
import type { Action, Block, BundleCard, DestinationCard } from "./types";

const rub = (n: number) => `${n.toLocaleString("ru-RU")} ₽`;
const time = (iso?: string) => (iso ? new Date(iso).toLocaleString("ru-RU", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }) : "");

type Props = { block: Block; onAction: (a: Action) => void; disabled: boolean };

export function BlockView({ block, onAction, disabled }: Props) {
  switch (block.type) {
    case "brief_summary":
      return (
        <div className="chips">
          {block.chips.map((c) => (
            <span key={c.slot} className={c.assumed ? "chip assumed" : "chip"} title={c.assumed ? "Принято по умолчанию" : ""}>
              {c.label}
            </span>
          ))}
        </div>
      );
    case "question_card":
      return <QuestionCard block={block} onAction={onAction} disabled={disabled} />;
    case "destination_cards":
      return (
        <div className="cards">
          {block.items.map((d) => (
            <Destination key={d.destination_id} d={d} disabled={disabled}
              onPick={() => onAction({ type: "select_destination", destination_id: d.destination_id })} />
          ))}
        </div>
      );
    case "bundle_comparison":
      return (
        <div className="cards">
          {block.items.map((b) => (
            <Bundle key={b.bundle_id} b={b} disabled={disabled}
              onPick={() => onAction({ type: "select_bundle", bundle_id: b.bundle_id })} />
          ))}
        </div>
      );
    case "plan_diff":
      return (
        <div className="diff">
          <b>Что изменилось</b>
          {block.changes.length === 0 && <div>Цены не изменились</div>}
          {block.changes.map((c) => (
            <div key={c.field}>{c.label}: <s>{c.before}</s> → <b>{c.after}</b></div>
          ))}
        </div>
      );
    case "notice":
      return <div className={`notice ${block.level}`}>{block.text}</div>;
  }
}

function QuestionCard({ block, onAction, disabled }: { block: Extract<Block, { type: "question_card" }>; onAction: (a: Action) => void; disabled: boolean }) {
  const [text, setText] = useState("");
  return (
    <div className="card question">
      <div className="card-title">{block.title}</div>
      <div className="muted">{block.question}</div>
      <div className="options">
        {block.options.map((o) => (
          <button key={o.id} disabled={disabled}
            onClick={() => onAction({ type: "answer_question", question_id: block.question_id, option_ids: [o.id] })}>
            {o.label}
          </button>
        ))}
      </div>
      {block.allow_free_text && (
        <form className="free" onSubmit={(e) => { e.preventDefault(); if (text.trim()) onAction({ type: "answer_question", question_id: block.question_id, free_text: text }); }}>
          <input value={text} onChange={(e) => setText(e.target.value)} placeholder="Свой вариант" disabled={disabled} />
        </form>
      )}
      {!block.required && (
        <button className="link" disabled={disabled} onClick={() => onAction({ type: "skip_question", question_id: block.question_id })}>
          Пропустить
        </button>
      )}
    </div>
  );
}

function Destination({ d, onPick, disabled }: { d: DestinationCard; onPick: () => void; disabled: boolean }) {
  return (
    <div className="card">
      <div className="card-title">{d.city}, {d.country}</div>
      <div className="weather">
        ☀️ {Math.round(d.climate.air_max_c)}°{d.climate.sea_c !== null && <> · 🌊 {Math.round(d.climate.sea_c)}°</>} · ✈️ {d.travel.hours} ч
      </div>
      <ul>{d.why.map((w) => <li key={w}>{w}</li>)}</ul>
      {d.warnings?.map((w) => <div key={w} className="warn">⚠ {w}</div>)}
      <div className="muted">Виза: {d.visa.note ?? d.visa.regime}</div>
      <button disabled={disabled} onClick={onPick}>Выбрать · от {rub(d.price_from_rub)}</button>
    </div>
  );
}

function Bundle({ b, onPick, disabled }: { b: BundleCard; onPick: () => void; disabled: boolean }) {
  return (
    <div className="card">
      <div className="card-title">{b.title} · {rub(b.total_rub)}</div>
      <ul className="items">
        {b.items.map((i) => (
          <li key={i.kind}><span>{i.title}</span> <span className="muted">{time(i.start_at)}</span> <span>{rub(i.price_rub)}</span></li>
        ))}
      </ul>
      <Section title="Почему" lines={b.explanation.why} />
      <Section title="Чем пожертвовали" lines={b.explanation.tradeoffs} />
      <Section title="Риски" lines={b.explanation.risks} cls="warn" />
      <div className="checks">
        {b.checks.map((c) => <div key={c.code} className={`check ${c.status}`}>{c.status === "ok" ? "✓" : "⚠"} {c.message}</div>)}
      </div>
      <button disabled={disabled} onClick={onPick}>В корзину</button>
    </div>
  );
}

function Section({ title, lines, cls }: { title: string; lines: string[]; cls?: string }) {
  if (!lines.length) return null;
  return (
    <div className={cls}>
      <b>{title}:</b>
      <ul>{lines.map((l) => <li key={l}>{l}</li>)}</ul>
    </div>
  );
}
