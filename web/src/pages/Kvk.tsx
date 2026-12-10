// KvK (Kingdom vs Kingdom) for the server's kingdom: its record, its history, and a side-by-side
// comparison with another kingdom, as /kvk shows them in Discord. Read-only, for every member.
import { type FormEvent, useState } from "react";
import { useSearchParams } from "react-router";

import type { KvkBoardEntry, KvkComparison, KvkDetails, KvkMatch, KvkPrepDay, KvkRecord } from "../types";
import { Failure, Loading, Tag } from "../components/bits";
import { ValueBars } from "../components/charts";
import { type Column, Table } from "../components/Table";
import { Button } from "../components/ui";
import { compact, dateTime, num } from "../format";
import { GameStatus, NoGameData, NoKingdom, useGameData } from "../game";
import { t } from "../i18n";
import { useScope } from "../me";

const pct = (value: number): string => `${Math.round(value)}%`;

function Outcome({ value }: { value: string }) {
  if (value === "win") return <Tag tone="good">{t("won", "перемога")}</Tag>;
  if (value === "loss") return <Tag tone="bad">{t("lost", "поразка")}</Tag>;
  return <Tag tone="quiet">{t("not decided", "не визначено")}</Tag>;
}

const SIDES: Record<string, string> = { attacker: t("attacked", "атакувало"), defender: t("defended", "оборонялося") };

const HISTORY: Column<KvkMatch>[] = [
  {
    key: "season",
    header: t("KvK", "KvK"),
    sort: (match) => match.date ?? String(match.season ?? ""),
    render: (match) => (
      <>
        <span className="primary">{match.title ?? (match.season ? `KvK ${match.season}` : "KvK")}</span>
        {match.date && <span className="sub">{match.date.slice(0, 10)}</span>}
      </>
    ),
  },
  { key: "opponent", header: t("Against", "Проти"), kind: "num", sort: (match) => match.opponent, render: (match) => (match.opponent ? `#${match.opponent}` : "–") },
  { key: "side", header: t("Side", "Сторона"), render: (match) => SIDES[match.side] ?? t("unknown", "невідомо") },
  { key: "prep", header: t("Preparation", "Підготовка"), render: (match) => <Outcome value={match.prep} /> },
  {
    key: "prepPoints",
    header: t("Prep points", "Очки підготовки"),
    kind: "num",
    sort: (match) => match.prepPoints ?? null,
    render: (match) =>
      match.prepPoints != null && match.opponentPrepPoints != null ? `${compact(match.prepPoints)} : ${compact(match.opponentPrepPoints)}` : "–",
  },
  {
    key: "castle",
    header: t("Castle battle", "Битва за замок"),
    render: (match) => (
      <span className="tags">
        <Outcome value={match.castle} />
        {match.castleCaptured && <Tag tone="warn">{t("castle taken", "замок захоплено")}</Tag>}
      </span>
    ),
  },
];

export function KvkPage() {
  const scope = useScope();
  const [params, setParams] = useSearchParams();
  const vs = params.get("vs");
  const record = useGameData<KvkRecord>(`${scope.api}/kvk`);
  const data = record.data;

  return (
    <main className="page">
      <div className="page-head">
        <div>
          <h1>KvK</h1>
          <p>
            {data?.kingdom
              ? t(
                  `Kingdom ${data.kingdom} in Kingdom vs Kingdom: its record and every KvK kingshot.net knows of, as /kvk shows them in Discord.`,
                  `Королівство ${data.kingdom} у битвах «Королівство проти королівства»: підсумки та кожен KvK, відомий kingshot.net, як їх показує /kvk у Discord.`,
                )
              : t("The server's kingdom in Kingdom vs Kingdom, as /kvk shows it in Discord.", "Королівство сервера в битвах KvK, як його показує /kvk у Discord.")}
          </p>
        </div>
      </div>
      {record.error && !data ? (
        <Failure message={record.error} retry={record.reload} />
      ) : !data ? (
        <Loading lines={8} />
      ) : !data.kingdom ? (
        <NoKingdom />
      ) : (
        <>
          <GameStatus data={data} waitedTooLong={record.waitedTooLong} retry={record.reload} />
          {!data.data ? (
            data.refreshing && !record.waitedTooLong ? <Loading lines={8} /> : <NoGameData data={data} retry={record.reload} />
          ) : (
            <>
              {data.data.details && <LatestKvk details={data.data.details} kingdom={data.kingdom} />}
              <Record record={data.data} />
            </>
          )}
          <Compare
            kingdom={data.kingdom}
            opponent={vs}
            onPick={(opponent) => setParams(opponent ? { vs: opponent } : {}, { replace: true })}
          />
        </>
      )}
    </main>
  );
}

