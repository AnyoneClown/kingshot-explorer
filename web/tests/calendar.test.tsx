// The transfer ahead on the Calendar page: the kingdom's group in it, as far as it is known.
import { cleanup, screen } from "@testing-library/react";
import { expect, test } from "vitest";

import { me, site } from "./site";

const soon = new Date(Date.now() + 11 * 86_400_000).toISOString();
const status = (kind: string, number: number) => ({ kind, phase: "countdown", phaseName: "Next", number, target: soon });
const known = { firstKingdom: 759, lastKingdom: 927, kingdomsExpected: false, powerLimit: 585e6, powerLimitExpected: true, place: 84, places: 169, leadingChance: null };

/** The two milestones of the page with this group in the copy; each as the text under its name. */
async function open(more: object): Promise<{ kvk: string; transfer: string; group: string[] }> {
  const data = { kingdom: 830, currentWeek: 1, includesNextWeek: true, kvk: status("kvk", 24), transfer: status("transfer", 10), events: [], ...more };
  const { container } = site("/s/1/calendar", (path) =>
    path === "/me" ? me("member") : path.endsWith("/calendar") ? { kingdom: 830, timeZone: "UTC", data, fetchedAt: new Date().toISOString(), refreshing: false, error: null } : undefined,
  );
  await screen.findByText("Transfer #10");
  const [kvk, transfer] = [...container.querySelectorAll(".cal-milestone")].map((part) => part.textContent!);
  return { kvk, transfer, group: [...container.querySelectorAll(".cal-group p")].map((line) => line.textContent!.replace(/\u00a0/g, " ")) };
}

test("the next transfer names the kingdoms, the power limit and the kingdom's place", async () => {
  const { kvk, transfer, group } = await open({ transferGroup: known });
  expect(group).toEqual(["Kingdoms 759 to 927. Power limit 585M (expected).", "Kingdom 830 is 84th of 169 by Transfer Score."]);
  // Under the countdown of the transfer, which stays, and not under the KvK's.
  expect(transfer).toMatch(/^Transfer #10starts in 11 days.*Kingdoms 759/);
  expect(kvk).not.toMatch(/Kingdoms/);
});

test("a kingdom with a forecast may be a Leading one, and what is not known is left out", async () => {
  expect((await open({ transferGroup: { ...known, place: 1, leadingChance: 0.95 } })).group[1]).toBe(
    "Kingdom 830 is 1st of 169 by Transfer Score. It may be a Leading kingdom (95% chance).",
  );
  cleanup();
  const newest = { ...known, firstKingdom: 2429, lastKingdom: null, kingdomsExpected: true, powerLimit: null, powerLimitExpected: false, place: null, places: null };
  expect((await open({ transferGroup: newest })).group).toEqual(["Kingdoms from 2429 on (expected)."]);
});

test("without a group, or in a copy saved before there was one, the countdown stands alone", async () => {
  const { transfer, group } = await open({});
  expect(group).toEqual([]);
  expect(transfer).toMatch(/^Transfer #10starts in 11 days/);
});
