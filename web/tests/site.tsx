// The site over a made-up API. `site(address, answers)` opens it; `answers` maps a request to
// its answer: a value, `refuse(status)`, or nothing for a 404.
import { act, render } from "@testing-library/react";
import { createMemoryRouter } from "react-router";
import { RouterProvider } from "react-router/dom";
import { vi } from "vitest";

import { App } from "../src/App";
import { ToastProvider } from "../src/components/ui";
import { forget } from "../src/api";

type Role = "owner" | "manager" | "member";
export interface Asked {
  method: string;
  path: string;
  body: unknown;
}
export const asked: Asked[] = [];
export const refuse = (status: number, body: object = { error: "x" }) => ({ refusedWith: status, body });

export const me = (role: Role = "manager") => ({
  id: "9", name: "Tester", avatar: null, isOwner: role === "owner",
  servers: [{ id: "1", name: "One", icon: null, role }],
  limits: { maxOwned: 5, serverLimit: 100 },
  publicSignup: { open: true, redeem: true, maxAccounts: 5, minAccountDays: 30, minCastleLevel: 10, owned: 0, accountAllowedFrom: "2020-01-01T00:00:00Z", canAdd: true },
});
export const overview = (role: Role = "manager") => ({
  server: { id: "1", name: "One", icon: null, role },
  limits: { maxOwned: 5, serverLimit: 100 },
  totals: { players: 3, playersEnabled: 3, myPlayers: 1, myOwned: 1, limitUsed: 1, codes: 0, codesActive: 0, codesPending: 0, redemptions30d: 0, redemptionsOk30d: 0, redemptionsAlready30d: 0 },
  redemptionsByDay: [], recentCodes: [], setup: null,
});
export const player = (number: number, more: object = {}) => ({
  id: String(number), playerId: String(1000 + number), playerUid: null, name: `Player${number}`, kingdom: "830", castleLevel: "20", enabled: true,
  createdAt: "2026-12-01T00:00:00Z", updatedAt: "2026-12-01T00:00:00Z", serverId: "1", serverName: "One", public: false, mine: true, canManage: true,
  addedById: null, addedByName: null, addedByAvatar: null, avatar: null, lastRedemption: null, ...more,
});
/** The players' address over `count` accounts, searched and cut into pages like the API's. */
export const players = (path: string, count: number) => {
  const asking = new URL(path, "http://site").searchParams;
  const found = Array.from({ length: count }, (_, at) => player(at + 1)).filter((row) => row.name.toLowerCase().includes((asking.get("q") ?? "").toLowerCase()));
  const from = Number(asking.get("offset") ?? 0);
  return {
    rows: found.slice(from, from + Number(asking.get("limit") ?? 50)), total: found.length, kingdoms: [], servers: [],
    server: path.startsWith("/servers/1") ? { id: "1", name: "One", icon: null, role: "manager" } : null,
  };
};
export const channel = (id: string, name: string) => ({ id, name, kind: "text", categoryId: null, position: 1, botCanPost: true });

export function site(address: string, answers: (path: string, method: string, body: any) => unknown) {
  asked.length = 0;
  forget();
  globalThis.fetch = (async (url: string, init: RequestInit = {}) => {
    const method = init.method ?? "GET";
    const path = url.replace(/^\/api/, "");
    const body = init.body ? JSON.parse(String(init.body)) : undefined;
    asked.push({ method, path, body });
    const answer: any = (await answers(path, method, body)) ?? refuse(404, { error: "Not found" });
    const status: number = answer.refusedWith ?? 200;
    return { ok: status < 400, status, json: async () => structuredClone(answer.refusedWith ? answer.body : answer) };
  }) as unknown as typeof fetch;
  const router = createMemoryRouter([{ path: "*", element: <ToastProvider><App /></ToastProvider> }], { initialEntries: [address] });
  const { container } = render(<RouterProvider router={router} />);
  return { router, container, rows: () => container.querySelectorAll("tbody tr").length, go: (to: string) => act(() => router.navigate(to)) };
}
export const pause = (ms: number) => act(() => new Promise<void>((done) => setTimeout(done, ms)));
/** Moves the page's clock on (until the end of the test). */
export function later(ms: number): void {
  const now = Date.now;
  vi.spyOn(Date, "now").mockImplementation(() => now() + ms);
}
