// Pieces for pages that change things: buttons, form controls, dialogs, toasts, the bar
// for ticked rows, the role badge and the server switcher. Styles: "pieces for changing
// things" in styles.css. `npm run dev` shows all of them at /kit (pages/Kit.tsx).
//
// How they go together:
//
//   const toast = useToast();                       // <ToastProvider> is mounted in main.tsx
//   <Button variant="primary" busy={saving} onClick={save}>{t("Add player", "Додати гравця")}</Button>
//   <Modal open={adding} title={…} onClose={…} footer={<><Button …/><Button variant="primary" …/></>}>
//     <div className="form"><TextField label={…} hint={…} error={…} value={…} onChange={…} /></div>
//   </Modal>
//   <ConfirmDialog open={removing} destructive title={…} confirmLabel={t("Remove", "Вилучити")}
//     onConfirm={() => send(…).then(() => toast.good(t("Removed", "Вилучено")))} onClose={…}>…</ConfirmDialog>
//   <Table … picked={picked} onPick={setPicked} pickLabel={(row) => row.name} />
//   <BulkBar count={picked.size} label={plural(picked.size, …)} onClear={() => setPicked(new Set())}>…</BulkBar>
//   <Shell switcher={<ServerSwitcher servers={…} currentId={…} onPick={…} />}>
//
// Empty and failed states are `Empty` (with `actions`) and `Failure` in bits.tsx; a change
// that can't be taken back asks in a `ConfirmDialog` with `destructive`, never inline.
import {
  type ButtonHTMLAttributes,
  type InputHTMLAttributes,
  type ReactNode,
  type RefObject,
  type SelectHTMLAttributes,
  type TextareaHTMLAttributes,
  createContext,
  useCallback,
  useContext,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { createPortal } from "react-dom";

import { t } from "../i18n";
import { Avatar, CloseIcon } from "./bits";

// --- buttons ----------------------------------------------------------------------------

interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  /** primary: the one thing to do here. destructive: the press that removes something. */
  variant?: "primary" | "secondary" | "destructive";
  small?: boolean;
  /** The action is running: the button can't be pressed again and says so to screen readers. */
  busy?: boolean;
}

export function Button({ variant = "secondary", small = false, busy = false, disabled, className, children, type = "button", ...rest }: ButtonProps) {
  const classes = ["button", variant !== "secondary" && variant, small && "small", className].filter(Boolean).join(" ");
  return (
    <button type={type} className={classes} disabled={disabled || busy} aria-busy={busy || undefined} {...rest}>
      {busy && <Spinner />}
      {children}
    </button>
  );
}

/** A crystal that turns while something is saved; still under reduced motion. */
export function Spinner({ size = 14 }: { size?: number }) {
  return (
    <svg className="spinner" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round" aria-hidden="true">
      <path d="M12 3v18M4.2 7.5l15.6 9M4.2 16.5l15.6-9" />
    </svg>
  );
}

// --- form controls ----------------------------------------------------------------------

interface FieldText {
  label: string;
  /** What to enter, shown under the control. */
  hint?: string;
  /** Why the value was refused; replaces the hint and marks the control invalid. */
  error?: string;
  /** Something to know about the chosen value that does not stop it from being saved. */
  warning?: string;
}

/** For a box that takes a player's name, an ID or a code: the phone's keyboard leaves it as typed. */
export const AS_TYPED = { autoComplete: "off", autoCapitalize: "none", autoCorrect: "off", spellCheck: false } as const;

function FormField({ id, label, hint, error, warning, children }: FieldText & { id: string; children: ReactNode }) {
  return (
    <div className="form-field">
      <label htmlFor={id}>{label}</label>
      {children}
      {error ? (
        <span className="form-error" id={`${id}-note`} role="alert">
          {error}
        </span>
      ) : (
        (hint || warning) && (
          // One thing at a time: what is wrong now stands in for how to fill the field in.
          <span className={warning ? "form-warning" : "form-hint"} id={`${id}-note`}>
            {warning || hint}
          </span>
        )
      )}
    </div>
  );
}

