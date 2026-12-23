import { type RefObject, useLayoutEffect, useState } from "react";

/**
 * How wide a column of long text is counted as: it wraps, so its words don't tell. Less in a
 * narrow place, where the CSS lets it be narrower too (td.wrap).
 */
const wrapping = (room: number): number => (room > 860 ? 240 : 170);

interface Measured {
  key: string;
  kind?: string;
  gives?: number;
}

/**
 * Which columns have to give way for a table to fit its place: the ones that may (`gives`),
 * the highest number first, only as many as needed. The columns' own widths are read once for
 * the rows shown, all of them side by side for a moment before the page is painted; a wider or
 * narrower place (the window, a drawer beside the list) is then a matter of adding them up.
 */
export function useRoomFor(wrap: RefObject<HTMLElement | null>, columns: Measured[], rows: unknown): ReadonlySet<string> {
  const [gone, setGone] = useState<ReadonlySet<string>>(new Set());
  const leaving = columns.some((column) => column.gives !== undefined);

  useLayoutEffect(() => {
    const place = wrap.current;
    const table = place?.querySelector("table");
    if (!place || !table || !leaving) return;
    let widths = new Map<string, number>();
    let rest = 0;

    const measure = () => {
      place.toggleAttribute("data-measuring", true);
      widths = new Map();
      rest = 0;
      for (const head of table.querySelectorAll<HTMLElement>("thead th")) {
        const column = columns.find((candidate) => candidate.key === head.dataset.column);
        if (column) widths.set(column.key, head.offsetWidth);
        else rest += head.offsetWidth;
      }
      place.toggleAttribute("data-measuring", false);
    };
    const fit = () => {
      const next = new Set<string>();
      const width = (column: Measured): number => (column.kind === "wrap" ? wrapping(place.clientWidth) : (widths.get(column.key) ?? 0));
      let taken = columns.reduce((sum, column) => sum + width(column), rest);
      const first = columns.filter((column) => column.gives !== undefined).sort((a, b) => b.gives! - a.gives!);
      for (const column of first) {
        if (taken <= place.clientWidth) break;
        next.add(column.key);
        taken -= width(column);
      }
      setGone((before) => (before.size === next.size && [...next].every((key) => before.has(key)) ? before : next));
    };

    measure();
    fit();
    const resized = new ResizeObserver(fit);
    resized.observe(place);
    // The words are wider or narrower in the site's own typeface than in the one shown until it loads.
    let current = true;
    if (document.fonts?.status === "loading") {
      void document.fonts.ready.then(() => {
        if (!current) return;
        measure();
        fit();
      });
    }
    return () => {
      current = false;
      resized.disconnect();
    };
  }, [wrap, columns, rows, leaving]);

  return gone;
}
