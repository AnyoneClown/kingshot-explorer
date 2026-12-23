import { type ReactNode, useEffect, useId, useMemo, useRef, useState } from "react";
import { Link, NavLink, useLocation, useNavigate } from "react-router";

import type { SearchResults } from "../types";
import { signOut, useApi, useDebounced } from "../api";
import { serverTitle, shownName } from "../format";
import { t } from "../i18n";
import { type Scope, sectionOf, serverLabel, useMe, useScope } from "../me";
import { useFrameTitle } from "../pageTitle";
import { setTheme, useTheme } from "../theme";
import { confirmLeaving } from "../unsaved";
import { Avatar, LanguageButton, PlayerName, SearchIcon, SignOutIcon, ThemeIcon } from "./bits";
import { usePhone } from "./media";
import { PhoneTabs, type Section } from "./PhoneTabs";
import { useScrollEdges } from "./scrollEdges";
import { RoleBadge, ServerSwitcher, useToast } from "./ui";
import { BrandMark, Drift, KeepScene } from "./Winter";

// What the bot knows across servers (people, settings, the translation log) is for its owners.
// The ones with a `tab` are a phone's tabs, four at most; it finds the others behind "More".
const EVERYTHING: Section[] = [
  { to: "/", label: t("Overview", "Огляд"), end: true, tab: "keep" },
  { to: "/users", label: t("Users", "Користувачі"), tab: "person" },
  { to: "/servers", label: t("Servers", "Сервери"), tab: "banner" },
  { to: "/players", label: t("Players", "Гравці"), tab: "players" },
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
    { to: scope.base, label: t("Overview", "Огляд"), end: true, tab: "keep" },
    { to: `${scope.base}/players`, label: t("Players", "Гравці"), tab: "players" },
    { to: `${scope.base}/codes`, label: t("Codes", "Коди"), tab: "codes" },
    { to: `${scope.base}/redemptions`, label: t("Redemptions", "Активації") },
    // Game data of the server's kingdom, for every member.
    { to: `${scope.base}/calendar`, label: t("Calendar", "Календар"), tab: "calendar" },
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

const MINE: Section = { to: "/me/players", label: t("My accounts", "Мої акаунти") };

/** The section an address belongs to, for the tab's title: the longest one that holds it. */
function currentSection(sections: Section[], pathname: string): Section | undefined {
  const holds = (section: Section) =>
    section.end ? pathname === section.to || pathname === `${section.to}/` : pathname === section.to || pathname.startsWith(`${section.to}/`);
  return [...sections, MINE].filter(holds).sort((a, b) => b.to.length - a.to.length)[0];
}

/**
 * After a move to another page, focus goes to its heading, so a screen reader says where the
 * visitor is and Tab starts from the top of the new page (not from the link in the menu). A
 * page loaded in parts may show its heading a moment later: it is waited for, a few seconds at
 * most. Something on the page that took focus itself (a drawer, a dialog) keeps it.
 */
function focusPageHeading(content: HTMLElement | null): (() => void) | undefined {
  if (!content) return undefined;
  const settle = (): boolean => {
    const active = document.activeElement;
    if ((active && active !== document.body && content.contains(active)) || document.querySelector("dialog[open]")) return true;
    const heading = content.querySelector<HTMLElement>("h1");
    if (!heading) return false;
    if (!heading.hasAttribute("tabindex")) heading.tabIndex = -1;
    heading.focus({ preventScroll: true });
    return true;
  };
  if (settle()) return undefined;
  const observer = new MutationObserver(() => {
    if (settle()) stop();
  });
  const timer = setTimeout(() => stop(), 4000);
  function stop() {
    observer.disconnect();
    clearTimeout(timer);
  }
  observer.observe(content, { childList: true, subtree: true });
  return stop;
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
      // By the key's place too: on a Ukrainian layout K types "л".
      if (((event.key.toLowerCase() === "k" || event.code === "KeyK") && (event.metaKey || event.ctrlKey)) || (event.key === "/" && !typing)) {
        event.preventDefault();
        setSearching(true);
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [canSearch]);

  // A phone's tabs take the place of the rail and of the bar's tools. In no server there are
  // a section or two and no switcher to make room for: the strip and the bar do.
  const tabs = usePhone() && scope.kind !== "none";

  // On a narrow screen the sections are a strip that scrolls sideways: the current one is
  // brought to its middle (not to an edge, where the fade would cover it).
  const sections = useRef<HTMLElement>(null);
  const { pathname } = useLocation();
  useEffect(() => {
    const strip = sections.current;
    const current = strip?.querySelector<HTMLElement>('[aria-current="page"]');
    if (!strip || !current || strip.scrollWidth <= strip.clientWidth) return;
    const box = strip.getBoundingClientRect();
    const item = current.getBoundingClientRect();
    strip.scrollBy({ left: item.left + item.width / 2 - (box.left + box.width / 2) });
  }, [pathname, tabs]);

  // The strip fades out on each side that has more to scroll to, so it shows that it scrolls.
  // Marked again on every page: another server or role may list other sections.
  useScrollEdges(sections, `${pathname} ${tabs}`);

  // A move to another page (not a drawer or a filter of this one) focuses its heading.
  const content = useRef<HTMLDivElement>(null);
  const section = sectionOf(pathname);
  const sectionShown = useRef(section);
  useEffect(() => {
    if (sectionShown.current === section) return;
    sectionShown.current = section;
    return focusPageHeading(content.current);
  }, [section]);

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
  // The tab's title: the section and the server ("Players · Kingdom 812 · FKA").
  useFrameTitle(currentSection(shownSections, pathname)?.label ?? null, scope.server ? serverLabel(scope.server) : null);

  const theme = useTheme();
  const toast = useToast();
  const note = whoNote(scope);
  const themeLabel = theme === "dark" ? t("Switch to the light theme", "Увімкнути світлу тему") : t("Switch to the dark theme", "Увімкнути темну тему");
  const flipTheme = () => setTheme(theme === "dark" ? "light" : "dark");
  const leave = () => {
    if (confirmLeaving()) void signOut();
  };

  return (
    <div className={tabs ? "app with-tabs" : "app"}>
      {/* The way past the menu from the keyboard: seen only while it has focus. */}
      <a
        className="skip"
        href="#content"
        onClick={(event) => {
          // Moves the focus alone: the address stays the page's own.
          event.preventDefault();
          focusPageHeading(content.current);
        }}
      >
        {t("Skip the menu", "Пропустити меню")}
      </a>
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
        {!tabs && (
          <div className="bar-tools">
            {/* Names the theme it switches to; the icon turns with the theme on screen. */}
            <button type="button" className={`icon-button theme-button ${theme}`} aria-label={themeLabel} title={themeLabel} onClick={flipTheme}>
              <ThemeIcon />
            </button>
            <LanguageButton short />
            {/* Who is signed in, and their role here. A narrow screen shows the picture and the
                role's sign only; a tap tells the name and what the role allows (no hover there). */}
            <button type="button" className="who" title={note} onClick={() => toast.info(note ? `${me.name}. ${note}.` : me.name)}>
              <Avatar src={me.avatar} name={me.name} size={24} />
              <span className="who-name">
                <PlayerName name={me.name} />
              </span>
              {scope.role && <RoleBadge role={scope.role} />}
            </button>
            {/* A narrow screen shows the door alone; the words stay for screen readers. */}
            <button type="button" className="link-button sign-out" title={t("Sign out", "Вийти")} onClick={leave}>
              <SignOutIcon />
              <span>{t("Sign out", "Вийти")}</span>
            </button>
          </div>
        )}
      </header>
      {!tabs && (
        /* Wide screens: the sky down the left side, with the sections and the keep. Narrow ones: only the sections, as a strip. */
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
            <NavLink to={MINE.to}>{MINE.label}</NavLink>
          </nav>
          <KeepScene crop="keep" className="scene rail-scene" />
        </div>
      )}
      <div className="content" id="content" ref={content}>
        {children}
      </div>
      {tabs && (
        <PhoneTabs sections={shownSections} mine={MINE}>
          <div className="sheet-who">
            <Avatar src={me.avatar} name={me.name} size={40} />
            <p>
              <span className="primary">
                <PlayerName name={me.name} />
              </span>
              {note && <span className="sub">{note}.</span>}
            </p>
            <button type="button" className="button" onClick={leave}>
              <SignOutIcon />
              {t("Sign out", "Вийти")}
            </button>
          </div>
          <div className="sheet-tools">
            {/* The theme last: a second tap on More lands there, and one more takes it back. */}
            <LanguageButton />
            <button type="button" className={`button theme-button ${theme}`} aria-label={themeLabel} onClick={flipTheme}>
              <ThemeIcon />
              {theme === "dark" ? t("Light theme", "Світла тема") : t("Dark theme", "Темна тема")}
            </button>
          </div>
        </PhoneTabs>
      )}
      {searching && canSearch && <Palette scope={scope} onClose={() => setSearching(false)} />}
    </div>
  );
}

/** What the visitor's role lets them do here, for the hint over their name. */
function whoNote(scope: Scope): string | undefined {
  if (scope.role === "owner") return t("You are one of the bot owners: you see and change everything, in every server", "Ви один із власників бота: бачите й змінюєте все на кожному сервері");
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
      label: shownName(player.name) ?? player.playerId,
      note: [player.playerId, player.kingdom && t(`kingdom ${player.kingdom}`, `королівство ${player.kingdom}`)].filter(Boolean).join(", "),
      to: `${base}/players/${encodeURIComponent(player.playerId)}`,
    })),
    ...results.users.map((user) => ({
      group: t("Users", "Користувачі"),
      label: shownName(user.displayName) ?? user.username,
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

/**
 * The search over the page: a <dialog> opened with showModal, like the site's other dialogs,
 * so the browser keeps focus inside and the page behind out of reach. Closing it without
 * opening a result gives focus back to where it was (the search button).
 */
function Palette({ scope, onClose }: { scope: Scope; onClose: () => void }) {
  // Only an owner's search over everything also finds Discord users and servers.
  const admin = scope.kind === "all";
  const navigate = useNavigate();
  const [text, setText] = useState("");
  const [index, setIndex] = useState(0);
  const dialog = useRef<HTMLDialogElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const listId = useId();
  const term = useDebounced(text.trim(), 180);
  const results = useApi<SearchResults>(term.length >= 2 ? `${scope.api}/search?q=${encodeURIComponent(term)}` : null);
  const hits = useMemo(() => (results.data && term.length >= 2 ? toHits(results.data, scope.base) : []), [results.data, term, scope.base]);
  const groups = useMemo(() => {
    const list: { name: string; hits: { hit: Hit; position: number }[] }[] = [];
    hits.forEach((hit, position) => {
      const last = list[list.length - 1];
      if (last && last.name === hit.group) last.hits.push({ hit, position });
      else list.push({ name: hit.group, hits: [{ hit, position }] });
    });
    return list;
  }, [hits]);

  // Where focus was: given back when the palette closes without going anywhere.
  const cameFrom = useRef<Element | null>(null);
  const opened = useRef(false);
  useEffect(() => {
    const element = dialog.current;
    cameFrom.current = document.activeElement;
    if (element && !element.open) element.showModal();
    input.current?.focus();
    return () => {
      if (element?.open) element.close();
      const back = cameFrom.current;
      if (!opened.current && back instanceof HTMLElement && back.isConnected) back.focus({ preventScroll: true });
    };
  }, []);
  useEffect(() => setIndex(0), [hits]);
  // The highlighted result stays in view while the arrows move through a long list.
  useEffect(() => {
    document.getElementById(`${listId}-${index}`)?.scrollIntoView({ block: "nearest" });
  }, [index, listId]);

  const open = (hit: Hit) => {
    opened.current = true;
    navigate(hit.to);
    onClose();
  };
  // While the answer for what is typed is on its way the list is still of the text before it.
  // Enter waits for the answer then, and opens its first result.
  const fresh = !results.loading && text.trim() === term;
  const [entered, setEntered] = useState(false);
  useEffect(() => {
    if (!entered || !fresh) return;
    setEntered(false);
    if (hits[0]) open(hits[0]);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [entered, fresh, hits]);
  const listed = term.length >= 2 && !results.error && hits.length > 0;

  return (
    <dialog
      ref={dialog}
      className="palette-dialog"
      aria-label={t("Search", "Пошук")}
      onCancel={(event) => {
        // Escape: closed by the state above, not by the browser alone.
        event.preventDefault();
        onClose();
      }}
      onMouseDown={(event) => event.target === event.currentTarget && onClose()}
    >
      <div className="palette">
        <div className="palette-input">
          <SearchIcon />
          <input
            ref={input}
            value={text}
            role="combobox"
            // A phone must not "correct" a player's name or a code.
            autoComplete="off"
            autoCapitalize="none"
            autoCorrect="off"
            spellCheck={false}
            enterKeyHint="go"
            aria-expanded={listed}
            aria-controls={listId}
            aria-autocomplete="list"
            aria-activedescendant={listed && hits[index] ? `${listId}-${index}` : undefined}
            placeholder={admin ? t("Player name, ID, @user or code", "Ім'я гравця, ID, @користувач або код") : t("Player name, ID or code", "Ім'я гравця, ID або код")}
            aria-label={t("What to find", "Що шукати")}
            onChange={(event) => {
              setText(event.target.value);
              setEntered(false);
            }}
            onKeyDown={(event) => {
              if (event.key === "ArrowDown") {
                event.preventDefault();
                setIndex((value) => Math.min(value + 1, hits.length - 1));
              } else if (event.key === "ArrowUp") {
                event.preventDefault();
                setIndex((value) => Math.max(value - 1, 0));
              } else if (event.key === "Enter") {
                event.preventDefault();
                if (!fresh) setEntered(true);
                else if (hits[index]) open(hits[index]);
              }
            }}
          />
          {/* A phone has no Escape, and its keyboard leaves nothing beside the search to press. */}
          <button type="button" className="link-button palette-close" onClick={onClose}>
            {t("Close", "Закрити")}
          </button>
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
          <p className="palette-hint" role="status">
            {results.error}
          </p>
        ) : hits.length === 0 ? (
          <p className="palette-hint" role="status">
            {results.loading ? t("Searching…", "Шукаю…") : t(`Nothing found for “${term}”.`, `Нічого не знайдено за запитом «${term}».`)}
          </p>
        ) : (
          // Focus stays in the box; the arrows move the highlight, which the box announces.
          <div className={fresh ? "palette-results" : "palette-results stale"} role="listbox" id={listId} aria-label={t("Results", "Результати")}>
            {groups.map((group, at) => (
              <div key={group.name} role="group" aria-labelledby={`${listId}-group-${at}`}>
                <div className="palette-group" id={`${listId}-group-${at}`} role="presentation">
                  {group.name}
                </div>
                {group.hits.map(({ hit, position }) => (
                  <div
                    key={hit.to}
                    id={`${listId}-${position}`}
                    role="option"
                    className="palette-item"
                    aria-selected={position === index}
                    onMouseEnter={() => setIndex(position)}
                    onMouseDown={(event) => event.preventDefault()}
                    onClick={() => open(hit)}
                  >
                    <span>
                      <bdi>{hit.label}</bdi>
                    </span>
                    <span>{hit.note}</span>
                  </div>
                ))}
              </div>
            ))}
          </div>
        )}
      </div>
    </dialog>
  );
}
