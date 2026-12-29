// The dialogs that hand work to the bot: adding accounts, importing an alliance, reminders.
import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { expect, test } from "vitest";

import { asked, channel, me, overview, pause, players, refuse, site } from "./site";

let jobs = 0;
const job = (result: object | null, more: object = {}) => ({
  id: String(++jobs), kind: "x", status: "done", result, error: null, message: null, progress: null,
  createdAt: "2026-12-01T00:00:00Z", startedAt: null, finishedAt: null, ...more,
});
const dialog = () => document.querySelector<HTMLElement>("dialog[open]")!;
const press = (name: string) => fireEvent.click(within(dialog()).getByRole("button", { name }));
/** The answers of a result in their order: whose each is, and what the bot said. */
const lines = () => [...dialog().querySelectorAll(".outcome > li")].map((line) => [line.firstElementChild!.textContent, line.querySelector(".tag")!.textContent]);

test("the result of adding is one list, what needs doing first, and only the rest is tried again", async () => {
  const added = (number: number) => ({ playerId: String(number), name: `Player${number}`, kingdom: "830" });
  site("/s/1/players?add=1", (path, method) => {
    if (path === "/me") return me();
    if (path.endsWith("/overview")) return overview();
    if (path.endsWith("/players") && method === "POST")
      return job({
        added: [added(1001)], alreadyHere: ["1002"], alreadyElsewhere: ["1003"], overLimit: [], overServerLimit: [], notFound: ["1004"], unchecked: ["1005", "1006"], invalid: [], ignored: [],
        ownedAfter: null, maxOwned: null, serverLimit: 100, selfRegistrationOff: false, catchingUp: false,
      });
    if (path.includes("/players")) return players(path, 1);
  });
  fireEvent.change(await screen.findByLabelText("Governor ID (player ID)"), { target: { value: "1001 1002\n1003,1004 1005 1006 hello" } });
  within(dialog()).getByText("Not an ID, will be skipped: hello");
  press("Add 6");
  await screen.findByRole("heading", { name: "1 of 6 accounts added" });
  expect(asked.find((request) => request.method === "POST")?.body).toMatchObject({ playerIds: ["1001", "1002", "1003", "1004", "1005", "1006"] });
  expect(lines()).toEqual([
    ["1004", "Not found in the game"],
    ["1005, 1006", "Not checked"],
    ["1003", "On another list"],
    ["Player1001ID 1001, kingdom 830", "Added"],
    ["1002", "Already on the list"],
  ]);
  within(dialog()).getByText("The bot will redeem new codes automatically.");
  press("Try the other 2");
  expect((screen.getByLabelText("Governor ID (player ID)") as HTMLTextAreaElement).value.split(/\s+/)).toEqual(["1005", "1006"]);
});

test("a member at their limit gets no form to fill, only the way to their accounts", async () => {
  site("/s/1/players?add=1", (path) => {
    if (path === "/me") return me("member");
    if (path.endsWith("/overview")) return { ...overview("member"), totals: { ...overview("member").totals, myOwned: 6 } };
    if (path.includes("/players")) return players(path, 1);
  });
  await waitFor(() => expect(within(dialog()).getByText(/You have 6 accounts; the limit is 5\. Remove at least 2/)).toBeTruthy());
  expect(within(dialog()).getByRole("link", { name: "Show my accounts" }).getAttribute("href")).toBe("/me/players");
  expect(within(dialog()).queryByRole("textbox")).toBeNull();
  expect([...dialog().querySelectorAll(".modal-foot button")].map((button) => button.textContent)).toEqual(["Close"]);
});

/**
 * A manager's server of kingdom 830 with `alliances`; other kingdoms have none. The site keeps a
 * visitor's long jobs in the tab, so each test is another visitor.
 */
