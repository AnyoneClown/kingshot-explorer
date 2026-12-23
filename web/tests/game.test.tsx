// The pages about the game (KvK, rankings, calendar) and a server's setup: what they say.
import { screen, waitFor, within } from "@testing-library/react";
import { expect, test } from "vitest";

import { channel, me, overview, pause, player, refuse, site } from "./site";

const DAY = 86_400_000;
const inDays = (days: number) => new Date(Date.now() + days * DAY).toISOString();
const game = (data: object | null, more: object = {}) => ({ kingdom: 795, timeZone: "UTC", data, fetchedAt: inDays(0), refreshing: false, error: null, ...more });

const match = { season: 9, title: null, date: "2026-12-04", opponent: 801, side: "attacker", prep: "win", castle: "win", castleCaptured: true, prepPoints: 7e9, opponentPrepPoints: 5e9 };
const record = (details: object | null) => ({
  kingdom: 795, matchCount: 1, wins: 1, losses: 0, undecided: 0, winRate: 100, prepWins: 1, prepLosses: 0, prepWinRate: 100,
  attacks: 1, defenses: 0, castleCaptures: 1, defensesHeld: 0, currentStreak: "W1", history: [match], details,
});
/** A KvK against #812 whose preparation started `ago` days ago. */
const kvk = (ago: number, more: object = {}) => ({
  kingdom: 795, season: 10, opponent: 812, attackSide: 795, winner: null, prepStart: inDays(-ago), battleAt: inDays(5 - ago), battleEnd: inDays(5.25 - ago), endsAt: inDays(6 - ago),
  prep: {
    points: 3.05e9, opponentPoints: 3.23e9, leader: 812, margin: null,
    days: [
      { day: 1, points: 1.14e9, opponentPoints: 5.17e8, leader: 795 },
      { day: 2, points: 1.34e9, opponentPoints: 1.66e9, leader: 812 },
      { day: 3, points: 5.72e8, opponentPoints: 1.06e9, leader: 812 },
    ],
  },
  prepObservedAt: null, boards: {}, ...more,
});
const openKvk = (details: object | null) => site("/s/1/kvk", (path) => (path === "/me" ? me("member") : path.endsWith("/kvk") ? game(record(details)) : undefined));
const dayRows = async () => within(await screen.findByRole("table", { name: /preparation/i })).getAllByRole("row").slice(1).map((row) => row.textContent);

