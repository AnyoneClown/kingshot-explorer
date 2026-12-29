import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { expect, test } from "vitest";

import { asked, channel, later, me, overview, pause, player, players, refuse, site } from "./site";

const channels = [channel("10", "old-channel"), channel("11", "new-channel")];
const choice = (slot: string, title: string) => ({ slot, title, category: "WAR", nextStart: null });
const settings = (kingdom: number) => ({
  settings: { kingdom, giftCodeChannelId: null, calendarChannelId: null, updateNewsChannelId: null, updateNewsEnabled: true, translationLanguages: [], timeZone: "UTC", managerRoleId: null, aiReplies: false, allianceNoticeAid: null as string | null, allianceNoticeName: null as string | null, allianceNoticeChannelId: null as string | null, kvkPostChannelId: null as string | null, translationSkipChannelIds: [] as string[] },
  canChangeManagerRole: true, channels, roles: [], languages: [], maxLanguages: 3, timeZones: ["UTC"],
});
const pings = (more: object) => ({
  kingdom: 830, timeZone: "UTC", enabled: true, events: ["ev-a"], channelId: "10", leadMinutes: 10, roleId: null, nobody: false, pings: ["@everyone"], choices: [choice("ev-a", "Event A"), choice("ev-b", "Event B")],
  leadChoices: [5, 10, 30], channels, roles: [], upcoming: [], refreshing: false, bearTraps: [], ...more,
});
const select = (label: string) => screen.getByLabelText(label) as HTMLSelectElement;

test("a form opened again shows what is saved now, not the answer kept from before", async () => {
  let kingdom = 830;
  let saved: object = {};
  const { container, go } = site("/s/1/settings", async (path, method) => {
    await new Promise((done) => setTimeout(done, 20));
    if (path === "/me") return me();
    if (path.endsWith("/overview")) return overview();
    if (path.endsWith("/settings")) return settings(kingdom);
    if (path.endsWith("/calendar-pings") && method === "GET") return pings(saved);
    if (path.includes("/reminders")) return { timeZone: "UTC", reminders: [], channels, roles: [] };
  });
  const field = () => container.querySelector<HTMLInputElement>('input[inputmode="numeric"]');
  await waitFor(() => expect(field()?.value).toBe("830"));
  await go("/s/1/reminders");
  await waitFor(() => expect(select("Channel").value).toBe("10"));
  await go("/s/1");

  // Another manager changes both in Discord.
  kingdom = 831;
  saved = { channelId: "11", leadMinutes: 30, events: ["ev-a", "ev-b"] };
  later(60_000);
  await go("/s/1/settings");
  await waitFor(() => expect(field()?.value).toBe("831"));
  await go("/s/1/reminders");
  await waitFor(() => expect(select("Channel").value).toBe("11"));
  fireEvent.change(select("When"), { target: { value: "5" } });
  fireEvent.click(screen.getByRole("button", { name: "Save pings" }));
  await waitFor(() => expect(asked.find((request) => request.method === "PUT")?.body).toMatchObject({ channelId: "11", leadMinutes: 5, events: ["ev-a", "ev-b"] }));
});

