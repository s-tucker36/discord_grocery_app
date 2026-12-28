// grocery-sync PWA entry point (SPEC §6, §11.7).
import { createApi, ApiError, NetworkError } from "./lib/api.js";
import { createStore } from "./lib/store.js";
import { createPoller } from "./lib/poller.js";
import { groupByCategory } from "./lib/group.js";
import { ANY_STORE, groupByStore, knownStores, effectiveView, effectiveFilter, restoreFields } from "./lib/stores.js";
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
  stores: store.get("stores") ?? [],
  view: store.get("view"), // "store" | "aisle" | null (default: §11.7)
  storeFilter: store.get("storeFilter"), // store id or null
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
  viewStore: $("view-store"),
  viewAisle: $("view-aisle"),
  manageStores: $("manage-stores"),
  filterBar: $("filter-bar"),
  filterText: $("filter-text"),
  filterClear: $("filter-clear"),
  itemDialog: $("item-dialog"),
  itemTitle: $("item-title"),
  storeOptions: $("store-options"),
  catOptions: $("category-options"),
  storesDialog: $("stores-dialog"),
  storesList: $("stores-list"),
  storesEmpty: $("stores-empty"),
  addStore: $("add-store"),
  storeNameDialog: $("store-name-dialog"),
  storeNameForm: $("store-name-form"),
  storeNameTitle: $("store-name-title"),
  storeNameInput: $("store-name-input"),
  storeNameError: $("store-name-error"),
  storeNameSave: $("store-name-save"),
  storeNameCancel: $("store-name-cancel"),
  confirmDialog: $("confirm-dialog"),
  confirmTitle: $("confirm-title"),
  confirmText: $("confirm-text"),
  confirmOk: $("confirm-ok"),
  nameDialog: $("name-dialog"),
  nameForm: $("name-form"),
  nameInput: $("name-input"),
  nameError: $("name-error"),
};

// ---------------------------------------------------------------- rendering

function currentView() {
  return effectiveView(state.view, state.stores, state.items);
}

function currentFilter() {
  return currentView() === "store" ? effectiveFilter(state.storeFilter, state.stores, state.items) : null;
}

function render() {
  const readOnly = state.offline;
  els.banner.hidden = !state.offline;
  els.text.disabled = readOnly;
  els.addButton.disabled = readOnly;
  els.manageStores.disabled = readOnly;

  const view = currentView();
  const filter = currentFilter();
  els.viewStore.setAttribute("aria-pressed", String(view === "store"));
  els.viewAisle.setAttribute("aria-pressed", String(view === "aisle"));
  const filterStore = knownStores(state.stores, state.items).find((st) => st.id === filter);
  els.filterBar.hidden = !filterStore;
  if (filterStore) els.filterText.textContent = `Shopping at ${filterStore.name} (plus ${ANY_STORE})`;

  for (const node of els.list.querySelectorAll(".group, .store-section")) node.remove();
  const settled = state.loaded || state.offline;
  els.loading.hidden = settled || state.items.length > 0;

  const frag = document.createDocumentFragment();
  let shown = 0;
  if (view === "store") {
    for (const section of groupByStore(state.items, state.stores, state.categories, { onlyStoreId: filter })) {
      frag.append(renderStoreSection(section, readOnly, filter));
      shown += section.groups.reduce((n, g) => n + g.items.length, 0);
    }
  } else {
    for (const group of groupByCategory(state.items, state.categories)) {
      frag.append(renderGroup(group, "h2", readOnly, true));
      shown += group.items.length;
    }
  }
  els.empty.hidden = !(settled && shown === 0);
  els.empty.textContent = state.items.length && filterStore
    ? `Nothing to get at ${filterStore.name}.`
    : "The list is empty. Add something above or in Discord.";
  els.list.append(frag);
}

