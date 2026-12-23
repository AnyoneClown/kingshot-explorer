import { Link } from "react-router";

import type { ServerOverview, ServerSetup } from "../types";
import { useApi } from "../api";
import { Failure, Loading } from "../components/bits";
import { num } from "../format";
import { t } from "../i18n";
import { serverLabel, useRoleCheck, useScope } from "../me";
import { CodesByDay, CodesNow, Count, Ledger, Today } from "./home";

/** From how many places left on the list the overview says so. */
const FEW_PLACES = 50;

/** One server as its people see it: the codes that work, the kingdom's day, whose accounts get them. */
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
  const member = scope.role === "member";
  const mayAdd = !member || limits.maxOwned > 0;
  const placesLeft = limits.serverLimit === null ? null : Math.max(limits.serverLimit - totals.limitUsed, 0);

  return (
    <>
      {data.setup && <SetupNote setup={data.setup} />}
      <div className="home">
        <div className="home-main">
          <CodesNow codes={data.recentCodes} active={data.totals.codesActive} base={scope.base} />
          <CodesByDay totals={totals} days={data.redemptionsByDay} />
        </div>
        <div className="home-side">
          <Today api={scope.api} base={scope.base} />
          <section aria-labelledby="home-accounts">
            <div className="section-head">
              <h2 id="home-accounts">{t("Accounts", "Акаунти")}</h2>
              {mayAdd && <Link to={`${scope.base}/players?add=1`}>{t("Add", "Додати")}</Link>}
            </div>
            {totals.players === 0 ? (
              <p className="empty-line">
                {mayAdd
                  ? t(
                      "Nobody is on the list yet. Add an account by its Governor ID and the bot redeems every new code for it.",
                      "У списку ще нікого немає. Додайте акаунт за ID правителя, і бот активуватиме для нього кожен новий код.",
                    )
                  : t("Nobody is on the list yet. Only the server's managers add accounts here.", "У списку ще нікого немає. Акаунти тут додають лише менеджери сервера.")}
              </p>
            ) : (
              <Ledger>
                <Count
                  to={`${scope.base}/players`}
                  label={t("On this server's list", "У списку сервера")}
                  figure={totals.players}
                  note={totals.playersEnabled < totals.players && t(`codes are off for ${num(totals.players - totals.playersEnabled)}`, `без кодів: ${num(totals.players - totals.playersEnabled)}`)}
                />
                {totals.myPlayers > 0 && (
                  <Count
                    to={`${scope.base}/players?mine=true`}
                    label={t("Added by you", "Додали ви")}
                    figure={totals.myPlayers}
                    // The limit counts every server's accounts, so it is said apart from this server's number.
                    note={member && limits.maxOwned > 0 && t(`${num(totals.myOwned)} of ${num(limits.maxOwned)} over all servers`, `на всіх серверах: ${num(totals.myOwned)}, ліміт ${num(limits.maxOwned)}`)}
                  />
                )}
                {/* Room on the list is worth a line only once it is running out. */}
                {placesLeft !== null && placesLeft <= FEW_PLACES && <Count to={`${scope.base}/players`} label={t("Places left", "Вільних місць")} figure={placesLeft} />}
              </Ledger>
            )}
          </section>
        </div>
      </div>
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
    !setup.giftCodeChannel && t("code summaries", "підсумки кодів"),
    !setup.calendarChannel && t("the event calendar", "календар подій"),
  ].filter((what): what is string => Boolean(what));
  if (missing.length === 0) return null;
  const what = missing.join(t(" and ", " і "));
  return (
    <p className="notice setup-note" role="status">
      <span>{t(`The bot has nowhere to post ${what}.`, `Боту нікуди публікувати ${what}.`)}</span>
      <Link to={`${scope.base}/settings`}>{missing.length > 1 ? t("Choose channels", "Обрати канали") : t("Choose a channel", "Обрати канал")}</Link>
    </p>
  );
}
