// Every piece of components/ui.tsx on one page, with made-up data. Development only:
// App.tsx adds the /kit route under `npm run dev` and the production build leaves this
// file out. Nothing here talks to the API.
import { useState } from "react";

import { Empty, Failure, Tag } from "../components/bits";
import { type Column, Table } from "../components/Table";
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
import { plural } from "../format";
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
  { key: "kingdom", header: t("Kingdom", "Королівство"), render: (row) => row.kingdom },
  { key: "on", header: t("Codes", "Коди"), render: (row) => (row.on ? <Tag tone="good">{t("On", "Отримує")}</Tag> : <Tag tone="quiet">{t("Off", "Вимкнено")}</Tag>) },
];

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

  return (
    <main className="page">
      <div className="page-head">
        <div>
          <h1>{t("Pieces for changing things", "Елементи для змін")}</h1>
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
          <h2>{t("Form controls", "Поля форми")}</h2>
          <div className="form" style={{ marginTop: 14 }}>
            <TextField
              label={t("Player ID", "ID гравця")}
              hint={t("The number under the name in the game's profile.", "Число під іменем у профілі гри.")}
              inputMode="numeric"
              value={name}
              onChange={(event) => setName(event.target.value)}
            />
            <TextField label={t("Player ID", "ID гравця")} error={t("The game has no player with this ID.", "У грі немає гравця з таким ID.")} defaultValue="12ab" />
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

          <div className="section-head" style={{ marginTop: 28 }}>
            <h2>{t("Roles", "Ролі")}</h2>
          </div>
          <div className="toolbar">
            <RoleBadge role="owner" />
            <RoleBadge role="manager" />
            <RoleBadge role="member" />
          </div>

          <div className="section-head" style={{ marginTop: 28 }}>
            <h2>{t("Server switcher", "Перемикач серверів")}</h2>
          </div>
          <div className="toolbar">
            <KitSwitcher />
            <ServerSwitcher servers={SERVERS.slice(0, 1)} currentId="1" onPick={() => undefined} />
            <ServerSwitcher servers={[]} currentId={null} onPick={() => undefined} />
          </div>
        </section>
      </div>

      <section className="section">
        <div className="section-head">
          <h2>{t("Rows that can be ticked", "Рядки, які можна вибрати")}</h2>
        </div>
        <Table label={t("Players", "Гравці")} columns={COLUMNS} rows={ROWS} rowKey={(row) => row.id} picked={picked} onPick={setPicked} pickLabel={(row) => row.name} onOpen={(row) => toast.info(row.name)} />
        <BulkBar
          count={picked.size}
          label={plural(picked.size, ["player selected", "players selected"], ["гравця вибрано", "гравців вибрано", "гравців вибрано"])}
          onClear={() => setPicked(new Set())}
        >
          <Button small>{t("Switch codes off", "Вимкнути коди")}</Button>
          <Button small variant="destructive" onClick={() => setRemoving(true)}>
            {t("Remove", "Вилучити")}
          </Button>
        </BulkBar>
      </section>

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
          <TextField label={t("Player ID", "ID гравця")} hint={t("The number under the name in the game's profile.", "Число під іменем у профілі гри.")} inputMode="numeric" data-autofocus="" />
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
