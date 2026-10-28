import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import test from "node:test";
import vm from "node:vm";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

const frontend = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const context = vm.createContext({
  URLSearchParams,
  location: { origin: "http://test", pathname: "/" },
  localStorage: { getItem: () => "s_current" },
});
const cache = new Map();
function load(filename) {
  if (cache.has(filename)) return cache.get(filename).exports;
  const module = { exports: {} }; cache.set(filename, module);
  const normalRequire = createRequire(filename);
  const require = name => {
    if (!name.startsWith(".")) return normalRequire(name);
    const path = resolve(dirname(filename), name);
    const dependency = [path, `${path}.ts`, `${path}.tsx`].find(existsSync);
    assert.ok(dependency, `Unresolved dependency ${name}`);
    return load(dependency);
  };
  const compiled = ts.transpileModule(readFileSync(filename, "utf8"), {
    fileName: filename,
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  vm.runInContext(`(function(require,module,exports){${compiled}\n})`, context, { filename })(require, module, module.exports);
  return module.exports;
}
const { BundleComparison } = load(resolve(frontend, "src/components/blocks/BundleComparison.tsx"));
const bundle = { bundle_id: "b_test", title: "Пакет", label: "balanced", total_rub: 100,
  items: [], checks: [], explanation: { why: [], risks: [], tradeoffs: [] } };

test("unselected offers do not expose a link to a basket that does not exist", () => {
  const html = renderToStaticMarkup(React.createElement(BundleComparison, {
    items: [bundle], active: true, selectedId: null, onSelect() {},
  }));
  assert.ok(html.includes("Выбрать за"));
  assert.ok(!html.includes("Ссылка на корзину"));
});

test("the explicitly selected offer retains its basket link", () => {
  const html = renderToStaticMarkup(React.createElement(BundleComparison, {
    items: [bundle], active: false, selectedId: bundle.bundle_id, onSelect() {},
  }));
  assert.ok(html.includes("Ссылка на корзину"));
  assert.ok(html.includes("trip=s_current&amp;bundle=b_test"));
});
