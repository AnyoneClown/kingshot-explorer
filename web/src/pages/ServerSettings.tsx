// A server's settings, for its managers: what /settings does in Discord, as one form.
// Saving is work for the bot (docs/web-api.md, "Settings"): the form is saved whole or not at all.
import { type ReactNode, useEffect, useId, useMemo, useRef, useState } from "react";
import { Link } from "react-router";

import type { AllianceList, ChannelRow, ServerSettings, SettingName, SettingsProblem, SettingsResult, SettingsValues } from "../types";
import { ApiError, send, useApi } from "../api";
import { Failure, Loading } from "../components/bits";
import { Button, Checkbox, SelectField, TextField, useBottomBarSpace } from "../components/ui";
import { allianceName, channelLabel, num, plural } from "../format";
import { LOCALE, t } from "../i18n";
import { JobFailed, JobWaiting, failureText, tooManyJobs, useBotJob } from "../jobs";
import { serverLabel, useScope } from "../me";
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
  translationLanguages: string[];
  timeZone: string;
  managerRoleId: string;
  aiReplies: boolean;
}

const toForm = (settings: SettingsValues): Form => ({
  kingdom: settings.kingdom === null ? "" : String(settings.kingdom),
  giftCodeChannelId: settings.giftCodeChannelId ?? "",
  calendarChannelId: settings.calendarChannelId ?? "",
  updateNewsChannelId: settings.updateNewsChannelId ?? "",
  updateNewsEnabled: settings.updateNewsEnabled,
  allianceNoticeAid: settings.allianceNoticeAid ?? "",
  allianceNoticeChannelId: settings.allianceNoticeChannelId ?? "",
  translationLanguages: settings.translationLanguages,
  timeZone: settings.timeZone,
  managerRoleId: settings.managerRoleId ?? "",
  aiReplies: settings.aiReplies,
});

const FIELD_LABELS: Record<SettingName, string> = {
  kingdom: t("kingdom", "королівство"),
  giftCodeChannelId: t("gift-code channel", "канал подарункових кодів"),
  calendarChannelId: t("calendar channel", "канал календаря"),
  updateNewsChannelId: t("bot news channel", "канал новин бота"),
  updateNewsEnabled: t("bot news", "новини бота"),
  allianceNoticeAid: t("alliance for notices", "альянс для оголошень"),
  allianceNoticeChannelId: t("alliance notice channel", "канал оголошень альянсу"),
  translationLanguages: t("translation languages", "мови перекладу"),
  timeZone: t("time zone", "часовий пояс"),
  managerRoleId: t("manager role", "роль менеджера"),
  aiReplies: t("AI replies", "відповіді ШІ"),
};

const fieldLabel = (name: string): string => FIELD_LABELS[name as SettingName] ?? name;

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
    case "unknown_time_zone":
      return t(
        "Choose a time zone from the list, for example Europe/Kyiv. An offset like GMT+2 is not accepted: it would ignore summer time.",
        "Оберіть часовий пояс зі списку, наприклад Europe/Kyiv. Зсув на кшталт GMT+2 не приймається: він не врахував би літній час.",
      );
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

