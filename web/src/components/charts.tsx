import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";

import type { CommandUse, DayCount } from "../types";
import { commandLabel, lastDays, longDay, num, percent, shortDay } from "../format";
import { t } from "../i18n";

function useWidth<T extends HTMLElement>(): [React.RefObject<T | null>, number] {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    const element = ref.current;
    if (!element) return;
    const observer = new ResizeObserver(([entry]) => setWidth(Math.floor(entry.contentRect.width)));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  return [ref, width];
}

/** A round number at or above `value`, for the top of the scale. */
function niceCeiling(value: number): number {
  if (value <= 4) return 4;
  const magnitude = 10 ** Math.floor(Math.log10(value));
  const step = [1, 2, 2.5, 5, 10].find((candidate) => candidate * magnitude >= value) ?? 10;
  return step * magnitude;
}

/** A bar rounded at its top end only. */
function topRounded(x: number, y: number, width: number, height: number, radius: number): string {
  const r = Math.min(radius, height, width / 2);
  return `M${x},${y + height}V${y + r}Q${x},${y} ${x + r},${y}H${x + width - r}Q${x + width},${y} ${x + width},${y + r}V${y + height}Z`;
}

const HEIGHT = 190;
const TOP = 8;
const BOTTOM = 24;
const LEFT = 44;
const GAP = 2;

// The three outcomes from the bottom of a bar up: what got the reward first, failures on top.
const OUTCOMES = [
  { key: "ok", color: "var(--series-ok)", edge: undefined, label: () => t("Redeemed", "Активовано") },
  // The paler blue alone is too close to the page: its edge in the full blue makes it out.
  { key: "already", color: "var(--series-already)", edge: "var(--series-ok)", label: () => t("Already had it", "Вже мали") },
  { key: "failed", color: "var(--series-fail)", edge: undefined, label: () => t("Failed", "Не вдалося") },
] as const;

const totalOf = (entry: DayCount): number => entry.ok + (entry.already ?? 0) + entry.failed;

/**
 * Accounts per day for the last `days` days, stacked: successful, already had it, failed.
 * Each account counts once per code, on the day of its last attempt (api/queries.py).
 */
