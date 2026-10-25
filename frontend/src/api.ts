import type { Action, Cart, Meta, Order, TurnResponse } from "./types";

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(path, { headers: { "Content-Type": "application/json" }, ...init });
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({}));
    throw new Error(typeof body.detail === "string" ? body.detail : `HTTP ${resp.status}`);
  }
  return resp.json() as Promise<T>;
}

const post = <T>(path: string, body?: unknown) =>
  call<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });

export const api = {
  meta: () => call<Meta>("/api/meta"),
  createSession: () => post<TurnResponse>("/api/sessions"),
  sendMessage: (id: string, text: string) => post<TurnResponse>(`/api/sessions/${id}/messages`, { text }),
  sendAction: (id: string, action: Action) => post<TurnResponse>(`/api/sessions/${id}/actions`, action),
  getCart: (id: string) => call<Cart>(`/api/sessions/${id}/cart`),
  checkout: (id: string, contact_name: string) =>
    post<Order>(`/api/sessions/${id}/checkout`, { contact_name, payment_method: "mock_card" }),
};
