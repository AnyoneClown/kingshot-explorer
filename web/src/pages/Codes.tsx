import { type ReactNode, useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";

import type { CodeDetail, CodeRow, ErrorBreakdown, RerunResult, RerunState, ServerSettings } from "../types";
import { ApiError, send, useApi } from "../api";
import { CopyId, Empty, Failure, Loading, When } from "../components/bits";
import { OutcomeBar } from "../components/charts";
import { CodeStatus, ServerLink, expiryText, isExpired, isRejected } from "../components/domain";
import { Drawer } from "../components/Drawer";
import { type Column, Table } from "../components/Table";
import { Button, ConfirmDialog } from "../components/ui";
import { ERROR_GROUPS, channelLabel, dateTime, dateTimeZoned, done, errorGroup, errorLabel, num, percent, plural, relative } from "../format";
import { t } from "../i18n";
import { JobFailed, JobWaiting, failureText, tooManyJobs, useBotJob } from "../jobs";
import { useScope } from "../me";

/** "12 accounts"; `of` for the count after "of" ("з 12 акаунтів"), which Ukrainian puts in the genitive. */
const accounts = (count: number, of = false): string =>
  of ? plural(count, ["account", "accounts"], ["акаунта", "акаунтів", "акаунтів"]) : plural(count, ["account", "accounts"], ["акаунт", "акаунти", "акаунтів"]);

/** The share of a code's accounts that have the reward: redeemed now or had it already, as the bot's cards count it. */
const share = (code: CodeRow): number => (code.players ? done(code) / code.players : -1);

// Results come before the dates: on a phone the code, its state and who has it stay in view,
// and the dates the row's own drawer repeats are left to a wide screen.
const COLUMNS: Column<CodeRow>[] = [
  { key: "code", header: t("Code", "Код"), sort: (code) => code.code.toLowerCase(), render: (code) => <span className="primary">{code.code}</span> },
  { key: "status", header: t("State", "Стан"), render: (code) => <CodeStatus code={code} /> },
  {
    key: "results",
    header: t("Have the reward", "Мають нагороду"),
    kind: "num",
    sort: share,
    render: (code) => (
      <span className="ratio-cell">
        {t(`${num(done(code))} of ${num(code.players)}`, `${num(done(code))} з ${num(code.players)}`)}
        {code.failed > 0 && <span className="visually-hidden">{t(`, ${num(code.failed)} failed`, `, ${num(code.failed)} невдало`)}</span>}
        <OutcomeBar ok={code.ok} already={code.already} failed={code.failed} />
      </span>
    ),
  },
  {
    key: "expires",
    // Times on this page are on the visitor's clock; this one gets quoted in Discord.
    header: t("Valid until (your time)", "Діє до (ваш час)"),
    kind: "dim",
    sort: (code) => code.expiresAt,
    render: expiryText,
  },
  { key: "found", header: t("Found", "Знайдено"), narrow: "hide", sort: (code) => code.discoveredAt, render: (code) => <When iso={code.discoveredAt} /> },
  { key: "players", header: t("Accounts", "Акаунтів"), kind: "num", narrow: "hide", sort: (code) => code.players, render: (code) => num(code.players) },
];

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

  return (
    <div className={id ? "layout with-drawer" : "layout"}>
      <main className="page">
        <div className="page-head">
          <div>
            <h1>{t("Gift codes", "Подарункові коди")}</h1>
            <p>
              {scope.kind === "server"
                ? t(
                    "The game's gift codes, which are the same for everyone, and how many of this server's accounts have the reward from each.",
                    "Подарункові коди гри, однакові для всіх, і скільки акаунтів цього сервера мають нагороду з кожного.",
                  )
                : t(
                    "Codes the bot found itself or got from members, and how many accounts have the reward from each.",
                    "Коди, які бот знайшов сам або отримав від учасників, і скільки акаунтів мають нагороду з кожного.",
                  )}
            </p>
          </div>
        </div>
        <div className="toolbar">
          <input
            className="field"
            type="search"
            placeholder={t("Part of a code", "Частина коду")}
            aria-label={t("Filter codes", "Фільтр кодів")}
            value={filter}
            onChange={(event) => setFilter(event.target.value)}
          />
          <select className="field" aria-label={t("Code state", "Стан коду")} value={state} onChange={(event) => setState(event.target.value)}>
            <option value="">{t("All states", "Усі стани")}</option>
            <option value="active">{t("Valid", "Дійсні")}</option>
            <option value="pending">{t("Redeeming now", "Активуються зараз")}</option>
            <option value="expired">{t("Expired or no longer valid", "Минули або більше не діють")}</option>
          </select>
          <span className="spacer" />
          {data && <span className="count">{plural(rows.length, ["code", "codes"], ["код", "коди", "кодів"])}</span>}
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
  const { data, error, reload } = useApi<CodeDetail>(`${scope.api}/codes/${encodeURIComponent(id)}`);
  // The server tells a member nothing about channels; a manager sees this server's, an owner every one.
  const seesChannels = scope.role !== "member";
  const log = `${scope.base}/redemptions`;
  const code = data?.code.code === id ? data.code : undefined;

  return (
    <Drawer title={id} subtitle={t("Gift code", "Подарунковий код")} onClose={onClose}>
      {error && !code ? (
        <Failure message={error} retry={reload} />
      ) : !code || !data ? (
        <Loading />
      ) : (
        <>
          <dl className="props">
            <dt>{t("Code", "Код")}</dt>
            <dd>
              <CopyId value={code.code} />
            </dd>
            <dt>{t("State", "Стан")}</dt>
            <dd>
              <CodeStatus code={code} reason={data.rejectedReason} />
              {isRejected(code) && (
                <span className="sub">
                  {data.rejectedReason
                    ? t(`The game refuses it for everyone: ${errorLabel(data.rejectedReason)}.`, `Гра відхиляє його для всіх: ${errorLabel(data.rejectedReason)}.`)
                    : t("The game refuses it for everyone.", "Гра відхиляє його для всіх.")}
                </span>
              )}
            </dd>
            {/* On the visitor's clock, with its zone: a date from here gets quoted in Discord. */}
            <dt>{t("Found", "Знайдено")}</dt>
            <dd>{dateTimeZoned(code.discoveredAt)}</dd>
            <dt>{t("Valid until", "Діє до")}</dt>
            <dd>{code.expiresAt && !isRejected(code) ? dateTimeZoned(code.expiresAt) : expiryText(code)}</dd>
            <dt>{t("Auto-redeem", "Автоактивація")}</dt>
            <dd>
              {code.status === "pending"
                ? t("still running", "ще триває")
                : isRejected(code)
                  ? t("stopped: the code no longer works", "зупинена: код більше не діє")
                  : code.completedAt
                    ? t(`finished ${dateTime(code.completedAt)}`, `завершена ${dateTime(code.completedAt)}`)
                    : t("finished", "завершена")}
            </dd>
            <dt>{t("Result", "Результат")}</dt>
            <dd>
              <Result code={code} />
              <span className="sub">
                <Link to={`${log}?code=${encodeURIComponent(code.code)}`}>{t("Full log", "Увесь журнал")}</Link>
                {" · "}
                <Link to={`${log}?code=${encodeURIComponent(code.code)}&mine=1`}>{t("Your accounts", "Ваші акаунти")}</Link>
              </span>
            </dd>
          </dl>

          {code.players > 0 && (
            <>
              <h3>{t(`Accounts without the reward (${num(code.failed)})`, `Акаунти без нагороди (${num(code.failed)})`)}</h3>
              {code.failed === 0 ? (
                <p className="empty-line">{t("Every account tried has the reward.", "Усі акаунти, для яких пробували код, мають нагороду.")}</p>
              ) : (
                <Reasons code={code.code} errors={data.errors} failed={code.failed} log={log} />
              )}
            </>
          )}

          {scope.kind === "server" && scope.role !== "member" && <Rerun
              code={code.code}
              onChanged={() => {
                reload();
                onChanged();
              }}
            />}

          {seesChannels && (
            <>
              <h3>{t(`Posted in Discord (${num(data.announcements.length)})`, `Опубліковано в Discord (${num(data.announcements.length)})`)}</h3>
              {data.announcements.length === 0 ? (
                <p className="empty-line">
                  {scope.kind === "server"
                    ? t("The bot posted no announcement about this code in this server.", "На цьому сервері бот не публікував оголошень про цей код.")
                    : t("The bot posted no announcements about this code.", "Бот не публікував оголошень про цей код.")}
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
 * attempts; the attempts themselves (retries and re-runs) are said apart.
 */
function Result({ code }: { code: CodeRow }) {
  if (code.players === 0) return <>{t("No account has been tried yet.", "Ще не пробували для жодного акаунта.")}</>;
  const have = done(code);
  return (
    <>
      {t(
        `${num(have)} of ${accounts(code.players, true)} have the reward (${percent(have, code.players)}): ${num(code.ok)} redeemed by the bot, ${num(code.already)} already had it, ${num(code.failed)} failed.`,
        `${num(have)} з ${accounts(code.players, true)} мають нагороду (${percent(have, code.players)}): ${num(code.ok)} активував бот, ${num(code.already)} вже мали, ${num(code.failed)} невдало.`,
      )}
      <span className="sub">
        {t(
          `${plural(code.attempts, ["attempt", "attempts"], ["спроба", "спроби", "спроб"])} in all, retries and re-runs included.`,
          `Усього ${plural(code.attempts, ["attempt", "attempts"], ["спроба", "спроби", "спроб"])}, разом із повторами.`,
        )}
      </span>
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
            <span className="sub">{group.hint}</span>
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
                {entry.sample && <div className="detail">{entry.sample}</div>}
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
/** "6 Dec 2026, 14:32 (in 40 minutes)". */
const moment = (iso: string): string => `${dateTime(iso)} (${relative(iso)})`;

/**
 * Running a code the bot already has once more for this server: a manager's /giftadmin
 * redeem (docs/web-api.md, "Running a code again"). The bot only puts the code back in its
 * queue; the redemptions themselves show up in the log afterwards.
 */
function Rerun({ code, onChanged }: { code: string; onChanged: () => void }) {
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
  const redeeming = data?.status === "pending";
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
        {run.failure.code === "lost"
          ? `${run.failure.message ?? ""} ${t("The state above is read again: it says whether the code is being redeemed now.", "Стан вище прочитано наново: він показує, чи код зараз активується.")}`
          : failureText(run.failure, {
              unknown_code: t("The bot doesn't have this code any more: it was removed meanwhile.", "Бот уже не має цього коду: його тим часом вилучили."),
              timeout: t(
                "The bot didn't finish in time, so it is not known whether the code was put back in the queue. The state above is read again: if it says the code is being redeemed, the run started.",
                "Бот не встиг завершити, тож невідомо, чи код повернуто в чергу. Стан вище прочитано наново: якщо там сказано, що код активується, запуск почався.",
              ),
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

  return (
    <>
      <h3>{t("Run again for this server", "Запустити ще раз для цього сервера")}</h3>
      <div className="manage rerun">
        <p className="form-hint">
          {owner
            ? t(
                "Runs the code once more for the switched-on accounts that don't have it yet. As the bot's owner you are not limited to once an hour, and your run covers the accounts of every server.",
                "Запускає код ще раз для ввімкнених акаунтів, які його ще не мають. Як власник бота ви не обмежені одним разом на годину, і ваш запуск охоплює акаунти всіх серверів.",
              )
            : t(
                "Runs the code once more for this server's switched-on accounts that don't have it yet, and posts the summary in the server's gift-code channel. Possible once an hour for a code.",
                "Запускає код ще раз для ввімкнених акаунтів цього сервера, які його ще не мають, і публікує підсумок у каналі подарункових кодів сервера. Можна раз на годину для одного коду.",
              )}
        </p>
        {error && !data ? (
          <span className="form-error">
            {error}{" "}
            <button type="button" className="link-button" onClick={reload}>
              {t("Try again", "Спробувати ще раз")}
            </button>
          </span>
        ) : !data ? (
          <span className="form-hint">{t("Reading the state…", "Читаю стан…")}</span>
        ) : (
          <dl className="props">
            <dt>{t("Last run by a manager", "Останній запуск менеджером")}</dt>
            <dd>{data.lastRerunAt ? moment(data.lastRerunAt) : <span className="dim">{t("never", "ніколи")}</span>}</dd>
            <dt>{t("Next run", "Наступний запуск")}</dt>
            <dd>
              {data.status === "rejected"
                ? t("not possible: the game no longer accepts this code", "неможливий: гра більше не приймає цей код")
                : data.expired
                ? t("not possible: the code has expired", "неможливий: термін дії коду минув")
                : data.nextRerunAt
                  ? t(`possible from ${moment(data.nextRerunAt)}`, `можливий з ${moment(data.nextRerunAt)}`)
                  : redeeming
                    ? t("after the bot finishes redeeming this code", "після того, як бот завершить активацію цього коду")
                    : data.canRerun
                      ? t("possible now", "можливий зараз")
                      : t("not possible now", "зараз неможливий")}
              {redeeming && <span className="sub">{t("The bot is redeeming this code right now.", "Бот саме зараз активує цей код.")}</span>}
            </dd>
          </dl>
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
          {t("The results appear in the", "Результати з'являються в")} <Link to={log}>{t("redemption log", "журналі активацій")}</Link>
          {result.summaryChannelId
            ? t(`, and the summary goes to ${channel ? channelLabel(channel) : "the gift-code channel"} in Discord.`, `, а підсумок буде в ${channel ? channelLabel(channel) : "каналі подарункових кодів"} у Discord.`)
            : t(". No gift-code channel is set for this server, so no summary is posted in Discord.", ". Для цього сервера не задано канал подарункових кодів, тож підсумку в Discord не буде.")}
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
        <p>{t("The bot is working through this code right now, so a second run was not started. Wait until it finishes; the results are in the redemption log.", "Бот саме зараз опрацьовує цей код, тож другий запуск не почато. Дочекайтеся завершення; результати є в журналі активацій.")}</p>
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
