// Putting a whole alliance on a server's list, for its managers: what /giftadmin import does.
// Two jobs for the bot: the kingdom's alliances to choose from, then the import itself, which
// says how far it is while it runs (docs/web-api.md, "Alliance import").
import { type ReactNode, useEffect, useId, useMemo, useRef, useState } from "react";

import type { AllianceChoice, AllianceImportResult, AllianceList, JobProgress, JobView, ServerSettings } from "../types";
import { send, useApi } from "../api";
import { Button, Modal, Spinner, TextField, useToast } from "../components/ui";
import { num, plural } from "../format";
import { LOCALE, t } from "../i18n";
import { JobFailed, JobWaiting, failureText, tooManyJobs, useBotJob } from "../jobs";
import { useScope } from "../me";
import { CleanupLink, Group } from "./AddAccounts";

const accounts = (count: number): string => plural(count, ["account", "accounts"], ["акаунт", "акаунти", "акаунтів"]);
const members = (count: number): string => plural(count, ["member", "members"], ["учасник", "учасники", "учасників"]);
const compact = new Intl.NumberFormat(LOCALE, { notation: "compact", maximumFractionDigits: 1 });

/** Why the bot could not list a kingdom's alliances or import one, by the job's code. */
const FAILURES: Record<string, string> = {
  invalid_kingdom: t("Enter the kingdom's number: a whole number from 1.", "Введіть номер королівства: ціле число від 1."),
  not_configured: t(
    "Alliance import is not set up on this bot: it has no game data service to read alliances from. Add accounts by their Governor IDs instead.",
    "Імпорт альянсів на цьому боті не налаштовано: він не має сервісу даних гри, звідки читати альянси. Додайте акаунти за ID правителя.",
  ),
  lookup_failed: t("The bot could not load this kingdom's alliances from the game's data service. Try again in a minute.", "Бот не зміг завантажити альянси цього королівства із сервісу даних гри. Спробуйте ще раз за хвилину."),
  none_found: t("No alliances were found in this kingdom. Check the number.", "У цьому королівстві альянсів не знайдено. Перевірте номер."),
  loading: t("The alliance list was still loading. Ask for the list again in a few seconds.", "Список альянсів ще завантажувався. Запросіть його ще раз за кілька секунд."),
  invalid_alliance: t(
    "The bot found no such alliance in this kingdom: choose one from the list, or type its tag exactly (3 characters).",
    "Бот не знайшов такого альянсу в цьому королівстві: оберіть його зі списку або введіть тег точно (3 символи).",
  ),
  invalid_alliance_id: t("The game's data has no usable id for this alliance, so it can't be imported. Add its members by their Governor IDs.", "У даних гри немає придатного ідентифікатора цього альянсу, тож імпортувати його не можна. Додайте його учасників за ID правителя."),
  fetch_failed: t("The bot could not load the alliance's members. Nothing was added. Try again in a minute.", "Бот не зміг завантажити учасників альянсу. Нічого не додано. Спробуйте ще раз за хвилину."),
  wrong_alliance: t("The game's data service answered with another alliance. Nothing was added. Try again in a minute.", "Сервіс даних гри відповів іншим альянсом. Нічого не додано. Спробуйте ще раз за хвилину."),
  no_members: t("The game's data has no member list for this alliance, so there is nobody to add.", "У даних гри немає списку учасників цього альянсу, тож додавати нікого."),
  bot_unavailable: t(
    "The bot didn't take this request: it is probably restarting. Nothing was added. Try again in a few minutes.",
    "Бот не взяв цей запит: імовірно, він перезапускається. Нічого не додано. Спробуйте ще раз за кілька хвилин.",
  ),
};

const IMPORT_TIMEOUT = t(
  "The bot didn't finish in time. The list is written in one step, so either every member was handled or none: the list on the page is loaded again, look at it before importing once more.",
  "Бот не встиг завершити. Список записується одним кроком, тож оброблено або всіх учасників, або жодного: список на сторінці завантажено наново, перегляньте його, перш ніж імпортувати ще раз.",
);
const LIST_TIMEOUT = t("The bot didn't load the alliances in time. Nothing was changed: try again.", "Бот не встиг завантажити альянси. Нічого не змінено: спробуйте ще раз.");

