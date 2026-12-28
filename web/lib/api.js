// Client for the endpoints in SPEC §5 and §11.5. Nothing else is called.

export class ApiError extends Error {
  constructor(status, code, message, body) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.body = body;
  }
}

// Thrown when the request never reached the server (offline, DNS, etc).
export class NetworkError extends Error {
  constructor(cause) {
    super("Can't reach the server.");
    this.name = "NetworkError";
    this.cause = cause;
  }
}

export function createApi({ fetch: fetchImpl = globalThis.fetch.bind(globalThis), base = "/api", getDisplayName = () => null } = {}) {
  let itemsEtag = null;

  async function request(method, path, { body, headers = {} } = {}) {
    const h = { Accept: "application/json", ...headers };
    const name = getDisplayName();
    if (name) h["X-Display-Name"] = name;
    const init = { method, headers: h, cache: "no-store" };
    if (body !== undefined) {
      h["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    let res;
    try {
      res = await fetchImpl(base + path, init);
    } catch (err) {
      throw new NetworkError(err);
    }
    return res;
  }

  async function readJson(res) {
    const text = await res.text();
    if (!text) return null;
    try {
      return JSON.parse(text);
    } catch {
      return null;
    }
  }

  async function fail(res) {
    const body = await readJson(res);
    const err = body?.error;
    throw new ApiError(
      res.status,
      err?.code ?? "internal",
      err?.message ?? `Request failed (${res.status}).`,
      body,
    );
  }

  return {
    async me() {
      const res = await request("GET", "/me");
      if (!res.ok) await fail(res);
      return readJson(res);
    },

    async homeHubUrl() {
      const res = await request("GET", "/home-hub");
      if (!res.ok) await fail(res);
      return (await readJson(res))?.url ?? null;
    },

    async categories() {
      const res = await request("GET", "/categories");
      if (!res.ok) await fail(res);
      return (await readJson(res)).categories;
    },

    // Returns { changed: false } on 304, else { changed: true, items }.
    async listItems() {
      const headers = itemsEtag ? { "If-None-Match": itemsEtag } : {};
      const res = await request("GET", "/items", { headers });
      if (res.status === 304) return { changed: false };
      if (!res.ok) await fail(res);
      const body = await readJson(res);
      itemsEtag = res.headers.get("ETag");
      return { changed: true, items: body.items };
    },

    resetEtag() {
      itemsEtag = null;
    },

    // Resolves to { items, skipped }. On 502 the ApiError body carries
    // the items created before Discord failed (body.items).
    async addItems(text) {
      const res = await request("POST", "/items", { body: { text } });
      if (res.status !== 201) await fail(res);
      const body = await readJson(res);
      return { items: body.items ?? [], skipped: body.skipped ?? [] };
    },

    async setCategory(id, category) {
      return this.updateItem(id, { category });
    },

    // fields: { category?, store_id? } (store_id null = Any store). SPEC §11.5.
    async updateItem(id, fields) {
      const res = await request("PATCH", `/items/${encodeURIComponent(id)}`, { body: fields });
      if (!res.ok) await fail(res);
      return readJson(res);
    },

    async stores() {
      const res = await request("GET", "/stores");
      if (!res.ok) await fail(res);
      return (await readJson(res)).stores;
    },

    async createStore(name) {
      const res = await request("POST", "/stores", { body: { name } });
      if (res.status !== 201) await fail(res);
      return readJson(res);
    },

    async renameStore(id, name) {
      const res = await request("PATCH", `/stores/${encodeURIComponent(id)}`, { body: { name } });
      if (!res.ok) await fail(res);
      return readJson(res);
    },

    async deleteStore(id) {
      const res = await request("DELETE", `/stores/${encodeURIComponent(id)}`);
      if (res.status !== 204) await fail(res);
    },

    async deleteItem(id) {
      const res = await request("DELETE", `/items/${encodeURIComponent(id)}`);
      if (res.status !== 204) await fail(res);
    },
  };
}
