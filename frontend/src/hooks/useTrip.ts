import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, ApiError } from "../api";
import { subtitleFrom, titleFromText, tripSubtitle, tripTitle } from "../lib/summary";
import type { Action, Cart, ChatMessage, Me, Meta, Order, PostPurchaseKind, TripBrief, TripState, TurnResponse } from "../types";

const SESSION_KEY = "odin.session";
const TRIPS_KEY = "odin.trips";
const HIDDEN_KEY = "odin.trips.hidden";
const MAX_TRIPS = 30;
const LOCAL = "local-";

export type PendingKind = "start" | "message" | "answers" | "select_destination" | "select_bundle" | "update_brief" | "pay";

/** Поездка в левом меню. Список хранится в браузере и дополняется с сервера (GET /api/sessions),
 * поэтому после входа в аккаунт на новом устройстве поездки появляются в меню.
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

/** Убранные из меню поездки: сервер их помнит, но обратно в меню этого браузера не возвращаем. */
function readHidden(): string[] {
  try {
    const raw = JSON.parse(localStorage.getItem(HIDDEN_KEY) ?? "[]");
    return Array.isArray(raw) ? raw.filter((x) => typeof x === "string") : [];
  } catch {
    return [];
  }
}

function writeHidden(ids: string[]) {
  try {
    if (ids.length) localStorage.setItem(HIDDEN_KEY, JSON.stringify(ids.slice(-200)));
    else localStorage.removeItem(HIDDEN_KEY);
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
  const [me, setMe] = useState<Me>();
  const [pending, setPending] = useState<PendingKind | null>(null);
  const [steps, setSteps] = useState<{ node: string; summary: string; turn_id?: string; version?: number }[]>([]);
  const [streamAvailable, setStreamAvailable] = useState(false);
  const pendingRef = useRef(false);
  const [error, setError] = useState<string>();
  const [entries, setEntries] = useState<TripEntry[]>(readTrips);
  const started = useRef(false);
  const tripRef = useRef<TripState | undefined>(undefined);
  tripRef.current = trip;
  // Поздний ответ старой поездки не должен попасть в открытую: каждое переключение
  // поднимает generation, а ответ применяется, только пока открыта та же сессия того же поколения.
  const sessionRef = useRef<string | undefined>(undefined);
  sessionRef.current = sessionId;
  const generation = useRef(0);
  const owner = useRef(0); // смена пользователя: меню с сервера от прежнего уже не применяем
  const runs = useRef(0);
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

  /** Дополняет меню поездками пользователя с сервера; свои названия и порядок свежести сохраняются. */
  const syncTrips = useCallback(async () => {
    const who = owner.current;
    let list;
    try {
      list = (await api.listSessions()).sessions;
    } catch {
      return; // меню просто остаётся локальным
    }
    if (owner.current !== who) return;
    const hidden = new Set(readHidden());
    setEntries((entries) => {
      const byId = new Map(entries.map((e) => [e.id, e]));
      for (const s of list) {
        if (hidden.has(s.session_id)) continue;
        const old = byId.get(s.session_id);
        byId.set(s.session_id, {
          ...old, id: s.session_id, title: old?.title || titleFromText(s.first_message),
          subtitle: subtitleFrom(s.city, s.month) ?? old?.subtitle,
          updated: Math.max(old?.updated ?? 0, Date.parse(s.updated_at) || 0),
        });
      }
      const next = [...byId.values()].sort((a, b) => b.updated - a.updated);
      writeTrips(next);
      return next;
    });
  }, []);

  const refreshMeta = useCallback(() => {
    api.meta().then(setMeta).catch(() => undefined);
  }, []);

  const refreshMe = useCallback(() => {
    api.me().then(setMe).catch(() => undefined);
  }, []);

  useEffect(() => { refreshMe(); }, [refreshMe]);

  const run = useCallback(async (kind: PendingKind, fn: () => Promise<void>) => {
    const id = ++runs.current;
    setPending(kind);
    pendingRef.current = true;
    setSteps([]);
    setError(undefined);
    try {
      await fn();
    } catch (e) {
      // ошибка вытесненного запроса (например, старой поездки) в открытой не показывается
      if (runs.current === id) setError(e instanceof Error ? e.message : String(e));
    } finally {
      if (runs.current === id) {
        setPending(null);
        pendingRef.current = false;
      }
      refreshMeta();
    }
  }, [refreshMeta]);

  const currentSession = (id: string, epoch: number) => sessionRef.current === id && generation.current === epoch;

  /** Открытая поездка закрывается: её поздние ответы отбрасываются. */
  const detach = () => {
    generation.current++;
    sessionRef.current = undefined;
  };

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

  // корзина и заказ применяются, только если за время запроса не сменились ни поездка, ни версия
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

  const show = (id: string, msgs: ChatMessage[], state: TripState) => {
    save(id);
    sessionRef.current = id;
    tripRef.current = state;
    setSessionId(id);
    setMessages(msgs);
    setTrip(state);
    setCart(undefined);
    setOrder(undefined);
  };

  const create = useCallback(async () => {
    const epoch = ++generation.current;
    const r = await api.createSession();
    if (generation.current !== epoch) return;
    show(r.session_id, r.messages, r.state);
    // пустые поездки без единой реплики в меню не копим
    dropEntries((e) => !!(e.title || e.custom));
    patchEntry(r.session_id, { updated: Date.now() });
  }, [dropEntries, patchEntry]);

  const load = useCallback(async (id: string) => {
    const epoch = ++generation.current;
    try {
      const view = await api.getSession(id);
      if (generation.current !== epoch) return;
      show(view.session_id, view.messages, view.state);
      patchEntry(view.session_id, {});
      await Promise.all([syncCart(view.session_id, view.state), syncOrder(view.session_id, view.state)]);
    } catch (e) {
      if (generation.current !== epoch) return;
      if (e instanceof ApiError && e.status === 404) {
        dropEntries((x) => x.id !== id);
        await create();
      } else throw e;
    }
  }, [create, dropEntries, patchEntry]);

  /** Новая поездка. Если в текущей ещё ничего не написано — остаёмся в ней, как ChatGPT. */
  const newTrip = useCallback(async () => {
    if (sessionId && !messagesRef.current.some((m) => m.role === "user")) return;
    await run("start", create);
  }, [create, run, sessionId]);

  const openTrip = useCallback(async (id: string) => {
    if (id === sessionId) return;
    await run("start", () => load(id));
  }, [load, run, sessionId]);

  /** Убирает поездку только из меню этого браузера; на сервере она остаётся. */
  const removeTrip = useCallback((id: string) => {
    writeHidden([...readHidden().filter((x) => x !== id), id]);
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
        const epoch = ++generation.current;
        const r = await api.share(link.trip!, link.bundle!);
        if (generation.current !== epoch) return;
        show(r.session_id, r.messages, r.state);
        patchEntry(r.session_id, { updated: Date.now() });
        await syncCart(r.session_id, r.state);
      });
      return;
    }
    const saved = readSaved();
    run("start", () => (saved ? load(saved) : create())).then(syncTrips);
  }, [create, load, run, syncTrips]);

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

  const touch = () => sessionId && patchEntry(sessionId, { updated: Date.now() });

  /** Cookie сменилась на другого пользователя: его поездок этот браузер не видит — меню очищаем. */
  const startOver = async () => {
    detach();
    owner.current++;
    try { localStorage.removeItem(SESSION_KEY); } catch { /* Приватный режим браузера. */ }
    writeHidden([]);
    dropEntries(() => false);
    setMessages([]); setTrip(undefined); tripRef.current = undefined;
    setCart(undefined); setOrder(undefined); setSessionId(undefined);
    await create();
  };

  /** Сервер стирает все поездки пользователя — меню этого браузера очищаем вместе с ними. */
  const forget = () => run("start", async () => {
    detach();
    await api.forget();
    await startOver();
    refreshMe();
  });

  // Ошибки входа показывает форма, а не чат, поэтому здесь без run().
  const register = async (email: string, password: string) => {
    setMe(await api.register(email, password));
  };

  const login = async (email: string, password: string) => {
    const result = await api.login(email, password);
    setMe(result);
    if (sessionId) {
      // Анонимные поездки меню перешли в аккаунт; при смене аккаунта они остались прежнему владельцу.
      const epoch = generation.current;
      await api.getSession(sessionId).catch((e) => {
        if (!currentSession(sessionId, epoch)) return;
        if (e instanceof ApiError && e.status === 404) return run("start", startOver);
        throw e;
      });
    }
    await syncTrips(); // поездки аккаунта с других устройств
    return result;
  };

  const logout = () => run("start", async () => {
    setMe(await api.logout());
    await startOver();
  });

  const send = (text: string) => {
    if (!sessionId) return;
    touch();
    // реплика видна сразу, пока агент думает; при ошибке остаётся рядом с сообщением об ошибке
    setMessages((m) => [...m, { id: `${LOCAL}${crypto.randomUUID()}`, role: "user", text, blocks: [] }]);
    run("message", async () => {
      const epoch = generation.current;
      const r = await api.sendMessage(sessionId, text, nameRef.current);
      if (!currentSession(sessionId, epoch)) return;
      applyTurn(r);
      await syncCart(sessionId, r.state);
    });
  };

  const act = (action: Action, kind: PendingKind) => {
    if (!sessionId) return;
    touch();
    run(kind, async () => {
      const epoch = generation.current;
      const r = await api.sendAction(sessionId, { ...action, version: tripRef.current?.version }, nameRef.current);
      if (!currentSession(sessionId, epoch)) return;
      applyTurn(r);
      await syncCart(sessionId, r.state);
    });
  };

  /** Ответы на стопку карточек уходят по одному действию, показываем только итоговый ход. */
  const answerAll = (actions: Action[], _summary: string) => {
    if (!sessionId || !actions.length) return;
    touch();
    run("answers", async () => {
      const epoch = generation.current;
      for (const action of actions) {
        const r = await api.sendAction(sessionId, { ...action, version: tripRef.current?.version }, nameRef.current);
        if (!currentSession(sessionId, epoch)) return;
        applyTurn(r);
      }
    });
  };

  const updateBrief = (patch: Partial<TripBrief>) => act({ type: "update_brief", patch }, "update_brief");

  const pay = (contactName: string) => {
    if (!sessionId) return;
    touch();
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
      // Профиль Memory пересчитывается после заказа через outbox — подтягиваем чуть позже.
      window.setTimeout(refreshMe, 1500);
    });
  };

  const requestAfterPurchase = (kind: PostPurchaseKind) => {
    if (!order || !sessionId) return;
    const epoch = generation.current;
    // заявка могла уже прийти вместе с заказом по SSE — второй раз не добавляем
    api.postPurchase(order.order_id, kind)
      .then((req) => { if (currentSession(sessionId, epoch)) setOrder((o) =>
        o?.order_id === order.order_id && !o.requests.some((item) => item.id === req.id)
          ? { ...o, requests: [...o.requests, req] } : o); })
      .catch((e) => { if (currentSession(sessionId, epoch)) setError(e instanceof Error ? e.message : String(e)); });
  };

  // в меню — поездки, где уже что-то написано или есть своё название, и текущая
  const trips = useMemo(() => entries.filter((e) => e.title || e.custom || e.id === sessionId), [entries, sessionId]);

  return {
    sessionId, messages, trip, cart, order: trip?.order_id === order?.order_id ? order : undefined, meta, pending, error,
    trips, send, act, answerAll, updateBrief, pay, requestAfterPurchase, newTrip, openTrip, removeTrip, renameTrip,
    forget, steps, streamAvailable, me, refreshMe, register, login, logout,
    dismissError: () => setError(undefined),
  };
}

export type Trip = ReturnType<typeof useTrip>;
