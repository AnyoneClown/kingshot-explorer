import { Link } from "react-router";

import type { ServerOverview, ServerSetup } from "../types";
import { useApi } from "../api";
import { Empty, Failure, Loading } from "../components/bits";
import { DailyRedemptions, RedemptionLegend } from "../components/charts";
import { num, percent, plural } from "../format";
import { t } from "../i18n";
import { serverLabel, useRoleCheck, useScope } from "../me";
import { Fact, LatestCodes } from "./Overview";

/** One server as its people see it: its accounts, the limits and what was redeemed for them. */
export function ServerOverviewPage() {
  const scope = useScope();
  const { data, error, reload } = useApi<ServerOverview>(`${scope.api}/overview`);
  useRoleCheck(data?.server.role);
  const name = scope.server ? serverLabel(scope.server) : "";
  const member = scope.role === "member";
  // Most members come here to add their own account: the first step is at the top of the page
  // (a phone stacks everything else above the old link). Not where members can't add at all.
  const firstStep = data !== undefined && data.totals.myPlayers === 0 && (!member || data.limits.maxOwned > 0);

  return (
    <main className="page">
      <div className="page-head">
        <div>
          <h1>{name}</h1>
          <p>
            {t(
              "The gift-code accounts added in this Discord server and what the bot redeemed for them over the last month.",
              "Ігрові акаунти, додані на цьому Discord-сервері, і що бот активував для них за останній місяць.",
            )}
          </p>
        </div>
        {firstStep && (
          <div className="page-actions">
            <Link className="button primary" to={`${scope.base}/players?add=1`}>
              {member ? t("Add my account", "Додати мій акаунт") : t("Add accounts", "Додати акаунти")}
            </Link>
          </div>
        )}
      </div>
      {error && !data ? <Failure message={error} retry={reload} /> : !data ? <Loading lines={9} /> : <Content data={data} />}
    </main>
  );
}

