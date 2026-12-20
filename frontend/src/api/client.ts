import { demoRoom, roomPath, roomStorageKey } from "../utils/demoRoom";

/** Base path for API (same-origin /api in production / Traefik). */
export function apiBase(): string {
  return demoRoom() ? roomPath("/api") : (import.meta.env.VITE_API_BASE as string | undefined) || "/api";
}

/** Clear persisted OIDC tokens after a hard 401 (meetup no longer valid). */
function clearStoredTokens(): void {
  try {
    localStorage.removeItem(roomStorageKey("miootz_tokens"));
    localStorage.removeItem(roomStorageKey("miootz_id_token"));
  } catch {
    /* ignore */
  }
}

// A protected 401 returns the app to its sign-in screen.
function sessionExpired(): void {
  clearStoredTokens();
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
 * Fetch with auto Bearer token from localStorage.
 * Pass `skipAuth` to skip token injection (public endpoints).
 */
export async function apiFetch(
  path: string,
  init?: RequestInit & { skipAuth?: boolean },
): Promise<Response> {
  const skipAuth = init?.skipAuth;
  const headers: Record<string, string> = {
    Accept: "application/json",
  };

  // Try to get token from local storage (fallback for non-hook usage)
  if (!skipAuth) {
    try {
      const raw = localStorage.getItem(roomStorageKey("miootz_tokens"));
      if (raw) {
        const t = JSON.parse(raw) as { accessToken: string };
        if (t.accessToken) {
          headers.Authorization = `Bearer ${t.accessToken}`;
        }
      }
    } catch {
      /* ignore */
    }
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

  // Public endpoints (skipAuth) can 401 without a meetup — clearing tokens
  // and bouncing to login would trap an otherwise-valid meetup.
  if (response.status === 401 && !skipAuth) {
    sessionExpired();
  }

  return response;
}
