// Server runtimes only. The app owns the provider client and the response.
export const CHAT = "/v1/chat/completions";
export const RESPONSES = "/v1/responses";
export const MESSAGES = "/v1/messages";
type Endpoint = typeof CHAT | typeof RESPONSES | typeof MESSAGES;
type Fields = Record<string, unknown>;
type Tags = Partial<Record<"customer" | "feature" | "team" | "run_id" | "env", string>>;
type Options = {tags?: Tags; requestID?: string; attemptID?: string; stream?: boolean};
type Status = "ok" | "error" | "cancelled";

function field(obj: unknown, key: string): unknown {
  return typeof obj === "object" && obj !== null ? (obj as Fields)[key] : undefined;
}

function opaque(value: unknown): value is string {
  return typeof value === "string" && /^[a-z0-9][a-z0-9._:/-]{0,127}$/i.test(value) && !/^sk-/i.test(value);
}

function counts(obj: unknown, names: string[]): Fields {
  const result: Fields = {};
  for (const name of names) {
    const value = field(obj, name);
    if (typeof value === "number" && Number.isSafeInteger(value) && value >= 0) result[name] = value;
  }
  return result;
}

function usageFields(path: Endpoint, obj: unknown) {
  const result = counts(obj, path === CHAT ? ["prompt_tokens", "completion_tokens", "total_tokens"]
    : path === MESSAGES ? ["input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"]
    : ["input_tokens", "output_tokens", "total_tokens"]);
  const input = ["cached_tokens", "audio_tokens", "cache_write_tokens"];
  const output = ["reasoning_tokens", "audio_tokens"];
  const details = {
    prompt_tokens_details: input, input_tokens_details: input, completion_tokens_details: output,
    output_tokens_details: path === MESSAGES ? ["thinking_tokens"] : output,
    cache_creation: ["ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens"],
  };
  for (const [name, keys] of Object.entries(details)) {
    const part = field(obj, name);
    if (part == null) continue;
    const data = counts(part, keys);
    const writes = counts(field(part, "cache_write_tokens_details"), ["ttl_30m_tokens", "ttl_12h_tokens"]);
    if (Object.keys(writes).length) data.cache_write_tokens_details = writes;
    if (Object.keys(data).length) result[name] = data;
  }
  return result;
}

const pause = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

export class Reporter {
  sent = 0;
  dropped = 0;
  rejected = 0;
  #enabled: boolean;
  #url = "";
  #token = "";
  #queue: Fields[] = [];
  #running = false;
  #capacity: number;

  constructor(origin: string, token: string, {enabled = true, capacity = 256} = {}) {
    this.#enabled = enabled;
    this.#capacity = Number.isInteger(capacity) ? Math.min(4096, Math.max(1, capacity)) : 256;
    if (!enabled) return;
    const url = new URL(origin);
    if ((url.protocol !== "https:" && !(url.protocol === "http:" && ["127.0.0.1", "[::1]"].includes(url.hostname)))
        || url.username || url.password || url.search || url.hash || url.pathname !== "/") {
      throw new Error("Set a private HTTPS collector origin or a loopback HTTP origin");
    }
    this.#url = url.origin + "/v1/usage-events";
    this.#token = token;
  }