// A finished KvK's details stay on the page this long after the event (as under /kvk).
const SHOWN_AFTER_END_MS = 21 * 24 * 3600 * 1000;
const RUNNING = new Set(["preparation", "battle", "after"]);
// Players of each side under a day's top (the bot names the first ten of each).
const SIDE_TOP = 10;

function phaseOf(details: KvkDetails, now: number): string {
  const at = (iso: string | null) => (iso ? Date.parse(iso) : NaN);
  const [start, battle, battleEnd, end] = [at(details.prepStart), at(details.battleAt), at(details.battleEnd), at(details.endsAt)];
  if ([start, battle, battleEnd, end].some(Number.isNaN)) return "unknown";
  if (now < start) return "matchmaking";
  if (now < battle) return "preparation";
  if (now < battleEnd) return "battle";
  if (now < end) return "after";
  return "ended";
}

/** The running, next or last KvK: sides, the battle, preparation by day and each day's top. */
function LatestKvk({ details, kingdom }: { details: KvkDetails; kingdom: number }) {
  const [day, setDay] = useState<number | null>(null);
  const now = Date.now();
  const phase = phaseOf(details, now);
  if (phase === "ended" && details.endsAt && now - Date.parse(details.endsAt) > SHOWN_AFTER_END_MS) return null;
  const opponent = details.opponent;
  const heading = RUNNING.has(phase)
    ? t("This KvK", "Цей KvK")
    : phase === "matchmaking"
      ? t("Next KvK", "Наступний KvK")
      : t("Last KvK", "Останній KvK");
  const prep = details.prep;
  const days = (prep?.days ?? []).filter((day) => day.points != null);
  const boardDays = Object.keys(details.boards)
    .map(Number)
    .filter((day) => details.boards[String(day)]?.entries.length)
    .sort((a, b) => a - b);
  const shownDay = day ?? boardDays[boardDays.length - 1] ?? null;
  const board = shownDay != null ? details.boards[String(shownDay)] : null;
  const versus = opponent ? `#${opponent}` : t("an unknown kingdom", "невідомого королівства");

  const dayColumns: Column<KvkPrepDay>[] = [
    { key: "day", header: t("Day", "День"), kind: "num", sort: (row) => row.day, render: (row) => num(row.day) },
    { key: "ours", header: `#${kingdom}`, kind: "num", render: (row) => (row.points != null ? compact(row.points) : "–") },
    { key: "theirs", header: opponent ? `#${opponent}` : t("Opponent", "Суперник"), kind: "num", render: (row) => (row.opponentPoints != null ? compact(row.opponentPoints) : "–") },
    {
      key: "leader",
      header: t("Day won by", "День виграло"),
      render: (row) =>
        row.leader == null ? "–" : row.leader === kingdom ? <Tag tone="good">#{kingdom}</Tag> : <Tag tone="bad">#{row.leader}</Tag>,
    },
  ];
  const boardColumns: Column<KvkBoardEntry>[] = [
    { key: "rank", header: t("Rank", "Місце"), kind: "num", sort: (row) => row.rank, render: (row) => num(row.rank) },
    {
      key: "player",
      header: t("Player", "Гравець"),
      render: (row) => (
        <>
          <span className="primary">{row.tag ? `[${row.tag}] ` : ""}{row.name ?? t(`Player ${row.uid}`, `Гравець ${row.uid}`)}</span>
        </>
      ),
    },
    { key: "score", header: t("Points", "Очки"), kind: "num", sort: (row) => row.score, render: (row) => (row.score != null ? compact(row.score) : "–") },
  ];

  return (
    <section className="section panel">
      <h2>
        {heading}: #{kingdom} {t("vs", "проти")} {versus}
      </h2>
      <dl className="facts">
        {details.attackSide != null && (
          <div className="fact">
            <dt>{t("Side", "Сторона")}</dt>
            <dd>
              <span className="figure small">{details.attackSide === kingdom ? t("Attacks", "Атакує") : t("Defends", "Обороняється")}</span>
            </dd>
          </div>
        )}
        {details.battleAt && (
          <div className="fact">
            <dt>{t("Castle battle", "Битва за замок")}</dt>
            <dd>
              <span className="figure small">{dateTime(details.battleAt)}</span>
            </dd>
          </div>
        )}
        {prep?.points != null && prep.opponentPoints != null && (
          <div className="fact">
            <dt>{t("Preparation", "Підготовка")}</dt>
            <dd>
              <span className="figure small">
                {compact(prep.points)} : {compact(prep.opponentPoints)}
              </span>
              <span className="note">
                {prep.points === prep.opponentPoints
                  ? t("level", "нарівні")
                  : prep.points > prep.opponentPoints
                    ? t(`ahead by ${compact(prep.points - prep.opponentPoints)}`, `попереду на ${compact(prep.points - prep.opponentPoints)}`)
                    : t(`behind by ${compact(prep.opponentPoints - prep.points)}`, `позаду на ${compact(prep.opponentPoints - prep.points)}`)}
              </span>
            </dd>
          </div>
        )}
        {details.winner != null && (
          <div className="fact">
            <dt>{t("Castle", "Замок")}</dt>
            <dd>
              <Outcome value={details.winner === kingdom ? "win" : "loss"} />
            </dd>
          </div>
        )}
      </dl>
      {days.length > 0 && (
        <>
          <h3>{t("Preparation by day", "Підготовка по днях")}</h3>
          <Table label={t("Preparation by day", "Підготовка по днях")} columns={dayColumns} rows={days} rowKey={(row) => String(row.day)} />
        </>
      )}
      {board && shownDay != null && (
        <>
          <div className="section-head">
            <h3>
              {t(`Top of preparation day ${shownDay}`, `Топ ${shownDay}-го дня підготовки`)}{" "}
              {!board.final && <Tag tone="warn">{t("still running", "ще триває")}</Tag>}
            </h3>
            {boardDays.length > 1 && (
              <span className="tags">
                {boardDays.map((option) => (
                  <Button key={option} small variant={option === shownDay ? "primary" : "secondary"} onClick={() => setDay(option)}>
                    {t(`Day ${option}`, `День ${option}`)}
                  </Button>
                ))}
              </span>
            )}
          </div>
          <div className="compare-grid">
            {[kingdom, opponent].map((side) => (
              <div key={String(side)}>
                <h3>{side === kingdom ? t(`#${kingdom}, this server's kingdom`, `#${kingdom}, королівство сервера`) : side ? `#${side}` : t("Opponent", "Суперник")}</h3>
                <Table
                  label={t(`Top of #${side}`, `Топ #${side}`)}
                  columns={boardColumns}
                  rows={board.entries.filter((row) => row.kingdom === side).slice(0, SIDE_TOP)}
                  rowKey={(row) => String(row.uid)}
                />
              </div>
            ))}
          </div>
        </>
      )}
      <p className="count">
        {t(
          "Preparation points and each day's top come from the KingShot Data API; the history below is kingshot.net's.",
          "Очки підготовки й топи днів — з KingShot Data API; історія нижче — з kingshot.net.",
        )}
      </p>
    </section>
  );
}

