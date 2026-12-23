import { type ReactNode, useMemo, useRef, useState } from "react";
import { Link, useNavigate } from "react-router";

import { LANG, t } from "../i18n";
import { OrderIcon, SortIcon } from "./bits";
import { usePhone } from "./media";
import { useRoomFor } from "./roomFor";
import { useScrollEdges } from "./scrollEdges";
import { Checkbox } from "./ui";

export interface Column<T> {
  key: string;
  header: string;
  /**
   * "num" right-aligns, "wrap" lets long text break, "dim" mutes it. "action" is for the
   * column of buttons: it stays at the right edge while a wide table scrolls sideways.
   */
  kind?: "num" | "wrap" | "dim" | "action";
  /**
   * May be left out when the table has no room for every column, the highest number first
   * (roomFor.ts). For what the row's own page or drawer says too. A column without it stays.
   */
  gives?: number;
  render: (row: T) => ReactNode;
  /** Makes the column sortable in the browser by this value. */
  sort?: (row: T) => string | number | null;
}

/** A row on a phone, where a table becomes a list: what names it, a line about it, how it stands. */
export interface Entry {
  picture?: ReactNode;
  /** Names the row; with an address (`rowHref`) it is the link, and the whole row is its target. */
  title: ReactNode;
  /** The line under the name. */
  sub?: ReactNode;
  /** At the right end: the state or the number the list is opened for, a `.sub` line under it at most. */
  end?: ReactNode;
  /** Under both, as wide as the row: a longer text, a bar, a button. */
  foot?: ReactNode;
}

interface Props<T> {
  label: string;
  columns: Column<T>[];
  rows: T[];
  rowKey: (row: T) => string;
  /** How many there are, in words. A wide screen has it in the page's toolbar; a phone over the list. */
  count?: string;
  /** The row on a phone. Every table has one: a phone shows a list, never a table to drag sideways. */
  entry: (row: T) => Entry;
  /**
   * Where a row leads (its drawer or page). The first column's content becomes a link there,
   * so a row is reached with Tab, opens with Enter and in a new tab with a middle click, and a
   * screen reader hears "link, <name>"; a press anywhere else in the row opens it too. The
   * first column must hold no link or button of its own then. Undefined: this row leads nowhere.
   */
  rowHref?: (row: T) => string | undefined;
  selectedKey?: string;
  initialSort?: { key: string; descending: boolean };
  stale?: boolean;
  /**
   * Row keys that are ticked. Giving it (with `onPick`) adds a first column of checkboxes
   * and one in the header that ticks or clears every row shown; pair it with <BulkBar>.
   */
  picked?: ReadonlySet<string>;
  onPick?: (picked: Set<string>) => void;
  /** What a row's checkbox is read out as: usually the row's name. */
  pickLabel?: (row: T) => string;
  /** Rows the visitor may not change get no checkbox, and "select all" leaves them out. */
  canPick?: (row: T) => boolean;
  /** What "Select all" is called while some rows can't be ticked: it is not all then. */
  pickSome?: string;
}

function compare(a: string | number | null, b: string | number | null): number {
  if (a === b) return 0;
  if (a === null) return 1;
  if (b === null) return -1;
  if (typeof a === "number" && typeof b === "number") return a - b;
  return String(a).localeCompare(String(b), LANG, { numeric: true, sensitivity: "base" });
}

const classes = (...names: (string | false | undefined)[]): string | undefined => names.filter(Boolean).join(" ") || undefined;

/** Which way a column sorts at the first press: numbers from the largest, words from A. */
const largestFirst = (column: { kind?: string }): boolean => column.kind === "num";

