import { type ReactNode, useEffect, useState } from "react";

import { dateTime, num, relative, shownName } from "../format";
import { OTHER_LANG, switchLanguage, t } from "../i18n";
// ui.tsx imports pieces from here too; both only use each other inside components, at render.
import { Button, useToast } from "./ui";

/** A state: its word, with a shape before it for each tone. */
export function Tag({ tone, children }: { tone?: "good" | "warn" | "bad" | "quiet"; children: ReactNode }) {
  return <span className={tone ? `tag ${tone}` : "tag"}>{children}</span>;
}

/** Of a deleted role only the id is left; the bot's answers call it so. */
const DELETED_ROLE = /^(@deleted role|\d{17,20})$/;

/** "@Officers", from a role's name with or without the "@". */
export function mentionLabel(name: string): string {
  if (DELETED_ROLE.test(name)) return t("a deleted role", "видалена роль");
  return name.startsWith("@") ? name : `@${name}`;
}

/** A Discord role a message calls, drawn as Discord draws it. */
export function Mention({ name }: { name: string }) {
  return <span className={DELETED_ROLE.test(name) ? "dim" : "mention"}>{mentionLabel(name)}</span>;
}

/**
 * A player's, an alliance's or a Discord name. It keeps its own direction (an Arabic name reads
 * from the right and is cut at its end), and one nobody can see becomes `none`.
 */
export function PlayerName({ name, none = t("No name", "Без імені") }: { name: string | null | undefined; none?: string }) {
  return <bdi>{shownName(name) ?? none}</bdi>;
}

/** A relative time whose exact moment shows on hover. */
export function When({ iso }: { iso: string | null }) {
  if (!iso) return <span className="dim">{t("none", "немає")}</span>;
  return <time dateTime={iso} title={dateTime(iso)}>{relative(iso)}</time>;
}

// A picture the bot has not downloaded yet is a 404: asked again after these waits, then left.
const RETRY_SECONDS = [15, 30, 60, 120, 240];

/**
 * A picture served by the site. Without one (or while it is missing) the `fallback`
 * picture, else the first letter of the name.
 */
export function Avatar({
  src,
  name,
  size = 32,
  square = false,
  fallback,
}: {
  src: string | null;
  name: string;
  size?: number;
  square?: boolean;
  fallback?: string;
}) {
  const [miss, setMiss] = useState({ src: "", tries: 0, failed: false });
  // A new address starts afresh.
  const current = miss.src === src ? miss : { src: src ?? "", tries: 0, failed: false };

  useEffect(() => {
    if (!src || !current.failed || current.tries >= RETRY_SECONDS.length) return;
    const timer = window.setTimeout(
      () => setMiss({ src, tries: current.tries + 1, failed: false }),
      RETRY_SECONDS[current.tries] * 1000,
    );
    return () => window.clearTimeout(timer);
  }, [src, current.failed, current.tries]);

  const letter = Array.from(name.trim())[0]?.toUpperCase() ?? "?";
  // A retry has an address of its own, so the browser asks the server again.
  const address = src && current.tries ? `${src}${src.includes("?") ? "&" : "?"}retry=${current.tries}` : src;
  return (
    <span className={square ? "avatar square" : "avatar"} style={{ width: size, height: size, fontSize: Math.round(size * 0.42) }} aria-hidden="true">
      {address && !current.failed ? (
        <img
          key={address}
          src={address}
          alt=""
          loading="lazy"
          decoding="async"
          onError={() => setMiss({ src: src ?? "", tries: current.tries, failed: true })}
        />
      ) : fallback ? (
        <img src={fallback} alt="" decoding="async" />
      ) : (
        letter
      )}
    </span>
  );
}

/** A name with its picture before it, for a table cell or a list. */
export function Named({ picture, children }: { picture: ReactNode; children: ReactNode }) {
  return (
    <span className="named">
      {picture}
      <span className="named-text">{children}</span>
    </span>
  );
}

