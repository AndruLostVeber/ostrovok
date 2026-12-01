import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";

const frontend = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const filename = resolve(frontend, "src/hooks/useTrip.ts");
const compiled = ts.transpileModule(readFileSync(filename, "utf8"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText;

function deferred() {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { promise, resolve };
}

function state(version, bundle = "bundleA", order = null) {
  return { version, stage: order ? "ordered" : bundle ? "cart" : "brief",
    selected_bundle_id: bundle, order_id: order, brief: {}, destinations: [], bundles: [] };
}
function view(session, trip) {
  return { session_id: session, state: trip, version: trip.version, messages: [], trace: [] };
}
function cart(session, bundle = "bundleA") {
  return { session_id: session, bundle: { bundle_id: bundle }, ready: true, checks: [], total_rub: 100 };
}
function order(session, id, requests = []) {
  return { session_id: session, order_id: id, requests, status: "paid_mock", total_rub: 100 };
}

/** Настоящий hook с управляемыми HTTP-ответами и порядком эффектов. */
function mount({ initial = state(2), initialOrder } = {}) {
  const slots = [];
  const sources = [];
  const storage = new Map([["odin.session", "A"]]);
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
    useEffect(fn, deps) {
      const i = cursor++;
      if (!same(slots[i]?.deps, deps)) {
        const previous = slots[i];
        slots[i] = { deps, cleanup: previous?.cleanup };
        scheduled.push(() => { previous?.cleanup?.(); slots[i].cleanup = fn(); });
      }
    },
  };
  const api = {
    meta: async () => ({ agent_mode: "live", llm_mode: "none", data_notice: "test" }),
    getSession: async () => view("A", initial),
    getCart: async () => cart("A", initial.selected_bundle_id),
    getOrder: async () => initialOrder,
    createSession: async () => view("B", state(1, null)),
    forget: async () => ({ forgotten: true }),
  };
  class EventSource {
    constructor(url) { this.url = url; this.callbacks = new Map(); this.closed = false; sources.push(this); }
    addEventListener(type, listener) { this.callbacks.set(type, listener); }
    close() { this.closed = true; }
    final(result) {
      assert.equal(this.closed, false, "Test emitted an event on a closed stream");
      this.callbacks.get("final")?.({ data: JSON.stringify(result) });
    }
  }
  const context = vm.createContext({
    console, URLSearchParams, URL, AbortController, EventSource,
    setTimeout, clearTimeout, queueMicrotask,
    location: { search: "", origin: "http://test", pathname: "/" },
    history: { replaceState() {} },
    localStorage: { getItem: key => storage.get(key) ?? null,
      setItem: (key, entry) => storage.set(key, entry), removeItem: key => storage.delete(key) },
  });
  const module = { exports: {} };
  const normalRequire = createRequire(filename);
  const require = name => name === "react" ? hooks : name === "../api"
    ? { api, ApiError: class ApiError extends Error {} } : normalRequire(name);
  vm.runInContext(`(function(require,module,exports){${compiled}\n})`, context, { filename })(require, module, module.exports);
  function render() {
    let attempts = 0;
    do {
      assert.ok(++attempts < 30, "Hook did not reach a stable render");
      dirty = false; cursor = 0; scheduled = [];
      value = module.exports.useTrip();
      for (const effect of scheduled) effect();
    } while (dirty);
  }
  async function settle() {
    // Ответ может вызвать render, чей эффект запускает следующий запрос.
    for (let i = 0; i < 12; i++) { await Promise.resolve(); if (dirty) render(); }
  }
  render();
  return { api, settle, get value() { return value; },
    stream(session) {
      const source = sources.findLast(s => !s.closed && s.url === `/api/sessions/${session}/stream`);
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
    await h.value[operation](); await h.settle();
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
  await h.value.newTrip(); await h.settle();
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
