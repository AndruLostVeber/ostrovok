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
  const sessionRef = useRef<string | undefined>(undefined);
  const generation = useRef(0);
  const tripRef = useRef<TripState | undefined>(undefined);
  tripRef.current = trip;
  sessionRef.current = sessionId;

  const currentSession = (id: string, epoch: number) => sessionRef.current === id && generation.current === epoch;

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
    const epoch = generation.current;
    if (!currentSession(id, epoch)) return;
    const next = state.selected_bundle_id ? await api.getCart(id) : undefined;
    if (currentSession(id, epoch) && tripRef.current?.version === state.version) setCart(next);
  };

  const syncOrder = async (id: string, state: TripState) => {
    const epoch = generation.current;
    if (!currentSession(id, epoch)) return;
    const next = state.order_id ? await api.getOrder(state.order_id) : undefined;
    if (currentSession(id, epoch) && tripRef.current?.version === state.version) setOrder(next);
  };

  const newTrip = useCallback(() =>
    run("start", async () => {
      const epoch = ++generation.current;
      sessionRef.current = undefined; tripRef.current = undefined;
      setSessionId(undefined); setTrip(undefined); setMessages([]); setCart(undefined); setOrder(undefined);
      const r = await api.createSession();
      if (generation.current !== epoch) return;
      save(r.session_id);
      sessionRef.current = r.session_id;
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
        const epoch = generation.current;
        const r = await api.share(link.trip!, link.bundle!);
        if (generation.current !== epoch) return;
        save(r.session_id);
        sessionRef.current = r.session_id;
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
      const epoch = generation.current;
      try {
        const view = await api.getSession(saved);
        if (generation.current !== epoch) return;
        sessionRef.current = view.session_id;
        tripRef.current = view.state;
        setSessionId(view.session_id);
        setMessages(view.messages);
        setTrip(view.state);
        await Promise.all([syncCart(view.session_id, view.state), syncOrder(view.session_id, view.state)]);
      } catch (e) {
        if (generation.current !== epoch) return;
        if (e instanceof ApiError && e.status === 404) {
          const r = await api.createSession();
          if (generation.current !== epoch) return;
          save(r.session_id);
          sessionRef.current = r.session_id; tripRef.current = r.state;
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
      if (sessionRef.current !== sessionId || !pendingRef.current) return;
      try {
        const step = JSON.parse((event as MessageEvent).data) as { node: string; summary: string; turn_id?: string; version?: number };
        if (typeof step.summary === "string" && step.version === tripRef.current?.version) setSteps((previous) => [...previous.slice(-19), step]);
      } catch { /* При переподключении используется Last-Event-ID; неверное событие пропускаем. */ }
    });
    source.addEventListener("final", (event) => {
      if (sessionRef.current !== sessionId) return;
      const result = JSON.parse((event as MessageEvent).data) as TurnResponse;
      applyTurn(result);
      if (result.version >= (tripRef.current?.version ?? 0)) {
        syncCart(sessionId, result.state).catch(() => undefined);
        syncOrder(sessionId, result.state).catch(() => undefined);
      }
    });
    return () => { source.close(); setStreamAvailable(false); };
  }, [sessionId]);

  const forget = () => run("start", async () => {
    const epoch = ++generation.current;
    sessionRef.current = undefined;
    await api.forget();
    if (generation.current !== epoch) return;
    try { localStorage.removeItem(SESSION_KEY); } catch { /* Приватный режим браузера. */ }
    setMessages([]); setTrip(undefined); tripRef.current = undefined;
    setCart(undefined); setOrder(undefined); setSessionId(undefined);
    const r = await api.createSession();
    if (generation.current !== epoch) return;
    sessionRef.current = r.session_id;
    save(r.session_id); setSessionId(r.session_id); setMessages(r.messages);
    tripRef.current = r.state; setTrip(r.state);
  });

  const send = (text: string) => {
    if (!sessionId) return;
    run("message", async () => {
      const epoch = generation.current;
      const r = await api.sendMessage(sessionId, text);
      if (!currentSession(sessionId, epoch)) return;
      applyTurn(r);
      await syncCart(sessionId, r.state);
    });
  };

  const act = (action: Action, kind: PendingKind) => {
    if (!sessionId) return;
    run(kind, async () => {
      const epoch = generation.current;
      const r = await api.sendAction(sessionId, { ...action, version: tripRef.current?.version });
      if (!currentSession(sessionId, epoch)) return;
      applyTurn(r);
      await syncCart(sessionId, r.state);
    });
  };

  /** Ответы на стопку карточек уходят по одному действию, показываем только итоговый ход. */
  const answerAll = (actions: Action[], _summary: string) => {
    if (!sessionId || !actions.length) return;
    run("answers", async () => {
      const epoch = generation.current;
      let last: TurnResponse | undefined;
      for (const action of actions) {
        last = await api.sendAction(sessionId, { ...action, version: tripRef.current?.version });
        if (!currentSession(sessionId, epoch)) return;
        applyTurn(last);
      }

    });
  };

  const updateBrief = (patch: Partial<TripBrief>) => act({ type: "update_brief", patch }, "update_brief");

  const pay = (contactName: string) => {
    if (!sessionId) return;
    run("pay", async () => {
      const epoch = generation.current;
      const created = await api.checkout(sessionId, contactName);
      if (!currentSession(sessionId, epoch)) return;
      setOrder(created);
      const view = await api.getSession(sessionId);
      if (!currentSession(sessionId, epoch)) return;
      if (!tripRef.current || view.version >= tripRef.current.version) {
        tripRef.current = view.state;
        setTrip(view.state);
        setMessages(view.messages);
      }
    });
  };

  const requestAfterPurchase = (kind: PostPurchaseKind) => {
    if (!order || !sessionId) return;
    const epoch = generation.current;
    api.postPurchase(order.order_id, kind)
      .then((req) => { if (currentSession(sessionId, epoch)) setOrder((o) =>
        o?.order_id === order.order_id && !o.requests.some((item) => item.id === req.id)
          ? { ...o, requests: [...o.requests, req] } : o); })
      .catch((e) => { if (currentSession(sessionId, epoch)) setError(e instanceof Error ? e.message : String(e)); });
  };

  return {
    sessionId, messages, trip, cart, order: trip?.order_id === order?.order_id ? order : undefined, meta, pending, error,
    send, act, answerAll, updateBrief, pay, requestAfterPurchase, newTrip, forget, steps, streamAvailable,
    dismissError: () => setError(undefined),
  };
}

export type Trip = ReturnType<typeof useTrip>;
