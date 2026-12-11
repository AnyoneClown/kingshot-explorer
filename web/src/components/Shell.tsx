import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { Link, NavLink, useLocation, useNavigate } from "react-router";

import type { SearchResults } from "../types";
import { signOut, useApi, useDebounced } from "../api";
import { serverTitle } from "../format";
import { t } from "../i18n";
import { type Scope, serverLabel, useMe, useScope } from "../me";
import { currentTheme, setTheme } from "../theme";
import { Avatar, LanguageButton, SearchIcon, SignOutIcon, ThemeIcon } from "./bits";
import { RoleBadge, ServerSwitcher } from "./ui";
import { BrandMark, Drift, KeepScene } from "./Winter";

interface Section {
  to: string;
  label: string;
  end?: boolean;
}

// What the bot knows across servers (people, settings, the translation log) is for its owners.
const EVERYTHING: Section[] = [
  { to: "/", label: t("Overview", "Огляд"), end: true },
  { to: "/users", label: t("Users", "Користувачі") },
  { to: "/servers", label: t("Servers", "Сервери") },
  { to: "/players", label: t("Players", "Гравці") },
  { to: "/codes", label: t("Codes", "Коди") },
  { to: "/redemptions", label: t("Redemptions", "Активації") },
  { to: "/reminders", label: t("Reminders", "Нагадування") },
  { to: "/translations", label: t("Translations", "Переклади") },
];

/** The sections of what is shown: one server's, or an owner's view of everything. */
function sectionsOf(scope: Scope, publicOnly: boolean): Section[] {
  if (scope.kind === "all") return EVERYTHING;
  // In no server, the home page is "My accounts" itself (the public sign-up): nothing more to list.
  if (scope.kind === "none") return publicOnly ? [] : [{ to: "/", label: t("Overview", "Огляд"), end: true }];
  return [
    { to: scope.base, label: t("Overview", "Огляд"), end: true },
    { to: `${scope.base}/players`, label: t("Players", "Гравці") },
    { to: `${scope.base}/codes`, label: t("Codes", "Коди") },
    { to: `${scope.base}/redemptions`, label: t("Redemptions", "Активації") },
    // Game data of the server's kingdom, for every member.
    { to: `${scope.base}/calendar`, label: t("Calendar", "Календар") },
    { to: `${scope.base}/kvk`, label: "KvK" },
    { to: `${scope.base}/rankings`, label: t("Rankings", "Рейтинги") },
    // What only the server's managers (and the bot's owners) can open.
    ...(scope.role === "member" || scope.role === null
      ? []
      : [
          { to: `${scope.base}/reminders`, label: t("Reminders", "Нагадування") },
          { to: `${scope.base}/settings`, label: t("Settings", "Налаштування") },
        ]),
  ];
}

const isMac = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform);
/** The section of a page that every scope has: switching servers stays in it. */
const SHARED_SECTION = /^(?:\/s\/[^/]+)?\/(players|codes|redemptions|reminders)(?:\/|$)/;
/** A server's section for its managers: switching stays in it only where the visitor manages. */
const MANAGERS_SECTION = /^\/s\/[^/]+\/(reminders|settings)(?:\/|$)/;
/** A server's game pages: switching to another server stays in them; over all servers there are none. */
const GAME_SECTION = /^\/s\/[^/]+\/(calendar|kvk|rankings)(?:\/|$)/;

