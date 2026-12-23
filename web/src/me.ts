import { createContext, useContext, useEffect } from "react";

import { access } from "./api";
import { shownName } from "./format";
import { t } from "./i18n";
import type { Me, ServerRef, ServerRole } from "./types";

/** Who is signed in. The server decides what they may do; the page only hides what it would refuse. */
export const MeContext = createContext<Me | null>(null);

export function useMe(): Me {
  const me = useContext(MeContext);
  if (!me) throw new Error("useMe outside a signed-in page");
  return me;
}

/** A bot operator: sees every server and the pages over all of them. */
export const useIsOwner = (): boolean => useMe().isOwner;

// --- the server the page is about -----------------------------------------------------------
// The chosen server is part of the address (/s/<server id>/players), so a link opens the same
// server for whoever may see it. Without one in the address, an owner sees everything at
// once; anyone else is sent to the server they opened last.

export interface Scope {
  /** "server": one server. "all": every server at once (owners). "none": no server to show. */
  kind: "server" | "all" | "none";
  server: ServerRef | null;
  /** The visitor's role in what is shown; null with nothing to show. */
  role: ServerRole | null;
  /** Start of the API addresses of this scope: "/servers/<id>" or "". */
  api: string;
  /** Start of the page addresses of this scope: "/s/<id>" or "". */
  base: string;
  /** The address names a server the visitor can't open (not in it, or the bot is not). */
  missing: boolean;
}

export const ScopeContext = createContext<Scope | null>(null);

export function useScope(): Scope {
  const scope = useContext(ScopeContext);
  if (!scope) throw new Error("useScope outside a signed-in page");
  return scope;
}

const KEY = "kingshot-web-server";
/** What an owner's "All servers" is remembered as. */
const ALL = "all";

function remembered(): string | null {
  try {
    return localStorage.getItem(KEY);
  } catch {
    return null;
  }
}

/** Remembers the server (or, for an owner, "all servers") for the next visit. */
export function rememberScope(scope: Scope): void {
  if (scope.kind === "none") return;
  try {
    localStorage.setItem(KEY, scope.server?.id ?? ALL);
  } catch {
    // Private mode: the next visit starts from the first server.
  }
}

const SERVER_PATH = /^\/s\/([^/]+)/;
/** Pages that belong to no server: they keep the server (or "all") chosen before. */
const NEUTRAL_PATH = /^\/me(\/|$)/;

function serverScope(server: ServerRef): Scope {
  return { kind: "server", server, role: server.role, api: `/servers/${server.id}`, base: `/s/${server.id}`, missing: false };
}

const ALL_SCOPE: Scope = { kind: "all", server: null, role: "owner", api: "", base: "", missing: false };
const NO_SCOPE: Scope = { kind: "none", server: null, role: null, api: "", base: "", missing: false };

/** The server the visitor opened last, if they can still open it; else their first one. */
export function homeServer(me: Me): ServerRef | null {
  const last = remembered();
  return me.servers.find((server) => server.id === last) ?? me.servers[0] ?? null;
}

/** Whether an owner's last choice was a server (and which), not "all servers". */
export function ownerLastServer(me: Me): ServerRef | null {
  const last = remembered();
  return me.servers.find((server) => server.id === last) ?? null;
}

export function scopeFor(me: Me, pathname: string): Scope {
  const named = SERVER_PATH.exec(pathname)?.[1];
  if (named !== undefined) {
    const server = me.servers.find((candidate) => candidate.id === named);
    return server ? serverScope(server) : { ...NO_SCOPE, missing: true };
  }
  if (NEUTRAL_PATH.test(pathname)) {
    if (me.isOwner) {
      const last = ownerLastServer(me);
      return last ? serverScope(last) : ALL_SCOPE;
    }
    const home = homeServer(me);
    return home ? serverScope(home) : NO_SCOPE;
  }
  if (me.isOwner) return ALL_SCOPE;
  const home = homeServer(me);
  return home ? serverScope(home) : NO_SCOPE;
}

const SECTION_PATH = /^(?:\/s\/[^/]+|\/me(?=\/|$))?(?:\/[^/]*)?/;

/**
 * The page an address shows, without the row opened in its drawer: "/s/1/players/2" and
 * "/s/1/players" are one page, "/s/2/players" is another. Moving inside a page (a drawer, a
 * filter, the next page of a list) keeps the scroll, the focus and unsaved changes; moving to
 * another page does not.
 */
export function sectionOf(pathname: string): string {
  return SECTION_PATH.exec(pathname)?.[0] || "/";
}

/** A server by its Discord name; by its id until the bot has saved the name. */
export function serverLabel(server: { id: string; name: string | null }): string {
  return shownName(server.name) ?? t(`Server ${server.id}`, `Сервер ${server.id}`);
}

/**
 * A server's answer says what the visitor is there now. When that is not what the page
 * believes (a manager role given or taken while it was open), the app asks who they are again.
 */
export function useRoleCheck(seen: ServerRole | undefined): void {
  const believed = useScope().role;
  useEffect(() => {
    if (seen !== undefined && believed !== null && seen !== believed) access.doubt();
  }, [seen, believed]);
}
