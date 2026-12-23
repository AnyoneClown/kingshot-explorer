import { type ReactNode, useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";

import type { CodeDetail, CodeRow, ErrorBreakdown, RerunResult, RerunState, ServerSettings } from "../types";
import { ApiError, send, useApi } from "../api";
import { CopyId, Empty, Failure, Loading, When } from "../components/bits";
import { OutcomeBar } from "../components/charts";
import { CodeStatus, GameAnswer, ServerLink, expiryText, isExpired, isRejected } from "../components/domain";
import { Drawer } from "../components/Drawer";
import { Filters } from "../components/Filters";
import { type Column, type Entry, Table } from "../components/Table";
import { AS_TYPED, Button, ConfirmDialog } from "../components/ui";
import { channelLabel, dateTime, dateTimeZoned, done, ERROR_GROUPS, errorGroup, errorLabel, num, percent, plural, reach, relative } from "../format";
import { t } from "../i18n";
import { JobFailed, JobWaiting, failureText, tooManyJobs, useBotJob } from "../jobs";
import { useScope } from "../me";

/** "12 accounts"; `of` for the count after "of" ("з 12 акаунтів"), which Ukrainian puts in the genitive. */
const accounts = (count: number, of = false): string =>
  of ? plural(count, ["account", "accounts"], ["акаунта", "акаунтів", "акаунтів"]) : plural(count, ["account", "accounts"], ["акаунт", "акаунти", "акаунтів"]);

/** The share of a code's accounts that have the reward: redeemed now or had it already, as the bot's cards count it. */
const share = (code: CodeRow): number => (code.players ? done(code) / code.players : -1);

// The dates, which the row's own drawer repeats, give way first.
const COLUMNS: Column<CodeRow>[] = [
  { key: "code", header: t("Code", "Код"), sort: (code) => code.code.toLowerCase(), render: (code) => <span className="primary">{code.code}</span> },
  { key: "status", header: t("State", "Стан"), render: (code) => <CodeStatus code={code} /> },
  {
    key: "results",
    header: t("Have the reward", "Мають нагороду"),
    kind: "num",
    sort: share,
    render: (code) =>
      code.players === 0 ? (
        <span className="dim">{t("not tried yet", "ще не пробували")}</span>
      ) : (
        <span className="ratio-cell">
          {t(`${num(done(code))} of ${num(code.players)}`, `${num(done(code))} з ${num(code.players)}`)}
          {code.failed > 0 && <span className="visually-hidden">{t(`, ${num(code.failed)} failed`, `, не вдалося: ${num(code.failed)}`)}</span>}
          <OutcomeBar ok={code.ok} already={code.already} failed={code.failed} />
        </span>
      ),
  },
  {
    key: "expires",
    // Times on this page are on the visitor's clock; this one gets quoted in Discord.
    header: t("Valid until (your time)", "Діє до (ваш час)"),
    kind: "dim",
    gives: 1,
    sort: (code) => code.expiresAt,
    render: expiryText,
  },
  { key: "found", header: t("Found", "Знайдено"), gives: 2, sort: (code) => code.discoveredAt, render: (code) => <When iso={code.discoveredAt} /> },
];

const entry = (code: CodeRow): Entry => ({
  title: code.code,
  sub: code.expiresAt && !isRejected(code) ? t(`until ${dateTime(code.expiresAt)}`, `до ${dateTime(code.expiresAt)}`) : t(`found ${relative(code.discoveredAt)}`, `знайдено ${relative(code.discoveredAt)}`),
  end: (
    <>
      <CodeStatus code={code} />
      {code.players > 0 && <span className="sub">{reach(code)}</span>}
    </>
  ),
});

export function CodesPage() {
  const { id } = useParams();
  const navigate = useNavigate();
  const scope = useScope();
  const page = `${scope.base}/codes`;
  const { data, error, reload } = useApi<CodeRow[]>(`${scope.api}/codes`);
  const [filter, setFilter] = useState("");
  const [state, setState] = useState("");

  const rows = useMemo(() => {
    const term = filter.trim().toLowerCase();
    return (data ?? []).filter((code) => {
      if (term && !code.code.toLowerCase().includes(term)) return false;
      if (state === "active") return !isExpired(code);
      if (state === "expired") return isExpired(code);
      if (state === "pending") return code.status === "pending" && !isExpired(code);
      return true;
    });
  }, [data, filter, state]);
  const count = data && plural(rows.length, ["code", "codes"], ["код", "коди", "кодів"]);

  return (
    <div className={id ? "layout with-drawer" : "layout"}>
      <main className="page">
        <div className="page-head">
          <div>
            <h1>{t("Gift codes", "Подарункові коди")}</h1>
          </div>
        </div>
        <div className="toolbar">
          <Filters
            active={state ? 1 : 0}
            search={
              <input
                className="field"
                type="search"
                {...AS_TYPED}
                placeholder={t("Part of a code", "Частина коду")}
                aria-label={t("Filter codes", "Фільтр кодів")}
                value={filter}
                onChange={(event) => setFilter(event.target.value)}
              />
            }
          >
            <select className="field" aria-label={t("Code state", "Стан коду")} value={state} onChange={(event) => setState(event.target.value)}>
              <option value="">{t("All states", "Усі стани")}</option>
              <option value="active">{t("Valid", "Чинні")}</option>
              <option value="pending">{t("Redeeming now", "Активуються зараз")}</option>
              <option value="expired">{t("Not valid", "Нечинні")}</option>
            </select>
          </Filters>
          <span className="spacer" />
          {count && <span className="count">{count}</span>}
        </div>
        {error && !data ? (
          <Failure message={error} retry={reload} />
        ) : !data ? (
          <Loading />
        ) : rows.length === 0 ? (
          <Empty title={t("No codes found", "Кодів не знайдено")}>{t("Change the search or pick another state.", "Змініть пошук або оберіть інший стан.")}</Empty>
        ) : (
          <Table
            label={t("Gift codes", "Подарункові коди")}
            columns={COLUMNS}
            rows={rows}
            rowKey={(code) => code.code}
            entry={entry}
            count={count}
            selectedKey={id}
            initialSort={{ key: "found", descending: true }}
            rowHref={(code) => `${page}/${encodeURIComponent(code.code)}`}
          />
        )}
      </main>
      {id && <CodeDrawer id={id} onClose={() => navigate(page)} onChanged={reload} />}
    </div>
  );
}

function CodeDrawer({ id, onClose, onChanged }: { id: string; onClose: () => void; onChanged: () => void }) {
  const scope = useScope();
  const { data, error, missing, reload } = useApi<CodeDetail>(`${scope.api}/codes/${encodeURIComponent(id)}`);
  // The server tells a member nothing about channels; a manager sees this server's, an owner every one.
  const seesChannels = scope.role !== "member";
  const log = `${scope.base}/redemptions`;
  const code = data?.code.code === id ? data.code : undefined;

  return (
    <Drawer
      title={<CopyId value={id} />}
      subtitle={code ? <CodeStatus code={code} reason={data?.rejectedReason} /> : t("Gift code", "Подарунковий код")}
      onClose={onClose}
    >
      {missing ? (
        <Empty title={t("This code is not on the list", "Цього коду немає у списку")} />
      ) : error && !code ? (
        <Failure message={error} retry={reload} />
      ) : !code || !data ? (
        <Loading />
      ) : (
        <>
          <dl className="props">
            {/* On the visitor's clock, with its zone: a date from here gets quoted in Discord. */}
            {isRejected(code) ? (
              <>
                <dt>{t("Why", "Чому")}</dt>
                <dd>
                  {t("the game refuses it for everyone", "гра відхиляє його для всіх")}
                  {data.rejectedReason && `: ${errorLabel(data.rejectedReason)}`}
                </dd>
              </>
            ) : (
              <>
                <dt>{t("Valid until", "Діє до")}</dt>
                <dd>{code.expiresAt ? dateTimeZoned(code.expiresAt) : expiryText(code)}</dd>
              </>
            )}
            <dt>{t("Found", "Знайдено")}</dt>
            <dd>{dateTimeZoned(code.discoveredAt)}</dd>
            <dt>{t("Auto-redeem", "Автоактивація")}</dt>
            <dd>
              {code.status === "pending"
                ? t("still running", "ще триває")
                : isRejected(code)
                  ? t("stopped", "зупинена")
                  : code.completedAt
                    ? t(`finished ${dateTime(code.completedAt)}`, `завершена ${dateTime(code.completedAt)}`)
                    : t("finished", "завершена")}
            </dd>
            <dt>{t("Result", "Результат")}</dt>
            <dd>
              <Result code={code} />
              {code.players > 0 && (
                <span className="sub links">
                  <Link to={`${log}?code=${encodeURIComponent(code.code)}`}>{t("All redemptions", "Усі активації")}</Link>
                  <Link to={`${log}?code=${encodeURIComponent(code.code)}&mine=1`}>{t("Your accounts", "Ваші акаунти")}</Link>
                </span>
              )}
            </dd>
          </dl>

          {code.failed > 0 && (
            <>
              <h3>{t(`Accounts without the reward: ${num(code.failed)}`, `Акаунти без нагороди: ${num(code.failed)}`)}</h3>
              <Reasons code={code.code} errors={data.errors} failed={code.failed} log={log} />
            </>
          )}

          {scope.kind === "server" && scope.role !== "member" && (
            <Rerun
              code={code.code}
              over={isExpired(code)}
              onChanged={() => {
                reload();
                onChanged();
              }}
            />
          )}

          {seesChannels && (
            <>
              <h3>
                {t("Posted in Discord", "Опубліковано в Discord")}
                {data.announcements.length > 0 && `: ${num(data.announcements.length)}`}
              </h3>
              {data.announcements.length === 0 ? (
                <p className="empty-line">
                  {scope.kind === "server" ? t("Not in this server.", "На цьому сервері не публікувалося.") : t("Nowhere yet.", "Ще ніде.")}
                </p>
              ) : (
                <ul className="mini">
                  {data.announcements.map((entry) => (
                    <li key={entry.channelId}>
                      <div className="line">
                        <span>
                          {entry.channelName ? (
                            <span title={`ID ${entry.channelId}`}>{channelLabel(entry.channelName)}</span>
                          ) : (
                            <>
                              {t("channel", "канал")} <CopyId value={entry.channelId} />
                            </>
                          )}
                          {entry.guildId && scope.kind === "all" && (
                            <>
                              {", "}
                              <ServerLink id={entry.guildId} />
                            </>
                          )}
                        </span>
                        <span className="right">
                          <When iso={entry.createdAt} />
                        </span>
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </>
          )}
        </>
      )}
    </Drawer>
  );
}

/**
 * A code's numbers in a sentence. Each account counts once, with the best outcome of its
 * attempts; the attempts are said apart when there were more (retries and re-runs), as the log
 * lists every one. Those who don't have the reward have a part of their own under this.
 */
function Result({ code }: { code: CodeRow }) {
  if (code.players === 0) return <>{t("No account has been tried yet.", "Ще не пробували для жодного акаунта.")}</>;
  const have = done(code);
  return (
    <>
      {t(
        `${num(have)} of ${accounts(code.players, true)} have the reward: ${num(code.ok)} redeemed by the bot, ${num(code.already)} already had it.`,
        `${num(have)} з ${accounts(code.players, true)} мають нагороду: ${num(code.ok)} активував бот, ${num(code.already)} вже мали.`,
      )}
      {code.attempts > code.players && (
        <span className="sub">
          {t(`${num(code.attempts)} attempts, with the repeats.`, `Разом із повторами спроб: ${num(code.attempts)}.`)}
        </span>
      )}
    </>
  );
}

/**
 * Why accounts did not get the code, grouped the way the bot groups the game's answers, the
 * groups a person can act on first. Each reason opens the log at those accounts, whose names
 * lead to their details (where a wrong Governor ID or kingdom is fixed).
 */
function Reasons({ code, errors, failed, log }: { code: string; errors: ErrorBreakdown[]; failed: number; log: string }) {
  const groups = ERROR_GROUPS.map((group) => ({ ...group, entries: errors.filter((entry) => errorGroup(entry.errorCode) === group.group) })).filter((group) => group.entries.length > 0);
  return (
    <div>
      {groups.map((group) => (
        <div key={group.group} className="reason-group">
          <p className="reason-head">
            <strong>{group.label}</strong>
            {group.hint && <span className="sub">{group.hint}</span>}
          </p>
          <ul className="mini">
            {group.entries.map((entry) => (
              <li key={entry.errorCode ?? "none"}>
                <div className="line">
                  <Link to={`${log}?code=${encodeURIComponent(code)}&result=failed${entry.errorCode ? `&error=${encodeURIComponent(entry.errorCode)}` : ""}`}>{errorLabel(entry.errorCode)}</Link>
                  <span className="right">
                    {accounts(entry.count)}, {percent(entry.count, failed)}
                  </span>
                </div>
                <GameAnswer attempt={{ outcome: "failed", errorCode: entry.errorCode, message: entry.sample }} />
              </li>
            ))}
          </ul>
        </div>
      ))}
    </div>
  );
}

/** "5 minutes" after "about": in Ukrainian that takes the genitive. */
const about = (minutes: number): string => plural(minutes, ["minute", "minutes"], ["хвилини", "хвилин", "хвилин"]);
/** After an answer that never came: how to tell whether the run started. The state is read again by then. */
const SEE_THE_STATE = t("Check the code's state above: if it is being redeemed, the run started.", "Перевірте стан коду вище: якщо він активується, запуск почався.");
/** "6 Dec 2026, 14:32 (in 40 minutes)". */
const moment = (iso: string): string => `${dateTime(iso)} (${relative(iso)})`;

/** Why the code can't be run again now. Said only then: the button that can be pressed says the rest. */
function notNow(state: RerunState): string {
  if (state.status === "rejected") return t("Not possible: the game no longer accepts this code.", "Неможливо: гра більше не приймає цей код.");
  if (state.expired) return t("Not possible: the code has expired.", "Неможливо: термін дії коду минув.");
  if (state.status === "pending") return t("The bot is redeeming this code right now. Wait until it finishes.", "Бот саме зараз активує цей код. Дочекайтеся завершення.");
  return state.nextRerunAt ? t(`Possible again from ${moment(state.nextRerunAt)}.`, `Можна буде знову з ${moment(state.nextRerunAt)}.`) : t("Not possible right now.", "Зараз неможливо.");
}

/**
 * Running a code the bot already has once more for this server: a manager's /giftadmin
 * redeem (docs/web-api.md, "Running a code again"). The bot only puts the code back in its
 * queue; the redemptions themselves show up in the log afterwards. A code that is `over` has
 * nothing to run: the block is gone, unless it tells how a run asked for here ended.
 */
function Rerun({ code, over, onChanged }: { code: string; over: boolean; onChanged: () => void }) {
  const scope = useScope();
  const owner = scope.role === "owner";
  const address = `${scope.api}/codes/${encodeURIComponent(code)}/rerun`;
  const { data, error, reload } = useApi<RerunState>(address);
  const [asking, setAsking] = useState(false);
  const run = useBotJob<RerunResult>(scope.api, () => {
    // Queued, refused or unknown: the state and the code's numbers are read again.
    reload();
    onChanged();
  });
  // The name of the channel the summary goes to, once there is a result that names one.
  const summaryChannel = run.result?.summaryChannelId ?? null;
  const settings = useApi<ServerSettings>(summaryChannel ? `${scope.api}/settings` : null);

  // When the hour is over the button comes back by itself.
  const next = data?.nextRerunAt ?? null;
  useEffect(() => {
    if (!next) return;
    const wait = new Date(next).getTime() - Date.now();
    if (wait <= 0 || wait > 2 * 3600_000) return;
    const timer = setTimeout(reload, wait + 1500);
    return () => clearTimeout(timer);
  }, [next, reload]);

  // Too soon, said by the API before the bot was asked (someone ran it since the page loaded).
  const refusedAt = run.refusal instanceof ApiError && run.refusal.code === "too_soon" ? (run.refusal.nextRerunAt ?? null) : null;
  const tooSoon = run.refusal instanceof ApiError && run.refusal.code === "too_soon";
  useEffect(() => {
    if (tooSoon) reload();
  }, [tooSoon, reload]);

  const working = run.phase === "sending" || run.phase === "waiting" || run.phase === "running";
  const log = `${scope.base}/redemptions?code=${encodeURIComponent(code)}`;
  const soonText = (at: string | null): string =>
    at
      ? t(
          `This code was run again for this server less than an hour ago. The next run is possible from ${moment(at)}.`,
          `Цей код уже запускали повторно для цього сервера менш ніж годину тому. Наступний запуск можливий з ${moment(at)}.`,
        )
      : t("This code was run again for this server less than an hour ago. Try later.", "Цей код уже запускали повторно для цього сервера менш ніж годину тому. Спробуйте пізніше.");

  let outcome: ReactNode = null;
  if (run.phase === "waiting" || run.phase === "running") {
    outcome = (
      <JobWaiting running={run.phase === "running"} waited={run.waited} working={t("The bot is putting the code back in its queue…", "Бот повертає код у свою чергу…")}>
        {t("Usually a few seconds.", "Зазвичай кілька секунд.")}
      </JobWaiting>
    );
  } else if (run.phase === "done" && run.result) {
    outcome = <RerunOutcome result={run.result} log={log} channel={settings.data?.channels.find((entry) => entry.id === summaryChannel)?.name ?? null} soon={soonText} />;
  } else if (run.phase === "failed" && run.failure) {
    const unknown = run.failure.code === "timeout" || run.failure.code === "lost";
    outcome = (
      <JobFailed title={unknown ? t("The bot's answer didn't arrive", "Відповідь бота не надійшла") : t("The code was not run again", "Код не запущено повторно")}>
        {failureText(run.failure, {
          unknown_code: t("The bot doesn't have this code any more: it was removed meanwhile.", "Бот уже не має цього коду: його тим часом вилучили."),
          timeout: SEE_THE_STATE,
        })}
      </JobFailed>
    );
  } else if (run.refusal !== undefined) {
    outcome = (
      <p className="form-notice warn" role="alert">
        {tooSoon ? soonText(refusedAt) : (tooManyJobs(run.refusal) ?? (run.refusal instanceof Error ? run.refusal.message : String(run.refusal)))}
      </p>
    );
  }

  if (over && outcome === null) return null;
  return (
    <>
      <h3>{t("Another run", "Повторний запуск")}</h3>
      <div className="manage rerun">
        <p className="form-hint">
          {owner
            ? t("For accounts still without this code, in every server.", "Для акаунтів, які ще не мають цього коду, на всіх серверах.")
            : t("For accounts still without this code. Once an hour.", "Для акаунтів, які ще не мають цього коду. Раз на годину.")}
        </p>
        {error ? (
          <span className="form-error">
            {error}{" "}
            <button type="button" className="link-button" onClick={reload}>
              {t("Try again", "Спробувати ще раз")}
            </button>
          </span>
        ) : !data ? (
          <span className="form-hint">{t("Reading the state…", "Читаю стан…")}</span>
        ) : (
          <>
            {!data.canRerun && <p>{notNow(data)}</p>}
            {data.lastRerunAt && (
              <p className="form-hint">
                {t(`A manager last ran it ${moment(data.lastRerunAt)}.`, `Менеджер востаннє запускав його ${moment(data.lastRerunAt)}.`)}
              </p>
            )}
          </>
        )}
        {outcome}
        <Button busy={run.phase === "sending"} disabled={!data?.canRerun || working} onClick={() => setAsking(true)}>
          {t("Run again", "Запустити ще раз")}
        </Button>
      </div>
      <ConfirmDialog
        open={asking}
        title={t(`Run ${code} again?`, `Запустити ${code} ще раз?`)}
        confirmLabel={t("Run again", "Запустити ще раз")}
        onClose={() => setAsking(false)}
        onConfirm={() => run.start(() => send("POST", address))}
      >
        {owner
          ? t(
              "The bot will try the code for every switched-on account, in all servers, that doesn't have it yet. Accounts that already have it are not touched.",
              "Бот спробує код для кожного ввімкненого акаунта на всіх серверах, який його ще не має. Акаунти, що вже мають код, не зачіпаються.",
            )
          : t(
              "The bot will try the code for every switched-on account of this server that doesn't have it yet, and post the summary in the gift-code channel. After that, this code can't be run again for this server for an hour.",
              "Бот спробує код для кожного ввімкненого акаунта цього сервера, який його ще не має, і опублікує підсумок у каналі подарункових кодів. Після цього цей код не можна буде запустити для цього сервера ще годину.",
            )}
      </ConfirmDialog>
    </>
  );
}

function RerunOutcome({ result, log, channel, soon }: { result: RerunResult; log: string; channel: string | null; soon: (at: string | null) => string }) {
  if (result.status === "queued") {
    return (
      <div className="outcome-group good" role="status">
        <strong>{t("The code is running again", "Код запущено ще раз")}</strong>
        <p>
          {t(
            `The bot is trying it for ${accounts(result.missing)} without the code, of ${num(result.total)} switched on.`,
            `Бот пробує його для акаунтів без цього коду: ${num(result.missing)} з ${num(result.total)} увімкнених.`,
          )}{" "}
          {result.minutes !== null && t(`It takes about ${about(result.minutes)}.`, `Це триває близько ${about(result.minutes)}.`)}{" "}
          {t("The results will appear in", "Результати будуть в")} <Link to={log}>{t("Redemptions", "активаціях")}</Link>
          {result.summaryChannelId
            ? t(`, the summary in ${channel ? channelLabel(channel) : "the gift-code channel"} in Discord.`, `, підсумок у ${channel ? channelLabel(channel) : "каналі подарункових кодів"} в Discord.`)
            : t(". This server has no gift-code channel, so there will be no summary in Discord.", ". На цьому сервері не задано каналу подарункових кодів, тож підсумку в Discord не буде.")}
        </p>
      </div>
    );
  }
  if (result.status === "not_needed") {
    return (
      <div className="outcome-group" role="status">
        <strong>{t("Nothing to run", "Запускати нічого")}</strong>
        <p>
          {result.total === 0
            ? t("There are no switched-on accounts to run the code for.", "Немає ввімкнених акаунтів, для яких запускати код.")
            : t(`All ${accounts(result.total)} that are switched on already have this code.`, `Усі ввімкнені акаунти (${num(result.total)}) уже мають цей код.`)}
        </p>
      </div>
    );
  }
  if (result.status === "too_soon") {
    return (
      <div className="outcome-group warn" role="status">
        <strong>{t("Too soon", "Зарано")}</strong>
        <p>{soon(result.nextRerunAt)}</p>
      </div>
    );
  }
  if (result.status === "expired") {
    return (
      <div className="outcome-group warn" role="status">
        <strong>{t("The code has expired", "Термін дії коду минув")}</strong>
        <p>
          {t(
            `It can no longer be redeemed: ${num(result.missing)} of ${accounts(result.total)} switched on did not get it.`,
            `Його більше не можна активувати: ${num(result.missing)} з ${num(result.total)} увімкнених акаунтів його не отримали.`,
          )}
        </p>
      </div>
    );
  }
  if (result.status === "running" || result.status === "busy") {
    return (
      <div className="outcome-group warn" role="status">
        <strong>{t("The code is being redeemed already", "Код уже активується")}</strong>
        <p>{t("A second run was not started. Wait until this one finishes; the results are in Redemptions.", "Другий запуск не почато. Дочекайтеся завершення цього; результати є в активаціях.")}</p>
      </div>
    );
  }
  return (
    <div className="outcome-group bad" role="alert">
      <strong>{t("The bot could not run the code now", "Бот не зміг зараз запустити код")}</strong>
      <p>{t("It is shutting down, or could not reopen the code. Nothing was started: try again in a few minutes.", "Він завершує роботу або не зміг знову відкрити код. Нічого не запущено: спробуйте ще раз за кілька хвилин.")}</p>
    </div>
  );
}