export function TextField({ label, hint, error, warning, ...rest }: FieldText & Omit<InputHTMLAttributes<HTMLInputElement>, "className">) {
  const id = useId();
  return (
    <FormField id={id} label={label} hint={hint} error={error} warning={warning}>
      <input className="field" id={id} aria-invalid={error ? true : undefined} aria-describedby={error || hint || warning ? `${id}-note` : undefined} {...rest} />
    </FormField>
  );
}

export function TextArea({ label, hint, error, warning, ...rest }: FieldText & Omit<TextareaHTMLAttributes<HTMLTextAreaElement>, "className">) {
  const id = useId();
  return (
    <FormField id={id} label={label} hint={hint} error={error} warning={warning}>
      <textarea className="field" id={id} aria-invalid={error ? true : undefined} aria-describedby={error || hint || warning ? `${id}-note` : undefined} {...rest} />
    </FormField>
  );
}

/** A native select: `children` are its <option>s. */
export function SelectField({ label, hint, error, warning, children, ...rest }: FieldText & Omit<SelectHTMLAttributes<HTMLSelectElement>, "className">) {
  const id = useId();
  return (
    <FormField id={id} label={label} hint={hint} error={error} warning={warning}>
      <select className="field" id={id} aria-invalid={error ? true : undefined} aria-describedby={error || hint || warning ? `${id}-note` : undefined} {...rest}>
        {children}
      </select>
    </FormField>
  );
}

interface CheckboxProps {
  checked: boolean;
  onChange: (checked: boolean) => void;
  /** Some, not all, of what it stands for is ticked (the box at the head of a table). */
  indeterminate?: boolean;
  disabled?: boolean;
  /** The words beside the box. With `hideLabel` they are only read out (a box in a table row). */
  label: string;
  hideLabel?: boolean;
  hint?: string;
  /** A picture between the box and the words (an event's artwork). */
  picture?: ReactNode;
}

export function Checkbox({ checked, onChange, indeterminate = false, disabled, label, hideLabel = false, hint, picture }: CheckboxProps) {
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (input.current) input.current.indeterminate = indeterminate;
  }, [indeterminate]);

  const box = (
    <span className="check">
      <input
        ref={input}
        type="checkbox"
        checked={checked}
        disabled={disabled}
        aria-label={hideLabel ? label : undefined}
        onChange={(event) => onChange(event.target.checked)}
        onClick={(event) => event.stopPropagation()}
      />
      <i />
      <svg width="12" height="12" viewBox="0 0 12 12" fill="none" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path className="tick" d="M2.5 6.2l2.4 2.4 4.6-5" />
        <path className="dash" d="M2.8 6h6.4" />
      </svg>
    </span>
  );
  if (hideLabel) return box;
  return (
    <label className={["choice", picture !== undefined && "pictured", disabled && "disabled"].filter(Boolean).join(" ")}>
      {box}
      {picture}
      <span>
        {label}
        {hint && <span className="form-hint">{hint}</span>}
      </span>
    </label>
  );
}

interface SwitchProps {
  checked: boolean;
  /** Called with the wanted state. Takes effect at once, so save here and show `busy` meanwhile. */
  onChange: (checked: boolean) => void;
  label: string;
  hint?: string;
  disabled?: boolean;
  busy?: boolean;
}

/** On or off, applied at once (a checkbox is for a choice that a Save button applies). */
export function Switch({ checked, onChange, label, hint, disabled, busy = false }: SwitchProps) {
  const id = useId();
  const off = disabled || busy;
  return (
    <span className={off ? "choice disabled" : "choice"}>
      <button
        type="button"
        role="switch"
        className="switch"
        id={id}
        aria-checked={checked}
        aria-busy={busy || undefined}
        aria-describedby={hint ? `${id}-note` : undefined}
        disabled={off}
        onClick={() => onChange(!checked)}
      />
      <span>
        <label htmlFor={id}>{label}</label>
        {hint && (
          <span className="form-hint" id={`${id}-note`}>
            {hint}
          </span>
        )}
      </span>
    </span>
  );
}

// --- dialogs ----------------------------------------------------------------------------

