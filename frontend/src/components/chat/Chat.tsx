import { Brush, PanelLeftOpen, PanelRight, PanelRightClose, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { entryTitle, type Trip } from "../../hooks/useTrip";
import type { Action } from "../../types";
import { Composer } from "./Composer";
import { MessageView } from "./MessageView";
import { TripPinned } from "./TripPinned";
import { StepIndicator } from "./StepIndicator";

// первые два — про Большой Сочи: там у нас подробные данные по районам
const EXAMPLES = [
  "В Сочи в июле с ребёнком 5 лет, у моря, недорого, из Москвы на неделю",
  "Кататься на лыжах в Красной Поляне в феврале вдвоём, отель у подъёмника, из Москвы на неделю",
  "Хочу к тёплому морю в ноябре, недорого, с ребёнком 5 лет, без долгих перелётов",
];

type Props = {
  t: Trip; menuOpen: boolean; panelOpen: boolean; badge: string | null; dot: boolean;
  onOpenMenu: () => void; onTogglePanel: () => void; onOpenCart: () => void; onField: (field: string) => void;
};

export function Chat({ t, menuOpen, panelOpen, badge, dot, onOpenMenu, onTogglePanel, onOpenCart, onField }: Props) {
  const bottom = useRef<HTMLDivElement>(null);
  const lastAgentId = [...t.messages].reverse().find((m) => m.role === "agent")?.id;
  const userWrote = t.messages.some((m) => m.role === "user");
  const ordered = t.trip?.stage === "ordered";

  useEffect(() => {
    // фигурные скобки обязательны: новый Chromium возвращает Promise из scrollIntoView, и React примет его за «очистку»
    bottom.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [t.messages.length, t.pending]);

  const send = (value: string) => {
    if (!value || t.pending) return;
    t.send(value);
  };

  const onAction = (action: Action) => {
    const kind = action.type === "select_destination" ? "select_destination"
      : action.type === "select_bundle" ? "select_bundle" : "update_brief";
    t.act(action, kind);
  };

  const error = t.error && (
    <div className="notice notice--error" role="alert">
      <span>{t.error}</span>
      <button type="button" className="icon-btn" onClick={t.dismissError} aria-label="Скрыть"><X size={16} /></button>
    </div>
  );

  return (
    <section className={`chat${userWrote ? "" : " chat--empty"}`} aria-label="Диалог с агентом">
      <header className="chat__head">
        {!menuOpen && (
          <span className="chat__tools">
            <button type="button" className="icon-btn chat__tool" onClick={onOpenMenu} aria-label="Открыть меню" title="Открыть меню">
              <PanelLeftOpen size={20} />
            </button>
          </span>
        )}
        <TripTitle t={t} />
        <button type="button" className="icon-btn chat__tool chat__panel" onClick={onTogglePanel}
          aria-label={panelOpen ? "Скрыть поездку" : "Показать поездку"} title={panelOpen ? "Скрыть поездку" : "Показать поездку"}>
          {panelOpen ? <PanelRightClose size={20} /> : <PanelRight size={20} />}
          {badge ? <span className="dot">{badge}</span> : dot && <span className="dot dot--plain" />}
        </button>
      </header>
      {/* известные условия закреплены над лентой; на пустом экране приветствия их ещё нет */}
      {userWrote && <TripPinned trip={t.trip} onField={onField} />}

      <div className="chat__scroll">
        {userWrote ? (
          <div className="chat__inner">
            {t.messages.map((m) => (
              <MessageView key={m.id} message={m} trip={t.trip}
                active={m.id === lastAgentId && !t.pending && !ordered}
                onAction={onAction} onAnswers={t.answerAll} onOpenCart={onOpenCart} />
            ))}
            {t.pending && <StepIndicator kind={t.pending} steps={t.steps} streamAvailable={t.streamAvailable} />}
            {error}
            <div ref={bottom} />
          </div>
        ) : (
          // пустой чат — как главная Островка: салатовый блок, в нём строка поиска
          <div className="welcome">
            <h1>Оооодин запрос — и поездка собрана!</h1>
            <Composer hero disabled={!!t.pending || !t.sessionId} onSend={send}
              placeholder="К тёплому морю в ноябре, вдвоём, недорого" />
            <div className="examples">
              {EXAMPLES.map((e) => (
                <button key={e} type="button" className="example" onClick={() => send(e)} disabled={!!t.pending || !t.sessionId}>{e}</button>
              ))}
            </div>
            {error}
          </div>
        )}
      </div>

      {userWrote && (
        <Composer disabled={!!t.pending || !t.sessionId || ordered} onSend={send}
          placeholder={ordered ? "Заказ оформлен" : "Что поменять или спросить? Например: а если на два дня позже?"} />
      )}
    </section>
  );
}

/** Название поездки в шапке; кисточка рядом — переименовать. Пустое название возвращает исходное. */
function TripTitle({ t }: { t: Trip }) {
  const entry = t.trips.find((x) => x.id === t.sessionId);
  const title = entryTitle(entry);
  const [draft, setDraft] = useState<string | null>(null);

  useEffect(() => setDraft(null), [t.sessionId]);

  const save = () => {
    if (draft !== null && t.sessionId && draft.trim() !== title) t.renameTrip(t.sessionId, draft);
    setDraft(null);
  };

  if (draft !== null) {
    return (
      <form className="chat__title" onSubmit={(e) => { e.preventDefault(); save(); }}>
        <input className="chat__rename" value={draft} maxLength={80} autoFocus aria-label="Название поездки"
          onChange={(e) => setDraft(e.target.value)} onBlur={save} onFocus={(e) => e.target.select()}
          onKeyDown={(e) => e.key === "Escape" && setDraft(null)} />
      </form>
    );
  }
  return (
    <div className="chat__title">
      <b title={title}>{title}</b>
      <button type="button" className="icon-btn chat__brush" onClick={() => setDraft(title)} disabled={!t.sessionId}
        aria-label="Переименовать поездку" title="Переименовать"><Brush size={16} /></button>
    </div>
  );
}
