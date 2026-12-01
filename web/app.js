// grocery-sync PWA entry point (SPEC §6).
import { createApi, ApiError, NetworkError } from "./lib/api.js";
import { createStore } from "./lib/store.js";
import { createPoller } from "./lib/poller.js";
import { groupByCategory } from "./lib/group.js";
import { formatLine } from "./lib/format.js";
import { normalizeDisplayName } from "./lib/displayName.js";

const POLL_MS = 5000;
const UNDO_MS = 5000;
const LONG_PRESS_MS = 500;
const DEFAULT_CATEGORIES = [
  "Produce", "Dairy", "Meat & Seafood", "Bakery", "Pantry", "Frozen",
  "Beverages", "Snacks", "Household", "Personal Care", "Other",
];

const store = createStore();
const api = createApi({ getDisplayName: () => store.get("displayName") });

const state = {
  items: store.get("items") ?? [],
  categories: store.get("categories") ?? DEFAULT_CATEGORIES,
  loaded: false,
  offline: false,
  pending: new Set(), // ids with a DELETE in flight
  me: null,
};

const $ = (id) => document.getElementById(id);
const els = {
  form: $("add-form"),
  text: $("add-text"),
  addButton: $("add-button"),
  banner: $("offline-banner"),
  list: $("list"),
  empty: $("empty"),
  loading: $("loading"),
  toasts: $("toasts"),
  identity: $("identity"),
  catDialog: $("category-dialog"),
  catItem: $("category-item"),
  catOptions: $("category-options"),
  nameDialog: $("name-dialog"),
  nameForm: $("name-form"),
  nameInput: $("name-input"),
  nameError: $("name-error"),
};

// ---------------------------------------------------------------- rendering

function render() {
  const readOnly = state.offline;
  els.banner.hidden = !state.offline;
  els.text.disabled = readOnly;
  els.addButton.disabled = readOnly;

  for (const node of els.list.querySelectorAll(".group")) node.remove();
  const settled = state.loaded || state.offline;
  els.loading.hidden = settled || state.items.length > 0;
  els.empty.hidden = !(settled && state.items.length === 0);

  const frag = document.createDocumentFragment();
  for (const group of groupByCategory(state.items, state.categories)) {
    const section = document.createElement("section");
    section.className = "group";
    const h = document.createElement("h2");
    h.textContent = group.category;
    const ul = document.createElement("ul");
    for (const item of group.items) ul.append(renderItem(item, readOnly));
    section.append(h, ul);
    frag.append(section);
  }
  els.list.append(frag);
}

function renderItem(item, readOnly) {
  const pending = state.pending.has(item.id);
  const li = document.createElement("li");
  li.className = "item" + (pending ? " pending" : "");
  li.dataset.id = String(item.id);

  const label = document.createElement("label");
  label.className = "check";
  const box = document.createElement("input");
  box.type = "checkbox";
  box.checked = pending;
  box.disabled = readOnly || pending;
  box.setAttribute("aria-label", `Remove ${item.name}`);
  box.addEventListener("change", () => removeItem(item));
  label.append(box);

  const body = document.createElement("div");
  body.className = "body";
  const title = document.createElement("div");
  title.className = "title";
  const qty = document.createElement("span");
  qty.className = "qty";
  qty.textContent = `${item.quantity} × `;
  title.append(qty, document.createTextNode(item.name));
  if (item.size) {
    const size = document.createElement("span");
    size.className = "size";
    size.textContent = item.size;
    title.append(size);
  }
  const meta = document.createElement("div");
  meta.className = "meta";
  meta.textContent = `added by ${item.added_by}`;
  body.append(title, meta);

  const more = document.createElement("button");
  more.type = "button";
  more.className = "more";
  more.textContent = "⋯";
  more.disabled = readOnly || pending;
  more.setAttribute("aria-label", `Change category for ${item.name}`);
  more.addEventListener("click", () => openCategoryPicker(item));

  li.append(label, body, more);
  if (!readOnly && !pending) attachLongPress(body, () => openCategoryPicker(item));
  return li;
}