/**
 * An id or a code that copies itself when pressed. The icon says what a press does (a tooltip
 * never shows on a phone), the button is read out as "Copy <value>", and "Copied" is said in
 * a live region. A browser that refuses the clipboard gets the value in a message to copy by hand.
 */
export function CopyId({ value }: { value: string }) {
  const [copied, setCopied] = useState(false);
  const toast = useToast();
  useEffect(() => {
    if (!copied) return;
    const timer = setTimeout(() => setCopied(false), 1500);
    return () => clearTimeout(timer);
  }, [copied]);
  return (
    <span className="copy-id-wrap">
      <button
        type="button"
        className="copy-id"
        aria-label={t(`Copy ${value}`, `Скопіювати ${value}`)}
        title={t("Copy", "Скопіювати")}
        onClick={(event) => {
          event.stopPropagation();
          // Older in-app browsers have no clipboard at all; others may refuse it.
          Promise.resolve()
            .then(() => navigator.clipboard.writeText(value))
            .then(
              () => setCopied(true),
              () => toast.bad(t(`Couldn't copy. Select it and copy it by hand: ${value}`, `Не вдалося скопіювати. Виділіть і скопіюйте вручну: ${value}`)),
            );
        }}
      >
        <span className="copy-id-value">{value}</span>
        {copied ? <TickIcon /> : <CopyIcon />}
      </button>
      <span className="copy-id-done" role="status">
        {copied ? t("Copied", "Скопійовано") : ""}
      </span>
    </span>
  );
}

/** Successful against failed, as one thin split bar. */
export function Ratio({ ok, failed }: { ok: number; failed: number }) {
  const total = ok + failed;
  return (
    <span className="ratio" aria-hidden="true">
      {total === 0 ? (
        <i className="none" />
      ) : (
        <>
          {ok > 0 && <i className="ok" style={{ flex: ok }} />}
          {failed > 0 && <i className="fail" style={{ flex: failed }} />}
        </>
      )}
    </span>
  );
}

export function Loading({ lines = 6 }: { lines?: number }) {
  return (
    <div className="skeleton" role="status" aria-label={t("Loading", "Завантаження")}>
      {Array.from({ length: lines }, (_, index) => (
        <i key={index} />
      ))}
    </div>
  );
}

/**
 * A load that failed, with the way to ask again. A lost connection that comes back asks again
 * by itself, once. `busy` keeps the button busy while the page asks.
 */
export function Failure({ message, retry, busy = false }: { message: string; retry: () => void; busy?: boolean }) {
  useEffect(() => {
    window.addEventListener("online", retry, { once: true });
    return () => window.removeEventListener("online", retry);
  }, [retry]);
  return (
    <div className="state failed" role="alert">
      <strong>{t("Couldn't load", "Не вдалося завантажити")}</strong>
      {message}
      <div>
        <Button busy={busy} onClick={retry}>
          {t("Try again", "Спробувати ще раз")}
        </Button>
      </div>
    </div>
  );
}

/**
 * Nothing to show. `actions` are the ways on: buttons or links, the main one first. A list
 * inside a section that already has a heading says "none" in one muted line instead:
 * <p className="empty-line">…</p>.
 */
export function Empty({ title, children, actions }: { title: string; children?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="state">
      <strong>{title}</strong>
      {children}
      {actions && <div className="state-actions">{actions}</div>}
    </div>
  );
}

/** The last page's offset when `offset` is past the end of a list that is not empty (its last rows were removed), else null. */
export function pastTheEnd(list: { rows: unknown[]; total: number } | undefined, offset: number, limit: number): number | null {
  if (!list || list.rows.length > 0 || list.total === 0 || offset === 0) return null;
  return Math.floor((list.total - 1) / limit) * limit;
}

/** The deepest offset the API serves (`MAX_OFFSET` in api/reads.py): past it every page is the same one. */
const DEEPEST_OFFSET = 10_000;

