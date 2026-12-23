import { type ReactNode, useMemo, useRef, useState } from "react";
import { Link, useNavigate } from "react-router";

import { LANG, t } from "../i18n";
import { SortIcon } from "./bits";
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
   * "hide": shown only on a wide screen. A phone has room for the name and two or three
   * columns; what it hides is better shown as a `.sub` line under the name (or left to the
   * row's own page). Put the columns that matter on a phone first: the first one stays in
   * view while the rest scroll sideways, and it must name the row.
   * "drop": a detail that also gives way on a laptop, or beside a drawer, before the table has
   * to scroll; what it says must be in the row's drawer.
   */
  narrow?: "hide" | "drop";
  render: (row: T) => ReactNode;
  /** Makes the column sortable in the browser by this value. */
  sort?: (row: T) => string | number | null;
}

interface Props<T> {
  label: string;
  columns: Column<T>[];
  rows: T[];
  rowKey: (row: T) => string;
  /**
   * Where a row leads (its drawer or page). The first column's content becomes a link there,
   * so a row is reached with Tab, opens with Enter and in a new tab with a middle click, and a
   * screen reader hears "link, <name>"; a press anywhere else in the row opens it too. The
   * first column must hold no link or button of its own then. Undefined: this row leads nowhere.
   */
  rowHref?: (row: T) => string | undefined;
  /** A press on the row that leads nowhere (no address): only for pointers, so prefer `rowHref`. */
  onOpen?: (row: T) => void;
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
}

function compare(a: string | number | null, b: string | number | null): number {
  if (a === b) return 0;
  if (a === null) return 1;
  if (b === null) return -1;
  if (typeof a === "number" && typeof b === "number") return a - b;
  return String(a).localeCompare(String(b), LANG, { numeric: true, sensitivity: "base" });
}

/** The cell's classes: its kind, "row-name" for the first column (it stays on a phone), and when it gives way. */
function cellClass<T>(column: Column<T>, first: boolean, head: boolean): string | undefined {
  const kind = column.kind === "action" ? "act" : head && column.kind !== "num" ? undefined : column.kind;
  return [kind, first && "row-name", column.narrow && "wide-only", column.narrow === "drop" && "roomy-only"].filter(Boolean).join(" ") || undefined;
}

export function Table<T>({ label, columns, rows, rowKey, rowHref, onOpen, selectedKey, initialSort, stale, picked, onPick, pickLabel, canPick }: Props<T>) {
  const navigate = useNavigate();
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
  useScrollEdges(wrap, columns);

  return (
    <div ref={wrap} className={stale ? "table-wrap stale" : "table-wrap"}>
      <table aria-label={label}>
        <thead>
          <tr>
            {picking && (
              <th className="pick">
                <Checkbox
                  hideLabel
                  label={t("Select all rows", "Вибрати всі рядки")}
                  checked={pickable.length > 0 && pickedHere === pickable.length}
                  indeterminate={pickedHere > 0 && pickedHere < pickable.length}
                  disabled={pickable.length === 0}
                  onChange={pickAll}
                />
              </th>
            )}
            {columns.map((column, index) => {
              const active = sort?.key === column.key;
              return (
                <th
                  key={column.key}
                  className={cellClass(column, index === 0, true)}
                  aria-sort={active ? (sort!.descending ? "descending" : "ascending") : undefined}
                >
                  {column.sort ? (
                    // The order is told by the header's aria-sort; the button only changes it.
                    <button
                      type="button"
                      className="sort"
                      onClick={() =>
                        setSort({ key: column.key, descending: active ? !sort!.descending : column.kind === "num" })
                      }
                    >
                      {column.header}
                      <SortIcon descending={active ? sort!.descending : column.kind === "num"} />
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
            const ticked = picking && picked.has(key);
            const href = rowHref?.(row);
            const open = href !== undefined ? () => navigate(href) : onOpen ? () => onOpen(row) : undefined;
            const classes = [open ? "clickable" : "", key === selectedKey ? "selected" : "", ticked ? "picked" : ""].filter(Boolean).join(" ");
            return (
              // Not a tab stop: the link in the first cell is the way in from the keyboard.
              <tr key={key} className={classes || undefined} onClick={open}>
                {picking && (
                  // A press beside the box must not open the row.
                  <td className="pick" onClick={(event) => event.stopPropagation()}>
                    {(!canPick || canPick(row)) && (
                      <Checkbox
                        hideLabel
                        label={pickLabel ? t(`Select ${pickLabel(row)}`, `Вибрати: ${pickLabel(row)}`) : t("Select row", "Вибрати рядок")}
                        checked={ticked}
                        onChange={(on) => pickOne(key, on)}
                      />
                    )}
                  </td>
                )}
                {columns.map((column, index) => (
                  <td key={column.key} className={cellClass(column, index === 0, false)}>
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
