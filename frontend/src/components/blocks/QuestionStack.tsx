import { ArrowRight, Check } from "lucide-react";
import { useState } from "react";
import type { Action, QuestionCard } from "../../types";

type Answer = { action: Action; label: string };
type Props = { cards: QuestionCard[]; active: boolean; onSubmit: (actions: Action[], summary: string) => void };

/** Карточки-анкеты стопкой: отвечаешь — карточка уходит, следующая выезжает. Ответы уходят разом в конце. */
export function QuestionStack({ cards, active, onSubmit }: Props) {
  const [index, setIndex] = useState(0);
  const [answers, setAnswers] = useState<Answer[]>([]);
  const [picked, setPicked] = useState<string[]>([]);
  const [text, setText] = useState("");
  const [leaving, setLeaving] = useState(false);

  if (!active) {
    return (
      <div className="qs-done">
        {cards.map((c) => (
          <span key={c.question_id} className="qs-done__item"><Check size={14} /> {c.title}</span>
        ))}
      </div>
    );
  }

  const card = cards[index];
  const next = (answer: Answer) => {
    const all = [...answers, answer];
    setLeaving(true);
    window.setTimeout(() => {
      setLeaving(false);
      setPicked([]);
      setText("");
      if (index + 1 < cards.length) {
        setAnswers(all);
        setIndex(index + 1);
      } else {
        onSubmit(all.map((a) => a.action), all.map((a) => a.label).join(" · "));
      }
    }, 180);
  };

  const choose = (optionId: string, label: string) => {
    if (card.mode === "multi") {
      setPicked((p) => (p.includes(optionId) ? p.filter((x) => x !== optionId) : [...p, optionId]));
      return;
    }
    next({ action: { type: "answer_question", question_id: card.question_id, option_ids: [optionId] }, label });
  };

  const submitMulti = () => {
    const labels = card.options.filter((o) => picked.includes(o.id)).map((o) => o.label);
    next({ action: { type: "answer_question", question_id: card.question_id, option_ids: picked }, label: labels.join(", ") });
  };

  const submitText = () => {
    const value = text.trim();
    if (value) next({ action: { type: "answer_question", question_id: card.question_id, free_text: value }, label: value });
  };

  return (
    <div className="qs" aria-live="polite">
      <div className="qs__ghosts" aria-hidden>
        {cards.slice(index + 1, index + 3).map((c, i) => <div key={c.question_id} className={`qs__ghost qs__ghost--${i + 1}`} />)}
      </div>
      <div className={`qs__card${leaving ? " is-leaving" : ""}`} key={card.question_id}>
        <div className="qs__progress">
          <span>Вопрос {index + 1} из {cards.length}</span>
          <span className="qs__dots">
            {cards.map((c, i) => <i key={c.question_id} className={i < index ? "done" : i === index ? "now" : ""} />)}
          </span>
        </div>
        <h3 className="qs__title">{card.title}</h3>
        <p className="qs__question">{card.question}</p>
        <div className="qs__options">
          {card.options.map((o) => (
            <button key={o.id} type="button" className={`tile${picked.includes(o.id) ? " is-picked" : ""}`}
              onClick={() => choose(o.id, o.label)}>
              <span>{o.label}</span>
              {o.hint && <small>{o.hint}</small>}
            </button>
          ))}
        </div>
        {card.mode === "multi" && (
          <button type="button" className="btn btn--primary" disabled={!picked.length} onClick={submitMulti}>Готово</button>
        )}
        {card.allow_free_text && (
          <form className="qs__free" onSubmit={(e) => { e.preventDefault(); submitText(); }}>
            <input value={text} onChange={(e) => setText(e.target.value)} placeholder="Свой вариант" aria-label="Свой вариант" />
            <button type="submit" className="icon-btn" disabled={!text.trim()} aria-label="Ответить"><ArrowRight size={18} /></button>
          </form>
        )}
        {!card.required && (
          <button type="button" className="link"
            onClick={() => next({ action: { type: "skip_question", question_id: card.question_id }, label: "пропустить" })}>
            Пропустить — пусть агент решит
          </button>
        )}
      </div>
    </div>
  );
}
