// Work the bot does for the site (docs/web.md, "Work the bot does for the site", and
// docs/web-api.md, "Jobs: the limits and every error code"): how a page asks for it, follows it, and says in plain
// words why it was refused or failed.
import { type ReactNode, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router";

import type { JobView } from "./types";
import { ApiError, access, useJob } from "./api";
import { Spinner, useToast } from "./components/ui";
import { plural } from "./format";
import { t } from "./i18n";
import { useMe } from "./me";

/** A 429 that carries a code: too many jobs are open. Undefined for any other refusal. */
export function tooManyJobs(problem: unknown): string | undefined {
  if (!(problem instanceof ApiError) || problem.status !== 429) return undefined;
  if (problem.code === "too_many_own") {
    return t(
      "The bot is still working on three of your requests (counted over all servers and kinds). Wait until one finishes, then try again.",
      "Бот іще виконує три ваші запити (рахуються всі сервери й усі види запитів). Дочекайтеся, поки один завершиться, і спробуйте ще раз.",
    );
  }
  if (problem.code === "too_many") {
    return t(
      "The bot has twenty requests waiting from everyone together and takes no more for now. Try again in a quarter of a minute.",
      "У бота вже двадцять запитів від усіх разом, і більше він поки не бере. Спробуйте ще раз за чверть хвилини.",
    );
  }
  return undefined;
}

/** What every kind of job can fail with. A kind's own codes come from the page that asks. */
const GENERAL: Record<string, string> = {
  bot_unavailable: t(
    "The bot didn't take this request: it is probably restarting. Nothing was changed. Try again in a few minutes.",
    "Бот не взяв цей запит: імовірно, він перезапускається. Нічого не змінено. Спробуйте ще раз за кілька хвилин.",
  ),
  timeout: t(
    "The bot didn't finish in time, so it is not known whether the change was made.",
    "Бот не встиг завершити, тож невідомо, чи зміну зроблено.",
  ),
  error: t("Something went wrong in the bot. Try again in a minute.", "У боті щось пішло не так. Спробуйте ще раз за хвилину."),
  unknown_kind: t(
    "The bot is older than the site and can't do this yet. It will work after the bot's next update.",
    "Бот старіший за сайт і ще цього не вміє. Це запрацює після наступного оновлення бота.",
  ),
  forbidden: t("This Discord account can't use the bot.", "Цей Discord-акаунт не може користуватися ботом."),
  not_member: t(
    "Discord says you are not in this server any more, so nothing was changed.",
    "За даними Discord вас уже немає на цьому сервері, тож нічого не змінено.",
  ),
  not_found: t("The bot is not in this server any more, so nothing was changed.", "Бота вже немає на цьому сервері, тож нічого не змінено."),
  not_manager: t(
    "Discord says you don't manage the bot in this server any more, so nothing was changed.",
    "За даними Discord ви більше не керуєте ботом на цьому сервері, тож нічого не змінено.",
  ),
  invalid: t("The bot didn't accept this request. Reload the page and try again.", "Бот не прийняв цей запит. Оновіть сторінку і спробуйте ще раз."),
};

/** These mean the visitor's place in the server changed: the app asks again who they are. */
const ROLE_LOST = new Set(["not_member", "not_found", "not_manager"]);

/**
 * Why a failed job failed, in the page's language. `own` are the texts of the codes only this
 * kind has (and may replace a general one, to say what a timeout means here). A code nobody
 * knows (a newer bot) falls back to the bot's English sentence.
 */
export function whyJobFailed(job: Pick<JobView, "error" | "message">, own: Record<string, string> = {}): string {
  const code = job.error ?? "";
  return own[code] ?? GENERAL[code] ?? job.message ?? GENERAL.error;
}

export interface BotJob<Result> {
  /** Where the request is: not asked, being sent, waiting for the bot, in work, ended. */
  phase: "idle" | "sending" | "waiting" | "running" | "done" | "failed";
  job: JobView<Result> | undefined;
  /** The result of a job that is done. */
  result: Result | null;
  /** Why it failed: the job's code, or "lost" when the job can't be read any more. */
  failure: { code: string; message: string | null } | null;
  /** The request was refused before any job existed (422, 409, 429, 403…). */
  refusal: unknown;
  /** Seconds the bot has had the job. */
  waited: number;
  start: (ask: () => Promise<JobView<Result>>) => void;
  /** Back to "not asked", forgetting the last job. */
  reset: () => void;
}

/** Keeps a job beyond the page: see useTrackedJob. */
export interface KeepJob {
  /** What the page calls this kind of request, e.g. "alliance-import". */
  key: string;
  /** The address that shows the job's result, for the toast's Details, e.g. `${base}/players?import=1`. */
  link: string;
}

/**
 * Asks the bot for something and follows it to the end. `api` is the start of the server's
 * addresses ("/servers/<id>"). `onEnd` is called once per job when it is done, failed or
 * can't be read any more: the place to load the data again.
 *
 * With `keep` the job outlives the page (see useTrackedJob): opened again, even after a
 * reload, the page finds the same job where it is, and a job that ends while the page is
 * closed is told in a toast. `onEnd` is then called only for an end the page was open for.
 */
export function useBotJob<Result>(api: string, onEnd?: (job: JobView<Result> | undefined) => void, keep?: KeepJob): BotJob<Result> {
  const kept = useTrackedJob<Result>(keep ? keep.key : null, api, keep?.link ?? "");
  const [started, setStarted] = useState<JobView<Result> | null>(null);
  const [sending, setSending] = useState(false);
  const [refusal, setRefusal] = useState<unknown>(undefined);
  // An answer that is already the end (nothing was left for the bot to do) is not asked about again.
  const settled = started !== null && (started.status === "done" || started.status === "failed");
  const followed = useJob<Result>(!keep && started && !settled ? `${api}/jobs/${started.id}` : null, started ?? undefined);

  // A kept job is followed by <JobsProvider>; a page's own one here.
  const id = keep ? (kept.job?.id ?? null) : (started?.id ?? null);
  const job = keep ? kept.job : settled ? (started ?? undefined) : followed.job;
  const lost = keep ? kept.lost : settled ? undefined : followed.lost;

  const ended = job?.status === "done" || job?.status === "failed" || Boolean(lost);
  const open = id !== null && !ended;

  const [waited, setWaited] = useState(0);
  useEffect(() => {
    if (!open) return;
    setWaited(0);
    const timer = setInterval(() => setWaited((seconds) => seconds + 1), 1000);
    return () => clearInterval(timer);
  }, [open, id]);

  // A kept job that ended before the page opened was told already (by a toast).
  const told = useRef<string | null>(kept.ended ? (kept.job?.id ?? null) : null);
  const onEndNow = useRef(onEnd);
  onEndNow.current = onEnd;
  useEffect(() => {
    if (id === null || !ended || told.current === id) return;
    told.current = id;
    if (job?.status === "failed" && ROLE_LOST.has(job.error ?? "")) access.doubt();
    onEndNow.current?.(job);
    // Told once per job, when it ends.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ended, id]);

  const start = (ask: () => Promise<JobView<Result>>) => {
    setSending(true);
    setRefusal(undefined);
    setStarted(null);
    if (keep) kept.forget();
    ask()
      .then((answer) => (keep ? kept.track(answer) : setStarted(answer)))
      .catch((problem: unknown) => setRefusal(problem))
      .finally(() => setSending(false));
  };

  const reset = () => {
    setStarted(null);
    setRefusal(undefined);
    if (keep) kept.forget();
  };

  let phase: BotJob<Result>["phase"] = "idle";
  if (sending) phase = "sending";
  else if (id !== null && lost) phase = "failed";
  else if (id !== null && job?.status === "done") phase = "done";
  else if (id !== null && job?.status === "failed") phase = "failed";
  else if (id !== null) phase = job?.status === "running" ? "running" : "waiting";

  const failure =
    phase !== "failed" ? null : lost ? { code: "lost", message: lost } : { code: job?.error ?? "error", message: job?.message ?? null };

  return {
    phase,
    job: id !== null ? job : undefined,
    result: phase === "done" ? (job?.result ?? null) : null,
    failure,
    refusal,
    waited,
    start,
    reset,
  };
}

// --- jobs that outlive their page -------------------------------------------------------------
// Adding accounts or importing an alliance can take minutes, and the waiting screen says the
// dialog may be closed. The visitor then often goes to another page, or a phone reloads the tab
// after a switch to another app: the page that asked is gone, and with it the result (which IDs
// failed, which to try again), although the server keeps the job readable for 7 days. So such a
// job is written down here, in the tab's sessionStorage: <JobsProvider> follows it on any page
// and says in a toast when it ends, and the page, opened again, shows it where it is.

/** A job written down to be followed beyond its page. */
interface Tracked {
  /** What the page calls the request; with `api` and `user`, how the page finds it again. */
  key: string;
  api: string;
  id: string;
  /** Where the result is shown: the toast's Details opens it. */
  link: string;
  /** Who asked: someone else signed in later in the same tab sees nothing of it. */
  user: string;
  /** When it was asked, in ms. */
  at: number;
  /** The job as it was last read. */
  job: JobView<unknown>;
  /** It can't be read any more: why. */
  lost?: string;
}

const JOBS_KEY = "kingshot-web-jobs";
// The server keeps a finished job readable for 7 days (docs/web.md).
const KEEP_MS = 7 * 24 * 60 * 60 * 1000;

const endedJob = (entry: { job: JobView<unknown>; lost?: string }): boolean =>
  entry.lost !== undefined || entry.job.status === "done" || entry.job.status === "failed";

function readTracked(): Tracked[] {
  try {
    const value: unknown = JSON.parse(sessionStorage.getItem(JOBS_KEY) ?? "[]");
    if (!Array.isArray(value)) return [];
    const since = Date.now() - KEEP_MS;
    return (value as Tracked[]).filter((entry) => typeof entry?.id === "string" && typeof entry.at === "number" && entry.at > since && entry.job);
  } catch {
    return [];
  }
}

let tracked: Tracked[] = readTracked();
const trackedListeners = new Set<() => void>();
/** The pages open now, by key and api: a job that ends while its page is open is told by the page. */
const watching = new Map<string, number>();
const watchKey = (key: string, api: string): string => `${key} ${api}`;

const trackedJobs = {
  subscribe(listener: () => void): () => void {
    trackedListeners.add(listener);
    return () => trackedListeners.delete(listener);
  },
  list: (): Tracked[] => tracked,
  save(next: Tracked[]): void {
    tracked = next;
    try {
      sessionStorage.setItem(JOBS_KEY, JSON.stringify(next));
    } catch {
      // Private mode or full: the job is followed for as long as the page stays loaded.
    }
    for (const listener of trackedListeners) listener();
  },
};

export interface TrackedJob<Result> {
  /** The page's last job, as last read: running, ended, or undefined when there is none. */
  job: JobView<Result> | undefined;
  /** The job can't be read any more: why. */
  lost: string | undefined;
  /** Done, failed or lost. */
  ended: boolean;
  /** Writes down a job the server just started (the POST's answer); it replaces the page's last one. */
  track: (job: JobView<Result>) => void;
  /** Forgets the page's last job: its result has been read, or the form starts again. */
  forget: () => void;
}

/**
 * The page's last job of one kind (`key`, e.g. "add-accounts") in one place (`api`, e.g.
 * "/servers/1" or "/me"), kept in the tab beyond the page. <JobsProvider> follows it while it
 * runs, so the page doesn't read it itself. `link` is the address that shows its result.
 *
 * While a page with the hook is mounted, an end is the page's to tell; when none is, the
 * provider tells it with a toast whose Details opens `link`. A null key keeps nothing.
 */
export function useTrackedJob<Result>(key: string | null, api: string, link: string): TrackedJob<Result> {
  const me = useMe();
  const all = useSyncExternalStore(trackedJobs.subscribe, trackedJobs.list);
  const entry = key === null ? undefined : all.find((candidate) => candidate.key === key && candidate.api === api && candidate.user === me.id);

  useEffect(() => {
    if (key === null) return;
    const name = watchKey(key, api);
    watching.set(name, (watching.get(name) ?? 0) + 1);
    return () => {
      const left = (watching.get(name) ?? 1) - 1;
      if (left > 0) watching.set(name, left);
      else watching.delete(name);
    };
  }, [key, api]);

  const others = (list: Tracked[]) => list.filter((candidate) => !(candidate.key === key && candidate.api === api && candidate.user === me.id));
  return {
    job: entry?.job as JobView<Result> | undefined,
    lost: entry?.lost,
    ended: entry ? endedJob(entry) : false,
    track: (job) => {
      if (key === null) return;
      trackedJobs.save([...others(tracked), { key, api, id: job.id, link, user: me.id, at: Date.now(), job: job as JobView<unknown> }]);
    },
    forget: () => {
      if (key === null || !entry) return;
      trackedJobs.save(others(tracked));
    },
  };
}

/** What a kept job came to, for a toast on a page other than its own. */
function endToast(entry: Tracked): { tone: "good" | "bad" | "info"; text: string } {
  const { job, lost } = entry;
  const accounts = (count: number) => plural(count, ["account", "accounts"], ["акаунт", "акаунти", "акаунтів"]);
  const adding = job.kind === "players.add" || job.kind === "players.add_public";
  if (lost !== undefined || job.status === "failed") {
    const what = adding
      ? t("Adding the accounts did not finish.", "Додавання акаунтів не завершилося.")
      : job.kind === "alliances.import"
        ? t("The alliance import did not finish.", "Імпорт альянсу не завершився.")
        : job.kind === "alliances.list"
          ? t("The alliances could not be loaded.", "Альянси не вдалося завантажити.")
          : t("The request to the bot did not finish.", "Запит до бота не завершився.");
    return { tone: "bad", text: `${what} ${lost ?? whyJobFailed(job)}` };
  }
  const result = (job.result ?? {}) as { added?: unknown[]; alliance?: { tag: string | null; name: string | null; aid: string }; kingdom?: number };
  const added = result.added?.length ?? 0;
  if (adding) {
    return added > 0
      ? { tone: "good", text: t(`The bot added ${accounts(added)}.`, `Бот додав ${accounts(added)}.`) }
      : { tone: "bad", text: t("The bot added none of the accounts.", "Бот не додав жодного з акаунтів.") };
  }
  if (job.kind === "alliances.import" && result.alliance) {
    const { tag, name, aid } = result.alliance;
    const alliance = `${tag ? `[${tag}] ` : ""}${name ?? t(`Alliance ${aid}`, `Альянс ${aid}`)}`;
    return added > 0
      ? { tone: "good", text: t(`${alliance}: added ${accounts(added)}.`, `${alliance}: додано ${accounts(added)}.`) }
      : { tone: "info", text: t(`${alliance}: nobody new to add.`, `${alliance}: нових акаунтів немає.`) };
  }
  if (job.kind === "alliances.list" && result.kingdom !== undefined) {
    return { tone: "info", text: t(`The alliances of kingdom ${result.kingdom} are loaded.`, `Альянси королівства ${result.kingdom} завантажено.`) };
  }
  return { tone: "good", text: t("The bot has done your request.", "Бот виконав ваш запит.") };
}

/** Reads one kept job until it ends, then writes the end down (and tells it, if its page is closed). */
function FollowJob({ entry }: { entry: Tracked }) {
  const toast = useToast();
  const navigate = useNavigate();
  const { job, lost } = useJob<unknown>(`${entry.api}/jobs/${entry.id}`, entry.job);

  useEffect(() => {
    if (!job || (job === entry.job && lost === entry.lost)) return;
    const next = { ...entry, job, lost };
    if (endedJob(next) && !watching.has(watchKey(entry.key, entry.api))) {
      // Nobody on the page that asked: the end is told here, with the way back to the result.
      if (job.status === "failed" && ROLE_LOST.has(job.error ?? "")) access.doubt();
      const { tone, text } = endToast(next);
      toast[tone](text, { action: { label: t("Details", "Докладніше"), onClick: () => navigate(entry.link) } });
    }
    // Written down after it is told: an ended job is no longer followed, so this goes away.
    trackedJobs.save(tracked.map((candidate) => (candidate.id === entry.id ? next : candidate)));
    // `entry` is this job as last written, which this effect itself updates.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job, lost]);

  return null;
}

/**
 * Follows the kept jobs of the signed-in visitor on every page (see useTrackedJob). Mounted
 * once, inside the signed-in part of the site and under <ToastProvider>.
 */
export function JobsProvider({ children }: { children: ReactNode }) {
  const me = useMe();
  const all = useSyncExternalStore(trackedJobs.subscribe, trackedJobs.list);

  // Another account signed in in this tab: what the last one asked is not theirs to see.
  useEffect(() => {
    if (tracked.some((entry) => entry.user !== me.id)) trackedJobs.save(tracked.filter((entry) => entry.user === me.id));
  }, [me.id]);

  return (
    <>
      {children}
      {all
        .filter((entry) => entry.user === me.id && !endedJob(entry))
        .map((entry) => (
          <FollowJob key={entry.id} entry={entry} />
        ))}
    </>
  );
}

/** Why a job that ended badly did: its own code, a general one, or that it could not be read. */
export function failureText(failure: { code: string; message: string | null }, own: Record<string, string> = {}): string {
  if (failure.code === "lost") return failure.message ?? GENERAL.error;
  return whyJobFailed({ error: failure.code, message: failure.message }, own);
}

/** The bot has the request: waiting to be taken, or in work. */
export function JobWaiting({ running, waited, working, children }: { running: boolean; waited: number; working: string; children?: ReactNode }) {
  return (
    <div className="job" role="status">
      <Spinner size={22} />
      <div>
        <strong>{running ? working : t("Waiting for the bot to take the request…", "Чекаю, поки бот візьме запит…")}</strong>
        {!running && waited >= 8 ? (
          <p>
            {t(
              "This is taking longer than usual: the bot may be restarting. If it doesn't answer within two minutes, the request stops by itself and nothing is changed.",
              "Це триває довше, ніж зазвичай: можливо, бот перезапускається. Якщо він не відповість за дві хвилини, запит зупиниться сам і нічого не зміниться.",
            )}
          </p>
        ) : (
          children && <p>{children}</p>
        )}
      </div>
    </div>
  );
}

/** A request that ended badly, with the reason. */
export function JobFailed({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="job failed" role="alert">
      <svg width="22" height="22" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" aria-hidden="true">
        <circle cx="8" cy="8" r="6.2" />
        <path d="M8 4.6v4M8 11.2v.2" />
      </svg>
      <div>
        <strong>{title}</strong>
        <p>{children}</p>
      </div>
    </div>
  );
}
