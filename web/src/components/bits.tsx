import { type ReactNode, useState } from "react";

import { dateTime, num, relative } from "../format";
import { OTHER_LANG, switchLanguage, t } from "../i18n";

export function Tag({ tone, children }: { tone?: "good" | "warn" | "bad" | "quiet"; children: ReactNode }) {
  return <span className={tone ? `tag ${tone}` : "tag"}>{children}</span>;
}

/** A relative time whose exact moment shows on hover. */
export function When({ iso }: { iso: string | null }) {
  if (!iso) return <span className="dim">{t("none", "немає")}</span>;
  return <time dateTime={iso} title={dateTime(iso)}>{relative(iso)}</time>;
}

/** A picture served by the site, or the first letter of the name when there is none. */
export function Avatar({ src, name, size = 32, square = false }: { src: string | null; name: string; size?: number; square?: boolean }) {
  const [failed, setFailed] = useState<string | null>(null);
  const letter = Array.from(name.trim())[0]?.toUpperCase() ?? "?";
  return (
    <span className={square ? "avatar square" : "avatar"} style={{ width: size, height: size, fontSize: Math.round(size * 0.42) }} aria-hidden="true">
      {src && failed !== src ? <img src={src} alt="" loading="lazy" decoding="async" onError={() => setFailed(src)} /> : letter}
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

/** An id that copies itself when clicked. */
export function CopyId({ value }: { value: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      className="copy-id"
      title={t("Copy", "Скопіювати")}
      onClick={(event) => {
        event.stopPropagation();
        void navigator.clipboard.writeText(value).then(() => {
          setCopied(true);
          setTimeout(() => setCopied(false), 1200);
        });
      }}
    >
      {copied ? t("Copied", "Скопійовано") : value}
    </button>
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

/** A change that cannot be taken back: the first press asks, the second one does it. */
export function ConfirmButton({
  label,
  question,
  confirmLabel,
  onConfirm,
}: {
  label: string;
  question: string;
  confirmLabel: string;
  onConfirm: () => Promise<unknown>;
}) {
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();

  if (!asking) {
    return (
      <button type="button" className="button" onClick={() => setAsking(true)}>
        {label}
      </button>
    );
  }
  return (
    <span className="confirm" role="group" aria-label={question}>
      <span>{error ?? question}</span>
      <button
        type="button"
        className="button danger"
        disabled={busy}
        onClick={() => {
          setBusy(true);
          setError(undefined);
          onConfirm()
            .then(() => setAsking(false))
            .catch((failure: unknown) => setError(failure instanceof Error ? failure.message : String(failure)))
            .finally(() => setBusy(false));
        }}
      >
        {busy ? t("Saving…", "Зберігаю…") : confirmLabel}
      </button>
      <button type="button" className="button" disabled={busy} onClick={() => setAsking(false)}>
        {t("No, keep it", "Ні, залишити")}
      </button>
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

export function Failure({ message, retry }: { message: string; retry: () => void }) {
  return (
    <div className="state" role="alert">
      <strong>{t("Couldn't load", "Не вдалося завантажити")}</strong>
      {message}
      <div>
        <button type="button" className="button" onClick={retry}>
          {t("Try again", "Спробувати ще раз")}
        </button>
      </div>
    </div>
  );
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="state">
      <strong>{title}</strong>
      {children}
    </div>
  );
}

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
  return (
    <div className="pager">
      <span className="count">
        {num(from)}–{num(to)} {t("of", "з")} {num(total)}
      </span>
      <div className="pager-buttons">
        <button type="button" className="button" disabled={offset === 0} onClick={() => onChange(Math.max(0, offset - limit))}>
          {t("Previous", "Попередні")}
        </button>
        <button type="button" className="button" disabled={to >= total} onClick={() => onChange(offset + limit)}>
          {t("Next", "Наступні")}
        </button>
      </div>
    </div>
  );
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
