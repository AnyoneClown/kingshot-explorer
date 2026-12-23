// Putting a whole alliance on a server's list, for its managers: what /giftadmin import does.
// Two jobs for the bot: the kingdom's alliances to choose from, then the import itself, which
// says how far it is while it runs (docs/web-api.md, "Alliance import").
import { type ReactNode, useEffect, useId, useRef, useState } from "react";

import type { AllianceChoice, AllianceImportResult, AllianceList, JobProgress, JobView, ServerSettings } from "../types";
import { send, useApi } from "../api";
import { PlayerName, Tag } from "../components/bits";
import { AS_TYPED, Button, Modal, Spinner, TextField, useToast } from "../components/ui";
import { allianceName, compact, num, plural } from "../format";
import { t } from "../i18n";
import { JobFailed, JobWaiting, MAY_CLOSE, failureText, tooManyJobs, useBotJob } from "../jobs";
import { useScope } from "../me";
import { Added, Answer, Elsewhere, NoRoom, codesNote } from "./AddAccounts";

const accounts = (count: number): string => plural(count, ["account", "accounts"], ["акаунт", "акаунти", "акаунтів"]);
const members = (count: number): string => plural(count, ["member", "members"], ["учасник", "учасники", "учасників"]);
/** After "of": "12 з 98 учасників", "12 з 21 учасника". */
const ofMembers = (count: number): string => plural(count, ["member", "members"], ["учасника", "учасників", "учасників"]);

