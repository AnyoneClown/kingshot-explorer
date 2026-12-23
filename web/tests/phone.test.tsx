// The site on a phone: tabs at the foot instead of the menu, lists instead of tables, filters
// behind a button. jsdom has no layout, so what a width decides is told to it by matchMedia.
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { asked, me, overview, player, players, site } from "./site";

const media = (phone: boolean) =>
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: phone && query.includes("max-width"), media: query, addEventListener() {}, removeEventListener() {} }));

beforeEach(() => media(true));
afterEach(() => media(false));

const answers = (path: string) => {
  if (path === "/me") return me();
  if (path.endsWith("/overview")) return overview();
  if (/\/players\/\d+$/.test(path)) return { ...player(1), history: [] };
  if (path.includes("/players")) return players(path, 3);
};

test("a phone has the main sections as tabs and the rest behind one more", async () => {
  const { container, router } = site("/s/1/players", answers);
  await screen.findByText("Player1");
  const tabs = container.querySelector<HTMLElement>("nav.tabs")!;
  expect(within(tabs).getAllByRole("link").map((link) => link.textContent)).toEqual(["Overview", "Players", "Codes", "Calendar"]);
  expect(within(tabs).getByRole("link", { name: "Players" }).getAttribute("aria-current")).toBe("page");
  // The same sections are not listed twice.
  expect(container.querySelector(".rail")).toBeNull();

  fireEvent.click(within(tabs).getByRole("button", { name: "More" }));
  const sheet = screen.getByRole("dialog");
  for (const name of ["Redemptions", "KvK", "Rankings", "Reminders", "Settings", "My accounts"]) expect(within(sheet).getByRole("link", { name })).toBeTruthy();
  expect(within(sheet).getByRole("button", { name: /Sign out/ })).toBeTruthy();
  fireEvent.click(within(sheet).getByRole("link", { name: "KvK" }));
  await waitFor(() => expect(router.state.location.pathname).toBe("/s/1/kvk"));
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("a phone lists the rows, and a row opens and is ticked as in the table", async () => {
  const { container, router } = site("/s/1/players", answers);
  await screen.findByText("Player1");
  expect(container.querySelector("table")).toBeNull();
  expect(container.querySelectorAll(".entries > li")).toHaveLength(3);

  fireEvent.click(within(container.querySelectorAll<HTMLElement>(".entries > li")[1]).getByRole("checkbox"));
  expect(screen.getByRole("region", { name: "Actions for the selected rows" }).textContent).toContain("1");
  fireEvent.click(screen.getByRole("link", { name: /Player1/ }));
  await waitFor(() => expect(router.state.location.pathname).toBe("/s/1/players/1001"));
});

test("a phone keeps the search in view and the filters behind a button that counts them", async () => {
  site("/s/1/players?state=on", answers);
  await screen.findByText("Player1");
  expect(screen.getByRole("searchbox")).toBeTruthy();
  const button = screen.getByRole("button", { name: /Filters/ });
  expect(button.textContent).toBe("Filters: 1");
  expect(button.getAttribute("aria-expanded")).toBe("false");
  fireEvent.click(button);
  expect(button.getAttribute("aria-expanded")).toBe("true");
  expect(asked.some((request) => /enabled=true|state=on/.test(request.path))).toBe(true);
});

test("a wide window keeps the menu and the table", async () => {
  media(false);
  const { container } = site("/s/1/players", answers);
  await screen.findByText("Player1");
  expect(container.querySelector("nav.tabs")).toBeNull();
  expect(container.querySelectorAll("tbody tr")).toHaveLength(3);
});
