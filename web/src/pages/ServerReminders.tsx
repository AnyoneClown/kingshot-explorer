// A server's reminders, for its managers: what /reminders does in Discord. Creating and
// editing are work for the bot (it asks Discord what the author may do in the channel), with
// the same preview step as Discord's form; cancelling is immediate (docs/web-api.md, "Reminders").
import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router";

import type { ChannelRow, JobView, ReminderCancelled, ReminderResult, RoleRow, ServerReminder, ServerReminders } from "../types";
import { ApiError, send, useApi } from "../api";
import { CopyId, Empty, Failure, Loading, Mention, PlayerName, Tag, When, mentionLabel } from "../components/bits";
import { ReminderState, ReminderWords, reminderWords } from "../components/domain";
import { Drawer } from "../components/Drawer";
import { type Column, type Entry, Table } from "../components/Table";
import { Button, Modal, SelectField, TextArea, TextField, useToast } from "../components/ui";
import { channelLabel, clockDay, clockDiffers, dateTime, messageText, num, onClock, plural, visitorZone, zoneLabel } from "../format";
import { LOCALE, t } from "../i18n";
import { JobFailed, JobWaiting, failureText, tooManyJobs, useBotJob } from "../jobs";
import { useScope } from "../me";
import { useUnsavedChanges } from "../unsaved";
import { EventArtStack } from "../eventArt";
import { EventPings, RoleOptions } from "./EventPings";
import { ChannelOptions } from "./ServerSettings";

const LONGEST_MESSAGE = 1900;
/** From here on the form counts the characters. */
const NEARLY_TOO_LONG = 1700;
const MOST_DAYS = 365;

// --- the server's clock ---------------------------------------------------------------------
// The API gives and takes times as "YYYY-MM-DD HH:MM" on the server's clock. They are shown
// as written, never moved to the visitor's zone: the page says which zone it is.

const CLOCK: Intl.DateTimeFormatOptions = { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone: "UTC" };
const clockFormat = new Intl.DateTimeFormat(LOCALE, CLOCK);
const clockYearFormat = new Intl.DateTimeFormat(LOCALE, { ...CLOCK, year: "numeric" });

