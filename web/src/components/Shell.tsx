import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { Link, NavLink, useNavigate } from "react-router";

import type { SearchResults } from "../types";
import { signOut, useApi, useDebounced } from "../api";
import { serverName } from "../format";
import { t } from "../i18n";
import { useMe } from "../me";
import { currentTheme, setTheme } from "../theme";
import { LanguageButton, SearchIcon, ThemeIcon } from "./bits";

// A user sees the game data; what the bot knows about people and servers is for admins.
const SECTIONS = [
  { to: "/", label: t("Overview", "Огляд") },
  { to: "/users", label: t("Users", "Користувачі"), adminOnly: true },
  { to: "/servers", label: t("Servers", "Сервери"), adminOnly: true },
  { to: "/players", label: t("Players", "Гравці") },
  { to: "/codes", label: t("Codes", "Коди") },
  { to: "/redemptions", label: t("Redemptions", "Активації") },
  { to: "/reminders", label: t("Reminders", "Нагадування"), adminOnly: true },
  { to: "/translations", label: t("Translations", "Переклади"), adminOnly: true },
];

const isMac = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform);

export function Shell({ children }: { children: ReactNode }) {
  const [searching, setSearching] = useState(false);
  const me = useMe();
  const admin = me.role === "admin";

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const typing = event.target instanceof HTMLElement && /^(INPUT|TEXTAREA|SELECT)$/.test(event.target.tagName);
      if ((event.key === "k" && (event.metaKey || event.ctrlKey)) || (event.key === "/" && !typing)) {
        event.preventDefault();
        setSearching(true);
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);

  return (
    <>
      <header className="bar">
        <Link to="/" className="brand" aria-label={t("FKA, home", "FKA, на головну")}>
          <span className="brand-mark" aria-hidden="true">
            <i />
            <i />
            <i />
          </span>
          FKA
        </Link>
        <nav className="nav" aria-label={t("Sections", "Розділи")}>
          {SECTIONS.filter((section) => admin || !section.adminOnly).map((section) => (
            <NavLink key={section.to} to={section.to} end={section.to === "/"}>
              {section.label}
            </NavLink>
          ))}
        </nav>
        <div className="bar-tools">
          <button type="button" className="search-open" onClick={() => setSearching(true)} aria-label={t("Search", "Пошук")}>
            <SearchIcon />
            <span>{admin ? t("Find a player, user or code", "Знайти гравця, користувача, код") : t("Find a player or code", "Знайти гравця або код")}</span>
            <kbd>{isMac ? "⌘K" : "Ctrl K"}</kbd>
          </button>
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
          <span className="who" title={admin ? t("You are an admin: you can change data", "Ви адміністратор: можете змінювати дані") : t("You can view data", "Ви можете переглядати дані")}>
            {me.name}
            {admin && <span className="role">{t("admin", "адмін")}</span>}
          </span>
          <button type="button" className="link-button sign-out" onClick={() => void signOut()}>
            {t("Sign out", "Вийти")}
          </button>
        </div>
      </header>
      {children}
      {searching && <Palette admin={admin} onClose={() => setSearching(false)} />}
    </>
  );
}

interface Hit {
  group: string;
  label: string;
  note: string;
  to: string;
}

function toHits(results: SearchResults): Hit[] {
  return [
    ...results.players.map((player) => ({
      group: t("Players", "Гравці"),
      label: player.name ?? player.playerId,
      note: [player.playerId, player.kingdom && t(`kingdom ${player.kingdom}`, `королівство ${player.kingdom}`)].filter(Boolean).join(", "),
      to: `/players/${encodeURIComponent(player.playerId)}`,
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
      to: `/codes/${encodeURIComponent(code.code)}`,
    })),
    ...results.guilds.map((guild) => ({
      group: t("Servers", "Сервери"),
      label: serverName(guild.kingdomId),
      note: guild.id,
      to: `/servers/${guild.id}`,
    })),
  ];
}

function Palette({ admin, onClose }: { admin: boolean; onClose: () => void }) {
  const navigate = useNavigate();
  const [text, setText] = useState("");
  const [index, setIndex] = useState(0);
  const input = useRef<HTMLInputElement>(null);
  const term = useDebounced(text.trim(), 180);
  const results = useApi<SearchResults>(term.length >= 2 ? `/search?q=${encodeURIComponent(term)}` : null);
  const hits = useMemo(() => (results.data && term.length >= 2 ? toHits(results.data) : []), [results.data, term]);

  useEffect(() => input.current?.focus(), []);
  useEffect(() => setIndex(0), [hits]);

  const open = (hit: Hit) => {
    navigate(hit.to);
    onClose();
  };

  return (
    <div className="scrim" onMouseDown={(event) => event.target === event.currentTarget && onClose()}>
      <div className="palette" role="dialog" aria-modal="true" aria-label={t("Search", "Пошук")}>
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
        {term.length < 2 ? (
          <p className="palette-hint">
            {admin
              ? t(
                  "Type at least two characters. Searches players, users, codes and servers.",
                  "Введіть щонайменше два символи. Шукає серед гравців, користувачів, кодів і серверів.",
                )
              : t(
                  "Type at least two characters. Searches players and codes.",
                  "Введіть щонайменше два символи. Шукає серед гравців і кодів.",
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
