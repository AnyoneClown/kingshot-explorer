// A server's reminders, for its managers: what /reminders does in Discord. Creating and
// editing are work for the bot (it asks Discord what the author may do in the channel), with
// the same preview step as Discord's form; cancelling is immediate (docs/web-api.md, "Reminders").
import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router";

import type { ChannelRow, JobView, ReminderCancelled, ReminderResult, ServerReminder, ServerReminders } from "../types";
import { ApiError, send, useApi } from "../api";
import { CopyId, Empty, Failure, Loading, Mention, Tag, When } from "../components/bits";
import { ReminderState } from "../components/domain";
import { Drawer } from "../components/Drawer";
import { type Column, Table } from "../components/Table";
import { Button, Modal, SelectField, TextArea, TextField, useToast } from "../components/ui";
import { channelLabel, dateTime, messageText, num, plural } from "../format";
import { LOCALE, t } from "../i18n";
import { JobFailed, JobWaiting, failureText, tooManyJobs, useBotJob } from "../jobs";
import { useScope } from "../me";
import { useUnsavedChanges } from "../unsaved";
import { EventArtStack } from "../eventArt";
import { EventPings } from "./EventPings";
import { ChannelOptions } from "./ServerSettings";

const LONGEST_MESSAGE = 1900;
const MOST_DAYS = 365;

// --- the server's clock ---------------------------------------------------------------------
// The API gives and takes times as "YYYY-MM-DD HH:MM" on the server's clock. They are shown
// as written, never moved to the visitor's zone: the page says which zone it is.

