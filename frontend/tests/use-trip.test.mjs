import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";

// Настоящий useTrip без браузера: React заменён счётчиком слотов, api — управляемыми промисами.
const frontend = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const hookFile = resolve(frontend, "src/hooks/useTrip.ts");
const sources = new Map();
function compiled(filename) {
  if (!sources.has(filename)) sources.set(filename, ts.transpileModule(readFileSync(filename, "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText);
  return sources.get(filename);
}

function deferred() {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { promise, resolve };
}

const said = (session) => [{ id: `${session}-1`, role: "user", text: `поездка ${session}`, blocks: [] }];
function state(version, bundle = "bundleA", order = null) {
  return { version, stage: order ? "ordered" : bundle ? "cart" : "brief",
    selected_bundle_id: bundle, order_id: order, brief: {}, destinations: [], bundles: [] };
}
function view(session, trip, messages = said(session)) {
  return { session_id: session, state: trip, version: trip.version, messages, trace: [] };
}
function cart(session, bundle = "bundleA") {
  return { session_id: session, bundle: { bundle_id: bundle }, ready: true, checks: [], total_rub: 100 };
}
function order(session, id, requests = []) {
  return { session_id: session, order_id: id, requests, status: "paid_mock", total_rub: 100 };
}

function mount({ saved = "A", initial = state(2), initialOrder } = {}) {
  const slots = [];
  const streams = [];
  const storage = new Map([["odin.session", saved]]);
  let cursor = 0, dirty = true, scheduled = [], value;
  const same = (a, b) => a && b && a.length === b.length && a.every((x, i) => Object.is(x, b[i]));
  const hooks = {
    useState(initialValue) {
      const i = cursor++;
      if (!(i in slots)) slots[i] = typeof initialValue === "function" ? initialValue() : initialValue;
      return [slots[i], next => {
        const result = typeof next === "function" ? next(slots[i]) : next;
        if (!Object.is(slots[i], result)) { slots[i] = result; dirty = true; }
      }];
    },
    useRef(initialValue) { const i = cursor++; return slots[i] ??= { current: initialValue }; },
    useCallback(fn, deps) {
      const i = cursor++;
      if (!same(slots[i]?.deps, deps)) slots[i] = { deps, value: fn };
      return slots[i].value;
    },
    useMemo(fn, deps) {
      const i = cursor++;
      if (!same(slots[i]?.deps, deps)) slots[i] = { deps, value: fn() };
      return slots[i].value;
    },
    useEffect(fn, deps) {
      const i = cursor++;
      if (!same(slots[i]?.deps, deps)) {
        const previous = slots[i];
        slots[i] = { deps, cleanup: previous?.cleanup };
        scheduled.push(() => { previous?.cleanup?.(); slots[i].cleanup = fn(); });
      }
    },
  };
  class ApiError extends Error {
    constructor(status, message = `HTTP ${status}`) { super(message); this.status = status; }
  }
  const api = {
    meta: async () => ({ agent_mode: "live", llm_mode: "none", data_notice: "test" }),
    me: async () => ({ user_id: "u", email: null }),
    listSessions: async () => ({ sessions: [] }),
    getSession: async (id) => view(id, initial),
    getCart: async (id) => cart(id, initial.selected_bundle_id),
    getOrder: async () => initialOrder,
    createSession: async () => view("B", state(1, null), []),
    forget: async () => ({ forgotten: true }),
  };
  class EventSource {
    constructor(url) { this.url = url; this.callbacks = new Map(); this.closed = false; streams.push(this); }
    addEventListener(type, listener) { this.callbacks.set(type, listener); }
    close() { this.closed = true; }
    final(result) {
      assert.equal(this.closed, false, "Test emitted an event on a closed stream");
      this.callbacks.get("final")?.({ data: JSON.stringify(result) });
    }
  }
  const context = vm.createContext({
    console, URLSearchParams, URL, EventSource, setTimeout, clearTimeout, queueMicrotask,
    crypto: globalThis.crypto, window: { setTimeout: () => 0 },
    location: { search: "", origin: "http://test", pathname: "/" },
    history: { replaceState() {} },
    localStorage: { getItem: key => storage.get(key) ?? null,
      setItem: (key, entry) => storage.set(key, entry), removeItem: key => storage.delete(key) },
  });
  const loaded = new Map();
  function load(filename) {
    if (loaded.has(filename)) return loaded.get(filename).exports;
    const module = { exports: {} };
    loaded.set(filename, module);
    const normalRequire = createRequire(filename);
    const require = name => name === "react" ? hooks : name === "../api" ? { api, ApiError }
      : name.startsWith(".") ? load(resolve(dirname(filename), `${name}.ts`)) : normalRequire(name);
    vm.runInContext(`(function(require,module,exports){${compiled(filename)}\n})`, context, { filename })(require, module, module.exports);
    return module.exports;
  }
  const { useTrip } = load(hookFile);
  function render() {
    let attempts = 0;
    do {
      assert.ok(++attempts < 30, "Hook did not reach a stable render");
      dirty = false; cursor = 0; scheduled = [];
      value = useTrip("");
      for (const effect of scheduled) effect();
    } while (dirty);
  }
  async function settle() {
    // Ответ может вызвать render, чей эффект запускает следующий запрос.
    for (let i = 0; i < 20; i++) { await new Promise((done) => setImmediate(done)); if (dirty) render(); }
  }
  render();
  return { api, ApiError, settle, get value() { return value; },
    stream(session) {
      const source = streams.findLast(s => !s.closed && s.url === `/api/sessions/${session}/stream`);
      assert.ok(source, `Missing stream for session ${session}`);
      return source;
    } };
}

for (const operation of ["newTrip", "forget"]) {
  test(`delayed getCart cannot restore the previous basket after ${operation}`, async () => {
    const h = mount(); await h.settle();
    assert.equal(h.value.cart?.session_id, "A");
    const old = deferred(); let called = false;
    h.api.getCart = () => { called = true; return old.promise; };
    h.stream("A").final(view("A", state(2))); await h.settle();
    assert.equal(called, true);
    h.value[operation](); await h.settle();
    assert.equal(h.value.sessionId, "B"); assert.equal(h.value.cart, undefined);
    old.resolve(cart("A")); await h.settle();
    assert.equal(h.value.sessionId, "B"); assert.equal(h.value.cart, undefined);
  });
}

test("a delayed basket from an older version cannot replace the current basket", async () => {
  const h = mount(); await h.settle();
  const old = deferred(); let requests = 0;
  h.api.getCart = () => ++requests === 1 ? old.promise : Promise.resolve(cart("A", "bundleB"));
  h.stream("A").final(view("A", state(2))); await h.settle();
  h.stream("A").final(view("A", state(3, "bundleB"))); await h.settle();
  assert.equal(h.value.cart?.bundle?.bundle_id, "bundleB");
  old.resolve(cart("A")); await h.settle();
  assert.equal(h.value.trip.version, 3);
  assert.equal(h.value.cart?.bundle?.bundle_id, "bundleB");
});

test("a delayed order from the previous session cannot replace the new order", async () => {
  const h = mount({ initial: state(5, "bundleA", "orderA"), initialOrder: order("A", "orderA") });
  await h.settle(); assert.equal(h.value.order?.order_id, "orderA");
  const old = deferred(); let called = false;
  h.api.getOrder = () => { called = true; return old.promise; };
  h.stream("A").final(view("A", state(5, "bundleA", "orderA"))); await h.settle();
  assert.equal(called, true);
  h.value.newTrip(); await h.settle();
  h.api.getCart = async () => cart("B", "bundleB");
  h.api.getOrder = async () => order("B", "orderB");
  h.stream("B").final(view("B", state(2, "bundleB", "orderB"))); await h.settle();
  assert.equal(h.value.order?.order_id, "orderB");
  old.resolve(order("A", "orderA")); await h.settle();
  assert.equal(h.value.sessionId, "B"); assert.equal(h.value.order?.order_id, "orderB");
});

test("a delayed older order snapshot cannot remove a newer post-purchase request", async () => {
  const h = mount({ initial: state(5, "bundleA", "orderA"), initialOrder: order("A", "orderA") });
  await h.settle();
  const old = deferred(); let requests = 0;
  h.api.getOrder = () => ++requests === 1 ? old.promise
    : Promise.resolve(order("A", "orderA", [{ id: "request-new" }]));
  h.stream("A").final(view("A", state(5, "bundleA", "orderA"))); await h.settle();
  h.stream("A").final(view("A", state(6, "bundleA", "orderA"))); await h.settle();
  assert.equal(h.value.order?.requests[0]?.id, "request-new");
  old.resolve(order("A", "orderA")); await h.settle();
  assert.equal(h.value.trip.version, 6);
  assert.equal(h.value.order?.requests[0]?.id, "request-new");
});

test("SSE and the POST reply do not add the same post-purchase request twice", async () => {
  const h = mount({ initial: state(5, "bundleA", "orderA"), initialOrder: order("A", "orderA") });
  await h.settle();
  const posted = deferred();
  const request = { id: "request-new", kind: "early_checkin", status: "accepted_mock" };
  h.api.postPurchase = () => posted.promise;
  h.value.requestAfterPurchase("early_checkin");
  h.api.getOrder = async () => order("A", "orderA", [request]);
  h.stream("A").final(view("A", state(6, "bundleA", "orderA"))); await h.settle();
  posted.resolve(request); await h.settle();
  assert.equal(h.value.order?.requests.length, 1);
  assert.equal(h.value.order?.requests[0]?.id, request.id);
});

/** getSession, getCart и getOrder по каждой поездке отвечают, когда скажет тест. */
function delayedTrips(h) {
  const calls = { session: new Map(), cart: new Map(), order: new Map() };
  const later = (bucket, id) => { const d = deferred(); calls[bucket].set(id, d); return d.promise; };
  h.api.getSession = (id) => later("session", id);
  h.api.getCart = (id) => later("cart", id);
  h.api.getOrder = (id) => later("order", id);
  return calls;
}

test("fast clicks A then B: the late reply for A does not open A", async () => {
  const h = mount({ saved: "X" }); await h.settle();
  const calls = delayedTrips(h);
  h.value.openTrip("A"); h.value.openTrip("B"); await h.settle();
  calls.session.get("B").resolve(view("B", state(4, "bundleB", "orderB"))); await h.settle();
  calls.cart.get("B").resolve(cart("B", "bundleB"));
  calls.order.get("orderB").resolve(order("B", "orderB")); await h.settle();
  assert.equal(h.value.pending, null);
  calls.session.get("A").resolve(view("A", state(9, "bundleA", "orderA"))); await h.settle();
  assert.equal(h.value.sessionId, "B");
  assert.deepEqual(h.value.messages.map((m) => m.id), ["B-1"]);
  assert.equal(h.value.trip.version, 4);
  assert.equal(h.value.cart?.session_id, "B");
  assert.equal(h.value.order?.order_id, "orderB");
  assert.equal(h.value.error, undefined);
});

test("fast clicks A then B: the basket and order of A do not land in B", async () => {
  const h = mount({ saved: "X" }); await h.settle();
  const calls = delayedTrips(h);
  h.value.openTrip("A"); await h.settle();
  calls.session.get("A").resolve(view("A", state(4, "bundleA", "orderA"))); await h.settle();
  assert.equal(h.value.sessionId, "A");
  h.value.openTrip("B"); await h.settle();
  calls.session.get("B").resolve(view("B", state(4, null))); await h.settle();
  calls.cart.get("A").resolve(cart("A"));
  calls.order.get("orderA").resolve(order("A", "orderA")); await h.settle();
  assert.equal(h.value.sessionId, "B");
  assert.equal(h.value.cart, undefined);
  assert.equal(h.value.order, undefined);
});

test("the pending spinner of a superseded trip does not end the current load", async () => {
  const h = mount({ saved: "X" }); await h.settle();
  const calls = delayedTrips(h);
  h.value.openTrip("A"); h.value.openTrip("B"); await h.settle();
  calls.session.get("A").resolve(view("A", state(2, null))); await h.settle();
  assert.equal(h.value.pending, "start");
  calls.session.get("B").resolve(view("B", state(3, null))); await h.settle();
  assert.equal(h.value.pending, null);
  assert.equal(h.value.sessionId, "B");
});

test("a late agent reply in A does not appear after switching to B", async () => {
  const h = mount(); await h.settle();
  const reply = deferred();
  h.api.sendMessage = () => reply.promise;
  h.value.send("подешевле"); await h.settle();
  h.api.getSession = async (id) => view(id, state(7, null));
  h.value.openTrip("B"); await h.settle();
  assert.equal(h.value.sessionId, "B");
  reply.resolve({ ...view("A", state(3, "bundleC")), messages: [...said("A"), { id: "A-2", role: "agent", text: "вот дешевле", blocks: [] }] });
  await h.settle();
  assert.equal(h.value.sessionId, "B");
  assert.deepEqual(h.value.messages.map((m) => m.id), ["B-1"]);
  assert.equal(h.value.trip.version, 7);
  assert.equal(h.value.cart, undefined);
});

test("a late failure of A is not shown as an error in B", async () => {
  const h = mount(); await h.settle();
  const reply = deferred();
  h.api.sendMessage = () => reply.promise.then(() => { throw new Error("агент упал"); });
  h.value.send("подешевле"); await h.settle();
  h.api.getSession = async (id) => view(id, state(7, null));
  h.value.openTrip("B"); await h.settle();
  reply.resolve(); await h.settle();
  assert.equal(h.value.sessionId, "B");
  assert.equal(h.value.error, undefined);
});
