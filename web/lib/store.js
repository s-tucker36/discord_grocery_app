// localStorage wrapper that never throws (private mode, blocked storage).

const PREFIX = "grocery-sync:";

export function createStore(storage) {
  const backend = storage === undefined ? safeLocalStorage() : storage;
  return {
    get(key) {
      try {
        const raw = backend?.getItem(PREFIX + key);
        return raw == null ? null : JSON.parse(raw);
      } catch {
        return null;
      }
    },
    set(key, value) {
      try {
        backend?.setItem(PREFIX + key, JSON.stringify(value));
        return true;
      } catch {
        return false;
      }
    },
    remove(key) {
      try {
        backend?.removeItem(PREFIX + key);
      } catch {
        /* ignore */
      }
    },
  };
}

function safeLocalStorage() {
  try {
    return globalThis.localStorage ?? null;
  } catch {
    return null;
  }
}
