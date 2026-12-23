import { useCallback, useEffect, useRef, useState } from "react";
import { t } from "./i18n";
import type { JobView, SettingsProblem } from "./types";

export interface ApiState<T> {
  data: T | undefined;
  error: string | undefined;
  /** The server answered that there is nothing at this address: asking again won't change it. */
  missing: boolean;
  /** True while a request is running; `data` may still hold the previous answer. */
  loading: boolean;
  reload: () => void;
}

/** The last answer of every address, and when it came. */
const cache = new Map<string, { data: unknown; at: number }>();
/** An answer this young is shown as it is, without asking again: moving between pages and back. */
const FRESH_MS = 15_000;
/** Requests on their way, so two parts of a page that ask for the same address share one. */
const inFlight = new Map<string, Promise<unknown>>();

function cached<T>(path: string): T | undefined {
  return cache.get(path)?.data as T | undefined;
}

// --- the session ------------------------------------------------------------------------
// The server answers 401 when nobody is signed in or the session has run out. The app
// listens here and shows the sign-in page instead of a row of failed requests.

let ended = false;
/** Some request of this page load was answered: a 401 after that means the session ran out. */
let answered = false;
let expired = false;
const listeners = new Set<() => void>();

export const session = {
  subscribe(listener: () => void): () => void {
    listeners.add(listener);
    return () => listeners.delete(listener);
  },
  ended: (): boolean => ended,
  /**
   * The session ended while the page was open (signed out in another tab, or it ran out), not
   * a first visit without one: the sign-in page then says why it is shown.
   */
  expired: (): boolean => expired,
  end(): void {
    if (ended) return;
    ended = true;
    expired = answered;
    forgetAll();
    for (const listener of listeners) listener();
  },
};

// --- what the visitor may open ------------------------------------------------------------
// Roles are decided by the server on every request. A 403, or a 404 from a server's address,
// may mean the visitor left that server or lost a role while the page was open: the app
// listens here and asks again who they are (`/api/me`), at most once in a few seconds.

const accessListeners = new Set<() => void>();
let accessAsked = 0;

export const access = {
  subscribe(listener: () => void): () => void {
    accessListeners.add(listener);
    return () => accessListeners.delete(listener);
  },
  doubt(): void {
    const now = Date.now();
    if (now - accessAsked < 5000) return;
    accessAsked = now;
    forgetAll();
    for (const listener of accessListeners) listener();
  },
};

// --- an answer that could not be asked for again --------------------------------------------
// A list stays on screen when its reload fails for a moment (the database, the connection).
// The app listens here and says that what is shown may be old.

const outdatedListeners = new Set<(reason: string) => void>();
let outdatedSaid = -Infinity;
const SAY_AGAIN_MS = 60_000;

export const outdated = {
  subscribe(listener: (reason: string) => void): () => void {
    outdatedListeners.add(listener);
    return () => outdatedListeners.delete(listener);
  },
  say(reason: string): void {
    // A page that asks every few seconds says it once, not every time.
    if (Date.now() - outdatedSaid < SAY_AGAIN_MS) return;
    outdatedSaid = Date.now();
    for (const listener of outdatedListeners) listener(reason);
  },
};

/** A refusal by the server. Pages decide by `status` (and `code`), never by the sentence. */
export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    /** What exactly was refused, where the reference names it: "too_many_own", "too_soon", "time_in_past"… */
    readonly code?: string,
    /** 409 from moving accounts: how many more the server takes. */
    readonly room?: number,
    /** 422 from a settings form: every wrong field. */
    readonly problems?: SettingsProblem[],
    /** 409 "too_soon" from running a code again: when it may be asked again. */
    readonly nextRerunAt?: string,
    /** 422 "invalid_bear_trap": which trap's time (1 or 2), and whether it can't be read or is too far away. */
    readonly trap?: { trap: number; reason: "format" | "too_far" },
  ) {
    super(message);
  }
}

const NO_CONNECTION = t(
  "Can't reach the server. Check your connection and try again.",
  "Немає зв'язку з сервером. Перевірте інтернет і спробуйте ще раз.",
);
const SIGNED_OUT = t("Your session has ended. Sign in again.", "Сесія закінчилася. Увійдіть знову.");

