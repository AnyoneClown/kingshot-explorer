// What the lists and their drawers say: to whom which button is offered, and in whose words.
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";

import { ReminderState } from "../src/components/domain";
import type { ReminderRow } from "../src/types";
import { me, overview, player, players, refuse, site } from "./site";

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
