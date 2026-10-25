import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { BlockView } from "./Blocks";
import type { Action, Cart, ChatMessage, Meta, Order, TraceStep, TripState } from "./types";

export function App() {
  const [sessionId, setSessionId] = useState<string>();
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [state, setState] = useState<TripState>();
  const [trace, setTrace] = useState<TraceStep[]>([]);
  const [cart, setCart] = useState<Cart>();
  const [order, setOrder] = useState<Order>();
  const [meta, setMeta] = useState<Meta>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const [text, setText] = useState("");
  const bottom = useRef<HTMLDivElement>(null);
  const started = useRef(false);

  useEffect(() => {
    if (started.current) return; // StrictMode в dev вызывает эффект дважды — вторая сессия не нужна
    started.current = true;
    api.meta().then(setMeta).catch(() => undefined);
    run(async () => {
      const r = await api.createSession();
      setSessionId(r.session_id);
      apply(r);
    });
  }, []);
  useEffect(() => {
    // без фигурных скобок эффект вернёт Promise (новый Chromium) и React упадёт на «очистке»
    bottom.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages]);

  function apply(r: { messages: ChatMessage[]; state: TripState; trace: TraceStep[] }) {
    setMessages((m) => [...m, ...r.messages]);
    setState(r.state);
    setTrace(r.trace);
  }

  async function run(fn: () => Promise<void>) {
    setBusy(true);
    setError(undefined);
    try {
      await fn();
      api.meta().then(setMeta).catch(() => undefined);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  const send = () => {
    const value = text.trim();
    if (!value || !sessionId) return;
    setText("");
    setMessages((m) => [...m, { id: `local_${Date.now()}`, role: "user", text: value, blocks: [] }]);
    run(async () => apply(await api.sendMessage(sessionId, value)));
  };

  const act = (action: Action) =>
    sessionId &&
    run(async () => {
      apply(await api.sendAction(sessionId, action));
      if (action.type === "select_bundle") setCart(await api.getCart(sessionId));
    });

  const pay = () =>
    sessionId && run(async () => setOrder(await api.checkout(sessionId, "Путешественник")));

  return (
    <div className="layout">
      <header>
        <b>О!дин запрос</b>
        {meta && (
          <span className="muted">
            агент: {meta.agent_mode} · LLM: {meta.llm_mode} · {meta.data_notice}
          </span>
        )}
      </header>

      <main className="chat">
        {messages.map((m) => (
          <div key={m.id} className={`msg ${m.role}`}>
            <div className="bubble">{m.text}</div>
            {m.blocks.map((b, i) => (
              <BlockView key={i} block={b} onAction={act} disabled={busy} />
            ))}
          </div>
        ))}
        {busy && <div className="muted">Агент думает…</div>}
        {error && <div className="notice error">{error}</div>}
        <div ref={bottom} />
        <form className="composer" onSubmit={(e) => { e.preventDefault(); send(); }}>
          <input value={text} onChange={(e) => setText(e.target.value)} disabled={busy}
            placeholder="Например: хочу к тёплому морю в ноябре, недорого, с ребёнком 5 лет" />
          <button disabled={busy || !text.trim()}>Отправить</button>
        </form>
      </main>

      <aside>
        <section>
          <h3>Корзина</h3>
          {order ? (
            <div className="notice info">Заказ {order.order_id} оформлен (оплата имитирована) · {order.total_rub.toLocaleString("ru-RU")} ₽</div>
          ) : cart?.bundle ? (
            <>
              <div>{cart.bundle.title} · {cart.total_rub.toLocaleString("ru-RU")} ₽</div>
              {cart.checks.map((c) => <div key={c.code} className={`check ${c.status}`}>{c.message}</div>)}
              <button disabled={busy || !cart.ready} onClick={pay}>Оплатить (имитация)</button>
            </>
          ) : (
            <div className="muted">Пока пусто</div>
          )}
        </section>
        <section>
          <h3>Что делал агент</h3>
          <div className="muted">Стадия: {state?.stage ?? "—"}</div>
          <ol className="trace">
            {trace.map((t, i) => (
              <li key={i} className={t.status}>{t.node}{t.tool ? ` → ${t.tool}` : ""}: {t.summary} <span className="muted">{t.duration_ms} мс</span></li>
            ))}
          </ol>
        </section>
      </aside>
    </div>
  );
}