test("an alliance for the notices is chosen from its kingdom's list and goes with a new kingdom", async () => {
  const saved = settings(830);
  Object.assign(saved.settings, { allianceNoticeAid: "5", allianceNoticeName: "[OLD] Small", allianceNoticeChannelId: "10" });
  const list = (kingdom: number) => ({ kingdom, alliances: [{ aid: String(kingdom * 10), tag: "KOR", name: `Best of ${kingdom}`, power: 1, rank: 1, memberCount: 90, label: "" }] });
  const { container } = site("/s/1/settings", (path, method, body) => {
    if (path === "/me") return me();
    if (path.endsWith("/overview")) return overview();
    if (path.endsWith("/alliances/lookup")) return { id: "7", kind: "alliances.list", status: "done", result: list(body.kingdom), error: null, message: null, progress: null };
    if (path.endsWith("/settings")) return method === "PATCH" ? refuse(503) : saved;
  });
  // The saved alliance is named without asking the game.
  await waitFor(() => expect(select("Alliance").selectedOptions[0]?.textContent).toBe("[OLD] Small"));
  const kingdom = container.querySelector<HTMLInputElement>('input[inputmode="numeric"]')!;

  fireEvent.change(kingdom, { target: { value: "831" } });
  expect(select("Alliance").value).toBe("");
  screen.getByText(/\[OLD\] Small is in kingdom 830/);
  fireEvent.change(kingdom, { target: { value: "830" } });
  expect(select("Alliance").value).toBe("5");

  fireEvent.change(kingdom, { target: { value: "831" } });
  fireEvent.click(screen.getByRole("button", { name: "Show the alliances of kingdom 831" }));
  await screen.findByRole("option", { name: "[KOR] Best of 831" });
  fireEvent.change(select("Alliance"), { target: { value: "8310" } });
  fireEvent.change(select("Channel for the notices"), { target: { value: "11" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(asked.find((request) => request.method === "PATCH")?.body).toEqual({ kingdom: 831, allianceNoticeAid: "8310", allianceNoticeChannelId: "11" }));
});

test("a channel for the KvK news is sent alone, and says that it needs the kingdom", async () => {
  const saved = settings(830);
  const { container } = site("/s/1/settings", (path, method) => {
    if (path === "/me") return me();
    if (path.endsWith("/overview")) return overview();
    if (path.endsWith("/settings")) return method === "PATCH" ? refuse(503) : saved;
  });
  await waitFor(() => expect(select("KvK news").value).toBe(""));
  fireEvent.change(select("KvK news"), { target: { value: "11" } });
  const kingdom = container.querySelector<HTMLInputElement>('input[inputmode="numeric"]')!;
  fireEvent.change(kingdom, { target: { value: "" } });
  screen.getByText(/Enter the kingdom too/);
  fireEvent.change(kingdom, { target: { value: "830" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(asked.find((request) => request.method === "PATCH")?.body).toEqual({ kvkPostChannelId: "11" }));
});

const languages = [{ code: "en", name: "English", native: "English", flag: "E" }, { code: "uk", name: "Ukrainian", native: "Українська", flag: "U" }];

/** The settings page over `saved`; what is sent is answered with a refusal, so the form stays as it is. */
function settingsPage(saved: ReturnType<typeof settings>, answer: (body: Record<string, unknown>) => unknown = () => refuse(503)) {
  site("/s/1/settings", (path, method, body) => {
    if (path === "/me") return me();
    if (path.endsWith("/overview")) return overview();
    if (path.endsWith("/settings")) return method === "PATCH" ? answer(body) : saved;
  });
}
const sent = () => asked.filter((request) => request.method === "PATCH").at(-1)?.body;

test("an empty news channel is off, and the news without a chosen one show where they go", async () => {
  const saved = settings(830);
  settingsPage(saved);
  await waitFor(() => expect(select("Bot news").selectedOptions[0]?.textContent).toBe("The server's general channel"));
  expect(screen.queryByRole("checkbox", { name: /bot news/i })).toBeNull();
  // With a gift-code channel they go there.
  fireEvent.change(select("Gift codes"), { target: { value: "11" } });
  expect(select("Bot news").value).toBe("11");
  fireEvent.change(select("Gift codes"), { target: { value: "" } });

  fireEvent.change(select("Bot news"), { target: { value: "" } });
  screen.getByText("bot news channel", { exact: false });
  screen.getByText("1 change");
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(sent()).toEqual({ updateNewsEnabled: false }));

  // Back to where they went, and on to a channel of their own.
  fireEvent.change(select("Bot news"), { target: { value: "general" } });
  screen.getByText("Everything is saved.");
  fireEvent.change(select("Bot news"), { target: { value: "10" } });
  screen.getByText("1 change");
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(sent()).toEqual({ updateNewsChannelId: "10", updateNewsEnabled: true }));
});

test("news that are off have an empty channel, whatever was chosen before", async () => {
  const saved = settings(830);
  Object.assign(saved.settings, { updateNewsEnabled: false, updateNewsChannelId: "10" });
  settingsPage(saved);
  await waitFor(() => expect(select("Bot news").selectedOptions[0]?.textContent).toBe("No channel: no bot news"));
  expect(within(select("Bot news")).queryByRole("option", { name: "The server's general channel" })).toBeNull();
});

test("channels without translation are chosen only while the chat is translated", async () => {
  const saved = { ...settings(830), languages };
  Object.assign(saved.settings, { translationSkipChannelIds: ["10", "99"] });
  settingsPage(saved);
  await screen.findByRole("checkbox", { name: "E English" });
  expect(screen.queryByLabelText("Channels without translation")).toBeNull();
  fireEvent.click(screen.getByRole("checkbox", { name: "E English" }));

  // The chosen ones are not offered again, and a deleted one can be taken off the list.
  expect(within(select("Channels without translation")).getAllByRole("option").map((option) => option.textContent)).toEqual(["Add a channel", "#new-channel"]);
  fireEvent.change(select("Channels without translation"), { target: { value: "11" } });
  fireEvent.click(screen.getByRole("button", { name: "Translate a deleted channel again" }));
  screen.getByRole("button", { name: "Translate #old-channel again" });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(sent()).toEqual({ translationLanguages: ["en"], translationSkipChannelIds: ["10", "11"] }));
});

test("no more channels than the bot takes can be left without translation", async () => {
  const many = Array.from({ length: 26 }, (_, number) => channel(String(100 + number), `channel-${number}`));
  const saved = { ...settings(830), languages, channels: many };
  Object.assign(saved.settings, { translationLanguages: ["en"], translationSkipChannelIds: many.slice(0, 25).map((entry) => entry.id) });
  settingsPage(saved);
  await waitFor(() => expect(select("Channels without translation").disabled).toBe(true));
  screen.getByText("25 channels at most.");
});

test("an offset is shown and typed as people write it", async () => {
  const saved = { ...settings(830), timeZones: ["Etc/GMT-2", "Etc/GMT+5", "Europe/Kyiv", "UTC"] };
  Object.assign(saved.settings, { timeZone: "Etc/GMT-2" });
  settingsPage(saved);
  const zone = await screen.findByLabelText("Time zone") as HTMLInputElement;
  expect(zone.value).toBe("UTC+2");
  screen.getByText("Everything is saved.");
  fireEvent.change(zone, { target: { value: "GMT+2" } });
  screen.getByText("Everything is saved.");
  fireEvent.change(zone, { target: { value: "utc-5" } });
  screen.getByText(/^It is .* there now\.$/);
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(sent()).toEqual({ timeZone: "Etc/GMT+5" }));
});