function renderGroup(group, headingTag, readOnly, showStore) {
  const section = document.createElement("section");
  section.className = "group";
  const h = document.createElement(headingTag);
  h.textContent = group.category;
  const ul = document.createElement("ul");
  for (const item of group.items) ul.append(renderItem(item, readOnly, showStore));
  section.append(h, ul);
  return section;
}

function renderStoreSection(section, readOnly, filter) {
  const el = document.createElement("section");
  el.className = "store-section";
  const count = section.groups.reduce((n, g) => n + g.items.length, 0);
  const h = document.createElement("h2");
  h.className = "store-heading";
  const countEl = document.createElement("span");
  countEl.className = "count";
  countEl.textContent = String(count);
  if (section.store) {
    // Tap a store to see only what to get there (§11.7).
    const filtered = filter === section.store.id;
    const b = document.createElement("button");
    b.type = "button";
    b.setAttribute("aria-pressed", String(filtered));
    b.setAttribute("aria-label", filtered ? `Show all stores` : `Show only ${section.store.name}`);
    const hint = document.createElement("span");
    hint.className = "hint";
    hint.textContent = filtered ? "Show all" : "Shop here";
    b.append(document.createTextNode(section.label), countEl, hint);
    b.addEventListener("click", () => setFilter(filtered ? null : section.store.id));
    h.append(b);
  } else {
    h.classList.add("static");
    h.append(document.createTextNode(section.label), " ", countEl);
  }
  el.append(h);
  for (const group of section.groups) el.append(renderGroup(group, "h3", readOnly, false));
  return el;
}

function setView(view) {
  state.view = view;
  store.set("view", view);
  render();
}

function setFilter(storeId) {
  state.storeFilter = storeId;
  store.set("storeFilter", storeId);
  render();
  window.scrollTo({ top: 0 });
}

function renderItem(item, readOnly, showStore = false) {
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
  if (showStore && item.store) {
    const tag = document.createElement("span");
    tag.className = "store-tag";
    tag.textContent = item.store.name;
    meta.append(tag);
  }
  meta.append(`added by ${item.added_by}`);
  body.append(title, meta);

  const more = document.createElement("button");
  more.type = "button";
  more.className = "more";
  more.textContent = "⋯";
  more.disabled = readOnly || pending;
  more.setAttribute("aria-label", `Store and category for ${item.name}`);
  more.addEventListener("click", () => openItemSheet(item));

  li.append(label, body, more);
  if (!readOnly && !pending) attachLongPress(body, () => openItemSheet(item));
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
  els.toasts.prepend(el);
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
  if (offline) {
    for (const d of [els.itemDialog, els.storesDialog, els.storeNameDialog, els.confirmDialog]) if (d.open) d.close();
  }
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
    loadHomeHubLink();
    if (result.changed) {
      setItems(result.items);
      loadStores(); // someone may have added, renamed or removed a store
    }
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
    // A re-added item gets its store and category from memory (§11.4);
    // put it back exactly where the person had it if those differ.
    const readded = items[0];
    const fields = readded ? restoreFields(item, readded) : {};
    if (Object.keys(fields).length) await api.updateItem(readded.id, fields).catch(() => {});
  } catch (err) {
    showError(err, `Couldn't restore ${item.name}.`);
  }
  forceRefresh();
}

// ------------------------------------------------ item sheet (store + category)

let sheetItem = null;

function optionButton(value, label, current) {
  const b = document.createElement("button");
  b.type = "submit";
  b.value = value;
  b.textContent = label;
  if (current) b.setAttribute("aria-current", "true");
  return b;
}

function renderItemSheet(item) {
  const stores = knownStores(state.stores, state.items);
  els.storeOptions.replaceChildren(
    ...stores.map((st) => optionButton(`store:${st.id}`, st.name, item.store?.id === st.id)),
    optionButton("store:none", ANY_STORE, !item.store),
    optionButton("store:new", "+ New store…", false),
  );
  els.catOptions.replaceChildren(
    ...state.categories.map((c) => optionButton(`cat:${c}`, c, c === item.category)),
  );
}

