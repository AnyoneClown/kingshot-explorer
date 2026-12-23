// Every piece of components/ui.tsx on one page, with made-up data, and beside them the shared
// look the pages are built from: the tones of a state, the notes in a box, the game status
// and the event tiles. Side by side, a clash between them (two ambers for one meaning, two
// edges for one note) shows here before it spreads. Development only: App.tsx adds the /kit
// route under `npm run dev` and the production build leaves this file out. Nothing here talks
// to the API.
import { useState } from "react";
import { useSearchParams } from "react-router";

import type { GameData } from "../types";
import { CopyId, Empty, Failure, Mention, Pager, Tag } from "../components/bits";
import { type Column, type Entry, Table } from "../components/Table";
import {
  BulkBar,
  Button,
  Checkbox,
  ConfirmDialog,
  Modal,
  RoleBadge,
  SelectField,
  type ServerChoice,
  ServerSwitcher,
  Switch,
  TextArea,
  TextField,
  useToast,
} from "../components/ui";
import { EventArt } from "../eventArt";
import { plural } from "../format";
import { GameStatus, GameUnavailable } from "../game";
import { t } from "../i18n";

const SERVERS: ServerChoice[] = [
  { id: "1", name: "FKA Alliance", icon: null, note: t("Kingdom 830", "Королівство 830"), role: "owner" },
  { id: "2", name: "Northern Watch [NW]", icon: null, note: t("Kingdom 831", "Королівство 831"), role: "manager" },
  { id: "3", name: "Тихий сервер з дуже довгою назвою, що не вміщується", icon: null, note: t("Kingdom 902", "Королівство 902"), role: "member" },
];

/** For the top bar while /kit is open. */
export function KitSwitcher() {
  const [current, setCurrent] = useState<string | null>("1");
  return <ServerSwitcher servers={SERVERS} currentId={current} onPick={setCurrent} allLabel={t("All servers", "Усі сервери")} />;
}

interface Row {
  id: string;
  name: string;
  kingdom: string;
  on: boolean;
}

const ROWS: Row[] = [
  { id: "2001", name: "Сніжана", kingdom: "830", on: true },
  { id: "2002", name: "Frostbite", kingdom: "830", on: true },
  { id: "2003", name: "Морозко", kingdom: "831", on: false },
  { id: "2004", name: "Borealis", kingdom: "902", on: true },
];

const codesTag = (row: Row) => (row.on ? <Tag tone="good">{t("Codes on", "Коди увімк.")}</Tag> : <Tag tone="quiet">{t("Codes off", "Коди вимк.")}</Tag>);

// The name first (it is the row's link); the kingdom gives way where there is no room.
const COLUMNS: Column<Row>[] = [
  {
    key: "name",
    header: t("Player", "Гравець"),
    render: (row) => (
      <>
        <span className="primary">{row.name}</span>
        <span className="sub">ID {row.id}</span>
      </>
    ),
  },
  { key: "on", header: t("Codes", "Коди"), render: codesTag },
  { key: "kingdom", header: t("Kingdom", "Королівство"), gives: 1, sort: (row) => row.kingdom, render: (row) => row.kingdom },
];

const entry = (row: Row): Entry => ({ title: row.name, sub: `ID ${row.id}`, end: codesTag(row) });

const HOUR = 3600 * 1000;
const ago = (ms: number) => new Date(Date.now() - ms).toISOString();
const GAME_OLD: GameData<unknown> = { kingdom: 830, timeZone: "Europe/Kyiv", data: {}, fetchedAt: ago(5 * HOUR), refreshing: false, error: "busy" };
const GAME_FRESH: GameData<unknown> = { ...GAME_OLD, fetchedAt: ago(0.2 * HOUR), error: null };
const GAME_NONE: GameData<unknown> = { ...GAME_OLD, data: null, fetchedAt: null, error: "queue_down" };

const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

