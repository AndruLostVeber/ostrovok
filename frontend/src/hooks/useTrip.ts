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

/** Ссылка на готовую корзину: открывает эту поездку и кладёт пакет в корзину. */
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

let localSeq = 0;
const localMessage = (text: string): ChatMessage => ({ id: `local_${++localSeq}`, role: "user", text, blocks: [] });

export function useTrip() {
  const [sessionId, setSessionId] = useState<string>();
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [trip, setTrip] = useState<TripState>();
  const [cart, setCart] = useState<Cart>();
  const [order, setOrder] = useState<Order>();
  const [meta, setMeta] = useState<Meta>();
  const [pending, setPending] = useState<PendingKind | null>(null);
  const [error, setError] = useState<string>();
  const started = useRef(false);

  const refreshMeta = useCallback(() => {
    api.meta().then(setMeta).catch(() => undefined);
  }, []);

  const run = useCallback(async (kind: PendingKind, fn: () => Promise<void>) => {
    setPending(kind);
    setError(undefined);
    try {
      await fn();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setPending(null);
      refreshMeta();
    }
  }, [refreshMeta]);

  const applyTurn = (r: TurnResponse) => {
    setMessages((m) => [...m, ...r.messages]);
    setTrip(r.state);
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
      setTrip(r.state);
      setCart(undefined);
      setOrder(undefined);
    }), [run]);

  useEffect(() => {
    if (started.current) return; // StrictMode в dev вызывает эффект дважды
    started.current = true;
    const link = readLink();
    if (link.trip) save(link.trip);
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
        if (link.bundle && link.bundle !== state.selected_bundle_id && !state.order_id
            && state.bundles.some((b) => b.bundle_id === link.bundle)) {
          const r = await api.sendAction(view.session_id, { type: "select_bundle", bundle_id: link.bundle });
          setMessages((m) => [...m, ...r.messages]);
          setTrip(r.state);
          state = r.state;
        }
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

  const send = (text: string) => {
    if (!sessionId) return;
    setMessages((m) => [...m, localMessage(text)]);
    run("message", async () => {
      const r = await api.sendMessage(sessionId, text);
      applyTurn(r);
      await syncCart(sessionId, r.state);
    });
  };

  const act = (action: Action, kind: PendingKind) => {
    if (!sessionId) return;
    run(kind, async () => {
      const r = await api.sendAction(sessionId, action);
      applyTurn(r);
      await syncCart(sessionId, r.state);
    });
  };

  /** Ответы на стопку карточек уходят по одному действию, показываем только итоговый ход. */
  const answerAll = (actions: Action[], summary: string) => {
    if (!sessionId || !actions.length) return;
    setMessages((m) => [...m, localMessage(summary)]);
    run("answers", async () => {
      let last: TurnResponse | undefined;
      for (const action of actions) last = await api.sendAction(sessionId, action);
      if (last) applyTurn(last);
    });
  };

  const updateBrief = (patch: Partial<TripBrief>) => act({ type: "update_brief", patch }, "update_brief");

  const pay = (contactName: string) => {
    if (!sessionId) return;
    run("pay", async () => {
      const created = await api.checkout(sessionId, contactName);
      setOrder(created);
      setTrip((t) => (t ? { ...t, stage: "ordered", order_id: created.order_id } : t));
    });
  };

  const requestAfterPurchase = (kind: PostPurchaseKind) => {
    if (!order) return;
    api.postPurchase(order.order_id, kind)
      .then((req) => setOrder((o) => (o ? { ...o, requests: [...o.requests, req] } : o)))
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
  };

  return {
    sessionId, messages, trip, cart, order, meta, pending, error,
    send, act, answerAll, updateBrief, pay, requestAfterPurchase, newTrip,
    dismissError: () => setError(undefined),
  };
}

export type Trip = ReturnType<typeof useTrip>;