const clockFormat = new Intl.DateTimeFormat(LOCALE, { weekday: "short", day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", timeZone: "UTC" });

/** "2026-12-07 18:30" as "Mon, 7 Dec 2026, 18:30". */
function onServerClock(local: string): string {
  const [day, time = "00:00"] = local.replace("T", " ").split(" ");
  const moment = new Date(`${day}T${time}:00Z`);
  return Number.isNaN(moment.getTime()) ? local : clockFormat.format(moment).replace(" р.", "");
}

/** A moment's date and time on a zone's clock, as the two halves of the API's format. */
function wallClock(moment: Date, zone: string): { day: string; time: string } | null {
  try {
    const parts = new Intl.DateTimeFormat("en-CA", { timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).formatToParts(moment);
    const part = (type: string) => parts.find((entry) => entry.type === type)?.value ?? "";
    return { day: `${part("year")}-${part("month")}-${part("day")}`, time: `${part("hour")}:${part("minute")}` };
  } catch {
    return null;
  }
}

/** The date and time in a zone right now, as the two halves of the API's format. */
const nowIn = (zone: string, plusHours = 0) => wallClock(new Date(Date.now() + plusHours * 3600_000), zone);

/**
 * The moment a date and time typed on a zone's clock stand for, to show it on the visitor's
 * own clock while they type. The zone's offset is read at a first guess and once more at the
 * result, which settles it except in the hour the clocks skip or repeat: the bot says so then.
 */
function serverClockToDate(day: string, time: string, zone: string): Date | null {
  const date = /^(\d{4})-(\d{2})-(\d{2})$/.exec(day);
  const clock = /^(\d{2}):(\d{2})$/.exec(time);
  if (!date || !clock) return null;
  const wall = Date.UTC(Number(date[1]), Number(date[2]) - 1, Number(date[3]), Number(clock[1]), Number(clock[2]));
  const offset = (at: number): number | null => {
    const read = wallClock(new Date(at), zone);
    if (!read) return null;
    const [year, month, dayOf] = read.day.split("-").map(Number);
    const [hour, minute] = read.time.split(":").map(Number);
    return Date.UTC(year, month - 1, dayOf, hour, minute) - at;
  };
  const first = offset(wall);
  if (first === null) return null;
  const second = offset(wall - first);
  return second === null ? null : new Date(wall - second);
}

/** Whether the visitor's own clock shows the same as the server's at that moment (zones have several names). */
function sameClock(zone: string, moment: string): boolean {
  const options: Intl.DateTimeFormatOptions = { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23" };
  try {
    const when = new Date(moment);
    return new Intl.DateTimeFormat("en-CA", { ...options, timeZone: zone }).format(when) === new Intl.DateTimeFormat("en-CA", options).format(when);
  } catch {
    return false;
  }
}

/** Under a time on the server's clock: which clock it is, and the visitor's own time when that differs. */
function ClockNote({ zone, moment }: { zone: string; moment: string }) {
  return (
    <span className="sub">
      {t(`on the server's clock, ${zone}`, `за годинником сервера, ${zone}`)}
      {!sameClock(zone, moment) && (
        <>
          {"; "}
          {t(`${dateTime(moment)} your time`, `${dateTime(moment)} за вашим часом`)}
        </>
      )}
    </span>
  );
}

function repeatWords(days: number | null): string {
  if (!days) return t("once", "один раз");
  if (days === 1) return t("every day", "щодня");
  if (days === 7) return t("every week", "щотижня");
  const count = plural(days, ["day", "days"], ["день", "дні", "днів"]);
  return t(`every ${count}`, `кожні ${count}`);
}

const reminders = (count: number): string => plural(count, ["reminder", "reminders"], ["нагадування", "нагадування", "нагадувань"]);
const channelOf = (reminder: { channelId: string; channelName: string | null }): string =>
  reminder.channelName ? channelLabel(reminder.channelName) : t(`channel ${reminder.channelId}`, `канал ${reminder.channelId}`);

function Pings({ labels }: { labels: string[] }) {
  if (labels.length === 0) return <span className="dim">{t("nobody", "нікого")}</span>;
  return (
    <span className="tags">
      {labels.map((label) => (
        <Mention key={label} name={label} />
      ))}
    </span>
  );
}

// The text comes first: the first column is the row's link, and it names the reminder.
const COLUMNS: Column<ServerReminder>[] = [
  {
    key: "message",
    header: t("Text", "Текст"),
    kind: "wrap",
    render: (reminder) => (
      <>
        {reminder.events.length > 0 ? (
          <span className="reminder-events">
            <EventArtStack events={reminder.events} />
            <span className="primary clamp">{reminder.events.map((event) => event.title).join(", ")}</span>
          </span>
        ) : (
          <span className="primary clamp">{messageText(reminder.message)}</span>
        )}
        {reminder.fromCalendar && (
          <span className="sub">
            <Tag tone="quiet">{t("event ping", "сповіщення про подію")}</Tag>
          </span>
        )}
        {reminder.lastError && (
          <span className="sub">
            {t("Error:", "Помилка:")} {reminder.lastError}
          </span>
        )}
      </>
    ),
  },
  { key: "state", header: t("State", "Стан"), render: (reminder) => <ReminderState reminder={reminder} /> },
  {
    key: "when",
    header: t("Next time", "Наступний раз"),
    sort: (reminder) => reminder.reminderTime,
    render: (reminder) => (
      <>
        <span>{onServerClock(reminder.localTime)}</span>
        <span className="sub">{repeatWords(reminder.repeatEveryDays)}</span>
      </>
    ),
  },
  { key: "channel", header: t("Channel", "Канал"), render: (reminder) => <span title={`ID ${reminder.channelId}`}>{channelOf(reminder)}</span> },
  { key: "pings", header: t("Mentions", "Згадки"), render: (reminder) => <Pings labels={reminder.roles} /> },
  {
    key: "by",
    header: t("Created by", "Хто створив"),
    kind: "dim",
    render: (reminder) => (reminder.createdBy ? <span title={`Discord ID ${reminder.createdBy}`}>{reminder.createdByName ?? reminder.createdBy}</span> : t("unknown", "невідомо")),
  },
];

/**
 * The reminder dialog. A closed dialog stays on the page with what was typed: opening the same
 * one again (a new reminder, or an edit of the same reminder) brings the draft back, so an
 * Escape or a tap beside the dialog loses nothing. `round` starts a fresh form; `finished`:
 * the draft was saved, or thrown away with Cancel; `touched`: something was typed in it.
 */
interface FormState {
  open: boolean;
  editing: ServerReminder | null;
  round: number;
  finished: boolean;
  touched: boolean;
}

export function ServerRemindersPage() {
  const { id } = useParams();
  const navigate = useNavigate();
  const location = useLocation();
  const scope = useScope();
  const page = `${scope.base}/reminders`;
  const [state, setState] = useState<"active" | "all">("active");
  const address = `${scope.api}/reminders${state === "all" ? "?state=all" : ""}`;
  const { data, error, reload } = useApi<ServerReminders>(address);
  // The form: closed, a new reminder, or one being edited. It stays on the page while the
  // bot works, so a closed dialog still reports how it ended.
  const [form, setForm] = useState<FormState>({ open: false, editing: null, round: 0, finished: false, touched: false });
  // The reminder being cancelled: like the form, it stays while the bot works.
  const [cancelling, setCancelling] = useState<{ reminder: ServerReminder; open: boolean; round: number } | null>(null);
  // Tells an open drawer that its reminder changed.
  const [changes, setChanges] = useState(0);
  const changed = () => {
    reload();
    setChanges((count) => count + 1);
  };

  const fresh = (editing: ServerReminder | null) => (current: FormState): FormState => ({ open: true, editing, round: current.round + 1, finished: false, touched: false });
  const openNew = () => setForm((current) => (current.round > 0 && current.editing === null && current.touched && !current.finished ? { ...current, open: true } : fresh(null)(current)));
  const openEdit = (reminder: ServerReminder) =>
    setForm((current) => (current.editing?.id === reminder.id && current.touched && !current.finished ? { ...current, open: true } : fresh(reminder)(current)));

  // Event pings are the section below the list; a link to reminders#event-pings (from the
  // calendar, the settings or the line above the list) brings it into view. The section and
  // the list load on their own, so the page scrolls once both are there and hold their height.
  const [pingsReady, setPingsReady] = useState(false);
  const scrolled = useRef<string | null>(null);
  const listReady = Boolean(data || error);
  useEffect(() => {
    if (location.hash !== "#event-pings" || !listReady || !pingsReady || scrolled.current === location.key) return;
    scrolled.current = location.key;
    requestAnimationFrame(() => document.getElementById("event-pings")?.scrollIntoView({ block: "start" }));
  }, [location.hash, location.key, listReady, pingsReady]);

  const zone = data?.timeZone;
  const now = zone ? nowIn(zone) : null;
  // The pings the bot wrote from the event pings and has not sent yet (a day ahead at most).
  const pingsDue = data ? data.reminders.filter((reminder) => reminder.fromCalendar && reminder.isActive).length : 0;

  return (
    <div className={id ? "layout with-drawer" : "layout"}>
      <main className="page">
        <div className="page-head">
          <div>
            <h1>{t("Reminders", "Нагадування")}</h1>
            <p>
              {t(
                "Messages the bot posts in this server's channels at a set time, once or on repeat: the same reminders as /reminders in Discord.",
                "Повідомлення, які бот надсилає в канали цього сервера у призначений час, один раз або з повтором: ті самі нагадування, що й /reminders у Discord.",
              )}
            </p>
          </div>
          <Button variant="primary" disabled={!data} onClick={openNew}>
            {t("New reminder", "Нове нагадування")}
          </Button>
        </div>
        {zone && (
          <p className="zone-note">
            {t("Times here are on the server's clock:", "Час тут за годинником сервера:")} <strong>{zone}</strong>
            {now ? t(` (${now.time} there now).`, ` (зараз там ${now.time}).`) : "."} <Link to={`${scope.base}/settings`}>{t("Change the time zone in the settings", "Змінити часовий пояс у налаштуваннях")}</Link>
          </p>
        )}
        {data && (
          <p className="zone-note pings-note">
            {t("Pings before calendar events:", "Сповіщення перед подіями календаря:")}{" "}
            {pingsDue > 0
              ? t(`${num(pingsDue)} upcoming in the list`, `${plural(pingsDue, ["найближче", "найближчі"], ["найближче", "найближчі", "найближчих"])} у списку`)
              : t("none upcoming", "найближчих немає")}
            {" · "}
            <Link to={`${page}#event-pings`}>{t("Event pings settings ↓", "Налаштування сповіщень ↓")}</Link>
          </p>
        )}
        <div className="toolbar">
          <select className="field" aria-label={t("Which reminders", "Які нагадування")} value={state} onChange={(event) => setState(event.target.value as "active" | "all")}>
            <option value="active">{t("Active", "Активні")}</option>
            <option value="all">{t("All, with sent and cancelled", "Усі, з надісланими та скасованими")}</option>
          </select>
          <span className="spacer" />
          {data && <span className="count">{reminders(data.reminders.length)}</span>}
        </div>
        {error && !data ? (
          <Failure message={error} retry={reload} />
        ) : !data ? (
          <Loading />
        ) : data.reminders.length === 0 ? (
          <Empty
            title={state === "active" ? t("No active reminders", "Активних нагадувань немає") : t("No reminders yet", "Нагадувань ще немає")}
            actions={
              <Button variant="primary" onClick={openNew}>
                {t("New reminder", "Нове нагадування")}
              </Button>
            }
          >
            {state === "active"
              ? t("Create one here or with /reminders in Discord. Sent and cancelled ones are under “All”.", "Створіть його тут або командою /reminders у Discord. Надіслані та скасовані є під «Усі».")
              : t("Create one here or with /reminders in Discord.", "Створіть його тут або командою /reminders у Discord.")}
          </Empty>
        ) : (
          <Table
            label={t("Reminders", "Нагадування")}
            columns={COLUMNS}
            rows={data.reminders}
            rowKey={(reminder) => reminder.id}
            selectedKey={id}
            rowHref={(reminder) => `${page}/${reminder.id}`}
          />
        )}
        <EventPings onChanged={changed} onReady={() => setPingsReady(true)} />
      </main>
      {id && (
        <ReminderDrawer
          key={id}
          id={id}
          changes={changes}
          pingsLink={`${page}#event-pings`}
          onClose={() => navigate(page)}
          onEdit={openEdit}
          onCancel={(reminder) => setCancelling((current) => ({ reminder, open: true, round: (current?.round ?? 0) + 1 }))}
        />
      )}
      {data && (
        <ReminderForm
          key={form.round}
          open={form.open}
          editing={form.editing}
          zone={data.timeZone}
          channels={data.channels}
          onOpen={() => setForm((current) => ({ ...current, open: true }))}
          onClose={() => setForm((current) => ({ ...current, open: false }))}
          onDiscard={() => setForm((current) => ({ ...current, open: false, round: current.round + 1, finished: true, touched: false }))}
          onTouched={(touched) => setForm((current) => (current.touched === touched ? current : { ...current, touched }))}
          onSaved={() => setForm((current) => ({ ...current, finished: true }))}
          onChanged={changed}
        />
      )}
      {cancelling && (
        <CancelReminder
          key={cancelling.round}
          open={cancelling.open}
          reminder={cancelling.reminder}
          onOpen={() => setCancelling((current) => current && { ...current, open: true })}
          onClose={() => setCancelling((current) => current && { ...current, open: false })}
          onChanged={changed}
        />
      )}
    </div>
  );
}

const shorten = (text: string): string => (text.length > 80 ? `${text.slice(0, 80)}…` : text);

interface DrawerProps {
  id: string;
  /** Grows when a reminder was saved or cancelled: read this one again. */
  changes: number;
  /** Where the event pings are set: a ping's drawer leads there. */
  pingsLink: string;
  onClose: () => void;
  onEdit: (reminder: ServerReminder) => void;
  onCancel: (reminder: ServerReminder) => void;
}

function ReminderDrawer({ id, changes, pingsLink, onClose, onEdit, onCancel }: DrawerProps) {
  const scope = useScope();
  const { data, error, reload } = useApi<ServerReminder>(`${scope.api}/reminders/${encodeURIComponent(id)}`);
  const seen = useRef(changes);
  useEffect(() => {
    if (seen.current === changes) return;
    seen.current = changes;
    reload();
  }, [changes, reload]);
  const reminder = data?.id === id ? data : undefined;

  return (
    <Drawer title={t("Reminder", "Нагадування")} subtitle={reminder ? channelOf(reminder) : undefined} onClose={onClose}>
      {error && !reminder ? (
        <Failure message={error} retry={reload} />
      ) : !reminder ? (
        <Loading />
      ) : (
        <>
          {reminder.events.length > 0 && (
            <p className="reminder-events">
              <EventArtStack events={reminder.events} small={false} />
            </p>
          )}
          <blockquote className="reminder-text">{messageText(reminder.message)}</blockquote>
          <dl className="props">
            <dt>{t("State", "Стан")}</dt>
            <dd>
              <ReminderState reminder={reminder} />
            </dd>
            <dt>{reminder.isActive ? t("Next time", "Наступний раз") : t("Was set for", "Було призначено на")}</dt>
            <dd>
              {onServerClock(reminder.localTime)}
              <ClockNote zone={reminder.timeZone} moment={reminder.reminderTime} />
            </dd>
            <dt>{t("Repeats", "Повтор")}</dt>
            <dd>{repeatWords(reminder.repeatEveryDays)}</dd>
            <dt>{t("Channel", "Канал")}</dt>
            <dd>
              <span title={`ID ${reminder.channelId}`}>{channelOf(reminder)}</span>
            </dd>
            <dt>{t("Mentions", "Згадки")}</dt>
            <dd>
              <Pings labels={reminder.roles} />
            </dd>
            <dt>{t("Created by", "Хто створив")}</dt>
            <dd>
              {reminder.createdBy ? (
                <>
                  {reminder.createdByName ?? t("Name unknown", "Ім'я невідоме")}
                  <span className="sub">
                    Discord ID <CopyId value={reminder.createdBy} />
                  </span>
                </>
              ) : (
                <span className="dim">{t("unknown", "невідомо")}</span>
              )}
            </dd>
            <dt>{t("Created", "Створено")}</dt>
            <dd>{dateTime(reminder.createdAt)}</dd>
            <dt>{t("Last sent", "Надіслано востаннє")}</dt>
            <dd>{reminder.lastSentAt ? <When iso={reminder.lastSentAt} /> : <span className="dim">{t("not yet", "ще ні")}</span>}</dd>
            {reminder.lastError && (
              <>
                <dt>{t("Last error", "Остання помилка")}</dt>
                <dd className="bad-text">{reminder.lastError}</dd>
              </>
            )}
          </dl>
          {reminder.isActive ? (
            <div className="manage">
              <div className="manage-actions">
                {!reminder.fromCalendar && <Button onClick={() => onEdit(reminder)}>{t("Edit", "Змінити")}</Button>}
                <Button variant="destructive" onClick={() => onCancel(reminder)}>
                  {t("Cancel reminder", "Скасувати нагадування")}
                </Button>
              </div>
              <span className="form-hint">
                {reminder.fromCalendar ? (
                  <>
                    {t("The bot wrote this ping from the server's event pings: change them under", "Бот створив це сповіщення з налаштувань сповіщень про події: змінюйте їх у розділі")}{" "}
                    <Link to={pingsLink}>{t("Event pings", "«Сповіщення про події»")}</Link>.{" "}
                    {t("A cancelled ping is not written again.", "Скасоване сповіщення не буде створено знову.")}
                  </>
                ) : (
                  t("The text, the time and the repeat can be changed; the channel can't: for another channel, create a new reminder.", "Змінити можна текст, час і повтор; канал змінити не можна: для іншого каналу створіть нове нагадування.")
                )}
              </span>
            </div>
          ) : (
            <p className="manage-note">
              {t("This reminder is off: it was sent, or someone cancelled it. It can't be changed or switched back on.", "Це нагадування вимкнено: його надіслано або хтось його скасував. Змінити чи ввімкнути його знову не можна.")}
            </p>
          )}
        </>
      )}
    </Drawer>
  );
}

// --- cancelling -----------------------------------------------------------------------------

interface CancelProps {
  open: boolean;
  reminder: ServerReminder;
  onOpen: () => void;
  onClose: () => void;
  /** The reminder was cancelled, or may have been: read the reminders again. */
  onChanged: () => void;
}

/**
 * Cancelling is work for the bot, like an edit: it asks Discord whether the manager may
 * write in the reminder's channel. Confirm, wait for the bot, then read the reminder again.
 */
function CancelReminder({ open, reminder, onOpen, onClose, onChanged }: CancelProps) {
  const scope = useScope();
  const toast = useToast();
  const openNow = useRef(open);
  openNow.current = open;

  const run = useBotJob<ReminderCancelled>(scope.api, (job) => {
    // Cancelled, refused or unknown: what the page shows is read again.
    onChanged();
    if (job?.status === "done") {
      toast.good(t("The reminder is cancelled.", "Нагадування скасовано."));
      onClose();
    } else if (!openNow.current) {
      toast.bad(t("The reminder was not cancelled, or the bot's answer didn't arrive.", "Нагадування не скасовано, або відповідь бота не надійшла."), { action: { label: t("Details", "Докладніше"), onClick: onOpen } });
    }
  });

  const cancel = () => run.start(() => send<JobView<ReminderCancelled>>("POST", `${scope.api}/reminders/${reminder.id}/cancel`));

  const working = run.phase === "sending" || run.phase === "waiting" || run.phase === "running";
  const refusedCode = run.refusal instanceof ApiError ? run.refusal.code : run.failure?.code;
  const gone = refusedCode === "reminder_gone";
  // A 409 before any job: the page's picture was old.
  const refusedNow = run.refusal !== undefined;
  useEffect(() => {
    if (refusedNow) onChanged();
    // Once per refusal.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [refusedNow]);

  const OWN: Record<string, string> = {
    cannot_post: t(
      `You can't send messages in ${channelOf(reminder)} in Discord, so you can't cancel a reminder there either. Ask a manager who can write in that channel.`,
      `Ви не можете писати в ${channelOf(reminder)} у Discord, тож не можете й скасувати там нагадування. Попросіть менеджера, який може писати в цьому каналі.`,
    ),
    bot_cannot_post: t("The bot has no access to this reminder's channel, so it could not check your rights there. Nothing was changed.", "Бот не має доступу до каналу цього нагадування, тож не зміг перевірити там ваші права. Нічого не змінено."),
    channel_gone: t("The reminder's channel is not in the server any more. The bot stops such a reminder by itself the next time it is due.", "Каналу цього нагадування вже немає на сервері. Таке нагадування бот сам зупинить, коли настане його час."),
    reminder_gone: t("This reminder is no longer active: it was sent or cancelled meanwhile.", "Це нагадування вже не активне: його тим часом надіслано або скасовано."),
    timeout: t(
      "The bot didn't finish in time, so it is not known whether the reminder was cancelled. The page shows it as it is now: look at its state before trying again.",
      "Бот не встиг завершити, тож невідомо, чи нагадування скасовано. Сторінка показує його таким, яким воно є зараз: перевірте його стан, перш ніж пробувати ще раз.",
    ),
  };

  let body: ReactNode;
  let footer: ReactNode;
  if (working && run.phase !== "sending") {
    body = (
      <JobWaiting running={run.phase === "running"} waited={run.waited} working={t("The bot is cancelling the reminder…", "Бот скасовує нагадування…")}>
        {t("Usually a few seconds: the bot checks with Discord that you may write in the reminder's channel.", "Зазвичай кілька секунд: бот звіряє з Discord, що ви можете писати в каналі нагадування.")}
      </JobWaiting>
    );
    footer = <Button onClick={onClose}>{t("Close and keep going", "Закрити і продовжити")}</Button>;
  } else if (run.phase === "failed" && run.failure) {
    const unknown = run.failure.code === "timeout" || run.failure.code === "lost";
    body = (
      <JobFailed title={unknown ? t("The bot's answer didn't arrive", "Відповідь бота не надійшла") : gone ? t("Nothing left to cancel", "Скасовувати вже нічого") : t("The reminder was not cancelled", "Нагадування не скасовано")}>
        {run.failure.code === "lost" ? `${run.failure.message ?? ""} ${t("The page shows the reminder as it is now.", "Сторінка показує нагадування таким, яким воно є зараз.")}` : failureText(run.failure, OWN)}
      </JobFailed>
    );
    footer = (
      <>
        <Button onClick={onClose} data-autofocus="">
          {t("Close", "Закрити")}
        </Button>
        {!gone && run.failure.code !== "cannot_post" && (
          <Button variant="destructive" onClick={cancel}>
            {t("Try again", "Спробувати ще раз")}
          </Button>
        )}
      </>
    );
  } else {
    body = (
      <>
        <p>
          {t(
            `The bot will not post “${shorten(reminder.message)}” in ${channelOf(reminder)} any more. A cancelled reminder can't be switched back on: you would create it again.`,
            `Бот більше не надсилатиме «${shorten(reminder.message)}» у ${channelOf(reminder)}. Скасоване нагадування не можна ввімкнути знову: його доведеться створити наново.`,
          )}
        </p>
        {refusedNow && (
          <p className="form-notice warn" role="alert">
            {tooManyJobs(run.refusal) ?? (gone ? OWN.reminder_gone : run.refusal instanceof Error ? run.refusal.message : String(run.refusal))}
          </p>
        )}
      </>
    );
    footer = (
      <>
        <Button disabled={working} onClick={onClose} data-autofocus="">
          {gone ? t("Close", "Закрити") : t("Keep it", "Залишити")}
        </Button>
        {!gone && (
          <Button variant="destructive" busy={working} onClick={cancel}>
            {t("Yes, cancel it", "Так, скасувати")}
          </Button>
        )}
      </>
    );
  }

  return (
    <Modal open={open} title={run.phase === "idle" ? t("Cancel this reminder?", "Скасувати це нагадування?") : t("Cancelling the reminder", "Скасування нагадування")} onClose={() => run.phase !== "sending" && onClose()} footer={footer}>
      {body}
    </Modal>
  );
}

// --- the form -------------------------------------------------------------------------------

type FieldName = "channel" | "when" | "message" | "repeat";

/** Which field a refusal is about, and what to say there. */
function refusalOf(code: string | undefined, zone: string, editing: boolean): { field: FieldName | null; text: string } | null {
  switch (code) {
    case "unknown_channel":
    case "channel_gone":
      return { field: "channel", text: t("This channel is not a text or announcement channel of this server any more. Choose another one.", "Цей канал уже не є текстовим каналом чи каналом оголошень цього сервера. Оберіть інший.") };
    case "cannot_post":
      return {
        field: "channel",
        text: editing
          ? t(
              "You can't send messages in this channel in Discord, so you can't change the bot's posts there either. Ask a manager who can write in that channel.",
              "Ви не можете писати в цьому каналі в Discord, тож не можете й змінювати там повідомлення бота. Попросіть менеджера, який може писати в цьому каналі.",
            )
          : t(
              "You can't send messages in this channel in Discord, so you can't schedule the bot's posts there either. Choose a channel you can write in.",
              "Ви не можете писати в цьому каналі в Discord, тож не можете й призначати там повідомлення бота. Оберіть канал, де ви можете писати.",
            ),
      };
    case "bot_cannot_post":
      return {
        field: "channel",
        text: editing
          ? t(
              "The bot can't send messages in this channel, so the reminder can't be delivered. Give the bot View Channel and Send Messages there in Discord, then save again.",
              "Бот не може писати в цьому каналі, тож нагадування не може бути доставлено. Дайте боту в Discord права «Переглядати канал» і «Надсилати повідомлення», а тоді збережіть ще раз.",
            )
          : t(
              "The bot can't send messages in this channel, so the reminder could never be delivered. Give the bot View Channel and Send Messages there in Discord, or choose another channel.",
              "Бот не може писати в цьому каналі, тож нагадування ніколи не було б доставлено. Дайте боту в Discord права «Переглядати канал» і «Надсилати повідомлення» або оберіть інший канал.",
            ),
      };
    case "invalid_time":
      return { field: "when", text: t("Enter both the date and the time.", "Введіть і дату, і час.") };
    case "time_does_not_exist":
      return {
        field: "when",
        text: t(`This time doesn't exist in ${zone}: the clocks skip that hour when summer time starts. Choose an hour later.`, `Такого часу в ${zone} не існує: цю годину годинники пропускають, коли починається літній час. Оберіть на годину пізніше.`),
      };
    case "time_is_ambiguous":
      return {
        field: "when",
        text: t(`This time comes twice in ${zone}: the clocks repeat that hour when summer time ends. Choose an hour earlier or later.`, `Цей час у ${zone} настає двічі: цю годину годинники повторюють, коли закінчується літній час. Оберіть на годину раніше або пізніше.`),
      };
    case "time_in_past":
      return { field: "when", text: t(`This time has already passed on the server's clock (${zone}). Choose a later one.`, `Цей час за годинником сервера (${zone}) уже минув. Оберіть пізніший.`) };
    case "invalid_message":
      return { field: "message", text: t(`Write the text: from 1 to ${num(LONGEST_MESSAGE)} characters.`, `Напишіть текст: від 1 до ${num(LONGEST_MESSAGE)} символів.`) };
    case "invalid_repeat":
      return { field: "repeat", text: t(`A repeat is from 1 to ${MOST_DAYS} days.`, `Повтор: від 1 до ${MOST_DAYS} днів.`) };
    case "invalid_time_zone":
      return { field: null, text: t("The server's stored time zone is not valid, so the bot can't read the time. Set the time zone in the settings first.", "Збережений часовий пояс сервера недійсний, тож бот не може прочитати час. Спершу задайте часовий пояс у налаштуваннях.") };
    case "reminder_gone":
      return { field: null, text: t("This reminder is no longer active: it was sent or cancelled meanwhile. Nothing was changed.", "Це нагадування вже не активне: його тим часом надіслано або скасовано. Нічого не змінено.") };
    default:
      return null;
  }
}

function warningText(warning: { code: string; message: string }): string {
  if (warning.code === "ping_dropped") {
    return t(
      "You may not mention @everyone in this channel, so the reminder will be posted without pinging anyone.",
      "Ви не можете згадувати @everyone у цьому каналі, тож нагадування буде надіслано без згадки.",
    );
  }
  if (warning.code === "bot_cannot_ping") {
    return t(
      "The bot may not mention @everyone in this channel: the reminder will be posted, but nobody gets a notification. Give the bot “Mention @everyone, @here and All Roles” there to change that.",
      "Бот не може згадувати @everyone у цьому каналі: нагадування буде надіслано, але сповіщення ніхто не отримає. Щоб це змінити, дайте боту там право «Згадувати @everyone, @here та всі ролі».",
    );
  }
  return warning.message;
}

interface FormProps {
  open: boolean;
  /** The reminder being changed; null: a new one. */
  editing: ServerReminder | null;
  zone: string;
  channels: ChannelRow[];
  onOpen: () => void;
  /** Closed with what is typed kept: Escape, a tap beside the dialog, "Done", "Close and keep going". */
  onClose: () => void;
  /** Closed with Cancel: what is typed is thrown away. */
  onDiscard: () => void;
  /** Whether anything was typed that is not saved: the page brings such a draft back. */
  onTouched: (touched: boolean) => void;
  /** The bot saved the reminder: the next dialog starts afresh. */
  onSaved: () => void;
  /** Something was saved, or may have been: read the reminders again. */
  onChanged: () => void;
}

const REPEATS = ["0", "1", "7", "14"];

function ReminderForm({ open, editing, zone, channels, onOpen, onClose, onDiscard, onTouched, onSaved, onChanged }: FormProps) {
  const scope = useScope();
  const toast = useToast();
  const start = useMemo(() => {
    if (editing) {
      const [day, time = ""] = editing.localTime.split(" ");
      return { day, time };
    }
    const next = nowIn(zone, 1);
    return next ? { day: next.day, time: `${next.time.slice(0, 2)}:00` } : { day: "", time: "" };
  }, [editing, zone]);

  const [channel, setChannel] = useState(editing?.channelId ?? "");
  const [day, setDay] = useState(start.day);
  const [time, setTime] = useState(start.time);
  const [message, setMessage] = useState(editing?.message ?? "");
  const startRepeat = String(editing?.repeatEveryDays ?? 0);
  const [repeat, setRepeat] = useState(REPEATS.includes(startRepeat) ? startRepeat : "custom");
  const [everyDays, setEveryDays] = useState(REPEATS.includes(startRepeat) ? "3" : startRepeat);
  /** The preview the bot made of the form as it is now; any edit throws it away. */
  const [checked, setChecked] = useState<ReminderResult | null>(null);
  const [saved, setSaved] = useState<ReminderResult | null>(null);
  const [tried, setTried] = useState(false);
  const asked = useRef<"preview" | "save">("preview");
  const openNow = useRef(open);
  openNow.current = open;

  const run = useBotJob<ReminderResult>(scope.api, (job: JobView<ReminderResult> | undefined) => {
    const details = { action: { label: t("Details", "Докладніше"), onClick: onOpen } };
    if (job?.status === "done" && job.result) {
      if (job.result.saved) {
        setSaved(job.result);
        onSaved();
        onChanged();
        if (!openNow.current) toast.good(editing ? t("The reminder is changed.", "Нагадування змінено.") : t("The reminder is created.", "Нагадування створено."), details);
      } else {
        setChecked(job.result);
        if (!openNow.current) toast.good(t("The reminder is checked and ready to save.", "Нагадування перевірено, його можна зберігати."), details);
      }
      return;
    }
    // A save that did not answer may have been made: the list is read again.
    if (asked.current === "save") onChanged();
    if (!openNow.current) toast.bad(t("The reminder was not saved, or the bot's answer didn't arrive.", "Нагадування не збережено, або відповідь бота не надійшла."), details);
  });

  const working = run.phase === "sending" || run.phase === "waiting" || run.phase === "running";
  const text = message.trim();
  const days = repeat === "custom" ? Number(everyDays) : Number(repeat);
  const chosen = channels.find((entry) => entry.id === channel);

  // What is typed and not saved: leaving the page asks first, and the page keeps the draft.
  const touched =
    !saved &&
    (channel !== (editing?.channelId ?? "") ||
      day !== start.day ||
      time !== start.time ||
      message !== (editing?.message ?? "") ||
      repeat !== (REPEATS.includes(startRepeat) ? startRepeat : "custom") ||
      everyDays !== (REPEATS.includes(startRepeat) ? "3" : startRepeat));
  useUnsavedChanges(touched);
  const onTouchedNow = useRef(onTouched);
  onTouchedNow.current = onTouched;
  useEffect(() => {
    onTouchedNow.current(touched);
  }, [touched]);

  // The typed time on the visitor's own clock, while they type; and whether it has passed.
  const moment = day && time ? serverClockToDate(day, time, zone) : null;
  const unchangedTime = editing !== null && `${day} ${time}` === editing.localTime;

  const local: Partial<Record<FieldName, string>> = {};
  if (!editing && !channel) local.channel = t("Choose the channel to post in.", "Оберіть канал, куди надсилати.");
  if (!day || !time) local.when = t("Enter both the date and the time.", "Введіть і дату, і час.");
  // Said at once, not only after Check: a past time is the mistake a zone mix-up makes.
  const past = moment !== null && !unchangedTime && moment.getTime() <= Date.now() ? t(`This time has already passed on the server's clock (${zone}). Choose a later one.`, `Цей час за годинником сервера (${zone}) уже минув. Оберіть пізніший.`) : undefined;
  if (past) local.when = past;
  if (text.length === 0) local.message = t("Write what the bot should post.", "Напишіть, що бот має надіслати.");
  else if (text.length > LONGEST_MESSAGE) local.message = t(`The text is ${num(text.length)} characters; the most is ${num(LONGEST_MESSAGE)}.`, `У тексті ${num(text.length)} символів; найбільше ${num(LONGEST_MESSAGE)}.`);
  if (repeat === "custom" && (!/^\d{1,3}$/.test(everyDays.trim()) || days < 1 || days > MOST_DAYS)) local.repeat = t(`Enter a whole number of days, from 1 to ${MOST_DAYS}.`, `Введіть ціле число днів, від 1 до ${MOST_DAYS}.`);
  const localOk = Object.keys(local).length === 0;

  // What the API or the bot refused, put at its field.
  const refusedCode = run.refusal instanceof ApiError ? run.refusal.code : run.failure?.code;
  const refused = refusalOf(refusedCode, zone, editing !== null);
  const at = (field: FieldName): string | undefined =>
    (tried ? local[field] : undefined) ?? (field === "when" ? past : undefined) ?? (refused?.field === field ? refused.text : undefined);

  const edit = <Value,>(set: (value: Value) => void) => (value: Value) => {
    set(value);
    setChecked(null);
    if (run.phase !== "idle" || run.refusal) run.reset();
  };

  const ask = (preview: boolean) => {
    setTried(true);
    if (!localOk) return;
    asked.current = preview ? "preview" : "save";
    const when = `${day} ${time}`;
    const body = editing
      ? { ...(when === editing.localTime ? {} : { when }), message: text, repeatEveryDays: days || null, preview }
      : { channelId: channel, when, message: text, repeatEveryDays: days || null, preview };
    run.start(() => (editing ? send("PATCH", `${scope.api}/reminders/${editing.id}`, body) : send("POST", `${scope.api}/reminders`, body)));
  };

  const title = editing ? t("Change the reminder", "Змінити нагадування") : t("New reminder", "Нове нагадування");

  // Why the last request did not go through, when no field takes it.
  // (On the preview step there are no fields: everything is said in one place.)
  const atField = !checked && Boolean(refused?.field);
  let general: ReactNode = null;
  if (run.refusal !== undefined && !atField) {
    const problem = run.refusal;
    general = (
      <p className="form-notice warn" role="alert">
        {tooManyJobs(problem) ?? refused?.text ?? (problem instanceof Error ? problem.message : String(problem))}
        {refusedCode === "invalid_time_zone" && (
          <>
            {" "}
            <Link to={`${scope.base}/settings`}>{t("Open the settings", "Відкрити налаштування")}</Link>
          </>
        )}
      </p>
    );
  } else if (run.phase === "failed" && run.failure && !atField) {
    const unknown = run.failure.code === "timeout" || run.failure.code === "lost";
    general = (
      <JobFailed title={unknown ? t("The bot's answer didn't arrive", "Відповідь бота не надійшла") : asked.current === "save" ? t("The reminder was not saved", "Нагадування не збережено") : t("The reminder could not be checked", "Нагадування не вдалося перевірити")}>
        {refused?.text ??
          failureText(run.failure, {
            timeout:
              asked.current === "save"
                ? t(
                    "The bot didn't finish in time, so it is not known whether the reminder was saved. The list on the page is loaded again: look for it there before saving once more.",
                    "Бот не встиг завершити, тож невідомо, чи нагадування збережено. Список на сторінці завантажено наново: пошукайте його там, перш ніж зберігати ще раз.",
                  )
                : t("The bot didn't finish the check in time. Nothing was saved: try again.", "Бот не встиг завершити перевірку. Нічого не збережено: спробуйте ще раз."),
          })}
        {run.failure.code === "lost" && asked.current === "save" && " " + t("The list on the page is loaded again: look for the reminder there before saving once more.", "Список на сторінці завантажено наново: пошукайте нагадування там, перш ніж зберігати ще раз.")}
      </JobFailed>
    );
  }

  let body: ReactNode;
  let footer: ReactNode;

  if (saved) {
    body = (
      <div className="outcome">
        <div className="outcome-group good" role="status">
          <strong>{editing ? t("The reminder is changed", "Нагадування змінено") : t("The reminder is created", "Нагадування створено")}</strong>
          <p>
            {t(
              `The bot will post it in ${channelName(channels, saved.channelId, editing)} on ${onServerClock(saved.localTime)} (${saved.timeZone}), ${repeatWords(saved.repeatEveryDays)}.`,
              `Бот надішле його в ${channelName(channels, saved.channelId, editing)} ${onServerClock(saved.localTime)} (${saved.timeZone}), ${repeatWords(saved.repeatEveryDays)}.`,
            )}
          </p>
        </div>
        <Outcome result={saved} />
      </div>
    );
    footer = (
      <Button variant="primary" onClick={onClose} data-autofocus="">
        {t("Done", "Готово")}
      </Button>
    );
  } else if (working) {
    body = (
      <JobWaiting running={run.phase === "running"} waited={run.waited} working={asked.current === "save" ? t("The bot is saving the reminder…", "Бот зберігає нагадування…") : t("The bot is checking the reminder with Discord…", "Бот звіряє нагадування з Discord…")}>
        {t("Usually a few seconds. You can close this window: the result will show up here on the page.", "Зазвичай кілька секунд. Це вікно можна закрити: результат з'явиться тут, на сторінці.")}
      </JobWaiting>
    );
    footer = <Button onClick={onClose}>{t("Close and keep going", "Закрити і продовжити")}</Button>;
  } else if (checked) {
    body = (
      <div className="form">
        <p className="form-notice">
          {t("This is what the bot will do. Nothing is saved yet.", "Ось що зробить бот. Поки що нічого не збережено.")}
        </p>
        <blockquote className="reminder-text">{checked.message}</blockquote>
        <dl className="props">
          <dt>{t("When", "Коли")}</dt>
          <dd>
            {onServerClock(checked.localTime)}
            <ClockNote zone={checked.timeZone} moment={checked.time} />
          </dd>
          <dt>{t("Repeats", "Повтор")}</dt>
          <dd>{repeatWords(checked.repeatEveryDays)}</dd>
          <dt>{t("Channel", "Канал")}</dt>
          <dd>{channelName(channels, checked.channelId, editing)}</dd>
          <dt>{t("Mentions", "Згадки")}</dt>
          <dd>
            <Pings labels={checked.pings} />
          </dd>
        </dl>
        <div className="outcome">
          <Outcome result={checked} />
        </div>
        {general}
      </div>
    );
    footer = (
      <>
        <Button
          onClick={() => {
            setChecked(null);
            run.reset();
          }}
        >
          {t("Back to the form", "Назад до форми")}
        </Button>
        <Button variant="primary" onClick={() => ask(false)} data-autofocus="">
          {editing ? t("Save the changes", "Зберегти зміни") : t("Create the reminder", "Створити нагадування")}
        </Button>
      </>
    );
  } else {
    body = (
      <div className="form">
        {editing ? (
          <div className="form-field">
            <span className="form-label">{t("Channel", "Канал")}</span>
            <span className="settings-fixed">{channelOf(editing)}</span>
            {at("channel") ? (
              <span className="form-error" role="alert">
                {at("channel")}
              </span>
            ) : (
              <span className="form-hint">{t("The channel of a reminder can't be changed.", "Канал нагадування змінити не можна.")}</span>
            )}
          </div>
        ) : (
          <SelectField
            label={t("Channel", "Канал")}
            value={channel}
            onChange={(event) => edit(setChannel)(event.target.value)}
            error={at("channel")}
            warning={
              chosen?.botCanPost === false
                ? t("The bot can't post in this channel now: a reminder here will be refused until the bot gets View Channel and Send Messages there.", "Зараз бот не може писати в цьому каналі: нагадування тут буде відхилено, доки бот не отримає там права «Переглядати канал» і «Надсилати повідомлення».")
                : undefined
            }
            hint={t("A text or announcement channel where you can write yourself.", "Текстовий канал або канал оголошень, де ви самі можете писати.")}
            data-autofocus=""
          >
            <option value="">{t("Choose a channel", "Оберіть канал")}</option>
            <ChannelOptions channels={channels} />
          </SelectField>
        )}
        <fieldset className="when">
          <legend className="form-label">{t(`When, on the server's clock (${zone})`, `Коли, за годинником сервера (${zone})`)}</legend>
          <div className="when-fields">
            <input className="field" type="date" aria-label={t("Date", "Дата")} aria-invalid={at("when") ? true : undefined} value={day} onChange={(event) => edit(setDay)(event.target.value)} />
            <input className="field" type="time" aria-label={t("Time", "Час")} aria-invalid={at("when") ? true : undefined} value={time} onChange={(event) => edit(setTime)(event.target.value)} />
          </div>
          {at("when") ? (
            <span className="form-error" role="alert">
              {at("when")}
            </span>
          ) : (
            <span className="form-hint">
              {editing
                ? t("Leave it as it is to keep the reminder's time.", "Залиште як є, щоб зберегти час нагадування.")
                : t("Not your own clock: the time zone set for this server in the settings.", "Не ваш власний годинник: часовий пояс, заданий для цього сервера в налаштуваннях.")}
              {moment && !sameClock(zone, moment.toISOString()) && (
                <>
                  {" "}
                  <strong>{t(`That is ${dateTime(moment.toISOString())} your time.`, `Це ${dateTime(moment.toISOString())} за вашим часом.`)}</strong>
                </>
              )}
            </span>
          )}
        </fieldset>
        <TextArea
          label={t("Text", "Текст")}
          rows={4}
          value={message}
          onChange={(event) => edit(setMessage)(event.target.value)}
          error={at("message")}
          hint={t(`${num(text.length)} of ${num(LONGEST_MESSAGE)} characters. The bot posts it as written.`, `${num(text.length)} з ${num(LONGEST_MESSAGE)} символів. Бот надсилає його як написано.`)}
          data-autofocus={editing ? "" : undefined}
        />
        <div className="repeat-fields">
          <SelectField label={t("Repeat", "Повтор")} value={repeat} onChange={(event) => edit(setRepeat)(event.target.value)}>
            <option value="0">{t("Once", "Один раз")}</option>
            <option value="1">{t("Every day", "Щодня")}</option>
            <option value="7">{t("Every week", "Щотижня")}</option>
            <option value="14">{t("Every two weeks", "Кожні два тижні")}</option>
            <option value="custom">{t("Every … days", "Кожні … днів")}</option>
          </SelectField>
          {repeat === "custom" && (
            <TextField
              label={t("Days between posts", "Днів між повідомленнями")}
              inputMode="numeric"
              autoComplete="off"
              value={everyDays}
              onChange={(event) => edit(setEveryDays)(event.target.value)}
              error={at("repeat")}
              hint={t(`From 1 to ${MOST_DAYS}.`, `Від 1 до ${MOST_DAYS}.`)}
            />
          )}
        </div>
        <p className="form-notice">
          {editing
            ? t(
                "The reminder keeps the mentions it has, minus any you may not use in its channel. The next step shows who will be pinged before anything is saved.",
                "Нагадування зберігає свої згадки, окрім тих, якими ви не можете користуватися в його каналі. Наступний крок покаже, кого буде згадано, перш ніж щось зберегти.",
              )
            : t(
                "A new reminder pings @everyone when you may mention everyone in that channel, and nobody otherwise. The next step shows which it is before anything is saved.",
                "Нове нагадування згадує @everyone, якщо ви можете згадувати всіх у цьому каналі, а інакше нікого. Наступний крок покаже, як саме буде, перш ніж щось зберегти.",
              )}
        </p>
        {general}
      </div>
    );
    footer = (
      <>
        <Button onClick={onDiscard}>{t("Cancel", "Скасувати")}</Button>
        <Button variant="primary" onClick={() => ask(true)}>
          {t("Check", "Перевірити")}
        </Button>
      </>
    );
  }

  return (
    <Modal open={open} wide title={title} onClose={() => run.phase !== "sending" && onClose()} footer={footer}>
      {body}
    </Modal>
  );
}

function channelName(channels: ChannelRow[], id: string, editing: ServerReminder | null): string {
  const channel = channels.find((entry) => entry.id === id);
  if (channel) return channelLabel(channel.name, channel.kind);
  return editing && editing.channelId === id ? channelOf(editing) : t(`channel ${id}`, `канал ${id}`);
}

/** What the bot left out or warns about. */
function Outcome({ result }: { result: ReminderResult }) {
  const known = new Set(result.warnings.map((warning) => warning.code));
  return (
    <>
      {result.droppedPings.length > 0 && !known.has("ping_dropped") && (
        <div className="outcome-group warn">
          <strong>{t("Mentions left out", "Згадки прибрано")}</strong>
          <p>{t(`You may not use ${result.droppedPings.join(", ")} in this channel, so the reminder goes without.`, `Ви не можете використовувати ${result.droppedPings.join(", ")} у цьому каналі, тож нагадування піде без них.`)}</p>
        </div>
      )}
      {result.warnings.map((warning) => (
        <div className="outcome-group warn" key={warning.code}>
          <strong>
            {warning.code === "ping_dropped"
              ? t(`Left out: ${result.droppedPings.join(", ") || "@everyone"}`, `Прибрано: ${result.droppedPings.join(", ") || "@everyone"}`)
              : warning.code === "bot_cannot_ping"
                ? t("Nobody will be notified", "Сповіщення ніхто не отримає")
                : t("Worth a look", "Варто глянути")}
          </strong>
          <p>{warningText(warning)}</p>
        </div>
      ))}
    </>
  );
}