function openItemSheet(item) {
  if (state.offline || els.itemDialog.open) return;
  sheetItem = item;
  els.itemTitle.textContent = item.name;
  renderItemSheet(item);
  els.itemDialog.returnValue = "";
  els.itemDialog.showModal();
  // Pick up stores added elsewhere while the sheet is open.
  loadStores().then(() => {
    if (els.itemDialog.open && sheetItem === item) renderItemSheet(item);
  });
}

els.itemDialog.addEventListener("close", async () => {
  const item = sheetItem;
  const value = els.itemDialog.returnValue;
  sheetItem = null;
  if (!item || !value || value === "cancel") return;

  if (value.startsWith("cat:")) {
    const category = value.slice(4);
    if (category !== item.category) await changeItem(item, { category }, { category });
  } else if (value === "store:none") {
    if (item.store) await changeItem(item, { store_id: null }, { store: null });
  } else if (value === "store:new") {
    const created = await askStoreName({ title: "New store", save: (name) => api.createStore(name) });
    if (created) {
      await loadStores();
      await changeItem(item, { store_id: created.id }, { store: { id: created.id, name: created.name } });
    }
  } else if (value.startsWith("store:")) {
    const id = Number(value.slice(6));
    const st = knownStores(state.stores, state.items).find((x) => x.id === id);
    if (st && item.store?.id !== id) await changeItem(item, { store_id: id }, { store: { ...st } });
  }
});

// Optimistic update: move it now, revert if the server says no.
async function changeItem(item, fields, localPatch) {
  const before = state.items;
  setItems(state.items.map((i) => (i.id === item.id ? { ...i, ...localPatch } : i)));
  try {
    await api.updateItem(item.id, fields);
  } catch (err) {
    setItems(before);
    showError(err, "Couldn't save that change.");
  }
  forceRefresh();
}

// ------------------------------------------------------------------ stores

async function loadStores() {
  try {
    const stores = await api.stores();
    if (Array.isArray(stores)) {
      state.stores = stores;
      store.set("stores", stores);
      render();
      if (els.storesDialog.open) renderStoresList();
    }
  } catch {
    /* keep cached list */
  }
}

// Ask for a store name; `save(name)` does the request. Server errors (e.g.
// 409 "already exists") are shown in the dialog so the person can fix them.
// Resolves to save()'s result, or null if cancelled.
function askStoreName({ title, initial = "", submitLabel = "Save", save }) {
  return new Promise((resolve) => {
    els.storeNameTitle.textContent = title;
    els.storeNameSave.textContent = submitLabel;
    els.storeNameInput.value = initial;
    els.storeNameError.textContent = "";
    const finish = (result) => {
      els.storeNameForm.removeEventListener("submit", onSubmit);
      els.storeNameCancel.removeEventListener("click", onCancel);
      els.storeNameDialog.removeEventListener("cancel", onCancel);
      if (els.storeNameDialog.open) els.storeNameDialog.close();
      resolve(result);
    };
    const onSubmit = async (e) => {
      e.preventDefault();
      const name = els.storeNameInput.value.replace(/\s+/g, " ").trim();
      if (!name || name.length > 40) {
        els.storeNameError.textContent = "Use 1–40 characters.";
        return;
      }
      els.storeNameSave.disabled = true;
      try {
        finish(await save(name));
      } catch (err) {
        if (err instanceof ApiError && err.status < 500) els.storeNameError.textContent = err.message;
        else {
          finish(null);
          showError(err, "Couldn't save the store.");
        }
      } finally {
        els.storeNameSave.disabled = false;
      }
    };
    const onCancel = (e) => {
      e?.preventDefault?.();
      finish(null);
    };
    els.storeNameForm.addEventListener("submit", onSubmit);
    els.storeNameCancel.addEventListener("click", onCancel);
    els.storeNameDialog.addEventListener("cancel", onCancel);
    els.storeNameDialog.showModal();
    els.storeNameInput.focus();
  });
}