test("a KvK in preparation: the score between the kingdoms, and each day's result in a word", async () => {
  const { container } = openKvk(kvk(2.5));
  await screen.findByRole("heading", { name: "This KvK" });
  const board = container.querySelector(".kvk-board")!.textContent;
  expect(board).toMatch(/#795we attack.*3\.05B : 3\.23B.*Behind by 180M.*#812they defend/);
  screen.getByText(/^Preparation: day 3 of 5\. Castle battle on /);
  // The day still running is led, not won, and the total is not repeated under the scoreboard.
  expect(await dayRows()).toEqual(["1.14BDay 1won517M", "1.34BDay 2lost1.66B", "572MDay 3behind1.06B"]);
});

test("a KvK that is over: who won the castle, and the preparation's total above its days", async () => {
  const { container } = openKvk(kvk(7, { winner: 812 }));
  await screen.findByRole("heading", { name: "Last KvK" });
  expect(container.querySelector(".kvk-verdict")!.textContent).toBe("Lostthe castle battle");
  const rows = await dayRows();
  expect(rows[0]).toBe("3.05BPreparationlost3.23B");
  expect(rows[3]).toBe("572MDay 3lost1.06B");
});

test("without details of the newest KvK the scoreboard is made from the history", async () => {
  const { container } = openKvk(null);
  await screen.findByRole("heading", { name: "Last KvK" });
  expect(container.querySelector(".kvk-board")!.textContent).toBe("#795we attackedWontook their castle#801they defended");
  expect(await dayRows()).toEqual(["7BPreparationwon5B"]);
});

test("a ranking says where the visitor stands and never leaves a name blank", async () => {
  const names = ["First", "\u3164", "Third", "ملك الشمال", "Player1"];
  const entries = names.map((name, at) => ({ rank: at + 1, name, tag: "", value: (10 - at) * 1e8, text: `${10 - at}00M` }));
  const { container } = site("/s/1/rankings", (path) => {
    if (path === "/me") return me("member");
    if (path.includes("/leaderboard")) return game({ board: 3, name: "Personal Power", unit: "power", alliance: false, kingdom: 795, entries }, { boards: [{ type: 3, name: "Personal Power", alliance: false }] });
    if (path.includes("/players")) return { rows: [player(1)], total: 1, kingdoms: [], servers: [], server: null };
  });
  await waitFor(() => expect(container.querySelector(".where-you-stand")?.textContent).toBe("\u2068Player1\u2069 is 5th with 600M, 100M behind \u2068ملك الشمال\u2069."));
  screen.getByText("name unknown");
  screen.getByText("100M behind 2nd");
  // The name carries its own direction, so a long one is cut at its end.
  expect(screen.getByText("ملك الشمال", { selector: "bdi" })).toBeTruthy();
  screen.getByText("The game shows only 5 places in this ranking.");
});

test("the calendar says once whose clock it is on, and how many events end today", async () => {
  const midnight = new Date().setUTCHours(0, 0, 0, 0);
  const at = (days: number) => new Date(midnight + days * DAY).toISOString();
  const event = (title: string, category: string, end: number) => ({ key: title, slot: title, title, category, start: at(-1), end: at(end), main: true, estimated: false, battle: false, dayOnly: false });
  const events = [event("Bear Hunt", "ALLIANCE", 1), event("Hero Roulette", "SPECIAL", 1), event("Hall of Governors", "WAR", 3)];
  site("/s/1/calendar", (path) =>
    path === "/me" ? me() : path.endsWith("/calendar") ? game({ kingdom: 795, currentWeek: 1, includesNextWeek: false, kvk: null, transfer: null, events }, { timeZone: "Etc/GMT-2" }) : undefined,
  );
  await screen.findByText("3 events, 2 end today");
  screen.getByText(/^Kingdom 795\. Server time \(GMT\+2\); the game day starts at 00:00 UTC\./);
  expect(screen.getByRole("link", { name: "Set up event pings" }).getAttribute("href")).toBe("/s/1/reminders#event-pings");
  screen.getByText("Other");
});

test("a server's settings name each language in both tongues and keep the labels a screen reader needs", async () => {
  const languages = [
    { code: "en", name: "English", native: "English", flag: "E" },
    { code: "de", name: "German", native: "Deutsch", flag: "D" },
    { code: "zh-CN", name: "Chinese (Simplified)", native: "简体中文", flag: "C" },
  ];
  const settings = {
    kingdom: 795, giftCodeChannelId: null, calendarChannelId: null, updateNewsChannelId: null, updateNewsEnabled: true, translationLanguages: ["en"], timeZone: "UTC", managerRoleId: null, aiReplies: false,
    allianceNoticeAid: "5", allianceNoticeName: "[OLD] Small", allianceNoticeChannelId: null,
  };
  site("/s/1/settings", (path) => {
    if (path === "/me") return me();
    if (path.endsWith("/settings")) return { settings, canChangeManagerRole: true, channels: [channel("10", "general")], roles: [], languages, maxLanguages: 1, timeZones: ["UTC"] };
  });
  await screen.findByRole("checkbox", { name: "E English" });
  screen.getByRole("checkbox", { name: "D Deutsch, German" });
  screen.getByRole("checkbox", { name: "C 简体中文, Simplified Chinese" });
  screen.getByText("Untick one to choose another.");
  expect((screen.getByLabelText("Time zone") as HTMLInputElement).value).toBe("UTC");
  // An alliance without a channel posts nothing: this one stays said.
  screen.getByText("Choose a channel too: without one nothing is posted.");
});

test("a manager is told only what the bot can't post yet", async () => {
  const open = (setup: object) => site("/s/1", (path) => (path === "/me" ? me() : path.endsWith("/overview") ? { ...overview(), setup } : undefined));
  open({ kingdom: true, giftCodeChannel: false, calendarChannel: false });
  const note = await screen.findByText("The bot has nowhere to post code summaries and the event calendar.");
  expect(within(note.parentElement!).getByRole("link", { name: "Choose channels" }).getAttribute("href")).toBe("/s/1/settings");
});

test("event pings: a trap's time is explained on the server's clock, and a lost answer is not called a failure", async () => {
  const start = new Date(Date.now() + DAY).toISOString().slice(0, 10);
  const pings = {
    kingdom: 830, timeZone: "Etc/GMT-2", enabled: true, events: ["ev-a", "bear-trap-1"], channelId: "10", leadMinutes: 10, roleId: null, leadChoices: [5, 10], channels: [channel("10", "general")], roles: [], upcoming: [], refreshing: false,
    choices: [{ slot: "ev-a", title: "Event A", category: "SPECIAL", nextStart: null }], bearTraps: [{ trap: 1, nextStart: `${start}T23:00:00Z`, value: `${start} 23:00` }],
  };
  site("/s/1/reminders", (path, method) => {
    if (path === "/me") return me();
    if (path.endsWith("/calendar-pings")) return method === "GET" ? pings : { id: "7", kind: "calendar_pings.save", status: "failed", result: null, error: "timeout", message: "x", progress: null };
    if (path.includes("/reminders")) return { timeZone: "Etc/GMT-2", reminders: [], channels: [] };
    return refuse(404);
  });
  await screen.findByText(/01:00 server time \(GMT\+2\), then every two days\.$/);
  screen.getByRole("group", { name: "Other" });
  screen.getByRole("checkbox", { name: "Ping before Bear Trap 1" }).click();
  await pause(0);
  screen.getByRole("button", { name: "Save pings" }).click();
  await screen.findByText("The bot's answer didn't arrive");
  expect(screen.queryByText("The pings were not saved")).toBeNull();
});
