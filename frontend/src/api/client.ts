import { demoRoom, roomPath, roomStorageKey } from "../utils/demoRoom";

/** Base path for API (same-origin /api in production / Traefik). */
export function apiBase(): string {
  return demoRoom() ? roomPath("/api") : (import.meta.env.VITE_API_BASE as string | undefined) || "/api";
}

// A protected 401 returns the app to its sign-in screen.
function sessionExpired(): void {
  window.dispatchEvent(new Event("miootz-auth-expired"));
}

export async function parseApiError(res: Response): Promise<string> {
  try {
    const j = (await res.json()) as { detail?: unknown };
    const d = j.detail;
    if (typeof d === "string") return d;
    if (Array.isArray(d)) {
      return d
        .map((x) =>
          typeof x === "object" && x !== null && "msg" in x
            ? String((x as { msg: string }).msg)
            : String(x),
        )
        .join(", ");
    }
  } catch {
    /* ignore */
  }
  return res.statusText || `HTTP ${res.status}`;
}

/**
 * Fetch with the same-origin session cookie.
 * Pass `skipAuth` for public endpoints.
 */
export async function apiFetch(
  path: string,
  init?: RequestInit & { skipAuth?: boolean },
): Promise<Response> {
  const skipAuth = init?.skipAuth;
  const headers: Record<string, string> = {
    Accept: "application/json",
  };

  if (!skipAuth && import.meta.env.VITE_DEMO === "1") {
    try {
      const raw = localStorage.getItem(roomStorageKey("miootz_tokens"));
      const token = raw ? (JSON.parse(raw) as { accessToken?: string }).accessToken : undefined;
      if (token) headers.Authorization = `Bearer ${token}`;
    } catch { /* Ignore malformed demo state. */ }
  }

  if (!["GET", "HEAD", "OPTIONS"].includes((init?.method ?? "GET").toUpperCase())) {
    headers["X-Miootz"] = "1";
  }

  if (init?.body && typeof init.body === "string") {
    headers["Content-Type"] = "application/json";
  }

  const url = path.startsWith("http")
    ? path
    : `${apiBase()}${path.startsWith("/") ? "" : "/"}${path}`;

  const response = await fetch(url, {
    ...init,
    headers: {
      ...headers,
      ...init?.headers,
    },
  });

  // A public endpoint can return 401 without expiring the current session.
  if (response.status === 401 && !skipAuth) {
    sessionExpired();
  }

  return response;
}