function Content({ data }: { data: ServerOverview }) {
  const scope = useScope();
  const { totals, limits } = data;
  // Accounts per code, each with its best outcome: "already had it" has the reward, never a failure.
  const have = totals.redemptionsOk30d + totals.redemptionsAlready30d;
  const failed30d = totals.redemptions30d - have;
  const member = scope.role === "member";
  const mayAdd = !member || limits.maxOwned > 0;
  const atLimit = member && limits.maxOwned > 0 && totals.myOwned >= limits.maxOwned;
  const accounts = (count: number) => plural(count, ["account", "accounts"], ["акаунт", "акаунти", "акаунтів"]);

  return (
    <>
      <dl className="facts">
        <Fact
          to={`${scope.base}/players`}
          label={t("Players on the list", "Гравці у списку")}
          figure={totals.players}
          note={t(`${num(totals.playersEnabled)} get codes`, `${num(totals.playersEnabled)} отримують коди`)}
        />
        <Fact
          // With none added yet, the filter would show an empty list: the tile opens the dialog instead.
          to={totals.myPlayers === 0 && mayAdd ? `${scope.base}/players?add=1` : `${scope.base}/players?mine=true`}
          label={t("Added by you", "Додали ви")}
          figure={totals.myPlayers}
          note={
            !member
              ? t("no personal limit", "без особистого ліміту")
              : limits.maxOwned === 0
                ? t("members can't add accounts", "учасники не можуть додавати")
                : t(`${num(totals.myOwned)} of ${num(limits.maxOwned)} over all servers`, `${num(totals.myOwned)} з ${num(limits.maxOwned)} на всіх серверах`)
          }
        />
        {limits.serverLimit !== null && (
          <Fact
            to={`${scope.base}/players`}
            label={t("Added by members", "Додали учасники")}
            figure={totals.limitUsed}
            note={t(`the server's limit is ${num(limits.serverLimit)}`, `ліміт сервера: ${num(limits.serverLimit)}`)}
          />
        )}
        <Fact
          to={`${scope.base}/codes`}
          label={t("Gift codes", "Подарункові коди")}
          figure={totals.codes}
          note={
            totals.codesPending > 0
              ? t(`${num(totals.codesPending)} being redeemed now`, `${num(totals.codesPending)} зараз активується`)
              : t(`${num(totals.codesActive)} still valid`, `${num(totals.codesActive)} ще дійсні`)
          }
        />
        <Fact
          to={`${scope.base}/redemptions`}
          label={t("Code results in 30 days", "Результати кодів за 30 днів")}
          figure={totals.redemptions30d}
          note={t(`${percent(have, totals.redemptions30d)} have it`, `${percent(have, totals.redemptions30d)} мають нагороду`)}
        />
      </dl>

      {data.setup && <SetupNote setup={data.setup} />}

      {totals.players === 0 ? (
        // Nothing to show for the codes yet: every recent one would be an empty "0 of 0" bar.
        <section className="section panel">
          <Empty
            title={t("No accounts on this server's list yet", "У списку цього сервера ще немає акаунтів")}
            actions={
              mayAdd && (
                <Link className="button primary" to={`${scope.base}/players?add=1`}>
                  {t("Add accounts", "Додати акаунти")}
                </Link>
              )
            }
          >
            {mayAdd
              ? t(
                  "Add a KingShot account by its Governor ID and the bot will redeem every new gift code for it.",
                  "Додайте акаунт KingShot за ID правителя, і бот активуватиме для нього кожен новий подарунковий код.",
                )
              : t(
                  "On this bot members can't add accounts themselves. Ask a manager of the server to add yours.",
                  "На цьому боті учасники не можуть самі додавати акаунти. Попросіть менеджера сервера додати ваш.",
                )}
          </Empty>
        </section>
      ) : (
        <>
          <section className="section panel">
            <div className="chart-head">
              <div>
                <h2>{t("Code redemptions in 30 days", "Активації кодів за 30 днів")}</h2>
                <p>
                  {t(
                    `${num(totals.redemptions30d)} account results for this server's accounts, one per account and code: ${num(totals.redemptionsOk30d)} redeemed, ${num(totals.redemptionsAlready30d)} already had it, ${num(failed30d)} failed. Days are in UTC.`,
                    `${num(totals.redemptions30d)} результатів для акаунтів цього сервера, по одному на акаунт і код: ${num(totals.redemptionsOk30d)} активовано, ${num(totals.redemptionsAlready30d)} вже мали, ${num(failed30d)} не вдалося. Дні за UTC.`,
                  )}
                </p>
              </div>
              <RedemptionLegend />
            </div>
            <DailyRedemptions data={data.redemptionsByDay} />
          </section>

          <div className="columns">
            <LatestCodes codes={data.recentCodes} base={scope.base} />
            <section className="section">
              <div className="section-head">
                <h2>{t("Your accounts here", "Ваші акаунти тут")}</h2>
                {mayAdd && (
                  <span>
                    <Link to={`${scope.base}/players?add=1`}>{t("Add accounts", "Додати акаунти")}</Link>
                    {/* At the limit the dialog says what to do; the count says why before it opens. */}
                    {atLimit && (
                      <span className="dim">
                        {" "}
                        {t(`(${num(totals.myOwned)} of ${num(limits.maxOwned)} used)`, `(використано ${num(totals.myOwned)} з ${num(limits.maxOwned)})`)}
                      </span>
                    )}
                  </span>
                )}
              </div>
              <p className="count">
                {totals.myPlayers === 0
                  ? t("You haven't added an account in this server.", "На цьому сервері ви ще не додали жодного акаунта.")
                  : t(
                      `You added ${accounts(totals.myPlayers)} of this server's ${num(totals.players)}.`,
                      `Ви додали ${accounts(totals.myPlayers)} із ${num(totals.players)} на цьому сервері.`,
                    )}{" "}
                {member
                  ? t("You can switch off or remove the ones you added.", "Ті, що додали ви, можна вимкнути або вилучити.")
                  : t("You can switch off or remove any account of this server.", "Ви можете вимкнути або вилучити будь-який акаунт цього сервера.")}
              </p>
              <p className="link-row">
                <Link to={`${scope.base}/players?mine=true`}>{t("Mine in this server", "Мої на цьому сервері")}</Link>
                {totals.myPlayers > 0 && <Link to={`${scope.base}/redemptions?mine=1`}>{t("Their codes", "Їхні коди")}</Link>}
                <Link to="/me/players">{t("All my accounts", "Усі мої акаунти")}</Link>
              </p>
            </section>
          </div>
        </>
      )}
    </>
  );
}

/**
 * For the server's managers: what the bot waits for in the settings, only what is missing. The
 * kingdom is not here: every page that needs it (calendar, KvK, rankings) asks for it itself.
 */
function SetupNote({ setup }: { setup: ServerSetup }) {
  const scope = useScope();
  const missing = [
    !setup.giftCodeChannel &&
      t("No gift-code channel: the bot posts no code summaries and no gift-code panel.", "Немає каналу подарункових кодів: бот не публікує підсумків кодів і панелі подарункових кодів."),
    !setup.calendarChannel && t("No calendar channel: there is no daily calendar post.", "Немає каналу календаря: щоденного допису календаря немає."),
  ].filter((line): line is string => Boolean(line));
  if (missing.length === 0) return null;
  return (
    <div className="notice setup-note" role="status">
      <div>
        <strong>{t("The bot's setup in this server isn't finished.", "Налаштування бота на цьому сервері не завершено.")}</strong>
        <ul>
          {missing.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
        <Link to={`${scope.base}/settings`}>{t("Open the settings", "Відкрити налаштування")}</Link>
      </div>
    </div>
  );
}
