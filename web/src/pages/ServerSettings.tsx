// A server's settings, for its managers: what /settings does in Discord, as one form.
// Saving is work for the bot (docs/web-api.md, "Settings"): the form is saved whole or not at all.
import { type ReactNode, useEffect, useId, useMemo, useRef, useState } from "react";
import { Link } from "react-router";

import type { AllianceList, ChannelRow, ServerSettings, SettingName, SettingsProblem, SettingsResult, SettingsValues } from "../types";
import { ApiError, send, useApi } from "../api";
import { CloseIcon, Failure, Loading } from "../components/bits";
import { Button, Checkbox, SelectField, TextField, useBottomBarSpace } from "../components/ui";
import { allianceName, channelLabel, num, plural } from "../format";
import { LOCALE, t } from "../i18n";
import { JobFailed, JobWaiting, failureText, tooManyJobs, useBotJob } from "../jobs";
import { useScope } from "../me";
import { useUnsavedChanges } from "../unsaved";

/** The form as it is typed: a channel or role that is not chosen is "", the kingdom is text. */
interface Form {
  kingdom: string;
  giftCodeChannelId: string;
  calendarChannelId: string;
  updateNewsChannelId: string;
  updateNewsEnabled: boolean;
  allianceNoticeAid: string;
  allianceNoticeChannelId: string;
  kvkPostChannelId: string;
  translationLanguages: string[];
  translationSkipChannelIds: string[];
  /** As it is shown: a fixed offset is "UTC+2", not the database's Etc/GMT-2. */
  timeZone: string;
  managerRoleId: string;
  aiReplies: boolean;
}

/** The tz database counts offsets the other way round: its Etc/GMT-2 is two hours ahead of UTC. */
const turned = (sign: string): string => (sign === "-" ? "+" : "-");

/** A stored zone as people write it. */
const shownZone = (name: string): string => name.replace(/^Etc\/GMT([+-])([1-9]\d?)$/, (_all, sign: string, hours: string) => `UTC${turned(sign)}${hours}`);

/** The zone meant by what is typed: "UTC+2", "GMT+2" and "+2" are two hours ahead. What the page
    cannot read ("UTC+5:30", "Київ") stays as typed: the bot's rules know more names. */
function meantZone(typed: string, zones: string[]): string {
  const text = typed.trim();
  const offset = /^(?:utc|gmt)?\s*([+\-−–])0?(\d{1,2})(?::00)?$/i.exec(text);
  if (!offset) return zones.find((zone) => zone.toLowerCase() === text.toLowerCase()) ?? text;
  const [, sign = "+", hours = "0"] = offset;
  return Number(hours) === 0 ? "UTC" : `Etc/GMT${turned(sign === "+" ? "+" : "-")}${Number(hours)}`;
}

const toForm = (settings: SettingsValues): Form => ({
  kingdom: settings.kingdom === null ? "" : String(settings.kingdom),
  giftCodeChannelId: settings.giftCodeChannelId ?? "",
  calendarChannelId: settings.calendarChannelId ?? "",
  updateNewsChannelId: settings.updateNewsChannelId ?? "",
  updateNewsEnabled: settings.updateNewsEnabled,
  allianceNoticeAid: settings.allianceNoticeAid ?? "",
  allianceNoticeChannelId: settings.allianceNoticeChannelId ?? "",
  kvkPostChannelId: settings.kvkPostChannelId ?? "",
  translationLanguages: settings.translationLanguages,
  translationSkipChannelIds: settings.translationSkipChannelIds,
  timeZone: shownZone(settings.timeZone),
  managerRoleId: settings.managerRoleId ?? "",
  aiReplies: settings.aiReplies,
});

const FIELD_LABELS: Record<SettingName, string> = {
  kingdom: t("kingdom", "королівство"),
  giftCodeChannelId: t("gift-code channel", "канал подарункових кодів"),
  calendarChannelId: t("calendar channel", "канал календаря"),
  updateNewsChannelId: t("bot news channel", "канал новин бота"),
  // One choice in the form: a channel is on, an empty field is off.
  updateNewsEnabled: t("bot news channel", "канал новин бота"),
  allianceNoticeAid: t("alliance for notices", "альянс для оголошень"),
  allianceNoticeChannelId: t("alliance notice channel", "канал оголошень альянсу"),
  kvkPostChannelId: t("KvK news channel", "канал новин KvK"),
  translationLanguages: t("translation languages", "мови перекладу"),
  translationSkipChannelIds: t("channels without translation", "канали без перекладу"),
  timeZone: t("time zone", "часовий пояс"),
  managerRoleId: t("manager role", "роль менеджера"),
  aiReplies: t("AI replies", "відповіді ШІ"),
};

const fieldLabel = (name: string): string => FIELD_LABELS[name as SettingName] ?? name;
const fieldLabels = (names: string[]): string[] => [...new Set(names.map(fieldLabel))];

/** The most channels the bot leaves untranslated (services/server_settings.py). */
const MAX_SKIP_CHANNELS = 25;

const UNKNOWN_ZONE = t(
  "Choose a time zone from the list, for example Europe/Kyiv, or type an offset, such as UTC+2.",
  "Оберіть часовий пояс зі списку, наприклад Europe/Kyiv, або введіть різницю з UTC, наприклад UTC+2.",
);

