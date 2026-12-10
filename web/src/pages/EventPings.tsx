// Event pings, on the Reminders page: before each start of the calendar events a manager picks,
// the bot posts a ping in a channel, some minutes early, mentioning a role or @everyone. The
// same setting as /calendar → Event pings in Discord. Saving is work for the bot: it checks
// with Discord what the manager may post and mention in that channel, as for a reminder.
// The alliance's two Bear Traps are not on the calendar: the manager gives each one's next
// opening (game time, UTC) and the bot repeats it every two days.
import { type ReactNode, useEffect, useRef, useState } from "react";
import { Link } from "react-router";

import type { CalendarPings, CalendarPingsResult, JobView } from "../types";
import { ApiError, send, useApi } from "../api";
import { Failure, Loading, Tag } from "../components/bits";
import { Button, Checkbox, SelectField, Spinner, TextField, useToast } from "../components/ui";
import { onClock } from "../format";
import { t } from "../i18n";
import { JobFailed, JobWaiting, failureText, tooManyJobs, useBotJob } from "../jobs";
import { useScope } from "../me";
import { EventArt, EventArtStack, artOf } from "../eventArt";
import { ChannelOptions } from "./ServerSettings";

const CATEGORY_NAMES: Record<string, string> = {
  WAR: t("War", "Війна"),
  ALLIANCE: t("Alliance", "Альянс"),
  GROWTH: t("Growth", "Розвиток"),
  DEALS: t("Deals", "Знижки"),
  SPECIAL: t("Other", "Інше"),
};

const FAILURES: Record<string, string> = {
  cannot_post: t(
    "You can't send messages in that channel in Discord, so you can't have pings posted there. Pick another channel, or ask a manager who can write there.",
    "Ви не можете писати в цьому каналі в Discord, тож не можете й призначити туди сповіщення. Оберіть інший канал або попросіть менеджера, який може там писати.",
  ),
  bot_cannot_post: t("The bot can't post in that channel. Give it access there, or pick another channel.", "Бот не може писати в цьому каналі. Дайте йому там доступ або оберіть інший канал."),
  channel_gone: t("That channel is not in the server any more. Pick another one.", "Цього каналу вже немає на сервері. Оберіть інший."),
  unknown_channel: t("Pick a text channel of this server.", "Оберіть текстовий канал цього сервера."),
  unknown_role: t("That role is not in the server any more. Pick another one.", "Цієї ролі вже немає на сервері. Оберіть іншу."),
  no_kingdom: t("Set the server's kingdom first: the pings follow its calendar.", "Спершу вкажіть королівство сервера: сповіщення йдуть за його календарем."),
  invalid_lead: t("Pick how many minutes before.", "Оберіть, за скільки хвилин."),
  invalid_events: t("Pick events from the list.", "Оберіть події зі списку."),
  invalid_bear_trap: t(
    "Write the Bear Trap time as HH:MM (the next one) or YYYY-MM-DD HH:MM, in game time (UTC).",
    "Вкажіть час Bear Trap як ГГ:ХХ (найближчий) або РРРР-ММ-ДД ГГ:ХХ, за ігровим часом (UTC).",
  ),
  timeout: t("The bot didn't finish in time, so it is not known whether the pings were saved. The page shows them as they are now.", "Бот не встиг завершити, тож невідомо, чи збережено сповіщення. Сторінка показує їх такими, якими вони є зараз."),
};

function warningText(warning: { code: string; message: string }): string {
  if (warning.code === "ping_dropped") {
    return t(
      "You may not mention that in this channel, so the pings are posted without a mention.",
      "Ви не можете згадувати це в цьому каналі, тож сповіщення буде надіслано без згадки.",
    );
  }
  if (warning.code === "bot_cannot_ping") {
    return t(
      "The bot may not mention that in this channel: the pings are posted, but nobody is notified. Give the bot “Mention @everyone, @here and All Roles” there, or make the role mentionable.",
      "Бот не може згадувати це в цьому каналі: сповіщення надсилатимуться, але ніхто їх не отримає. Дайте боту там право «Згадувати @everyone, @here та всі ролі» або зробіть роль доступною для згадок.",
    );
  }
  return warning.message;
}

