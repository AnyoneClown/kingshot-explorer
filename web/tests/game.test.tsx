// The pages about the game (KvK, rankings, calendar) and a server's setup: what they say.
import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { expect, test } from "vitest";

import { asked, channel, me, overview, pause, player, refuse, site } from "./site";

const DAY = 86_400_000;
const inDays = (days: number) => new Date(Date.now() + days * DAY).toISOString();
const game = (data: object | null, more: object = {}) => ({ kingdom: 795, timeZone: "UTC", data, fetchedAt: inDays(0), refreshing: false, error: null, ...more });

const match = { season: 9, title: null, date: "2026-12-04", opponent: 801, side: "attacker", prep: "win", castle: "win", castleCaptured: true, prepPoints: 7e9, opponentPrepPoints: 5e9 };
const record = (details: object | null, more: object = {}) => ({
  kingdom: 795, matchCount: 1, wins: 1, losses: 0, undecided: 0, winRate: 100, prepWins: 1, prepLosses: 0, prepWinRate: 100,
  attacks: 1, defenses: 0, castleCaptures: 1, defensesHeld: 0, currentStreak: "W1", history: [match], details, ...more,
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
const openKvk = (details: object | null, more: object = {}, copy: object = {}) =>
  site("/s/1/kvk", (path) => (path === "/me" ? me("member") : path.endsWith("/kvk") ? game(record(details, more), copy) : undefined));
/** The KvK after it, its draw `days` days away. */
const forecast = (days: number) => ({ drawAt: inDays(days), prepStart: inDays(days + 1), battleAt: inDays(days + 6.4), lowest: 588, highest: 927, closest: [621, 699, 835, 673, 751] });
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

test("a castle that fell before the battle's time is up is a result, not a battle under way", async () => {
  const { container } = openKvk(kvk(5.1, { winner: 795 }));
  await screen.findByRole("heading", { name: "This KvK" });
  expect(container.querySelector(".kvk-verdict")!.textContent).toBe("Wonthe castle battle");
  expect(screen.queryByText(/castle battle ends on/)).toBeNull();
  cleanup();

  const running = openKvk(kvk(5.1));
  await screen.findByText(/^The castle battle ends on /);
  expect(running.container.querySelector(".kvk-verdict")!.textContent).toBe("Battleunder way");
});

test("points last read before a day ended are shown without saying who won it", async () => {
  const days = [
    { day: 1, points: 4.375e8, opponentPoints: 3.5e8, leader: null },
    { day: 2, points: 1e8, opponentPoints: 2e8, leader: null },
  ];
  openKvk(kvk(1.1, { prep: { points: 5.375e8, opponentPoints: 5.5e8, leader: 812, margin: null, days } }));
  // The day still running is only led.
  expect(await dayRows()).toEqual(["438MDay 1350M", "100MDay 2behind200M"]);
  cleanup();

  // The battle has begun, and the last reading is from before the preparation ended.
  openKvk(kvk(5.1, { prepObservedAt: inDays(-0.2), prep: { points: 5e8, opponentPoints: 4e8, leader: 795, margin: null, days: [{ day: 5, points: 5e8, opponentPoints: 4e8, leader: null }] } }));
  expect(await dayRows()).toEqual(["500MPreparation400M", "500MDay 5400M"]);
});

test("without details of the newest KvK the scoreboard is made from the history", async () => {
  const { container } = openKvk(null);
  await screen.findByRole("heading", { name: "Last KvK" });
  expect(container.querySelector(".kvk-board")!.textContent).toBe("#795we attackedWontook their castle#801they defended");
  expect(await dayRows()).toEqual(["7BPreparationwon5B"]);
});

test("a KvK the history lists before its castle battle is not called the last one", async () => {
  const listed = (days: number) => ({ season: 24, title: "KvK", date: inDays(days).slice(0, 10), opponent: 812, side: "defender", prep: "unknown", castle: "unknown", castleCaptured: false, prepPoints: null, opponentPrepPoints: null });
  for (const [days, heading, board] of [
    [3, "This KvK", "#795we defendNo result yetcastle battle#812they attack"],
    [0, "This KvK", "#795we defendNo result yetcastle battle#812they attack"],
    [-1, "Last KvK", "#795we defendedNo result yetcastle battle#812they attacked"],
  ] as const) {
    const { container } = openKvk(null, { history: [listed(days)] });
    await screen.findByRole("heading", { name: heading });
    expect(container.querySelector(".kvk-board")!.textContent).toBe(board);
    cleanup();
  }
});

/** The Rankings page over one ranking; `accounts` are the visitor's own. */
const openRankings = (address: string, ranking: object, accounts: object[] = []) =>
  site(address, (path) => {
    if (path === "/me") return me("member");
    if (path.includes("/leaderboard")) {
      const boards = [{ type: 3, name: "Personal Power", alliance: false }, { type: 1, name: "Alliance Power", alliance: true }];
      return game({ board: 3, name: "Personal Power", unit: "power", alliance: false, kingdom: 795, fetchedAt: inDays(-0.5), ...ranking }, { boards });
    }
    if (path.includes("/players")) return { rows: accounts, total: accounts.length, kingdoms: [], servers: [], server: null };
  });
const ranked = (names: string[], more: (at: number) => object = (at) => ({ playerId: String(1000 + at) })) =>
  names.map((name, at) => ({ rank: at + 1, name, tag: "", value: (10 - at) * 1e8, text: `${10 - at}00M`, ...more(at) }));

/** The comparison of #795 with #812 opened by its address. */
const compared = async (own: object, other: object, headToHead: object = { available: true, matches: [], winsA: 0, winsB: 0 }) => {
  const comparison = { kingdomA: record(null, own), kingdomB: record(null, { kingdom: 812, ...other }), advantages: { wins: 795 }, score: { "795": 8, "812": 0 }, headToHead };
  site("/s/1/kvk?vs=812", (path) =>
    path === "/me" ? me("member") : path.endsWith("/kvk/812") ? game(comparison) : path.endsWith("/kvk") ? game(record(null)) : undefined,
  );
  const table = (await screen.findByText("The dot marks the larger share won.")).nextElementSibling as HTMLElement;
  return within(table).getAllByRole("row").map((row) => [...row.children].map((one) => one.textContent));
};

test("two kingdoms are compared in the four rows of the bot's card, by the share won", async () => {
  const rows = await compared(
    { matchCount: 8, wins: 5, losses: 3, prepWins: 6, prepLosses: 2, castleCaptures: 3, attacks: 4, defensesHeld: 2, defenses: 4 },
    { matchCount: 6, wins: 2, losses: 4, prepWins: 3, prepLosses: 1, castleCaptures: 2, attacks: 2, defensesHeld: 0, defenses: 4 },
  );
  expect(rows).toEqual([
    ["Category", "#7958 KvKs", "#8126 KvKs"],
    ["Castle battles", "better: 5–3", "2–4"],
    // The same share, and more of them won: nobody leads.
    ["Preparation", "6–2", "3–1"],
    // Fewer castles, but every one it attacked.
    ["Castles captured", "3 of 4", "better: 2 of 2"],
    ["Castles defended", "better: 2 of 4", "0 of 4"],
  ]);
  // No count of categories led.
  expect(screen.queryByText("8 : 0")).toBeNull();
  screen.getByText("They have not met in KvK yet.");
});

test("what is not known of a kingdom does not count as lost", async () => {
  const rows = await compared(
    { matchCount: 1, wins: 1, losses: 0, prepWins: null, prepLosses: null, castleCaptures: 0, attacks: 0 },
    { matchCount: 0, wins: 0, losses: 0, castleCaptures: 1, attacks: 2 },
    { available: false, matches: [], winsA: 0, winsB: 0 },
  );
  expect(rows.slice(0, 4)).toEqual([["Category", "#7951 KvK", "#8120 KvKs"], ["Castle battles", "1–0", "0–0"], ["Preparation", "–", "1–0"], ["Castles captured", "0", "1 of 2"]]);
  screen.getByText("Their meetings could not be loaded.");
});

test("between two KvKs the page gives the dates of the next one and says that the draw decides", async () => {
  const next = { drawAt: "2099-12-27T00:00:00Z", prepStart: "2099-12-28T00:00:00Z", battleAt: "2100-01-02T10:00:00Z", lowest: 588, highest: 927, closest: [621, 699, 835, 673, 751] };
  const { container } = openKvk(kvk(15, { winner: 812 }), { forecast: next }, { timeZone: "Etc/GMT-2" });
  await screen.findByRole("heading", { name: "Next KvK" });
  // On the server's clock, which is named once; the visitor's own hour follows only when it differs.
  const facts = [...container.querySelectorAll(".kvk-next dl > div")].map((row) => row.textContent!.replace(/\(.*your time\)/, "").trim());
  expect(facts[0]).toMatch(/^DrawSun,? 27 Dec,? 02:00$/);
  expect(facts[1]).toMatch(/^Preparation startsMon,? 28 Dec,? 02:00$/);
  expect(facts[2]).toMatch(/^Castle battleSat,? 2 Jan,? 12:00$/);
  expect(facts[3]).toBe("Opponent from kingdoms#588 to #927");
  screen.getByText(/^The draw is expected .*Server time \(GMT\+2\)\.$/);
  const note = screen.getByText(/^The draw decides the opponent/).textContent!;
  expect(note).toContain("Closest to us in strength: #621, #699, #835, #673, #751.");
  expect(note).not.toMatch(/%|your opponent/);
  // The last KvK keeps its scoreboard, under it.
  const headings = screen.getAllByRole("heading", { level: 2 }).map((heading) => heading.textContent);
  expect(headings.slice(0, 2)).toEqual(["Next KvK", "Last KvK"]);
});

test("nothing is said of the next KvK once it is drawn, nor on a copy without a forecast", async () => {
  // The draw's time has passed, or the pair is known although the copy is older than the draw.
  for (const [details, more] of [[kvk(15), { forecast: forecast(-0.1) }], [kvk(-1), { forecast: forecast(1) }], [kvk(2), { forecast: forecast(1) }], [kvk(15), {}], [kvk(15), { forecast: null }]] as const) {
    const { container } = openKvk(details, more);
    await waitFor(() => expect(container.querySelector(".kvk-board")).toBeTruthy());
    expect(container.querySelector(".kvk-next")).toBeNull();
    cleanup();
  }
});

test("a day's top is said to be running only on its own day", async () => {
  const boards = { "1": { capturedAt: null, final: false, entries: [{ rank: 1, playerId: "1", kingdom: 795, score: 3e8 }] } };
  // The last top of a day is read some minutes after the day has ended.
  openKvk(kvk(1.02, { boards }));
  await screen.findByRole("heading", { name: "Top players, day 1" });
  cleanup();
  openKvk(kvk(0.5, { boards }));
  await screen.findByRole("heading", { name: "Top players, day 1 still running" });
});

test("a day's top names a player without a name by Governor ID and never by the internal number", async () => {
  const entries = [
    { rank: 1, playerId: "124110655", kingdom: 795, score: 3e8 },
    { rank: 2, uid: 30527435, kingdom: 795, score: 2e8 },
    { rank: 3, uid: 30527436, playerId: "124110656", kingdom: 812, score: 1e8, name: "gixx", tag: "KOR" },
  ];
  const { container } = openKvk(kvk(2.5, { boards: { "1": { capturedAt: null, final: true, entries } } }));
  await screen.findByRole("heading", { name: "Top players, day 1" });
  expect([...container.querySelectorAll(".kvk-top li")].map((row) => row.textContent)).toEqual(["1Player 124110655300M", "2No name200M", "3[KOR]gixx100M"]);
  expect(container.textContent).not.toContain("30527435");
  screen.getByText("Data: kingshot.net, Jeabslist.");
});

test("a ranking says where the visitor stands and never leaves a name blank", async () => {
  // The account was renamed in the game and moved here since it was added: its Governor ID finds it.
  const entries = ranked(["First", "\u3164", "Third", "ملك الشمال", "Renamed"], (at) => ({ playerId: at === 4 ? "1001" : String(2000 + at) }));
  const { container } = openRankings("/s/1/rankings", { entries }, [player(1), player(2, { name: "Third", kingdom: "795" })]);
  await waitFor(() => expect(container.querySelector(".where-you-stand")?.textContent).toBe("\u2068Renamed\u2069 is 5th with 600M, 100M behind \u2068ملك الشمال\u2069."));
  // A stranger with the name of another account of theirs is not taken for it.
  expect(container.querySelectorAll(".mine")).toHaveLength(1);
  screen.getByText("No name");
  screen.getByText("100M behind 2nd");
  // The name carries its own direction, so a long one is cut at its end.
  expect(screen.getByText("ملك الشمال", { selector: "bdi" })).toBeTruthy();
  screen.getByText("There are only 5 places in this ranking.");
});

test("a ranking says which kingdom it is of and how old the game's numbers are, not the copy", async () => {
  openRankings("/s/1/rankings", { entries: ranked(["First"]) });
  await screen.findByText("Kingdom 795.");
  screen.getByText("Updated 12 hours ago.");
});

test("a copy saved before Governor IDs were kept marks the visitor's accounts by name, in this kingdom only", async () => {
  const entries = ranked(["First", "Player1", "Player2"], () => ({}));
  const { container } = openRankings("/s/1/rankings", { entries, fetchedAt: undefined }, [player(1, { kingdom: "795" }), player(2, { kingdom: "801" })]);
  await waitFor(() => expect(container.querySelector(".where-you-stand")?.textContent).toMatch(/Player1\u2069 is 2nd/));
  expect(container.querySelectorAll(".mine")).toHaveLength(1);
});

test("old links to rankings that are gone open the kingdom's own", async () => {
  openRankings("/s/1/rankings?board=2&scope=all", { entries: ranked(["First"]) });
  await screen.findByText("First");
  expect(asked.filter(({ path }) => path.includes("/leaderboard")).map(({ path }) => path)).toEqual(["/servers/1/leaderboard?board=3"]);
  expect(screen.queryByText("All kingdoms")).toBeNull();
});

/** An event of two game days that began `first` days from today, read in its second hour. */
const eventOf = (key: string, name: string, first: number, more: object = {}) => {
  const start = new Date().setUTCHours(0, 0, 0, 0) + first * DAY;
  const at = (ms: number) => new Date(ms).toISOString();
  return { key, name, start: at(start), end: at(start + 2 * DAY), capturedAt: at(start + 3_600_000), final: false, top200: null, ownPlayersOnly: false, entries: ranked(["First", "Second", "", "Fourth"]), ...more };
};
/** The Rankings page with the rankings of events; `copy` changes the answer about them. */
const openEvents = (address: string, events: object[] | null, copy: object = {}) =>
  site(address, (path) => {
    const boards = [{ type: 3, name: "Personal Power", alliance: false }, { type: 1, name: "Alliance Power", alliance: true }];
    if (path === "/me") return me("member");
    if (path.endsWith("/event-boards")) return game(events && { kingdom: 795, events }, { boards, ...copy });
    if (path.includes("/leaderboard")) return game({ board: 3, name: "Personal Power", unit: "power", alliance: false, kingdom: 795, fetchedAt: inDays(-0.5), entries: ranked(["Strong"]) }, { boards });
    if (path.includes("/players")) return { rows: [player(2)], total: 1, kingdoms: [], servers: [], server: null };
  });
const menu = async () => (await screen.findByRole("combobox", { name: "Ranking" })) as HTMLSelectElement;
const facts = (container: HTMLElement) => container.querySelector(".event-facts")!.textContent!;

test("the events are a group of their own in the menu, and one is chosen like any ranking", async () => {
  const { container, router } = openEvents("/s/1/rankings", [eventOf("24-1", "Officer Project", 0, { top200: 94671 }), eventOf("24-0", "Officer Project", -4)]);
  await screen.findByRole("group", { name: "Events" });
  const select = await menu();
  expect(select.selectedOptions[0].textContent).toBe("Personal Power");
  const [now, before] = within(screen.getByRole("group", { name: "Events" })).getAllByRole("option");
  // The same event twice: its days tell the runs apart.
  expect(now.textContent).toMatch(/^Officer Project, \d/);
  expect(before.textContent).not.toBe(now.textContent);
  expect(within(screen.getByRole("group", { name: "Kingdom rankings" })).getAllByRole("option").map((option) => option.textContent)).toEqual(["Personal Power", "Alliance Power"]);

  fireEvent.change(select, { target: { value: (now as HTMLOptionElement).value } });
  await screen.findByRole("heading", { name: "Officer Project, kingdom 795" });
  expect(router.state.location.search).toBe("?event=24-1");
  expect(facts(container)).toMatch(/^As of .* server time \(UTC\)\. The event runs until .*\. Score needed for the top 200: 94,671\.$/);
  // The visitor's account is found by its Governor ID, though its name here is empty.
  await waitFor(() => expect(container.querySelector(".where-you-stand")?.textContent).toBe("Your account is 3rd with 800M, 100M behind \u2068Second\u2069."));
  expect(container.querySelectorAll(".mine")).toHaveLength(1);
  screen.getByText("No name");
  screen.getByRole("columnheader", { name: "Points" });
  // Every event came with one answer.
  expect(asked.filter(({ path }) => path.endsWith("/event-boards"))).toHaveLength(1);

  fireEvent.change(select, { target: { value: "3" } });
  await screen.findByText("Strong");
  expect(router.state.location.search).toBe("?board=3");
  expect(container.querySelector(".event-facts")).toBeNull();
});

test("an event's places are called final only when they were read after its end", async () => {
  const say = async (event: object) => {
    const { container } = openEvents("/s/1/rankings?event=24-1", [event]);
    await waitFor(() => expect(container.querySelector(".event-facts")).toBeTruthy());
    const text = facts(container);
    cleanup();
    return text;
  };
  expect(await say(eventOf("24-1", "Armament Competition", -3))).toMatch(/^As of .*\. The event ended .*\. The final places may differ\.$/);
  expect(await say(eventOf("24-1", "Strongest Governor", -3, { final: true }))).toMatch(/^Final results\. The event ended .* server time \(UTC\)\.$/);
  expect(await say(eventOf("24-1", "Fishing Tournament", 0, { ownPlayersOnly: true }))).toContain("The game ranks several kingdoms together here. These are the players of kingdom 795 and their places among themselves.");
  expect(await say(eventOf("24-1", "Officer Project", 0, { capturedAt: null }))).toMatch(/^The event runs until .* server time \(UTC\)\.$/);
});

test("a link to an event opens it without the ranking of power being asked for", async () => {
  openEvents("/s/1/rankings?event=24-1", [eventOf("24-1", "Officer Project", 0)]);
  await screen.findByRole("heading", { name: "Officer Project, kingdom 795" });
  expect((await menu()).selectedOptions[0].textContent).toMatch(/^Officer Project, /);
  expect(asked.some(({ path }) => path.includes("/leaderboard"))).toBe(false);
});

test("a link to an event that is gone says so and keeps the menu", async () => {
  openEvents("/s/1/rankings?event=24-9", [eventOf("24-1", "Officer Project", 0)]);
  await screen.findByText("This event's ranking is not here");
  const select = await menu();
  expect(select.selectedOptions[0].textContent).toBe("Event ranking");
  fireEvent.change(select, { target: { value: "3" } });
  await screen.findByText("Strong");
  expect(within(select).queryByRole("option", { name: "Event ranking" })).toBeNull();
});

test("without events, or while they can't be had, the page is the rankings alone", async () => {
  for (const [events, copy] of [[[], {}], [null, { error: "unavailable", fetchedAt: null }], [null, { refreshing: true, fetchedAt: null }]] as const) {
    openEvents("/s/1/rankings", events && [...events], copy);
    await screen.findByText("Strong");
    await waitFor(() => expect(asked.some(({ path }) => path.endsWith("/event-boards"))).toBe(true));
    await pause(0);
    expect(within(await menu()).queryByRole("group")).toBeNull();
    expect(screen.queryByText(/didn't answer|fetching/)).toBeNull();
    cleanup();
  }
  // Asked for by its link, an event says why it is not there.
  openEvents("/s/1/rankings?event=24-1", null, { error: "unavailable", fetchedAt: null });
  await screen.findByText("The game didn't answer");
});

test("rankings of a server without a kingdom say how to get them", async () => {
  site("/s/1/rankings", (path) => (path === "/me" ? me() : path.includes("/leaderboard") ? game(null, { kingdom: null, fetchedAt: null, boards: [] }) : undefined));
  await screen.findByText("This server has no kingdom yet");
  expect(screen.getByRole("link", { name: "Set the kingdom" }).getAttribute("href")).toBe("/s/1/settings");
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
    allianceNoticeAid: "5", allianceNoticeName: "[OLD] Small", allianceNoticeChannelId: null, kvkPostChannelId: null, translationSkipChannelIds: [],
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
    kingdom: 830, timeZone: "Etc/GMT-2", enabled: true, events: ["ev-a", "bear-trap-1"], channelId: "10", leadMinutes: 10, roleId: null, nobody: false, pings: ["@everyone"], leadChoices: [5, 10], channels: [channel("10", "general")], roles: [], upcoming: [], refreshing: false,
    choices: [{ slot: "ev-a", title: "Event A", category: "SPECIAL", nextStart: null }], bearTraps: [{ trap: 1, nextStart: `${start}T23:00:00Z`, value: `${start} 23:00` }],
  };
  site("/s/1/reminders", (path, method) => {
    if (path === "/me") return me();
    if (path.endsWith("/calendar-pings")) return method === "GET" ? pings : { id: "7", kind: "calendar_pings.save", status: "failed", result: null, error: "timeout", message: "x", progress: null };
    if (path.includes("/reminders")) return { timeZone: "Etc/GMT-2", reminders: [], channels: [], roles: [] };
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