/** Why the bot could not list a kingdom's alliances or import one, by the job's code. */
const FAILURES: Record<string, string> = {
  invalid_kingdom: t("Enter the kingdom's number, for example 830.", "Введіть номер королівства, наприклад 830."),
  not_configured: t("Alliance import isn't available here. Add accounts by Governor ID.", "Імпорт альянсів тут недоступний. Додайте акаунти за ID правителя."),
  lookup_failed: t("Couldn't get the alliances from the game. Try again in a minute.", "Не вдалося отримати альянси з гри. Спробуйте за хвилину."),
  none_found: t("There are no alliances in this kingdom. Check the number.", "У цьому королівстві немає альянсів. Перевірте номер."),
  loading: t("The alliances are still loading. Try again in a few seconds.", "Альянси ще завантажуються. Спробуйте за кілька секунд."),
  invalid_alliance: t("There is no such alliance in this kingdom, or several have this tag. Choose one from the list, or enter its alliance ID.", "У цьому королівстві немає такого альянсу або такий тег мають кілька. Оберіть його зі списку чи введіть ID альянсу."),
  invalid_alliance_id: t("This alliance can't be imported. Add its players by Governor ID.", "Цей альянс імпортувати не можна. Додайте гравців за ID правителя."),
  fetch_failed: t("Couldn't get the alliance's members from the game. Nobody was added; try again in a minute.", "Не вдалося отримати учасників альянсу з гри. Нікого не додано, спробуйте за хвилину."),
  wrong_alliance: t("Jeabslist answered with another alliance. Nobody was added; try again in a minute.", "Jeabslist відповів про інший альянс. Нікого не додано, спробуйте за хвилину."),
  no_members: t("Jeabslist has no member list of this alliance yet. Nobody was added; try again in a few minutes.", "Jeabslist ще не має списку учасників цього альянсу. Нікого не додано, спробуйте за кілька хвилин."),
};
/** Members are put on the list as their IDs come in: after a timeout some may be there already. */
const IMPORT_TIMEOUT = t("Check the list before importing again.", "Перевірте список, перш ніж імпортувати ще раз.");
const LIST_TIMEOUT = t("Nothing was changed; try again.", "Нічого не змінено, спробуйте ще раз.");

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
  /** The number is the visitor's own, or was asked about already: the server's kingdom is not put in or asked about by itself again. */
  const typed = useRef(false);
  useEffect(() => {
    const own = settings.data?.settings.kingdom;
    if (own && !typed.current) setKingdom(String(own));
  }, [settings.data]);

  const [list, setList] = useState<AllianceList | null>(null);
  const [filter, setFilter] = useState("");
  /** The chosen alliance: an id from the list, or a tag or an id typed exactly. */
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

  const term = filter.trim().toLowerCase();
  const shown = !list ? [] : list.alliances.filter((alliance) => alliance.aid === term || (alliance.tag ?? "").toLowerCase().includes(term) || (alliance.name ?? "").toLowerCase().includes(term));
  const typedText = filter.trim();
  // A tag typed whole, or an alliance ID, that the list doesn't show: the bot can still be asked for
  // it, as in Discord. The list leaves out the alliances without a name, which only an ID finds.
  // With the tag in another case on the list (KOR for "kor") nothing is offered: that is another
  // alliance, and the bot, which knows the same list, takes the exact tag only.
  const offer = list !== null && (/^\d{4,}$/.test(typedText) ? shown.length === 0 : typedText.length === 3 && !list.alliances.some((alliance) => (alliance.tag ?? "").toLowerCase() === term));
  // Only what is on the screen counts as chosen: a filter typed later may have taken it away.
  const picked: AllianceChoice | undefined = shown.find((alliance) => alliance.aid === choice);
  const asTyped = offer && choice === `typed:${typedText}` ? typedText : null;
  const chosenTag = picked ? picked.tag : asTyped?.length === 3 ? asTyped : null;

  const ask = () => {
    typed.current = true;
    setList(null);
    lookup.start(() => send("POST", `${api}/alliances/lookup`, { kingdom: Number(number) }));
  };
  // The server's own kingdom is asked about at once: the dialog opens with its alliances.
  const own = settings.data?.settings.kingdom;
  const untouched = open && list === null && lookup.phase === "idle" && lookup.refusal === undefined && bringing.phase === "idle";
  useEffect(() => {
    if (!untouched || !own || number !== String(own) || typed.current) return;
    ask();
    // `ask` is of this render, and marks the number as asked about: this runs once.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [untouched, own, number]);

  // Whether the server has a kingdom decides what comes first: its alliances, or the number to type.
  const deciding = untouched && !typed.current && (settings.data ? Boolean(own) : !settings.error);

  const bring = () => {
    if (!list || (!picked && !asTyped)) return;
    bringing.start(() => send("POST", `${api}/alliances/import`, { kingdom: list.kingdom, alliance: picked ? picked.aid : asTyped }));
  };
  /** To the kingdom's number, forgetting the list. */
  const startOver = () => {
    typed.current = true;
    setKingdom("");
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

  // The search box takes the focus where typing costs nothing. A phone's keyboard would cover the
  // list, so there the focus goes to the box's own row, at the top of what scrolls.
  const touch = matchMedia("(pointer: coarse)").matches;

  let title = t("Import an alliance", "Імпорт альянсу");
  let body: ReactNode;
  let footer: ReactNode;

  if (importing) {
    // After a reload the choice is gone, the job is not: it is then just "the alliance".
    const name = picked ? allianceName(picked) : chosenTag ? `[${chosenTag}]` : t("the alliance", "альянс");
    const working = t(`The bot is importing ${name}…`, `Бот імпортує ${name}…`);
    body =
      bringing.phase === "running" ? (
        <Progress title={working} progress={bringing.job?.progress ?? null} />
      ) : (
        <JobWaiting running={false} waited={bringing.waited} working={working}>
          {TAKES_MINUTES}
        </JobWaiting>
      );
    footer = <Button onClick={onClose}>{t("Close", "Закрити")}</Button>;
  } else if (bringing.phase === "done" && bringing.result) {
    body = <Result result={bringing.result} />;
    footer = (
      <>
        {/* The key makes it a new button: the focus was on Close in its place, and goes on to Done. */}
        <Button
          key="another"
          onClick={() => {
            bringing.reset();
            setChoice("");
          }}
        >
          {t("Another alliance", "Ще один альянс")}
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
        {failureText(bringing.failure, { ...FAILURES, timeout: IMPORT_TIMEOUT })}
      </JobFailed>
    );
    footer = (
      <>
        <Button key="close" onClick={close}>
          {t("Close", "Закрити")}
        </Button>
        <Button variant="primary" onClick={() => bringing.reset()} data-autofocus="">
          {t("Back to the alliances", "Назад до альянсів")}
        </Button>
      </>
    );
  } else if (list && list.alliances.length > 0) {
    title = t(`Import an alliance of kingdom ${list.kingdom}`, `Імпорт альянсу королівства ${list.kingdom}`);
    body = (
      <>
        <div className="alliances-search" tabIndex={-1} data-autofocus={touch ? "" : undefined}>
          <input
            className="field"
            type="search"
            {...AS_TYPED}
            aria-label={t("Find an alliance", "Пошук альянсу")}
            placeholder={t("Name, tag or alliance ID", "Назва, тег або ID альянсу")}
            value={filter}
            onChange={(event) => setFilter(event.target.value)}
            data-autofocus={touch ? undefined : ""}
          />
        </div>
        <Choices alliances={shown} typed={offer ? typedText : null} value={choice} onChange={setChoice} />
      </>
    );
    footer = (
      <>
        {bringing.refusal !== undefined ? (
          <span className="modal-error" role="alert">
            {refusalText(bringing.refusal)}
          </span>
        ) : (
          <span className="modal-note">
            {t(
              "Everyone whose Governor ID the bot finds is added at once and gets the codes valid now.",
              "Усіх, чий ID правителя бот знайде, буде додано одразу, і вони отримають чинні коди.",
            )}
          </span>
        )}
        <Button onClick={startOver}>{t("Another kingdom", "Інше королівство")}</Button>
        <Button variant="primary" disabled={!picked && !asTyped} onClick={bring}>
          {chosenTag
            ? t(`Import [${chosenTag}]`, `Імпорт [${chosenTag}]`)
            : picked || asTyped
              ? t("Import the alliance", "Імпортувати альянс")
              : t("Choose an alliance", "Оберіть альянс")}
        </Button>
      </>
    );
  } else if (looking || deciding) {
    body = (
      <JobWaiting
        running={lookup.phase === "running"}
        waited={lookup.waited}
        working={number ? t(`The bot is loading the alliances of kingdom ${number}…`, `Бот завантажує альянси королівства ${number}…`) : t("The bot is loading the alliances…", "Бот завантажує альянси…")}
      >
        {t("Usually a few seconds.", "Зазвичай кілька секунд.")}
      </JobWaiting>
    );
    footer = (
      <>
        <Button disabled={lookup.phase === "sending"} onClick={startOver}>
          {t("Another kingdom", "Інше королівство")}
        </Button>
        {/* Gives the focus on to the list when it comes: this button goes then. */}
        <Button disabled={lookup.phase === "sending"} onClick={onClose} data-autofocus="">
          {t("Close", "Закрити")}
        </Button>
      </>
    );
  } else {
    const unknown = lookup.failure?.code === "timeout" || lookup.failure?.code === "lost";
    body = (
      <form
        className="form"
        onSubmit={(event) => {
          event.preventDefault();
          if (kingdomOk) ask();
        }}
      >
        <TextField
          label={t("Kingdom", "Королівство")}
          inputMode="numeric"
          autoComplete="off"
          placeholder="830"
          value={kingdom}
          onChange={(event) => {
            typed.current = true;
            setKingdom(event.target.value);
            // What was said about the number before is not about this one.
            setList(null);
            if (lookup.phase !== "idle" || lookup.refusal !== undefined) lookup.reset();
          }}
          error={(number !== "" && !kingdomOk) || lookup.failure?.code === "invalid_kingdom" ? FAILURES.invalid_kingdom : list ? FAILURES.none_found : undefined}
          data-autofocus=""
        />
        {lookup.phase === "failed" && lookup.failure && lookup.failure.code !== "invalid_kingdom" && (
          <JobFailed title={unknown ? t("The bot's answer didn't arrive", "Відповідь бота не надійшла") : t("The alliances were not loaded", "Альянси не завантажено")}>
            {failureText(lookup.failure, { ...FAILURES, timeout: LIST_TIMEOUT })}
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
        <Button variant="primary" disabled={!kingdomOk} onClick={ask}>
          {t("Show the alliances", "Показати альянси")}
        </Button>
      </>
    );
  }

  return (
    <Modal open={open} wide title={title} onClose={() => lookup.phase !== "sending" && bringing.phase !== "sending" && close()} footer={footer}>
      {body}
    </Modal>
  );
}

const TAKES_MINUTES = `${t("Usually a few seconds. An alliance nobody has looked up before takes about five minutes.", "Зазвичай кілька секунд. Альянс, якого ще ніхто не шукав, займає близько п'яти хвилин.")} ${MAY_CLOSE}`;

/** The alliances to choose from: one of them, or the tag (as typed: KOR and kor are two alliances) or the ID. */
function Choices({ alliances, typed, value, onChange }: { alliances: AllianceChoice[]; typed: string | null; value: string; onChange: (value: string) => void }) {
  const name = useId();
  if (alliances.length === 0 && !typed) {
    return <p className="alliances-none">{t("No such alliance in this list. Type its whole tag, 3 characters, or its alliance ID, and the bot will look for it.", "У цьому списку такого немає. Введіть увесь тег, 3 символи, або ID альянсу, і бот його пошукає.")}</p>;
  }
  return (
    <div className="alliances" role="radiogroup" aria-label={t("Alliances", "Альянси")}>
      {alliances.map((alliance) => (
        <label key={alliance.aid} className={value === alliance.aid ? "alliance-row picked" : "alliance-row"}>
          <input type="radio" name={name} checked={value === alliance.aid} onChange={() => onChange(alliance.aid)} />
          <span className="alliance-tag">{alliance.tag}</span>
          <span className="alliance-name">
            <PlayerName name={alliance.name} none={alliance.tag ? t("No name yet", "Назви ще немає") : t(`Alliance ${alliance.aid}`, `Альянс ${alliance.aid}`)} />
          </span>
          <span className="alliance-facts">
            {[alliance.memberCount !== null && members(alliance.memberCount), alliance.power !== null && t(`power ${compact(alliance.power)}`, `сила ${compact(alliance.power)}`)].filter(Boolean).join(", ")}
          </span>
        </label>
      ))}
      {typed && (
        <label className={value === `typed:${typed}` ? "alliance-row picked" : "alliance-row"}>
          <input type="radio" name={name} checked={value === `typed:${typed}`} onChange={() => onChange(`typed:${typed}`)} />
          <span className="alliance-tag">{typed.length === 3 ? typed : null}</span>
          <span className="alliance-name">
            {typed.length === 3
              ? t("Not in the list, the bot will look for it", "Немає у списку, бот його пошукає")
              : t(`Alliance ${typed}: not in the list, the bot will look for it`, `Альянс ${typed}: немає у списку, бот його пошукає`)}
          </span>
        </label>
      )}
    </div>
  );
}

/** How far a running import is: the step, and a bar where the bot counts. */
function Progress({ title, progress }: { title: string; progress: JobProgress | null }) {
  const counted = progress !== null && progress.total > 0 && progress.step !== "saving";
  const share = counted && progress ? Math.min(1, progress.done / progress.total) : null;
  const step =
    progress === null || progress.step === "roster"
      ? t("Reading the member list", "Читаю список учасників")
      : progress.step === "ids"
        ? t(`Looking for Governor IDs: ${num(progress.done)} of ${ofMembers(progress.total)}`, `Шукаю ID правителів: ${num(progress.done)} з ${ofMembers(progress.total)}`)
        : t("Writing them on the list", "Записую у список");
  return (
    <div className="job" role="status">
      <Spinner size={22} />
      <div className="job-wide">
        <strong>{title}</strong>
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
        <p>{TAKES_MINUTES}</p>
      </div>
    </div>
  );
}

/** What became of each member, every one in exactly one answer: what needs doing first, then the rest. */
function Result({ result }: { result: AllianceImportResult }) {
  const reenabled = new Set(result.reenabled);
  const added = result.added.length;
  // The tab keeps results for days: one from before 2026-12-23 has no such number.
  const unlinked = result.unlinked ?? 0;
  const total = added + result.alreadyHere.length + result.alreadyElsewhere.length + result.overServerLimit.length + unlinked;
  return (
    <>
      <p className="outcome-lead">
        <strong>
          <bdi>{allianceName(result.alliance)}</bdi>
        </strong>
        {added > 0 ? t(`: ${num(added)} of ${ofMembers(total)} added`, `: додано ${num(added)} з ${ofMembers(total)}`) : t(": nobody new to add", ": нових учасників немає")}
      </p>
      <ul className="outcome">
        {/* A count: what has no ID yet has no name either. */}
        {unlinked > 0 && (
          <li>
            <div className="outcome-who">{members(unlinked)}</div>
            <Tag tone="bad">{t("No Governor ID yet", "Ще без ID правителя")}</Tag>
            <p>{t("Import the alliance again in a few minutes to add them.", "Щоб додати їх, імпортуйте альянс ще раз за кілька хвилин.")}</p>
          </li>
        )}
        <NoRoom ids={result.overServerLimit} limit={result.serverLimit} />
        <Elsewhere ids={result.alreadyElsewhere} />
        <Added people={result.added}>{codesNote(result.catchingUp)}</Added>
        <Answer ids={result.reenabled} tone="good" label={t("Codes back on", "Коди знову увімк.")} />
        <Answer ids={result.alreadyHere.filter((id) => !reenabled.has(id))} tone="quiet" label={t("Already on the list", "Вже у списку")} />
      </ul>
    </>
  );
}
