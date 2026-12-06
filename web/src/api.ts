import { useCallback, useEffect, useRef, useState } from "react";
import { t } from "./i18n";

export interface ApiState<T> {
  data: T | undefined;
  error: string | undefined;
  /** True while a request is running; `data` may still hold the previous answer. */
  loading: boolean;
  reload: () => void;
}

const cache = new Map<string, unknown>();

// --- the session ------------------------------------------------------------------------
// The server answers 401 when nobody is signed in or the session has run out. The app
// listens here and shows the sign-in page instead of a row of failed requests.

let ended = false;
const listeners = new Set<() => void>();

export const session = {
  subscribe(listener: () => void): () => void {
    listeners.add(listener);
    return () => listeners.delete(listener);
  },
  ended: (): boolean => ended,
  end(): void {
    if (ended) return;
    ended = true;
    cache.clear();
    for (const listener of listeners) listener();
  },
};

const NO_CONNECTION = t(
  "Can't reach the server. Check your connection and try again.",
  "Немає зв'язку з сервером. Перевірте інтернет і спробуйте ще раз.",
);
const SIGNED_OUT = t("Your session has ended. Sign in again.", "Сесія закінчилась. Увійдіть знову.");

async function call(path: string, init: RequestInit): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(path, init);
  } catch (error) {
    if (init.signal?.aborted) throw error;
    throw new Error(NO_CONNECTION);
  }
  if (response.status === 401) {
    session.end();
    throw new Error(SIGNED_OUT);
  }
  if (response.status === 429) {
    throw new Error(t("Too many requests at once. Wait a few seconds and try again.", "Забагато запитів підряд. Зачекайте кілька секунд і спробуйте ще раз."));
  }
  return response;
}

async function request<T>(path: string, signal: AbortSignal): Promise<T> {
  const response = await call(`/api${path}`, { signal, headers: { Accept: "application/json" } });
  if (response.status === 404) throw new Error(t("There is no such record.", "Такого запису немає."));
  if (response.status === 403) throw new Error(t("Only admins can see this section.", "Цей розділ бачать лише адміністратори."));
  if (!response.ok) {
    throw new Error(t("The database didn't answer. Try again in a minute.", "База даних не відповіла. Спробуйте ще раз за хвилину."));
  }
  return (await response.json()) as T;
}

/** Makes a change through `/api{path}` and returns the changed record. Admins only. */
export async function send<T>(method: "PATCH" | "POST", path: string, body?: unknown): Promise<T> {
  const response = await call(`/api${path}`, {
    method,
    headers: { Accept: "application/json", ...(body === undefined ? {} : { "Content-Type": "application/json" }) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (response.status === 404) throw new Error(t("That record no longer exists.", "Такого запису вже немає."));
  if (response.status === 403) throw new Error(t("Only an admin can do this.", "Це може робити лише адміністратор."));
  if (!response.ok) throw new Error(t("Couldn't save. Try again in a minute.", "Не вдалося зберегти. Спробуйте ще раз за хвилину."));
  // Every list and detail may show what just changed.
  cache.clear();
  return (await response.json()) as T;
}

/** Tells the server what the page is showing, without waiting for or showing the answer. Changes nothing on the page. */
export function notify(path: string): void {
  call(`/api${path}`, { method: "POST", headers: { Accept: "application/json" } }).catch(() => undefined);
}

/** Ends the session on the server, then opens the sign-in page. */
export async function signOut(): Promise<void> {
  try {
    await fetch("/auth/logout", { method: "POST" });
  } finally {
    window.location.assign("/");
  }
}

/** Loads `/api{path}`; a null path loads nothing. Shows the cached answer while refreshing. */
export function useApi<T>(path: string | null): ApiState<T> {
  const [state, setState] = useState<{ data?: T; error?: string; loading: boolean; path: string | null }>(() => ({
    data: path ? (cache.get(path) as T | undefined) : undefined,
    loading: Boolean(path),
    path,
  }));
  const [attempt, setAttempt] = useState(0);
  const previous = useRef<T | undefined>(undefined);

  useEffect(() => {
    if (!path) {
      setState({ loading: false, path });
      return;
    }
    const controller = new AbortController();
    const cached = cache.get(path) as T | undefined;
    setState({ data: cached ?? previous.current, loading: true, path });
    request<T>(path, controller.signal)
      .then((data) => {
        cache.set(path, data);
        previous.current = data;
        setState({ data, loading: false, path });
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        setState({ error: error instanceof Error ? error.message : String(error), loading: false, path });
      });
    return () => controller.abort();
  }, [path, attempt]);

  const reload = useCallback(() => setAttempt((value) => value + 1), []);
  return { data: state.data, error: state.error, loading: state.loading, reload };
}

/** The value, a little later: for search boxes that should not query on every keystroke. */
export function useDebounced<T>(value: T, delay = 250): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), delay);
    return () => clearTimeout(timer);
  }, [value, delay]);
  return settled;
}
