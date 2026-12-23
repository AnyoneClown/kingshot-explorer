import { useState } from "react";
import { Link } from "react-router";

import type { Overview, PublicSignupSettings } from "../types";
import { send, useApi } from "../api";
import { ConfirmDialog, Switch, useToast } from "../components/ui";
import { Avatar, Failure, Loading, Named, PlayerName, When } from "../components/bits";
import { CommandBars } from "../components/charts";
import { reminderSchedule } from "../components/domain";
import { messageText, num, plural, shownName } from "../format";
import { t } from "../i18n";
import { CodesByDay, CodesNow, Count, Ledger } from "./home";

export function OverviewPage() {
  const { data, error, reload } = useApi<Overview>("/overview");

  return (
    <main className="page">
      <div className="page-head">
        <div>
          <h1>{t("Overview", "Огляд")}</h1>
        </div>
      </div>
      {error && !data ? <Failure message={error} retry={reload} /> : !data ? <Loading lines={9} /> : <Content data={data} />}
    </main>
  );
}

function Content({ data }: { data: Overview }) {
  const { totals } = data;

  return (
    <>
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
                {messageText(reminder.message).slice(0, 60)}
                {t("”", "»")} ({reminderSchedule(reminder)}): {reminder.lastError}.{" "}
              </span>
            ))}
            <Link to="/reminders">{t("Open reminders", "Відкрити нагадування")}</Link>
          </div>
        </div>
      )}

      <div className="home">
        <div className="home-main">
          <CodesNow codes={data.recentCodes} active={data.totals.codesActive} base="" />
          <CodesByDay totals={totals} days={data.redemptionsByDay} />
          <PublicSignupPanel />
        </div>
        <div className="home-side">
          <section aria-labelledby="home-counts">
            <div className="section-head">
              <h2 id="home-counts">{t("In the bot", "У боті")}</h2>
            </div>
            <Ledger>
              {totals.guilds !== null && <Count to="/servers" label={t("Servers", "Сервери")} figure={totals.guilds} note={t("with bot settings", "з налаштуваннями бота")} />}
              {totals.users !== null && (
                <Count to="/users" label={t("Users", "Користувачі")} figure={totals.users} note={t(`${num(totals.usersActive7d ?? 0)} active this week`, `були цього тижня: ${num(totals.usersActive7d ?? 0)}`)} />
              )}
              <Count
                to="/players"
                label={t("Game accounts", "Ігрові акаунти")}
                figure={totals.players}
                note={totals.playersEnabled < totals.players && t(`codes are off for ${num(totals.players - totals.playersEnabled)}`, `без кодів: ${num(totals.players - totals.playersEnabled)}`)}
              />
              {totals.remindersActive !== null && (
                <Count
                  to="/reminders"
                  label={t("Active reminders", "Активні нагадування")}
                  figure={totals.remindersActive}
                  note={(totals.remindersFailing ?? 0) > 0 && t(`${num(totals.remindersFailing ?? 0)} failing`, `з помилкою: ${num(totals.remindersFailing ?? 0)}`)}
                />
              )}
            </Ledger>
          </section>

          <section>
            <div className="section-head">
              <h2>{t("Commands in 30 days", "Команди за 30 днів")}</h2>
            </div>
            {data.commands.length > 0 ? (
              <CommandBars commands={data.commands} />
            ) : (
              <p className="empty-line">{t("No commands were used in this time.", "За цей час командами не користувалися.")}</p>
            )}
          </section>

          <section>
            <div className="section-head">
              <h2>{t("Recently active", "Були нещодавно")}</h2>
              <Link to="/users">{t("All users", "Усі користувачі")}</Link>
            </div>
            <ul className="rows">
              {data.recentUsers.map((user) => (
                <li key={user.id}>
                  <div className="grow">
                    <Named picture={<Avatar src={user.avatar} name={shownName(user.displayName) ?? user.username} />}>
                      <Link className="primary" to={`/users/${user.id}`}>
                        <PlayerName name={user.displayName} none={user.username} />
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
      </div>
    </>
  );
}

/** "9 accounts from 8 people, ": how many the sign-up has brought. */
function held(state: PublicSignupSettings): string {
  const accounts = plural(state.accounts, ["account", "accounts"], ["акаунт", "акаунти", "акаунтів"]);
  const people = plural(state.people, ["person", "people"], ["людини", "людей", "людей"]);
  return t(`${accounts} from ${people}, `, `${accounts} від ${people}, `);
}

/**
 * The public sign-up (docs/web.md): anyone signed in with Discord adds their own accounts
 * without a server. The owners close it to new accounts, or pause the codes of all of them.
 */
function PublicSignupPanel() {
  const { data, error, reload } = useApi<PublicSignupSettings>("/public-signup");
  const [saving, setSaving] = useState<"open" | "redeem">();
  const [shown, setShown] = useState<PublicSignupSettings>();
  // Closing locks people out of signing in, so it is asked first; the other changes undo in one tap.
  const [closing, setClosing] = useState(false);
  const toast = useToast();
  const state = shown ?? data;

  const flip = (key: "open" | "redeem", on: boolean): Promise<void> => {
    setSaving(key);
    return send<PublicSignupSettings>("PUT", "/public-signup", { [key]: on })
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
    <section className="home-signup">
      <div className="section-head">
        <h2>{t("Accounts without a server", "Акаунти без сервера")}</h2>
        <Link to="/players?server=public">{t("Show accounts", "Показати акаунти")}</Link>
      </div>
      {error && !state ? (
        <Failure message={error} retry={reload} />
      ) : !state ? (
        <Loading lines={3} />
      ) : (
        <>
          <p>
            {state.accounts > 0 ? `${held(state)}${state.redeem ? t(`${num(state.enabled)} get codes`, `коди отримують ${num(state.enabled)}`) : t("codes are paused", "коди призупинено")}.` : t("None yet.", "Ще жодного.")}{" "}
            {t(
              `Limits: ${num(state.maxAccounts)} accounts a person, Town Center ${num(state.minCastleLevel)} or higher, a Discord account at least ${num(state.minAccountDays)} days old.`,
              `Умови: до ${num(state.maxAccounts)} акаунтів на людину, Ратуша від ${num(state.minCastleLevel)} рівня, Discord-акаунту щонайменше ${num(state.minAccountDays)} днів.`,
            )}
          </p>
          <div className="form">
            <Switch
              checked={state.open}
              busy={saving === "open"}
              disabled={Boolean(saving)}
              onChange={(on) => (on ? flip("open", true) : setClosing(true))}
              label={t("Open to new accounts", "Відкрито для нових акаунтів")}
              hint={state.open ? t("Anyone can add an account.", "Додати акаунт може будь-хто.") : t("New accounts only through servers.", "Нові акаунти лише через сервери.")}
            />
            <Switch
              checked={state.redeem}
              busy={saving === "redeem"}
              disabled={Boolean(saving)}
              onChange={(on) => flip("redeem", on)}
              label={t("Redeem codes for these accounts", "Активувати коди для цих акаунтів")}
              hint={state.redeem ? t("They come after the servers' accounts.", "Після акаунтів серверів.") : t("The bot skips these accounts.", "Бот пропускає ці акаунти.")}
            />
          </div>
          <ConfirmDialog
            open={closing}
            destructive
            title={t("Close the sign-up without a server?", "Закрити реєстрацію без сервера?")}
            confirmLabel={t("Close the sign-up", "Закрити реєстрацію")}
            onConfirm={() => flip("open", false)}
            onClose={() => setClosing(false)}
          >
            {t(
              `Nobody can add an account without a server, and people in no server with the bot who haven't added one can't sign in. The ${plural(state.accounts, ["account", "accounts"], ["акаунт", "акаунти", "акаунтів"])} already added keep getting codes.`,
              `Ніхто не зможе додати акаунт без сервера, а люди, яких немає на жодному сервері з ботом і які ще не додали акаунт, не зможуть увійти. Акаунти, які вже додано (${num(state.accounts)}), і далі отримуватимуть коди.`,
            )}
          </ConfirmDialog>
          {state.updatedAt && (
            <p className="count">
              {t("Last change:", "Остання зміна:")} <When iso={state.updatedAt} />
              {state.updatedByName && (
                <>
                  , <PlayerName name={state.updatedByName} none={state.updatedById ?? undefined} />
                </>
              )}
            </p>
          )}
        </>
      )}
    </section>
  );
}
