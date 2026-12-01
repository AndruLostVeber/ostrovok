import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "../api";
import type { Action, Cart, ChatMessage, Meta, Order, PostPurchaseKind, TripBrief, TripState, TurnResponse } from "../types";

const SESSION_KEY = "odin.session";

export type PendingKind = "start" | "message" | "answers" | "select_destination" | "select_bundle" | "update_brief" | "pay";

function readSaved(): string | null {
  try {
    return localStorage.getItem(SESSION_KEY);
  } catch {
    return null;
  }
}

/** Ссылка открывает сохранённую поездку. Корзину меняет явный выбор пакета. */
export function cartLink(bundleId: string, sessionId = readSaved()): string | null {
  if (!sessionId) return null;
  const q = new URLSearchParams({ trip: sessionId, bundle: bundleId });
  return `${location.origin}${location.pathname}?${q}`;
}

/** ?trip=…&bundle=… из адреса — один раз при старте, потом адрес чистим. */
function readLink(): { trip?: string; bundle?: string } {
  const q = new URLSearchParams(location.search);
  const link = { trip: q.get("trip") ?? undefined, bundle: q.get("bundle") ?? undefined };
  if (link.trip) history.replaceState(null, "", location.pathname);
  return link;
}

function save(id: string) {
  try {
    localStorage.setItem(SESSION_KEY, id);
  } catch {
    /* приватный режим — сессия просто не переживёт перезагрузку */
  }
}