// An open modal dialog covers the page and makes everything outside it unreachable, toasts
// included. So the dialogs that are open are known here, and <ToastProvider> shows its toasts
// inside the topmost one.
const openDialogs: HTMLDialogElement[] = [];
const dialogListeners = new Set<() => void>();
const dialogs = {
  subscribe(listener: () => void): () => void {
    dialogListeners.add(listener);
    return () => dialogListeners.delete(listener);
  },
  top: (): HTMLDialogElement | null => openDialogs[openDialogs.length - 1] ?? null,
  set(element: HTMLDialogElement, open: boolean): void {
    const at = openDialogs.indexOf(element);
    if (open === at >= 0) return;
    if (open) openDialogs.push(element);
    else openDialogs.splice(at, 1);
    for (const listener of dialogListeners) listener();
  },
};

interface ModalProps {
  open: boolean;
  title: string;
  /** Escape, the close button or a click outside. Ignore it while saving to keep the dialog open. */
  onClose: () => void;
  children: ReactNode;
  /** The buttons, the main one last. */
  footer?: ReactNode;
  wide?: boolean;
  /** Comes up from the foot of the screen, as wide as it is: a phone's menu (PhoneTabs.tsx). */
  sheet?: boolean;
}

/**
 * A dialog over the page. Focus goes to the element marked `data-autofocus` (else the first
 * control), stays inside while it is open and returns to where it was on close.
 */
export function Modal({ open, title, onClose, children, footer, wide = false, sheet = false }: ModalProps) {
  const dialog = useRef<HTMLDialogElement>(null);
  const titleId = useId();

  useEffect(() => {
    const element = dialog.current;
    if (!element) return;
    if (open && !element.open) {
      element.showModal();
      element.querySelector<HTMLElement>("[data-autofocus]")?.focus();
    } else if (!open && element.open) {
      element.close();
    }
    dialogs.set(element, open);
  }, [open]);

  // A dialog that changes its step takes the focused control away with the old step. Focus
  // then falls to the page behind: bring it back in, to the new step's main control.
  useEffect(() => {
    const element = dialog.current;
    if (!open || !element || !element.open || document.activeElement !== document.body) return;
    (element.querySelector<HTMLElement>("[data-autofocus]") ?? element.querySelector<HTMLElement>(".modal-foot button:last-child") ?? element).focus();
  });

  // A dialog taken off the page while open (its page went away) is no place for toasts.
  useEffect(() => {
    const element = dialog.current;
    return () => {
      if (element) dialogs.set(element, false);
    };
  }, []);

  return (
    <dialog
      ref={dialog}
      className={["modal", wide && "wide", sheet && "sheet"].filter(Boolean).join(" ")}
      aria-labelledby={titleId}
      onCancel={(event) => {
        // Escape: the owner decides (it may be saving).
        event.preventDefault();
        onClose();
      }}
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      {open && (
        <>
          <div className="modal-head">
            <h2 id={titleId}>{title}</h2>
            <button type="button" className="icon-button" onClick={onClose} aria-label={t("Close", "Закрити")}>
              <CloseIcon />
            </button>
          </div>
          <div className="modal-body">{children}</div>
          {footer && <div className="modal-foot">{footer}</div>}
        </>
      )}
    </dialog>
  );
}

interface ConfirmProps {
  open: boolean;
  title: string;
  /** What will happen, in a sentence or two. */
  children?: ReactNode;
  confirmLabel: string;
  cancelLabel?: string;
  /** The change can't be taken back: the confirm button turns red and focus starts on Cancel. */
  destructive?: boolean;
  /** Does it. While the promise runs the dialog stays open and busy; a rejection is shown in it. */
  onConfirm: () => Promise<unknown> | void;
  onClose: () => void;
}

export function ConfirmDialog({ open, title, children, confirmLabel, cancelLabel, destructive = false, onConfirm, onClose }: ConfirmProps) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();

  useEffect(() => {
    if (open) setError(undefined);
  }, [open]);

  const confirm = () => {
    setBusy(true);
    setError(undefined);
    Promise.resolve()
      .then(onConfirm)
      .then(onClose)
      .catch((failure: unknown) => setError(failure instanceof Error ? failure.message : String(failure)))
      .finally(() => setBusy(false));
  };

  return (
    <Modal
      open={open}
      title={title}
      onClose={() => {
        if (!busy) onClose();
      }}
      footer={
        <>
          {error && (
            <span className="modal-error" role="alert">
              {error}
            </span>
          )}
          <Button disabled={busy} onClick={onClose} data-autofocus={destructive ? "" : undefined}>
            {cancelLabel ?? t("Cancel", "Скасувати")}
          </Button>
          <Button variant={destructive ? "destructive" : "primary"} busy={busy} onClick={confirm} data-autofocus={destructive ? undefined : ""}>
            {confirmLabel}
          </Button>
        </>
      }
    >
      {children && <p>{children}</p>}
    </Modal>
  );
}

