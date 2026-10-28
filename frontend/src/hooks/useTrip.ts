import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, ApiError } from "../api";
import { tripSubtitle, tripTitle } from "../lib/summary";
import type { Action, Cart, ChatMessage, Meta, Order, PostPurchaseKind, TripBrief, TripState, TurnResponse } from "../types";

const SESSION_KEY = "odin.session";
const TRIPS_KEY = "odin.trips";
const MAX_TRIPS = 30;
const LOCAL = "local-";

export type PendingKind = "start" | "message" | "answers" | "select_destination" | "select_bundle" | "update_brief" | "pay";

/** Поездка в левом меню. Учётных записей нет — список живёт в браузере, сами поездки на сервере.
 * title — из первой реплики, custom — название, которое пользователь дал сам. */
export interface TripEntry { id: string; title: string; custom?: string; subtitle?: string; updated: number }

export const entryTitle = (e?: TripEntry) => e?.custom || e?.title || "Новая поездка";

function readSaved(): string | null {
  try {
    return localStorage.getItem(SESSION_KEY);
  } catch {
    return null;
  }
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

function readTrips(): TripEntry[] {
  try {
    const raw = JSON.parse(localStorage.getItem(TRIPS_KEY) ?? "[]");
    return Array.isArray(raw) ? raw.filter((t) => t && typeof t.id === "string") : [];
  } catch {
    return [];
  }
}

function writeTrips(list: TripEntry[]) {
  try {
    localStorage.setItem(TRIPS_KEY, JSON.stringify(list.slice(0, MAX_TRIPS)));
  } catch {
    /* приватный режим */
  }
}

export function useTrip(userName = "") {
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
  const [entries, setEntries] = useState<TripEntry[]>(readTrips);
  const started = useRef(false);
  const tripRef = useRef<TripState | undefined>(undefined);
  tripRef.current = trip;
  const messagesRef = useRef(messages);
  messagesRef.current = messages;
  const nameRef = useRef(userName);
  nameRef.current = userName;

  const patchEntry = useCallback((id: string, patch: Partial<TripEntry>) => {
    setEntries((list) => {
      const old = list.find((e) => e.id === id);
      const entry: TripEntry = { id, title: "", updated: Date.now(), ...old, ...patch };
      if (old && JSON.stringify(old) === JSON.stringify(entry)) return list;
      const next = [entry, ...list.filter((e) => e.id !== id)].sort((a, b) => b.updated - a.updated);
      writeTrips(next);
      return next;
    });
  }, []);

  const dropEntries = useCallback((keep: (e: TripEntry) => boolean) => {
    setEntries((list) => {
      const next = list.filter(keep);
      writeTrips(next);
      return next;
    });
  }, []);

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
      // ответ сервера уже содержит реплику пользователя — локальная копия больше не нужна
      const kept = m.filter((x) => !x.id.startsWith(LOCAL));
      const known = new Set(kept.map(x => x.id));
      return [...kept, ...r.messages.filter(x => !known.has(x.id))];
    });
    if (!tripRef.current || r.version >= tripRef.current.version) {
      tripRef.current = r.state;
      setTrip(r.state);
    }
  };

  const syncCart = async (id: string, state: TripState) => {
    setCart(state.selected_bundle_id ? await api.getCart(id) : undefined);
  };

  const show = (id: string, msgs: ChatMessage[], state: TripState) => {
    save(id);
    tripRef.current = state;
    setSessionId(id);
    setMessages(msgs);
    setTrip(state);
    setCart(undefined);
    setOrder(undefined);
  };

  const create = useCallback(async () => {
    const r = await api.createSession();
    show(r.session_id, r.messages, r.state);
    // пустые поездки без единой реплики в меню не копим
    dropEntries((e) => !!(e.title || e.custom));
    patchEntry(r.session_id, { updated: Date.now() });
  }, [dropEntries, patchEntry]);

  const load = useCallback(async (id: string) => {
    try {
      const view = await api.getSession(id);
      show(view.session_id, view.messages, view.state);
      patchEntry(view.session_id, {});
      await syncCart(view.session_id, view.state);
      if (view.state.order_id) setOrder(await api.getOrder(view.state.order_id));
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) {
        dropEntries((x) => x.id !== id);
        await create();
      } else throw e;
    }
  }, [create, dropEntries, patchEntry]);

  /** Новая поездка. Если в текущей ещё ничего не написано — остаёмся в ней, как ChatGPT. */
  const newTrip = useCallback(() => {
    if (sessionId && !messagesRef.current.some((m) => m.role === "user")) return;
    run("start", create);
  }, [create, run, sessionId]);

  const openTrip = useCallback((id: string) => {
    if (id === sessionId) return;
    run("start", () => load(id));
  }, [load, run, sessionId]);

  /** Убирает поездку только из меню этого браузера; на сервере она остаётся. */
  const removeTrip = useCallback((id: string) => {
    dropEntries((e) => e.id !== id);
    if (id === sessionId) run("start", create);
  }, [create, dropEntries, run, sessionId]);

  /** Своё название поездки; пустое возвращает название из первой реплики. */
  const renameTrip = useCallback((id: string, name: string) => {
    patchEntry(id, { custom: name.trim().slice(0, 80) || undefined });
  }, [patchEntry]);

  useEffect(() => {
    if (started.current) return; // StrictMode в dev вызывает эффект дважды
    started.current = true;
    const link = readLink();
    if (link.trip && link.bundle) {
      run("start", async () => {
        const r = await api.share(link.trip!, link.bundle!);
        show(r.session_id, r.messages, r.state);
        patchEntry(r.session_id, { updated: Date.now() });
        await syncCart(r.session_id, r.state);
      });
      return;
    }
    const saved = readSaved();
    run("start", () => (saved ? load(saved) : create()));
  }, [create, load, run]);

  // название и подпись поездки в меню следуют за диалогом
  useEffect(() => {
    if (!sessionId) return;
    patchEntry(sessionId, { title: tripTitle(messages), subtitle: tripSubtitle(trip) });
  }, [sessionId, messages, trip, patchEntry]);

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

  const touch = () => sessionId && patchEntry(sessionId, { updated: Date.now() });

  /** Сервер стирает все поездки пользователя — меню этого браузера очищаем вместе с ними. */
  const forget = () => run("start", async () => {
    await api.forget();
    try { localStorage.removeItem(SESSION_KEY); } catch { /* Приватный режим браузера. */ }
    dropEntries(() => false);
    setMessages([]); setTrip(undefined); tripRef.current = undefined;
    setCart(undefined); setOrder(undefined); setSessionId(undefined);
    await create();
  });

  const send = (text: string) => {
    if (!sessionId) return;
    touch();
    // реплика видна сразу, пока агент думает; при ошибке остаётся рядом с сообщением об ошибке
    setMessages((m) => [...m, { id: `${LOCAL}${crypto.randomUUID()}`, role: "user", text, blocks: [] }]);
    run("message", async () => {
      const r = await api.sendMessage(sessionId, text, nameRef.current);
      applyTurn(r);
      await syncCart(sessionId, r.state);
    });
  };

  const act = (action: Action, kind: PendingKind) => {
    if (!sessionId) return;
    touch();
    run(kind, async () => {
      const r = await api.sendAction(sessionId, { ...action, version: tripRef.current?.version }, nameRef.current);
      applyTurn(r);
      await syncCart(sessionId, r.state);
    });
  };

  /** Ответы на стопку карточек уходят по одному действию, показываем только итоговый ход. */
  const answerAll = (actions: Action[], _summary: string) => {
    if (!sessionId || !actions.length) return;
    touch();
    run("answers", async () => {
      let last: TurnResponse | undefined;
      for (const action of actions) {
        last = await api.sendAction(sessionId, { ...action, version: tripRef.current?.version }, nameRef.current);
        applyTurn(last);
      }

    });
  };

  const updateBrief = (patch: Partial<TripBrief>) => act({ type: "update_brief", patch }, "update_brief");

  const pay = (contactName: string) => {
    if (!sessionId) return;
    touch();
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

  // в меню — поездки, где уже что-то написано или есть своё название, и текущая
  const trips = useMemo(() => entries.filter((e) => e.title || e.custom || e.id === sessionId), [entries, sessionId]);

  return {
    sessionId, messages, trip, cart, order: trip?.order_id === order?.order_id ? order : undefined, meta, pending, error,
    trips, send, act, answerAll, updateBrief, pay, requestAfterPurchase, newTrip, openTrip, removeTrip, renameTrip,
    forget, steps, streamAvailable,
    dismissError: () => setError(undefined),
  };
}

export type Trip = ReturnType<typeof useTrip>;