const importing = (alliances: object[], result: object | null = null, visitor = String(++jobs)) => (path: string, method: string, body: any) => {
  if (path === "/me") return { ...me(), id: visitor };
  if (path.endsWith("/overview")) return overview();
  if (path.endsWith("/settings")) return { settings: { kingdom: 830 }, channels: [], roles: [], languages: [], timeZones: [] };
  if (path.endsWith("/alliances/lookup")) return job({ kingdom: body.kingdom, alliances: body.kingdom === 830 ? alliances : [] });
  if (path.endsWith("/alliances/import")) return result ? job(result) : refuse(503);
  if (path.includes("/players")) return players(path, 1);
};
const alliance = (aid: string, tag: string, name: string) => ({ aid, tag, name, power: 9e9, rank: 1, memberCount: 90, label: "" });
const lookups = () => asked.filter((request) => request.path.endsWith("/alliances/lookup")).map((request) => (request.body as { kingdom: number }).kingdom);

test("the import opens on the server's own kingdom, once, and only a visible alliance can be imported", async () => {
  site("/s/1/players?import=1", importing([alliance("5", "FKA", "Fallen Kingdom"), alliance("6", "BHU", "Bear Hunters")]));
  fireEvent.click(await screen.findByRole("radio", { name: /Fallen Kingdom/ }));
  within(dialog()).getByRole("button", { name: "Import [FKA]" });
  // The search hides the chosen one: the button must not import what is out of sight.
  fireEvent.change(screen.getByRole("searchbox", { name: "Find an alliance" }), { target: { value: "bear" } });
  expect((within(dialog()).getByRole("button", { name: "Choose an alliance" }) as HTMLButtonElement).disabled).toBe(true);
  // A whole tag that is not in the list can be asked for.
  fireEvent.change(screen.getByRole("searchbox", { name: "Find an alliance" }), { target: { value: "abc" } });
  // As it was typed: ABC would be another alliance.
  fireEvent.click(screen.getByRole("radio", { name: /abc/ }));
  press("Import [abc]");
  await waitFor(() => expect(asked.find((request) => request.path.endsWith("/alliances/import"))?.body).toMatchObject({ kingdom: 830, alliance: "abc" }));

  press("Another kingdom");
  const kingdom = screen.getByRole("textbox", { name: "Kingdom" });
  await pause(30);
  expect(lookups()).toEqual([830]);
  // What is said about one number goes when another is typed.
  fireEvent.change(kingdom, { target: { value: "831" } });
  press("Show the alliances");
  await waitFor(() => expect(within(dialog()).getByRole("textbox", { name: "Kingdom" }).getAttribute("aria-invalid")).toBe("true"));
  fireEvent.change(screen.getByRole("textbox", { name: "Kingdom" }), { target: { value: "832" } });
  expect(screen.getByRole("textbox", { name: "Kingdom" }).getAttribute("aria-invalid")).not.toBe("true");
  expect(lookups()).toEqual([830, 831]);
});

test("alliances whose tags differ in case are told apart, and one without a name is asked for by its ID", async () => {
  site("/s/1/players?import=1", importing([alliance("83900004", "KOR", "Serendipity"), alliance("83900031", "Kor", "Small Folk")]));
  await screen.findByRole("radio", { name: /Serendipity/ });
  const search = (value: string) => fireEvent.change(screen.getByRole("searchbox", { name: "Find an alliance" }), { target: { value } });
  // Both are shown for any case. A third one is not offered: the bot would take one of these for it.
  search("kor");
  expect(screen.getAllByRole("radio")).toHaveLength(2);
  fireEvent.click(screen.getByRole("radio", { name: /Small Folk/ }));
  within(dialog()).getByRole("button", { name: "Import [Kor]" });
  // An ID on the list finds its alliance; one that is not there can be sent.
  search("83900004");
  expect(screen.getAllByRole("radio").map((radio) => radio.closest("label")!.textContent)).toEqual([expect.stringContaining("Serendipity")]);
  search("83900155");
  fireEvent.click(screen.getByRole("radio", { name: /Alliance 83900155: not in the list/ }));
  press("Import the alliance");
  await waitFor(() => expect(asked.find((request) => request.path.endsWith("/alliances/import"))?.body).toMatchObject({ kingdom: 830, alliance: "83900155" }));
});