// --- toasts -----------------------------------------------------------------------------

type ToastTone = "good" | "bad" | "info";

interface ToastOptions {
  /** One more thing to do about it, e.g. Undo. */
  action?: { label: string; onClick: () => void };
}

interface ToastItem extends ToastOptions {
  id: number;
  tone: ToastTone;
  text: string;
}

export interface Toaster {
  /** It worked. Leaves by itself after a few seconds. */
  good: (text: string, options?: ToastOptions) => void;
  /** It didn't. Stays until dismissed. */
  bad: (text: string, options?: ToastOptions) => void;
  info: (text: string, options?: ToastOptions) => void;
}

const ToastContext = createContext<Toaster | null>(null);
const STAY_MS = 5000;
const MOST = 4;

/** Says what an action came to, from anywhere under <ToastProvider>. */
export function useToast(): Toaster {
  const toaster = useContext(ToastContext);
  if (!toaster) throw new Error("useToast outside <ToastProvider>");
  return toaster;
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([]);
  const next = useRef(1);

  const dismiss = useCallback((id: number) => setItems((current) => current.filter((item) => item.id !== id)), []);
  const toaster = useMemo<Toaster>(() => {
    const add = (tone: ToastTone) => (text: string, options?: ToastOptions) =>
      setItems((current) => [...current, { id: next.current++, tone, text, ...options }].slice(-MOST));
    return { good: add("good"), bad: add("bad"), info: add("info") };
  }, []);

  // Above an open dialog: inside it, the only place that can be seen and pressed then.
  const host = useSyncExternalStore(dialogs.subscribe, dialogs.top, () => null);
  const region = (
    // Always in the page, so screen readers announce what appears in it.
    <div className="toasts" role="region" aria-live="polite" aria-label={t("Messages", "Повідомлення")}>
      {items.map((item) => (
        <Toast key={item.id} item={item} onDismiss={dismiss} />
      ))}
    </div>
  );

  return (
    <ToastContext.Provider value={toaster}>
      {children}
      {host ? createPortal(region, host) : region}
    </ToastContext.Provider>
  );
}

function Toast({ item, onDismiss }: { item: ToastItem; onDismiss: (id: number) => void }) {
  // Reading or reaching for it keeps it on screen.
  const [held, setHeld] = useState(false);

  useEffect(() => {
    if (item.tone === "bad" || held) return;
    const timer = setTimeout(() => onDismiss(item.id), STAY_MS);
    return () => clearTimeout(timer);
  }, [item.id, item.tone, held, onDismiss]);

  return (
    <div
      className={`toast ${item.tone}`}
      role={item.tone === "bad" ? "alert" : "status"}
      onMouseEnter={() => setHeld(true)}
      onMouseLeave={() => setHeld(false)}
      onFocus={() => setHeld(true)}
      onBlur={() => setHeld(false)}
    >
      <svg className="toast-mark" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        {item.tone === "good" ? <path d="M3 8.4l3.2 3.2L13 4.6" /> : item.tone === "bad" ? <path d="M8 3v6M8 12.4v.2" /> : <path d="M8 7v5.5M8 3.6v.2" />}
      </svg>
      <span className="toast-text">
        {item.text}
        {item.action && (
          <button
            type="button"
            className="link-button"
            onClick={() => {
              item.action!.onClick();
              onDismiss(item.id);
            }}
          >
            {item.action.label}
          </button>
        )}
      </span>
      <button type="button" className="icon-button" onClick={() => onDismiss(item.id)} aria-label={t("Dismiss", "Закрити")}>
        <CloseIcon />
      </button>
    </div>
  );
}

// --- ticked rows ------------------------------------------------------------------------