test("the browser does not suggest the zone two hours behind to whoever types GMT+2", async () => {
  settingsPage({ ...settings(830), timeZones: ["Etc/GMT+2", "Etc/GMT-2", "Etc/UTC", "Europe/Kyiv", "GMT", "GMT+0", "GMT0", "UTC"] });
  await screen.findByLabelText("Time zone");
  const offered = [...document.querySelectorAll<HTMLOptionElement>("datalist option")].map((option) => option.value);
  expect(offered).toEqual(["Europe/Kyiv", "GMT", "UTC"]);
});

test("a time zone the page cannot read is left to the bot's rules, whose refusal stands at the field", async () => {
  const saved = settings(830);
  let known = true;
  settingsPage(saved, () => ({
    id: known ? "7" : "8", kind: "settings.update", status: "done", error: null, message: null, progress: null,
    result: known
      ? { saved: true, problems: [], changed: ["timeZone"], settings: { ...saved.settings, timeZone: "Asia/Kolkata" }, warnings: [], calendar: null, panelPosted: null }
      : { saved: false, problems: [{ field: "timeZone", code: "unknown_time_zone", message: "No." }], changed: [], settings: saved.settings, warnings: [], calendar: null, panelPosted: null },
  }));
  const zone = await screen.findByLabelText("Time zone") as HTMLInputElement;
  // The saved zone in other letters is no change.
  fireEvent.change(zone, { target: { value: "utc" } });
  screen.getByText("Everything is saved.");

  fireEvent.change(zone, { target: { value: "UTC+5:30" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(zone.value).toBe("Asia/Kolkata"));
  expect(sent()).toEqual({ timeZone: "UTC+5:30" });

  known = false;
  fireEvent.change(zone, { target: { value: "Atlantis" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await screen.findByText("Choose a time zone from the list, for example Europe/Kyiv, or type an offset, such as UTC+2.");
  expect(zone.value).toBe("Atlantis");
  // Gone as soon as another one is typed.
  fireEvent.change(zone, { target: { value: "Kyi" } });
  expect(screen.queryByText(/^Choose a time zone from the list, for example/)).toBeNull();
});

test("a new calendar channel says whether this week's events are in it", async () => {
  const saved = settings(830);
  const answer = (channelId: string, posted: boolean) => ({
    id: channelId, kind: "settings.update", status: "done", error: null, message: null, progress: null,
    result: {
      saved: true, problems: [], changed: ["calendarChannelId"], settings: { ...saved.settings, calendarChannelId: channelId }, panelPosted: false, warnings: [],
      calendar: { posted, message: posted ? "Posted the calendar in <#11>." : "Could not post the calendar: x" },
    },
  });
  let next = answer("11", true);
  settingsPage(saved, () => next);
  await waitFor(() => expect(select("Daily event calendar").value).toBe(""));
  fireEvent.change(select("Daily event calendar"), { target: { value: "11" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await screen.findByText("The calendar is posted");
  screen.getByText("The bot posted this week's events in #new-channel.");

  next = answer("10", false);
  fireEvent.change(select("Daily event calendar"), { target: { value: "10" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await screen.findByText("The calendar is not posted yet");
  screen.getByText(/^The bot could not post this week's events in #old-channel just now\./);
});

test("a new gift-code channel says whether the panel is in it", async () => {
  const saved = settings(830);
  const answer = (panelPosted: boolean) => ({
    id: panelPosted ? (pinned ? "7" : "9") : "8", kind: "settings.update", status: "done", error: null, message: null, progress: null,
    result: {
      saved: true, problems: [], changed: ["giftCodeChannelId"], settings: { ...saved.settings, giftCodeChannelId: "11" }, calendar: null, panelPosted,
      warnings: panelPosted
        ? pinned ? [] : [{ code: "panel_not_pinned", message: "Pin the panel.", field: null }]
        : [{ code: "panel_not_posted", message: "The panel could not be posted.", field: null }],
    },
  });
  let posted = true;
  let pinned = true;
  settingsPage(saved, () => answer(posted));
  await waitFor(() => expect(select("Gift codes").value).toBe(""));
  fireEvent.change(select("Gift codes"), { target: { value: "11" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await screen.findByText("The gift-code panel is posted");
  screen.getByText("It is in #new-channel: players add their IDs there.");

  // Where the bot may not pin it, one sentence more asks to.
  pinned = false;
  fireEvent.change(select("Gift codes"), { target: { value: "10" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await screen.findByText("It is in #new-channel: players add their IDs there. Pin it so they can always find it.");
  expect(screen.queryByText("Worth a look")).toBeNull();

  posted = false;
  fireEvent.change(select("Gift codes"), { target: { value: "10" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await screen.findByText("The gift-code panel is not posted");
  expect(screen.queryByText("The gift-code panel is posted")).toBeNull();
});

test("a deleted role or channel is named as such and must be replaced before saving", async () => {
  site("/s/1/reminders", (path) => {
    if (path === "/me") return me();
    if (path.endsWith("/overview")) return overview();
    if (path.endsWith("/calendar-pings")) return pings({ roleId: "555", channelId: "99" });
    if (path.includes("/reminders")) return { timeZone: "UTC", reminders: [], channels, roles: [] };
  });
  await waitFor(() => expect(select("Mention").selectedOptions[0]?.textContent).toBe("A role that was deleted"));
  expect(select("Channel").selectedOptions[0]?.textContent).toBe("A channel that was deleted");
  fireEvent.change(select("When"), { target: { value: "5" } });
  const save = screen.getByRole("button", { name: "Save pings" }) as HTMLButtonElement;
  expect(save.disabled).toBe(true);
  fireEvent.change(select("Mention"), { target: { value: "everyone" } });
  fireEvent.change(select("Channel"), { target: { value: "11" } });
  expect(save.disabled).toBe(false);
});

test("event pings mention @everyone, a role or nobody, and what is saved is shown as it works", async () => {
  const roles = [
    { id: "1", name: "@everyone", position: 0, color: 0, mentionable: false, managed: false },
    { id: "555", name: "Officers", position: 2, color: 0, mentionable: true, managed: false },
    { id: "556", name: "Some Bot", position: 1, color: 0, mentionable: false, managed: true },
  ];
  const saved = (more: object) =>
    site("/s/1/reminders", (path) => {
      if (path === "/me") return me();
      if (path.endsWith("/overview")) return overview();
      if (path.endsWith("/calendar-pings")) return pings({ roles, ...more });
      if (path.includes("/reminders")) return { timeZone: "UTC", reminders: [], channels, roles };
    });
  saved({});
  await waitFor(() => expect(select("Mention").selectedOptions[0]?.textContent).toBe("@everyone"));
  expect([...select("Mention").options].map((option) => option.textContent)).toEqual(["Nobody", "@everyone", "@Officers"]);
  fireEvent.change(select("Mention"), { target: { value: "nobody" } });
  fireEvent.click(screen.getByRole("button", { name: "Save pings" }));
  await waitFor(() => expect(asked.find((request) => request.method === "PUT")?.body).toMatchObject({ roleId: null, nobody: true }));

  for (const [more, shown] of [[{ nobody: true, pings: [] }, "Nobody"], [{ roleId: "555", pings: [] }, "@Officers"]] as const) {
    cleanup();
    saved(more);
    await waitFor(() => expect(select("Mention").selectedOptions[0]?.textContent).toBe(shown));
  }
  // The role is chosen, but whoever saved it may not mention it there.
  screen.getByText(/^Nobody is mentioned now: whoever saved this/);
  expect([...select("Mention").options].map((option) => option.textContent)).toEqual(["Nobody", "@everyone", "@Officers"]);
  cleanup();
  // A bot's role is not offered, but once it is saved the menu must not say "Nobody".
  saved({ roleId: "556", pings: ["556"] });
  await waitFor(() => expect(select("Mention").selectedOptions[0]?.textContent).toBe("@Some Bot"));
  fireEvent.change(select("Mention"), { target: { value: "nobody" } });
  fireEvent.click(screen.getByRole("button", { name: "Save pings" }));
  await waitFor(() => expect(asked.find((request) => request.method === "PUT")?.body).toMatchObject({ roleId: null, nobody: true }));
});

test("the events to ping are listed by category, and a pick can be saved or thrown away", async () => {
  const choices = [choice("ev-a", "Event A"), { ...choice("bear-hunt", "Event B"), category: "ALLIANCE" }];
  const { container } = site("/s/1/reminders", (path) => {
    if (path === "/me") return me();
    if (path.endsWith("/overview")) return overview();
    if (path.endsWith("/calendar-pings")) return pings({ choices });
    if (path.includes("/reminders")) return { timeZone: "UTC", reminders: [], channels, roles: [] };
  });
  const alliance = within(await screen.findByRole("group", { name: "Alliance" }));
  const box = alliance.getByRole("checkbox", { name: /Event B/ }) as HTMLInputElement;
  screen.getByText("1 of 2 picked");
  const bar = within(screen.getByRole("region", { name: "Save the event pings" }));
  bar.getByText("Everything is saved.");

  fireEvent.click(box);
  screen.getByText("2 of 2 picked");
  bar.getByText("changes not saved yet");
  fireEvent.click(bar.getByRole("button", { name: "Discard changes" }));
  expect(box.checked).toBe(false);
  bar.getByText("Everything is saved.");

  // A picture's tile has class names of its own only: a bare "alliance" took the rule of another list.
  for (const tile of container.querySelectorAll(".event-art")) expect([...tile.classList].filter((name) => !name.startsWith("event-art"))).toEqual([]);
});

test("a list stays on screen when its reload fails for a moment, and says it may be old", async () => {
  let answer: unknown;
  const { container, rows } = site("/s/1/players", (path) => {
    if (path === "/me") return me();
    if (path.endsWith("/overview")) return overview();
    if (path.includes("/players/bulk")) {
      answer = refuse(503);
      return { changed: ["1001"], refused: [], notFound: [] };
    }
    if (path.includes("/players")) return answer ?? players(path, 2);
  });
  await screen.findByText("Player2");
  fireEvent.click(container.querySelectorAll('tbody input[type="checkbox"]')[0]);
  fireEvent.click(await screen.findByRole("button", { name: "Switch codes off" }));
  await screen.findByText(/Not refreshed: what you see may be old/);
  expect(rows()).toBe(2);
});

test("the search box and the address stay together, and a page's picks stay on it", async () => {
  const { container, rows, router } = site("/players?q=Player51", (path) => {
    if (path === "/me") return me("owner");
    if (path.startsWith("/me/players")) return { ...players(path, 0), rows: [player(900)], total: 1 };
    if (path.startsWith("/players")) return players(path, 51);
  });
  await waitFor(() => expect(rows()).toBe(1));
  const box = () => screen.getByLabelText("Search players") as HTMLInputElement;
  await act(() => router.navigate("/players"));
  await waitFor(() => expect(rows()).toBe(50));
  await pause(400);
  expect([box().value, router.state.location.search]).toEqual(["", ""]);
  fireEvent.change(box(), { target: { value: "player50" } });
  await waitFor(() => expect(router.state.location.search).toBe("?q=player50"));

  fireEvent.click(container.querySelector('tbody input[type="checkbox"]')!);
  await act(() => router.navigate("/me/players"));
  await waitFor(() => expect(rows()).toBe(1));
  await pause(400);
  expect([box().value, container.querySelectorAll("tbody input:checked").length]).toEqual(["", 0]);
});

test("removing the last page's only row opens the page that is last now", async () => {
  let total = 51;
  const { container, rows, router } = site("/s/1/players?offset=50", (path) => {
    if (path === "/me") return me();
    if (path.endsWith("/overview")) return overview();
    if (path.includes("/players/bulk")) {
      total = 50;
      return { changed: ["1051"], refused: [], notFound: [] };
    }
    if (path.includes("/players")) return players(path, total);
  });
  await waitFor(() => expect(rows()).toBe(1));
  fireEvent.click(container.querySelector('tbody input[type="checkbox"]')!);
  fireEvent.click(screen.getByRole("button", { name: "Switch codes off" }));
  await waitFor(() => expect(rows()).toBe(50));
  expect(router.state.location.search).toBe("");
});

test("Enter in the search opens a result for what is typed; Ctrl+K works on a Ukrainian layout", async () => {
  const { container, router } = site("/s/1", async (path) => {
    if (path === "/me") return me();
    if (path.endsWith("/overview")) return overview();
    if (path.includes("/search")) {
      await new Promise((done) => setTimeout(done, 100));
      const andrew = path.endsWith("q=an");
      return { users: [], codes: [], guilds: [], players: [andrew ? player(1, { name: "Andrew" }) : player(2, { name: "Anton" })] };
    }
  });
  await screen.findAllByRole("button", { name: "Search" });
  fireEvent.keyDown(document.body, { key: "л", code: "KeyK", ctrlKey: true });
  const box = screen.getByRole("combobox", { name: "What to find" });
  fireEvent.change(box, { target: { value: "an" } });
  await screen.findByText("Andrew");
  fireEvent.change(box, { target: { value: "anton" } });
  fireEvent.keyDown(box, { key: "Enter" });
  await waitFor(() => expect(router.state.location.pathname).toBe("/s/1/players/1002"));
  expect(container.querySelector(".palette")).toBeNull();
});

test("Try again on a game page asks the bot for another minute", async () => {
  let answer: object = { kingdom: 830, timeZone: "UTC", data: null, fetchedAt: null, refreshing: false, error: "unavailable", boards: null };
  site("/s/1/kvk", (path) => (path === "/me" ? me() : path.endsWith("/overview") ? overview() : path.endsWith("/kvk") ? answer : undefined));
  const again = await screen.findByRole("button", { name: "Try again" });
  later(61_000);
  answer = { ...answer, refreshing: true, error: null };
  fireEvent.click(again);
  await screen.findByText(/The bot is fetching it from the game/);
  expect(screen.queryByText(/hasn't answered/)).toBeNull();
});

test("a page that fails leaves the menu and offers a reload", async () => {
  const quiet = console.error;
  console.error = () => undefined;
  try {
    const { go } = site("/s/1", (path) => {
      if (path === "/me") return me();
      if (path.endsWith("/overview")) return overview();
      if (path.includes("/redemptions")) return { total: 1, codes: [], errorCodes: null, rows: null };
      if (path.includes("/players")) return players(path, 1);
    });
    await screen.findAllByRole("button", { name: "Search" });
    await go("/s/1/redemptions");
    await screen.findByText("This page could not be shown");
    fireEvent.click(screen.getAllByRole("link", { name: "Players" })[0]);
    await screen.findByText("Player1");
  } finally {
    console.error = quiet;
  }
});

test("one failed answer while the calendar loads does not stop the page from asking", async () => {
  let asks = 0;
  site("/s/1/reminders", (path) => {
    if (path === "/me") return me();
    if (path.endsWith("/overview")) return overview();
    if (path.endsWith("/calendar-pings")) {
      asks += 1;
      if (asks === 1) return pings({ choices: [], events: [], refreshing: true });
      return asks === 2 ? refuse(503) : pings({});
    }
    if (path.includes("/reminders")) return { timeZone: "UTC", reminders: [], channels, roles: [] };
  });
  await screen.findByText(/Loading the calendar/);
  expect(await screen.findAllByText("Event A", {}, { timeout: 10_000 })).not.toHaveLength(0);
  expect(asks).toBe(3);
}, 15_000);

test("a code's state that could not be read again can be asked for again", async () => {
  let asks = 0;
  const state = { code: "ABC", status: "completed", canRerun: false, lastRerunAt: null, nextRerunAt: null, expired: false };
  site("/s/1/codes/ABC", (path) => {
    if (path === "/me") return me();
    if (path.endsWith("/overview")) return overview();
    if (path.endsWith("/rerun")) {
      asks += 1;
      // The hour is nearly over: the page asks again by itself, and that fails.
      if (asks === 1) return { ...state, nextRerunAt: new Date(Date.now() + 100).toISOString() };
      return asks === 2 ? refuse(503) : { ...state, canRerun: true };
    }
    if (path.endsWith("/codes")) return [];
    if (path.endsWith("/codes/ABC")) {
      return {
        code: { code: "ABC", discoveredAt: "2026-12-01T00:00:00Z", expiresAt: null, status: "completed", completedAt: null, ok: 1, already: 0, failed: 0, players: 1, attempts: 1 },
        errors: [], announcements: [], rejectedReason: null,
      };
    }
  });
  const again = await screen.findByRole("button", { name: "Run again" }) as HTMLButtonElement;
  expect(again.disabled).toBe(true);
  await waitFor(() => expect(asks).toBe(2), { timeout: 5_000 });
  fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
  await waitFor(() => expect(again.disabled).toBe(false));
}, 15_000);