/** A wrong value, in the page's language. A code the page doesn't know keeps the bot's sentence. */
function problemText(problem: SettingsProblem, max: number): string {
  switch (problem.code) {
    case "invalid_kingdom":
      return t(
        "Enter the kingdom's number, from 1 to 99999. A kingdom can be changed, but not removed.",
        "Введіть номер королівства, від 1 до 99999. Королівство можна змінити, але не прибрати.",
      );
    case "kingdom_not_tracked":
      return t(
        "The event calendar (kingshot.net) doesn't know this kingdom. Check the number; a very new kingdom appears there a little later.",
        "Календар подій (kingshot.net) не знає цього королівства. Перевірте номер; зовсім нове королівство з'являється там трохи згодом.",
      );
    case "unknown_channel":
      return t(
        "This is no longer a text or announcement channel of this server. Choose another one.",
        "Це вже не текстовий канал і не канал оголошень цього сервера. Оберіть інший.",
      );
    case "kingdom_required":
      if (problem.field === "allianceNoticeAid") return t("Enter the server's kingdom first, then choose its alliance.", "Спершу введіть королівство сервера, а потім оберіть його альянс.");
      return t("The daily calendar needs a kingdom: enter the kingdom too.", "Щоденному календарю потрібне королівство: введіть і його.");
    case "unknown_alliance":
      return t(
        "This alliance is not among the strongest of the server's kingdom now. Load the list again and choose one from it.",
        "Цього альянсу зараз немає серед найсильніших у королівстві сервера. Завантажте список ще раз і оберіть альянс із нього.",
      );
    case "alliances_unavailable":
      return t(
        "The bot could not load the kingdom's alliances to check this one. Save again in a minute.",
        "Бот не зміг завантажити альянси королівства, щоб перевірити цей. Збережіть ще раз за хвилину.",
      );
    case "unknown_language":
      return t("Choose languages from the list.", "Оберіть мови зі списку.");
    case "too_many_languages": {
      const most = plural(max, ["language", "languages"], ["мову", "мови", "мов"]);
      return t(`Choose at most ${most}.`, `Оберіть щонайбільше ${most}.`);
    }
    case "too_many_channels":
      return t(`Choose at most ${MAX_SKIP_CHANNELS} channels.`, `Оберіть щонайбільше ${MAX_SKIP_CHANNELS} каналів.`);
    case "unknown_time_zone":
      return UNKNOWN_ZONE;
    case "manager_role_denied":
      return t(
        "Only someone with Discord's Manage Server permission can change the manager role.",
        "Змінити роль менеджера може лише той, хто має в Discord право «Керувати сервером».",
      );
    case "unknown_role":
      return t("This role is not in the server any more. Choose another one.", "Цієї ролі вже немає на сервері. Оберіть іншу.");
    case "role_not_assignable":
      return t(
        "This role belongs to a bot or an integration and can't be the manager role.",
        "Ця роль належить боту або інтеграції й не може бути роллю менеджера.",
      );
    default:
      return problem.message;
  }
}

/** What the form would change, and what is wrong with it before anyone is asked. */
function planOf(
  form: Form,
  saved: SettingsValues,
  canChangeManagerRole: boolean,
  timeZones: string[],
): { changes: Partial<SettingsValues>; local: Partial<Record<SettingName, string>> } {
  const changes: Partial<SettingsValues> = {};
  const local: Partial<Record<SettingName, string>> = {};

  const kingdom = form.kingdom.trim();
  if (kingdom === "") {
    if (saved.kingdom !== null) {
      local.kingdom = t(
        "A kingdom can be changed, but not removed. Enter a number, or leave the one that was here.",
        "Королівство можна змінити, але не прибрати. Введіть номер або залиште той, що був.",
      );
    }
  } else if (!/^\d{1,5}$/.test(kingdom) || Number(kingdom) < 1) {
    local.kingdom = t("Enter the kingdom's number, from 1 to 99999.", "Введіть номер королівства, від 1 до 99999.");
  } else if (Number(kingdom) !== saved.kingdom) {
    changes.kingdom = Number(kingdom);
  }

  for (const name of ["giftCodeChannelId", "calendarChannelId", "updateNewsChannelId", "allianceNoticeAid", "allianceNoticeChannelId", "kvkPostChannelId"] as const) {
    const value = form[name] || null;
    if (value !== saved[name]) changes[name] = value;
  }
  // The channel alone does not say whether the news are on: the default one is no choice either.
  if (form.updateNewsEnabled !== saved.updateNewsEnabled || "updateNewsChannelId" in changes) changes.updateNewsEnabled = form.updateNewsEnabled;
  if (form.translationLanguages.join(",") !== saved.translationLanguages.join(",")) changes.translationLanguages = form.translationLanguages;
  const skipped = (ids: string[]) => [...ids].sort().join(",");
  if (skipped(form.translationSkipChannelIds) !== skipped(saved.translationSkipChannelIds)) changes.translationSkipChannelIds = form.translationSkipChannelIds;

  // The API answers a name nobody knows (unknown_time_zone).
  const zone = meantZone(form.timeZone, timeZones);
  if (zone === "") local.timeZone = t("Choose a time zone from the list.", "Оберіть часовий пояс зі списку.");
  else if (zone !== saved.timeZone) changes.timeZone = zone;

  if (canChangeManagerRole && (form.managerRoleId || null) !== saved.managerRoleId) changes.managerRoleId = form.managerRoleId || null;
  if (form.aiReplies !== saved.aiReplies) changes.aiReplies = form.aiReplies;
  return { changes, local };
}

type Outcome =
  // `edited`: the form was changed after this answer, so "Saved" is no longer the news;
  // its warnings (a channel the bot can't post in, the calendar) still are.
  | { kind: "saved"; result: SettingsResult; edited?: boolean }
  | { kind: "refused"; text: string }
  | { kind: "failed"; text: string; reread: boolean };