function attachLongPress(el, onLongPress) {
  let timer = null;
  let startX = 0;
  let startY = 0;
  const cancel = () => {
    clearTimeout(timer);
    timer = null;
  };
  el.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    startX = e.clientX;
    startY = e.clientY;
    cancel();
    timer = setTimeout(() => {
      timer = null;
      navigator.vibrate?.(10);
      onLongPress();
    }, LONG_PRESS_MS);
  });
  el.addEventListener("pointermove", (e) => {
    if (timer && Math.hypot(e.clientX - startX, e.clientY - startY) > 10) cancel();
  });
  el.addEventListener("pointerup", cancel);
  el.addEventListener("pointercancel", cancel);
  el.addEventListener("pointerleave", cancel);
  // Android fires contextmenu on long-press; use it rather than the OS menu.
  el.addEventListener("contextmenu", (e) => {
    e.preventDefault();
    cancel();
    onLongPress();
  });
}

// ------------------------------------------------------------------ toasts

function toast(message, { error = false, action, duration = error ? 6000 : 4000 } = {}) {
  const el = document.createElement("div");
  el.className = "toast" + (error ? " error" : "");
  el.setAttribute("role", error ? "alert" : "status");
  const text = document.createElement("span");
  text.textContent = message;
  el.append(text);
  let timer;
  const dismiss = () => {
    clearTimeout(timer);
    el.remove();
  };
  if (action) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = action.label;
    btn.addEventListener("click", () => {
      dismiss();
      action.onClick();
    });
    el.append(btn);
  }
  els.toasts.append(el);
  timer = setTimeout(dismiss, duration);
  return dismiss;
}

function showError(err, fallback) {
  if (err instanceof NetworkError) {
    setOffline(true);
    toast("You're offline. Try again when you're connected.", { error: true });
  } else if (err instanceof ApiError) {
    toast(err.message || fallback, { error: true });
  } else {
    console.error(err);
    toast(fallback, { error: true });
  }
}

// -------------------------------------------------------------------- sync

function setOffline(offline) {
  if (state.offline === offline) return;
  state.offline = offline;
  if (offline && els.catDialog.open) els.catDialog.close();
  render();
}

function setItems(items) {
  state.items = items;
  state.loaded = true;
  // Drop pending markers for items that are already gone.
  const ids = new Set(items.map((i) => i.id));
  for (const id of state.pending) if (!ids.has(id)) state.pending.delete(id);
  store.set("items", items);
  render();
}

async function refresh() {
  try {
    const result = await api.listItems();
    if (state.offline) setOffline(false);
    if (result.changed) setItems(result.items);
  } catch (err) {
    if (err instanceof NetworkError) setOffline(true);
    else if (err instanceof ApiError && err.status >= 500) {
      // Server reachable but unhealthy; keep the last list, stay quiet
      // to avoid a toast every 5 s.
    } else showError(err, "Couldn't load the list.");
  }
}

// After a write, fetch the full list (bypassing the ETag) right away.
async function forceRefresh() {
  api.resetEtag();
  await poller.now();
}

const poller = createPoller({ tick: refresh, interval: POLL_MS });

// ------------------------------------------------------------------ adding

async function submitText() {
  if (state.offline) return;
  const text = els.text.value;
  if (!text.trim()) return;
  if (text.length > 2000) {
    toast("That's too long (2000 characters max).", { error: true });
    return;
  }
  els.text.disabled = true;
  els.addButton.disabled = true;
  try {
    const { skipped } = await api.addItems(text);
    els.text.value = "";
    autoGrow();
    if (skipped.length) toast(`Couldn't read: ${skipped.join(", ")}`, { error: true });
  } catch (err) {
    if (err instanceof ApiError && err.code === "nothing_parsed") {
      toast("Couldn't find an item in that. Try something like “2 milk 1 gal”.", { error: true });
    } else if (err instanceof ApiError && err.code === "discord_unavailable") {
      const added = err.body?.items?.length ?? 0;
      toast(
        added
          ? `Discord is unavailable. Added ${added} item${added === 1 ? "" : "s"}, the rest weren't added.`
          : "Discord is unavailable. Nothing was added.",
        { error: true },
      );
    } else {
      showError(err, "Couldn't add that.");
    }
  } finally {
    els.text.disabled = state.offline;
    els.addButton.disabled = state.offline;
    await forceRefresh();
    if (!state.offline) els.text.focus();
  }
}

function autoGrow() {
  els.text.style.height = "auto";
  els.text.style.height = `${els.text.scrollHeight + 2}px`;
}

// ---------------------------------------------------------------- deleting

