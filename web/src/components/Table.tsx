import { type ReactNode, useMemo, useState } from "react";

import { LANG, t } from "../i18n";
import { SortIcon } from "./bits";
import { Checkbox } from "./ui";

export interface Column<T> {
  key: string;
  header: string;
  /**
   * "num" right-aligns, "wrap" lets long text break, "dim" mutes it. "action" is for the
   * column of buttons: it stays at the right edge while a wide table scrolls sideways.
   */
  kind?: "num" | "wrap" | "dim" | "action";
  render: (row: T) => ReactNode;
  /** Makes the column sortable in the browser by this value. */
  sort?: (row: T) => string | number | null;
}

interface Props<T> {
  label: string;
  columns: Column<T>[];
  rows: T[];
  rowKey: (row: T) => string;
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

export function Table<T>({ label, columns, rows, rowKey, onOpen, selectedKey, initialSort, stale, picked, onPick, pickLabel, canPick }: Props<T>) {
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

  return (
    <div className={stale ? "table-wrap stale" : "table-wrap"}>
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
            {columns.map((column) => {
              const active = sort?.key === column.key;
              return (
                <th
                  key={column.key}
                  className={column.kind === "num" ? "num" : column.kind === "action" ? "act" : undefined}
                  aria-sort={active ? (sort!.descending ? "descending" : "ascending") : undefined}
                >
                  {column.sort ? (
                    <button
                      type="button"
                      className="sort"
                      aria-pressed={active}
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
            const classes = [onOpen ? "clickable" : "", key === selectedKey ? "selected" : "", ticked ? "picked" : ""].filter(Boolean).join(" ");
            return (
              <tr
                key={key}
                className={classes || undefined}
                tabIndex={onOpen ? 0 : undefined}
                onClick={onOpen ? () => onOpen(row) : undefined}
                onKeyDown={
                  onOpen
                    ? (event) => {
                        if (event.key === "Enter" && event.target === event.currentTarget) onOpen(row);
                      }
                    : undefined
                }
              >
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
                {columns.map((column) => (
                  <td key={column.key} className={column.kind === "action" ? "act" : column.kind}>
                    {column.render(row)}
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