interface Props {
  /** Start of the server's API addresses: "/servers/<id>". */
  api: string;
  open: boolean;
  onOpen: () => void;
  onClose: () => void;
  /** The list changed (or may have): load it again. */
  onChanged: () => void;
  /** An import is with the bot (true) or not any more (false), also while the dialog is closed. */
  onRunning?: (running: boolean) => void;
}

const allianceName = (alliance: { tag: string | null; name: string | null; aid: string }): string =>
  `${alliance.tag ? `[${alliance.tag}] ` : ""}${alliance.name ?? t(`Alliance ${alliance.aid}`, `Альянс ${alliance.aid}`)}`;

export function ImportAlliance({ api, open, onOpen, onClose, onChanged, onRunning }: Props) {
  const toast = useToast();
  const scope = useScope();
  // Both jobs are kept in the tab (jobs.tsx): an import of up to ten minutes outlives the page.
  const link = `${scope.base}/players?import=1`;
  // The server's own kingdom is the likely one: asked for when the dialog first opens.
  const [opened, setOpened] = useState(open);
  useEffect(() => {
    if (open) setOpened(true);
  }, [open]);
  const settings = useApi<ServerSettings>(opened ? `${api}/settings` : null);

  const [kingdom, setKingdom] = useState("");
  const typed = useRef(false);
  useEffect(() => {
    const own = settings.data?.settings.kingdom;
    if (own && !typed.current) setKingdom(String(own));
  }, [settings.data]);

  const [list, setList] = useState<AllianceList | null>(null);
  const [filter, setFilter] = useState("");
  /** The chosen alliance: an id from the list, or a tag typed exactly. */
  const [choice, setChoice] = useState("");
  const openNow = useRef(open);
  openNow.current = open;
  const details = { action: { label: t("Details", "Докладніше"), onClick: onOpen } };

  const lookup = useBotJob<AllianceList>(
    api,
    (job) => {
      if (job?.status === "done" && job.result) {
        setList(job.result);
        setFilter("");
        setChoice("");
        if (!openNow.current) toast.info(t(`The alliances of kingdom ${job.result.kingdom} are loaded.`, `Альянси королівства ${job.result.kingdom} завантажено.`), details);
      } else if (!openNow.current) {
        toast.bad(t("The alliances could not be loaded.", "Альянси не вдалося завантажити."), details);
      }
    },
    { key: "alliance-lookup", link },
  );
  // A list that came while the page was closed is not handed to onEnd: it is taken from the job.
  useEffect(() => {
    if (list === null && lookup.phase === "done" && lookup.result) setList(lookup.result);
    // Only when the job's phase changes, not when the list is cleared to start over.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [lookup.phase]);

  const bringing = useBotJob<AllianceImportResult>(
    api,
    (job: JobView<AllianceImportResult> | undefined) => {
      // Done, failed or unknown: the list is read again either way.
      onChanged();
      if (openNow.current) return;
      if (job?.status === "done" && job.result) {
        const added = job.result.added.length;
        if (added > 0) toast.good(t(`${allianceName(job.result.alliance)}: added ${accounts(added)}.`, `${allianceName(job.result.alliance)}: додано ${accounts(added)}.`), details);
        else toast.info(t(`${allianceName(job.result.alliance)}: nobody new to add.`, `${allianceName(job.result.alliance)}: нових акаунтів немає.`), details);
      } else {
        toast.bad(t("The alliance import did not finish.", "Імпорт альянсу не завершився."), details);
      }
    },
    { key: "alliance-import", link },
  );

  const importing = bringing.phase === "sending" || bringing.phase === "waiting" || bringing.phase === "running";
  useEffect(() => onRunning?.(importing), [importing, onRunning]);
  const looking = lookup.phase === "sending" || lookup.phase === "waiting" || lookup.phase === "running";

  const number = kingdom.trim();
  const kingdomOk = /^\d{1,9}$/.test(number) && Number(number) >= 1;

  const shown = useMemo(() => {
    const term = filter.trim().toLowerCase();
    if (!list) return [];
    if (!term) return list.alliances;
    return list.alliances.filter((alliance) => (alliance.tag ?? "").toLowerCase().includes(term) || (alliance.name ?? "").toLowerCase().includes(term));
  }, [list, filter]);
  const tag = filter.trim();
  // A tag typed whole that the list doesn't show: the bot can still be asked for it, as in Discord.
  const offerTag = list !== null && tag.length === 3 && !list.alliances.some((alliance) => (alliance.tag ?? "").toLowerCase() === tag.toLowerCase());
  const picked: AllianceChoice | undefined = list?.alliances.find((alliance) => alliance.aid === choice);
  const byTag = choice.startsWith("tag:") ? choice.slice(4) : null;

  const ask = () => {
    typed.current = true;
    setList(null);
    lookup.start(() => send("POST", `${api}/alliances/lookup`, { kingdom: Number(number) }));
  };
  const bring = () => {
    if (!list || (!picked && !byTag)) return;
    bringing.start(() => send("POST", `${api}/alliances/import`, { kingdom: list.kingdom, alliance: picked ? picked.aid : byTag }));
  };
  /** Back to the kingdom, forgetting the list. */
  const startOver = () => {
    setList(null);
    lookup.reset();
    bringing.reset();
  };
  const close = () => {
    // A finished result has been read: the next opening starts clean.
    if (bringing.phase === "done" || bringing.phase === "failed") {
      bringing.reset();
      setChoice("");
    }
    onClose();
  };

  const refusalText = (problem: unknown): string => tooManyJobs(problem) ?? (problem instanceof Error ? problem.message : String(problem));

  let body: ReactNode;
  let footer: ReactNode;

  if (importing) {
    // After a reload the choice is gone, the job is not: it is then just "the alliance".
    const name = picked ? allianceName(picked) : byTag ? `[${byTag.toUpperCase()}]` : t("the alliance", "альянс");
    body = bringing.phase === "running" ? <Progress name={name} progress={bringing.job?.progress ?? null} /> : (
      <JobWaiting running={false} waited={bringing.waited} working="">
        {t(
          "You can close this window and keep using the site: the result will show up here.",
          "Це вікно можна закрити й далі користуватися сайтом: результат з'явиться тут.",
        )}
      </JobWaiting>
    );
    footer = <Button onClick={onClose}>{t("Close and keep going", "Закрити і продовжити")}</Button>;
  } else if (bringing.phase === "done" && bringing.result) {
    body = <Result result={bringing.result} />;
    footer = (
      <>
        <Button
          onClick={() => {
            bringing.reset();
            setChoice("");
          }}
        >
          {t("Import another alliance", "Імпортувати ще один альянс")}
        </Button>
        <Button variant="primary" onClick={close} data-autofocus="">
          {t("Done", "Готово")}
        </Button>
      </>
    );
  } else if (bringing.phase === "failed" && bringing.failure) {
    const unknown = bringing.failure.code === "timeout" || bringing.failure.code === "lost";
    body = (
      <JobFailed title={unknown ? t("The bot's answer didn't arrive", "Відповідь бота не надійшла") : t("The alliance was not imported", "Альянс не імпортовано")}>
        {bringing.failure.code === "lost" ? `${bringing.failure.message ?? ""} ${IMPORT_TIMEOUT}` : failureText(bringing.failure, { ...FAILURES, timeout: IMPORT_TIMEOUT })}
      </JobFailed>
    );
    footer = (
      <>
        <Button onClick={close}>{t("Close", "Закрити")}</Button>
        <Button variant="primary" onClick={() => bringing.reset()} data-autofocus="">
          {bringing.failure.code === "loading" || bringing.failure.code === "none_found" ? t("Back to the list", "Назад до списку") : t("Back to the alliances", "Назад до альянсів")}
        </Button>
      </>
    );
  } else if (list) {
    body = (
      <div className="form">
        {list.alliances.length === 0 ? (
          <p className="form-notice warn">{t(`No alliances were found in kingdom ${list.kingdom}. Check the number.`, `У королівстві ${list.kingdom} альянсів не знайдено. Перевірте номер.`)}</p>
        ) : (
          <>
            <TextField
              label={t(`Alliance of kingdom ${list.kingdom}`, `Альянс королівства ${list.kingdom}`)}
              type="search"
              autoComplete="off"
              spellCheck={false}
              placeholder={t("Name or tag", "Назва або тег")}
              value={filter}
              onChange={(event) => setFilter(event.target.value)}
              hint={t(
                `${plural(list.alliances.length, ["alliance", "alliances"], ["альянс", "альянси", "альянсів"])}, strongest first. One that is not listed can be chosen by typing its 3-character tag exactly.`,
                `${plural(list.alliances.length, ["alliance", "alliances"], ["альянс", "альянси", "альянсів"])}, спершу найсильніші. Альянс, якого немає у списку, можна обрати, ввівши точно його тег із 3 символів.`,
              )}
              data-autofocus=""
            />
            <Choices alliances={shown} tag={offerTag ? tag : null} value={choice} onChange={setChoice} />
            <p className="form-notice">
              {t(
                "Every member the bot finds a Governor ID for is put on this server's list, as added by you, and the bot redeems the codes valid now for them. There is no preview: the result lists what became of each member.",
                "Кожного учасника, для якого бот знайде ID правителя, буде додано до списку цього сервера від вашого імені, і бот активує для них чинні зараз коди. Попереднього перегляду немає: результат покаже, що сталося з кожним учасником.",
              )}
            </p>
          </>
        )}
      </div>
    );
    footer = (
      <>
        {bringing.refusal !== undefined && (
          <span className="modal-error" role="alert">
            {refusalText(bringing.refusal)}
          </span>
        )}
        <Button variant={list.alliances.length === 0 ? "primary" : "secondary"} onClick={startOver}>
          {t("Another kingdom", "Інше королівство")}
        </Button>
        {list.alliances.length > 0 && <Button variant="primary" disabled={!picked && !byTag} onClick={bring}>
          {picked
            ? picked.memberCount !== null
              ? t(`Import ${members(picked.memberCount)}`, `Імпортувати: ${members(picked.memberCount)}`)
              : t("Import the alliance", "Імпортувати альянс")
            : byTag
              ? t(`Import [${byTag.toUpperCase()}]`, `Імпортувати [${byTag.toUpperCase()}]`)
              : t("Choose an alliance", "Оберіть альянс")}
        </Button>}
      </>
    );
  } else if (looking && lookup.phase !== "sending") {
    body = (
      <JobWaiting running={lookup.phase === "running"} waited={lookup.waited} working={t(`The bot is loading the alliances of kingdom ${number}…`, `Бот завантажує альянси королівства ${number}…`)}>
        {t("Usually a few seconds, up to about twenty while the game's data is still giving the names.", "Зазвичай кілька секунд, щонайбільше близько двадцяти, поки дані гри ще віддають назви.")}
      </JobWaiting>
    );
    footer = <Button onClick={onClose}>{t("Close and keep going", "Закрити і продовжити")}</Button>;
  } else {
    const unknown = lookup.failure?.code === "timeout" || lookup.failure?.code === "lost";
    body = (
      <form
        className="form"
        onSubmit={(event) => {
          event.preventDefault();
          if (kingdomOk && !looking) ask();
        }}
      >
        <TextField
          label={t("Kingdom", "Королівство")}
          inputMode="numeric"
          autoComplete="off"
          placeholder={t("for example 830", "наприклад 830")}
          value={kingdom}
          onChange={(event) => {
            typed.current = true;
            setKingdom(event.target.value);
          }}
          error={number !== "" && !kingdomOk ? FAILURES.invalid_kingdom : undefined}
          hint={t("The number of the kingdom the alliance plays in. The next step lists its alliances to choose from.", "Номер королівства, де грає альянс. Наступний крок покаже його альянси на вибір.")}
          data-autofocus=""
        />
        {lookup.phase === "failed" && lookup.failure && (
          <JobFailed title={unknown ? t("The bot's answer didn't arrive", "Відповідь бота не надійшла") : t("The alliances were not loaded", "Альянси не завантажено")}>
            {failureText(lookup.failure, { ...FAILURES, timeout: LIST_TIMEOUT, bot_unavailable: t("The bot didn't take this request: it is probably restarting. Try again in a few minutes.", "Бот не взяв цей запит: імовірно, він перезапускається. Спробуйте ще раз за кілька хвилин.") })}
          </JobFailed>
        )}
      </form>
    );
    footer = (
      <>
        {lookup.refusal !== undefined && (
          <span className="modal-error" role="alert">
            {refusalText(lookup.refusal)}
          </span>
        )}
        <Button onClick={close}>{t("Cancel", "Скасувати")}</Button>
        <Button variant="primary" busy={lookup.phase === "sending"} disabled={!kingdomOk} onClick={ask}>
          {t("Show the alliances", "Показати альянси")}
        </Button>
      </>
    );
  }

  return (
    <Modal open={open} wide title={t("Import an alliance to this server's list", "Імпортувати альянс до списку цього сервера")} onClose={() => lookup.phase !== "sending" && bringing.phase !== "sending" && close()} footer={footer}>
      {body}
    </Modal>
  );
}

/** The alliances to choose from: one of them, or the tag typed exactly. */
function Choices({ alliances, tag, value, onChange }: { alliances: AllianceChoice[]; tag: string | null; value: string; onChange: (value: string) => void }) {
  const name = useId();
  if (alliances.length === 0 && !tag) {
    return <p className="form-hint">{t("No alliance of this kingdom matches. Clear the filter, or type a 3-character tag exactly.", "Жоден альянс цього королівства не збігається. Очистьте фільтр або введіть точно тег із 3 символів.")}</p>;
  }
  return (
    <div className="alliances" role="radiogroup" aria-label={t("Alliances", "Альянси")}>
      {alliances.map((alliance) => (
        <label key={alliance.aid} className={value === alliance.aid ? "alliance picked" : "alliance"}>
          <input type="radio" name={name} checked={value === alliance.aid} onChange={() => onChange(alliance.aid)} />
          <span className="alliance-tag">{alliance.tag ?? "···"}</span>
          <span className="alliance-name">{alliance.name ?? t("No name yet", "Назви ще немає")}</span>
          <span className="alliance-facts">
            {alliance.memberCount !== null ? members(alliance.memberCount) : t("members unknown", "учасників невідомо")}
            {alliance.power !== null && `, ${t("power", "сила")} ${compact.format(alliance.power)}`}
          </span>
        </label>
      ))}
      {tag && (
        <label className={value === `tag:${tag}` ? "alliance picked" : "alliance"}>
          <input type="radio" name={name} checked={value === `tag:${tag}`} onChange={() => onChange(`tag:${tag}`)} />
          <span className="alliance-tag">{tag.toUpperCase()}</span>
          <span className="alliance-name">{t("Not in the list: ask the bot for this exact tag", "Немає у списку: запитати бота за цим точним тегом")}</span>
        </label>
      )}
    </div>
  );
}

/** How far a running import is: the step, and a bar where the bot counts. */
function Progress({ name, progress }: { name: string; progress: JobProgress | null }) {
  const counted = progress !== null && progress.total > 0 && progress.step !== "saving";
  const share = counted && progress ? Math.min(1, progress.done / progress.total) : null;
  const step =
    progress === null
      ? t("The bot has started…", "Бот почав…")
      : progress.step === "roster"
        ? t("Reading the alliance's member list…", "Читаю список учасників альянсу…")
        : progress.step === "ids"
          ? t(`Finding Governor IDs: ${num(progress.done)} of ${num(progress.total)} members looked up`, `Шукаю ID правителів: перевірено ${num(progress.done)} з ${num(progress.total)} учасників`)
          : t("Writing the list…", "Записую список…");
  return (
    <div className="job" role="status">
      <Spinner size={22} />
      <div className="job-wide">
        <strong>{t(`The bot is importing ${name}…`, `Бот імпортує ${name}…`)}</strong>
        <p>{step}</p>
        <div
          className={share === null ? "meter running" : "meter"}
          role="progressbar"
          aria-label={t("Import progress", "Перебіг імпорту")}
          aria-valuemin={0}
          aria-valuemax={share === null ? undefined : progress?.total}
          aria-valuenow={share === null ? undefined : progress?.done}
        >
          <i style={share === null ? undefined : { width: `${Math.round(share * 100)}%` }} />
        </div>
        <p>
          {t(
            "A large alliance whose members the bot has not met takes several minutes, at most ten: one lookup per member. You can close this window and keep using the site: the result will show up here.",
            "Великий альянс, учасників якого бот ще не знає, імпортується кілька хвилин, щонайбільше десять: один запит на учасника. Це вікно можна закрити й далі користуватися сайтом: результат з'явиться тут.",
          )}
        </p>
      </div>
    </div>
  );
}

/** What became of each member: every one is in exactly one group. */
function Result({ result }: { result: AllianceImportResult }) {
  const reenabled = new Set(result.reenabled);
  const stayed = result.alreadyHere.filter((id) => !reenabled.has(id));
  const total = result.added.length + result.alreadyHere.length + result.alreadyElsewhere.length + result.overServerLimit.length + result.skipped.length;
  return (
    <div className="outcome">
      <p className="outcome-lead">
        <strong>{allianceName(result.alliance)}</strong>
        {t(`, kingdom ${result.alliance.kingdom}: ${members(total)}.`, `, королівство ${result.alliance.kingdom}: ${members(total)}.`)}
      </p>
      {result.added.length > 0 ? (
        <section className="outcome-group good">
          <h3>{t(`Added: ${num(result.added.length)}`, `Додано: ${num(result.added.length)}`)}</h3>
          <ul className="outcome-list">
            {result.added.map((player) => (
              <li key={player.playerId}>
                <span className="primary">{player.name ?? t("No name", "Без імені")}</span>
                <span className="sub">ID {player.playerId}</span>
              </li>
            ))}
          </ul>
          <p>
            {result.catchingUp
              ? t("The bot is redeeming the codes that are valid now for them.", "Бот уже активує для них коди, чинні зараз.")
              : t("The bot will redeem every new code for them.", "Бот активуватиме для них кожен новий код.")}
          </p>
        </section>
      ) : (
        <section className="outcome-group">
          <h3>{t("Nobody new was added", "Нікого нового не додано")}</h3>
          <p>{t("The groups below say what became of each member.", "Групи нижче показують, що сталося з кожним учасником.")}</p>
        </section>
      )}
      <Group
        ids={result.reenabled}
        title={t("Switched back on", "Знову ввімкнено")}
        note={t("They were on this server's list with codes switched off: the bot redeems codes for them again.", "Вони були у списку цього сервера з вимкненими кодами: бот знову активує для них коди.")}
      />
      <Group
        ids={stayed}
        title={t("Already on this server's list", "Уже у списку цього сервера")}
        note={t("Nothing to do: the bot redeems codes for them already.", "Нічого робити не треба: бот уже активує для них коди.")}
      />
      <Group
        tone="warn"
        ids={result.alreadyElsewhere}
        title={t("Already on another list", "Уже в іншому списку")}
        note={t(
          "An account can be on one list only, and these were added from another Discord server or before lists belonged to servers. Codes are redeemed for them all the same. If one should be on this server's list, whoever added it can remove it there and add it here, or a bot owner can move it.",
          "Акаунт може бути лише в одному списку, а ці додано з іншого Discord-сервера або до того, як списки стали належати серверам. Коди для них активуються так само. Якщо акаунт має бути у списку цього сервера, той, хто його додав, може вилучити його там і додати тут, або власник бота може його перенести.",
        )}
      />
      <Group
        tone="warn"
        ids={result.overServerLimit}
        title={t("No room on this server's list", "У списку цього сервера немає місця")}
        note={
          result.serverLimit !== null
            ? t(
                `The limit of the list is ${accounts(result.serverLimit)}. Remove accounts nobody plays any more to make room, then import the alliance again: those already added stay.`,
                `Ліміт списку: ${accounts(result.serverLimit)}. Щоб звільнити місце, вилучіть акаунти, якими вже не грають, і імпортуйте альянс ще раз: уже додані залишаться.`,
              )
            : undefined
        }
        action={<CleanupLink />}
      />
      <Group
        tone="bad"
        ids={result.skipped}
        title={t("No Governor ID found", "ID правителя не знайдено")}
        note={t(
          "These are in-game names: the bot found no Governor ID for these members, so they are not on the list. Add them by their Governor IDs with “Add accounts”.",
          "Це імена у грі: для цих учасників бот не знайшов ID правителя, тож їх немає у списку. Додайте їх за ID правителя через «Додати акаунти».",
        )}
      />
    </div>
  );
}