async function call(path: string, init: RequestInit): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(path, init);
  } catch (error) {
    if (init.signal?.aborted) throw error;
    throw new ApiError(NO_CONNECTION, 0);
  }
  if (response.status === 401) {
    session.end();
    throw new ApiError(SIGNED_OUT, 401);
  }
  if (response.ok) answered = true;
  return response;
}

/** A server's addresses that only its managers (and the bot's owners) may ask. */
const MANAGERS_PATH = /^\/servers\/[^/]+\/(settings|reminders|calendar-pings|alliances|jobs|codes\/[^/]+\/rerun)(\/|\?|$)/;
const MANAGERS_ONLY = t("Only this server's managers can do this.", "Це можуть робити лише менеджери цього сервера.");
const OWNERS_ONLY = t("Only the bot's owners can open this.", "Це відкрито лише власникам бота.");
const DATABASE = t("The database didn't answer. Try again in a minute.", "База даних не відповіла. Спробуйте ще раз за хвилину.");
const NO_BOT = t("The bot can't be reached right now. Try again in a minute.", "Зараз не вдається зв'язатися з ботом. Спробуйте ще раз за хвилину.");
const RESTARTING = t("The site is restarting or unreachable. Try again in a minute.", "Сайт перезапускається або недоступний. Спробуйте ще раз за хвилину.");
const SITE_FAILED = t("Something went wrong on the site. Try again.", "На сайті сталася помилка. Спробуйте ще раз.");
const TOO_MANY = t("Too many requests at once. Wait a few seconds and try again.", "Забагато запитів підряд. Зачекайте кілька секунд і спробуйте ще раз.");

/** Errors are `{"error": "<a sentence in English>"}`, some with `code` or `room`. */
async function refusal(response: Response, path: string, changing: boolean): Promise<ApiError> {
  let body: { code?: unknown; room?: unknown; problems?: unknown; nextRerunAt?: unknown; trap?: unknown; reason?: unknown } = {};
  try {
    body = (await response.json()) as typeof body;
  } catch {
    // Not JSON: the status alone decides.
  }
  const code = typeof body.code === "string" ? body.code : undefined;
  const room = typeof body.room === "number" ? body.room : undefined;
  const problems = Array.isArray(body.problems) ? (body.problems as SettingsProblem[]) : undefined;
  const nextRerunAt = typeof body.nextRerunAt === "string" ? body.nextRerunAt : undefined;
  // The message of a 422 is replaced below, so the trap it is about is kept on its own.
  const trap =
    typeof body.trap === "number" ? { trap: body.trap, reason: body.reason === "too_far" ? ("too_far" as const) : ("format" as const) } : undefined;
  const status = response.status;
  const ofServer = path.startsWith("/servers/");
  const forManagers = MANAGERS_PATH.test(path);
  if (status === 403 || (status === 404 && ofServer)) access.doubt();

  // Say what failed. The API answers 503 for its database, and 503 with "queue_unavailable"
  // when the bot can't be handed the work (nothing was done); 502 and 504 come from the proxy
  // in front while the API restarts. Anything else on a read is a fault of the site itself.
  let message =
    code === "queue_unavailable"
      ? NO_BOT
      : changing
        ? t("Couldn't save. Try again in a minute.", "Не вдалося зберегти. Спробуйте ще раз за хвилину.")
        : status === 503
          ? DATABASE
          : status === 502 || status === 504
            ? RESTARTING
            : SITE_FAILED;
  if (status === 404) {
    message = changing ? t("That record no longer exists.", "Такого запису вже немає.") : t("There is no such record.", "Такого запису немає.");
  } else if (status === 403) {
    message = forManagers
      ? MANAGERS_ONLY
      : !changing
        ? OWNERS_ONLY
        : ofServer
          ? t("You can change only the accounts you added.", "Змінювати можна лише ті акаунти, які додали ви.")
          : t("Only the bot's owners can do this.", "Це можуть робити лише власники бота.");
  } else if (status === 409) {
    message = t("This can't be done right now. Reload the page to see why.", "Зараз це зробити не можна. Оновіть сторінку, щоб побачити чому.");
  } else if (status === 422) {
    message = t("The server didn't accept this request. Reload the page and try again.", "Сервер не прийняв цей запит. Оновіть сторінку і спробуйте ще раз.");
  } else if (status === 429) {
    message = TOO_MANY;
  }
  return new ApiError(message, status, code, room, problems, nextRerunAt, trap);
}

