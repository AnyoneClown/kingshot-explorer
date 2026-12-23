// What the lists and their drawers say: to whom which button is offered, and in whose words.
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";

import { ReminderState } from "../src/components/domain";
import { marks } from "../src/pages/PlayerHistory";
import type { ReminderRow } from "../src/types";
import { asked, me, overview, player, players, refuse, site } from "./site";

const attempt = (more: object) => ({
  id: "1", code: "ABC", playerId: "1001", playerName: "Player1", userId: null, guildId: null, success: false,
  outcome: "failed", errorCode: null, message: null, createdAt: "2026-12-01T00:00:00Z", ...more,
});

/** Whether the window is a phone's: jsdom has no layout, so matchMedia says it. */
const media = (phone: boolean) =>
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: phone && query.includes("max-width"), media: query, addEventListener() {}, removeEventListener() {} }));

afterEach(() => media(false));

/** A member's server where `owned` of their 3 accounts are used. */
const member = (owned: number) => (path: string) => {
  if (path === "/me") return { ...me("member"), limits: { maxOwned: 3, serverLimit: 100 } };
  if (path.endsWith("/overview")) {
    const server = overview("member");
    return { ...server, limits: { maxOwned: 3, serverLimit: 100 }, totals: { ...server.totals, myOwned: owned } };
  }
  if (path.includes("/players")) return { ...players(path, 2), server: { id: "1", name: "One", icon: null, role: "member" } };
};

test("a member at their limit reads what to do instead of a button that would refuse", async () => {
  site("/s/1/players", member(3));
  await screen.findByText(/You have 3 of 3 accounts\. Remove one to add another\./);
  expect(screen.getByRole("link", { name: "Show my accounts" }).getAttribute("href")).toBe("/me/players");
  expect(screen.queryByRole("button", { name: "Add accounts" })).toBeNull();
});

test("a member with room left is offered to add accounts", async () => {
  site("/s/1/players", member(1));
  await screen.findByText(/Your accounts in total: 1 of 3\./);
  expect(screen.getByRole("button", { name: "Add accounts" })).toBeTruthy();
});

test("someone in no server with nothing added reads what the bot does over one button", async () => {
  const { container } = site("/me/players", (path) => {
    if (path === "/me") return { ...me("member"), servers: [] };
    if (path.includes("/players")) return players(path, 0);
  });
  await screen.findByText("You haven't added an account yet");
  expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("The bot redeems every KingShot gift code for you");
  expect([...container.querySelectorAll("main .button")].map((button) => button.textContent)).toEqual(["Add my account"]);
});

test("when the sign-up is closed, My accounts says why there is no button", async () => {
  const closed = { ...me("member").publicSignup, open: false, canAdd: false };
  const address = (visitor: object) => (path: string) => {
    if (path === "/me") return { ...me("member"), ...visitor };
    if (path.endsWith("/overview")) return overview("member");
    if (path.includes("/players")) return players(path, 0);
  };
  site("/me/players", address({ limits: { maxOwned: 3, serverLimit: 100 }, publicSignup: { ...closed, owned: 3 } }));
  await screen.findByText(/You have 3 of 3 accounts/);
  cleanup();
  site("/me/players", address({ limits: { maxOwned: 0, serverLimit: 100 }, publicSignup: closed }));
  await screen.findByText(/managers add accounts here/);
  cleanup();
  site("/me/players", address({ servers: [], publicSignup: closed }));
  await screen.findByText(/join a Discord server that has the bot/);
  expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("My accounts");
});

test("an overview lists the codes that work and says how many more there are", async () => {
  const code = (name: string, more: object = {}) => ({
    code: name, discoveredAt: "2026-12-01T00:00:00Z", expiresAt: null, status: "completed", completedAt: null, ok: 1, already: 0, failed: 0, players: 1, attempts: 1, ...more,
  });
  const recentCodes = [code("OVER", { expiresAt: "2026-12-02T00:00:00Z" }), ...["A1", "B2", "C3", "D4", "E5"].map((name) => code(name))];
  site("/s/1", (path) => {
    if (path === "/me") return me();
    if (path.endsWith("/overview")) return { ...overview(), totals: { ...overview().totals, codesActive: 7 }, recentCodes };
  });
  await screen.findByText("A1");
  expect(screen.queryByText("OVER")).toBeNull();
  expect(screen.queryByText("E5")).toBeNull();
  expect(screen.getByRole("link", { name: "3 more working codes" }).getAttribute("href")).toBe("/s/1/codes");
});

