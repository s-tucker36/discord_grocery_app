// Store views (SPEC §11.7). Pure functions; app.js does the DOM.
//
// Items carry their store as { id, name } or null ("Any store"). The store
// list from GET /api/stores gives the full set, but grouping also works from
// the items alone, so a store created by someone else shows up even before
// the store list is refreshed.

import { groupByCategory } from "./group.js";

export const ANY_STORE = "Any store";
export const VIEWS = ["store", "aisle"];

const byName = (a, b) =>
  a.name.localeCompare(b.name, undefined, { sensitivity: "base" }) || a.id - b.id;

// Stores known from the list and from items, alphabetical, one entry per id.
export function knownStores(stores, items) {
  const map = new Map();
  for (const s of stores ?? []) map.set(s.id, { id: s.id, name: s.name });
  for (const i of items ?? []) if (i.store && !map.has(i.store.id)) map.set(i.store.id, { ...i.store });
  return [...map.values()].sort(byName);
}

// By store (§11.7): a section per store that has items, alphabetical, then
// Any store; each grouped by category inside. With `onlyStoreId`, just that
// store and Any store (the view at the shop).
export function groupByStore(items, stores, categories, { onlyStoreId = null } = {}) {
  const sections = [];
  for (const store of knownStores(stores, items)) {
    if (onlyStoreId !== null && store.id !== onlyStoreId) continue;
    const mine = items.filter((i) => i.store?.id === store.id);
    if (mine.length) sections.push({ store, label: store.name, groups: groupByCategory(mine, categories) });
  }
  const any = items.filter((i) => !i.store);
  if (any.length) sections.push({ store: null, label: ANY_STORE, groups: groupByCategory(any, categories) });
  return sections;
}

// The saved view if valid, else By store once any store exists (§11.7).
export function effectiveView(saved, stores, items) {
  if (VIEWS.includes(saved)) return saved;
  return knownStores(stores, items).length ? "store" : "aisle";
}

// A saved filter only applies if that store still exists.
export function effectiveFilter(savedStoreId, stores, items) {
  if (savedStoreId == null) return null;
  return knownStores(stores, items).some((s) => s.id === savedStoreId) ? savedStoreId : null;
}

// Fields to PATCH so a re-added item (Undo) matches the removed one.
export function restoreFields(removed, readded) {
  const fields = {};
  if (readded.category !== removed.category) fields.category = removed.category;
  if ((readded.store?.id ?? null) !== (removed.store?.id ?? null)) fields.store_id = removed.store?.id ?? null;
  return fields;
}
