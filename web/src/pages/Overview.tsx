import { Link } from "react-router";

import type { Overview } from "../types";
import { useApi } from "../api";
import { Avatar, Failure, Loading, Named, Ratio, When } from "../components/bits";
import { CommandBars, DailyRedemptions, RedemptionLegend } from "../components/charts";
import { CodeStatus, reminderSchedule } from "../components/domain";
import { num, percent, plural } from "../format";
import { t } from "../i18n";
import { useIsAdmin } from "../me";

export function OverviewPage() {
  const { data, error, reload } = useApi<Overview>("/overview");
  const admin = useIsAdmin();

  return (
    <main className="page">
      <div className="page-head">
        <div>
          <h1>{t("Overview", "Огляд")}</h1>
          <p>
            {admin
              ? t(
                "What the bot did over the last month and what needs attention now.",
                "Що бот зробив за останній місяць і що зараз потребує уваги.",
              )
              : t(
                "KingShot gift codes: what the bot found and redeemed over the last month.",
                "Подарункові коди KingShot: що бот знайшов і кому активував за останній місяць.",
              )}
          </p>
        </div>
      </div>
      {error && !data ? <Failure message={error} retry={reload} /> : !data ? <Loading lines={9} /> : <Content data={data} />}
    </main>
  );
}

function Content({ data }: { data: Overview }) {
  const { totals } = data;
  const admin = useIsAdmin();
  const failed30d = totals.redemptions30d - totals.redemptionsOk30d;

  return (
    <>
      <dl className="facts">
        {totals.users !== null && (
          <Fact to="/users" label={t("Users", "Користувачі")} figure={totals.users} note={t(`${num(totals.usersActive7d ?? 0)} active this week`, `${num(totals.usersActive7d ?? 0)} були цього тижня`)} />
        )}
        {totals.guilds !== null && <Fact to="/servers" label={t("Servers", "Сервери")} figure={totals.guilds} note={t("with bot settings", "з налаштуваннями бота")} />}
        <Fact
          to="/players"
          label={t("Players on the list", "Гравці у списку")}
          figure={totals.players}
          note={t(`${num(totals.playersEnabled)} get codes`, `${num(totals.playersEnabled)} отримують коди`)}
        />
        <Fact
          to="/codes"
          label={t("Gift codes", "Подарункові коди")}
          figure={totals.codes}
          note={
            totals.codesPending > 0
              ? t(`${num(totals.codesPending)} being redeemed now`, `${num(totals.codesPending)} зараз активується`)
              : t(`${num(totals.codesActive)} still valid`, `${num(totals.codesActive)} ще дійсні`)
          }
        />
        {totals.remindersActive !== null ? (
          <Fact
            to="/reminders"
            label={t("Active reminders", "Активні нагадування")}
            figure={totals.remindersActive}
            note={
              (totals.remindersFailing ?? 0) > 0
                ? t(`${num(totals.remindersFailing ?? 0)} failing`, `${num(totals.remindersFailing ?? 0)} з помилкою`)
                : totals.remindersActive > 0
                  ? t("all running", "усі працюють")
                  : t("none active now", "активних зараз немає")
            }
          />
        ) : (
          <Fact
            to="/redemptions"
            label={t("Redemptions in 30 days", "Активації за 30 днів")}
            figure={totals.redemptions30d}
            note={t(`${percent(totals.redemptionsOk30d, totals.redemptions30d)} successful`, `${percent(totals.redemptionsOk30d, totals.redemptions30d)} успішні`)}
          />
        )}
      </dl>

      {data.failingReminders.length > 0 && (
        <div className="notice" role="status">
          <div>
            <strong>
              {plural(
                data.failingReminders.length,
                ["reminder is not being sent.", "reminders are not being sent."],
                ["нагадування не надсилається.", "нагадування не надсилаються.", "нагадувань не надсилається."],
              )}
            </strong>{" "}
            {data.failingReminders.map((reminder) => (
              <span key={reminder.id}>
                {t("“", "«")}
                {reminder.message.slice(0, 60)}
                {t("”", "»")} ({reminderSchedule(reminder)}): {reminder.lastError}.{" "}
              </span>
            ))}
            <Link to="/reminders">{t("Open reminders", "Відкрити нагадування")}</Link>
          </div>
        </div>
      )}

      <section className="section panel">
        <div className="chart-head">
          <div>
            <h2>{t("Code redemptions in 30 days", "Активації кодів за 30 днів")}</h2>
            <p>
              {t(
                `${num(totals.redemptions30d)} attempts, ${percent(totals.redemptionsOk30d, totals.redemptions30d)} successful, ${num(failed30d)} failed. Days are in UTC.`,
                `${num(totals.redemptions30d)} спроб, ${percent(totals.redemptionsOk30d, totals.redemptions30d)} успішні, ${num(failed30d)} невдалих. Дні за UTC.`,
              )}
            </p>
          </div>
          <RedemptionLegend />
        </div>
        <DailyRedemptions data={data.redemptionsByDay} />
      </section>

      <div className="columns">
        <section className="section">
          <div className="section-head">
            <h2>{t("Latest codes", "Останні коди")}</h2>
            <Link to="/codes">{t("All codes", "Усі коди")}</Link>
          </div>
          <ul className="rows">
            {data.recentCodes.map((code) => (
              <li key={code.code}>
                <div className="grow">
                  <Link className="primary" to={`/codes/${encodeURIComponent(code.code)}`}>
                    {code.code}
                  </Link>
                  <span className="sub">
                    {t("found", "знайдено")} <When iso={code.discoveredAt} />
                  </span>
                </div>
                <CodeStatus code={code} />
                <div className="right">
                  <Ratio ok={code.ok} failed={code.failed} />
                  <div style={{ marginTop: 4 }}>
                    {num(code.ok)} {t("of", "з")} {num(code.ok + code.failed)}
                  </div>
                </div>
              </li>
            ))}
          </ul>
        </section>

        {admin && (
          <section className="section">
            <div className="section-head">
              <h2>{t("Commands in 30 days", "Команди за 30 днів")}</h2>
            </div>
            {data.commands.length > 0 ? (
              <CommandBars commands={data.commands} />
            ) : (
              <p className="count">{t("No commands were used in this time.", "За цей час командами не користувалися.")}</p>
            )}
          </section>
        )}

        {admin && (
          <section className="section">
            <div className="section-head">
              <h2>{t("Recently active in the bot", "Нещодавно були в боті")}</h2>
              <Link to="/users">{t("All users", "Усі користувачі")}</Link>
            </div>
            <ul className="rows">
              {data.recentUsers.map((user) => (
                <li key={user.id}>
                  <div className="grow">
                    <Named picture={<Avatar src={user.avatar} name={user.displayName ?? user.username} />}>
                      <Link className="primary" to={`/users/${user.id}`}>
                        {user.displayName ?? user.username}
                      </Link>
                      <span className="sub">@{user.username}</span>
                    </Named>
                  </div>
                  <div className="right">
                    <When iso={user.lastSeen} />
                    <div>{plural(user.players, ["player", "players"], ["гравець", "гравці", "гравців"])}</div>
                  </div>
                </li>
              ))}
            </ul>
          </section>
        )}
      </div>
    </>
  );
}

function Fact({ to, label, figure, note }: { to: string; label: string; figure: number; note: string }) {
  return (
    <Link to={to}>
      <dt>{label}</dt>
      <dd>
        <span className="figure">{num(figure)}</span>
        <span className="note">{note}</span>
      </dd>
    </Link>
  );
}
