// Adding accounts to a server's list by their Governor IDs. The bot looks each ID up in the
// game, so the page hands it a job and follows it: POST …/players, then GET …/jobs/{id} every
// two seconds until it is done or failed (docs/web.md, "Adding accounts"). The job is kept in
// the tab (jobs.tsx, useTrackedJob), so its result waits for the visitor on another page too.
import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router";

import type { AddPlayersResult, JobView, PublicSignup, ServerOverview } from "../types";
import { ApiError, access, send } from "../api";
import { Button, Modal, Spinner, TextArea, useToast } from "../components/ui";
import { date, num, plural } from "../format";
import { t } from "../i18n";
import { tooManyJobs, useTrackedJob, whyJobFailed } from "../jobs";
import { serverLabel, useMe, useScope } from "../me";

/** The bot takes this many IDs of one request (services/player_enrollment_service.py). */
const AT_A_TIME = 50;
/** The API refuses a request with more IDs, or with a longer one. */
const MOST_IDS = 500;
const LONGEST_ID = 32;

const accounts = (count: number): string => plural(count, ["account", "accounts"], ["акаунт", "акаунти", "акаунтів"]);

interface Props {
  /** Start of the API addresses: "/servers/<id>" for a server's list, "/me" for the public sign-up. */
  api: string;
  /** Adding without a server, through the public sign-up (`api` is "/me"): its rules and state. */
  publicSignup?: PublicSignup;
  open: boolean;
  onOpen: () => void;
  onClose: () => void;
  /** The server's limits and how much of them is used; undefined while loading. */
  overview: ServerOverview | undefined;
  /** The list changed (or may have): load it again. */
  onChanged: () => void;
  /** A request is with the bot (true) or not any more (false), also while the dialog is closed. */
  onRunning?: (running: boolean) => void;
}

