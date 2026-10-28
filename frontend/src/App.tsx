import { ClipboardList, Info, RotateCcw } from "lucide-react";
import { useEffect, useState } from "react";
import { Chat } from "./components/chat/Chat";
import { PlanPanel } from "./components/plan/PlanPanel";
import { useTrip } from "./hooks/useTrip";

const LLM_NAMES = { gigachat: "GigaChat", openai: "LLM", none: "правила, без LLM" };

export function App() {
  const t = useTrip();
  const [planOpen, setPlanOpen] = useState(false);
  const badge = t.order ? "✓" : t.cart?.bundle ? "1" : null;

  // на телефоне после оплаты или выбора пакета сразу показываем план
  useEffect(() => {
    if (t.cart?.bundle || t.order) setPlanOpen(true);
  }, [t.cart?.bundle?.bundle_id, t.order?.order_id]);

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <b className="brand__word">О!дин запрос</b>
          <small>агент поездок на открытых данных</small>
        </div>
        <div className="topbar__status">
          {t.meta && (
            <>
              <span className={`pill${t.meta.llm_mode === "none" ? " pill--muted" : ""}`}>
                Агент: {LLM_NAMES[t.meta.llm_mode]}{t.meta.agent_mode === "mock" ? " · заглушки" : ""}
              </span>
              <span className="pill pill--muted" title={t.meta.data_notice}><Info size={13} /> Откуда данные</span>
            </>
          )}
        </div>
        <div className="topbar__actions">
          <button type="button" className="btn btn--ghost plan-toggle" onClick={() => setPlanOpen(true)}>
            <ClipboardList size={16} /> План{badge && <span className="dot">{badge}</span>}
          </button>
          <button type="button" className="btn btn--ghost" onClick={() => {
            if (window.confirm("Удалить все ваши поездки, заказы и предпочтения?")) t.forget();
          }} disabled={!!t.pending}>Забыть меня</button>
          <button type="button" className="btn btn--ghost" onClick={t.newTrip} disabled={!!t.pending}>
            <RotateCcw size={16} /> <span className="hide-sm">Новая поездка</span>
          </button>
        </div>
      </header>

      <main className="layout">
        <Chat t={t} onField={(field) => {
          setPlanOpen(true);
          window.setTimeout(() => {
            const target = document.querySelector<HTMLElement>(`[data-plan-field="${field}"]`);
            target?.scrollIntoView({ behavior: "smooth", block: "center" });
            const control = target?.querySelector<HTMLElement>("input,select,button");
            (control ?? target)?.focus({ preventScroll: true });
          }, 280);
        }} />
        <div className={`plan-wrap${planOpen ? " is-open" : ""}`}>
          <div className="plan-backdrop" onClick={() => setPlanOpen(false)} aria-hidden />
          <PlanPanel t={t} onClose={() => setPlanOpen(false)} />
        </div>
      </main>
    </div>
  );
}