interface BulkBarProps {
  /** How many rows are ticked; with none the bar is not shown. */
  count: number;
  /** The count in words: plural(count, ["player selected", "players selected"], […]). */
  label: string;
  onClear: () => void;
  /** What can be done with them: <Button>s. */
  children: ReactNode;
}

/**
 * For a bar stuck to the foot of the window (the bulk bar, the settings save bar): while
 * `shown`, it tells the page how tall the bar is, plus a gap (`--bottom-bar-space`), so toasts
 * rise above it instead of covering its buttons. A toast can come at any time (a failed
 * change, a finished import, a role that changed), and one that went wrong stays until closed.
 */
export function useBottomBarSpace(bar: RefObject<HTMLElement | null>, shown: boolean): void {
  useEffect(() => {
    const element = bar.current;
    if (!shown || !element) return;
    const root = document.documentElement;
    const observer = new ResizeObserver(() => root.style.setProperty("--bottom-bar-space", `${element.offsetHeight + 12}px`));
    observer.observe(element);
    return () => {
      observer.disconnect();
      root.style.removeProperty("--bottom-bar-space");
    };
  }, [bar, shown]);
}

/**
 * Put it right under the table whose rows are ticked (Table's `picked` / `onPick`). Toasts
 * rise above it while it is shown (useBottomBarSpace).
 */
export function BulkBar({ count, label, onClear, children }: BulkBarProps) {
  const bar = useRef<HTMLDivElement>(null);
  const shown = count > 0;
  useBottomBarSpace(bar, shown);
  if (!shown) return null;
  return (
    <div ref={bar} className="bulk-bar" role="region" aria-label={t("Actions for the selected rows", "Дії з вибраними рядками")}>
      <span className="bulk-count" role="status">
        {label}
      </span>
      <button type="button" className="link-button" onClick={onClear}>
        {t("Clear selection", "Зняти вибір")}
      </button>
      <div className="bulk-actions">{children}</div>
    </div>
  );
}

// --- roles ------------------------------------------------------------------------------

export type ServerRole = "owner" | "manager" | "member";

const ROLE_NAMES: Record<ServerRole, string> = {
  owner: t("owner", "власник"),
  manager: t("manager", "менеджер"),
  member: t("member", "учасник"),
};

/** Who someone is: the bot's owner, a manager of the server, or a member of it. */
export function RoleBadge({ role }: { role: ServerRole }) {
  return (
    <span className={`role-badge ${role}`}>
      <svg width="12" height="12" viewBox="0 0 12 12" fill="currentColor" aria-hidden="true">
        {role === "owner" ? (
          <path d="M1.5 9.5 1 3.6l2.9 2.2L6 2l2.1 3.8L11 3.6l-.5 5.9z" />
        ) : role === "manager" ? (
          <path d="M6 1 1.8 2.6v3.2c0 2.5 1.7 4.4 4.2 5.2 2.5-.8 4.2-2.7 4.2-5.2V2.6z" />
        ) : (
          <path d="M6 6a2.3 2.3 0 1 0 0-4.6A2.3 2.3 0 0 0 6 6zm0 1.2c-2.3 0-4.2 1.2-4.2 2.9v.9h8.4v-.9c0-1.7-1.9-2.9-4.2-2.9z" />
        )}
      </svg>
      {ROLE_NAMES[role]}
    </span>
  );
}

// --- server switcher --------------------------------------------------------------------

export interface ServerChoice {
  id: string;
  name: string;
  /** The site's own address of the server's icon; the first letter stands in without one. */
  icon: string | null;
  /** A line under the name, e.g. the kingdom. */
  note?: string;
  /** The visitor's role on this server, shown at the end of the row. */
  role?: ServerRole;
}

interface SwitcherProps {
  servers: ServerChoice[];
  /** The server the page shows; null is "all servers" (see `allLabel`). */
  currentId: string | null;
  onPick: (id: string | null) => void;
  /** Adds a first row for everything at once, for the one who may see it: t("All servers", "Усі сервери"). */
  allLabel?: string;
}

/**
 * The server the page is about, for the top bar: `<Shell switcher={…}>`. A button with the
 * server's icon and name; pressing it lists the visitor's servers. Up, Down, Home and End
 * move through the list, Enter picks, Escape closes.
 */