test("a player's drawer has the ID once, the codes switch first, and the UID for the bot's owners only", async () => {
  for (const role of ["manager", "owner"] as const) {
    const { container } = site("/s/1/players/1001", (path) => {
      if (path === "/me") return me(role);
      if (path.endsWith("/overview")) return overview(role);
      if (path.endsWith("/players/1001")) return { player: player(1, { playerUid: "777" }), ok: 1, already: 0, failed: 0, redemptions: [] };
      if (path.includes("/players")) return players(path, 1);
    });
    await waitFor(() => expect(container.querySelector(".drawer .props")).not.toBeNull());
    const drawer = container.querySelector<HTMLElement>(".drawer")!;
    expect(within(drawer).getAllByText("1001")).toHaveLength(1);
    expect(within(drawer).queryByText("UID") !== null).toBe(role === "owner");
    const codes = within(drawer).getByRole("switch", { name: "Redeem gift codes" });
    const remove = within(drawer).getByRole("button", { name: "Remove from the list" });
    expect(codes.compareDocumentPosition(remove) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    cleanup();
  }
});

// --- an account over time, in the drawer ---------------------------------------------------

const daysAgo = (days: number) => new Date(Date.now() - days * 86_400_000).toISOString();
const over90Days = (more: object = {}) => ({
  since: daysAgo(90), until: daysAgo(0),
  readings: [{ at: daysAgo(80), power: 780e6, kills: null }, { at: daysAgo(33), power: 806.9e6, kills: 151.38e6 }, { at: daysAgo(1), power: 821.1e6, kills: 157.38e6 }],
  powerChange: { by: 14.2e6, days: 32 }, killsChange: { by: 6e6, days: 32 },
  preparations: [
    { season: 24, battleDay: "2026-12-05", kingdom: 830, opponent: 914, points: 6243680, atLeast: true, rank: null },
    { season: 23, battleDay: "2026-11-07", kingdom: 830, opponent: 782, points: 74268594, atLeast: false, rank: 1 },
    { season: 22, battleDay: null, kingdom: 650, opponent: null, points: 61268594, atLeast: false, rank: 12 },
  ],
  ...more,
});
const copy = (data: object | null, more: object = {}) => ({ kingdom: 830, timeZone: "UTC", data, fetchedAt: daysAgo(0), refreshing: false, error: null, ...more });
/** The drawer of Player1 at `address`, whose history is answered with `answer`. */
const drawerWith = (address: string, answer: unknown, more: object = {}) =>
  site(address, (path) => {
    if (path === "/me") return me("member");
    if (path.endsWith("/overview")) return overview("member");
    if (path.endsWith("/history")) return answer;
    if (path.endsWith("/players/1001")) return { player: player(1, more), ok: 1, already: 0, failed: 0, redemptions: [] };
    if (path.includes("/players")) return players(path, 1);
  });
const openHistory = async () => {
  fireEvent.click(await screen.findByRole("button", { name: "Show history" }));
  return screen.getByRole("region", { name: "Power, kills and KvK" });
};
const historyAsked = () => asked.filter((request) => request.path.endsWith("/history")).map((request) => request.path);

test("a player's history is asked for with a button and told in plain facts", async () => {
  const { container } = drawerWith("/s/1/players/1001", copy(over90Days()));
  await screen.findByRole("button", { name: "Show history" });
  expect(historyAsked()).toEqual([]);
  const section = await openHistory();
  await within(section).findByText("Up 14.2M in 32 days.");
  expect(historyAsked()).toEqual(["/servers/1/players/1001/history"]);
  within(section).getByText("821.1M", { selector: "strong" });
  within(section).getByText("Up 6M in 32 days.");
  expect([...section.querySelectorAll(".mini .line")].map((line) => line.textContent)).toEqual([
    "At least 6.24M points5 Dec", "74.3M points, 1st in the kingdom7 Nov", "61.3M points, 12th in kingdom #650",
  ]);
  within(section).getByText("against #782");
  // The API's own number of a KvK is not the one kingshot.net and /kvk use.
  expect(section.textContent).not.toMatch(/KvK 2\d|#2[234]\b/);
  // After what can be done to the account, before its codes.
  const remove = screen.getByRole("button", { name: "Remove from the list" });
  expect(remove.compareDocumentPosition(section) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(section.compareDocumentPosition(screen.getByRole("heading", { name: "Latest redemptions" })) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(container.querySelector(".drawer h3")).toBe(document.activeElement);
});

test("the line stands on a true time axis, and an unknown number is left out of it", async () => {
  drawerWith("/s/1/players/1001", copy(over90Days()));
  const section = await openHistory();
  const power = await within(section).findByRole("img", { name: "Power over the last 90 days: between 780M and 821.1M." });
  const across = power.querySelector("polyline")!.getAttribute("points")!.split(" ").map((point) => Math.round(Number(point.split(",")[0])));
  // 80, 33 and 1 days ago of 90: not three points an equal way apart.
  expect(across).toEqual([11, 63, 99]);
  const kills = within(section).getByRole("img", { name: /^Kills over/ });
  expect(kills.querySelector("polyline")!.getAttribute("points")!.split(" ")).toHaveLength(2);
  const rows = within(section).getByRole("table", { hidden: true }).querySelectorAll("tbody tr");
  expect(rows).toHaveLength(3);
  expect(rows[2].textContent).toMatch(/780Munknown$/);
});

test("the drawer keeps everything else when there is no history to show", async () => {
  const says = async (answer: unknown, words: string | RegExp) => {
    drawerWith("/s/1/players/1001", answer);
    const section = await openHistory();
    await within(section).findByText(words);
    screen.getByRole("switch", { name: "Redeem gift codes" });
    screen.getByRole("heading", { name: "Latest redemptions" });
    cleanup();
  };
  await says(copy(null, { error: "empty" }), "Nothing is stored about this player for the last 90 days.");
  await says(copy(null, { error: "unavailable" }), /The game's data service didn't answer\./);
  await says(copy(null, { refreshing: true }), "The bot is fetching it from the game…");
  await says(refuse(500), /Something went wrong on the site\./);
  await says(copy(over90Days({ readings: [], powerChange: null, killsChange: null })), "No power or kills are stored for the last 90 days.");
  await says(copy(over90Days({ preparations: [] })), "None are stored.");
  // One reading makes no line.
  await says(copy(over90Days({ readings: [{ at: daysAgo(19), power: 5e6, kills: null }], powerChange: null, killsChange: null })), "5M");
});

test("among My accounts the history comes from the account's own server, where the visitor can open it", async () => {
  drawerWith("/me/players/1001", copy(over90Days()));
  await openHistory();
  await waitFor(() => expect(historyAsked()).toEqual(["/servers/1/players/1001/history"]));
  for (const serverId of ["2", null]) {
    cleanup();
    drawerWith("/me/players/1001", copy(over90Days()), { serverId });
    await screen.findByRole("heading", { name: "Latest redemptions" });
    expect(screen.queryByRole("button", { name: "Show history" })).toBeNull();
  }
});

test("the lines across a plot stand at round numbers around its values", () => {
  expect(marks([780e6, 806.9e6, 821.1e6])).toEqual([780e6, 800e6, 820e6, 840e6]);
  expect(marks([602.8e6, 821.1e6])).toEqual([600e6, 700e6, 800e6, 900e6]);
  expect(marks([100e6])).toEqual([99e6, 100e6, 101e6]);
  // Never closer than what two decimals can tell apart.
  expect(marks([157_381_000, 157_383_000])).toEqual([157.38e6, 157.39e6]);
});

test("the game's own words show only for a failure the site has no words for", async () => {
  site("/s/1/redemptions", (path) => {
    if (path === "/me") return me();
    if (path.endsWith("/overview")) return overview();
    if (path.includes("/redemptions")) {
      return {
        rows: [
          attempt({ id: "1", success: true, outcome: "ok", message: "SUCCESS" }),
          attempt({ id: "2", errorCode: "TIMEOUT_RETRY", message: "TIMEOUT RETRY." }),
          attempt({ id: "3", errorCode: "40099", message: "STRANGE ANSWER" }),
        ],
        total: 3, errorCodes: [], codes: [],
      };
    }
  });
  await screen.findByText("STRANGE ANSWER");
  expect(screen.queryByText("SUCCESS")).toBeNull();
  expect(screen.queryByText("TIMEOUT RETRY.")).toBeNull();
  expect(screen.getByText("Redeemed", { selector: ".tag" })).toBeTruthy();
});

test("a phone says in words how many accounts a code reached", async () => {
  media(true);
  const code = (name: string, ok: number, already: number, failed: number) => ({
    code: name, discoveredAt: "2026-12-01T00:00:00Z", expiresAt: null, status: "completed", completedAt: null, ok, already, failed, players: ok + already + failed, attempts: 1,
  });
  site("/s/1/codes", (path) => {
    if (path === "/me") return me();
    if (path.endsWith("/overview")) return overview();
    if (path.endsWith("/codes")) return [code("SOME", 70, 8, 8), code("EVERY", 80, 6, 0), code("NONE", 0, 0, 0)];
  });
  expect(await screen.findByText("78 have it, 8 don't")).toBeTruthy();
  expect(screen.getByText("all 86 have it")).toBeTruthy();
});

test("a name nobody can see is told as such", async () => {
  site("/s/1/players", (path) => {
    if (path === "/me") return me();
    if (path.endsWith("/overview")) return overview();
    if (path.includes("/players")) return { ...players(path, 1), rows: [player(1, { name: "\u3164" })] };
  });
  expect(await screen.findByText("No name")).toBeTruthy();
});

test("a reminder's state is told by what happened to it", () => {
  const row = {
    id: "1", guildId: "1", channelId: "2", channelName: "news", reminderTime: "2026-12-01T00:00:00Z", roles: [], message: "x", repeatEveryDays: null,
    isActive: true, createdBy: null, createdByName: null, lastSentAt: null, lastError: null, createdAt: "2026-12-01T00:00:00Z", fromCalendar: false, events: [],
  } satisfies ReminderRow;
  const said = (more: Partial<ReminderRow>) => {
    const { container, unmount } = render(<ReminderState reminder={{ ...row, ...more }} />);
    const text = container.textContent;
    unmount();
    return text;
  };
  expect(said({})).toBe("Scheduled");
  expect(said({ lastError: "Missing Permissions" })).toBe("Error");
  expect(said({ isActive: false, lastSentAt: "2026-12-01T00:00:00Z" })).toBe("Sent");
  expect(said({ isActive: false, lastError: "Missing Permissions" })).toBe("Not sent");
  expect(said({ isActive: false })).toBe("Cancelled");
});

test("the keyboard reaches the bar before the menu, and can skip both", async () => {
  const { container, router } = site("/s/1/players", (path) => {
    if (path === "/me") return me();
    if (path.endsWith("/overview")) return overview();
    if (path.includes("/players")) return players(path, 1);
    return refuse(404);
  });
  await screen.findByText("Player1");
  const [first] = container.querySelectorAll<HTMLElement>("a, button");
  expect(first.textContent).toBe("Skip the menu");
  const bar = container.querySelector(".bar")!;
  expect(bar.compareDocumentPosition(container.querySelector(".rail")!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  fireEvent.click(first);
  expect(document.activeElement).toBe(screen.getByRole("heading", { level: 1 }));
  expect(router.state.location.hash).toBe("");
});
