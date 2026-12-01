// Runs `tick` every `interval` ms while the page is visible, right away
// when it becomes visible or regains focus, and not at all while hidden.
// Ticks never overlap.

export function createPoller({ tick, interval = 5000, doc = globalThis.document, win = globalThis.window, timers = globalThis }) {
  let timer = null;
  let running = false;
  let started = false;

  const visible = () => doc.visibilityState !== "hidden";

  function schedule() {
    clear();
    if (started && visible()) timer = timers.setTimeout(run, interval);
  }

  function clear() {
    if (timer !== null) timers.clearTimeout(timer);
    timer = null;
  }

  async function run() {
    clear();
    if (!started || !visible()) return;
    if (running) return;
    running = true;
    try {
      await tick();
    } catch {
      /* tick handles its own errors */
    } finally {
      running = false;
      schedule();
    }
  }

  function onVisibility() {
    if (visible()) run();
    else clear();
  }

  return {
    start() {
      if (started) return;
      started = true;
      doc.addEventListener("visibilitychange", onVisibility);
      win.addEventListener("focus", run);
      run();
    },
    stop() {
      started = false;
      clear();
      doc.removeEventListener("visibilitychange", onVisibility);
      win.removeEventListener("focus", run);
    },
    now: run,
  };
}
