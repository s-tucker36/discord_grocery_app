// Validation for the name sent as X-Display-Name (SPEC §5.2: 1–64 chars).
//
// Browsers refuse to send header values outside ISO-8859-1 (fetch throws a
// TypeError), so the name is limited to printable Latin-1 characters.

const PRINTABLE_LATIN1 = /^[\x20-\x7E\xA0-\xFF]+$/;

export function normalizeDisplayName(raw) {
  const name = String(raw ?? "").replace(/\s+/g, " ").trim();
  if (name.length < 1) return { ok: false, error: "Please enter a name." };
  if (name.length > 64) return { ok: false, error: "Use 64 characters or fewer." };
  if (!PRINTABLE_LATIN1.test(name)) {
    return { ok: false, error: "Use letters, numbers and basic punctuation only (no emoji)." };
  }
  return { ok: true, name };
}
