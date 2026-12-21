import { expect, test, vi } from "vitest";

import { relative, townCenter } from "../src/format";

test("days are counted by the calendar", () => {
  vi.useFakeTimers({ now: new Date(2026, 11, 21, 10, 0) });
  const said = [
    new Date(2026, 11, 22, 22, 30), new Date(2026, 11, 23, 11, 0), new Date(2026, 11, 19, 23, 0), new Date(2026, 11, 21, 13, 0), new Date(2027, 1, 20),
  ].map((moment) => relative(moment.toISOString()));
  vi.useRealTimers();
  expect(said).toEqual(["tomorrow", "in 2 days", "2 days ago", "in 3 hours", "in 2 months"]);
});

test("a stored Town Center level is named as in the game", () => {
  expect(["28", "30", "32", "35", "55", "56", "TG5"].map(townCenter)).toEqual(["28", "30", "30-2", "TG1", "TG5", "TG5-1", "TG5"]);
});
