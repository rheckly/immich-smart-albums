// hp-personal-page 1.4.0: Name des Betreibers (PERSON.owner) oder neutrale Sätze ohne Namen und Pronomen.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, existsSync } from "node:fs";
import vm from "node:vm";

const here = new URL(".", import.meta.url);
const file = ["../app/hp-personal-page.js", "../src/hp-personal-page.js"].map(p => new URL(p, here))
  .find(u => existsSync(u));
const code = readFileSync(file, "utf8");
const KEYS = ["pp.reqText", "pp.reqSent", "pp.whoText", "pp.reqOpenText", "pp.about.fold-image", "pp.about.event",
  "pp.reqHint.fold-image", "pp.reqSent.fold-image", "pp.evStep1", "pp.evStep2", "pp.evStep3T", "pp.evStep3"];

function load(person, texts) {
  const window = { PERSON: person, TEXTS: texts };
  const document = { getElementById: () => null, addEventListener() {}, createElement: () => ({}) };
  const ctx = { window, document, console, setTimeout, clearTimeout };
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  try { vm.runInContext(code, ctx); } catch { /* Start der Seite braucht den DOM, die Texte stehen vorher */ }
  return window.TEXTS;
}

test("ohne Namen: neutral, kein Roger, keine Pronomen, kein Platzhalter", () => {
  for (const person of [{}, { owner: "" }, { owner: "   " }, { owner: 42 }]) {
    const T = load(person);
    for (const lg of ["de", "en"]) for (const k of KEYS) {
      const v = T[lg][k];
      assert.ok(v, lg + " " + k);
      assert.doesNotMatch(v, /Roger|\{owner\}/, lg + " " + k);
      assert.doesNotMatch(v, lg === "de" ? /\b(er|ihm|sein)\b/ : /\b(he|him|his|she|her)\b/i, lg + " " + k);
    }
  }
});

test("mit Namen: Name eingesetzt, keine Pronomen", () => {
  const T = load({ owner: "  Anna  Muster " });
  assert.equal(T.de["pp.evStep3T"], "Anna Muster prüft");
  assert.equal(T.en["pp.reqText"], "Anna Muster gets a message and will get back to you.");
  for (const lg of ["de", "en"]) for (const k of KEYS) {
    assert.doesNotMatch(T[lg][k], /Roger|\{owner\}/, lg + " " + k);
    assert.doesNotMatch(T[lg][k], lg === "de" ? /\b(er|ihm|sein)\b/ : /\b(he|him|his|she|her)\b/i, lg + " " + k);
  }
  assert.match(T.de["pp.whoText"], /^Anna Muster sieht/);
});

test("Texte der Marke gewinnen, auch mit Namen", () => {
  const T = load({ owner: "Anna" }, { de: { "pp.reqText": "Eigen." } });
  assert.equal(T.de["pp.reqText"], "Eigen.");
  assert.equal(T.en["pp.reqText"], "Anna gets a message and will get back to you.");
});

test("Knopf zum Event-Formular kurz (GD: bricht sonst bei 420 px um)", () => {
  const T = load({});
  assert.equal(T.de["pp.evGo"], "Zum Formular");
  assert.equal(T.en["pp.evGo"], "Application form");
});