export function useTrip() {
  const [sessionId, setSessionId] = useState<string>();
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [trip, setTrip] = useState<TripState>();
  const [cart, setCart] = useState<Cart>();
  const [order, setOrder] = useState<Order>();
  const [meta, setMeta] = useState<Meta>();
  const [pending, setPending] = useState<PendingKind | null>(null);
  const [steps, setSteps] = useState<{ node: string; summary: string; turn_id?: string; version?: number }[]>([]);
  const [streamAvailable, setStreamAvailable] = useState(false);
  const pendingRef = useRef(false);
  const [error, setError] = useState<string>();
  const started = useRef(false);
  const tripRef = useRef<TripState | undefined>(undefined);
  tripRef.current = trip;

  const refreshMeta = useCallback(() => {
    api.meta().then(setMeta).catch(() => undefined);
  }, []);

  const run = useCallback(async (kind: PendingKind, fn: () => Promise<void>) => {
    setPending(kind);
    pendingRef.current = true;
    setSteps([]);
    setError(undefined);
    try {
      await fn();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setPending(null);
      pendingRef.current = false;
      refreshMeta();
    }
  }, [refreshMeta]);

  const applyTurn = (r: TurnResponse) => {
    setMessages((m) => {
      const known = new Set(m.map(x => x.id));
      return [...m, ...r.messages.filter(x => !known.has(x.id))];
    });
    if (!tripRef.current || r.version >= tripRef.current.version) {
      tripRef.current = r.state;
      setTrip(r.state);
    }
  };

  const syncCart = async (id: string, state: TripState) => {
    setCart(state.selected_bundle_id ? await api.getCart(id) : undefined);
  };

  const newTrip = useCallback(() =>
    run("start", async () => {
      const r = await api.createSession();
      save(r.session_id);
      setSessionId(r.session_id);
      setMessages(r.messages);
      tripRef.current = r.state;
      setTrip(r.state);
      setCart(undefined);
      setOrder(undefined);
    }), [run]);

  useEffect(() => {
    if (started.current) return; // StrictMode в dev вызывает эффект дважды
    started.current = true;
    const link = readLink();
    if (link.trip && link.bundle) {
      run("start", async () => {
        const r = await api.share(link.trip!, link.bundle!);
        save(r.session_id);
        setSessionId(r.session_id);
        setMessages(r.messages);
        tripRef.current = r.state;
        setTrip(r.state);
        await syncCart(r.session_id, r.state);
      });
      return;
    }
    const saved = readSaved();
    if (!saved) {
      newTrip();
      return;
    }
    run("start", async () => {
      try {
        const view = await api.getSession(saved);
        setSessionId(view.session_id);
        setMessages(view.messages);
        setTrip(view.state);
        let state = view.state;
        await syncCart(view.session_id, state);
        if (state.order_id) setOrder(await api.getOrder(state.order_id));
      } catch (e) {
        if (e instanceof ApiError && e.status === 404) {
          const r = await api.createSession();
          save(r.session_id);
          setSessionId(r.session_id);
          setMessages(r.messages);
          setTrip(r.state);
        } else throw e;
      }
    });
  }, [newTrip, run]);

  useEffect(() => {
    if (!sessionId) return;
    const source = new EventSource(`/api/sessions/${sessionId}/stream`);
    source.onopen = () => setStreamAvailable(true);
    source.onerror = () => setStreamAvailable(false);
    source.addEventListener("step", (event) => {
      if (!pendingRef.current) return;
      try {
        const step = JSON.parse((event as MessageEvent).data) as { node: string; summary: string; turn_id?: string; version?: number };
        if (typeof step.summary === "string" && step.version === tripRef.current?.version) setSteps((previous) => [...previous.slice(-19), step]);
      } catch { /* При переподключении используется Last-Event-ID; неверное событие пропускаем. */ }
    });
    source.addEventListener("final", (event) => {
      const result = JSON.parse((event as MessageEvent).data) as TurnResponse;
      applyTurn(result);
      if (result.version >= (tripRef.current?.version ?? 0)) {
        syncCart(sessionId, result.state).catch(() => undefined);
        if (result.state.order_id) api.getOrder(result.state.order_id).then(setOrder).catch(() => undefined);
        else setOrder(undefined);
      }
    });
    return () => { source.close(); setStreamAvailable(false); };
  }, [sessionId]);

  const forget = () => run("start", async () => {
    await api.forget();
    try { localStorage.removeItem(SESSION_KEY); } catch { /* Приватный режим браузера. */ }
    setMessages([]); setTrip(undefined); tripRef.current = undefined;
    setCart(undefined); setOrder(undefined); setSessionId(undefined);
    const r = await api.createSession();
    save(r.session_id); setSessionId(r.session_id); setMessages(r.messages);
    tripRef.current = r.state; setTrip(r.state);
  });

  const send = (text: string) => {
    if (!sessionId) return;
    run("message", async () => {
      const r = await api.sendMessage(sessionId, text);
      applyTurn(r);
      await syncCart(sessionId, r.state);
    });
  };

  const act = (action: Action, kind: PendingKind) => {
    if (!sessionId) return;
    run(kind, async () => {
      const r = await api.sendAction(sessionId, { ...action, version: tripRef.current?.version });
      applyTurn(r);
      await syncCart(sessionId, r.state);
    });
  };

  /** Ответы на стопку карточек уходят по одному действию, показываем только итоговый ход. */
  const answerAll = (actions: Action[], _summary: string) => {
    if (!sessionId || !actions.length) return;
    run("answers", async () => {
      let last: TurnResponse | undefined;
      for (const action of actions) {
        last = await api.sendAction(sessionId, { ...action, version: tripRef.current?.version });
        applyTurn(last);
      }

    });
  };

  const updateBrief = (patch: Partial<TripBrief>) => act({ type: "update_brief", patch }, "update_brief");

  const pay = (contactName: string) => {
    if (!sessionId) return;
    run("pay", async () => {
      const created = await api.checkout(sessionId, contactName);
      setOrder(created);
      const view = await api.getSession(sessionId);
      if (!tripRef.current || view.version >= tripRef.current.version) {
        tripRef.current = view.state;
        setTrip(view.state);
        setMessages(view.messages);
      }
    });
  };

  const requestAfterPurchase = (kind: PostPurchaseKind) => {
    if (!order) return;
    api.postPurchase(order.order_id, kind)
      .then((req) => setOrder((o) => (o ? { ...o, requests: [...o.requests, req] } : o)))
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
  };

  return {
    sessionId, messages, trip, cart, order: trip?.order_id === order?.order_id ? order : undefined, meta, pending, error,
    send, act, answerAll, updateBrief, pay, requestAfterPurchase, newTrip, forget, steps, streamAvailable,
    dismissError: () => setError(undefined),
  };
}

export type Trip = ReturnType<typeof useTrip>;
