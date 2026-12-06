import { Link } from "react-router";

import type { ServerOverview } from "../types";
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
      </div>
      {error && !data ? <Failure message={error} retry={reload} /> : !data ? <Loading lines={9} /> : <Content data={data} />}
    </main>
  );
}

function Content({ data }: { data: ServerOverview }) {
  const scope = useScope();
  const { totals, limits } = data;
  const failed30d = totals.redemptions30d - totals.redemptionsOk30d;
  const member = scope.role === "member";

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
          to={`${scope.base}/players?mine=true`}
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
          label={t("Redemptions in 30 days", "Активації за 30 днів")}
          figure={totals.redemptions30d}
          note={t(`${percent(totals.redemptionsOk30d, totals.redemptions30d)} successful`, `${percent(totals.redemptionsOk30d, totals.redemptions30d)} успішні`)}
        />
      </dl>

      {totals.players === 0 ? (
        <section className="section panel">
          <Empty
            title={t("No accounts on this server's list yet", "У списку цього сервера ще немає акаунтів")}
            actions={
              <Link className="button primary" to={`${scope.base}/players?add=1`}>
                {t("Add accounts", "Додати акаунти")}
              </Link>
            }
          >
            {t(
              "Add a KingShot account by its player ID and the bot will redeem every new gift code for it.",
              "Додайте акаунт KingShot за ID гравця, і бот активуватиме для нього кожен новий подарунковий код.",
            )}
          </Empty>
        </section>
      ) : (
        <section className="section panel">
          <div className="chart-head">
            <div>
              <h2>{t("Code redemptions in 30 days", "Активації кодів за 30 днів")}</h2>
              <p>
                {t(
                  `${num(totals.redemptions30d)} attempts for this server's accounts, ${percent(totals.redemptionsOk30d, totals.redemptions30d)} successful, ${num(failed30d)} failed. Days are in UTC.`,
                  `${num(totals.redemptions30d)} спроб для акаунтів цього сервера, ${percent(totals.redemptionsOk30d, totals.redemptions30d)} успішні, ${num(failed30d)} невдалих. Дні за UTC.`,
                )}
              </p>
            </div>
            <RedemptionLegend />
          </div>
          <DailyRedemptions data={data.redemptionsByDay} />
        </section>
      )}

      <div className="columns">
        <LatestCodes codes={data.recentCodes} base={scope.base} />
        <section className="section">
          <div className="section-head">
            <h2>{t("Your accounts here", "Ваші акаунти тут")}</h2>
            <Link to={`${scope.base}/players?add=1`}>{t("Add accounts", "Додати акаунти")}</Link>
          </div>
          <p className="count">
            {totals.myPlayers === 0
              ? t("You haven't added an account in this server.", "На цьому сервері ви ще не додали жодного акаунта.")
              : t(
                  `You added ${plural(totals.myPlayers, ["account", "accounts"], ["акаунт", "акаунти", "акаунтів"])} of this server's ${num(totals.players)}.`,
                  `Ви додали ${plural(totals.myPlayers, ["account", "accounts"], ["акаунт", "акаунти", "акаунтів"])} із ${num(totals.players)} на цьому сервері.`,
                )}{" "}
            {member
              ? t("You can switch off or remove the ones you added.", "Ті, що додали ви, можна вимкнути або вилучити.")
              : t("You can switch off or remove any account of this server.", "Ви можете вимкнути або вилучити будь-який акаунт цього сервера.")}
          </p>
          <p className="link-row">
            <Link to={`${scope.base}/players?mine=true`}>{t("Mine in this server", "Мої на цьому сервері")}</Link>
            <Link to="/me/players">{t("All my accounts", "Усі мої акаунти")}</Link>
          </p>
        </section>
      </div>
    </>
  );
}