async function removeItem(item) {
  if (state.offline || state.pending.has(item.id)) return;
  state.pending.add(item.id);
  render();
  try {
    await api.deleteItem(item.id);
    state.pending.delete(item.id);
    setItems(state.items.filter((i) => i.id !== item.id));
    toast(`Removed ${item.name}`, {
      duration: UNDO_MS,
      action: { label: "Undo", onClick: () => undoRemove(item) },
    });
  } catch (err) {
    state.pending.delete(item.id);
    if (err instanceof ApiError && err.code === "not_found") {
      setItems(state.items.filter((i) => i.id !== item.id));
    } else {
      render();
      showError(err, `Couldn't remove ${item.name}.`);
    }
  }
  forceRefresh();
}

async function undoRemove(item) {
  try {
    const { items } = await api.addItems(formatLine(item));
    // A re-added item is categorized again from its name; put it back
    // where the person had it.
    const readded = items[0];
    if (readded && readded.category !== item.category) {
      await api.setCategory(readded.id, item.category).catch(() => {});
    }
  } catch (err) {
    showError(err, `Couldn't restore ${item.name}.`);
  }
  forceRefresh();
}

// ---------------------------------------------------------------- category

let pickerItem = null;

function openCategoryPicker(item) {
  if (state.offline || els.catDialog.open) return;
  pickerItem = item;
  els.catItem.textContent = item.name;
  els.catOptions.replaceChildren(
    ...state.categories.map((category) => {
      const b = document.createElement("button");
      b.type = "submit";
      b.value = category;
      b.textContent = category;
      if (category === item.category) b.setAttribute("aria-current", "true");
      return b;
    }),
  );
  els.catDialog.returnValue = "";
  els.catDialog.showModal();
}

els.catDialog.addEventListener("close", async () => {
  const item = pickerItem;
  const category = els.catDialog.returnValue;
  pickerItem = null;
  if (!item || !category || category === "cancel" || category === item.category) return;
  // Optimistic: move it now, revert on failure.
  const before = state.items;
  setItems(state.items.map((i) => (i.id === item.id ? { ...i, category } : i)));
  try {
    await api.setCategory(item.id, category);
  } catch (err) {
    setItems(before);
    showError(err, "Couldn't change the category.");
  }
  forceRefresh();
});

// ---------------------------------------------------------------- identity

function updateIdentity() {
  const me = state.me;
  const stored = store.get("displayName");
  if (me?.source === "tailscale") {
    els.identity.hidden = true;
    return;
  }
  els.identity.hidden = !stored;
  els.identity.textContent = `Adding as ${stored} · change`;
}

function askForName() {
  return new Promise((resolve) => {
    els.nameInput.value = store.get("displayName") ?? "";
    els.nameError.textContent = "";
    const onSubmit = (e) => {
      e.preventDefault();
      const result = normalizeDisplayName(els.nameInput.value);
      if (!result.ok) {
        els.nameError.textContent = result.error;
        return;
      }
      store.set("displayName", result.name);
      els.nameForm.removeEventListener("submit", onSubmit);
      els.nameDialog.removeEventListener("cancel", onCancel);
      els.nameDialog.close();
      updateIdentity();
      resolve(result.name);
    };
    // A name is needed once; Escape only closes when one is already saved.
    const onCancel = (e) => {
      if (!store.get("displayName")) e.preventDefault();
      else {
        els.nameForm.removeEventListener("submit", onSubmit);
        els.nameDialog.removeEventListener("cancel", onCancel);
        resolve(store.get("displayName"));
      }
    };
    els.nameForm.addEventListener("submit", onSubmit);
    els.nameDialog.addEventListener("cancel", onCancel);
    els.nameDialog.showModal();
    els.nameInput.focus();
  });
}

async function loadIdentity() {
  try {
    state.me = await api.me();
  } catch {
    state.me = null; // offline or server down; try again next launch
    updateIdentity();
    return;
  }
  if (state.me?.source === "default" && !store.get("displayName")) {
    await askForName();
  }
  updateIdentity();
}

async function loadCategories() {
  try {
    const categories = await api.categories();
    if (Array.isArray(categories) && categories.length) {
      state.categories = categories;
      store.set("categories", categories);
      render();
    }
  } catch {
    /* keep cached / default list */
  }
}

// ------------------------------------------------------------------- wiring

els.form.addEventListener("submit", (e) => {
  e.preventDefault();
  submitText();
});
els.text.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    submitText();
  }
});
els.text.addEventListener("input", autoGrow);
els.identity.addEventListener("click", () => askForName());
window.addEventListener("offline", () => setOffline(true));
window.addEventListener("online", () => poller.now());

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("sw.js").catch((err) => console.warn("Service worker not registered:", err));
}

render();
loadIdentity();
loadCategories();
poller.start();
