import { useState } from "react";
import { Link } from "react-router";

import type { CodeRow, Overview, PublicSignupSettings } from "../types";
import { send, useApi } from "../api";
import { Switch, useToast } from "../components/ui";
import { Avatar, Failure, Loading, Named, Ratio, When } from "../components/bits";
import { CommandBars, DailyRedemptions, RedemptionLegend } from "../components/charts";
import { CodeStatus, reminderSchedule } from "../components/domain";
import { num, percent, plural } from "../format";
import { t } from "../i18n";

export function OverviewPage() {
  const { data, error, reload } = useApi<Overview>("/overview");

  return (
    <main className="page">
      <div className="page-head">
        <div>
          <h1>{t("Overview", "Огляд")}</h1>
          <p>
            {t(
              "Every server at once: what the bot did over the last month and what needs attention now.",
              "Усі сервери разом: що бот зробив за останній місяць і що зараз потребує уваги.",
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

      <PublicSignupPanel />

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
        <LatestCodes codes={data.recentCodes} base="" />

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
      </div>
    </>
  );
}

/**
 * The public sign-up (docs/web.md): anyone signed in with Discord adds their own accounts
 * without a server. The owners close it to new accounts, or pause the codes of all of them.
 */
function PublicSignupPanel() {
  const { data, error, reload } = useApi<PublicSignupSettings>("/public-signup");
  const [saving, setSaving] = useState<"open" | "redeem">();
  const [shown, setShown] = useState<PublicSignupSettings>();
  const toast = useToast();
  const state = shown ?? data;

  const flip = (key: "open" | "redeem", on: boolean) => {
    setSaving(key);
    send<PublicSignupSettings>("PUT", "/public-signup", { [key]: on })
      .then((next) => {
        setShown(next);
        if (key === "open") {
          toast.good(
            on
              ? t("The sign-up without a server is open: anyone can add their own accounts.", "Реєстрацію без сервера відкрито: будь-хто може додати свої акаунти.")
              : t("The sign-up without a server is closed: nobody new can add accounts. Those already added keep getting codes.", "Реєстрацію без сервера закрито: ніхто новий не може додавати акаунти. Уже додані й далі отримують коди."),
          );
        } else {
          toast.good(
            on
              ? t("Codes are on again for accounts added without a server. The bot is redeeming the active codes for them.", "Коди для акаунтів без сервера знову ввімкнено. Бот уже активує для них чинні коди.")
              : t("Codes are paused for every account added without a server, from the next code on.", "Коди призупинено для всіх акаунтів, доданих без сервера, починаючи з наступного коду."),
          );
        }
      })
      .catch((problem: unknown) => toast.bad(problem instanceof Error ? problem.message : String(problem)))
      .finally(() => setSaving(undefined));
  };

  return (
    <section className="section panel">
      <div className="section-head">
        <h2>{t("Sign-up without a server", "Реєстрація без сервера")}</h2>
        <Link to="/players?server=public">{t("Its accounts", "Її акаунти")}</Link>
      </div>
      {error && !state ? (
        <Failure message={error} retry={reload} />
      ) : !state ? (
        <Loading lines={3} />
      ) : (
        <>
          <p>
            {t(
              `Anyone who signs in with Discord can add up to ${num(state.maxAccounts)} of their own accounts, with no server: a Discord account at least ${num(state.minAccountDays)} days old and a Town Center of level ${num(state.minCastleLevel)} or higher. Their codes come after every server's accounts. Now: ${plural(state.accounts, ["account", "accounts"], ["акаунт", "акаунти", "акаунтів"])} of ${plural(state.people, ["person", "people"], ["людини", "людей", "людей"])}, ${num(state.enabled)} switched on.`,
              `Будь-хто, хто входить через Discord, може додати до ${num(state.maxAccounts)} своїх акаунтів без сервера: Discord-акаунт має бути щонайменше ${num(state.minAccountDays)} днів, а ратуша — рівня ${num(state.minCastleLevel)} і вище. Їхні коди йдуть після акаунтів усіх серверів. Зараз: ${plural(state.accounts, ["account", "accounts"], ["акаунт", "акаунти", "акаунтів"])} від ${plural(state.people, ["person", "people"], ["людини", "людей", "людей"])}, увімкнено ${num(state.enabled)}.`,
            )}
          </p>
          <div className="form">
            <Switch
              checked={state.open}
              busy={saving === "open"}
              disabled={Boolean(saving)}
              onChange={(on) => flip("open", on)}
              label={t("Open to new accounts", "Відкрито для нових акаунтів")}
              hint={t(
                "Off: nobody can add an account without a server, and someone in no server with the bot can't sign in unless they added one before.",
                "Вимкнено: ніхто не може додати акаунт без сервера, а людина, якої немає на жодному сервері з ботом, не може увійти, якщо не додала акаунт раніше.",
              )}
            />
            <Switch
              checked={state.redeem}
              busy={saving === "redeem"}
              disabled={Boolean(saving)}
              onChange={(on) => flip("redeem", on)}
              label={t("Redeem codes for these accounts", "Активувати коди для цих акаунтів")}
              hint={t(
                "Off: every account added without a server is skipped, whatever its own switch says. Nothing is removed; turning it back on redeems the codes still valid.",
                "Вимкнено: кожен акаунт, доданий без сервера, пропускається, хоч би що казав його власний перемикач. Нічого не вилучається; після ввімкнення бот активує коди, які ще дійсні.",
              )}
            />
          </div>
          {state.updatedAt && (
            <p className="count">
              {t("Last changed", "Востаннє змінено")} <When iso={state.updatedAt} />
              {state.updatedByName ? ` · ${state.updatedByName}` : ""}
            </p>
          )}
        </>
      )}
    </section>
  );
}

/** The newest codes with their results; `base` is the start of the page addresses ("" or "/s/<id>"). */
export function LatestCodes({ codes, base }: { codes: CodeRow[]; base: string }) {
  return (
    <section className="section">
      <div className="section-head">
        <h2>{t("Latest codes", "Останні коди")}</h2>
        <Link to={`${base}/codes`}>{t("All codes", "Усі коди")}</Link>
      </div>
      <ul className="rows">
        {codes.map((code) => (
          <li key={code.code}>
            <div className="grow">
              <Link className="primary" to={`${base}/codes/${encodeURIComponent(code.code)}`}>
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
  );
}

export function Fact({ to, label, figure, note }: { to: string; label: string; figure: number; note: string }) {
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