  attempt(path: Endpoint, model: string, options: Options = {}) {
    let enabled = this.#enabled && [CHAT, RESPONSES, MESSAGES].includes(path);
    if (enabled && options.attemptID !== undefined &&
        (typeof options.attemptID !== "string" || !/^[0-9a-f]{32}$/.test(options.attemptID))) {
      this.rejected++;
      enabled = false;
    }
    return new Attempt(path, model, options, enabled, (event) => {
      if (!this.#enabled) return;
      if (this.#queue.length >= this.#capacity) { this.dropped++; return; }
      this.#queue.push(event);
      if (!this.#running) {
        this.#running = true;
        setTimeout(() => void this.#drain(), 0);
      }
    });
  }

  async #send(event: Fields) {
    try {
      const response = await fetch(this.#url, {
        method: "POST", redirect: "error", signal: AbortSignal.timeout(1000),
        headers: {"Content-Type": "application/json", Authorization: "Bearer " + this.#token},
        body: JSON.stringify([event]),
      });
      if ([400, 401, 403, 413, 415, 422].includes(response.status)) return "rejected";
      return response.ok ? (await response.json())[0] : "retry";
    } catch { return "retry"; }
  }

  async #drain() {
    while (this.#queue.length) {
      const event = this.#queue[0];
      for (let attempt = 0; attempt < 3; attempt++) {
        if (attempt) await pause(attempt * 50);
        const outcome = await this.#send(event);
        if (outcome === "queued") { this.sent++; break; }
        if (outcome === "rejected") { this.rejected++; break; }
        if (attempt === 2) this.dropped++;
      }
      this.#queue.shift();
    }
    this.#running = false;
  }

  async flush(timeoutMs = 2000) {
    const deadline = performance.now() + timeoutMs;
    while (this.#running) {
      if (performance.now() >= deadline) return false;
      await pause(5);
    }
    return true;
  }

  async close(timeoutMs = 2000) {
    this.#enabled = false;
    const drained = await this.flush(timeoutMs);
    if (!drained && this.#queue.length > 1) this.dropped += this.#queue.splice(1).length;
    return drained;
  }
}

class Attempt {
  #event: Fields;
  #done = false;
  #complete: boolean;
  #path: Endpoint;
  #submit: (e: Fields) => void;

  constructor(path: Endpoint, model: string, options: Options, enabled: boolean, submit: (e: Fields) => void) {
    this.#done = !enabled;
    this.#path = path;
    this.#submit = submit;
    this.#complete = !options.stream;
    const tags: Fields = {};
    for (const key of ["customer", "feature", "team", "run_id", "env"]) {
      const value = field(options.tags, key);
      if (opaque(value)) tags[key] = value;
    }
    this.#event = {
      schema_version: 2, attempt_id: (enabled && options.attemptID) || crypto.randomUUID().replaceAll("-", ""),
      endpoint: path, provider: path === MESSAGES ? "anthropic" : "openai",
      requested_model: opaque(model) ? model : "unknown", started_at: new Date().toISOString(),
      stream: Boolean(options.stream), tags,
    };
    if (opaque(options.requestID)) this.#event.request_id = options.requestID;
  }

  observe<T>(value: T): T {
    if (this.#done) return value;
    try {
      const path = this.#path;
      const kind = field(value, "type");
      let part: unknown = value;
      if (path === RESPONSES && this.#event.stream) {
        if (kind !== "response.completed" && kind !== "response.incomplete" && kind !== "response.failed") return value;
        part = field(value, "response");
        this.#complete = true;
      }
      if (path === MESSAGES && this.#event.stream) {
        if (kind === "message_start") part = field(value, "message");
        else if (kind === "message_stop") { this.#complete = true; return value; }
        else if (kind !== "message_delta") return value;
      }
      const usage = field(part, "usage");
      const meta = {served_model: field(part, "model"), provider_request_id: field(part, "id"),
        service_tier: field(part, "service_tier") ?? field(usage, "service_tier")};
      for (const [key, item] of Object.entries(meta)) if (opaque(item)) this.#event[key] = item;
      if (usage != null) {
        this.#event.usage = Object.assign(this.#event.usage ?? {}, usageFields(path, usage));
        if (path === CHAT) this.#complete = true;
      }
      const speed = field(usage, "speed"), region = field(usage, "inference_geo");
      if (field(part, "tool_usage") || field(usage, "server_tool_use") || field(usage, "iterations") ||
          (speed != null && speed !== "standard") || (region != null && region !== "global")) {
        this.#event.unsupported_usage = true;
      }
    } catch { this.#event.unsupported_usage = true; }
    return value;
  }

  finish(status: Status = "ok") {
    if (this.#done) return;
    this.#done = true;
    if (!this.#complete) delete this.#event.usage;
    this.#submit({...this.#event, status, finished_at: new Date().toISOString()});
  }

  async run<T>(call: () => PromiseLike<T>): Promise<T> {
    try { return this.observe(await call()); }
    catch (error) {
      this.finish(field(error, "name") === "AbortError" ? "cancelled" : "error");
      throw error;
    } finally { this.finish(); }
  }

  async *watch<T>(source: AsyncIterable<T>) {
    let status: Status = "cancelled";
    try {
      for await (const item of source) yield this.observe(item);
      status = "ok";
    } catch (error) {
      status = field(error, "name") === "AbortError" ? "cancelled" : "error";
      throw error;
    } finally { this.finish(status); }
  }
}
