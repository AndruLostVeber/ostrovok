import { ArrowUp, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { Trip } from "../../hooks/useTrip";
import type { Action } from "../../types";
import { MessageView } from "./MessageView";
import { StepIndicator } from "./StepIndicator";

const EXAMPLES = [
  "Хочу к тёплому морю в ноябре, недорого, с ребёнком 5 лет, без долгих перелётов",
  "Вдвоём из Питера на выходные в город с вкусной едой",
  "В горы в январе из Москвы, без визы, с собакой",
];

export function Chat({ t }: { t: Trip }) {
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
      <div className="chat__scroll">
        <div className="chat__inner">
          {t.messages.map((m) => (
            <MessageView key={m.id} message={m} trip={t.trip}
              active={m.id === lastAgentId && !t.pending && !ordered}
              onAction={onAction} onAnswers={t.answerAll} />
          ))}
          {!userWrote && !t.pending && (
            <div className="examples">
              {EXAMPLES.map((e) => <button key={e} type="button" className="example" onClick={() => submit(e)}>{e}</button>)}
            </div>
          )}
          {t.pending && <StepIndicator kind={t.pending} />}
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
        <textarea value={text} rows={1} onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); submit(text); } }}
          placeholder={ordered ? "Заказ оформлен" : "Опишите поездку или что поменять"}
          aria-label="Сообщение агенту" disabled={!!t.pending || !t.sessionId || ordered} />
        <button type="submit" className="send" disabled={!text.trim() || !!t.pending} aria-label="Отправить">
          <ArrowUp size={20} />
        </button>
      </form>
    </section>
  );
}