function Record({ record }: { record: KvkRecord }) {
  if (record.matchCount === 0) {
    return <p className="count">{t("kingshot.net has no KvK of this kingdom yet.", "kingshot.net ще не має жодного KvK цього королівства.")}</p>;
  }
  return (
    <>
      <dl className="facts">
        <div className="fact">
          <dt>{t("Castle battles won", "Виграні битви за замок")}</dt>
          <dd>
            <span className="figure">{num(record.wins)}</span>
            <span className="note">{t(`of ${num(record.wins + record.losses)} decided, ${pct(record.winRate)}`, `з ${num(record.wins + record.losses)} вирішених, ${pct(record.winRate)}`)}</span>
          </dd>
        </div>
        <div className="fact">
          <dt>{t("Preparation won", "Виграна підготовка")}</dt>
          <dd>
            <span className="figure">{num(record.prepWins)}</span>
            <span className="note">{pct(record.prepWinRate)}</span>
          </dd>
        </div>
        <div className="fact">
          <dt>{t("Castles taken", "Захоплені замки")}</dt>
          <dd>
            <span className="figure">{num(record.castleCaptures)}</span>
            <span className="note">{t(`in ${num(record.attacks)} attacks`, `у ${num(record.attacks)} атаках`)}</span>
          </dd>
        </div>
        <div className="fact">
          <dt>{t("Defences held", "Утримані оборони")}</dt>
          <dd>
            <span className="figure">{num(record.defensesHeld)}</span>
            <span className="note">{t(`in ${num(record.defenses)} defences`, `у ${num(record.defenses)} оборонах`)}</span>
          </dd>
        </div>
        {record.currentStreak && (
          <div className="fact">
            <dt>{t("Streak", "Серія")}</dt>
            <dd>
              <span className="figure small">{record.currentStreak}</span>
              <span className="note">{t("the latest results in a row", "останні результати поспіль")}</span>
            </dd>
          </div>
        )}
      </dl>
      <section className="section">
        <div className="section-head">
          <h2>{t("History", "Історія")}</h2>
          <span className="count">{num(record.matchCount)} KvK</span>
        </div>
        <Table label={t("KvK history", "Історія KvK")} columns={HISTORY} rows={record.history} rowKey={(match) => `${match.season}-${match.opponent}-${match.date}`} initialSort={{ key: "season", descending: true }} />
      </section>
    </>
  );
}

