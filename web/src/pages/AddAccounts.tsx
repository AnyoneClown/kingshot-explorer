// Adding accounts to a server's list by their Governor IDs. The bot looks each ID up in the
// game, so the page hands it a job and follows it: POST …/players, then GET …/jobs/{id} every
// two seconds until it is done or failed (docs/web.md, "Adding accounts"). The job is kept in
// the tab (jobs.tsx, useTrackedJob), so its result waits for the visitor on another page too.
import { Fragment, type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router";

import type { AddPlayersResult, JobView, PublicSignup, ServerOverview } from "../types";
import { ApiError, access, send } from "../api";
import { PlayerName, Tag } from "../components/bits";
import { AS_TYPED, Button, Modal, TextArea, useToast } from "../components/ui";
import { date, num, ownLimitText, plural } from "../format";
import { t } from "../i18n";
import { JobFailed, JobWaiting, MAY_CLOSE, failureText, tooManyJobs, useTrackedJob } from "../jobs";
import { serverLabel, useMe, useScope } from "../me";

/** The bot takes this many IDs of one request (services/player_enrollment_service.py). */
const AT_A_TIME = 50;
/** The API refuses a request with more IDs, or with a longer one. */
const MOST_IDS = 500;
const LONGEST_ID = 32;
/** With this many places left or fewer, a server's list says how many. */
const FEW_PLACES = 50;

const accounts = (count: number): string => plural(count, ["account", "accounts"], ["акаунт", "акаунти", "акаунтів"]);
/** After "of": "3 з 5 акаунтів", "3 з 21 акаунта". */
const ofAccounts = (count: number): string => plural(count, ["account", "accounts"], ["акаунта", "акаунтів", "акаунтів"]);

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

/** What some failures mean for this request (the codes are in docs/web-api.md, "Jobs"). */
const OWN_FAILURES: Record<string, string> = {
  timeout: t("Some accounts may have been added. Check the list and add the missing ones.", "Частину акаунтів могло бути додано. Перевірте список і додайте тих, кого бракує."),
  signup_closed: t("Sign-up without a server is closed for now. Nothing was added.", "Реєстрацію без сервера поки закрито. Нічого не додано."),
  account_too_new: t("Your Discord account is too new to add accounts without a server. Nothing was added.", "Ваш Discord-акаунт ще надто новий, щоб додавати акаунти без сервера. Нічого не додано."),
};

/** For a member of a server: their server takes the account the sign-up refuses. */
const FROM_YOUR_SERVER = t("You can add this account in your server's players.", "Цей акаунт можна додати на сторінці гравців вашого сервера.");

/** What a public sign-up job's refusal means for someone in a server. */
const inServerFailures = (inServer: boolean): Record<string, string> =>
  inServer
    ? {
        ...OWN_FAILURES,
        signup_closed: `${OWN_FAILURES.signup_closed} ${FROM_YOUR_SERVER}`,
        account_too_new: `${OWN_FAILURES.account_too_new} ${FROM_YOUR_SERVER}`,
      }
    : OWN_FAILURES;

/** Where the bot lets only managers add accounts. */
const MANAGERS_ADD = t("The server's managers add accounts here. Ask one to add yours.", "Акаунти тут додають менеджери сервера. Попросіть додати ваш.");

/**
 * Why the visitor can't add an account without a server now, in words; undefined when they can.
 * `inServer`: they are in a server with the bot, which takes their accounts anyway. The server
 * decides; this only says it before the form is sent.
 */
function publicBlock(signup: PublicSignup, owner: boolean, inServer: boolean): string | undefined {
  if (owner) return undefined;
  if (!signup.open) {
    const closed = t("Sign-up without a server is closed for now.", "Реєстрацію без сервера поки закрито.");
    return inServer
      ? `${closed} ${FROM_YOUR_SERVER}`
      : `${closed} ${t(
          "Accounts already added keep getting codes. To add one, join a Discord server that has the bot.",
          "Уже додані акаунти отримують коди далі. Щоб додати новий, приєднайтеся до Discord-сервера з ботом.",
        )}`;
  }
  if (new Date(signup.accountAllowedFrom).getTime() > Date.now()) {
    const days = plural(signup.minAccountDays, ["day", "days"], ["день", "дні", "днів"]);
    const tooNew = t(
      `Adding without a server needs a Discord account at least ${days} old. Yours will do from ${date(signup.accountAllowedFrom)}.`,
      `Додавати без сервера можна з Discord-акаунта, якому щонайменше ${days}. Ваш підійде з ${date(signup.accountAllowedFrom)}.`,
    );
    return inServer ? `${tooNew} ${FROM_YOUR_SERVER}` : tooNew;
  }
  if (signup.owned >= signup.maxAccounts) return ownLimitText(signup.owned, signup.maxAccounts);
  return undefined;
}

/**
 * On "My accounts": the public sign-up's rules, or why it is not open to this visitor. For a
 * member of a server, adding without a server is the second choice: the line says what it costs.
 */
export function PublicSignupNote() {
  const me = useMe();
  const scope = useScope();
  const signup = me.publicSignup;
  if (me.isOwner) return null;
  const inServer = me.servers.length > 0;
  // The server whose button stands beside this line.
  const manages = scope.role !== "member";
  const { maxOwned } = me.limits;
  // With the sign-up closed someone in a server adds there, and only that server's limit counts.
  const full =
    inServer && !signup.open && signup.owned >= maxOwned ? (maxOwned === 0 ? MANAGERS_ADD : ownLimitText(signup.owned, maxOwned)) : undefined;
  const blocked = full ?? publicBlock(signup, false, inServer);
  // A manager adds in their server without a limit of their own: the button beside this line
  // works, so nothing holds them up. The same for a member with room left there.
  const silent = inServer && (manages ? Boolean(blocked) : !signup.open && !full);
  return (
    <>
      {!signup.redeem && (
        <p className="limits full">
          {t("The bot owners have paused codes for accounts without a server.", "Власники бота призупинили коди для акаунтів без сервера.")}
        </p>
      )}
      {!silent && (
        <p className={blocked ? "limits full" : "limits"}>
          {blocked ??
            (inServer
              ? t(
                  `Accounts without a server need Town Center ${num(signup.minCastleLevel)} or higher and get codes after the servers' accounts. You have ${num(signup.owned)} of ${ofAccounts(signup.maxAccounts)}.`,
                  `Акаунту без сервера потрібна Ратуша від ${num(signup.minCastleLevel)} рівня, а коди він отримує після серверних. У вас ${num(signup.owned)} з ${ofAccounts(signup.maxAccounts)}.`,
                )
              : t(
                  `You have ${num(signup.owned)} of ${ofAccounts(signup.maxAccounts)}. The Town Center has to be level ${num(signup.minCastleLevel)} or higher.`,
                  `У вас ${num(signup.owned)} з ${ofAccounts(signup.maxAccounts)}. Потрібна Ратуша від ${num(signup.minCastleLevel)} рівня.`,
                ))}
        </p>
      )}
    </>
  );
}

/** What it came to in one line: the dialog's title when the result is in, and the toast when it is closed. */
function summary(result: AddPlayersResult): string {
  const added = result.added.length;
  if (added === 0) return t("Nothing was added", "Нічого не додано");
  const rest = [
    result.alreadyHere,
    result.alreadyElsewhere,
    result.overLimit,
    result.overServerLimit,
    result.notFound,
    result.castleTooLow ?? [],
    result.unchecked,
    result.invalid,
    result.ignored,
  ].reduce((sum, ids) => sum + ids.length, 0);
  if (rest > 0) return t(`${num(added)} of ${accounts(added + rest)} added`, `Додано ${num(added)} з ${ofAccounts(added + rest)}`);
  return added === 1 ? t("Account added", "Акаунт додано") : t(`${accounts(added)} added`, `Додано ${accounts(added)}`);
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
  const whyFailed = (): string =>
    failureText(lost ? { code: "lost", message: lost } : { code: job?.error ?? "error", message: job?.message ?? null }, publicSignup ? inServerFailures(inServer) : OWN_FAILURES);

  const finished = kept.ended;
  const running = Boolean(started) && !finished;
  useEffect(() => onRunning?.(running), [running, onRunning]);

  // How long the bot has had the job (JobWaiting says when that is too long).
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
      if (job.result.added.length > 0) toast.good(`${summary(job.result)}.`, details);
      else toast.bad(`${summary(job.result)}.`, details);
    } else {
      toast.bad(whyFailed(), details);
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
  const room = publicSignup ? Infinity : Math.min(ownRoom ?? Infinity, serverRoom ?? Infinity);

  // Why nothing can be added now: the form is not offered then. (The bot would only answer
  // "over the limit". The public sign-up's room is counted by the server, in publicBlock.)
  let blocked: ReactNode;
  if (publicSignup) {
    blocked = publicBlock(publicSignup, me.isOwner, inServer);
  } else if (member && limits?.maxOwned === 0) {
    blocked = MANAGERS_ADD;
  } else if (serverRoom === 0) {
    const full = t(`This server's list is full: ${accounts(limits?.serverLimit ?? 0)}.`, `Список цього сервера повний: ${accounts(limits?.serverLimit ?? 0)}.`);
    blocked = member ? (
      `${full} ${t("Ask a manager to make room.", "Попросіть менеджера звільнити місце.")}`
    ) : (
      <>
        {full} {t("Remove the ones nobody plays any more.", "Вилучіть ті, якими вже не грають.")} <CleanupLink />
      </>
    );
  } else if (ownRoom === 0 && limits && overview) {
    blocked = (
      <>
        {ownLimitText(overview.totals.myOwned, limits.maxOwned)} {t("Or ask a manager to add this one.", "Або попросіть менеджера додати цей.")}{" "}
        <Link to="/me/players">{t("Show my accounts", "Показати мої акаунти")}</Link>
      </>
    );
  }

  let title =
    publicSignup && inServer
      ? t("Add accounts without a server", "Додати акаунти без сервера")
      : publicSignup
        ? t("Add your KingShot accounts", "Додати свої акаунти KingShot")
        : scope.server
          ? t(`Add accounts to ${serverLabel(scope.server)}`, `Додати акаунти на ${serverLabel(scope.server)}`)
          : t("Add accounts to this server's list", "Додати акаунти до списку цього сервера");
  let body: ReactNode;
  let footer: ReactNode;

  if (!started && blocked) {
    body = <p>{blocked}</p>;
    footer = <Button onClick={close}>{t("Close", "Закрити")}</Button>;
  } else if (!started) {
    // Few and their own, most often one: the number pad fits. A list of others' IDs is pasted
    // and corrected, with separators the number pad does not have.
    const own = member || (publicSignup !== undefined && !me.isOwner);
    const tooMany = ids.length > MOST_IDS;
    body = (
      <div className="form">
        <TextArea
          label={t("Governor ID (player ID)", "ID правителя (ID гравця)")}
          hint={
            own
              ? t("In the game tap your avatar: the number is under your name. You can paste several IDs at once.", "У грі натисніть на свій аватар: число під іменем. Можна вставити кілька ID одразу.")
              : t("The number under the name in a player's profile. Separate several with spaces.", "Число під іменем у профілі гравця. Кілька ID розділяйте пробілом.")
          }
          // Too many blocks sending; words among the IDs only fall out, so they are a warning.
          error={tooMany ? t(`Up to ${num(MOST_IDS)} IDs at a time; this is ${num(ids.length)}.`, `За раз можна до ${num(MOST_IDS)} ID, а тут ${num(ids.length)}.`) : undefined}
          warning={
            !tooMany && skipped.length > 0
              ? t(`Not an ID, will be skipped: ${skipped.slice(0, 6).join(", ")}${skipped.length > 6 ? "…" : ""}`, `Це не ID, бот пропустить: ${skipped.slice(0, 6).join(", ")}${skipped.length > 6 ? "…" : ""}`)
              : undefined
          }
          rows={own ? 2 : 4}
          inputMode={own ? "numeric" : "text"}
          {...AS_TYPED}
          placeholder="12345678"
          value={text}
          onChange={(event) => setText(event.target.value)}
          data-autofocus=""
        />
        {publicSignup && !me.isOwner ? (
          <p className="form-hint">
            {t(
              `You can add ${num(publicSignup.maxAccounts - publicSignup.owned)} more. The Town Center has to be level ${num(publicSignup.minCastleLevel)} or higher.`,
              `Можна додати ще ${num(publicSignup.maxAccounts - publicSignup.owned)}. Потрібна Ратуша від ${num(publicSignup.minCastleLevel)} рівня.`,
            )}
            {inServer &&
              ` ${t("Codes come after every server's accounts, and your server's managers don't see the account.", "Коди приходять після акаунтів усіх серверів, а менеджери вашого сервера такого акаунта не бачать.")}`}
          </p>
        ) : tooMany ? null : ids.length > room ? (
          <p className="form-warning">
            {t(`There is room for ${num(room)} more: the bot will add the first ${num(room)}.`, `Місця ще на ${num(room)}: бот додасть перші ${num(room)}.`)}
          </p>
        ) : ids.length > AT_A_TIME ? (
          <p className="form-hint">
            {t(
              `The bot adds ${AT_A_TIME} at a time. The other ${num(ids.length - AT_A_TIME)} can go right after.`,
              `Бот додає по ${AT_A_TIME} за раз. Решту, ${num(ids.length - AT_A_TIME)}, можна надіслати одразу після цього.`,
            )}
          </p>
        ) : ownRoom !== null || room <= FEW_PLACES ? (
          <p className="form-hint">{t(`You can add ${num(room)} more.`, `Можна додати ще ${num(room)}.`)}</p>
        ) : null}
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
        <Button variant="primary" busy={sending} disabled={ids.length === 0 || tooMany} onClick={submit}>
          {ids.length > 1 ? t(`Add ${num(Math.min(ids.length, AT_A_TIME))}`, `Додати ${num(Math.min(ids.length, AT_A_TIME))}`) : t("Add account", "Додати акаунт")}
        </Button>
      </>
    );
  } else if (!finished) {
    // After a reload the typed IDs are gone: the job is still followed, without its count.
    const sent = Math.min(ids.length, AT_A_TIME);
    body = (
      <JobWaiting
        running={job?.status === "running"}
        waited={waited}
        working={sent > 0 ? t(`The bot is looking up ${accounts(sent)} in the game…`, `Бот шукає у грі ${accounts(sent)}…`) : t("The bot is looking up the accounts in the game…", "Бот шукає акаунти у грі…")}
      >
        {t("About a second for each ID.", "Приблизно секунда на кожен ID.")} {MAY_CLOSE}
      </JobWaiting>
    );
    footer = <Button onClick={onClose}>{t("Close", "Закрити")}</Button>;
  } else if (job?.status === "done" && job.result) {
    const result = job.result;
    const retry = [...result.unchecked, ...result.ignored];
    title = summary(result);
    body = <Result result={result} isPublic={Boolean(publicSignup)} />;
    footer = (
      <>
        {/* The key makes it a new button: the focus was on Close in its place, and goes on to Done. */}
        <Button key="more" onClick={() => (retry.length > 0 ? again(retry) : again())}>
          {retry.length === 0
            ? t("Add more", "Додати ще")
            : retry.length === 1
              ? t("Try again", "Спробувати ще раз")
              : t(`Try the other ${num(retry.length)}`, `Спробувати ще ${num(retry.length)}`)}
        </Button>
        <Button variant="primary" onClick={close} data-autofocus="">
          {t("Done", "Готово")}
        </Button>
      </>
    );
  } else {
    body = (
      <JobFailed title={job?.error === "timeout" || lost ? t("The bot's answer didn't arrive", "Відповідь бота не надійшла") : t("The accounts were not added", "Акаунти не додано")}>
        {whyFailed()}
      </JobFailed>
    );
    footer = (
      <>
        <Button key="close" onClick={close}>
          {t("Close", "Закрити")}
        </Button>
        <Button variant="primary" onClick={() => again(ids)} data-autofocus="">
          {t("Try again", "Спробувати ще раз")}
        </Button>
      </>
    );
  }

  return (
    <Modal open={open} wide title={title} onClose={() => !sending && close()} footer={footer}>
      {body}
    </Modal>
  );
}

/** What became of each ID, every one in exactly one answer: what needs doing first, then the rest. */
function Result({ result, isPublic }: { result: AddPlayersResult; isPublic: boolean }) {
  if (result.selfRegistrationOff) return <p>{MANAGERS_ADD}</p>;
  return (
    <ul className="outcome">
      <Answer ids={result.notFound} tone="bad" label={t("Not found in the game", "Немає у грі")}>
        {t("Check the number in the game's profile.", "Перевірте число у профілі гри.")}
      </Answer>
      <Answer ids={result.invalid} tone="bad" label={t("Not a Governor ID", "Не ID правителя")} />
      <Answer ids={result.castleTooLow ?? []} tone="warn" label={t("Town Center too low", "Замала Ратуша")}>
        {t(`It has to be level ${num(result.minCastleLevel ?? 0)} or higher.`, `Потрібен рівень ${num(result.minCastleLevel ?? 0)} або вищий.`)}
      </Answer>
      <Answer ids={result.overLimit} tone="warn" label={t("Over your limit", "Понад ваш ліміт")}>
        {result.maxOwned !== null &&
          `${t(`Your limit is ${accounts(result.maxOwned)} over all servers.`, `Ваш ліміт: ${accounts(result.maxOwned)} на всіх серверах.`)} ${
            isPublic
              ? t("Remove one you no longer play to add another.", "Щоб додати інший, вилучіть той, яким уже не граєте.")
              : t("Remove one you no longer play, or ask a manager.", "Вилучіть той, яким уже не граєте, або попросіть менеджера.")
          }`}
      </Answer>
      <NoRoom ids={result.overServerLimit} limit={result.serverLimit} />
      <Answer ids={result.unchecked} tone="warn" label={t("Not checked", "Не перевірено")}>
        {t("The game stopped answering. Try again in a few minutes.", "Гра перестала відповідати. Спробуйте ще раз за кілька хвилин.")}
      </Answer>
      <Answer ids={result.ignored} tone="quiet" label={t("Not sent yet", "Ще не надіслано")} />
      <Elsewhere ids={result.alreadyElsewhere} isPublic={isPublic} />
      <Added people={result.added}>
        {codesNote(result.catchingUp)}
        {result.ownedAfter !== null &&
          result.maxOwned !== null &&
          ` ${t(`You now have ${num(result.ownedAfter)} of ${ofAccounts(result.maxOwned)}.`, `Тепер у вас ${num(result.ownedAfter)} з ${ofAccounts(result.maxOwned)}.`)}`}
      </Added>
      <Answer ids={result.alreadyHere} tone="quiet" label={isPublic ? t("Already yours", "Вже серед ваших") : t("Already on the list", "Вже у списку")} />
    </ul>
  );
}

// --- the result's list, also of an alliance import ----------------------------------------------

/** An answer for more accounts than this is one line that opens: a whole alliance is a page of numbers. */
const SHOWN_AT_ONCE = 12;

/** The accounts of a line: as they are, or counted and opened by a press. */
function Many({ count, children }: { count: number; children: ReactNode }) {
  if (count <= SHOWN_AT_ONCE) return <div className="outcome-who">{children}</div>;
  return (
    <details className="outcome-who">
      <summary>{accounts(count)}</summary>
      {children}
    </details>
  );
}

/** One answer: whose it is (IDs, or names where there is no ID), the answer, and what to do about it. */
export function Answer({ ids, tone, label, children }: { ids: string[]; tone: "good" | "warn" | "bad" | "quiet"; label: string; children?: ReactNode }) {
  if (ids.length === 0) return null;
  return (
    <li>
      <Many count={ids.length}>
        {ids.map((id, at) => (
          // Two members of an alliance may have the same name.
          <Fragment key={at}>
            {at > 0 && ", "}
            <PlayerName name={id} />
          </Fragment>
        ))}
      </Many>
      <Tag tone={tone}>{label}</Tag>
      {children && <p>{children}</p>}
    </li>
  );
}

/** The accounts that were added, a line each: the name tells whether the number was the right one. */
export function Added({ people, children }: { people: { playerId: string; name: string | null; kingdom?: string | null }[]; children: ReactNode }) {
  if (people.length === 0) return null;
  const tag = <Tag tone="good">{t("Added", "Додано")}</Tag>;
  const lines = people.map((player) => (
    <Fragment key={player.playerId}>
      <span className="primary">
        <PlayerName name={player.name} />
      </span>
      <span className="sub">
        ID {player.playerId}
        {player.kingdom && t(`, kingdom ${player.kingdom}`, `, королівство ${player.kingdom}`)}
      </span>
    </Fragment>
  ));
  if (people.length > SHOWN_AT_ONCE) {
    return (
      <li>
        <Many count={people.length}>{lines}</Many>
        {tag}
        <p>{children}</p>
      </li>
    );
  }
  return lines.map((line, at) => (
    <li key={people[at].playerId}>
      <div className="outcome-who">{line}</div>
      {tag}
      {at === lines.length - 1 && <p>{children}</p>}
    </li>
  ));
}

/** When the accounts just added get their codes. */
export const codesNote = (catchingUp: boolean): string =>
  catchingUp ? t("The codes valid now are being redeemed.", "Чинні коди вже активуються.") : t("The bot will redeem new codes automatically.", "Нові коди активуватимуться самі.");

/** Accounts another list has: one of another server, or one of none. Nothing more is told about them. */
export function Elsewhere({ ids, isPublic = false }: { ids: string[]; isPublic?: boolean }) {
  return (
    <Answer ids={ids} tone="quiet" label={t("On another list", "В іншому списку")}>
      {isPublic
        ? t("Someone else added it before, and its codes are redeemed already.", "Його раніше додав хтось інший, і коди для нього вже активуються.")
        : t("Codes are redeemed there too. A bot owner, or whoever added the account, can move it here.", "Коди активуються й там. Перенести акаунт сюди може власник бота або той, хто його додав.")}
    </Answer>
  );
}

/** Accounts a full server's list has no place for. */
export function NoRoom({ ids, limit }: { ids: string[]; limit: number | null }) {
  const scope = useScope();
  return (
    <Answer ids={ids} tone="warn" label={t("No room on the list", "Немає місця у списку")}>
      {limit !== null && t(`The list holds ${accounts(limit)}.`, `У списку вміщається ${accounts(limit)}.`)}{" "}
      {scope.role === "member" ? t("Ask a manager to make room.", "Попросіть менеджера звільнити місце.") : <CleanupLink />}
    </Answer>
  );
}

/**
 * Where a manager finds the accounts to remove when the list is full. Gift codes redeem for an
 * account nobody plays all the same, so failures don't find them; a Town Center that stays low does.
 */
export function CleanupLink() {
  const scope = useScope();
  return <Link to={`${scope.base}/players?sort=castle`}>{t("Show the lowest Town Centers", "Показати найнижчі Ратуші")}</Link>;
}