export function DailyRedemptions({ data, days = 30 }: { data: DayCount[]; days?: number }) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);

  const series = useMemo(() => {
    const byDay = new Map(data.map((entry) => [entry.day, entry]));
    return lastDays(days).map((day) => byDay.get(day) ?? { day, ok: 0, already: 0, failed: 0 });
  }, [data, days]);

  const top = niceCeiling(Math.max(...series.map(totalOf)));
  const plotWidth = Math.max(width - LEFT, 0);
  const plotHeight = HEIGHT - TOP - BOTTOM;
  const slot = plotWidth / series.length;
  const barWidth = Math.max(Math.min(slot - 4, 22), 2);
  const scale = (value: number) => (value / top) * plotHeight;
  const baseline = TOP + plotHeight;
  // A date under every bar would be a line of small print: a week apart where there is room, else less.
  const labelEvery = slot < 12 ? 10 : slot < 20 ? 5 : 7;
  const hovered = hover === null ? null : series[hover];

  return (
    <div className="chart" ref={ref}>
      {width > 0 && (
        <svg height={HEIGHT} role="img" aria-label={t(`Code results for accounts over the last ${days} days, by day`, `Результати кодів для акаунтів за останні ${days} днів, по днях`)} onMouseLeave={() => setHover(null)}>
          {[0, 0.5, 1].map((fraction) => {
            const y = baseline - plotHeight * fraction;
            return (
              <g key={fraction}>
                <line className="grid" x1={LEFT} x2={width} y1={y} y2={y} />
                <text className="axis" x={LEFT - 8} y={y + 4} textAnchor="end">
                  {num(top * fraction)}
                </text>
              </g>
            );
          })}
          {series.map((entry, index) => {
            const x = LEFT + slot * index + (slot - barWidth) / 2;
            // The segments that are there, bottom up; only the top one is rounded.
            const segments = OUTCOMES.map((outcome) => ({ ...outcome, height: scale(entry[outcome.key] ?? 0) })).filter(
              (segment) => segment.height > 0,
            );
            let y = baseline;
            return (
              <g key={entry.day}>
                <rect
                  className={hover === index ? "band on" : "band"}
                  x={LEFT + slot * index}
                  y={TOP}
                  width={slot}
                  height={plotHeight}
                  onMouseEnter={() => setHover(index)}
                />
                {segments.map((segment, position) => {
                  y -= (position > 0 ? GAP : 0) + segment.height;
                  return position === segments.length - 1 ? (
                    <path key={segment.key} d={topRounded(x, y, barWidth, segment.height, 4)} fill={segment.color} stroke={segment.edge} pointerEvents="none" />
                  ) : (
                    <rect key={segment.key} x={x} y={y} width={barWidth} height={segment.height} fill={segment.color} stroke={segment.edge} pointerEvents="none" />
                  );
                })}
                {(series.length - 1 - index) % labelEvery === 0 && (
                  // The last date ends where the chart does: centred, it would stick out of the page.
                  <text
                    className="axis"
                    x={index === series.length - 1 ? width : LEFT + slot * index + slot / 2}
                    y={HEIGHT - 6}
                    textAnchor={index === series.length - 1 ? "end" : "middle"}
                  >
                    {shortDay(entry.day)}
                  </text>
                )}
              </g>
            );
          })}
        </svg>
      )}
      {hovered && hover !== null && (
        <div
          className="chart-tip"
          style={
            LEFT + slot * hover > width / 2
              ? { right: width - (LEFT + slot * hover) + 8 }
              : { left: LEFT + slot * (hover + 1) + 8 }
          }
        >
          <strong>{longDay(hovered.day)}</strong>
          {OUTCOMES.map((outcome) => (
            <div key={outcome.key}>
              <i style={{ background: outcome.color }} />
              {outcome.label()} <b>{num(hovered[outcome.key] ?? 0)}</b>
            </div>
          ))}
        </div>
      )}
      <details className="as-table">
        <summary>{t("Show as a table", "Показати таблицею")}</summary>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>{t("Day (UTC)", "День (UTC)")}</th>
                {OUTCOMES.map((outcome) => (
                  <th key={outcome.key} className="num">
                    {outcome.label()}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {[...series].reverse().map((entry) => (
                <tr key={entry.day}>
                  <td>{shortDay(entry.day)}</td>
                  {OUTCOMES.map((outcome) => (
                    <td key={outcome.key} className="num">
                      {num(entry[outcome.key] ?? 0)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </div>
  );
}

export function RedemptionLegend({ counts }: { counts: Record<(typeof OUTCOMES)[number]["key"], number> }) {
  return (
    <div className="legend">
      {OUTCOMES.map((outcome) => (
        <span key={outcome.key}>
          <i style={{ background: outcome.color, boxShadow: outcome.edge && `inset 0 0 0 1px ${outcome.edge}` }} />
          {outcome.label()} <b>{num(counts[outcome.key])}</b>
        </span>
      ))}
    </div>
  );
}

/**
 * A code's results in one thin bar: successful, already had it, failed. The share that
 * has the reward (successful and already) is in the title, as the bot's cards count it.
 */
export function OutcomeBar({ ok, already = 0, failed }: { ok: number; already?: number; failed: number }) {
  const total = ok + already + failed;
  const title =
    total === 0
      ? t("No results yet", "Ще немає результатів")
      : t(`${percent(ok + already, total)} have it`, `${percent(ok + already, total)} мають нагороду`);
  return (
    <span className="ratio" title={title} aria-hidden="true">
      {total === 0 ? (
        <i className="none" />
      ) : (
        <>
          {ok > 0 && <i className="ok" style={{ flex: ok }} />}
          {already > 0 && <i className="already" style={{ flex: already }} />}
          {failed > 0 && <i className="fail" style={{ flex: failed }} />}
        </>
      )}
    </span>
  );
}

/** How often each command ran: one hue, longest first, the number beside every bar. */
export function CommandBars({ commands }: { commands: CommandUse[] }) {
  return <ValueBars rows={commands.map((entry) => ({ key: entry.command, label: commandLabel(entry.command), value: entry.uses, text: num(entry.uses) }))} />;
}

export interface BarRow {
  key: string;
  label: ReactNode;
  value: number;
  /** The number as shown beside the bar. */
  text: string;
  /** Another hue for this bar (a CSS colour), e.g. the server's own kingdom. */
  color?: string;
}

/** Horizontal bars in one hue, the number beside every bar (rankings, a comparison). */
export function ValueBars({ rows }: { rows: BarRow[] }) {
  const top = Math.max(...rows.map((row) => row.value), 1);
  return (
    <div className="hbars">
      {rows.map((row) => (
        <div key={row.key} style={{ display: "contents" }}>
          <span>{row.label}</span>
          <span className="track" title={row.text}>
            <i style={{ width: `${(Math.max(row.value, 0) / top) * 100}%`, ...(row.color ? { background: row.color } : {}) }} />
          </span>
          <span className="value">{row.text}</span>
        </div>
      ))}
    </div>
  );
}

