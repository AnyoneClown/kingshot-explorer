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
import { Button, Checkbox, ConfirmDialog, SelectField, Spinner, TextField, useToast } from "../components/ui";
import { channelLabel, gameTime, onClock } from "../format";
import { t } from "../i18n";
import { useUnsavedChanges } from "../unsaved";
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

const TRAP_FORMAT = t(
  "Write the Bear Trap time as HH:MM (the next one) or YYYY-MM-DD HH:MM, in game time (UTC).",
  "Вкажіть час Bear Trap як ГГ:ХХ (найближчий) або РРРР-ММ-ДД ГГ:ХХ, за ігровим часом (UTC).",
);
const TRAP_TOO_FAR = t("Give an opening within the next few days: at most 60 days away.", "Вкажіть відкриття в найближчі дні: щонайбільше за 60 днів.");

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
  invalid_bear_trap: TRAP_FORMAT,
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

/** The form as it is typed: no role is "", a trap's time is the text in its field. */
interface Form {
  events: string[];
  channelId: string;
  lead: number;
  roleId: string;
  traps: Record<number, string>;
}

const TRAPS = [1, 2];
/** How far from now the bot takes a dated trap opening (services/calendar_ping_service.py). */
const MOST_TRAP_DAYS = 60;

const toForm = (data: CalendarPings): Form => ({
  events: data.events,
  channelId: data.channelId ?? "",
  lead: data.leadMinutes,
  roleId: data.roleId ?? "",
  traps: Object.fromEntries((data.bearTraps ?? []).map((trap) => [trap.trap, trap.value])),
});

/** Whether two forms would save the same pings: the events in any order, the traps as typed. */
function sameForm(one: Form, other: Form): boolean {
  return (
    one.channelId === other.channelId &&
    one.lead === other.lead &&
    one.roleId === other.roleId &&
    one.events.length === other.events.length &&
    one.events.every((slot) => other.events.includes(slot)) &&
    TRAPS.every((trap) => (one.traps[trap] ?? "").trim() === (other.traps[trap] ?? "").trim())
  );
}

/**
 * A trap's time as the bot will read it (services/calendar_ping_service.py,
 * parse_bear_trap_time), checked here so a wrong one is said at its field while typing:
 * the moment it stands for, or why it can't be read. Empty: the trap is not set.
 */
function readTrap(text: string, now = new Date()): { at: string } | { problem: string } | null {
  const typed = text.trim();
  if (!typed) return null;
  // The bot also takes "19.30" for a time of day.
  const at = gameTime(/^\d{1,2}\.\d{2}$/.test(typed) ? typed.replace(".", ":") : typed, now);
  if (!at) return { problem: TRAP_FORMAT };
  if (Math.abs(new Date(at).getTime() - now.getTime()) > MOST_TRAP_DAYS * 86_400_000) return { problem: TRAP_TOO_FAR };
  return { at };
}

/**
 * Which trap the API's refusal of a time is about, and what to say at its field: the
 * `422 invalid_bear_trap` names the trap and whether its time can't be read or is too far
 * away (api/routes/calendar_pings.py). Null for a refusal of no single trap.
 */
function refusedTrap(refusal: unknown): { trap: number; text: string } | null {
  if (!(refusal instanceof ApiError) || refusal.code !== "invalid_bear_trap" || !refusal.trap) return null;
  const { trap, reason } = refusal.trap;
  if (!TRAPS.includes(trap)) return null;
  return { trap, text: reason === "too_far" ? TRAP_TOO_FAR : TRAP_FORMAT };
}

/**
 * The Event pings panel. `onChanged`: the reminders list may show new or removed pings.
 * `onReady`: the panel has its data and its full height, for the page to scroll to it.
 */
