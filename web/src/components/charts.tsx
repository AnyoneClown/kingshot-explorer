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