/** "2026-12-07 18:30" as "Mon, 7 Dec, 18:30"; the year is written when it is not this one. */
function onServerClock(local: string): string {
  const [day, time = "00:00"] = local.replace("T", " ").split(" ");
  const moment = new Date(`${day}T${time}:00Z`);
  if (Number.isNaN(moment.getTime())) return local;
  const format = moment.getUTCFullYear() === new Date().getFullYear() ? clockFormat : clockYearFormat;
  return format.format(moment).replace(" р.", "");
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

/** The visitor's own time for a moment, with its day when that is another one; "" when both clocks read the same. */
function ownTime(moment: string, zone: string): string {
  if (!clockDiffers(zone, moment)) return "";
  const own = visitorZone();
  return onClock(moment, own, clockDay(moment, own) !== clockDay(moment, zone));
}

/** A time on the server's clock with its zone, and the visitor's own time under it when that differs. */
function ServerTime({ local, zone, moment }: { local: string; zone: string; moment: string }) {
  const own = ownTime(moment, zone);
  return (
    <>
      {onServerClock(local)} ({zoneLabel(zone, moment)})
      {own && <span className="sub">{t(`${own} your time`, `${own} за вашим часом`)}</span>}
    </>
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
  { key: "message", header: t("Text", "Текст"), kind: "wrap", render: (reminder) => <ReminderWords reminder={reminder} /> },
  { key: "state", header: t("State", "Стан"), render: (reminder) => <ReminderState reminder={reminder} /> },
  {
    key: "when",
    header: t("When", "Коли"),
    sort: (reminder) => reminder.reminderTime,
    render: (reminder) => (
      <>
        <span>{onServerClock(reminder.localTime)}</span>
        <span className="sub">{repeatWords(reminder.repeatEveryDays)}</span>
      </>
    ),
  },
  { key: "channel", header: t("Channel", "Канал"), render: (reminder) => <span title={`ID ${reminder.channelId}`}>{channelOf(reminder)}</span> },
  { key: "pings", header: t("Mentions", "Згадки"), gives: 1, render: (reminder) => <Pings labels={reminder.roles} /> },
  {
    key: "by",
    header: t("Created by", "Хто створив"),
    kind: "dim",
    gives: 2,
    render: (reminder) =>
      reminder.createdBy ? (
        <span title={`Discord ID ${reminder.createdBy}`}>
          <PlayerName name={reminder.createdByName} none={reminder.createdBy} />
        </span>
      ) : (
        t("unknown", "невідомо")
      ),
  },
];

const entry = (reminder: ServerReminder): Entry => ({
  picture: <EventArtStack events={reminder.events} most={1} small={false} />,
  title: <span className="clamp">{reminderWords(reminder)}</span>,
  sub: [onServerClock(reminder.localTime), reminder.repeatEveryDays && repeatWords(reminder.repeatEveryDays)].filter(Boolean).join(", "),
  end: (
    <>
      <ReminderState reminder={reminder} />
      <span className="sub">{channelOf(reminder)}</span>
    </>
  ),
  foot: reminder.lastError && (
    <span className="bad-text">
      {t("Error:", "Помилка:")} {reminder.lastError}
    </span>
  ),
});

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

  return (
    <div className={id ? "layout with-drawer" : "layout"}>
      <main className="page">
        <div className="page-head">
          <h1>{t("Reminders", "Нагадування")}</h1>
          <Button variant="primary" disabled={!data} onClick={openNew}>
            {t("New reminder", "Нове нагадування")}
          </Button>
        </div>
        {zone && (
          <div className="reminder-clock">
            <p>
              {t("Server time:", "Час сервера:")} <strong>{zoneLabel(zone)}</strong>
              {now && t(`, now ${now.time}`, `, зараз ${now.time}`)}.{" "}
              <Link to={`${scope.base}/settings`} aria-label={t("Change the time zone", "Змінити часовий пояс")}>
                {t("Change", "Змінити")}
              </Link>
            </p>
            <Link to={`${page}#event-pings`}>{t("Event pings", "Сповіщення про події")}</Link>
          </div>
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
          <Empty title={state === "active" ? t("No active reminders", "Активних нагадувань немає") : t("No reminders yet", "Нагадувань ще немає")}>
            {state === "active"
              ? t("Sent and cancelled ones are under “All”.", "Надіслані та скасовані шукайте в «Усі».")
              : t("You can create them here or with /reminders in Discord.", "Створити їх можна тут або командою /reminders у Discord.")}
          </Empty>
        ) : (
          <Table
            label={t("Reminders", "Нагадування")}
            columns={COLUMNS}
            rows={data.reminders}
            rowKey={(reminder) => reminder.id}
            entry={entry}
            count={reminders(data.reminders.length)}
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
          roles={data.roles}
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
  const { data, error, missing, reload } = useApi<ServerReminder>(`${scope.api}/reminders/${encodeURIComponent(id)}`);
  const seen = useRef(changes);
  useEffect(() => {
    if (seen.current === changes) return;
    seen.current = changes;
    reload();
  }, [changes, reload]);
  const reminder = data?.id === id ? data : undefined;

  return (
    <Drawer title={t("Reminder", "Нагадування")} subtitle={reminder ? channelOf(reminder) : undefined} onClose={onClose}>
      {missing ? (
        <Empty title={t("This reminder no longer exists", "Цього нагадування вже немає")} />
      ) : error && !reminder ? (
        <Failure message={error} retry={reload} />
      ) : !reminder ? (
        <Loading />
      ) : (
        <>
          {reminder.events.length > 0 && (
            <div className="reminder-pictures">
              <EventArtStack events={reminder.events} small={false} />
            </div>
          )}
          <blockquote className="reminder-text">{messageText(reminder.message)}</blockquote>
          <dl className="props">
            <dt>{t("State", "Стан")}</dt>
            <dd>
              <ReminderState reminder={reminder} />
            </dd>
            <dt>{reminder.isActive ? t("Next time", "Наступний раз") : t("Was due", "Призначено на")}</dt>
            <dd>
              <ServerTime local={reminder.localTime} zone={reminder.timeZone} moment={reminder.reminderTime} />
            </dd>
            <dt>{t("Repeats", "Повтор")}</dt>
            <dd>{repeatWords(reminder.repeatEveryDays)}</dd>
            <dt>{t("Mentions", "Згадки")}</dt>
            <dd>
              <Pings labels={reminder.roles} />
            </dd>
            <dt>{t("Created by", "Хто створив")}</dt>
            <dd>
              {reminder.createdBy ? (
                <>
                  <PlayerName name={reminder.createdByName} />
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
            <dt>{t("Last sent", "Надіслано")}</dt>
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
              {reminder.fromCalendar && (
                <span className="form-hint">
                  {t("Its time and channel are set under", "Час і канал змінюйте у розділі")} <Link to={pingsLink}>{t("Event pings", "«Сповіщення про події»")}</Link>.{" "}
                  {t("Once cancelled, this ping won't come back.", "Скасоване сповіщення вже не повернеться.")}
                </span>
              )}
            </div>
          ) : (
            <p className="manage-note">{t("It can't be changed any more. To post it again, create a new one.", "Змінити його вже не можна. Щоб надіслати ще раз, створіть нове.")}</p>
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
      `You can't write in ${channelOf(reminder)} in Discord, so you can't cancel its reminders. Ask a manager who can.`,
      `Ви не можете писати в ${channelOf(reminder)} у Discord, тож не можете й скасувати там нагадування. Попросіть менеджера, який може.`,
    ),
    bot_cannot_post: t("The bot can't see this reminder's channel, so it couldn't check your rights there.", "Бот не бачить каналу цього нагадування, тож не зміг перевірити там ваші права."),
    channel_gone: t("The reminder's channel is no longer in the server. The bot will drop the reminder when it is due.", "Каналу цього нагадування вже немає. Бот сам прибере нагадування, коли настане його час."),
    reminder_gone: t("It was sent or cancelled meanwhile.", "Його вже надіслано або скасовано."),
    timeout: t("Check the reminder's state before trying again.", "Перевірте стан нагадування, перш ніж пробувати ще раз."),
  };

  let body: ReactNode;
  let footer: ReactNode;
  if (working && run.phase !== "sending") {
    body = (
      <JobWaiting running={run.phase === "running"} waited={run.waited} working={t("The bot is cancelling the reminder…", "Бот скасовує нагадування…")}>
        {t("Usually a few seconds.", "Зазвичай кілька секунд.")}
      </JobWaiting>
    );
    footer = <Button onClick={onClose}>{t("Close", "Закрити")}</Button>;
  } else if (run.phase === "failed" && run.failure) {
    const unknown = run.failure.code === "timeout" || run.failure.code === "lost";
    body = (
      <JobFailed title={unknown ? t("The bot's answer didn't arrive", "Відповідь бота не надійшла") : gone ? t("Nothing left to cancel", "Скасовувати вже нічого") : t("The reminder was not cancelled", "Нагадування не скасовано")}>
        {failureText(run.failure, OWN)}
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
      <p>
        {t(
          `The bot will not post “${shorten(messageText(reminder.message))}” in ${channelOf(reminder)} any more. This can't be undone.`,
          `Бот більше не надсилатиме «${shorten(messageText(reminder.message))}» у ${channelOf(reminder)}. Повернути нагадування не можна.`,
        )}
      </p>
    );
    footer = (
      <>
        {refusedNow && (
          <span className="modal-error" role="alert">
            {tooManyJobs(run.refusal) ?? (gone ? OWN.reminder_gone : run.refusal instanceof Error ? run.refusal.message : String(run.refusal))}
          </span>
        )}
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

type FieldName = "channel" | "when" | "message" | "mention" | "repeat";

const NO_TIME = t("Enter both the date and the time.", "Введіть і дату, і час.");
const DAYS_ALLOWED = t(`1 to ${MOST_DAYS}`, `Від 1 до ${MOST_DAYS}`);
const inThePast = (zone: string): string =>
  t(`In server time (${zoneLabel(zone)}) that has already passed. Choose a later time.`, `За часом сервера (${zoneLabel(zone)}) це вже минуло. Оберіть пізніший час.`);

/** Which field a refusal is about, and what to say there. */
function refusalOf(code: string | undefined, zone: string, editing: boolean): { field: FieldName | null; text: string } | null {
  switch (code) {
    case "unknown_channel":
    case "channel_gone":
      return {
        field: "channel",
        text: editing
          ? t("This channel is no longer in the server. Create a new reminder for another one.", "Цього каналу на сервері вже немає. Створіть нове нагадування для іншого.")
          : t("This channel is no longer in the server. Choose another one.", "Цього каналу на сервері вже немає. Оберіть інший."),
      };
    case "cannot_post":
      return {
        field: "channel",
        text: editing
          ? t(
              "You can't write in this channel in Discord, so you can't change its reminders. Ask a manager who can.",
              "Ви не можете писати в цьому каналі в Discord, тож не можете й змінювати його нагадування. Попросіть менеджера, який може.",
            )
          : t("You can't write in this channel in Discord. Choose one where you can.", "Ви не можете писати в цьому каналі в Discord. Оберіть той, де можете."),
      };
    case "bot_cannot_post":
      return {
        field: "channel",
        text: editing
          ? t(
              "The bot can't write in this channel. Give it View Channel and Send Messages there in Discord, then save again.",
              "Бот не може писати в цьому каналі. Дайте йому там у Discord права «Переглядати канал» і «Надсилати повідомлення» та збережіть ще раз.",
            )
          : t(
              "The bot can't write in this channel. Give it View Channel and Send Messages there in Discord, or choose another one.",
              "Бот не може писати в цьому каналі. Дайте йому там у Discord права «Переглядати канал» і «Надсилати повідомлення» або оберіть інший.",
            ),
      };
    case "invalid_time":
      return { field: "when", text: NO_TIME };
    case "time_does_not_exist":
      return { field: "when", text: t("The server's clock skips this hour: it goes forward then. Choose an hour later.", "Такої години за часом сервера не буде: годинники саме переводять уперед. Оберіть на годину пізніше.") };
    case "time_is_ambiguous":
      return {
        field: "when",
        text: t("The server's clock shows this hour twice: it goes back then. Choose an hour earlier or later.", "Ця година за часом сервера настане двічі: годинники саме переводять назад. Оберіть на годину раніше або пізніше."),
      };
    case "time_in_past":
      return { field: "when", text: inThePast(zone) };
    case "invalid_message":
      return { field: "message", text: t(`Write the text: from 1 to ${num(LONGEST_MESSAGE)} characters.`, `Напишіть текст: від 1 до ${num(LONGEST_MESSAGE)} символів.`) };
    case "unknown_role":
      return { field: "mention", text: t("This role is not in the server any more. Pick another one.", "Цієї ролі вже немає на сервері. Оберіть іншу.") };
    case "invalid_repeat":
      return { field: "repeat", text: DAYS_ALLOWED };
    case "invalid_time_zone":
      return { field: null, text: t("The server's time zone is not valid. Set it in the settings first.", "Часовий пояс сервера недійсний. Спершу задайте його в налаштуваннях.") };
    case "reminder_gone":
      return { field: null, text: t("This reminder was sent or cancelled meanwhile. Nothing was changed.", "Це нагадування вже надіслано або скасовано. Нічого не змінено.") };
    default:
      return null;
  }
}

interface FormProps {
  open: boolean;
  /** The reminder being changed; null: a new one. */
  editing: ServerReminder | null;
  zone: string;
  channels: ChannelRow[];
  roles: RoleRow[];
  onOpen: () => void;
  /** Closed with what is typed kept: Escape, a tap beside the dialog, "Done", "Close" while the bot works. */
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

const NOBODY = "";
const EVERYONE = "everyone";
/** Whom the edited reminder mentions, when no single choice says it: several roles, or a deleted one. */
const AS_NOW = "as-now";

/** What the mention menu starts on. */
function mentionOf(editing: ServerReminder | null, roles: RoleRow[]): string {
  if (!editing || editing.roles.length === 0) return NOBODY;
  if (editing.roles.length > 1) return AS_NOW;
  const name = editing.roles[0].replace(/^@/, "");
  if (name === "everyone") return EVERYONE;
  const named = roles.filter((role) => role.name === name);
  return named.length === 1 ? named[0].id : AS_NOW;
}

function ReminderForm({ open, editing, zone, channels, roles, onOpen, onClose, onDiscard, onTouched, onSaved, onChanged }: FormProps) {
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
  const [startMention] = useState(() => mentionOf(editing, roles));
  const [mention, setMention] = useState(startMention);
  const now = (editing?.roles ?? []).map(mentionLabel).join(", ");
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
      mention !== startMention ||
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
  const own = moment && ownTime(moment.toISOString(), zone);
  const unchangedTime = editing !== null && `${day} ${time}` === editing.localTime;

  const local: Partial<Record<FieldName, string>> = {};
  if (!editing && !channel) local.channel = t("Choose the channel to post in.", "Оберіть канал, куди надсилати.");
  if (!day || !time) local.when = NO_TIME;
  // Said at once, not only after Next: a past time is the mistake a zone mix-up makes.
  const past = moment !== null && !unchangedTime && moment.getTime() <= Date.now() ? inThePast(zone) : undefined;
  if (past) local.when = past;
  if (text.length === 0) local.message = t("Write what the bot should post.", "Напишіть, що бот має надіслати.");
  else if (text.length > LONGEST_MESSAGE) local.message = t(`${num(text.length)} characters; the most is ${num(LONGEST_MESSAGE)}.`, `Символів ${num(text.length)}, а можна до ${num(LONGEST_MESSAGE)}.`);
  if (repeat === "custom" && (!/^\d{1,3}$/.test(everyDays.trim()) || days < 1 || days > MOST_DAYS)) local.repeat = DAYS_ALLOWED;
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
    const mentions = mention === NOBODY ? [] : [mention];
    const body = editing
      ? { ...(when === editing.localTime ? {} : { when }), message: text, repeatEveryDays: days || null, ...(mention === startMention ? {} : { mentions }), preview }
      : { channelId: channel, when, message: text, repeatEveryDays: days || null, mentions, preview };
    run.start(() => (editing ? send("PATCH", `${scope.api}/reminders/${editing.id}`, body) : send("POST", `${scope.api}/reminders`, body)));
  };

  let title = editing ? t("Change the reminder", "Змінити нагадування") : t("New reminder", "Нове нагадування");

  // Why the last request did not go through, when no field takes it: beside the buttons, in
  // view whatever part of the form is. (On the preview step there are no fields.)
  const atField = !checked && Boolean(refused?.field);
  let problem: ReactNode;
  if (run.refusal !== undefined && !atField) {
    problem = (
      <>
        {tooManyJobs(run.refusal) ?? refused?.text ?? (run.refusal instanceof Error ? run.refusal.message : String(run.refusal))}
        {refusedCode === "invalid_time_zone" && (
          <>
            {" "}
            <Link to={`${scope.base}/settings`}>{t("Open the settings", "Відкрити налаштування")}</Link>
          </>
        )}
      </>
    );
  } else if (run.phase === "failed" && run.failure && !atField) {
    problem =
      refused?.text ??
      failureText(run.failure, {
        timeout:
          asked.current === "save"
            ? t("The bot didn't answer in time. Look for the reminder in the list before saving again.", "Бот не відповів вчасно. Пошукайте нагадування у списку, перш ніж зберігати ще раз.")
            : t("The bot didn't answer in time. Nothing was saved; try again.", "Бот не відповів вчасно. Нічого не збережено, спробуйте ще раз."),
      });
  }
  const refusal = problem && (
    <span className="modal-error" role="alert">
      {problem}
    </span>
  );

  let body: ReactNode;
  let footer: ReactNode;

  if (saved) {
    title = editing ? t("Reminder changed", "Нагадування змінено") : t("Reminder created", "Нагадування створено");
    body = (
      <>
        <p role="status">
          {t(
            `The bot will post it in ${channelName(channels, saved.channelId, editing)} on ${onServerClock(saved.localTime)} (${zoneLabel(saved.timeZone, saved.time)}), ${repeatWords(saved.repeatEveryDays)}.`,
            `Бот надішле його в ${channelName(channels, saved.channelId, editing)}: ${onServerClock(saved.localTime)} (${zoneLabel(saved.timeZone, saved.time)}), ${repeatWords(saved.repeatEveryDays)}.`,
          )}
        </p>
        <Warnings result={saved} />
      </>
    );
    footer = (
      <Button variant="primary" onClick={onClose} data-autofocus="">
        {t("Done", "Готово")}
      </Button>
    );
  } else if (working) {
    body = (
      <JobWaiting running={run.phase === "running"} waited={run.waited} working={asked.current === "save" ? t("The bot is saving the reminder…", "Бот зберігає нагадування…") : t("The bot is checking the reminder…", "Бот перевіряє нагадування…")}>
        {t("Usually a few seconds.", "Зазвичай кілька секунд.")}
      </JobWaiting>
    );
    footer = <Button onClick={onClose}>{t("Close", "Закрити")}</Button>;
  } else if (checked) {
    body = (
      <>
        <p>{t("The bot will post this. Nothing is saved yet.", "Ось що надішле бот. Ще нічого не збережено.")}</p>
        <blockquote className="reminder-text">{checked.message}</blockquote>
        <dl className="props">
          <dt>{t("When", "Коли")}</dt>
          <dd>
            <ServerTime local={checked.localTime} zone={checked.timeZone} moment={checked.time} />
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
        <Warnings result={checked} />
      </>
    );
    footer = (
      <>
        {refusal}
        <Button
          onClick={() => {
            setChecked(null);
            run.reset();
          }}
        >
          {t("Back", "Назад")}
        </Button>
        <Button variant="primary" onClick={() => ask(false)} data-autofocus="">
          {editing ? t("Save", "Зберегти") : t("Create", "Створити")}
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
              <span className="form-hint">{t("The channel can't be changed.", "Канал змінити не можна.")}</span>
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
                ? t("The bot can't write in this channel yet. In Discord give it View Channel and Send Messages there.", "Бот поки не може писати в цьому каналі. Дайте йому там у Discord права «Переглядати канал» і «Надсилати повідомлення».")
                : undefined
            }
            data-autofocus=""
          >
            <option value="">{t("Choose a channel", "Оберіть канал")}</option>
            <ChannelOptions channels={channels} />
          </SelectField>
        )}
        <fieldset className="when">
          <legend className="form-label">{t(`When, server time (${zoneLabel(zone, moment ?? new Date())})`, `Коли, за часом сервера (${zoneLabel(zone, moment ?? new Date())})`)}</legend>
          <div className="when-fields">
            <input className="field" type="date" aria-label={t("Date", "Дата")} aria-invalid={at("when") ? true : undefined} value={day} onChange={(event) => edit(setDay)(event.target.value)} />
            <input className="field" type="time" aria-label={t("Time", "Час")} aria-invalid={at("when") ? true : undefined} value={time} onChange={(event) => edit(setTime)(event.target.value)} />
          </div>
          {at("when") ? (
            <span className="form-error" role="alert">
              {at("when")}
            </span>
          ) : (
            own && <span className="form-hint">{t(`That is ${own} your time.`, `Це ${own} за вашим часом.`)}</span>
          )}
        </fieldset>
        <TextArea
          label={t("Text", "Текст")}
          rows={4}
          value={message}
          onChange={(event) => edit(setMessage)(event.target.value)}
          error={at("message")}
          hint={text.length > NEARLY_TOO_LONG ? t(`${num(text.length)} of ${num(LONGEST_MESSAGE)} characters`, `${num(text.length)} з ${num(LONGEST_MESSAGE)} символів`) : undefined}
          data-autofocus={editing ? "" : undefined}
        />
        <SelectField label={t("Mention", "Кого згадати")} value={mention} onChange={(event) => edit(setMention)(event.target.value)} error={at("mention")}>
          <option value={NOBODY}>{t("Nobody", "Нікого")}</option>
          <option value={EVERYONE}>@everyone</option>
          {startMention === AS_NOW && <option value={AS_NOW}>{t(`As now: ${now}`, `Як зараз: ${now}`)}</option>}
          <RoleOptions roles={roles} />
        </SelectField>
        <div className="repeat-fields">
          <SelectField label={t("Repeat", "Повтор")} value={repeat} onChange={(event) => edit(setRepeat)(event.target.value)}>
            <option value="0">{t("Once", "Один раз")}</option>
            <option value="1">{t("Every day", "Щодня")}</option>
            <option value="7">{t("Every week", "Щотижня")}</option>
            <option value="14">{t("Every two weeks", "Кожні два тижні")}</option>
            <option value="custom">{t("Custom", "Свій інтервал")}</option>
          </SelectField>
          {repeat === "custom" && (
            <TextField
              label={t("Days", "Днів")}
              inputMode="numeric"
              autoComplete="off"
              value={everyDays}
              onChange={(event) => edit(setEveryDays)(event.target.value)}
              error={at("repeat")}
            />
          )}
        </div>
      </div>
    );
    footer = (
      <>
        {refusal}
        <Button onClick={onDiscard}>{t("Cancel", "Скасувати")}</Button>
        <Button variant="primary" onClick={() => ask(true)}>
          {t("Next", "Далі")}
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

/** What will not go the way the author may expect: a mention left out, or one that notifies nobody. */
function Warnings({ result }: { result: ReminderResult }) {
  const warnings = result.warnings.filter((warning) => warning.code !== "ping_dropped");
  const dropped = result.droppedPings.length > 0 || warnings.length < result.warnings.length;
  if (warnings.length === 0 && !dropped) return null;
  return (
    <ul className="outcome">
      {dropped && (
        <li>
          <Tag tone="warn">{t(`Without ${result.droppedPings.map(mentionLabel).join(", ") || "@everyone"}`, `Без згадки ${result.droppedPings.map(mentionLabel).join(", ") || "@everyone"}`)}</Tag>
          <p>{t("You may not use this mention in this channel.", "У вас немає права на таку згадку в цьому каналі.")}</p>
        </li>
      )}
      {warnings.map((warning) => (
        <li key={warning.code}>
          <Tag tone="warn">{warning.code === "bot_cannot_ping" ? t("Nobody will be notified", "Сповіщення ніхто не отримає") : t("Take note", "Зверніть увагу")}</Tag>
          <p>
            {warning.code === "bot_cannot_ping"
              ? t(
                  "The bot may not mention that in this channel. In Discord give it “Mention @everyone, @here and All Roles” there, or make the role mentionable.",
                  "Бот не може згадувати це в цьому каналі. Дайте йому там у Discord право «Згадувати @everyone, @here та всі ролі» або зробіть роль доступною для згадок.",
                )
              : warning.message}
          </p>
        </li>
      ))}
    </ul>
  );
}