/** The frame of every signed-in page: the sections, the server in use, search and the visitor. */
export function Shell({ children }: { children: ReactNode }) {
  const [searching, setSearching] = useState(false);
  const me = useMe();
  const scope = useScope();
  const navigate = useNavigate();
  const canSearch = scope.kind !== "none";

  useEffect(() => {
    if (!canSearch) return;
    const onKey = (event: KeyboardEvent) => {
      const typing = event.target instanceof HTMLElement && /^(INPUT|TEXTAREA|SELECT)$/.test(event.target.tagName);
      if ((event.key === "k" && (event.metaKey || event.ctrlKey)) || (event.key === "/" && !typing)) {
        event.preventDefault();
        setSearching(true);
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [canSearch]);

  // On a narrow screen the sections are a strip that scrolls sideways: keep the current one in view.
  const sections = useRef<HTMLElement>(null);
  const { pathname } = useLocation();
  useEffect(() => {
    sections.current?.querySelector('[aria-current="page"]')?.scrollIntoView({ block: "nearest", inline: "nearest" });
  }, [pathname]);

  const brand = (
    <Link to={scope.base || "/"} className="brand" aria-label={t("FKA, home", "FKA, на головну")}>
      <BrandMark />
      <span>FKA</span>
    </Link>
  );

  // Another server opens on the same section; an owner's "all servers" is the address without one.
  const pickServer = (id: string | null) => {
    const target = me.servers.find((server) => server.id === id);
    const manages = me.isOwner || (target !== undefined && target.role !== "member");
    const managed = MANAGERS_SECTION.exec(pathname)?.[1];
    let section = SHARED_SECTION.exec(pathname)?.[1] ?? (id === null ? undefined : GAME_SECTION.exec(pathname)?.[1]);
    if (id === null) {
      // Over all servers there are reminders (the owner's list) but no settings.
      if (managed === "settings") section = undefined;
    } else if (managed) {
      section = manages ? managed : undefined;
    } else if (section === "reminders") {
      // From the owner's list of every server's reminders to one server's.
      section = manages ? section : undefined;
    }
    const tail = section ? `/${section}` : "";
    navigate(id === null ? tail || "/" : `/s/${id}${tail}`);
  };
  const choices = useMemo(
    () => me.servers.map((server) => ({ id: server.id, name: serverLabel(server), icon: server.icon, role: me.isOwner ? undefined : server.role })),
    [me],
  );
  const all = scope.kind === "all";
  const shownSections = sectionsOf(scope, me.publicSignup.open || me.publicSignup.owned > 0);

  return (
    <div className="app">
      {/* Wide screens: the sky down the left side, with the sections and the keep. Narrow ones: only the sections, as a strip. */}
      <div className="rail sky">
        {brand}
        <nav className="nav" ref={sections} aria-label={t("Sections", "Розділи")}>
          {shownSections.map((section) => (
            <NavLink key={section.to} to={section.to} end={section.end}>
              {section.label}
            </NavLink>
          ))}
          {/* What the visitor added themselves, in any server or none. */}
          {shownSections.length > 0 && <span className="nav-sep" aria-hidden="true" />}
          <NavLink to="/me/players">{t("My accounts", "Мої акаунти")}</NavLink>
        </nav>
        <KeepScene crop="keep" className="scene rail-scene" />
      </div>
      <header className="bar">
        {/* Shown only where there is no rail. */}
        <Drift className="bar-drift" />
        {brand}
        {(choices.length > 0 || me.isOwner) && (
          <ServerSwitcher
            servers={choices}
            currentId={scope.server?.id ?? null}
            onPick={pickServer}
            allLabel={me.isOwner ? t("All servers", "Усі сервери") : undefined}
          />
        )}
        {canSearch && (
          <button type="button" className="search-open" onClick={() => setSearching(true)} aria-label={t("Search", "Пошук")}>
            <SearchIcon />
            <span>{all ? t("Find a player, user or code", "Знайти гравця, користувача, код") : t("Find a player or code", "Знайти гравця або код")}</span>
            <kbd>{isMac ? "⌘K" : "Ctrl K"}</kbd>
          </button>
        )}
        <div className="bar-tools">
          <button
            type="button"
            className="icon-button"
            aria-label={t("Switch theme", "Змінити тему")}
            title={t("Light or dark theme", "Світла або темна тема")}
            onClick={() => setTheme(currentTheme() === "dark" ? "light" : "dark")}
          >
            <ThemeIcon />
          </button>
          <LanguageButton short />
          <span className="who" title={whoNote(scope)}>
            <Avatar src={me.avatar} name={me.name} size={24} />
            <span className="who-name">{me.name}</span>
            {scope.role && <RoleBadge role={scope.role} />}
          </span>
          {/* A narrow screen shows the door alone; the words stay for screen readers. */}
          <button type="button" className="link-button sign-out" title={t("Sign out", "Вийти")} onClick={() => void signOut()}>
            <SignOutIcon />
            <span>{t("Sign out", "Вийти")}</span>
          </button>
        </div>
      </header>
      <div className="content">{children}</div>
      {searching && canSearch && <Palette scope={scope} onClose={() => setSearching(false)} />}
    </div>
  );
}

/** What the visitor's role lets them do here, for the hint over their name. */
function whoNote(scope: Scope): string | undefined {
  if (scope.role === "owner") return t("You run the bot: you see and change everything, in every server", "Ви керуєте ботом: бачите і змінюєте все, на кожному сервері");
  if (scope.role === "manager") return t("You manage the bot in this server: you can change any of its accounts", "Ви керуєте ботом на цьому сервері: можете змінювати будь-який його акаунт");
  if (scope.role === "member") return t("You are a member of this server: you can change the accounts you added", "Ви учасник цього сервера: можете змінювати акаунти, які додали самі");
  return undefined;
}

interface Hit {
  group: string;
  label: string;
  note: string;
  to: string;
}

function toHits(results: SearchResults, base: string): Hit[] {
  return [
    ...results.players.map((player) => ({
      group: t("Players", "Гравці"),
      label: player.name ?? player.playerId,
      note: [player.playerId, player.kingdom && t(`kingdom ${player.kingdom}`, `королівство ${player.kingdom}`)].filter(Boolean).join(", "),
      to: `${base}/players/${encodeURIComponent(player.playerId)}`,
    })),
    ...results.users.map((user) => ({
      group: t("Users", "Користувачі"),
      label: user.displayName ?? user.username,
      note: `@${user.username}`,
      to: `/users/${user.id}`,
    })),
    ...results.codes.map((code) => ({
      group: t("Codes", "Коди"),
      label: code.code,
      note: t("gift code", "подарунковий код"),
      to: `${base}/codes/${encodeURIComponent(code.code)}`,
    })),
    ...results.guilds.map((guild) => ({
      group: t("Servers", "Сервери"),
      label: serverTitle(guild),
      note: guild.id,
      to: `/servers/${guild.id}`,
    })),
  ];
}

function Palette({ scope, onClose }: { scope: Scope; onClose: () => void }) {
  // Only an owner's search over everything also finds Discord users and servers.
  const admin = scope.kind === "all";
  const navigate = useNavigate();
  const [text, setText] = useState("");
  const [index, setIndex] = useState(0);
  const input = useRef<HTMLInputElement>(null);
  const term = useDebounced(text.trim(), 180);
  const results = useApi<SearchResults>(term.length >= 2 ? `${scope.api}/search?q=${encodeURIComponent(term)}` : null);
  const hits = useMemo(() => (results.data && term.length >= 2 ? toHits(results.data, scope.base) : []), [results.data, term, scope.base]);

  useEffect(() => input.current?.focus(), []);
  useEffect(() => setIndex(0), [hits]);

  const open = (hit: Hit) => {
    navigate(hit.to);
    onClose();
  };

  return (
    <div className="scrim" onMouseDown={(event) => event.target === event.currentTarget && onClose()}>
      <div className="palette" role="dialog" aria-modal="true" aria-label={t("Search", "Пошук")}>
        <div className="palette-input">
          <SearchIcon />
          <input
            ref={input}
            value={text}
            placeholder={admin ? t("Player name, ID, @user or code", "Ім'я гравця, ID, @користувач або код") : t("Player name, ID or code", "Ім'я гравця, ID або код")}
            aria-label={t("What to find", "Що шукати")}
            onChange={(event) => setText(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Escape") {
                event.preventDefault();
                onClose();
              } else if (event.key === "ArrowDown") {
                event.preventDefault();
                setIndex((value) => Math.min(value + 1, hits.length - 1));
              } else if (event.key === "ArrowUp") {
                event.preventDefault();
                setIndex((value) => Math.max(value - 1, 0));
              } else if (event.key === "Enter" && hits[index]) {
                open(hits[index]);
              }
            }}
          />
        </div>
        {term.length < 2 ? (
          <p className="palette-hint">
            {admin
              ? t(
                  "Type at least two characters. Searches players, users, codes and servers.",
                  "Введіть щонайменше два символи. Шукає серед гравців, користувачів, кодів і серверів.",
                )
              : t(
                  "Type at least two characters. Searches this server's players and the codes.",
                  "Введіть щонайменше два символи. Шукає серед гравців цього сервера і кодів.",
                )}
          </p>
        ) : results.error ? (
          <p className="palette-hint">{results.error}</p>
        ) : hits.length === 0 ? (
          <p className="palette-hint">{results.loading ? t("Searching…", "Шукаю…") : t(`Nothing found for “${term}”.`, `Нічого не знайдено за запитом «${term}».`)}</p>
        ) : (
          <div className="palette-results" role="listbox">
            {hits.map((hit, position) => (
              <div key={hit.to}>
                {(position === 0 || hits[position - 1].group !== hit.group) && <div className="palette-group">{hit.group}</div>}
                <button
                  type="button"
                  role="option"
                  className="palette-item"
                  aria-selected={position === index}
                  onMouseEnter={() => setIndex(position)}
                  onClick={() => open(hit)}
                >
                  <span>{hit.label}</span>
                  <span>{hit.note}</span>
                </button>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
