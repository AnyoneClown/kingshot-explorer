import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";

import type { CommandUse, DayCount } from "../types";
import { commandLabel, lastDays, longDay, num, shortDay } from "../format";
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

const HEIGHT = 220;
const TOP = 8;
const BOTTOM = 24;
const LEFT = 44;
const GAP = 2;

/** Redemptions per day for the last `days` days: successful below, failed stacked above. */
export function DailyRedemptions({ data, days = 30 }: { data: DayCount[]; days?: number }) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);

  const series = useMemo(() => {
    const byDay = new Map(data.map((entry) => [entry.day, entry]));
    return lastDays(days).map((day) => byDay.get(day) ?? { day, ok: 0, failed: 0 });
  }, [data, days]);

  const top = niceCeiling(Math.max(...series.map((entry) => entry.ok + entry.failed)));
  const plotWidth = Math.max(width - LEFT, 0);
  const plotHeight = HEIGHT - TOP - BOTTOM;
  const slot = plotWidth / series.length;
  const barWidth = Math.max(Math.min(slot - 4, 22), 2);
  const scale = (value: number) => (value / top) * plotHeight;
  const baseline = TOP + plotHeight;
  const labelEvery = slot < 26 ? 5 : slot < 44 ? 3 : 1;
  const hovered = hover === null ? null : series[hover];

  return (
    <div className="chart" ref={ref}>
      {width > 0 && (
        <svg height={HEIGHT} role="img" aria-label={t(`Code redemptions over the last ${days} days, by day`, `Активації кодів за останні ${days} днів, по днях`)} onMouseLeave={() => setHover(null)}>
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
            const okHeight = scale(entry.ok);
            const failedHeight = scale(entry.failed);
            const gap = okHeight > 0 && failedHeight > 0 ? GAP : 0;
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
                {okHeight > 0 &&
                  (failedHeight > 0 ? (
                    <rect x={x} y={baseline - okHeight} width={barWidth} height={okHeight} fill="var(--series-ok)" pointerEvents="none" />
                  ) : (
                    <path d={topRounded(x, baseline - okHeight, barWidth, okHeight, 4)} fill="var(--series-ok)" pointerEvents="none" />
                  ))}
                {failedHeight > 0 && (
                  <path
                    d={topRounded(x, baseline - okHeight - gap - failedHeight, barWidth, failedHeight, 4)}
                    fill="var(--series-fail)"
                    pointerEvents="none"
                  />
                )}
                {(series.length - 1 - index) % labelEvery === 0 && (
                  <text className="axis" x={LEFT + slot * index + slot / 2} y={HEIGHT - 6} textAnchor="middle">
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
          <div>
            <i style={{ background: "var(--series-ok)" }} />
            {t("Successful", "Успішні")} <b>{num(hovered.ok)}</b>
          </div>
          <div>
            <i style={{ background: "var(--series-fail)" }} />
            {t("Failed", "Невдалі")} <b>{num(hovered.failed)}</b>
          </div>
        </div>
      )}
      <details className="as-table">
        <summary>{t("Show as a table", "Показати таблицею")}</summary>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>{t("Day", "День")}</th>
                <th className="num">{t("Successful", "Успішні")}</th>
                <th className="num">{t("Failed", "Невдалі")}</th>
              </tr>
            </thead>
            <tbody>
              {[...series].reverse().map((entry) => (
                <tr key={entry.day}>
                  <td>{longDay(entry.day)}</td>
                  <td className="num">{num(entry.ok)}</td>
                  <td className="num">{num(entry.failed)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </div>
  );
}

export function RedemptionLegend() {
  return (
    <div className="legend">
      <span>
        <i style={{ background: "var(--series-ok)" }} />
        {t("Successful", "Успішні")}
      </span>
      <span>
        <i style={{ background: "var(--series-fail)" }} />
        {t("Failed", "Невдалі")}
      </span>
    </div>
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

/** A value on a day; null where it is not known. */
export interface DayValue {
  day: string;
  value: number | null;
}

/**
 * A line over the days the values were seen (gaps are bridged: the bot saw the account on
 * those days only), with the value of each day on hover and as a table.
 */
export function DailyLine({ points, label, format, describe }: { points: DayValue[]; label: string; format: (value: number) => string; describe?: (point: DayValue) => ReactNode }) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const known = useMemo(() => points.filter((point): point is { day: string; value: number } => point.value !== null), [points]);

  if (known.length === 0) return null;
  const low = Math.min(...known.map((point) => point.value));
  const high = Math.max(...known.map((point) => point.value));
  // A flat line sits in the middle; otherwise the scale starts near the lowest value, so growth is visible.
  const spread = high - low || Math.max(high * 0.1, 1);
  const bottom = Math.max(low - spread * 0.15, 0);
  const top = high + spread * 0.15;
  const height = 180;
  const plotWidth = Math.max(width - LEFT - 8, 0);
  const plotHeight = height - TOP - BOTTOM;
  const first = Date.parse(`${known[0].day}T00:00:00Z`);
  const last = Date.parse(`${known[known.length - 1].day}T00:00:00Z`);
  const span = Math.max(last - first, 1);
  const x = (day: string) => LEFT + (known.length === 1 ? plotWidth / 2 : ((Date.parse(`${day}T00:00:00Z`) - first) / span) * plotWidth);
  const y = (value: number) => TOP + plotHeight - ((value - bottom) / (top - bottom)) * plotHeight;
  const path = known.map((point, index) => `${index ? "L" : "M"}${x(point.day).toFixed(1)},${y(point.value).toFixed(1)}`).join("");
  const hovered = hover === null ? null : known[hover];
  const labels = known.length <= 2 ? known : [known[0], known[Math.floor(known.length / 2)], known[known.length - 1]];

  return (
    <div className="chart" ref={ref}>
      {width > 0 && (
        <svg height={height} role="img" aria-label={label} onMouseLeave={() => setHover(null)}>
          {[0, 0.5, 1].map((fraction) => {
            const value = bottom + (top - bottom) * fraction;
            return (
              <g key={fraction}>
                <line className="grid" x1={LEFT} x2={width} y1={y(value)} y2={y(value)} />
                <text className="axis" x={LEFT - 8} y={y(value) + 4} textAnchor="end">
                  {format(value)}
                </text>
              </g>
            );
          })}
          <path d={path} fill="none" stroke="var(--series-ok)" strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
          {known.map((point, index) => {
            const left = index === 0 ? LEFT : (x(known[index - 1].day) + x(point.day)) / 2;
            const right = index === known.length - 1 ? LEFT + plotWidth : (x(point.day) + x(known[index + 1].day)) / 2;
            return (
              <g key={point.day}>
                <rect className={hover === index ? "band on" : "band"} x={left} y={TOP} width={Math.max(right - left, 1)} height={plotHeight} onMouseEnter={() => setHover(index)} />
                {(hover === index || known.length <= 31) && (
                  <circle cx={x(point.day)} cy={y(point.value)} r={hover === index ? 4.5 : 2.5} fill="var(--series-ok)" pointerEvents="none" />
                )}
              </g>
            );
          })}
          {labels.map((point) => (
            <text key={point.day} className="axis" x={x(point.day)} y={height - 6} textAnchor={known.length > 1 && point === known[0] ? "start" : point === known[known.length - 1] && known.length > 1 ? "end" : "middle"}>
              {shortDay(point.day)}
            </text>
          ))}
        </svg>
      )}
      {hovered && hover !== null && (
        <div className="chart-tip" style={x(hovered.day) > width / 2 ? { right: width - x(hovered.day) + 12 } : { left: x(hovered.day) + 12 }}>
          <strong>{longDay(hovered.day)}</strong>
          <div>
            <i style={{ background: "var(--series-ok)" }} />
            {label} <b>{format(hovered.value)}</b>
          </div>
          {describe && <div>{describe(hovered)}</div>}
        </div>
      )}
      <details className="as-table">
        <summary>{t("Show as a table", "Показати таблицею")}</summary>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>{t("Day", "День")}</th>
                <th className="num">{label}</th>
              </tr>
            </thead>
            <tbody>
              {[...known].reverse().map((point) => (
                <tr key={point.day}>
                  <td>{longDay(point.day)}</td>
                  <td className="num">{format(point.value)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </div>
  );
}