export default function KitPage() {
  const toast = useToast();
  const [name, setName] = useState("");
  const [kingdom, setKingdom] = useState("830");
  const [codes, setCodes] = useState(true);
  const [news, setNews] = useState(false);
  const [agree, setAgree] = useState(false);
  const [adding, setAdding] = useState(false);
  const [saving, setSaving] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [asking, setAsking] = useState(false);
  const [picked, setPicked] = useState<Set<string>>(new Set(["2002"]));
  const [params] = useSearchParams();
  const [offset, setOffset] = useState(0);

  return (
    <main className="page">
      <div className="page-head">
        <div>
          <h1>{t("The site's pieces", "Елементи сайту")}</h1>
          <p>{t("Shown only in development. Nothing here saves anything.", "Видно лише під час розробки. Тут нічого не зберігається.")}</p>
        </div>
      </div>

      <section className="section">
        <div className="section-head">
          <h2>{t("Buttons", "Кнопки")}</h2>
        </div>
        <div className="toolbar">
          <Button variant="primary">{t("Add player", "Додати гравця")}</Button>
          <Button>{t("Edit", "Змінити")}</Button>
          <Button variant="destructive">{t("Remove", "Вилучити")}</Button>
          <Button small>{t("Small", "Мала")}</Button>
        </div>
        <div className="toolbar">
          <Button variant="primary" busy>
            {t("Adding…", "Додаю…")}
          </Button>
          <Button busy>{t("Saving…", "Зберігаю…")}</Button>
          <Button variant="destructive" busy>
            {t("Removing…", "Вилучаю…")}
          </Button>
        </div>
        <div className="toolbar">
          <Button variant="primary" disabled>
            {t("Add player", "Додати гравця")}
          </Button>
          <Button disabled>{t("Edit", "Змінити")}</Button>
          <Button variant="destructive" disabled>
            {t("Remove", "Вилучити")}
          </Button>
        </div>
      </section>

      <div className="columns">
        <section className="section panel">
          <div className="section-head">
            <h2>{t("Form controls", "Поля форми")}</h2>
          </div>
          <div className="form">
            <TextField
              label={t("Governor ID", "ID правителя")}
              hint={t("The number under the name in the game's profile.", "Число під іменем у профілі гри.")}
              inputMode="numeric"
              value={name}
              onChange={(event) => setName(event.target.value)}
            />
            <TextField label={t("Governor ID", "ID правителя")} error={t("The game has no player with this ID.", "У грі немає гравця з таким ID.")} defaultValue="12ab" />
            <SelectField label={t("Kingdom", "Королівство")} value={kingdom} onChange={(event) => setKingdom(event.target.value)}>
              <option value="830">830</option>
              <option value="831">831</option>
              <option value="902">902</option>
            </SelectField>
            <TextArea label={t("Note", "Нотатка")} placeholder={t("Seen only by managers", "Бачать лише менеджери")} />
            <TextField label={t("Added by", "Хто додав")} value="Denys" disabled readOnly />
            <Switch
              label={t("Redeem codes for this player", "Активувати коди для цього гравця")}
              hint={t("Applies at once.", "Діє одразу.")}
              checked={codes}
              onChange={setCodes}
            />
            <Switch label={t("Post bot news", "Публікувати новини бота")} checked={news} onChange={setNews} />
            <Switch label={t("A switch that is saving", "Перемикач, що зберігається")} checked busy onChange={() => undefined} />
            <Checkbox label={t("The account is mine or its owner agreed", "Акаунт мій або його власник погодився")} checked={agree} onChange={setAgree} />
            <Checkbox label={t("Unavailable choice", "Недоступний вибір")} checked={false} disabled onChange={() => undefined} />
          </div>
        </section>

        <section className="section">
          <div className="section-head">
            <h2>{t("Dialogs and toasts", "Діалоги та сповіщення")}</h2>
          </div>
          <div className="toolbar">
            <Button onClick={() => setAdding(true)}>{t("Open a dialog", "Відкрити діалог")}</Button>
            <Button onClick={() => setAsking(true)}>{t("Ask to confirm", "Запитати підтвердження")}</Button>
            <Button onClick={() => setRemoving(true)}>{t("Ask before removing", "Запитати перед вилученням")}</Button>
          </div>
          <div className="toolbar">
            <Button onClick={() => toast.good(t("Player added", "Гравця додано"), { action: { label: t("Undo", "Скасувати"), onClick: () => toast.info(t("Undone", "Скасовано")) } })}>
              {t("Toast: it worked", "Сповіщення: вдалося")}
            </Button>
            <Button onClick={() => toast.bad(t("Couldn't save. Try again in a minute.", "Не вдалося зберегти. Спробуйте ще раз за хвилину."))}>
              {t("Toast: it failed", "Сповіщення: не вдалося")}
            </Button>
            <Button onClick={() => toast.info(t("The bot checks the photo within five minutes.", "Бот перевірить фото протягом п'яти хвилин."))}>
              {t("Toast: a note", "Сповіщення: примітка")}
            </Button>
          </div>

          <section className="section">
            <div className="section-head">
              <h2>{t("Roles", "Ролі")}</h2>
            </div>
            <div className="toolbar">
              <RoleBadge role="owner" />
              <RoleBadge role="manager" />
              <RoleBadge role="member" />
            </div>
          </section>

          <section className="section">
            <div className="section-head">
              <h2>{t("Server switcher", "Перемикач серверів")}</h2>
            </div>
            <div className="toolbar">
              <KitSwitcher />
              <ServerSwitcher servers={SERVERS.slice(0, 1)} currentId="1" onPick={() => undefined} />
              <ServerSwitcher servers={[]} currentId={null} onPick={() => undefined} />
            </div>
          </section>
        </section>
      </div>

      <section className="section">
        <div className="section-head">
          <h2>{t("Rows that can be ticked", "Рядки, які можна вибрати")}</h2>
        </div>
        <Table
          label={t("Players", "Гравці")}
          columns={COLUMNS}
          rows={ROWS}
          rowKey={(row) => row.id}
          entry={entry}
          rowHref={(row) => `/kit?player=${row.id}`}
          selectedKey={params.get("player") ?? undefined}
          picked={picked}
          onPick={setPicked}
          pickLabel={(row) => row.name}
        />
        <BulkBar
          count={picked.size}
          label={plural(picked.size, ["player selected", "players selected"], ["гравця вибрано", "гравців вибрано", "гравців вибрано"])}
          onClear={() => setPicked(new Set())}
        >
          <Button small onClick={() => toast.bad(t("Couldn't save. Try again in a minute.", "Не вдалося зберегти. Спробуйте ще раз за хвилину."))}>
            {t("Switch codes off", "Вимкнути коди")}
          </Button>
          <Button small variant="destructive" onClick={() => setRemoving(true)}>
            {t("Remove", "Вилучити")}
          </Button>
        </BulkBar>
        <Pager total={120} offset={offset} limit={50} onChange={setOffset} />
      </section>

      <section className="section">
        <div className="section-head">
          <h2>{t("Tones of a state", "Тони стану")}</h2>
        </div>
        <p className="count">
          {t(
            "Amber is the lantern: the one thing to do and the place you are. A state that needs care is the warning's triangle; a switch that is on is ice, as a ticked box.",
            "Бурштин — це ліхтар: одна головна дія і місце, де ви є. Стан, що потребує уваги, — трикутник попередження; увімкнений перемикач — крижаний, як позначений прапорець.",
          )}
        </p>
        <div className="toolbar">
          <Button variant="primary">{t("Add accounts", "Додати акаунти")}</Button>
          <Tag tone="good">{t("Codes on", "Коди увімк.")}</Tag>
          <Tag tone="warn">{t("Redeeming", "Активується")}</Tag>
          <Tag tone="bad">{t("Failed", "Невдало")}</Tag>
          <Tag tone="quiet">{t("Codes off", "Коди вимк.")}</Tag>
          <RoleBadge role="owner" />
          <Mention name="R4" />
          <Switch label={t("On", "Увімк.")} checked onChange={() => undefined} />
          <Checkbox label={t("Ticked", "Позначено")} checked onChange={() => undefined} />
        </div>
        <p className="limits full">{t("612 of 500 accounts: the list is full, new ones are not added.", "612 з 500 акаунтів: список заповнено, нові не додаються.")}</p>
        <p>
          {t("Governor ID", "ID правителя")} <CopyId value="123456789" />
        </p>
      </section>

      <div className="columns">
        <section className="section">
          <div className="section-head">
            <h2>{t("Notes in a box", "Примітки в рамці")}</h2>
          </div>
          <div className="form">
            <div className="notice" role="status">
              <span>
                <strong>{t("Codes are paused. ", "Коди призупинено. ")}</strong>
                {t("The bot redeems no codes until a manager sets the gift-code channel.", "Бот не активує коди, доки менеджер не вкаже канал подарункових кодів.")}
              </span>
            </div>
            <p className="form-notice">{t("You can add 3 more accounts on this server.", "На цьому сервері можна додати ще 3 акаунти.")}</p>
            <p className="form-notice warn">{t("The bot redeems codes for accounts without a server last.", "Для акаунтів без сервера бот активує коди останніми.")}</p>
            <div className="outcome-group">
              <h3>{t("Already in the list (2)", "Уже в списку (2)")}</h3>
            </div>
            <div className="outcome-group good">
              <h3>{t("Added (4)", "Додано (4)")}</h3>
            </div>
            <div className="outcome-group warn">
              <h3>{t("Town Center below 10 (1)", "Ратуша нижче 10 (1)")}</h3>
            </div>
            <div className="outcome-group bad">
              <h3>{t("No such player in the game (1)", "Такого гравця в грі немає (1)")}</h3>
            </div>
          </div>
        </section>

        <section className="section">
          <div className="section-head">
            <h2>{t("An answer, account by account", "Відповідь по акаунтах")}</h2>
          </div>
          <ul className="outcome">
            <li>
              <div className="outcome-who">123456789</div>
              <Tag tone="bad">{t("Not found in the game", "Немає у грі")}</Tag>
              <p>{t("Check the number in the game's profile.", "Перевірте число у профілі гри.")}</p>
            </li>
            <li>
              <div className="outcome-who">Frost Queen, Lord 795</div>
              <Tag tone="good">{t("Added", "Додано")}</Tag>
            </li>
          </ul>
          <blockquote className="reminder-text">{t("Bear Trap opens in 10 minutes!", "Пастка на ведмедя відкриється за 10 хвилин!")}</blockquote>
        </section>

        <section className="section">
          <div className="section-head">
            <h2>{t("Game data", "Дані гри")}</h2>
          </div>
          <GameStatus data={GAME_FRESH} waitedTooLong={false} retry={() => undefined} />
          <GameStatus data={GAME_OLD} waitedTooLong={false} retry={() => toast.info(t("Asked again", "Запитано ще раз"))} />
          <GameStatus data={{ ...GAME_OLD, refreshing: true }} waitedTooLong={false} retry={() => undefined} />
          <div className="toolbar">
            {(["WAR", "ALLIANCE", "GROWTH", "SPECIAL"] as const).map((category) => (
              <EventArt key={category} art="castle-battle" title={category} category={category} />
            ))}
            <EventArt art="no-such-art" title="Kingdom of Power" small />
          </div>
          <GameUnavailable data={GAME_NONE} retry={() => undefined} />
          <p className="empty-line">{t("No events this week.", "Цього тижня подій немає.")}</p>
        </section>
      </div>

      <div className="columns">
        <section className="section panel">
          <Empty
            title={t("No players on this server yet", "На цьому сервері ще немає гравців")}
            actions={<Button variant="primary">{t("Add player", "Додати гравця")}</Button>}
          >
            {t("Add a game account and the bot will redeem new codes for it.", "Додайте ігровий акаунт, і бот активуватиме для нього нові коди.")}
          </Empty>
        </section>
        <section className="section panel">
          <Failure message={t("The database didn't answer. Try again in a minute.", "База даних не відповіла. Спробуйте ще раз за хвилину.")} retry={() => undefined} />
        </section>
      </div>

      <Modal
        open={adding}
        title={t("Add a player", "Додати гравця")}
        onClose={() => !saving && setAdding(false)}
        footer={
          <>
            <Button disabled={saving} onClick={() => setAdding(false)}>
              {t("Cancel", "Скасувати")}
            </Button>
            <Button
              variant="primary"
              busy={saving}
              onClick={() => {
                setSaving(true);
                void wait(1200).then(() => {
                  setSaving(false);
                  setAdding(false);
                  toast.good(t("Player added", "Гравця додано"));
                });
              }}
            >
              {t("Add player", "Додати гравця")}
            </Button>
          </>
        }
      >
        <div className="form">
          <TextField label={t("Governor ID", "ID правителя")} hint={t("The number under the name in the game's profile.", "Число під іменем у профілі гри.")} inputMode="numeric" data-autofocus="" />
          <Checkbox label={t("Redeem new codes for this player", "Активувати нові коди для цього гравця")} checked={codes} onChange={setCodes} />
        </div>
      </Modal>

      <ConfirmDialog
        open={asking}
        title={t("Switch codes off for 3 players?", "Вимкнути коди для 3 гравців?")}
        confirmLabel={t("Switch codes off", "Вимкнути коди")}
        onConfirm={() => wait(900).then(() => toast.good(t("Codes switched off", "Коди вимкнено")))}
        onClose={() => setAsking(false)}
      >
        {t("The bot will stop redeeming new codes for them. You can switch it back.", "Бот перестане активувати для них нові коди. Це можна ввімкнути знову.")}
      </ConfirmDialog>

      <ConfirmDialog
        open={removing}
        destructive
        title={t("Remove Frostbite from the list?", "Вилучити Frostbite зі списку?")}
        confirmLabel={t("Remove", "Вилучити")}
        onConfirm={() =>
          wait(900).then(() => {
            throw new Error(t("Couldn't save. Try again in a minute.", "Не вдалося зберегти. Спробуйте ще раз за хвилину."));
          })
        }
        onClose={() => setRemoving(false)}
      >
        {t("The bot will no longer redeem codes for this account. Its redemption history stays.", "Бот більше не активуватиме коди для цього акаунта. Історія активацій залишиться.")}
      </ConfirmDialog>
    </main>
  );
}