function askConfirm({ title, text, confirmLabel = "Delete" }) {
  return new Promise((resolve) => {
    els.confirmTitle.textContent = title;
    els.confirmText.textContent = text;
    els.confirmOk.textContent = confirmLabel;
    els.confirmDialog.returnValue = "";
    els.confirmDialog.addEventListener(
      "close",
      () => resolve(els.confirmDialog.returnValue === "confirm"),
      { once: true },
    );
    els.confirmDialog.showModal();
  });
}

function renderStoresList() {
  const stores = state.stores;
  els.storesEmpty.hidden = stores.length > 0;
  els.storesList.replaceChildren(
    ...stores.map((st) => {
      const li = document.createElement("li");
      const name = document.createElement("span");
      name.className = "name";
      name.textContent = st.name;
      const small = document.createElement("small");
      const n = st.item_count ?? 0;
      small.textContent = `${n} item${n === 1 ? "" : "s"} on the list`;
      name.append(small);
      const rename = document.createElement("button");
      rename.type = "button";
      rename.textContent = "Rename";
      rename.setAttribute("aria-label", `Rename ${st.name}`);
      rename.addEventListener("click", () => renameStore(st));
      const del = document.createElement("button");
      del.type = "button";
      del.className = "delete";
      del.textContent = "Delete";
      del.setAttribute("aria-label", `Delete ${st.name}`);
      del.addEventListener("click", () => deleteStore(st));
      li.append(name, rename, del);
      return li;
    }),
  );
}

async function openManageStores() {
  if (state.offline || els.storesDialog.open) return;
  renderStoresList();
  els.storesDialog.showModal();
  await loadStores();
}

async function addStore() {
  const created = await askStoreName({ title: "New store", save: (name) => api.createStore(name) });
  if (created) await loadStores();
}

async function renameStore(st) {
  const renamed = await askStoreName({
    title: `Rename ${st.name}`, initial: st.name, save: (name) => api.renameStore(st.id, name),
  });
  if (renamed) {
    await loadStores();
    forceRefresh();
  }
}

async function deleteStore(st) {
  const n = st.item_count ?? 0;
  const ok = await askConfirm({
    title: `Delete ${st.name}?`,
    text: (n ? `${n} item${n === 1 ? "" : "s"} will move to ${ANY_STORE}. ` : "") +
      `Items you usually get at ${st.name} will stop going there automatically.`,
  });
  if (!ok) return;
  try {
    await api.deleteStore(st.id);
  } catch (err) {
    if (!(err instanceof ApiError && err.code === "not_found")) showError(err, `Couldn't delete ${st.name}.`);
  }
  if (state.storeFilter === st.id) setFilter(null);
  await loadStores();
  forceRefresh();
}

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

let homeHubLinkRequested = false;

async function loadHomeHubLink() {
  if (homeHubLinkRequested) return;
  homeHubLinkRequested = true;
  try {
    const url = await api.homeHubUrl();
    if (!url) return;
    $("home-hub-link").href = url;
    $("home-hub-nav").hidden = false;
  } catch {
    // Retry after the next successful grocery refresh.
    homeHubLinkRequested = false;
  }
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
els.viewStore.addEventListener("click", () => setView("store"));
els.viewAisle.addEventListener("click", () => setView("aisle"));
els.filterClear.addEventListener("click", () => setFilter(null));
els.manageStores.addEventListener("click", () => openManageStores());
els.addStore.addEventListener("click", () => addStore());
window.addEventListener("offline", () => setOffline(true));
window.addEventListener("online", () => poller.now());

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("sw.js").catch((err) => console.warn("Service worker not registered:", err));
}

render();
loadIdentity();
loadHomeHubLink();
loadCategories();
loadStores();
poller.start();