export function ServerSettingsPage() {
  const scope = useScope();
  const address = `${scope.api}/settings`;
  const { data, error, loading, reload } = useApi<ServerSettings>(address);

  const [saved, setSaved] = useState<SettingsValues>();
  const [form, setForm] = useState<Form>();
  const [problems, setProblems] = useState<Record<string, string>>({});
  const [outcome, setOutcome] = useState<Outcome>();
  const top = useRef<HTMLDivElement>(null);
  // The next answer of the settings address replaces the form (first load, or a re-read
  // after the bot did not say whether it saved).
  const adopt = useRef(true);
  useEffect(() => {
    // Not an old answer shown meanwhile: the form would go back to it.
    if (!data || loading || error || !adopt.current) return;
    adopt.current = false;
    setSaved(data.settings);
    setForm(toForm(data.settings));
    setProblems({});
  }, [data, loading, error]);

  const max = data?.maxLanguages ?? 3;
  const mark = (list: SettingsProblem[]) => setProblems(Object.fromEntries(list.map((problem) => [problem.field, problemText(problem, max)])));
  const show = (next: Outcome) => {
    setOutcome(next);
    // The answer is at the top of a long form: bring it into view.
    requestAnimationFrame(() => top.current?.scrollIntoView({ block: "nearest" }));
  };

  const run = useBotJob<SettingsResult>(scope.api, (job) => {
    if (job?.status === "done" && job.result) {
      const result = job.result;
      setSaved(result.settings);
      if (result.saved) {
        setForm(toForm(result.settings));
        setProblems({});
      } else {
        mark(result.problems);
      }
      show({ kind: "saved", result });
      return;
    }
    // Not known whether it was saved: read the settings again and show what is there now.
    const unknown = !job || job.error === "timeout";
    if (unknown) {
      adopt.current = true;
      reload();
    }
    // Why it failed is said at the top of a long form: bring it into view.
    requestAnimationFrame(() => top.current?.scrollIntoView({ block: "nearest" }));
  });

  // A form the API refused at once (422) names the wrong fields the same way.
  const refusal = run.refusal;
  useEffect(() => {
    if (refusal instanceof ApiError && refusal.problems) mark(refusal.problems);
    // Once per refusal.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [refusal]);

  const plan = useMemo(() => (form && saved && data ? planOf(form, saved, data.canChangeManagerRole, data.timeZones) : null), [form, saved, data]);
  // By their names: the news channel and its switch are one change.
  const changed = plan ? fieldLabels(Object.keys(plan.changes)) : [];
  useUnsavedChanges(changed.length > 0);
  // The save bar sticks to the foot of the window while there is something to save or say;
  // toasts rise above it then (useBottomBarSpace) instead of covering Save and Discard.
  const saveBar = useRef<HTMLDivElement>(null);
  const saveBarStuck =
    changed.length > 0 ||
    Boolean(plan && Object.keys(plan.local).length > 0) ||
    run.phase === "sending" ||
    run.phase === "waiting" ||
    run.phase === "running" ||
    Boolean(run.refusal);
  useBottomBarSpace(saveBar, saveBarStuck);

  if (error && (!data || adopt.current)) {
    return (
      <main className="page">
        <Failure message={error} retry={reload} />
      </main>
    );
  }
  if (!data || !form || !saved || !plan) {
    return (
      <main className="page">
        <Loading lines={10} />
      </main>
    );
  }

  const set = <Name extends keyof Form>(name: Name, value: Form[Name]) => {
    setForm((current) => (current ? { ...current, [name]: value } : current));
    // The refusal was about the form as it was.
    if (run.refusal !== undefined) run.reset();
    setOutcome((current) => (current?.kind === "saved" && !current.edited ? { ...current, edited: true } : current));
    setProblems((current) => {
      if (!(name in current)) return current;
      const { [name]: _gone, ...rest } = current;
      return rest;
    });
  };

  const working = run.phase === "sending" || run.phase === "waiting" || run.phase === "running";
  const localProblems = Object.keys(plan.local).length > 0;
  const whyNot = { ...problems, ...plan.local };

  const save = () => {
    setOutcome(undefined);
    run.start(() => send("PATCH", address, plan.changes));
  };
  const discard = () => {
    setForm(toForm(saved));
    setProblems({});
    setOutcome(undefined);
    run.reset();
  };

  // A refusal before any job: a wrong form (422), too many requests (429), no longer a manager (403).
  let refused: string | undefined;
  if (run.refusal) {
    const problem = run.refusal;
    refused =
      tooManyJobs(problem) ??
      (problem instanceof ApiError && problem.code === "nothing_to_change"
        ? t("Nothing to save: the form matches what is saved.", "Зберігати нічого: форма збігається зі збереженим.")
        : problem instanceof ApiError && problem.code === "invalid_settings"
          ? t("Nothing was saved. Correct the marked fields and save again.", "Нічого не збережено. Виправте позначені поля і збережіть ще раз.")
          : problem instanceof Error
            ? problem.message
            : String(problem));
  }

  const channelName = (id: string | null): string => {
    const channel = data.channels.find((entry) => entry.id === id);
    return channel ? channelLabel(channel.name, channel.kind) : t("the chosen channel", "обраному каналі");
  };
  const typedKingdom = kingdomNumber(form.kingdom);
  const setKingdom = (value: string) => {
    set("kingdom", value);
    // An alliance belongs to its kingdom: another number takes it out of the form, the saved one brings it back.
    if (kingdomNumber(value) !== typedKingdom) set("allianceNoticeAid", kingdomNumber(value) === saved.kingdom ? (saved.allianceNoticeAid ?? "") : "");
  };
  const role = data.roles.find((entry) => entry.id === (saved.managerRoleId ?? ""));
  // The news go somewhere before a channel is chosen (handlers/update_news_handler.py): say where.
  const giftChannel = data.channels.find((entry) => entry.id === form.giftCodeChannelId);
  const newsDefault = giftChannel && postable(giftChannel) && giftChannel.botCanPost !== false ? giftChannel.id : GENERAL;
  const newsValue = form.updateNewsEnabled ? form.updateNewsChannelId || newsDefault : "";

  return (
    <main className="page settings-page">
      <div className="page-head">
        <h1>{t("Settings", "Налаштування")}</h1>
      </div>

      <div ref={top} className="settings-outcome" aria-live="polite">
        {outcome?.kind === "saved" && <Saved result={outcome.result} edited={outcome.edited ?? false} channelName={channelName} />}
        {run.phase === "failed" && run.failure && (
          <JobFailed title={run.failure.code === "timeout" || run.failure.code === "lost" ? t("The bot's answer didn't arrive", "Відповідь бота не надійшла") : t("The settings were not saved", "Налаштування не збережено")}>
            {failureText(run.failure, {
              timeout: t(
                "It is not known whether the settings were saved. The form below shows what is saved now: check it, and save again if your changes are missing.",
                "Невідомо, чи налаштування збереглися. Форма нижче показує те, що збережено зараз: перевірте її і збережіть ще раз, якщо ваших змін немає.",
              ),
            })}
          </JobFailed>
        )}
      </div>

      <form
        className="settings"
        onSubmit={(event) => {
          event.preventDefault();
          if (!working && changed.length > 0 && !localProblems) save();
        }}
      >
        {/* Greyed out while the bot saves: what it saved replaces the form when it is done, so an
            edit made meanwhile would quietly go back. The save bar stays outside. */}
        <fieldset className="saving-fields" disabled={working}>
          <Panel title={t("Game", "Гра")}>
            <TextField
              label={t("Kingdom", "Королівство")}
              inputMode="numeric"
              autoComplete="off"
              placeholder={t("for example 830", "наприклад 830")}
              value={form.kingdom}
              onChange={(event) => setKingdom(event.target.value)}
              error={whyNot.kingdom}
              hint={t("The calendar, KvK and rankings follow it.", "За ним бот показує календар, KvK і рейтинги.")}
            />
          </Panel>

          <Panel title={t("Channels", "Канали")}>
            <ChannelSelect
              label={t("Gift codes", "Подарункові коди")}
              hint={t("Code summaries and the gift-code panel.", "Підсумки кодів і панель подарункових кодів.")}
              none={t("No channel: no summaries", "Без каналу: підсумків не буде")}
              channels={data.channels}
              value={form.giftCodeChannelId}
              onChange={(value) => set("giftCodeChannelId", value)}
              error={whyNot.giftCodeChannelId}
            />
            <ChannelSelect
              label={t("Daily event calendar", "Щоденний календар подій")}
              hint={t("Every day the bot posts this week's events.", "Щодня бот публікує події цього тижня.")}
              more={<Link to={`${scope.base}/reminders#event-pings`}>{t("Event pings", "Сповіщення про події")}</Link>}
              none={t("No channel: no calendar", "Без каналу: календаря не буде")}
              channels={data.channels}
              value={form.calendarChannelId}
              onChange={(value) => set("calendarChannelId", value)}
              error={whyNot.calendarChannelId}
            />
            <ChannelSelect
              label={t("KvK news", "Новини KvK")}
              hint={
                form.kvkPostChannelId && !typedKingdom
                  ? t("Enter the kingdom too: the news are about it.", "Введіть і королівство: новини будуть про нього.")
                  : t("The opponent, the score after each preparation day, the start of the castle battle and who won it.", "Суперник, рахунок після кожного дня підготовки, початок битви за замок і хто її виграв.")
              }
              none={t("No channel: no KvK news", "Без каналу: новин KvK не буде")}
              channels={data.channels}
              value={form.kvkPostChannelId}
              onChange={(value) => set("kvkPostChannelId", value)}
              error={whyNot.kvkPostChannelId}
            />
            <ChannelSelect
              label={t("Bot news", "Новини бота")}
              none={t("No channel: no bot news", "Без каналу: новин бота не буде")}
              general={newsDefault === GENERAL && saved.updateNewsEnabled && saved.updateNewsChannelId === null}
              channels={data.channels}
              value={newsValue}
              onChange={(value) => {
                set("updateNewsChannelId", value === GENERAL ? "" : value);
                set("updateNewsEnabled", value !== "");
              }}
              error={whyNot.updateNewsChannelId}
            />
          </Panel>

          <Panel
            title={t("Alliance notices", "Оголошення альянсу")}
            text={t(
              "The bot posts a new notice from R4 or R5 in the chosen channel in about ten minutes, translated.",
              "Нове оголошення R4 або R5 бот публікує в обраному каналі приблизно за десять хвилин, з перекладом.",
            )}
          >
            <AllianceSelect
              api={scope.api}
              kingdom={typedKingdom}
              saved={saved}
              value={form.allianceNoticeAid}
              onChange={(value) => set("allianceNoticeAid", value)}
              error={whyNot.allianceNoticeAid}
            />
            <ChannelSelect
              label={t("Channel for the notices", "Канал для оголошень")}
              hint={
                form.allianceNoticeAid && !form.allianceNoticeChannelId
                  ? t("Choose a channel too: without one nothing is posted.", "Оберіть і канал: без нього нічого не публікується.")
                  : undefined
              }
              none={t("No channel: notices are not posted", "Без каналу: оголошення не публікуються")}
              channels={data.channels}
              value={form.allianceNoticeChannelId}
              onChange={(value) => set("allianceNoticeChannelId", value)}
              error={whyNot.allianceNoticeChannelId}
            />
          </Panel>

          <Panel title={t("Chat translation", "Переклад чату")}>
            <Languages
              languages={data.languages}
              max={max}
              value={form.translationLanguages}
              onChange={(value) => set("translationLanguages", value)}
              error={whyNot.translationLanguages}
            />
            {form.translationLanguages.length > 0 && (
              <SkipChannels
                channels={data.channels}
                value={form.translationSkipChannelIds}
                onChange={(value) => set("translationSkipChannelIds", value)}
                error={whyNot.translationSkipChannelIds}
              />
            )}
          </Panel>

          <Panel title={t("Time zone", "Часовий пояс")} text={t("Reminders and the calendar follow it.", "За ним ідуть нагадування і календар.")}>
            <TimeZone zones={data.timeZones} value={form.timeZone} onChange={(value) => set("timeZone", value)} error={whyNot.timeZone} />
          </Panel>

          <Panel
            title={t("Who manages the bot", "Хто керує ботом")}
            text={t(
              "Everyone with Discord's Manage Server permission, and one more role if you choose it.",
              "Усі, хто має в Discord право «Керувати сервером», і ще одна роль, якщо її обрати.",
            )}
          >
            {data.canChangeManagerRole ? (
              <SelectField
                label={t("Manager role", "Роль менеджера")}
                value={form.managerRoleId}
                onChange={(event) => set("managerRoleId", event.target.value)}
                error={whyNot.managerRoleId}
              >
                <option value="">{t("No extra role: only Manage Server", "Без додаткової ролі: лише «Керувати сервером»")}</option>
                {data.roles.map((entry) => (
                  <option key={entry.id} value={entry.id} disabled={!entry.assignable}>
                    {entry.assignable ? `@${entry.name}` : t(`@${entry.name} (a bot's or integration's role)`, `@${entry.name} (роль бота чи інтеграції)`)}
                  </option>
                ))}
                {form.managerRoleId && !data.roles.some((entry) => entry.id === form.managerRoleId) && (
                  <option value={form.managerRoleId}>{t(`Role ${form.managerRoleId} (not in the server any more)`, `Роль ${form.managerRoleId} (її вже немає на сервері)`)}</option>
                )}
              </SelectField>
            ) : (
              <div className="form-field">
                <span className="form-label">{t("Manager role", "Роль менеджера")}</span>
                <span className="settings-fixed">{role ? `@${role.name}` : saved.managerRoleId ? t(`Role ${saved.managerRoleId}`, `Роль ${saved.managerRoleId}`) : t("No extra role: only Manage Server", "Без додаткової ролі: лише «Керувати сервером»")}</span>
                <span className="form-hint">
                  {t(
                    "You manage the bot through this role. Only someone with the Manage Server permission can change it.",
                    "Ви керуєте ботом завдяки цій ролі. Змінити її може лише той, хто має право «Керувати сервером».",
                  )}
                </span>
              </div>
            )}
          </Panel>

          <Panel title={t("AI replies", "Відповіді ШІ")}>
            <Checkbox
              label={t("Let the bot reply in chat by itself", "Дозволити боту самому відповідати в чаті")}
              hint={t("A short reply now and then. The bot reads the channel's recent messages for it and does not store them.", "Коротка відповідь час від часу. Для неї бот читає останні повідомлення каналу, але не зберігає їх.")}
              checked={form.aiReplies}
              onChange={(on) => set("aiReplies", on)}
            />
          </Panel>
        </fieldset>

        <div ref={saveBar} className={saveBarStuck ? "save-bar" : "save-bar idle"} role="region" aria-label={t("Save the settings", "Зберегти налаштування")}>
          <div className="save-bar-state">
            {run.phase === "waiting" || run.phase === "running" ? (
              <JobWaiting running={run.phase === "running"} waited={run.waited} working={t("The bot is saving the settings…", "Бот зберігає налаштування…")}>
                {t("Usually a few seconds.", "Зазвичай кілька секунд.")}
              </JobWaiting>
            ) : refused ? (
              <span className="form-error" role="alert">
                {refused}
              </span>
            ) : localProblems ? (
              <span className="form-error">{t("Correct the marked fields first.", "Спершу виправте позначені поля.")}</span>
            ) : changed.length > 0 ? (
              <span>
                <strong>{plural(changed.length, ["change", "changes"], ["зміну", "зміни", "змін"])}</strong> {t("not saved yet:", "ще не збережено:")}{" "}
                {changed.join(", ")}
              </span>
            ) : (
              <span className="dim">{t("Everything is saved.", "Усе збережено.")}</span>
            )}
          </div>
          <div className="save-bar-actions">
            <Button disabled={working || (changed.length === 0 && !localProblems && Object.keys(problems).length === 0)} onClick={discard}>
              {t("Discard changes", "Скасувати зміни")}
            </Button>
            <Button type="submit" variant="primary" busy={working} disabled={changed.length === 0 || localProblems}>
              {t("Save", "Зберегти")}
            </Button>
          </div>
        </div>
      </form>
    </main>
  );
}

function Panel({ title, text, children }: { title: string; text?: string; children: ReactNode }) {
  return (
    <section className="panel settings-panel">
      <div className="settings-panel-head">
        <h2>{title}</h2>
        {text && <p>{text}</p>}
      </div>
      <div className="form">{children}</div>
    </section>
  );
}

/** What the bot answered to a form it took; once the form is `edited` again, only what still matters. */
function Saved({ result, edited, channelName }: { result: SettingsResult; edited: boolean; channelName: (id: string | null) => string }) {
  if (!result.saved) {
    // The marked fields say it on their own once the visitor is correcting them.
    if (edited) return null;
    return (
      <div className="outcome">
        <div className="outcome-group bad" role="alert">
          <strong>{t("Nothing was saved", "Нічого не збережено")}</strong>
          <p>
            {t(
              "The bot could not accept the marked fields. Correct them and save again.",
              "Бот не зміг прийняти позначені поля. Виправте їх і збережіть ще раз.",
            )}
          </p>
        </div>
      </div>
    );
  }
  if (edited && result.warnings.length === 0 && !result.calendar && !result.panelPosted) return null;
  // Said where the panel is, not as a warning of its own.
  const unpinned = result.warnings.some((warning) => warning.code === "panel_not_pinned");
  return (
    <div className="outcome">
      {!edited && (
        <div className="outcome-group good" role="status">
          <strong>{result.changed.length > 0 ? t("Saved", "Збережено") : t("Nothing needed saving", "Зберігати було нічого")}</strong>
          <p>
            {result.changed.length > 0
              ? t(`Changed: ${fieldLabels(result.changed).join(", ")}. The bot is using the new settings already.`, `Змінено: ${fieldLabels(result.changed).join(", ")}. Бот уже користується новими налаштуваннями.`)
              : t("The settings already were as in the form.", "Налаштування вже були такими, як у формі.")}
          </p>
        </div>
      )}
      {result.warnings.filter((warning) => warning.code !== "panel_not_pinned").map((warning) => (
        <div className="outcome-group warn" key={`${warning.code}:${warning.field ?? ""}`}>
          <strong>{warning.code === "bot_cannot_post" ? t("The bot can't post in a chosen channel", "Бот не може писати в обраному каналі") : warning.code === "kingdom_unchecked" ? t("The kingdom was not checked", "Королівство не перевірено") : warning.code === "alliance_notice_off" ? t("Alliance notices are off", "Оголошення альянсу вимкнено") : warning.code === "panel_not_posted" ? t("The gift-code panel is not posted", "Панель подарункових кодів не опубліковано") : t("Worth a look", "Варто глянути")}</strong>
          <p>
            {warning.code === "bot_cannot_post"
              ? t(
                  `The ${fieldLabel(warning.field ?? "")} is saved as ${channelName(result.settings[warning.field as "giftCodeChannelId"] ?? null)}, but the bot can't post there. Give it View Channel, Send Messages and Embed Links in that channel in Discord.`,
                  `Збережено ${fieldLabel(warning.field ?? "")}: ${channelName(result.settings[warning.field as "giftCodeChannelId"] ?? null)}, але бот не може там писати. Дайте йому в Discord права «Переглядати канал», «Надсилати повідомлення» та «Вбудовувати посилання» в цьому каналі.`,
                )
              : warning.code === "kingdom_unchecked"
                ? t(
                    "The event calendar (kingshot.net) didn't answer, so the bot could not check the kingdom's number. It is saved as you entered it.",
                    "Календар подій (kingshot.net) не відповів, тож бот не зміг перевірити номер королівства. Його збережено так, як ви ввели.",
                  )
                : warning.code === "alliance_notice_off"
                  ? t(
                      "The alliance was in the old kingdom. Choose one of the new kingdom under Alliance notices.",
                      "Альянс був зі старого королівства. Оберіть альянс нового королівства в розділі «Оголошення альянсу».",
                    )
                  : warning.code === "panel_not_posted"
                    ? t(
                        "The gift-code channel is saved, but the bot could not post the panel there. In Discord, open /settings, Channels, and post it from there.",
                        "Канал подарункових кодів збережено, але бот не зміг опублікувати в ньому панель. У Discord відкрийте /settings, розділ «Канали», і опублікуйте її там.",
                      )
                    : warning.message}
          </p>
        </div>
      ))}
      {result.panelPosted && (
        <div className="outcome-group">
          <strong>{t("The gift-code panel is posted", "Панель подарункових кодів опубліковано")}</strong>
          <p>{t(`It is in ${channelName(result.settings.giftCodeChannelId)}: players add their IDs there.`, `Вона в ${channelName(result.settings.giftCodeChannelId)}: гравці додають там свої ID.`)}
            {unpinned && <> {t("Pin it so they can always find it.", "Закріпіть панель, щоб її завжди було легко знайти.")}</>}
          </p>
        </div>
      )}
      {result.calendar && (
        <div className={result.calendar.posted ? "outcome-group" : "outcome-group warn"}>
          <strong>{result.calendar.posted ? t("Today's calendar is posted", "Сьогоднішній календар опубліковано") : t("Today's calendar is not posted yet", "Сьогоднішній календар ще не опубліковано")}</strong>
          <p>
            {result.calendar.posted
              ? t(`The bot posted today's events in ${channelName(result.settings.calendarChannelId)}.`, `Бот опублікував сьогоднішні події в ${channelName(result.settings.calendarChannelId)}.`)
              : t(
                  `The bot could not post today's events in ${channelName(result.settings.calendarChannelId)} just now.`,
                  `Бот не зміг щойно опублікувати сьогоднішні події в ${channelName(result.settings.calendarChannelId)}.`,
                )}
            {!result.calendar.posted && result.calendar.message && <> {t("The bot says:", "Бот каже:")} <q lang="en">{result.calendar.message}</q></>}
          </p>
        </div>
      )}
    </div>
  );
}

interface ChannelSelectProps {
  label: string;
  hint?: string;
  /** A line under the field, with links: what else belongs to this setting and where it is. */
  more?: ReactNode;
  /** What "no channel" means for this setting. */
  none: string;
  /** Offers the server's general channel, which only the bot can name. */
  general?: boolean;
  channels: ChannelRow[];
  value: string;
  onChange: (value: string) => void;
  error?: string;
}

/** The value of "the server's general channel" in a list of channels. */
const GENERAL = "general";

const postable = (channel: ChannelRow): boolean => channel.kind === "text" || channel.kind === "news";

/** The words of one channel in a list: its name, and that the bot can't post there. */
export function channelOption(channel: ChannelRow): string {
  const name = channelLabel(channel.name, channel.kind);
  return channel.botCanPost === false ? t(`${name} (the bot can't post here)`, `${name} (бот не може тут писати)`) : name;
}

/** The channels a setting or a reminder can take, under their categories. */
export function ChannelOptions({ channels }: { channels: ChannelRow[] }) {
  const usable = channels.filter(postable);
  const loose = usable.filter((channel) => !channel.categoryId || !channels.some((entry) => entry.id === channel.categoryId));
  const categories = channels.filter((channel) => channel.kind === "category");
  const option = (channel: ChannelRow) => (
    <option key={channel.id} value={channel.id}>
      {channelOption(channel)}
    </option>
  );
  return (
    <>
      {loose.map(option)}
      {categories.map((category) => {
        const inside = usable.filter((channel) => channel.categoryId === category.id);
        return inside.length > 0 ? (
          <optgroup key={category.id} label={category.name}>
            {inside.map(option)}
          </optgroup>
        ) : null;
      })}
    </>
  );
}

function ChannelSelect({ label, hint, more, none, general = false, channels, value, onChange, error }: ChannelSelectProps) {
  const chosen = channels.find((channel) => channel.id === value);
  const field = (
    <SelectField
      label={label}
      hint={hint}
      error={error}
      warning={
        chosen?.botCanPost === false
          ? t(
              "The bot can't post in this channel now: in Discord, give it View Channel, Send Messages and Embed Links there.",
              "Зараз бот не може писати в цьому каналі: дайте йому в Discord права «Переглядати канал», «Надсилати повідомлення» та «Вбудовувати посилання».",
            )
          : undefined
      }
      value={value}
      onChange={(event) => onChange(event.target.value)}
    >
      <option value="">{none}</option>
      {general && <option value={GENERAL}>{t("The server's general channel", "Загальний канал сервера")}</option>}
      <ChannelOptions channels={channels} />
      {value && value !== GENERAL && (!chosen || !postable(chosen)) && <option value={value}>{chosen ? channelLabel(chosen.name, chosen.kind) : t(`Channel ${value} (not in the server any more)`, `Канал ${value} (його вже немає на сервері)`)}</option>}
    </SelectField>
  );
  if (!more) return field;
  return (
    <div className="form-field">
      {field}
      <span className="form-hint">{more}</span>
    </div>
  );
}

/** The kingdom in what is typed, or null while it is not a number the bot takes. */
const kingdomNumber = (typed: string): number | null => (/^\d{1,5}$/.test(typed.trim()) && Number(typed) >= 1 ? Number(typed) : null);

interface AllianceSelectProps {
  api: string;
  /** The kingdom in the form, saved or not: the alliances offered are its own. */
  kingdom: number | null;
  saved: SettingsValues;
  value: string;
  onChange: (value: string) => void;
  error?: string;
}

/** The alliance whose notices are posted. Its kingdom's list comes from the game through the bot, so only when asked for. */
function AllianceSelect({ api, kingdom, saved, value, onChange, error }: AllianceSelectProps) {
  const lookup = useBotJob<AllianceList>(api);
  // Which kingdom was asked about: an answer for another one is not shown.
  const [asked, setAsked] = useState<number | null>(null);
  const about = asked !== null && asked === kingdom;
  const list = about ? lookup.result : null;
  const found = plural(list?.alliances.length ?? 0, ["alliance", "alliances"], ["альянс", "альянси", "альянсів"]);
  const looking = lookup.phase === "sending" || lookup.phase === "waiting" || lookup.phase === "running";
  const refusal = about ? lookup.refusal : undefined;
  const why =
    refusal !== undefined
      ? (tooManyJobs(refusal) ?? (refusal instanceof Error ? refusal.message : String(refusal)))
      : about && lookup.failure
        ? failureText(lookup.failure, {
            lookup_failed: t("The bot could not load the kingdom's alliances. Try again in a minute.", "Бот не зміг завантажити альянси королівства. Спробуйте ще раз за хвилину."),
            loading: t("The list was still loading. Ask for it again in a few seconds.", "Список ще завантажувався. Запросіть його ще раз за кілька секунд."),
            not_configured: t("This bot has no game data service to read alliances from.", "Цей бот не має сервісу даних гри, звідки читати альянси."),
            timeout: t("The bot didn't load the alliances in time. Try again.", "Бот не встиг завантажити альянси. Спробуйте ще раз."),
          })
        : undefined;
  const left = saved.allianceNoticeAid !== null && kingdom !== null && kingdom !== saved.kingdom && value === "";
  return (
    <div className="form-field">
      <SelectField
        label={t("Alliance", "Альянс")}
        value={value}
        disabled={!list && value === ""}
        onChange={(event) => onChange(event.target.value)}
        error={error}
        warning={
          left
            ? t(
                `${saved.allianceNoticeName ?? "The alliance"} is in kingdom ${saved.kingdom}: choose one of kingdom ${kingdom}, or its notices stop.`,
                `${saved.allianceNoticeName ?? "Цей альянс"} з королівства ${saved.kingdom}. Оберіть альянс королівства ${kingdom}, інакше оголошення припиняться.`,
              )
            : undefined
        }
        hint={
          kingdom === null
            ? t("Enter the server's kingdom above first.", "Спершу введіть вище королівство сервера.")
            : t("One of the kingdom's strongest alliances.", "Один із найсильніших альянсів королівства.")
        }
      >
        <option value="">{t("No alliance: notices are off", "Без альянсу: оголошення вимкнено")}</option>
        {value !== "" && !list?.alliances.some((alliance) => alliance.aid === value) && (
          <option value={value}>{(value === saved.allianceNoticeAid && saved.allianceNoticeName) || t(`Alliance ${value}`, `Альянс ${value}`)}</option>
        )}
        {list?.alliances.map((alliance) => (
          <option key={alliance.aid} value={alliance.aid}>
            {allianceName(alliance)}
          </option>
        ))}
      </SelectField>
      {why && (
        <span className="form-error" role="alert">
          {why}
        </span>
      )}
      {list ? (
        <span className="form-hint" role="status">
          {list.alliances.length > 0
            ? t(`${found} of kingdom ${kingdom} to choose from.`, `На вибір ${found} королівства ${kingdom}.`)
            : t("No alliances were found in this kingdom. Check the number.", "У цьому королівстві альянсів не знайдено. Перевірте номер.")}
        </span>
      ) : (
        <span>
          <Button
            small
            busy={looking}
            disabled={kingdom === null}
            onClick={() => {
              setAsked(kingdom);
              lookup.start(() => send("POST", `${api}/alliances/lookup`, { kingdom }));
            }}
          >
            {kingdom === null ? t("Show the alliances", "Показати альянси") : t(`Show the alliances of kingdom ${kingdom}`, `Показати альянси королівства ${kingdom}`)}
          </Button>
        </span>
      )}
    </div>
  );
}

const languageNames = new Intl.DisplayNames(LOCALE, { type: "language", fallback: "none" });
/** By country the two Chinese scripts would read "Chinese (China)" and "Chinese (Taiwan)". */
const SCRIPTS: Record<string, string> = { "zh-CN": "zh-Hans", "zh-TW": "zh-Hant" };

/** A language by its own name, then by the visitor's word for it: "Deutsch, German". */
function languageLabel(language: ServerSettings["languages"][number]): string {
  const known = languageNames.of(SCRIPTS[language.code] ?? language.code) ?? language.name;
  return known.toLocaleLowerCase(LOCALE) === language.native.toLocaleLowerCase(LOCALE) ? language.native : `${language.native}, ${known}`;
}

interface LanguagesProps {
  languages: ServerSettings["languages"];
  max: number;
  value: string[];
  onChange: (value: string[]) => void;
  error?: string;
}

function Languages({ languages, max, value, onChange, error }: LanguagesProps) {
  const full = value.length >= max;
  return (
    <fieldset className="languages">
      <legend className="form-label">
        {t("Languages", "Мови")}{" "}
        <span className="dim">
          {value.length === 0 ? t("none chosen: translation is off", "жодної не обрано: переклад вимкнено") : t(`${num(value.length)} of ${num(max)} chosen`, `обрано ${num(value.length)} з ${num(max)}`)}
        </span>
      </legend>
      <div className="languages-grid">
        {languages.map((language) => {
          const on = value.includes(language.code);
          return (
            <Checkbox
              key={language.code}
              label={`${language.flag} ${languageLabel(language)}`}
              checked={on}
              disabled={!on && full}
              onChange={(next) => onChange(next ? [...value, language.code] : value.filter((code) => code !== language.code))}
            />
          );
        })}
      </div>
      {error ? (
        <span className="form-error" role="alert">
          {error}
        </span>
      ) : (
        full && <span className="form-hint">{t("Untick one to choose another.", "Щоб обрати іншу, зніміть одну з обраних.")}</span>
      )}
    </fieldset>
  );
}

interface SkipChannelsProps {
  channels: ChannelRow[];
  value: string[];
  onChange: (value: string[]) => void;
  error?: string;
}

/** The channels whose chat stays as it is written: added from a list, taken away one by one. */
function SkipChannels({ channels, value, onChange, error }: SkipChannelsProps) {
  const full = value.length >= MAX_SKIP_CHANNELS;
  const nameOf = (id: string): string => {
    const channel = channels.find((entry) => entry.id === id);
    return channel ? channelLabel(channel.name, channel.kind) : t("a deleted channel", "видалений канал");
  };
  return (
    <div className="form-field">
      <SelectField
        label={t("Channels without translation", "Канали без перекладу")}
        hint={full ? t(`${MAX_SKIP_CHANNELS} channels at most.`, `Щонайбільше ${MAX_SKIP_CHANNELS} каналів.`) : undefined}
        error={error}
        value=""
        disabled={full}
        onChange={(event) => event.target.value && onChange([...value, event.target.value])}
      >
        <option value="">{t("Add a channel", "Додати канал")}</option>
        <ChannelOptions channels={channels.filter((channel) => !value.includes(channel.id))} />
      </SelectField>
      <div className="zone-picks">
        {value.map((id) => (
          <button
            type="button"
            className="zone-pick skipped"
            key={id}
            aria-label={t(`Translate ${nameOf(id)} again`, `Знову перекладати ${nameOf(id)}`)}
            onClick={() => onChange(value.filter((entry) => entry !== id))}
          >
            {nameOf(id)}
            <CloseIcon />
          </button>
        ))}
      </div>
    </div>
  );
}

function clockIn(zone: string): string | null {
  try {
    return new Intl.DateTimeFormat(LOCALE, { timeZone: zone, hour: "2-digit", minute: "2-digit", weekday: "short" }).format(new Date());
  } catch {
    return null;
  }
}

/** Old names some browsers still give for a zone the list knows by its new name. */
const RENAMED_ZONES: Record<string, string> = { "Europe/Kiev": "Europe/Kyiv", "Asia/Calcutta": "Asia/Kolkata", "Asia/Saigon": "Asia/Ho_Chi_Minh", "Asia/Rangoon": "Asia/Yangon" };

/** A few zones the servers use most, one tap each: typing a name is slow on a phone. */
const COMMON_ZONES = ["Europe/Kyiv", "Europe/Warsaw", "Europe/Berlin", "Europe/London", "UTC"];

/** The visitor's own zone, by the name the list has; null when the list doesn't have it. */
function ownZone(zones: string[]): string | null {
  try {
    const own = Intl.DateTimeFormat().resolvedOptions().timeZone;
    const name = RENAMED_ZONES[own] ?? own;
    return zones.includes(name) ? name : null;
  } catch {
    return null;
  }
}

function TimeZone({ zones, value, onChange, error }: { zones: string[]; value: string; onChange: (value: string) => void; error?: string }) {
  const list = useId();
  const zone = meantZone(value, zones);
  const now = zones.includes(zone) ? clockIn(zone) : null;
  const mine = ownZone(zones);
  const picks = COMMON_ZONES.filter((zone) => zones.includes(zone) && zone !== value.trim() && zone !== mine);
  return (
    // The panel's title is the field's label too; the label itself is only read out.
    <div className="lone-field">
      <TextField
        label={t("Time zone", "Часовий пояс")}
        list={list}
        autoComplete="off"
        spellCheck={false}
        maxLength={64}
        placeholder="Europe/Kyiv"
        value={value}
        onChange={(event) => onChange(event.target.value)}
        error={error}
        hint={
          now
            ? t(`It is ${now} there now.`, `Зараз там ${now}.`)
            : t("Start typing a city, for example Kyiv or Warsaw, and choose a name from the list, or type an offset, such as UTC+2.", "Почніть вводити місто, наприклад Kyiv чи Warsaw, і оберіть назву зі списку або введіть різницю з UTC, наприклад UTC+2.")
        }
      />
      <datalist id={list}>
        {/* Not the fixed offsets: whoever types GMT+2 would be offered Etc/GMT+2, two hours behind UTC. */}
        {zones.filter((zone) => !/^(Etc\/|GMT.)/.test(zone)).map((zone) => (
          <option key={zone} value={zone} />
        ))}
      </datalist>
      <div className="zone-picks">
        {mine && mine !== value.trim() && (
          <button type="button" className="zone-pick own" onClick={() => onChange(mine)}>
            {t(`Use my time zone (${mine})`, `Мій часовий пояс (${mine})`)}
          </button>
        )}
        {picks.map((zone) => (
          <button type="button" className="zone-pick" key={zone} onClick={() => onChange(zone)}>
            {zone}
          </button>
        ))}
      </div>
    </div>
  );
}