const METRICS: { key: keyof KvkRecord; label: string; advantage: string; format: (value: number) => string }[] = [
  { key: "winRate", label: t("Castle win rate", "Частка виграних битв"), advantage: "winRate", format: pct },
  { key: "wins", label: t("Castle battles won", "Виграні битви за замок"), advantage: "wins", format: num },
  { key: "prepWinRate", label: t("Preparation win rate", "Частка виграної підготовки"), advantage: "prepWinRate", format: pct },
  { key: "castleCaptures", label: t("Castles taken", "Захоплені замки"), advantage: "castleCaptures", format: num },
  { key: "defensesHeld", label: t("Defences held", "Утримані оборони"), advantage: "defensesHeld", format: num },
  { key: "losses", label: t("Castle battles lost (fewer is better)", "Програні битви (менше — краще)"), advantage: "losses", format: num },
];

function Compare({ kingdom, opponent, onPick }: { kingdom: number; opponent: string | null; onPick: (opponent: string | null) => void }) {
  const scope = useScope();
  const [typed, setTyped] = useState(opponent ?? "");
  const valid = /^\d{1,5}$/.test(typed) && Number(typed) >= 1 && Number(typed) !== kingdom;
  const comparison = useGameData<KvkComparison>(opponent ? `${scope.api}/kvk/${encodeURIComponent(opponent)}` : null);
  const data = comparison.data;

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (valid) onPick(String(Number(typed)));
  };

  return (
    <section className="section panel">
      <h2>{t("Compare with another kingdom", "Порівняти з іншим королівством")}</h2>
      <form className="toolbar compare-form" onSubmit={submit}>
        <input
          className="field"
          inputMode="numeric"
          aria-label={t("Kingdom number", "Номер королівства")}
          placeholder={t("Kingdom number, e.g. 795", "Номер королівства, напр. 795")}
          value={typed}
          onChange={(event) => setTyped(event.target.value.trim())}
        />
        <Button type="submit" variant="primary" disabled={!valid}>
          {t("Compare", "Порівняти")}
        </Button>
        {opponent && (
          <Button onClick={() => { setTyped(""); onPick(null); }}>{t("Clear", "Очистити")}</Button>
        )}
      </form>
      {!opponent ? (
        <p className="count">{t("Enter the kingdom you meet next, or any other, to see both records side by side.", "Введіть королівство наступного суперника чи будь-яке інше, щоб побачити обидва підсумки поруч.")}</p>
      ) : comparison.error && !data ? (
        <Failure message={comparison.error} retry={comparison.reload} />
      ) : !data ? (
        <Loading lines={5} />
      ) : (
        <>
          <GameStatus data={data} waitedTooLong={comparison.waitedTooLong} retry={comparison.reload} />
          {!data.data ? (
            data.refreshing && !comparison.waitedTooLong ? <Loading lines={5} /> : <NoGameData data={data} retry={comparison.reload} />
          ) : (
            <Comparison comparison={data.data} />
          )}
        </>
      )}
    </section>
  );
}

