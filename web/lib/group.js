// Group items under category headings, in the order of the category list
// from GET /api/categories (SPEC §5.3). Categories with no items are
// omitted. Items whose category is not in the list (should not happen,
// but the list could change) are appended in their own groups at the end.
// Within a group the server order (created_at ascending) is kept.

export function groupByCategory(items, categories) {
  const buckets = new Map();
  for (const c of categories) buckets.set(c, []);
  for (const item of items) {
    const key = item.category || "Other";
    if (!buckets.has(key)) buckets.set(key, []);
    buckets.get(key).push(item);
  }
  const groups = [];
  for (const [category, list] of buckets) {
    if (list.length) groups.push({ category, items: list });
  }
  return groups;
}