export function EventPings({ onChanged, onReady }: { onChanged: () => void; onReady?: () => void }) {
  const scope = useScope();
  const toast = useToast();
  const { data, error, loading, reload } = useApi<CalendarPings>(`${scope.api}/calendar-pings`);

  // The calendar copy is being fetched: the events fill in when it is there.
  const [tries, setTries] = useState(0);
  useEffect(() => {
    // `loading` and `tries` too: an answer that failed leaves `data` as it was.
    if (!data?.refreshing || loading || tries >= 20) return;
    const timer = window.setTimeout(() => {
      setTries((count) => count + 1);
      reload();
    }, 3000);
    return () => window.clearTimeout(timer);
  }, [data, loading, tries, reload]);

  // The form, and what it is compared with to tell whether it holds unsaved changes.
  const [form, setForm] = useState<Form | null>(null);
  const [baseline, setBaseline] = useState<Form | null>(null);
  const [result, setResult] = useState<CalendarPingsResult | null>(null);
  const [confirmOff, setConfirmOff] = useState(false);
  // The next answer of the address replaces the form: the first load, and the one after a
  // save, so the form shows the pings as the bot saved them (a trap's "19:30" becomes its date).
  const adopt = useRef(true);
  useEffect(() => {
    // Not an old answer shown meanwhile: saving would put its values back.
    if (!data || loading || error || !adopt.current) return;
    adopt.current = false;
    const loaded = toForm(data);
    setForm(loaded);
    setBaseline(loaded);
  }, [data, loading, error]);

  const readyNow = useRef(onReady);
  readyNow.current = onReady;
  const ready = Boolean(error || (data && form));
  useEffect(() => {
    if (ready) readyNow.current?.();
  }, [ready]);

  // Turning off keeps the picks in the form, so Save turns the same pings on again.
  const turningOff = useRef(false);
  const run = useBotJob<CalendarPingsResult>(scope.api, (job) => {
    const done = job?.status === "done" && job.result;
    if (done && turningOff.current) setBaseline(form);
    else if (done) adopt.current = true;
    reload();
    onChanged();
    if (done && job.result) {
      setResult(job.result);
      toast.good(job.result.events.length ? t("Event pings are saved.", "Сповіщення про події збережено.") : t("Event pings are off.", "Сповіщення про події вимкнено."));
    }
  });
  const working = run.phase === "sending" || run.phase === "waiting" || run.phase === "running";

  const dirty = Boolean(form && baseline && !sameForm(form, baseline));
  useUnsavedChanges(dirty);

  const save = (events: string[]) => {
    if (!form) return;
    turningOff.current = events.length === 0;
    setResult(null);
    run.start(() =>
      send<JobView<CalendarPingsResult>>("PUT", `${scope.api}/calendar-pings`, {
        channelId: form.channelId,
        leadMinutes: form.lead,
        roleId: form.roleId || null,
        events,
        ...(events.length ? { bearTraps: TRAPS.map((trap) => ({ trap, start: form.traps[trap] ?? "" })) } : {}),
      }),
    );
  };

  // An edit makes the last refusal or answer old news.
  const change = (next: (current: Form) => Form) => {
    setForm((current) => current && next(current));
    if (run.refusal !== undefined) run.reset();
  };

  const gone = {
    channel: Boolean(form?.channelId && data && !data.channels.some((channel) => channel.id === form.channelId)),
    role: Boolean(form?.roleId && data && !data.roles.some((role) => role.id === form.roleId)),
  };
  const roles = (data?.roles ?? []).filter((role) => !role.managed && role.id !== scope.server?.id && role.name !== "@everyone");
  const toggle = (slot: string, on: boolean) => change((current) => ({ ...current, events: on ? [...current.events, slot] : current.events.filter((entry) => entry !== slot) }));
  const bearSlot = (trap: number) => `bear-trap-${trap}`;
  // A time typed for a trap picks it; clearing the time drops it.
  const setTrap = (trap: number, value: string) =>
    change((current) => {
      const slot = bearSlot(trap);
      const events = value.trim()
        ? current.events.includes(slot) || current.traps[trap]?.trim() ? current.events : [...current.events, slot]
        : current.events.filter((entry) => entry !== slot);
      return { ...current, events, traps: { ...current.traps, [trap]: value } };
    });
  const calendarChoices = (data?.choices ?? []).filter((choice) => !choice.slot.startsWith("bear-trap-"));

  // The traps as typed: the moment each stands for, or what is wrong with it.
  const traps = Object.fromEntries(TRAPS.map((trap) => [trap, form ? readTrap(form.traps[trap] ?? "") : null]));
  const trapProblems = TRAPS.filter((trap) => {
    const read = traps[trap];
    return read !== null && "problem" in read;
  });
  // A time the API refused, said at its own field.
  const refusedAt = refusedTrap(run.refusal);

  let state: ReactNode = null;
  if (working && run.phase !== "sending") {
    state = (
      <JobWaiting running={run.phase === "running"} waited={run.waited} working={t("The bot is saving the pings…", "Бот зберігає сповіщення…")}>
        {t("Usually a few seconds: the bot checks with Discord what you may post and mention in the channel.", "Зазвичай кілька секунд: бот звіряє з Discord, що ви можете писати й згадувати в каналі.")}
      </JobWaiting>
    );
  } else if (run.phase === "failed" && run.failure) {
    state = <JobFailed title={t("The pings were not saved", "Сповіщення не збережено")}>{failureText(run.failure, FAILURES)}</JobFailed>;
  } else if (run.refusal !== undefined && refusedAt === null) {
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

  // Why Save can't be pressed now, said under it.
  const incomplete = form !== null && (!form.channelId || form.events.length === 0);
  const deleted = gone.channel || gone.role;
  const unchanged = Boolean(data?.enabled) && !dirty;
  let whyNot: string | null = null;
  if (incomplete) whyNot = t("Pick a channel and at least one event to save the pings.", "Оберіть канал і хоча б одну подію, щоб зберегти сповіщення.");
  else if (deleted) whyNot = t("Pick a channel and a role that are still in the server.", "Оберіть канал і роль, які ще є на сервері.");
  else if (trapProblems.length > 0) whyNot = t("Correct the Bear Trap time first.", "Спершу виправте час Bear Trap.");

  const chosenChannel = data?.channels.find((channel) => channel.id === (data.channelId ?? ""));

  return (
    <section className="section panel event-pings" id="event-pings">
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
      {error && (!data || adopt.current) ? (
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
          {/* Greyed out while the bot saves: an edit made meanwhile would be replaced by what was saved. */}
          <fieldset className="saving-fields form" disabled={working}>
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
                  "Each trap opens every two days at the time your R4/R5 set. Give its next opening in game time (UTC), not on the server's clock: 19:30, or 2026-12-11 19:30. Leave it empty for no pings.",
                  "Кожна пастка відкривається раз на два дні в час, який встановили R4/R5. Вкажіть найближче відкриття за ігровим часом (UTC), а не за годинником сервера: 19:30 або 2026-12-11 19:30. Порожнє поле — без сповіщень.",
                )}
              </p>
              <div className="ping-fields">
                {TRAPS.map((trap) => {
                  const row = data.bearTraps?.find((entry) => entry.trap === trap);
                  const typed = (form.traps[trap] ?? "").trim();
                  const read = traps[trap];
                  // The saved time's next opening counts the two-day repeat; a new one is its first.
                  const at = row?.nextStart && typed === row.value ? row.nextStart : read && "at" in read ? read.at : null;
                  const problem = read && "problem" in read ? read.problem : refusedAt?.trap === trap ? refusedAt.text : undefined;
                  return (
                    <div key={trap} className="form">
                      <TextField
                        label={t(`Bear Trap ${trap}: next opening (UTC)`, `Bear Trap ${trap}: найближче відкриття (UTC)`)}
                        placeholder="19:30"
                        maxLength={20}
                        value={form.traps[trap] ?? ""}
                        onChange={(event) => setTrap(trap, event.target.value)}
                        error={problem}
                        hint={
                          at
                            ? t(
                                `UTC ${onClock(at, "UTC", false)} = ${onClock(at, data.timeZone)} on the server's clock (${data.timeZone}), then every two days.`,
                                `UTC ${onClock(at, "UTC", false)} = ${onClock(at, data.timeZone)} за годинником сервера (${data.timeZone}), далі раз на два дні.`,
                              )
                            : undefined
                        }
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
            <div className="ping-fields">
              <SelectField
                label={t("Channel", "Канал")}
                value={form.channelId}
                error={gone.channel ? t("This channel is not in the server any more. Pick another one.", "Цього каналу вже немає на сервері. Оберіть інший.") : undefined}
                onChange={(event) => change((current) => ({ ...current, channelId: event.target.value }))}
                warning={
                  data.channels.find((channel) => channel.id === form.channelId)?.botCanPost === false
                    ? t("The bot can't post in this channel now: give it View Channel and Send Messages there in Discord.", "Зараз бот не може писати в цьому каналі: дайте йому там у Discord права «Переглядати канал» і «Надсилати повідомлення».")
                    : undefined
                }
              >
                <option value="">{t("Pick a channel", "Оберіть канал")}</option>
                <ChannelOptions channels={data.channels} />
                {gone.channel && <option value={form.channelId}>{t("A channel that was deleted", "Канал, який видалили")}</option>}
              </SelectField>
              <SelectField label={t("When", "Коли")} value={String(form.lead)} onChange={(event) => change((current) => ({ ...current, lead: Number(event.target.value) }))}>
                {data.leadChoices.map((minutes) => (
                  <option key={minutes} value={minutes}>
                    {t(`${minutes} minutes before`, `за ${minutes} хв`)}
                  </option>
                ))}
              </SelectField>
              <SelectField
                label={t("Mention", "Кого згадати")}
                hint={t("Without a role: @everyone, when you may mention everyone there.", "Без ролі: @everyone, якщо ви можете згадувати всіх у цьому каналі.")}
                value={form.roleId}
                error={gone.role ? t("This role is not in the server any more. Pick another one, or @everyone.", "Цієї ролі вже немає на сервері. Оберіть іншу або @everyone.") : undefined}
                onChange={(event) => change((current) => ({ ...current, roleId: event.target.value }))}
              >
                <option value="">@everyone</option>
                {gone.role && <option value={form.roleId}>{t("A role that was deleted", "Роль, яку видалили")}</option>}
                {roles.map((role) => (
                  <option key={role.id} value={role.id}>
                    @{role.name}
                  </option>
                ))}
              </SelectField>
            </div>
          </fieldset>
          <p className="form-hint">
            {t(
              `Event times here are on the server's clock (${data.timeZone}); Bear Trap times are typed in game time (UTC). A single ping can be cancelled in the list above.`,
              `Час подій тут за годинником сервера (${data.timeZone}); час Bear Trap вводиться за ігровим часом (UTC). Окреме сповіщення можна скасувати у списку вище.`,
            )}
          </p>
          {state}
          <div className="manage-actions">
            <Button variant="primary" busy={working} disabled={incomplete || deleted || trapProblems.length > 0 || unchanged} onClick={() => save(form.events)}>
              {data.enabled ? t("Save pings", "Зберегти сповіщення") : t("Turn the pings on", "Увімкнути сповіщення")}
            </Button>
            {data.enabled && (
              <Button variant="destructive" disabled={working} onClick={() => setConfirmOff(true)}>
                {t("Turn off", "Вимкнути")}
              </Button>
            )}
            {dirty && !working && <span className="pings-unsaved">{t("Not saved yet", "Ще не збережено")}</span>}
          </div>
          {whyNot && <p className="form-hint">{whyNot}</p>}
          <ConfirmDialog
            open={confirmOff}
            destructive
            title={t("Turn the event pings off?", "Вимкнути сповіщення про події?")}
            confirmLabel={t("Yes, turn off", "Так, вимкнути")}
            cancelLabel={t("Keep them on", "Залишити")}
            onConfirm={() => save([])}
            onClose={() => setConfirmOff(false)}
          >
            {chosenChannel
              ? t(
                  `The bot stops posting pings before events in ${channelLabel(chosenChannel.name, chosenChannel.kind)}, the upcoming ones included. Your picks stay in the form: “Turn the pings on” brings them back.`,
                  `Бот перестане надсилати сповіщення перед подіями в ${channelLabel(chosenChannel.name, chosenChannel.kind)}, найближчі теж. Обране лишиться у формі: кнопка «Увімкнути сповіщення» поверне їх.`,
                )
              : t(
                  "The bot stops posting pings before events, the upcoming ones included. Your picks stay in the form: “Turn the pings on” brings them back.",
                  "Бот перестане надсилати сповіщення перед подіями, найближчі теж. Обране лишиться у формі: кнопка «Увімкнути сповіщення» поверне їх.",
                )}
          </ConfirmDialog>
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