export function ServerSwitcher({ servers, currentId, onPick, allLabel }: SwitcherProps) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const listId = useId();

  const current = servers.find((server) => server.id === currentId);
  const title = current?.name ?? (currentId === null && allLabel ? allLabel : t("Choose a server", "Оберіть сервер"));
  const choices = servers.length + (allLabel ? 1 : 0);

  useEffect(() => {
    if (!open) return;
    // Start on the server in use.
    const options = list.current?.querySelectorAll<HTMLElement>('[role="option"]');
    (list.current?.querySelector<HTMLElement>('[aria-selected="true"]') ?? options?.[0])?.focus();

    const onDown = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", onDown);
    return () => document.removeEventListener("pointerdown", onDown);
  }, [open]);

  const close = (refocus: boolean) => {
    setOpen(false);
    if (refocus) button.current?.focus();
  };

  const pick = (id: string | null) => {
    close(true);
    if (id !== currentId) onPick(id);
  };

  const onListKey = (event: React.KeyboardEvent) => {
    const options = Array.from(list.current?.querySelectorAll<HTMLElement>('[role="option"]') ?? []);
    const at = options.indexOf(document.activeElement as HTMLElement);
    const go = (index: number) => {
      event.preventDefault();
      options[Math.max(0, Math.min(options.length - 1, index))]?.focus();
    };
    if (event.key === "ArrowDown") go(at + 1);
    else if (event.key === "ArrowUp") go(at - 1);
    else if (event.key === "Home") go(0);
    else if (event.key === "End") go(options.length - 1);
    else if (event.key === "Escape") {
      // Not the drawer's Escape as well.
      event.preventDefault();
      event.stopPropagation();
      close(true);
    } else if (event.key === "Tab") close(false);
  };

  return (
    <div className="switcher" ref={root}>
      <button
        ref={button}
        type="button"
        className="switcher-button"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        aria-label={`${t("Server", "Сервер")}: ${title}`}
        disabled={choices < 2 && Boolean(current)}
        onClick={() => setOpen((value) => !value)}
        onKeyDown={(event) => {
          if (event.key === "ArrowDown" && !open) {
            event.preventDefault();
            setOpen(true);
          }
        }}
      >
        {current ? <Avatar src={current.icon} name={current.name} size={26} square /> : <AllMark />}
        <span className="switcher-name">{title}</span>
        {(choices > 1 || !current) && <Chevron />}
      </button>
      {open && (
        <div className="switcher-list" id={listId} ref={list} role="listbox" aria-label={t("Your servers", "Ваші сервери")} onKeyDown={onListKey}>
          {allLabel && (
            <button type="button" role="option" className="switcher-option" aria-selected={currentId === null} onClick={() => pick(null)}>
              <AllMark />
              <span className="named-text">
                <span className="primary">{allLabel}</span>
              </span>
            </button>
          )}
          {servers.map((server) => (
            <button key={server.id} type="button" role="option" className="switcher-option" aria-selected={server.id === currentId} onClick={() => pick(server.id)}>
              <Avatar src={server.icon} name={server.name} size={30} square />
              <span className="named-text">
                <span className="primary">{server.name}</span>
                {server.note && <span className="sub">{server.note}</span>}
              </span>
              {server.role && <RoleBadge role={server.role} />}
            </button>
          ))}
          {choices === 0 && <p className="switcher-empty">{t("The bot isn't in any of your servers yet.", "Бота ще немає на жодному з ваших серверів.")}</p>}
        </div>
      )}
    </div>
  );
}

function Chevron() {
  return (
    <svg width="12" height="12" viewBox="0 0 12 12" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M2.5 4.5 6 8l3.5-3.5" />
    </svg>
  );
}

/** Stands where a server's icon would, for "all servers" or none chosen. */
function AllMark() {
  return (
    <span className="avatar square" style={{ width: 26, height: 26 }} aria-hidden="true">
      <svg width="14" height="14" viewBox="0 0 14 14" fill="currentColor">
        <rect x="1" y="1" width="5" height="5" rx="1.4" />
        <rect x="8" y="1" width="5" height="5" rx="1.4" />
        <rect x="1" y="8" width="5" height="5" rx="1.4" />
        <rect x="8" y="8" width="5" height="5" rx="1.4" />
      </svg>
    </span>
  );
}