function Comparison({ comparison }: { comparison: KvkComparison }) {
  const a = comparison.kingdomA;
  const b = comparison.kingdomB;
  const score = (kingdom: number) => comparison.score[String(kingdom)] ?? 0;
  const head = comparison.headToHead;
  return (
    <>
      <p className="compare-score">
        <strong>#{a.kingdom}</strong> {num(score(a.kingdom))} : {num(score(b.kingdom))} <strong>#{b.kingdom}</strong>
        <span className="sub">{t("categories led by each kingdom", "категорії, де веде кожне королівство")}</span>
      </p>
      <div className="compare-grid">
        {METRICS.map((metric) => {
          const winner = comparison.advantages[metric.advantage];
          return (
            <div key={metric.key}>
              <h3>{metric.label}</h3>
              <ValueBars
                rows={[a, b].map((side) => ({
                  key: String(side.kingdom),
                  label: (
                    <>
                      #{side.kingdom} {winner === side.kingdom && <Tag tone="good">{t("leads", "веде")}</Tag>}
                    </>
                  ),
                  value: Number(side[metric.key]) || 0,
                  text: metric.format(Number(side[metric.key]) || 0),
                  color: side === b ? "var(--control-line)" : undefined,
                }))}
              />
            </div>
          );
        })}
      </div>
      <h3>{t("Against each other", "Одне проти одного")}</h3>
      {!head.available ? (
        <p className="count">{t("Their meetings could not be loaded.", "Їхні зустрічі не вдалося завантажити.")}</p>
      ) : head.matches.length === 0 ? (
        <p className="count">{t("They have not met in KvK yet.", "Вони ще не зустрічалися в KvK.")}</p>
      ) : (
        <>
          <p className="count">
            {t(`#${a.kingdom} won ${num(head.winsA)}, #${b.kingdom} won ${num(head.winsB)}.`, `#${a.kingdom} виграло ${num(head.winsA)}, #${b.kingdom} виграло ${num(head.winsB)}.`)}
          </p>
          <Table label={t("Their meetings", "Їхні зустрічі")} columns={HISTORY} rows={head.matches} rowKey={(match) => `${match.season}-${match.date}`} />
        </>
      )}
    </>
  );
}