export function Pager({
  total,
  offset,
  limit,
  onChange,
}: {
  total: number;
  offset: number;
  limit: number;
  onChange: (offset: number) => void;
}) {
  if (total <= limit && offset === 0) return null;
  const from = total === 0 ? 0 : offset + 1;
  const to = Math.min(offset + limit, total);
  const deepest = offset + limit > DEEPEST_OFFSET;
  return (
    <div className="pager">
      <span className="count">
        {num(from)}–{num(to)} {t("of", "з")} {num(total)}
        {deepest && to < total && t(". Older ones: narrow the list with a filter.", ". Давніші — звузьте список фільтром.")}
      </span>
      <div className="pager-buttons">
        <Button disabled={offset === 0} onClick={() => onChange(Math.max(0, offset - limit))}>
          {t("Previous", "Попередні")}
        </Button>
        <Button disabled={to >= total || deepest} onClick={() => onChange(offset + limit)}>
          {t("Next", "Наступні")}
        </Button>
      </div>
    </div>
  );
}

/**
 * How far down the window the top of `element` must be to be seen: its scroll-margin-top,
 * which the CSS sets to the height of the sticky bar (and section strip) above it.
 */
export function stuckAbove(element: Element): number {
  return parseFloat(getComputedStyle(element).scrollMarginTop) || 0;
}

/** Switches between English and Ukrainian. It names the other language, in that language. */
export function LanguageButton({ short = false }: { short?: boolean }) {
  const ukrainian = OTHER_LANG === "uk";
  return (
    <button
      type="button"
      className="link-button lang"
      lang={OTHER_LANG}
      title={ukrainian ? "Перейти на українську" : "Switch to English"}
      aria-label={ukrainian ? "Перейти на українську" : "Switch to English"}
      onClick={switchLanguage}
    >
      {short ? (ukrainian ? "UA" : "EN") : ukrainian ? "Українською" : "In English"}
    </button>
  );
}

export function CloseIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" aria-hidden="true">
      <path d="M3.5 3.5l9 9M12.5 3.5l-9 9" />
    </svg>
  );
}

export function SearchIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" aria-hidden="true">
      <circle cx="7" cy="7" r="4.5" />
      <path d="M10.5 10.5L14 14" />
    </svg>
  );
}

export function SignOutIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M6.5 2.5h-3a1 1 0 0 0-1 1v9a1 1 0 0 0 1 1h3M10.5 5l3 3-3 3M13.5 8h-7" />
    </svg>
  );
}

export function ThemeIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
      <circle cx="8" cy="8" r="6" fill="none" stroke="currentColor" strokeWidth="1.6" />
      <path d="M8 2a6 6 0 010 12z" fill="currentColor" />
    </svg>
  );
}

export function SortIcon({ descending }: { descending: boolean }) {
  return (
    <svg width="9" height="9" viewBox="0 0 10 10" fill="currentColor" aria-hidden="true">
      {descending ? <path d="M1 3h8L5 8z" /> : <path d="M1 7h8L5 2z" />}
    </svg>
  );
}

/** The direction of a phone list's order, apart from the arrow of the select beside it: lines, and which way they run. */
export function OrderIcon({ descending }: { descending: boolean }) {
  return (
    <svg width="20" height="20" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {descending ? <path d="M10 5h7.5M10 10h5M10 15h2.5" /> : <path d="M10 5h2.5M10 10h5M10 15h7.5" />}
      {descending ? <path d="M5 4v12M2.5 13.5 5 16l2.5-2.5" /> : <path d="M5 16V4M2.5 6.5 5 4l2.5 2.5" />}
    </svg>
  );
}

export function CopyIcon() {
  return (
    <svg className="copy-id-icon" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" aria-hidden="true">
      <rect x="5.5" y="5.5" width="8" height="8" rx="1.5" />
      <path d="M10.5 3.5v-.5a1 1 0 0 0-1-1h-6a1 1 0 0 0-1 1v6a1 1 0 0 0 1 1h.5" />
    </svg>
  );
}

export function TickIcon() {
  return (
    <svg className="copy-id-icon" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M3 8.4l3.2 3.2L13 4.6" />
    </svg>
  );
}