const UNKNOWN_ZONE = t(
  "Choose a time zone from the list, for example Europe/Kyiv: start typing a city and pick its name.",
  "Оберіть часовий пояс зі списку, наприклад Europe/Kyiv: почніть вводити місто й оберіть його назву.",
);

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

  for (const name of ["giftCodeChannelId", "calendarChannelId", "updateNewsChannelId", "allianceNoticeAid", "allianceNoticeChannelId"] as const) {
    const value = form[name] || null;
    if (value !== saved[name]) changes[name] = value;
  }
  // Choosing a news channel switches the news on unless the form says otherwise: say it.
  if (form.updateNewsEnabled !== saved.updateNewsEnabled || "updateNewsChannelId" in changes) changes.updateNewsEnabled = form.updateNewsEnabled;
  if (form.translationLanguages.join(",") !== saved.translationLanguages.join(",")) changes.translationLanguages = form.translationLanguages;

  const zone = form.timeZone.trim();
  if (zone === "") local.timeZone = t("Choose a time zone from the list.", "Оберіть часовий пояс зі списку.");
  // A name the bot doesn't know ("Kyiv", "GMT+2") is caught here, not after a round trip.
  // The saved zone stays acceptable even if the list no longer has it.
  else if (zone !== saved.timeZone && !timeZones.includes(zone)) local.timeZone = UNKNOWN_ZONE;
  else if (zone !== saved.timeZone) changes.timeZone = zone;

  if (canChangeManagerRole && (form.managerRoleId || null) !== saved.managerRoleId) changes.managerRoleId = form.managerRoleId || null;
  if (form.aiReplies !== saved.aiReplies) changes.aiReplies = form.aiReplies;
  // The news switch alone, unchanged, is not a change.
  if (Object.keys(changes).length === 1 && "updateNewsEnabled" in changes && form.updateNewsEnabled === saved.updateNewsEnabled) delete changes.updateNewsEnabled;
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
  // The news switch travels with the news channel; it counts as a change only when it differs.
  const changed =
    plan && form && saved ? (Object.keys(plan.changes) as SettingName[]).filter((name) => name !== "updateNewsEnabled" || form.updateNewsEnabled !== saved.updateNewsEnabled) : [];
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
  const zoneKnown = data.timeZones.includes(form.timeZone.trim());

  return (
    <main className="page settings-page">
      <div className="page-head">
        <div>
          <h1>{t("Settings", "Налаштування")}</h1>
          <p>
            {t(
              `How the bot works in ${scope.server ? serverLabel(scope.server) : "this server"}: the same settings as /settings in Discord. Changes are saved together when you press Save, and the bot uses them at once.`,
              `Як бот працює ${scope.server ? `на сервері ${serverLabel(scope.server)}` : "на цьому сервері"}: ті самі налаштування, що й /settings у Discord. Зміни зберігаються разом, коли ви натискаєте «Зберегти», і бот одразу ними користується.`,
            )}
          </p>
        </div>
      </div>

      <div ref={top} className="settings-outcome" aria-live="polite">
        {outcome?.kind === "saved" && <Saved result={outcome.result} edited={outcome.edited ?? false} channelName={channelName} />}
        {run.phase === "failed" && run.failure && (
          <JobFailed title={run.failure.code === "timeout" || run.failure.code === "lost" ? t("The bot's answer didn't arrive", "Відповідь бота не надійшла") : t("The settings were not saved", "Налаштування не збережено")}>
            {failureText(run.failure, {
              timeout: t(
                "The bot didn't finish in time, so it is not known whether the settings were saved. The form below now shows what is saved: check it, and save again if your changes are missing.",
                "Бот не встиг завершити, тож невідомо, чи налаштування збережено. Форма нижче тепер показує те, що збережено: перевірте її і збережіть ще раз, якщо ваших змін немає.",
              ),
            })}
            {run.failure.code === "lost" && " " + t("The form below shows what is saved now.", "Форма нижче показує те, що збережено зараз.")}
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
          <Panel
            title={t("Game", "Гра")}
            text={t("The kingdom this server plays in. The daily event calendar and player lookups use it.", "Королівство, у якому грає цей сервер. Його використовують щоденний календар подій і пошук гравців.")}
          >
            <TextField
              label={t("Kingdom", "Королівство")}
              inputMode="numeric"
              autoComplete="off"
              placeholder={t("for example 830", "наприклад 830")}
              value={form.kingdom}
              onChange={(event) => setKingdom(event.target.value)}
              error={whyNot.kingdom}
              hint={
                saved.kingdom === null
                  ? t("A number from 1 to 99999. Once set, it can be changed but not removed.", "Число від 1 до 99999. Задане королівство можна змінити, але не прибрати.")
                  : t("Can be changed, but not removed. The bot checks a new number with the event calendar.", "Можна змінити, але не прибрати. Новий номер бот звіряє з календарем подій.")
              }
            />
          </Panel>

          <Panel
            title={t("Channels", "Канали")}
            text={t(
              "Where the bot posts. Text and announcement channels can be chosen; one where the bot can't post now is marked, and you can still choose it and fix its permissions after.",
              "Куди бот пише. Обрати можна текстові канали й канали оголошень; канал, де бот зараз не може писати, позначено, але його теж можна обрати, а права виправити потім.",
            )}
          >
            <ChannelSelect
              label={t("Gift codes", "Подарункові коди")}
              hint={t("Summaries of redeemed codes and the gift-code panel go here.", "Сюди надходять підсумки активованих кодів і панель подарункових кодів.")}
              none={t("No channel: no summaries", "Без каналу: підсумків не буде")}
              channels={data.channels}
              value={form.giftCodeChannelId}
              onChange={(value) => set("giftCodeChannelId", value)}
              error={whyNot.giftCodeChannelId}
            />
            <ChannelSelect
              label={t("Daily event calendar", "Щоденний календар подій")}
              hint={t("Needs a kingdom. The bot posts the day's events here every day.", "Потрібне королівство. Бот щодня публікує тут події дня.")}
              more={
                <>
                  {t("Pings a few minutes before chosen events are set on the Reminders page:", "Сповіщення за кілька хвилин до обраних подій налаштовують на сторінці нагадувань:")}{" "}
                  <Link to={`${scope.base}/reminders#event-pings`}>{t("Event pings", "Сповіщення про події")}</Link>
                </>
              }
              none={t("No channel: no calendar", "Без каналу: календаря не буде")}
              channels={data.channels}
              value={form.calendarChannelId}
              onChange={(value) => set("calendarChannelId", value)}
              error={whyNot.calendarChannelId}
            />
            <ChannelSelect
              label={t("Bot news", "Новини бота")}
              hint={t("Short notes about what is new in the bot.", "Короткі повідомлення про нове в боті.")}
              none={t("The server's general channel", "Загальний канал сервера")}
              channels={data.channels}
              value={form.updateNewsChannelId}
              onChange={(value) => {
                set("updateNewsChannelId", value);
                // As in Discord: choosing a channel switches the news on.
                if (value) set("updateNewsEnabled", true);
              }}
              error={whyNot.updateNewsChannelId}
            />
            <Checkbox
              label={t("Post bot news in this server", "Публікувати новини бота на цьому сервері")}
              hint={whyNot.updateNewsEnabled}
              checked={form.updateNewsEnabled}
              onChange={(on) => set("updateNewsEnabled", on)}
            />
          </Panel>

          <Panel
            title={t("Alliance notices", "Оголошення альянсу")}
            text={t(
              "When an R4 or R5 writes a new notice in the game, the bot posts it in this server within about ten minutes, translated into the chat languages chosen below.",
              "Коли R4 або R5 пише в грі нове оголошення, бот приблизно за десять хвилин публікує його на цьому сервері з перекладом мовами чату, обраними нижче.",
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
                  : t("After a new choice is saved, the alliance's current notice appears here in a few minutes.", "Після збереження нового вибору поточне оголошення альянсу з'явиться тут за кілька хвилин.")
              }
              none={t("No channel: notices are not posted", "Без каналу: оголошення не публікуються")}
              channels={data.channels}
              value={form.allianceNoticeChannelId}
              onChange={(value) => set("allianceNoticeChannelId", value)}
              error={whyNot.allianceNoticeChannelId}
            />
          </Panel>

          <Panel
            title={t("Chat translation", "Переклад чату")}
            text={t(
              `Messages are translated between the chosen languages, at most ${num(max)}. With none chosen, translation is off.`,
              `Повідомлення перекладаються між обраними мовами, щонайбільше ${num(max)}. Якщо не обрано жодної, переклад вимкнено.`,
            )}
          >
            <Languages
              languages={data.languages}
              max={max}
              value={form.translationLanguages}
              onChange={(value) => set("translationLanguages", value)}
              error={whyNot.translationLanguages}
            />
          </Panel>

          <Panel title={t("Time zone", "Часовий пояс")} text={t("Reminder times are entered and shown on this clock.", "Час нагадувань вводиться й показується за цим годинником.")}>
            <TimeZone zones={data.timeZones} value={form.timeZone} onChange={(value) => set("timeZone", value)} error={whyNot.timeZone} known={zoneKnown} />
          </Panel>

          <Panel
            title={t("Who manages the bot", "Хто керує ботом")}
            text={t(
              "Members with Discord's Manage Server or Administrator permission always manage the bot here and on this site. One more role can be given the same rights.",
              "Учасники з правом Discord «Керувати сервером» або «Адміністратор» завжди керують ботом тут і на цьому сайті. Такі самі права можна дати ще одній ролі.",
            )}
          >
            {data.canChangeManagerRole ? (
              <SelectField
                label={t("Manager role", "Роль менеджера")}
                value={form.managerRoleId}
                onChange={(event) => set("managerRoleId", event.target.value)}
                error={whyNot.managerRoleId}
                hint={t("A role of a bot or an integration can't be chosen.", "Роль бота чи інтеграції обрати не можна.")}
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
                    "You manage the bot through this role, so you can't change it: only someone with Discord's Manage Server or Administrator permission can.",
                    "Ви керуєте ботом завдяки цій ролі, тож не можете її змінити: це може лише той, хто має в Discord право «Керувати сервером» або «Адміністратор».",
                  )}
                </span>
              </div>
            )}
          </Panel>

          <Panel title={t("AI replies", "Відповіді ШІ")} text={t("Now and then the bot joins the chat with a short reply written by an AI model.", "Час від часу бот долучається до розмови короткою відповіддю, яку пише модель ШІ.")}>
            <Checkbox
              label={t("Let the bot reply in chat by itself", "Дозволити боту самому відповідати в чаті")}
              hint={t("It reads recent messages of the channel to answer and does not store them.", "Щоб відповісти, він читає останні повідомлення каналу й не зберігає їх.")}
              checked={form.aiReplies}
              onChange={(on) => set("aiReplies", on)}
            />
          </Panel>
        </fieldset>

        <div ref={saveBar} className={saveBarStuck ? "save-bar" : "save-bar idle"} role="region" aria-label={t("Save the settings", "Зберегти налаштування")}>
          <div className="save-bar-state">
            {run.phase === "waiting" || run.phase === "running" ? (
              <JobWaiting running={run.phase === "running"} waited={run.waited} working={t("The bot is saving the settings…", "Бот зберігає налаштування…")}>
                {t("Usually a few seconds; a new kingdom is checked with the event calendar first.", "Зазвичай кілька секунд; нове королівство спершу звіряється з календарем подій.")}
              </JobWaiting>
            ) : refused ? (
              <span className="form-error" role="alert">
                {refused}
              </span>
            ) : localProblems ? (
              <span className="form-error">{t("Correct the marked fields first.", "Спершу виправте позначені поля.")}</span>
            ) : changed.length > 0 ? (
              <span>
                <strong>{plural(changed.length, ["change", "changes"], ["зміна", "зміни", "змін"])}</strong> {t("not saved yet:", "ще не збережено:")}{" "}
                {changed.map(fieldLabel).join(", ")}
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

function Panel({ title, text, children }: { title: string; text: string; children: ReactNode }) {
  return (
    <section className="panel settings-panel">
      <div className="settings-panel-head">
        <h2>{title}</h2>
        <p>{text}</p>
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
              "The bot checked the form against the server as it is now and found a problem. No setting was changed: correct the marked fields and save again.",
              "Бот звірив форму з сервером, яким він є зараз, і знайшов помилку. Жодне налаштування не змінено: виправте позначені поля і збережіть ще раз.",
            )}
          </p>
        </div>
      </div>
    );
  }
  if (edited && result.warnings.length === 0 && !result.calendar) return null;
  return (
    <div className="outcome">
      {!edited && (
        <div className="outcome-group good" role="status">
          <strong>{result.changed.length > 0 ? t("Saved", "Збережено") : t("Nothing needed saving", "Зберігати було нічого")}</strong>
          <p>
            {result.changed.length > 0
              ? t(`Changed: ${result.changed.map(fieldLabel).join(", ")}. The bot is using the new settings already.`, `Змінено: ${result.changed.map(fieldLabel).join(", ")}. Бот уже користується новими налаштуваннями.`)
              : t("The settings already were as in the form.", "Налаштування вже були такими, як у формі.")}
          </p>
        </div>
      )}
      {result.warnings.map((warning) => (
        <div className="outcome-group warn" key={`${warning.code}:${warning.field ?? ""}`}>
          <strong>{warning.code === "bot_cannot_post" ? t("The bot can't post in a chosen channel", "Бот не може писати в обраному каналі") : warning.code === "kingdom_unchecked" ? t("The kingdom was not checked", "Королівство не перевірено") : warning.code === "alliance_notice_off" ? t("Alliance notices are off", "Оголошення альянсу вимкнено") : t("Worth a look", "Варто глянути")}</strong>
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
                  : warning.message}
          </p>
        </div>
      ))}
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
  hint: string;
  /** A line under the field, with links: what else belongs to this setting and where it is. */
  more?: ReactNode;
  /** What "no channel" means for this setting. */
  none: string;
  channels: ChannelRow[];
  value: string;
  onChange: (value: string) => void;
  error?: string;
}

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

function ChannelSelect({ label, hint, more, none, channels, value, onChange, error }: ChannelSelectProps) {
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
      <ChannelOptions channels={channels} />
      {value && (!chosen || !postable(chosen)) && <option value={value}>{chosen ? channelLabel(chosen.name, chosen.kind) : t(`Channel ${value} (not in the server any more)`, `Канал ${value} (його вже немає на сервері)`)}</option>}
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
                `${saved.allianceNoticeName ?? "Альянс"} — з королівства ${saved.kingdom}: оберіть альянс королівства ${kingdom}, інакше оголошення припиняться.`,
              )
            : undefined
        }
        hint={
          kingdom === null
            ? t("Enter the server's kingdom above first.", "Спершу введіть вище королівство сервера.")
            : t("One of the kingdom's 15 strongest alliances.", "Один із 15 найсильніших альянсів королівства.")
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
              label={`${language.flag} ${language.native}${language.native === language.name ? "" : ` (${language.name})`}`}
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
        full && <span className="form-hint">{t("That is the most the bot translates between. Untick one to choose another.", "Це найбільше, між скількома бот перекладає. Зніміть одну, щоб обрати іншу.")}</span>
      )}
    </fieldset>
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

