import { ArrowUp, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { Trip } from "../../hooks/useTrip";
import type { Action } from "../../types";
import { MessageView } from "./MessageView";
import { TripPinned } from "./TripPinned";
import { StepIndicator } from "./StepIndicator";

// первые два — про Большой Сочи: там у нас подробные данные по районам
const EXAMPLES = [
  "В Сочи в июле с ребёнком 5 лет, у моря, недорого, из Москвы на неделю",
  "Кататься на лыжах в Красной Поляне в феврале вдвоём, отель у подъёмника, из Москвы на неделю",
  "Хочу к тёплому морю в ноябре, недорого, с ребёнком 5 лет, без долгих перелётов",
];

export function Chat({ t, onField }: { t: Trip; onField: (field: string) => void }) {
  const [text, setText] = useState("");
  const bottom = useRef<HTMLDivElement>(null);
  const lastAgentId = [...t.messages].reverse().find((m) => m.role === "agent")?.id;
  const userWrote = t.messages.some((m) => m.role === "user");
  const ordered = t.trip?.stage === "ordered";

  useEffect(() => {
    // фигурные скобки обязательны: новый Chromium возвращает Promise из scrollIntoView, и React примет его за «очистку»
    bottom.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [t.messages.length, t.pending]);

  const submit = (value: string) => {
    const v = value.trim();
    if (!v || t.pending) return;
    setText("");
    t.send(v);
  };

  const onAction = (action: Action) => {
    const kind = action.type === "select_destination" ? "select_destination"
      : action.type === "select_bundle" ? "select_bundle" : "update_brief";
    t.act(action, kind);
  };

  return (
    <section className="chat" aria-label="Диалог с агентом">
      <TripPinned trip={t.trip} onField={onField} />
      <div className="chat__scroll">
        {!userWrote && (
          <div className="hero">
            <div className="hero__inner">
              <h1>Оооодин запрос — и поездка собрана!</h1>
              <p>Опишите поездку своими словами. Агент подберёт место по погоде, район и настоящий отель под ваши
                пожелания и состыкует дорогу и заселение.</p>
              <div className="examples">
                {EXAMPLES.map((e) => (
                  <button key={e} type="button" className="example" onClick={() => submit(e)} disabled={!!t.pending}>{e}</button>
                ))}
              </div>
            </div>
          </div>
        )}
        <div className="chat__inner">
          {t.messages.map((m) => (
            <MessageView key={m.id} message={m} trip={t.trip}
              active={m.id === lastAgentId && !t.pending && !ordered}
              onAction={onAction} onAnswers={t.answerAll} />
          ))}
          {t.pending && <StepIndicator kind={t.pending} steps={t.steps} streamAvailable={t.streamAvailable} />}
          {t.error && (
            <div className="notice notice--error" role="alert">
              <span>{t.error}</span>
              <button type="button" className="icon-btn" onClick={t.dismissError} aria-label="Скрыть"><X size={16} /></button>
            </div>
          )}
          <div ref={bottom} />
        </div>
      </div>
      <form className="composer" onSubmit={(e) => { e.preventDefault(); submit(text); }}>
        <label className="composer__field">
          <span>{userWrote ? "Что поменять или спросить" : "Куда и как хотите поехать"}</span>
          <textarea value={text} rows={1} onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); submit(text); } }}
            placeholder={ordered ? "Заказ оформлен" : userWrote ? "Например: а если на два дня позже?" : "К тёплому морю в ноябре, вдвоём, недорого"}
            disabled={!!t.pending || !t.sessionId || ordered} />
        </label>
        <button type="submit" className="send" disabled={!text.trim() || !!t.pending} aria-label="Отправить">
          <span className="send__text">{userWrote ? "Отправить" : "Найти"}</span><ArrowUp size={20} className="send__icon" />
        </button>
      </form>
    </section>
  );
}
