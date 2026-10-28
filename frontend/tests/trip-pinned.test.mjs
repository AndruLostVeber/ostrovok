import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import test from "node:test";
import vm from "node:vm";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

// Рендерим настоящий TSX-компонент без браузера и дополнительных зависимостей.
const root = dirname(fileURLToPath(import.meta.url));
const compiled = new Map();
function loadTs(filename) {
  if (compiled.has(filename)) return compiled.get(filename).exports;
  const module = { exports: {} };
  compiled.set(filename, module);
  const normalRequire = createRequire(filename);
  const require = name => name.startsWith(".") ? loadTs(resolve(dirname(filename), `${name}.ts`)) : normalRequire(name);
  const code = ts.transpileModule(readFileSync(filename, "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  vm.runInThisContext(`(function(require,module,exports){${code}\n})`, { filename })(require, module, module.exports);
  return module.exports;
}
const { TripPinned } = loadTs(resolve(root, "../src/components/chat/TripPinned.tsx"));
function state(brief = {}, summary = {}, extra = {}) {
  return { version: 0, stage: "brief", destinations: [], bundles: [], selected_bundle_id: null,
    brief: { adults: 2, children_ages: [], kids_unknown: 0, trip_type: "any", sources: {}, missing: [], ...brief },
    summary, ...extra };
}
function field(trip, name) {
  const html = renderToStaticMarkup(React.createElement(TripPinned, { trip, onField() {} }));
  const matches = [...html.matchAll(/<button\b([^>]*)>(.*?)<\/button>/g)];
  const result = matches.find(([, attrs]) => attrs.includes(`data-trip-field="${name}"`));
  assert.ok(result, `Поле ${name} отсутствует`);
  return { attributes: result[1], content: result[2] };
}

test("пустой первый ход не выдаёт значение adults модели за известный состав", () => {
  const people = field(state({}, { adults: 2, place: "any", sources: {} }), "adults");
  assert.match(people.attributes, /is-unknown/);
  assert.match(people.content, /<span>—<\/span>/);
  assert.doesNotMatch(people.content, /2 взр/);
  assert.match(field(state(), "destination_scope").content, /<span>—<\/span>/);
});

test("honeymoon: inferred относится и к взрослым, и к типу отдыха в summary.place", () => {
  const trip = state({ adults: 2, trip_type: "beach", sources: { adults: "inferred", trip_type: "inferred" } },
    { adults: 2, place: "beach", sources: { adults: "inferred", trip_type: "inferred" } });
  for (const name of ["adults", "destination_scope"]) {
    const rendered = field(trip, name);
    assert.match(rendered.attributes, /is-assumed/);
    assert.match(rendered.attributes, /Нейросеть поняла это из ваших слов/);
  }
  assert.match(field(trip, "adults").content, /2 взр/);
  assert.match(field(trip, "destination_scope").content, /К морю/);
});

test("пропуск q_where сохраняет default, профиль trip_type сохраняет profile", () => {
  for (const [source, kind, label, hint] of [["default", "any", "Любое направление", "По умолчанию"], ["profile", "beach", "К морю", "Из прошлых поездок"]]) {
    const place = field(state({ trip_type: kind }, { place: kind, sources: { trip_type: source } }), "destination_scope");
    assert.match(place.attributes, /is-assumed/);
    assert.ok(place.attributes.includes(hint));
    assert.ok(place.content.includes(label));
  }
});

test("город и область поиска используют собственный источник вместо trip_type", () => {
  const trip = state({ destination_id: "AER", trip_type: "beach", sources: { destination_id: "user", trip_type: "inferred" } },
    { place: "Сочи" }, { destinations: [{ destination_id: "AER", city: "Сочи" }] });
  const place = field(trip, "destination_scope");
  assert.doesNotMatch(place.attributes, /is-assumed/);
  assert.match(place.content, /Сочи/);
  const scoped = field(state({ destination_scope: "Казань", sources: { destination_scope: "profile" } }, { place: "Казань" }), "destination_scope");
  assert.match(scoped.attributes, /Из прошлых поездок/);
});

test("hotel_only использует default transport, не транспортный mode", () => {
  const rendered = field(state({ transport: "none", transport_mode: "any", sources: { transport: "default" } },
    { transport: "none", sources: { transport: "default" } }), "transport");
  assert.match(rendered.attributes, /is-assumed/);
  assert.match(rendered.attributes, /По умолчанию/);
  assert.match(rendered.content, /Дорога своя/);
});

test("неуказанный возраст детей остаётся явным незавершённым условием", () => {
  const rendered = field(state({ adults: 2, children_ages: [5], kids_unknown: 1, sources: { adults: "user", children_ages: "user" } },
    { adults: 2, children_ages: [5] }), "adults");
  assert.match(rendered.content, /2 взр., детей: 2 · возраст уточняем/);
  const unknownAdults = field(state({ adults: 2, missing: ["adults"], sources: { adults: "default" } }), "adults");
  assert.match(unknownAdults.content, /<span>—<\/span>/);
});
