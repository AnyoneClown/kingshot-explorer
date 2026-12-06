// Work the bot does for the site (docs/web.md, "Work the bot does for the site" and "Jobs:
// the limits and every error code"): how a page asks for it, follows it, and says in plain
// words why it was refused or failed.
import { type ReactNode, useEffect, useRef, useState } from "react";

import type { JobView } from "./types";
import { ApiError, access, useJob } from "./api";
import { Spinner } from "./components/ui";
import { t } from "./i18n";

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

/**
 * Asks the bot for something and follows it to the end. `api` is the start of the server's
 * addresses ("/servers/<id>"). `onEnd` is called once per job when it is done, failed or
 * can't be read any more: the place to load the data again.
 */
export function useBotJob<Result>(api: string, onEnd?: (job: JobView<Result> | undefined) => void): BotJob<Result> {
  const [started, setStarted] = useState<JobView<Result> | null>(null);
  const [sending, setSending] = useState(false);
  const [refusal, setRefusal] = useState<unknown>(undefined);
  // An answer that is already the end (nothing was left for the bot to do) is not asked about again.
  const settled = started !== null && (started.status === "done" || started.status === "failed");
  const followed = useJob<Result>(started && !settled ? `${api}/jobs/${started.id}` : null, started ?? undefined);
  const job = settled ? (started ?? undefined) : followed.job;
  const lost = settled ? undefined : followed.lost;

  const ended = job?.status === "done" || job?.status === "failed" || Boolean(lost);
  const open = Boolean(started) && !ended;

  const [waited, setWaited] = useState(0);
  useEffect(() => {
    if (!open) return;
    setWaited(0);
    const timer = setInterval(() => setWaited((seconds) => seconds + 1), 1000);
    return () => clearInterval(timer);
  }, [open, started?.id]);

  const told = useRef<string | null>(null);
  const onEndNow = useRef(onEnd);
  onEndNow.current = onEnd;
  useEffect(() => {
    if (!started || !ended || told.current === started.id) return;
    told.current = started.id;
    if (job?.status === "failed" && ROLE_LOST.has(job.error ?? "")) access.doubt();
    onEndNow.current?.(job);
    // Told once per job, when it ends.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ended, started?.id]);

  const start = (ask: () => Promise<JobView<Result>>) => {
    setSending(true);
    setRefusal(undefined);
    setStarted(null);
    ask()
      .then(setStarted)
      .catch((problem: unknown) => setRefusal(problem))
      .finally(() => setSending(false));
  };

  const reset = () => {
    setStarted(null);
    setRefusal(undefined);
  };

  let phase: BotJob<Result>["phase"] = "idle";
  if (sending) phase = "sending";
  else if (started && lost) phase = "failed";
  else if (started && job?.status === "done") phase = "done";
  else if (started && job?.status === "failed") phase = "failed";
  else if (started) phase = job?.status === "running" ? "running" : "waiting";

  const failure =
    phase !== "failed" ? null : lost ? { code: "lost", message: lost } : { code: job?.error ?? "error", message: job?.message ?? null };

  return {
    phase,
    job: started ? job : undefined,
    result: phase === "done" ? (job?.result ?? null) : null,
    failure,
    refusal,
    waited,
    start,
    reset,
  };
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