/** The Event pings panel. `onChanged`: the reminders list may show new or removed pings. */
export function EventPings({ onChanged }: { onChanged: () => void }) {
  const scope = useScope();
  const toast = useToast();
  const { data, error, reload } = useApi<CalendarPings>(`${scope.api}/calendar-pings`);

  // The calendar copy is being fetched: the events fill in when it is there.
  const tries = useRef(0);
  useEffect(() => {
    if (!data?.refreshing || tries.current >= 20) return;
    const timer = window.setTimeout(() => {
      tries.current += 1;
      reload();
    }, 3000);
    return () => window.clearTimeout(timer);
  }, [data, reload]);

  const [form, setForm] = useState<{ events: string[]; channelId: string; lead: number; roleId: string; traps: Record<number, string> } | null>(null);
  const [result, setResult] = useState<CalendarPingsResult | null>(null);
  const loaded = useRef(false);
  useEffect(() => {
    if (!data || loaded.current) return;
    loaded.current = true;
    setForm({
      events: data.events,
      channelId: data.channelId ?? "",
      lead: data.leadMinutes,
      roleId: data.roleId ?? "",
      traps: Object.fromEntries((data.bearTraps ?? []).map((trap) => [trap.trap, trap.value])),
    });
  }, [data]);

  const run = useBotJob<CalendarPingsResult>(scope.api, (job) => {
    reload();
    onChanged();
    if (job?.status === "done" && job.result) {
      setResult(job.result);
      toast.good(job.result.events.length ? t("Event pings are saved.", "Сповіщення про події збережено.") : t("Event pings are off.", "Сповіщення про події вимкнено."));
    }
  });
  const working = run.phase === "sending" || run.phase === "waiting" || run.phase === "running";

  const save = (events: string[]) => {
    if (!form) return;
    setResult(null);
    run.start(() =>
      send<JobView<CalendarPingsResult>>("PUT", `${scope.api}/calendar-pings`, {
        channelId: form.channelId,
        leadMinutes: form.lead,
        roleId: form.roleId || null,
        events,
        ...(events.length ? { bearTraps: [1, 2].map((trap) => ({ trap, start: form.traps[trap] ?? "" })) } : {}),
      }),
    );
  };

  const roles = (data?.roles ?? []).filter((role) => !role.managed && role.id !== scope.server?.id && role.name !== "@everyone");
  const toggle = (slot: string, on: boolean) =>
    setForm((current) => current && { ...current, events: on ? [...current.events, slot] : current.events.filter((entry) => entry !== slot) });
  const bearSlot = (trap: number) => `bear-trap-${trap}`;
  // A time typed for a trap picks it; clearing the time drops it.
  const setTrap = (trap: number, value: string) =>
    setForm((current) => {
      if (!current) return current;
      const slot = bearSlot(trap);
      const events = value.trim()
        ? current.events.includes(slot) || current.traps[trap]?.trim() ? current.events : [...current.events, slot]
        : current.events.filter((entry) => entry !== slot);
      return { ...current, events, traps: { ...current.traps, [trap]: value } };
    });
  const calendarChoices = (data?.choices ?? []).filter((choice) => !choice.slot.startsWith("bear-trap-"));

  let state: ReactNode = null;
  if (working && run.phase !== "sending") {
    state = (
      <JobWaiting running={run.phase === "running"} waited={run.waited} working={t("The bot is saving the pings…", "Бот зберігає сповіщення…")}>
        {t("Usually a few seconds: the bot checks with Discord what you may post and mention in the channel.", "Зазвичай кілька секунд: бот звіряє з Discord, що ви можете писати й згадувати в каналі.")}
      </JobWaiting>
    );
  } else if (run.phase === "failed" && run.failure) {
    state = <JobFailed title={t("The pings were not saved", "Сповіщення не збережено")}>{failureText(run.failure, FAILURES)}</JobFailed>;
  } else if (run.refusal !== undefined) {
    const code = run.refusal instanceof ApiError ? run.refusal.code : undefined;
    state = (
      <p className="form-notice warn" role="alert">
        {tooManyJobs(run.refusal) ?? (code && FAILURES[code]) ?? (run.refusal instanceof Error ? run.refusal.message : String(run.refusal))}
      </p>
    );
  } else if (result && result.warnings.length > 0) {
    state = result.warnings.map((warning) => (
      <p className="form-notice warn" key={warning.code}>
        {warningText(warning)}
      </p>
    ));
  }

  return (
    <section className="section panel" id="event-pings">
      <div className="chart-head">
        <div>
          <h2>{t("Event pings", "Сповіщення про події")}</h2>
          <p>
            {t(
              "Before each start of the calendar events you pick, the bot posts a ping in a channel. Events that start together share one ping; one that started already is never pinged late. The same as /calendar → Event pings in Discord.",
              "Перед кожним початком обраних подій календаря бот надсилає сповіщення в канал. Події, що починаються разом, мають одне сповіщення; про подію, що вже почалася, бот не сповіщає. Те саме, що /calendar → Event pings у Discord.",
            )}
          </p>
        </div>
        {data?.enabled && <Tag tone="good">{t("on", "увімкнено")}</Tag>}
      </div>
      {error && !data ? (
        <Failure message={error} retry={reload} />
      ) : !data || !form ? (
        <Loading lines={4} />
      ) : !data.kingdom ? (
        <p className="count">
          {t("The pings follow the server's kingdom calendar.", "Сповіщення йдуть за календарем королівства сервера.")}{" "}
          <Link to={`${scope.base}/settings`}>{t("Set the kingdom in the settings", "Вкажіть королівство в налаштуваннях")}</Link>
        </p>
      ) : (
        <div className="form">
          <fieldset className="event-choices">
            <legend className="form-label">{t("Events", "Події")}</legend>
            {data.refreshing && calendarChoices.length === 0 ? (
              <p className="count">
                <Spinner size={12} /> {t("Loading the calendar…", "Завантажую календар…")}
              </p>
            ) : calendarChoices.length === 0 ? (
              <p className="count">{t("The calendar has no events to pick right now.", "У календарі зараз немає подій на вибір.")}</p>
            ) : (
              <div className="event-grid">
                {calendarChoices.map((choice) => (
                  <Checkbox
                    key={choice.slot}
                    checked={form.events.includes(choice.slot)}
                    onChange={(on) => toggle(choice.slot, on)}
                    picture={<EventArt art={artOf(choice.slot)} title={choice.title} category={choice.category} small />}
                    label={choice.title}
                    hint={[CATEGORY_NAMES[choice.category] ?? choice.category, choice.nextStart ? t(`next ${onClock(choice.nextStart, data.timeZone)}`, `далі ${onClock(choice.nextStart, data.timeZone)}`) : t("no start ahead", "найближчого початку немає")].join(" · ")}
                  />
                ))}
              </div>
            )}
          </fieldset>
          <fieldset className="event-choices">
            <legend className="form-label">{t("Bear Trap", "Bear Trap")}</legend>
            <p className="form-hint">
              {t(
                "Each trap opens every two days at the time your R4/R5 set. Give its next opening in game time (UTC): 19:30, or 2026-12-11 19:30. Leave it empty for no pings.",
                "Кожна пастка відкривається раз на два дні в час, який встановили R4/R5. Вкажіть найближче відкриття за ігровим часом (UTC): 19:30 або 2026-12-11 19:30. Порожнє поле — без сповіщень.",
              )}
            </p>
            <div className="when-fields">
              {[1, 2].map((trap) => {
                const row = data.bearTraps?.find((entry) => entry.trap === trap);
                const typed = (form.traps[trap] ?? "").trim();
                return (
                  <div key={trap}>
                    <TextField
                      label={t(`Bear Trap ${trap}: next opening (UTC)`, `Bear Trap ${trap}: найближче відкриття (UTC)`)}
                      placeholder="19:30"
                      maxLength={20}
                      value={form.traps[trap] ?? ""}
                      onChange={(event) => setTrap(trap, event.target.value)}
                      hint={row?.nextStart && typed === row.value ? t(`next ${onClock(row.nextStart, data.timeZone)} on the server's clock`, `далі ${onClock(row.nextStart, data.timeZone)} за годинником сервера`) : undefined}
                    />
                    <Checkbox
                      checked={form.events.includes(bearSlot(trap))}
                      disabled={!typed}
                      onChange={(on) => toggle(bearSlot(trap), on)}
                      picture={<EventArt art="bear-trap" title={`Bear Trap ${trap}`} category="ALLIANCE" small />}
                      label={t(`Ping before Bear Trap ${trap}`, `Сповіщати перед Bear Trap ${trap}`)}
                    />
                  </div>
                );
              })}
            </div>
          </fieldset>
          <div className="when-fields">
            <SelectField label={t("Channel", "Канал")} value={form.channelId} onChange={(event) => setForm({ ...form, channelId: event.target.value })}>
              <option value="">{t("Pick a channel", "Оберіть канал")}</option>
              <ChannelOptions channels={data.channels} />
            </SelectField>
            <SelectField label={t("When", "Коли")} value={String(form.lead)} onChange={(event) => setForm({ ...form, lead: Number(event.target.value) })}>
              {data.leadChoices.map((minutes) => (
                <option key={minutes} value={minutes}>
                  {t(`${minutes} minutes before`, `за ${minutes} хв`)}
                </option>
              ))}
            </SelectField>
            <SelectField
              label={t("Ping", "Кого кликати")}
              hint={t("Without a role: @everyone, when you may mention everyone there.", "Без ролі: @everyone, якщо ви можете згадувати всіх у цьому каналі.")}
              value={form.roleId}
              onChange={(event) => setForm({ ...form, roleId: event.target.value })}
            >
              <option value="">@everyone</option>
              {roles.map((role) => (
                <option key={role.id} value={role.id}>
                  @{role.name}
                </option>
              ))}
            </SelectField>
          </div>
          <p className="form-hint">
            {t(`Times are on the server's clock (${data.timeZone}). A single ping can be cancelled in the list above.`, `Час за годинником сервера (${data.timeZone}). Окреме сповіщення можна скасувати у списку вище.`)}
          </p>
          {state}
          <div className="manage-actions">
            <Button variant="primary" busy={working} disabled={!form.channelId || form.events.length === 0} onClick={() => save(form.events)}>
              {t("Save pings", "Зберегти сповіщення")}
            </Button>
            {data.enabled && (
              <Button variant="destructive" disabled={working} onClick={() => save([])}>
                {t("Turn off", "Вимкнути")}
              </Button>
            )}
          </div>
          {data.upcoming.length > 0 && (
            <>
              <h3>{t("Next pings", "Найближчі сповіщення")}</h3>
              <ul className="mini">
                {data.upcoming.map((ping) => (
                  <li key={ping.id}>
                    <div className="line">
                      <span className="reminder-events">
                        <EventArtStack events={ping.events} />
                        <span>{ping.events.length ? ping.events.map((event) => event.title).join(", ") : ping.message.split(" · ")[0].replace(/^⏰\s*/, "")}</span>
                      </span>
                      <span className="right">{onClock(ping.reminderTime, data.timeZone)}</span>
                    </div>
                    <div className="detail">
                      {ping.channelName ? `#${ping.channelName}` : ping.channelId} · {ping.roles.length ? ping.roles.map((role) => (role.startsWith("@") ? role : `@${role}`)).join(", ") : t("no mention", "без згадки")}
                    </div>
                  </li>
                ))}
              </ul>
            </>
          )}
        </div>
      )}
    </section>
  );
}
