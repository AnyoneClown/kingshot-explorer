import { Link } from "react-router";

import type { Overview } from "../types";
import { useApi } from "../api";
import { Failure, Loading, Ratio, When } from "../components/bits";
import { CommandBars, DailyRedemptions, RedemptionLegend } from "../components/charts";
import { CodeStatus, reminderSchedule } from "../components/domain";
import { num, percent, plural } from "../format";
import { useIsAdmin } from "../me";

export function OverviewPage() {
  const { data, error, reload } = useApi<Overview>("/overview");
  const admin = useIsAdmin();

  return (
    <main className="page">
      <div className="page-head">
        <div>
          <h1>Огляд</h1>
          <p>
            {admin
              ? "Що бот зробив за останній місяць і що зараз потребує уваги."
              : "Подарункові коди KingShot: що бот знайшов і кому активував за останній місяць."}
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
          <Fact to="/users" label="Користувачі" figure={totals.users} note={`${num(totals.usersActive7d ?? 0)} були цього тижня`} />
        )}
        {totals.guilds !== null && <Fact to="/servers" label="Сервери" figure={totals.guilds} note="з налаштуваннями бота" />}
        <Fact
          to="/players"
          label="Гравці у списку"
          figure={totals.players}
          note={`${num(totals.playersEnabled)} отримують коди`}
        />
        <Fact
          to="/codes"
          label="Подарункові коди"
          figure={totals.codes}
          note={totals.codesPending > 0 ? `${num(totals.codesPending)} зараз активується` : `${num(totals.codesActive)} ще дійсні`}
        />
        {totals.remindersActive !== null ? (
          <Fact
            to="/reminders"
            label="Активні нагадування"
            figure={totals.remindersActive}
            note={
              (totals.remindersFailing ?? 0) > 0
                ? `${num(totals.remindersFailing ?? 0)} з помилкою`
                : totals.remindersActive > 0
                  ? "усі працюють"
                  : "активних зараз немає"
            }
          />
        ) : (
          <Fact
            to="/redemptions"
            label="Активації за 30 днів"
            figure={totals.redemptions30d}
            note={`${percent(totals.redemptionsOk30d, totals.redemptions30d)} успішні`}
          />
        )}
      </dl>

      {data.failingReminders.length > 0 && (
        <div className="notice" role="status">
          <div>
            <strong>{plural(data.failingReminders.length, "нагадування", "нагадування", "нагадувань")} не надсилається.</strong>{" "}
            {data.failingReminders.map((reminder) => (
              <span key={reminder.id}>
                «{reminder.message.slice(0, 60)}» ({reminderSchedule(reminder)}): {reminder.lastError}.{" "}
              </span>
            ))}
            <Link to="/reminders">Відкрити нагадування</Link>
          </div>
        </div>
      )}

      <section className="section panel">
        <div className="chart-head">
          <div>
            <h2>Активації кодів за 30 днів</h2>
            <p>
              {num(totals.redemptions30d)} спроб, {percent(totals.redemptionsOk30d, totals.redemptions30d)} успішні,{" "}
              {num(failed30d)} невдалих. Дні за UTC.
            </p>
          </div>
          <RedemptionLegend />
        </div>
        <DailyRedemptions data={data.redemptionsByDay} />
      </section>

      <div className="columns">
        <section className="section">
          <div className="section-head">
            <h2>Останні коди</h2>
            <Link to="/codes">Усі коди</Link>
          </div>
          <ul className="rows">
            {data.recentCodes.map((code) => (
              <li key={code.code}>
                <div className="grow">
                  <Link className="primary" to={`/codes/${encodeURIComponent(code.code)}`}>
                    {code.code}
                  </Link>
                  <span className="sub">
                    знайдено <When iso={code.discoveredAt} />
                  </span>
                </div>
                <CodeStatus code={code} />
                <div className="right">
                  <Ratio ok={code.ok} failed={code.failed} />
                  <div style={{ marginTop: 4 }}>
                    {num(code.ok)} з {num(code.ok + code.failed)}
                  </div>
                </div>
              </li>
            ))}
          </ul>
        </section>

        {admin && (
          <section className="section">
            <div className="section-head">
              <h2>Команди за 30 днів</h2>
            </div>
            {data.commands.length > 0 ? (
              <CommandBars commands={data.commands} />
            ) : (
              <p className="count">За цей час командами не користувалися.</p>
            )}
          </section>
        )}

        {admin && (
          <section className="section">
            <div className="section-head">
              <h2>Нещодавно були в боті</h2>
              <Link to="/users">Усі користувачі</Link>
            </div>
            <ul className="rows">
              {data.recentUsers.map((user) => (
                <li key={user.id}>
                  <div className="grow">
                    <Link className="primary" to={`/users/${user.id}`}>
                      {user.displayName ?? user.username}
                    </Link>
                    <span className="sub">@{user.username}</span>
                  </div>
                  <div className="right">
                    <When iso={user.lastSeen} />
                    <div>{plural(user.players, "гравець", "гравці", "гравців")}</div>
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