export function Table<T>({ label, columns, rows, rowKey, count, entry, rowHref, selectedKey, initialSort, stale, picked, onPick, pickLabel, canPick, pickSome }: Props<T>) {
  const navigate = useNavigate();
  const phone = usePhone();
  const [sort, setSort] = useState(initialSort);
  const picking = picked !== undefined && onPick !== undefined;
  const pickable = canPick ? rows.filter(canPick) : rows;
  const pickedHere = picking ? pickable.filter((row) => picked.has(rowKey(row))).length : 0;

  const pickAll = (on: boolean) => {
    const next = new Set(picked);
    for (const row of pickable) {
      if (on) next.add(rowKey(row));
      else next.delete(rowKey(row));
    }
    onPick?.(next);
  };
  const pickOne = (key: string, on: boolean) => {
    const next = new Set(picked);
    if (on) next.add(key);
    else next.delete(key);
    onPick?.(next);
  };

  const sorted = useMemo(() => {
    const column = sort && columns.find((candidate) => candidate.key === sort.key);
    if (!column?.sort) return rows;
    const value = column.sort;
    const direction = sort!.descending ? -1 : 1;
    return [...rows].sort((a, b) => {
      const left = value(a);
      const right = value(b);
      // Missing values stay last in both directions.
      if (left === null || right === null) return compare(left, right);
      return compare(left, right) * direction;
    });
  }, [rows, columns, sort]);

  const wrap = useRef<HTMLDivElement>(null);
  const gone = useRoomFor(wrap, columns, phone ? null : rows);
  useScrollEdges(wrap, phone ? null : columns);

  const pickEvery = (words: boolean) => (
    <Checkbox
      hideLabel={!words}
      label={(pickable.length < rows.length && pickSome) || (words ? t("Select all", "Вибрати всі") : t("Select all rows", "Вибрати всі рядки"))}
      checked={pickable.length > 0 && pickedHere === pickable.length}
      indeterminate={pickedHere > 0 && pickedHere < pickable.length}
      disabled={pickable.length === 0}
      onChange={pickAll}
    />
  );
  const pickRow = (row: T, key: string) =>
    (!canPick || canPick(row)) && (
      <Checkbox
        hideLabel
        label={pickLabel ? t(`Select ${pickLabel(row)}`, `Вибрати: ${pickLabel(row)}`) : t("Select row", "Вибрати рядок")}
        checked={picked!.has(key)}
        onChange={(on) => pickOne(key, on)}
      />
    );

  if (phone) {
    const orders = columns.filter((column) => column.sort);
    return (
      <div className={classes("entries-wrap", stale && "stale")}>
        {(picking || count || orders.length > 1) && (
          <div className="entries-head">
            {picking && pickEvery(true)}
            {count && <span>{count}</span>}
            {orders.length > 1 && (
              <div className="entries-order">
                <select
                  className="field"
                  aria-label={t("Order by", "Упорядкувати за")}
                  value={sort?.key ?? ""}
                  onChange={(event) => {
                    const column = orders.find((candidate) => candidate.key === event.target.value);
                    setSort(column && { key: column.key, descending: largestFirst(column) });
                  }}
                >
                  {!sort && <option value="">{t("Order", "Порядок")}</option>}
                  {orders.map((column) => (
                    <option key={column.key} value={column.key}>
                      {column.header}
                    </option>
                  ))}
                </select>
                {sort && (
                  <button
                    type="button"
                    className="icon-button"
                    aria-label={sort.descending ? t("Now descending: turn over", "Зараз за спаданням: перевернути") : t("Now ascending: turn over", "Зараз за зростанням: перевернути")}
                    onClick={() => setSort({ key: sort.key, descending: !sort.descending })}
                  >
                    <OrderIcon descending={sort.descending} />
                  </button>
                )}
              </div>
            )}
          </div>
        )}
        <ul className="entries" aria-label={label}>
          {sorted.map((row) => {
            const key = rowKey(row);
            const { picture, title, sub, end, foot } = entry(row);
            const href = rowHref?.(row);
            return (
              <li key={key} className={classes("entry", href !== undefined && "clickable", key === selectedKey && "selected", picking && picked.has(key) && "picked")}>
                {picking && <span className="entry-pick">{pickRow(row, key)}</span>}
                {picture}
                <div className="entry-text">
                  {href !== undefined ? (
                    <Link className="entry-title row-link" to={href}>
                      {title}
                    </Link>
                  ) : (
                    <span className="entry-title">{title}</span>
                  )}
                  {sub && <span className="sub">{sub}</span>}
                </div>
                {end && <div className="entry-end">{end}</div>}
                {foot && <div className="entry-foot">{foot}</div>}
              </li>
            );
          })}
        </ul>
      </div>
    );
  }

  /** A cell's classes: its kind, and whether its column has given way. */
  const cell = (column: Column<T>, head: boolean) =>
    classes(column.kind === "action" ? "act" : head && column.kind !== "num" ? undefined : column.kind, gone.has(column.key) && "gone");

  return (
    <div ref={wrap} className={classes("table-wrap", stale && "stale")}>
      <table aria-label={label}>
        <thead>
          <tr>
            {picking && <th className="pick">{pickEvery(false)}</th>}
            {columns.map((column) => {
              const active = sort?.key === column.key;
              return (
                <th key={column.key} data-column={column.key} className={cell(column, true)} aria-sort={active ? (sort!.descending ? "descending" : "ascending") : undefined}>
                  {column.sort ? (
                    // The order is told by the header's aria-sort; the button only changes it.
                    <button type="button" className="sort" onClick={() => setSort({ key: column.key, descending: active ? !sort!.descending : largestFirst(column) })}>
                      {column.header}
                      <SortIcon descending={active ? sort!.descending : largestFirst(column)} />
                    </button>
                  ) : (
                    column.header
                  )}
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody>
          {sorted.map((row) => {
            const key = rowKey(row);
            const href = rowHref?.(row);
            const open = href !== undefined ? () => navigate(href) : undefined;
            return (
              // Not a tab stop: the link in the first cell is the way in from the keyboard.
              <tr key={key} className={classes(open && "clickable", key === selectedKey && "selected", picking && picked.has(key) && "picked")} onClick={open}>
                {picking && (
                  // A press beside the box must not open the row.
                  <td className="pick" onClick={(event) => event.stopPropagation()}>
                    {pickRow(row, key)}
                  </td>
                )}
                {columns.map((column, index) => (
                  <td key={column.key} className={cell(column, false)}>
                    {index === 0 && href !== undefined ? (
                      // The link opens the row itself; the row's own press would open it twice.
                      <Link className="row-link" to={href} onClick={(event) => event.stopPropagation()}>
                        {column.render(row)}
                      </Link>
                    ) : (
                      column.render(row)
                    )}
                  </td>
                ))}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
