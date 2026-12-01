import { test } from "node:test";
import assert from "node:assert/strict";
import { createPoller } from "../lib/poller.js";

function env() {
  const listeners = { doc: {}, win: {} };
  const target = (name) => ({
    addEventListener: (t, fn) => ((listeners[name][t] ??= new Set()).add(fn)),
    removeEventListener: (t, fn) => listeners[name][t]?.delete(fn),
  });
  const doc = { visibilityState: "visible", ...target("doc") };
  const win = target("win");
  let now = 0;
  let seq = 0;
  const pending = new Map();
  const timers = {
    setTimeout: (fn, ms) => (pending.set(++seq, { at: now + ms, fn }), seq),
    clearTimeout: (id) => pending.delete(id),
  };
  const flush = () => new Promise((r) => setImmediate(r));
  async function advance(ms) {
    const end = now + ms;
    for (;;) {
      const next = [...pending.entries()].sort((a, b) => a[1].at - b[1].at)[0];
      if (!next || next[1].at > end) break;
      pending.delete(next[0]);
      now = next[1].at;
      next[1].fn();
      await flush();
    }
    now = end;
  }
  const fire = (name, type) => listeners[name][type]?.forEach((fn) => fn());
  return { doc, win, timers, advance, flush, fire, pending };
}

test("ticks immediately and then every interval while visible", async () => {
  const e = env();
  let n = 0;
  const p = createPoller({ tick: async () => n++, interval: 5000, ...e });
  p.start();
  await e.flush();
  assert.equal(n, 1);
  await e.advance(4999);
  assert.equal(n, 1);
  await e.advance(1);
  assert.equal(n, 2);
  await e.advance(10000);
  assert.equal(n, 4);
  p.stop();
});

test("pauses while hidden and ticks right away when visible again", async () => {
  const e = env();
  let n = 0;
  const p = createPoller({ tick: async () => n++, interval: 5000, ...e });
  p.start();
  await e.flush();
  e.doc.visibilityState = "hidden";
  e.fire("doc", "visibilitychange");
  await e.advance(60000);
  assert.equal(n, 1);
  assert.equal(e.pending.size, 0);
  e.doc.visibilityState = "visible";
  e.fire("doc", "visibilitychange");
  await e.flush();
  assert.equal(n, 2);
  p.stop();
});

test("ticks right away on window focus", async () => {
  const e = env();
  let n = 0;
  const p = createPoller({ tick: async () => n++, interval: 5000, ...e });
  p.start();
  await e.flush();
  e.fire("win", "focus");
  await e.flush();
  assert.equal(n, 2);
  p.stop();
});

test("ticks never overlap and errors don't stop polling", async () => {
  const e = env();
  let active = 0, max = 0, n = 0;
  let release;
  const p = createPoller({
    tick: async () => {
      n++; active++; max = Math.max(max, active);
      if (n === 1) await new Promise((r) => (release = r));
      active--;
      if (n === 2) throw new Error("boom");
    },
    interval: 5000, ...e,
  });
  p.start();
  await e.flush();
  e.fire("win", "focus"); // while first tick still running
  await e.flush();
  assert.equal(n, 1);
  release();
  await e.flush();
  await e.advance(5000);
  assert.equal(n, 2);
  await e.advance(5000);
  assert.equal(n, 3);
  assert.equal(max, 1);
  p.stop();
});

test("stop() cancels the timer and listeners", async () => {
  const e = env();
  let n = 0;
  const p = createPoller({ tick: async () => n++, interval: 5000, ...e });
  p.start();
  await e.flush();
  p.stop();
  e.fire("win", "focus");
  await e.advance(20000);
  assert.equal(n, 1);
});
