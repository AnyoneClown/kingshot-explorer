import { type ReactNode, useMemo, useState } from "react";

import { LANG } from "../i18n";
import { SortIcon } from "./bits";

export interface Column<T> {
  key: string;
  header: string;
  /** "num" right-aligns, "wrap" lets long text break, "dim" mutes it. */
  kind?: "num" | "wrap" | "dim";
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
}

function compare(a: string | number | null, b: string | number | null): number {
  if (a === b) return 0;
  if (a === null) return 1;
  if (b === null) return -1;
  if (typeof a === "number" && typeof b === "number") return a - b;
  return String(a).localeCompare(String(b), LANG, { numeric: true, sensitivity: "base" });
}

export function Table<T>({ label, columns, rows, rowKey, onOpen, selectedKey, initialSort, stale }: Props<T>) {
  const [sort, setSort] = useState(initialSort);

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
            {columns.map((column) => {
              const active = sort?.key === column.key;
              return (
                <th
                  key={column.key}
                  className={column.kind === "num" ? "num" : undefined}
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
            const classes = [onOpen ? "clickable" : "", key === selectedKey ? "selected" : ""].filter(Boolean).join(" ");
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
                {columns.map((column) => (
                  <td key={column.key} className={column.kind}>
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