test("in a kingdom nobody was read in, the alliances are told apart by their IDs", async () => {
  site("/s/1/players?import=1", importing([{ ...alliance("121000021", "", ""), tag: null, name: null, memberCount: null }, { ...alliance("121000807", "", ""), tag: null, name: null, memberCount: null }]));
  fireEvent.click(await screen.findByRole("radio", { name: /Alliance 121000807/ }));
  press("Import the alliance");
  await waitFor(() => expect(asked.find((request) => request.path.endsWith("/alliances/import"))?.body).toMatchObject({ alliance: "121000807" }));
});

test("a look-up that fails is not asked again by itself, and the number stays to try it", async () => {
  const answers = importing([]);
  const failing = (path: string, method: string, body: any) => (path.endsWith("/alliances/lookup") ? job(null, { status: "failed", error: "lookup_failed" }) : answers(path, method, body));
  // The second round is the page opened again (a reload): the failure is remembered, and shown, not asked over.
  for (const asks of [[830], []]) {
    site("/s/1/players?import=1", failing);
    await waitFor(() => expect(within(dialog()).getByText(/Couldn't get the alliances from the game/)).toBeTruthy());
    await waitFor(() => expect((screen.getByRole("textbox", { name: "Kingdom" }) as HTMLInputElement).value).toBe("830"));
    await pause(30);
    expect(lookups()).toEqual(asks);
    cleanup();
  }
});

test("the result of an import counts long groups and starts with those without a Governor ID", async () => {
  const many = Array.from({ length: 40 }, (_, at) => ({ playerId: String(2000 + at), name: `Member${at}`, kingdom: "830" }));
  site("/s/1/players?import=1", importing([alliance("5", "FKA", "Fallen Kingdom")], {
    alliance: { aid: "5", tag: "FKA", name: "Fallen Kingdom", kingdom: 830 }, added: many, alreadyHere: [], alreadyElsewhere: [], reenabled: [], overServerLimit: [], unlinked: 3, skipped: [], serverLimit: 100, catchingUp: true,
  }));
  fireEvent.click(await screen.findByRole("radio", { name: /Fallen Kingdom/ }));
  press("Import [FKA]");
  await waitFor(() => expect(dialog().querySelector(".outcome-lead")?.textContent).toBe("[FKA] Fallen Kingdom: 40 of 43 members added"));
  expect(lines()[0]).toEqual(["3 members", "No Governor ID yet"]);
  expect(dialog().querySelector(".outcome summary")?.textContent).toBe("40 accounts");
  expect(dialog().querySelectorAll(".outcome > li")).toHaveLength(2);
});

const channels = [channel("10", "general")];
const roles = [
  { id: "555", name: "Officers", position: 2, color: 0, mentionable: true, managed: false },
  { id: "556", name: "Server Booster", position: 1, color: 0, mentionable: false, managed: true },
];
/** The reminders page; `answer` is what the bot says to a reminder it is asked to check or save. */
const reminding = (answer: (body: any) => unknown) => (path: string, method: string, body: any) => {
  if (path === "/me") return me();
  if (path.endsWith("/overview")) return overview();
  if (path.endsWith("/calendar-pings")) return refuse(503);
  if (path.endsWith("/reminders") && method === "POST") return answer(body);
  if (path.includes("/reminders")) return { timeZone: "UTC", reminders: [], channels, roles };
};
const fill = async () => {
  await waitFor(() => expect((screen.getByRole("button", { name: "New reminder" }) as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(screen.getByRole("button", { name: "New reminder" }));
  fireEvent.change(within(dialog()).getByLabelText("Channel"), { target: { value: "10" } });
  fireEvent.change(within(dialog()).getByLabelText("Date"), { target: { value: "2099-01-02" } });
  fireEvent.change(within(dialog()).getByLabelText("Time"), { target: { value: "15:00" } });
  fireEvent.change(within(dialog()).getByLabelText("Text"), { target: { value: "Bear trap @everyone" } });
};

test("a reminder is shown before it is saved, with what the bot will leave out", async () => {
  const answer = (saved: boolean) => ({
    saved, reminderId: saved ? "3" : null, channelId: "10", time: "2099-01-02T15:00:00Z", localTime: "2099-01-02 15:00", timeZone: "UTC", message: "Bear trap", repeatEveryDays: null,
    pings: [], droppedPings: ["@everyone"], warnings: [{ code: "ping_dropped", message: "x" }],
  });
  site("/s/1/reminders", reminding((body) => job(answer(!body.preview))));
  await fill();
  press("Next");
  await waitFor(() => expect(within(dialog()).getByText(/Nothing is saved yet/)).toBeTruthy());
  // Said once, whichever way the bot reports it.
  expect(lines().map(([label]) => label)).toEqual(["Not mentioned: @everyone"]);
  press("Create");
  await screen.findByRole("heading", { name: "Reminder created" });
  expect(asked.filter((request) => request.method === "POST").map((request) => (request.body as { preview: boolean }).preview)).toEqual([true, false]);
});

const sent = () => asked.filter((request) => request.method === "POST" || request.method === "PATCH").map((request) => request.body as { mentions?: string[] });
const mention = () => within(dialog()).getByLabelText("Mention") as HTMLSelectElement;

test("a new reminder mentions nobody until somebody is picked", async () => {
  site("/s/1/reminders", reminding(() => job(null, { status: "failed", error: "unknown_role" })));
  await fill();
  expect([...mention().options].map((option) => option.textContent)).toEqual(["Nobody", "@everyone", "@Officers"]);
  expect(mention().value).toBe("");
  press("Next");
  await waitFor(() => expect(sent()).toHaveLength(1));
  // A role deleted meanwhile is said at its field.
  await waitFor(() => expect(mention().getAttribute("aria-invalid")).toBe("true"));
  fireEvent.change(mention(), { target: { value: "555" } });
  press("Next");
  await waitFor(() => expect(sent().map((body) => body.mentions)).toEqual([[], ["555"]]));
});

test("an edit keeps whom a reminder mentions until another choice is made", async () => {
  const reminder = (id: string, mentions: string[]) => ({
    id, guildId: "1", channelId: "10", channelName: "general", reminderTime: "2099-01-02T15:00:00Z", roles: mentions, message: `Reminder ${id}`, repeatEveryDays: null, isActive: true,
    createdBy: null, createdByName: null, lastSentAt: null, lastError: null, createdAt: "2026-12-01T00:00:00Z", fromCalendar: false, events: [], localTime: "2099-01-02 15:00", timeZone: "UTC",
  });
  const shown: Record<string, [string[], string]> = {
    1: [["everyone"], "@everyone"], 2: [["Officers"], "@Officers"], 3: [["Officers", "everyone"], "As now: @Officers, @everyone"], 4: [["123456789012345678"], "As now: a deleted role"], 5: [[], "Nobody"],
    // The menu does not offer the roles of bots and boosters, but this one is mentioned.
    6: [["Server Booster"], "As now: @Server Booster"],
  };
  for (const [id, [mentions, option]] of Object.entries(shown)) {
    site(`/s/1/reminders/${id}`, (path, method, body) => {
      if (path.endsWith(`/reminders/${id}`)) return method === "PATCH" ? job(null, { status: "failed", error: "bot_unavailable" }) : reminder(id, mentions);
      return reminding(() => undefined)(path, method, body);
    });
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    await waitFor(() => expect(mention().selectedOptions[0]?.textContent).toBe(option));
    press("Next");
    await waitFor(() => expect(sent()).toHaveLength(1));
    expect(sent()[0]).not.toHaveProperty("mentions");
    cleanup();
  }
});

test("why a reminder was not taken stands at its field, or beside the buttons when it has none", async () => {
  let error = "cannot_post";
  site("/s/1/reminders", reminding(() => job(null, { status: "failed", error })));
  await fill();
  press("Next");
  await waitFor(() => expect(within(dialog()).getByLabelText("Channel").getAttribute("aria-invalid")).toBe("true"));
  expect(dialog().querySelector(".modal-error")).toBeNull();
  error = "bot_unavailable";
  press("Next");
  await waitFor(() => expect(dialog().querySelector(".modal-foot .modal-error")?.textContent).toMatch(/restarting/));
  // What was typed is still there.
  expect((within(dialog()).getByLabelText("Text") as HTMLTextAreaElement).value).toBe("Bear trap @everyone");
});