/** What the visitor typed, as IDs: split on spaces, commas and new lines, each once. */
function parse(text: string): { ids: string[]; skipped: string[] } {
  const ids: string[] = [];
  const skipped: string[] = [];
  // Copied from the game's profile, the number often comes as "ID: 12345678": the word is dropped.
  const plain = text.replace(/\bID\s*[:#№]?\s*(?=\d)/gi, " ");
  for (const part of new Set(plain.split(/[\s,;]+/).filter(Boolean))) {
    if (/^[0-9]+$/.test(part) && part.length <= LONGEST_ID) ids.push(part);
    else skipped.push(part.length > 20 ? `${part.slice(0, 20)}…` : part);
  }
  return { ids, skipped };
}

/** What the general failures mean for this request (the codes are in docs/web-api.md, "Jobs"). */
const OWN_FAILURES: Record<string, string> = {
  bot_unavailable: t(
    "The bot didn't take this request: it is probably restarting. Nothing was added. Try again in a few minutes.",
    "Бот не взяв цей запит: імовірно, він перезапускається. Нічого не додано. Спробуйте ще раз за кілька хвилин.",
  ),
  timeout: t(
    "The bot didn't finish in time. Some of the accounts may have been added: the list on the page is loaded again, so look at it, then add the missing ones once more.",
    "Бот не встиг завершити. Частину акаунтів, можливо, додано: список на сторінці завантажено наново, тож перегляньте його і додайте відсутні ще раз.",
  ),
  not_member: t("Discord says you are not in this server any more, so nothing was added.", "За даними Discord вас уже немає на цьому сервері, тож нічого не додано."),
  not_found: t("The bot is not in this server any more, so nothing was added.", "Бота вже немає на цьому сервері, тож нічого не додано."),
  signup_closed: t(
    "The bot owners have closed the sign-up without a server for now, so nothing was added. Try again later.",
    "Власники бота поки що закрили реєстрацію без сервера, тож нічого не додано. Спробуйте пізніше.",
  ),
  account_too_new: t(
    "Your Discord account is too new to add accounts without a server, so nothing was added.",
    "Ваш Discord-акаунт ще надто новий, щоб додавати акаунти без сервера, тож нічого не додано.",
  ),
};

/** What a public sign-up job's refusal means for someone in a server: theirs takes the account. */
const inServerFailures = (inServer: boolean): Record<string, string> =>
  inServer
    ? {
        ...OWN_FAILURES,
        signup_closed: `${OWN_FAILURES.signup_closed} ${FROM_YOUR_SERVER}`,
        account_too_new: `${OWN_FAILURES.account_too_new} ${FROM_YOUR_SERVER}`,
      }
    : OWN_FAILURES;

/** For a member of a server: their server takes the account the sign-up refuses. */
const FROM_YOUR_SERVER = t(
  "Your server takes the same Governor ID: add it from your server's players instead.",
  "Ваш сервер прийме цей самий ID правителя: додайте його зі сторінки гравців свого сервера.",
);

/**
 * Why the visitor can't add an account without a server now, in words; undefined when they can.
 * `inServer`: they are in a server with the bot, which takes their accounts anyway. The server
 * decides; this only says it before the form is sent.
 */
function publicBlock(signup: PublicSignup, owner: boolean, inServer: boolean): string | undefined {
  if (owner) return undefined;
  if (!signup.open) {
    return inServer
      ? `${t(
          "The bot owners have closed the sign-up without a server for now. Accounts already added keep getting codes.",
          "Власники бота поки що закрили реєстрацію без сервера. Уже додані акаунти й далі отримують коди.",
        )} ${FROM_YOUR_SERVER}`
      : t(
          "The bot owners have closed the sign-up without a server for now. Accounts already added keep getting codes. To add one now, join a Discord server that has the bot and add it there.",
          "Власники бота поки що закрили реєстрацію без сервера. Уже додані акаунти й далі отримують коди. Щоб додати акаунт зараз, приєднайтеся до Discord-сервера з ботом і додайте його там.",
        );
  }
  if (new Date(signup.accountAllowedFrom).getTime() > Date.now()) {
    const tooNew = t(
      `To keep out throwaway accounts, a Discord account must be at least ${signup.minAccountDays} days old to sign up without a server. Yours can from ${date(signup.accountAllowedFrom)}.`,
      `Щоб відсіяти одноразові акаунти, Discord-акаунт для реєстрації без сервера має існувати щонайменше ${signup.minAccountDays} днів. Ваш зможе з ${date(signup.accountAllowedFrom)}.`,
    );
    return inServer ? `${tooNew} ${FROM_YOUR_SERVER}` : tooNew;
  }
  if (signup.owned >= signup.maxAccounts) {
    return t(
      `You have added ${accounts(signup.owned)}, and one person may add ${num(signup.maxAccounts)}, counted with those added in servers. Remove one you no longer need to add another.`,
      `Ви додали ${accounts(signup.owned)}, а одна людина може додати ${num(signup.maxAccounts)}, разом із доданими на серверах. Щоб додати інший, вилучіть непотрібний.`,
    );
  }
  return undefined;
}

/**
 * On "My accounts": the public sign-up's rules, or why it is not open to this visitor. For a
 * member of a server, adding without a server is the second choice: the line says what it costs.
 */
export function PublicSignupNote() {
  const me = useMe();
  const signup = me.publicSignup;
  if (me.isOwner) return null;
  const inServer = me.servers.length > 0;
  const blocked = publicBlock(signup, false, inServer);
  return (
    <>
      {!signup.redeem && (
        <p className="form-notice warn">
          {t(
            "The bot owners have paused the codes for accounts added without a server. They stay on the list and get codes again once it is back on.",
            "Власники бота призупинили коди для акаунтів, доданих без сервера. Вони лишаються у списку й знову отримуватимуть коди, щойно це ввімкнуть.",
          )}
        </p>
      )}
      {blocked && (signup.open || signup.owned > 0) ? (
        // Someone in a server whose sign-up is closed adds in their server: nothing to explain.
        !(inServer && !signup.open) && <p className="form-notice">{blocked}</p>
      ) : (
        signup.open && (
          <p className="form-notice">
            {inServer
              ? t(
                  `Adding without a server: its codes come after every server's accounts, the Town Center must be level ${num(signup.minCastleLevel)} or higher, and your Discord account at least ${num(signup.minAccountDays)} days old. You have added ${num(signup.owned)} of ${num(signup.maxAccounts)}.`,
                  `Додавання без сервера: коди для таких акаунтів ідуть після акаунтів усіх серверів, Ратуша має бути рівня ${num(signup.minCastleLevel)} і вище, а вашому Discord-акаунту — щонайменше ${num(signup.minAccountDays)} днів. Ви додали ${num(signup.owned)} з ${num(signup.maxAccounts)}.`,
                )
              : t(
                  `You have added ${num(signup.owned)} of ${num(signup.maxAccounts)}. The bot takes accounts with a Town Center of level ${num(signup.minCastleLevel)} or higher.`,
                  `Ви додали ${num(signup.owned)} з ${num(signup.maxAccounts)}. Бот приймає акаунти з Ратушею рівня ${num(signup.minCastleLevel)} і вище.`,
                )}
          </p>
        )
      )}
    </>
  );
}


/** One line for a toast when the dialog is closed. */
function summary(result: AddPlayersResult): string {
  const rest =
    result.alreadyHere.length +
    result.alreadyElsewhere.length +
    result.overLimit.length +
    result.overServerLimit.length +
    result.notFound.length +
    (result.castleTooLow?.length ?? 0) +
    result.unchecked.length +
    result.invalid.length +
    result.ignored.length;
  if (result.selfRegistrationOff) return t("Nothing was added: members can't add accounts on this bot.", "Нічого не додано: на цьому боті учасники не можуть додавати акаунти.");
  if (result.added.length === 0) return t(`Nothing was added: ${accounts(rest)} could not be.`, `Нічого не додано: не вдалося додати ${accounts(rest)}.`);
  const added = t(`Added ${accounts(result.added.length)}.`, `Додано: ${accounts(result.added.length)}.`);
  return rest > 0 ? `${added} ${t(`${num(rest)} were not added.`, `Не додано: ${num(rest)}.`)}` : added;
}

export function AddAccounts({ api, publicSignup, open, onOpen, onClose, overview, onChanged, onRunning }: Props) {
  const scope = useScope();
  const me = useMe();
  const toast = useToast();
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  const [refusal, setRefusal] = useState<string>();
  const mine = api === "/me";
  // The job outlives the page: on another page its end comes as a toast, and here again it shows where it is.
  const kept = useTrackedJob<AddPlayersResult>("add-accounts", api, mine ? "/me/players?add=1" : `${scope.base}/players?add=1`);
  const job = kept.job;
  const lost = kept.lost;
  const started = job ?? null;
  const { ids, skipped } = useMemo(() => parse(text), [text]);
  const inServer = me.servers.length > 0 && !me.isOwner;
  const whyFailed = (ended: JobView<AddPlayersResult>): string => whyJobFailed(ended, publicSignup ? inServerFailures(inServer) : OWN_FAILURES);

  const finished = kept.ended;
  const running = Boolean(started) && !finished;
  useEffect(() => onRunning?.(running), [running, onRunning]);

  // How long the bot has had the job: a long wait before it starts usually means a restart.
  const [waited, setWaited] = useState(0);
  useEffect(() => {
    if (!running) return;
    setWaited(0);
    const timer = setInterval(() => setWaited((seconds) => seconds + 1), 1000);
    return () => clearInterval(timer);
  }, [running, started?.id]);

  // The job ended: the list is loaded again, and a closed dialog reports with a toast. One
  // that ended while the page was closed was told then (by the toast of another page).
  const reported = useRef<string | null>(kept.ended ? (kept.job?.id ?? null) : null);
  const openNow = useRef(open);
  openNow.current = open;
  useEffect(() => {
    if (!started || !finished || reported.current === started.id) return;
    reported.current = started.id;
    onChanged();
    if (job?.status === "failed" && (job.error === "not_member" || job.error === "not_found")) access.doubt();
    if (openNow.current) return;
    const details = { action: { label: t("Details", "Докладніше"), onClick: onOpen } };
    if (job?.status === "done" && job.result) {
      if (job.result.added.length > 0) toast.good(summary(job.result), details);
      else toast.bad(summary(job.result), details);
    } else {
      toast.bad(lost ?? (job ? whyFailed(job) : ""), details);
    }
    // Reported once per job, when it ends.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [finished, started?.id]);

  const submit = () => {
    setSending(true);
    setRefusal(undefined);
    send<JobView<AddPlayersResult>>("POST", `${api}/players`, { playerIds: ids })
      .then(kept.track)
      .catch((problem: unknown) => {
        const tooMany = tooManyJobs(problem);
        if (tooMany) {
          setRefusal(tooMany);
        } else if (publicSignup && problem instanceof ApiError && problem.status === 403) {
          // Closed meanwhile, or the Discord account is too new: the server says which.
          setRefusal(publicBlock({ ...publicSignup, open: problem.code !== "signup_closed" }, false, inServer) ?? problem.message);
        } else if (problem instanceof ApiError && (problem.status === 404 || problem.status === 403)) {
          setRefusal(t("You can't add accounts to this server any more.", "Ви більше не можете додавати акаунти на цей сервер."));
        } else {
          setRefusal(problem instanceof Error ? problem.message : String(problem));
        }
      })
      .finally(() => setSending(false));
  };

  /** Back to the form, with these IDs typed in (the ones worth sending again). */
  const again = (next: string[] = []) => {
    kept.forget();
    setRefusal(undefined);
    setText(next.join("\n"));
  };

  const close = () => {
    // A finished result has been read: the next opening starts clean.
    if (finished) again();
    onClose();
  };

  const member = scope.role === "member";
  const limits = overview?.limits;
  const ownRoom = member && limits && overview ? Math.max(0, limits.maxOwned - overview.totals.myOwned) : null;
  const serverRoom = scope.role !== "owner" && limits && overview && limits.serverLimit !== null ? Math.max(0, limits.serverLimit - overview.totals.limitUsed) : null;
  const blocked = publicSignup ? publicBlock(publicSignup, me.isOwner, inServer) : undefined;
  const cannot = publicSignup ? Boolean(blocked) : member && limits?.maxOwned === 0;
  // A server's list with no room left: the bot would only answer "over the limit", so the form
  // is not offered. (The public sign-up looks IDs up until the room is filled: not this.)
  const full = !publicSignup && !cannot && (ownRoom === 0 || serverRoom === 0);
  const room = full || publicSignup ? null : Math.min(ownRoom ?? Infinity, serverRoom ?? Infinity);

  let body: ReactNode;
  let footer: ReactNode;

  if (!started) {
    body = (
      <div className="form">
        {cannot ? (
          <p className="form-notice warn">
            {blocked ??
              t(
                "On this bot members can't add accounts themselves. Ask a manager of your server to add yours.",
                "На цьому боті учасники не можуть самі додавати акаунти. Попросіть менеджера свого сервера додати ваш.",
              )}
          </p>
        ) : (
          <>
            {!full && (
              <TextArea
                label={t("Governor IDs", "ID правителів")}
                hint={t(
                  "The Governor ID (also called player ID) from the game: tap your avatar, the number is under your name. Several at once: separate them with spaces, commas or new lines.",
                  "ID правителя (його ще називають ID гравця) з гри: натисніть на свій аватар, число під іменем. Кілька одразу: розділіть пробілами, комами або новими рядками.",
                )}
                // Too many blocks sending; words among the IDs only fall out, so they are a warning.
                error={ids.length > MOST_IDS ? t(`One request takes up to ${MOST_IDS} IDs; this is ${num(ids.length)}.`, `Один запит приймає до ${MOST_IDS} ID; тут ${num(ids.length)}.`) : undefined}
                warning={
                  ids.length <= MOST_IDS && skipped.length > 0
                    ? t(
                        `Not Governor IDs, they will be left out: ${skipped.slice(0, 6).join(", ")}${skipped.length > 6 ? "…" : ""}`,
                        `Це не ID правителя, їх буде пропущено: ${skipped.slice(0, 6).join(", ")}${skipped.length > 6 ? "…" : ""}`,
                      )
                    : undefined
                }
                rows={4}
                inputMode="text"
                autoComplete="off"
                spellCheck={false}
                placeholder="12345678"
                value={text}
                onChange={(event) => setText(event.target.value)}
                data-autofocus=""
              />
            )}
            {!full && ids.length > AT_A_TIME && ids.length <= MOST_IDS && (
              <p className="form-notice">
                {t(
                  `The bot takes ${AT_A_TIME} IDs at a time: the first ${AT_A_TIME} are added now, and the dialog will offer the rest after.`,
                  `Бот бере по ${AT_A_TIME} ID за раз: перші ${AT_A_TIME} буде додано зараз, решту діалог запропонує після цього.`,
                )}
              </p>
            )}
            {publicSignup && !me.isOwner && (
              <p className="form-notice">
                {t(
                  `You can add ${num(Math.max(0, publicSignup.maxAccounts - publicSignup.owned))} more. The bot takes accounts with a Town Center of level ${num(publicSignup.minCastleLevel)} or higher; it checks each one in the game.`,
                  `Ви можете додати ще ${num(Math.max(0, publicSignup.maxAccounts - publicSignup.owned))}. Бот приймає акаунти з Ратушею рівня ${num(publicSignup.minCastleLevel)} і вище; кожен він перевіряє в грі.`,
                )}
                {inServer &&
                  ` ${t(
                    "Accounts without a server get codes after every server's accounts, and your server's managers won't see them.",
                    "Акаунти без сервера отримують коди після акаунтів усіх серверів, і менеджери вашого сервера їх не бачать.",
                  )}`}
              </p>
            )}
            {room !== null && room !== Infinity && ids.length > room && (
              <p className="form-notice warn">
                {t(
                  `You have room for ${num(room)} more: the bot adds the first ${num(room)} new ones and lists the rest as over the limit. IDs already on this list need no room.`,
                  `Місця ще на ${num(room)}: бот додасть перші ${num(room)} нові, а решту покаже як понад ліміт. ID, які вже є в цьому списку, місця не потребують.`,
                )}
              </p>
            )}
            {ownRoom !== null && limits && overview && (
              <p className={ownRoom === 0 ? "form-notice warn" : "form-notice"}>
                {ownRoom === 0
                  ? t(
                      `You have added ${accounts(overview.totals.myOwned)}, and a member may add ${num(limits.maxOwned)}, counted over all servers. Remove one you no longer need, or ask a manager to add this one.`,
                      `Ви додали ${accounts(overview.totals.myOwned)}, а учасник може додати ${num(limits.maxOwned)}, разом на всіх серверах. Вилучіть непотрібний або попросіть менеджера додати цей.`,
                    )
                  : t(
                      `You can add ${num(ownRoom)} more: a member may add ${accounts(limits.maxOwned)}, counted over all servers, and you have ${num(overview.totals.myOwned)}.`,
                      `Ви можете додати ще ${num(ownRoom)}: учасник може додати ${accounts(limits.maxOwned)}, разом на всіх серверах, а у вас ${num(overview.totals.myOwned)}.`,
                    )}
              </p>
            )}
            {serverRoom !== null && limits && (ownRoom === null || serverRoom < ownRoom || serverRoom === 0) && (
              <p className={serverRoom === 0 ? "form-notice warn" : "form-notice"}>
                {serverRoom === 0
                  ? member
                    ? t(
                        `This server's list is full: ${accounts(limits.serverLimit ?? 0)}. A manager of the server can remove accounts nobody plays any more to make room.`,
                        `Список цього сервера заповнено: ${accounts(limits.serverLimit ?? 0)}. Менеджер сервера може звільнити місце, вилучивши акаунти, якими вже не грають.`,
                      )
                    : t(
                        `This server's list is full: ${accounts(limits.serverLimit ?? 0)}. Remove accounts nobody plays any more to make room.`,
                        `Список цього сервера заповнено: ${accounts(limits.serverLimit ?? 0)}. Щоб звільнити місце, вилучіть акаунти, якими вже не грають.`,
                      )
                  : t(`This server's list has room for ${num(serverRoom)} more.`, `У списку цього сервера є місце ще на ${num(serverRoom)}.`)}
                {serverRoom === 0 && !member && (
                  <>
                    {" "}
                    <CleanupLink />
                  </>
                )}
              </p>
            )}
          </>
        )}
      </div>
    );
    footer = (
      <>
        {refusal && (
          <span className="modal-error" role="alert">
            {refusal}
          </span>
        )}
        <Button disabled={sending} onClick={close}>
          {t("Cancel", "Скасувати")}
        </Button>
        {!cannot && !full && (
          <Button variant="primary" busy={sending} disabled={ids.length === 0 || ids.length > MOST_IDS} onClick={submit}>
            {ids.length > 1 ? t(`Add ${accounts(Math.min(ids.length, AT_A_TIME))}`, `Додати: ${accounts(Math.min(ids.length, AT_A_TIME))}`) : t("Add account", "Додати акаунт")}
          </Button>
        )}
      </>
    );
  } else if (!finished) {
    // After a reload the typed IDs are gone: the job is still followed, without its count.
    const sent = Math.min(ids.length, AT_A_TIME);
    body = (
      <div className="job" role="status">
        <Spinner size={22} />
        <div>
          <strong>
            {job?.status !== "running"
              ? t("Waiting for the bot to take the request…", "Чекаю, поки бот візьме запит…")
              : sent > 0
                ? t(`The bot is looking up ${accounts(sent)} in the game…`, `Бот шукає у грі: ${accounts(sent)}…`)
                : t("The bot is looking up the accounts in the game…", "Бот шукає акаунти у грі…")}
          </strong>
          <p>
            {job?.status !== "running" && waited >= 8
              ? t(
                  "This is taking longer than usual: the bot may be restarting. If it doesn't answer within two minutes, the request stops by itself and nothing is added.",
                  "Це триває довше, ніж зазвичай: можливо, бот перезапускається. Якщо він не відповість за дві хвилини, запит зупиниться сам і нічого не буде додано.",
                )
              : t(
                  "Usually a few seconds, about one per ID. You can close this window and keep using the site: the result will show up here.",
                  "Зазвичай кілька секунд, приблизно одна на ID. Це вікно можна закрити й далі користуватися сайтом: результат з'явиться тут.",
                )}
          </p>
        </div>
      </div>
    );
    footer = <Button onClick={onClose}>{t("Close and keep going", "Закрити і продовжити")}</Button>;
  } else if (job?.status === "done" && job.result) {
    const result = job.result;
    const retry = [...result.unchecked, ...result.ignored];
    body = <Result result={result} isPublic={Boolean(publicSignup)} />;
    footer = (
      <>
        {retry.length > 0 ? (
          <Button onClick={() => again(retry)}>{t(`Try the other ${num(retry.length)}`, `Спробувати решту: ${num(retry.length)}`)}</Button>
        ) : (
          <Button onClick={() => again()}>{t("Add more", "Додати ще")}</Button>
        )}
        <Button variant="primary" onClick={close} data-autofocus="">
          {t("Done", "Готово")}
        </Button>
      </>
    );
  } else {
    body = (
      <div className="job failed" role="alert">
        <svg width="22" height="22" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" aria-hidden="true">
          <circle cx="8" cy="8" r="6.2" />
          <path d="M8 4.6v4M8 11.2v.2" />
        </svg>
        <div>
          <strong>
            {job?.error === "timeout" || lost
              ? t("The bot's answer didn't arrive", "Відповідь бота не надійшла")
              : t("The accounts were not added", "Акаунти не додано")}
          </strong>
          <p>{lost ?? (job ? whyFailed(job) : "")}</p>
        </div>
      </div>
    );
    footer = (
      <>
        <Button onClick={close}>{t("Close", "Закрити")}</Button>
        <Button variant="primary" onClick={() => again(ids)} data-autofocus="">
          {t("Try again", "Спробувати ще раз")}
        </Button>
      </>
    );
  }

  return (
    <Modal
      open={open}
      wide
      title={
        publicSignup && inServer
          ? t("Add accounts without a server", "Додати акаунти без сервера")
          : publicSignup
            ? t("Add your KingShot accounts", "Додати свої акаунти KingShot")
            : scope.server
              ? t(`Add accounts to ${serverLabel(scope.server)}`, `Додати акаунти на ${serverLabel(scope.server)}`)
              : t("Add accounts to this server's list", "Додати акаунти до списку цього сервера")
      }
      onClose={() => !sending && close()}
      footer={footer}
    >
      {body}
    </Modal>
  );
}

/** What became of each ID: every one the visitor sent is in exactly one group. */
function Result({ result, isPublic }: { result: AddPlayersResult; isPublic: boolean }) {
  const scope = useScope();
  if (result.selfRegistrationOff) {
    return (
      <p className="form-notice warn">
        {t(
          "Nothing was added: on this bot members can't add accounts themselves. Ask a manager of your server.",
          "Нічого не додано: на цьому боті учасники не можуть самі додавати акаунти. Зверніться до менеджера свого сервера.",
        )}
      </p>
    );
  }
  return (
    <div className="outcome">
      {result.added.length > 0 && (
        <section className="outcome-group good">
          <h3>{t(`Added: ${num(result.added.length)}`, `Додано: ${num(result.added.length)}`)}</h3>
          <ul>
            {result.added.map((player) => (
              <li key={player.playerId}>
                <span className="primary">{player.name ?? t("No name", "Без імені")}</span>
                <span className="sub">
                  ID {player.playerId}
                  {player.kingdom ? t(`, kingdom ${player.kingdom}`, `, королівство ${player.kingdom}`) : ""}
                </span>
              </li>
            ))}
          </ul>
          <p>
            {result.catchingUp
              ? t("The bot is redeeming the codes that are valid now for them.", "Бот уже активує для них коди, чинні зараз.")
              : t("The bot will redeem every new code for them.", "Бот активуватиме для них кожен новий код.")}
            {result.ownedAfter !== null && result.maxOwned !== null
              ? ` ${t(`You have now added ${num(result.ownedAfter)} of ${num(result.maxOwned)}.`, `Тепер ви додали ${num(result.ownedAfter)} з ${num(result.maxOwned)}.`)}`
              : ""}
          </p>
        </section>
      )}
      <Group
        ids={result.alreadyHere}
        title={isPublic ? t("Already among your accounts", "Уже серед ваших акаунтів") : t("Already on this server's list", "Уже у списку цього сервера")}
        note={t("Nothing to do: the bot redeems codes for them if they are switched on.", "Нічого робити не треба: бот активує для них коди, якщо їх увімкнено.")}
      />
      <Group
        tone="warn"
        ids={result.alreadyElsewhere}
        title={t("Already on another list", "Уже в іншому списку")}
        note={isPublic ? t(
          "Someone else already added this account to the bot's list, so codes are redeemed for it all the same. Nothing more is shown about it.",
          "Хтось інший уже додав цей акаунт до списку бота, тож коди для нього активуються й так. Більше про нього нічого не показано.",
        ) : t(
          "An account can be on one list only, and this one was added from another Discord server or before lists belonged to servers. Codes are redeemed for it all the same. If it should be on this server's list, whoever added it can remove it there and add it here, or a bot owner can move it.",
          "Акаунт може бути лише в одному списку, а цей додано з іншого Discord-сервера або до того, як списки стали належати серверам. Коди для нього активуються так само. Якщо він має бути у списку цього сервера, той, хто його додав, може вилучити його там і додати тут, або власник бота може його перенести.",
        )}
      />
      <Group
        tone="warn"
        ids={result.overLimit}
        title={t("Over your limit", "Понад ваш ліміт")}
        note={
          result.maxOwned !== null && isPublic
            ? t(
                `One person may add ${accounts(result.maxOwned)}, counted with those added in servers. Remove one you no longer need to add another.`,
                `Одна людина може додати ${accounts(result.maxOwned)}, разом із доданими на серверах. Щоб додати інший, вилучіть непотрібний.`,
              )
            : result.maxOwned !== null
            ? t(
                `A member may add ${accounts(result.maxOwned)}, counted over all servers. Remove one you no longer need, or ask a manager of this server to add these.`,
                `Учасник може додати ${accounts(result.maxOwned)}, разом на всіх серверах. Вилучіть непотрібний або попросіть менеджера цього сервера додати ці.`,
              )
            : undefined
        }
      />
      <Group
        tone="warn"
        ids={result.overServerLimit}
        title={t("No room on this server's list", "У списку цього сервера немає місця")}
        note={
          result.serverLimit !== null
            ? t(
                `The limit of the list is ${accounts(result.serverLimit)}. ${scope.role === "member" ? "A manager can remove" : "Remove"} accounts nobody plays any more to make room.`,
                `Ліміт списку: ${accounts(result.serverLimit)}. Щоб звільнити місце, ${scope.role === "member" ? "менеджер може вилучити" : "вилучіть"} акаунти, якими вже не грають.`,
              )
            : undefined
        }
        action={scope.role !== "member" && <CleanupLink />}
      />
      <Group
        tone="warn"
        ids={result.castleTooLow ?? []}
        title={t("Town Center too low", "Замала Ратуша")}
        note={t(
          `The bot takes accounts with a Town Center of level ${num(result.minCastleLevel ?? 0)} or higher. Add this one once it gets there.`,
          `Бот приймає акаунти з Ратушею рівня ${num(result.minCastleLevel ?? 0)} і вище. Додайте цей, щойно він його досягне.`,
        )}
      />
      <Group
        tone="bad"
        ids={result.notFound}
        title={t("Not found in the game", "Не знайдено у грі")}
        note={t("The game has no player with such a Governor ID. Check the number in the game's profile.", "У грі немає гравця з таким ID правителя. Перевірте число у профілі гри.")}
      />
      <Group
        tone="bad"
        ids={result.unchecked}
        title={t("Not checked", "Не перевірено")}
        note={t("The game stopped answering the bot before it got to these. Nothing is wrong with the IDs: try them again in a few minutes.", "Гра перестала відповідати боту раніше, ніж він дійшов до цих. З ID усе гаразд: спробуйте їх ще раз за кілька хвилин.")}
      />
      <Group tone="bad" ids={result.invalid} title={t("Not Governor IDs", "Це не ID правителя")} note={t("A Governor ID is a number.", "ID правителя — це число.")} />
      <Group
        ids={result.ignored}
        title={t("Not sent yet", "Ще не надіслано")}
        note={t(`The bot takes ${AT_A_TIME} IDs at a time. Send these next.`, `Бот бере по ${AT_A_TIME} ID за раз. Надішліть ці наступними.`)}
      />
    </div>
  );
}

/**
 * Where a manager finds the accounts to remove when the list is full. Gift codes redeem for an
 * account nobody plays all the same, so failures don't find them; a Town Center that stays low does.
 */
export function CleanupLink() {
  const scope = useScope();
  return <Link to={`${scope.base}/players?sort=castle`}>{t("Show the lowest Town Centers first", "Показати найнижчі Ратуші першими")}</Link>;
}

/** One group of a result: its IDs, what it means, and where to act on it (`action`, a link). */
export function Group({ ids, title, note, tone, action }: { ids: string[]; title: string; note?: string; tone?: "warn" | "bad"; action?: ReactNode }) {
  if (ids.length === 0) return null;
  return (
    <section className={tone ? `outcome-group ${tone}` : "outcome-group"}>
      <h3>
        {title}: {num(ids.length)}
      </h3>
      <p className="outcome-ids">{ids.join(", ")}</p>
      {note && <p>{note}</p>}
      {action && <p>{action}</p>}
    </section>
  );
}
