/**
 * CORS for JobPilot's Edge Functions. Pure functions with no Deno APIs, so they can be unit-tested anywhere.
 *
 * Only origins listed in ALLOWED_ORIGINS (comma-separated, e.g. "http://localhost:5173,https://you.github.io")
 * get CORS headers. The literal origin "null" (a dashboard opened from file://) is allowed only when
 * ALLOW_FILE_ORIGIN=true. A request without an Origin header is not a browser request. It gets no CORS headers,
 * but it still has to pass the JWT check. "*" is never used.
 */

/** Request headers supabase-js sends with functions.invoke (Supabase CORS guide). */
export const ALLOWED_HEADERS =
  "authorization, x-client-info, apikey, content-type, x-retry-count, traceparent, tracestate, baggage";
export const ALLOWED_METHODS = "POST, OPTIONS";

export interface CorsConfig {
  origins: string[];
  allowFileOrigin: boolean;
}

export type OriginCheck = "allowed" | "denied" | "none";

/** Lower-case, trimmed, without a trailing slash: "https://Me.github.io/" becomes "https://me.github.io". */
export function normalizeOrigin(origin: string): string {
  return origin.trim().replace(/\/+$/, "").toLowerCase();
}

export function corsConfigFromEnv(env: Record<string, string | undefined>): CorsConfig {
  const origins = (env.ALLOWED_ORIGINS ?? "")
    .split(",")
    .map(normalizeOrigin)
    .filter((o) => o.length > 0 && o !== "null" && o !== "*");
  return { origins, allowFileOrigin: (env.ALLOW_FILE_ORIGIN ?? "").trim().toLowerCase() === "true" };
}

/** "none" when there is no Origin header, else whether this origin may call the function. */
export function checkOrigin(origin: string | null, cfg: CorsConfig): OriginCheck {
  if (origin === null) return "none";
  if (origin === "null") return cfg.allowFileOrigin ? "allowed" : "denied";
  return cfg.origins.includes(normalizeOrigin(origin)) ? "allowed" : "denied";
}

/** Response headers: `Vary: Origin` always, CORS headers only for an allowed origin (echoed exactly). */
export function corsHeaders(origin: string | null, cfg: CorsConfig): Record<string, string> {
  const headers: Record<string, string> = { "Vary": "Origin" };
  if (origin !== null && checkOrigin(origin, cfg) === "allowed") {
    headers["Access-Control-Allow-Origin"] = origin;
    headers["Access-Control-Allow-Headers"] = ALLOWED_HEADERS;
    headers["Access-Control-Allow-Methods"] = ALLOWED_METHODS;
    headers["Access-Control-Max-Age"] = "600";
  }
  return headers;
}