function TimeZone({ zones, value, onChange, error, known }: { zones: string[]; value: string; onChange: (value: string) => void; error?: string; known: boolean }) {
  const list = useId();
  const now = known ? clockIn(value.trim()) : null;
  // While the visitor types, a half-typed name is not an error yet: the hint says what to do.
  const [typing, setTyping] = useState(false);
  const mine = ownZone(zones);
  const picks = COMMON_ZONES.filter((zone) => zones.includes(zone) && zone !== value.trim() && zone !== mine);
  return (
    <>
      <TextField
        label={t("Time zone", "Часовий пояс")}
        list={list}
        autoComplete="off"
        spellCheck={false}
        placeholder="Europe/Kyiv"
        value={value}
        onChange={(event) => onChange(event.target.value)}
        onFocus={() => setTyping(true)}
        onBlur={() => setTyping(false)}
        error={typing && error === UNKNOWN_ZONE ? undefined : error}
        hint={
          now
            ? t(`It is ${now} there now.`, `Зараз там ${now}.`)
            : t("Start typing a city, for example Kyiv or Warsaw, and choose a name from the list.", "Почніть вводити місто, наприклад Kyiv чи Warsaw, і оберіть назву зі списку.")
        }
      />
      <datalist id={list}>
        {zones.map((zone) => (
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
    </>
  );
}
