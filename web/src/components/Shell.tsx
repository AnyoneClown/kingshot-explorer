import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { Link, NavLink, useNavigate } from "react-router";

import type { Me, SearchResults } from "../types";
import { useApi, useDebounced } from "../api";
import { serverName } from "../format";
import { currentTheme, setTheme } from "../theme";
import { SearchIcon, ThemeIcon } from "./bits";

const SECTIONS = [
  { to: "/", label: "Огляд" },
  { to: "/users", label: "Користувачі" },
  { to: "/servers", label: "Сервери" },
  { to: "/players", label: "Гравці" },
  { to: "/codes", label: "Коди" },
  { to: "/redemptions", label: "Активації" },
  { to: "/reminders", label: "Нагадування" },
  { to: "/translations", label: "Переклади" },
];

const isMac = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform);

export function Shell({ children }: { children: ReactNode }) {
  const [searching, setSearching] = useState(false);
  const me = useApi<Me>("/me");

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
        <Link to="/" className="brand" aria-label="FKA, на головну">
          <span className="brand-mark" aria-hidden="true">
            <i />
            <i />
            <i />
          </span>
          FKA
        </Link>
        <nav className="nav" aria-label="Розділи">
          {SECTIONS.map((section) => (
            <NavLink key={section.to} to={section.to} end={section.to === "/"}>
              {section.label}
            </NavLink>
          ))}
        </nav>
        <div className="bar-tools">
          <button type="button" className="search-open" onClick={() => setSearching(true)} aria-label="Пошук">
            <SearchIcon />
            <span>Знайти гравця, користувача, код</span>
            <kbd>{isMac ? "⌘K" : "Ctrl K"}</kbd>
          </button>
          <button
            type="button"
            className="icon-button"
            aria-label="Змінити тему"
            title="Світла або темна тема"
            onClick={() => setTheme(currentTheme() === "dark" ? "light" : "dark")}
          >
            <ThemeIcon />
          </button>
          {me.data && (
            <span className="who" title={me.data.email}>
              {me.data.email}
            </span>
          )}
        </div>
      </header>
      {children}
      {searching && <Palette onClose={() => setSearching(false)} />}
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
      group: "Гравці",
      label: player.name ?? player.playerId,
      note: [player.playerId, player.kingdom && `королівство ${player.kingdom}`].filter(Boolean).join(", "),
      to: `/players/${encodeURIComponent(player.playerId)}`,
    })),
    ...results.users.map((user) => ({
      group: "Користувачі",
      label: user.displayName ?? user.username,
      note: `@${user.username}`,
      to: `/users/${user.id}`,
    })),
    ...results.codes.map((code) => ({
      group: "Коди",
      label: code.code,
      note: "подарунковий код",
      to: `/codes/${encodeURIComponent(code.code)}`,
    })),
    ...results.guilds.map((guild) => ({
      group: "Сервери",
      label: serverName(guild.kingdomId),
      note: guild.id,
      to: `/servers/${guild.id}`,
    })),
  ];
}

function Palette({ onClose }: { onClose: () => void }) {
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
      <div className="palette" role="dialog" aria-modal="true" aria-label="Пошук">
        <input
          ref={input}
          value={text}
          placeholder="Ім'я гравця, ID, @користувач або код"
          aria-label="Що шукати"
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
          <p className="palette-hint">Введіть щонайменше два символи. Шукає серед гравців, користувачів, кодів і серверів.</p>
        ) : results.error ? (
          <p className="palette-hint">{results.error}</p>
        ) : hits.length === 0 ? (
          <p className="palette-hint">{results.loading ? "Шукаю…" : `Нічого не знайдено за запитом «${term}».`}</p>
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
