import { useCallback, useEffect, useRef, useState } from "react";

export interface ApiState<T> {
  data: T | undefined;
  error: string | undefined;
  /** True while a request is running; `data` may still hold the previous answer. */
  loading: boolean;
  reload: () => void;
}

const cache = new Map<string, unknown>();

async function request<T>(path: string, signal: AbortSignal): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`/api${path}`, { signal, headers: { Accept: "application/json" } });
  } catch (error) {
    if (signal.aborted) throw error;
    // An expired Access session answers with a redirect to the sign-in page, which fetch
    // cannot follow across origins.
    throw new Error("Немає зв'язку з сервером. Якщо сесія закінчилась, оновіть сторінку, щоб увійти знову.");
  }
  if (response.status === 404) throw new Error("Такого запису немає.");
  if (response.status === 403) throw new Error("Доступ закрито. Оновіть сторінку, щоб увійти знову.");
  if (!response.ok) throw new Error("База даних не відповіла. Спробуйте ще раз за хвилину.");
  return (await response.json()) as T;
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