async function request<T>(path: string, signal?: AbortSignal): Promise<T> {
  const response = await call(`/api${path}`, { signal, headers: { Accept: "application/json" } });
  if (!response.ok) throw await refusal(response, path, false);
  return (await response.json()) as T;
}

/** One request for an address however many ask at once; its answer goes to the cache. */
function load<T>(path: string): Promise<T> {
  const running = inFlight.get(path);
  if (running) return running as Promise<T>;
  const generation = cacheGeneration;
  const promise = request<T>(path)
    .then((data) => {
      // A change made meanwhile may have made this answer old: shown, but not kept.
      if (generation === cacheGeneration) cache.set(path, { data, at: Date.now() });
      return data;
    })
    .finally(() => inFlight.delete(path));
  inFlight.set(path, promise);
  return promise;
}

/**
 * Reads `/api{path}` once, outside a component: for a page that walks through a list (every
 * page of a search), where useApi's one address per hook does not fit. Shares the cache.
 */
export function get<T>(path: string): Promise<T> {
  return load<T>(path);
}

/**
 * Makes a change through `/api{path}` and returns the answer (nothing for a 204). The server
 * checks who may do it; a refusal is an `ApiError` with the status.
 */
export async function send<T = void>(method: "PATCH" | "POST" | "PUT" | "DELETE", path: string, body?: unknown): Promise<T> {
  const response = await call(`/api${path}`, {
    method,
    headers: { Accept: "application/json", ...(body === undefined ? {} : { "Content-Type": "application/json" }) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) throw await refusal(response, path, true);
  // Every list and detail may show what just changed.
  forgetAll();
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

/** Forgets every loaded answer, so what is on screen is asked for again when it reloads. */
export function forget(): void {
  forgetAll();
}

let cacheGeneration = 0;

function forgetAll(): void {
  cacheGeneration += 1;
  cache.clear();
  inFlight.clear();
}

/** Tells the server what the page is showing. Changes nothing on the page; its answer is there for whoever wants it (undefined on any failure). */
export function notify<T = unknown>(path: string): Promise<T | undefined> {
  return call(`/api${path}`, { method: "POST", headers: { Accept: "application/json" } })
    .then((response) => (response.ok ? (response.json() as Promise<T>) : undefined))
    .catch(() => undefined);
}

/** Ends the session on the server, then opens the sign-in page. Ask about unsaved changes before. */
export async function signOut(): Promise<void> {
  try {
    await fetch("/auth/logout", { method: "POST" });
  } finally {
    window.location.assign("/");
  }
}

/** The server or the connection is out for a moment; a refusal (403, 404) is about the thing itself. */
const passing = (error: unknown): boolean => !(error instanceof ApiError) || error.status === 0 || error.status === 429 || error.status >= 500;

/**
 * Loads `/api{path}`; a null path loads nothing. An answer younger than `FRESH_MS` is shown
 * without asking again; an older one is shown while the new one is on its way, and stays
 * (with `error` set) when the new one can't be had for a moment. `reload()` always asks.
 */
export function useApi<T>(path: string | null): ApiState<T> {
  const [state, setState] = useState<{ data?: T; error?: string; missing?: boolean; loading: boolean; path: string | null }>(() => ({
    data: path ? cached<T>(path) : undefined,
    loading: Boolean(path),
    path,
  }));
  const [attempt, setAttempt] = useState(0);
  const forced = useRef(false);
  // The last answer shown, and of which address: while another one loads it is still on screen.
  const shown = useRef<{ path: string; data: T } | undefined>(undefined);

  useEffect(() => {
    if (!path) {
      setState({ loading: false, path });
      return;
    }
    const kept = cache.get(path);
    if (kept && !forced.current && Date.now() - kept.at < FRESH_MS) {
      shown.current = { path, data: kept.data as T };
      setState({ data: kept.data as T, loading: false, path });
      return;
    }
    if (forced.current) {
      forced.current = false;
      inFlight.delete(path); // a reload asks anew, not for an answer already on its way
    }
    let current = true;
    if (kept) shown.current = { path, data: kept.data as T };
    setState({ data: shown.current?.data, loading: true, path });
    load<T>(path)
      .then((data) => {
        if (!current) return;
        shown.current = { path, data };
        setState({ data, loading: false, path });
      })
      .catch((error: unknown) => {
        if (!current) return;
        const message = error instanceof Error ? error.message : String(error);
        const old = passing(error) && shown.current?.path === path ? shown.current.data : undefined;
        if (old !== undefined) outdated.say(message);
        setState({ data: old, error: message, missing: error instanceof ApiError && error.status === 404, loading: false, path });
      });
    return () => {
      current = false;
    };
  }, [path, attempt]);

  const reload = useCallback(() => {
    forced.current = true;
    setAttempt((value) => value + 1);
  }, []);
  // The address changed in this very render: what is held is still about the one before.
  if (state.path !== path) return { data: path ? state.data : undefined, error: undefined, missing: false, loading: Boolean(path), reload };
  return { data: state.data, error: state.error, missing: state.missing ?? false, loading: state.loading, reload };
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

/**
 * The text of a search box whose settled value is kept in the address (`inAddress`): what is
 * typed goes there a little later through `write`, and an address changed elsewhere (Back, a
 * link of the menu) comes back into the box.
 */
export function useAddressText(inAddress: string, write: (value: string) => void): [string, (value: string) => void] {
  const [text, setText] = useState(inAddress);
  const settled = useDebounced(text.trim());
  // What the box and the address agreed on last.
  const agreed = useRef(inAddress);
  useEffect(() => {
    if (inAddress === agreed.current) return;
    agreed.current = inAddress;
    setText(inAddress);
  }, [inAddress]);
  useEffect(() => {
    if (settled === agreed.current) return;
    agreed.current = settled;
    write(settled);
    // Only the settled text drives this.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [settled]);
  return [text, setText];
}

// --- work the bot does for the site ---------------------------------------------------------

const POLL_MS = 2000;
// A job fails by itself after two minutes of waiting or ten of running; this is a net under that.
const GIVE_UP_MS = 13 * 60 * 1000;

export interface JobState<Result> {
  job: JobView<Result> | undefined;
  /** The job can't be read any more (the visitor left the server, or the connection is gone). */
  lost: string | undefined;
}

/**
 * Follows a job the bot does: reads `/api{path}` every two seconds until it is done or
 * failed. `started` is the job as the POST answered it. A null path follows nothing.
 */
export function useJob<Result>(path: string | null, started?: JobView<Result>): JobState<Result> {
  const [state, setState] = useState<JobState<Result> & { path: string | null }>({ job: started, lost: undefined, path });

  useEffect(() => {
    if (!path) {
      setState({ job: undefined, lost: undefined, path });
      return;
    }
    setState({ job: started, lost: undefined, path });
    const controller = new AbortController();
    const since = Date.now();
    let misses = 0;
    let timer: ReturnType<typeof setTimeout>;

    const read = () => {
      request<JobView<Result>>(path, controller.signal)
        .then((job) => {
          misses = 0;
          setState({ job, lost: undefined, path });
          if (job.status === "done" || job.status === "failed") {
            forgetAll();
            return;
          }
          if (Date.now() - since > GIVE_UP_MS) {
            setState({ job, lost: t("The bot hasn't answered for too long. Reload the list to see what was done.", "Бот надто довго не відповідає. Оновіть список, щоб побачити, що зроблено."), path });
            return;
          }
          timer = setTimeout(read, POLL_MS);
        })
        .catch((error: unknown) => {
          if (controller.signal.aborted) return;
          misses += 1;
          const status = error instanceof ApiError ? error.status : 0;
          // A lost connection may come back; a refusal will not change.
          if (status === 0 || status === 429 || status >= 500) {
            if (misses < 8) {
              timer = setTimeout(read, POLL_MS * 2);
              return;
            }
          }
          setState((current) => ({ job: current.job, lost: error instanceof Error ? error.message : String(error), path }));
        });
    };
    timer = setTimeout(read, 900);
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
    // `started` is the first picture of the same job, not a reason to start again.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path]);

  return state.path === path ? { job: state.job, lost: state.lost } : { job: started, lost: undefined };
}
