import type {
  Action, Cart, Me, Meta, Order, PostPurchaseKind, PostPurchaseRequest, SessionView, TripListItem, TurnResponse,
} from "./types";

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(path, { ...init, headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) } });
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({}));
    throw new ApiError(resp.status, typeof body.detail === "string" ? body.detail : `Ошибка сервера (${resp.status})`);
  }
  return resp.json() as Promise<T>;
}

const named = (userName?: string) => (userName?.trim() ? { user_name: userName.trim() } : {});

const post = <T>(path: string, body?: unknown) =>
  call<T>(path, { method: "POST", headers: { "Idempotency-Key": crypto.randomUUID() }, body: body === undefined ? undefined : JSON.stringify(body) });

export const api = {
  meta: () => call<Meta>("/api/meta"),
  createSession: () => post<TurnResponse>("/api/sessions"),
  share: (trip: string, bundle: string) => post<TurnResponse>("/api/sessions/share", { trip, bundle }),
  forget: () => call<{ forgotten: boolean }>("/api/me", { method: "DELETE" }),
  me: () => call<Me>("/api/me"),
  listSessions: () => call<{ sessions: TripListItem[] }>("/api/sessions"),
  register: (email: string, password: string) =>
    call<Me>("/api/auth/register", { method: "POST", body: JSON.stringify({ email, password }) }),
  login: (email: string, password: string) =>
    call<Me>("/api/auth/login", { method: "POST", body: JSON.stringify({ email, password }) }),
  logout: () => call<Me>("/api/auth/logout", { method: "POST" }),
  getSession: (id: string) => call<SessionView>(`/api/sessions/${id}`),
  // имя из профиля агент видит в системном промпте; пустое не отправляем
  sendMessage: (id: string, text: string, userName?: string) =>
    post<TurnResponse>(`/api/sessions/${id}/messages`, { text, ...named(userName) }),
  sendAction: (id: string, action: Action & { version?: number }, userName?: string) =>
    post<TurnResponse>(`/api/sessions/${id}/actions`, { ...action, ...named(userName) }),
  getCart: (id: string) => call<Cart>(`/api/sessions/${id}/cart`),
  checkout: (id: string, contact_name: string) =>
    post<Order>(`/api/sessions/${id}/checkout`, { contact_name, payment_method: "mock_card" }),
  getOrder: (id: string) => call<Order>(`/api/orders/${id}`),
  postPurchase: (orderId: string, kind: PostPurchaseKind, comment = "") =>
    post<PostPurchaseRequest>(`/api/orders/${orderId}/requests`, { kind, comment }),
};
