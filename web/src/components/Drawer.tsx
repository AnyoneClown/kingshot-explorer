import { type ReactNode, useEffect, useId, useRef, useSyncExternalStore } from "react";
import { useLocation } from "react-router";

import { CloseIcon } from "./bits";
import { t } from "../i18n";

interface Props {
  title: ReactNode;
  picture?: ReactNode;
  subtitle?: ReactNode;
  onClose: () => void;
  children: ReactNode;
}

// Below this width the drawer lies over the list (styles.css, "narrow screens"): it is then a
// dialog, and the list behind it is out of reach until it closes.
const OVER_THE_LIST = "(max-width: 1279px)";

function subscribeToWidth(listener: () => void): () => void {
  const query = matchMedia(OVER_THE_LIST);
  query.addEventListener("change", listener);
  return () => query.removeEventListener("change", listener);
}

const overTheList = (): boolean => matchMedia(OVER_THE_LIST).matches;

/**
 * The detail of one row, beside the list on wide screens and over it on narrow ones. Opening a
 * row moves focus to the drawer's heading, so keyboard and screen-reader users land in it;
 * closing it gives focus back to where it was (the row).
 */
export function Drawer({ title, picture, subtitle, onClose, children }: Props) {
  const heading = useRef<HTMLHeadingElement>(null);
  const drawer = useRef<HTMLElement>(null);
  const headingId = useId();
  const covers = useSyncExternalStore(subscribeToWidth, overTheList, () => false);
  // A drawer stays mounted from one row to the next; the address tells that another row opened.
  const { pathname } = useLocation();

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      // A dialog opened from the drawer takes Escape for itself.
      if (event.key === "Escape" && !event.defaultPrevented && !document.querySelector("dialog[open]")) onClose();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);

  // Over the list, the list is out of reach while the drawer is open: the browser keeps focus
  // and screen readers in the drawer. Beside it, both stay in use. (Declared before
  // the focus below: on close the list is reachable again before focus goes back to it.)
  useEffect(() => {
    if (!covers) return;
    const list = drawer.current?.parentElement?.querySelector<HTMLElement>(":scope > main.page");
    if (!list) return;
    list.inert = true;
    return () => {
      list.inert = false;
    };
  }, [covers]);

  // Where focus was before the drawer took it: the row that opened it, given back on close.
  const cameFrom = useRef<HTMLElement | null>(null);
  useEffect(() => {
    const active = document.activeElement;
    if (active instanceof HTMLElement && active !== document.body && !drawer.current?.contains(active)) cameFrom.current = active;
    heading.current?.focus({ preventScroll: true });
  }, [pathname]);
  useEffect(
    () => () => {
      const back = cameFrom.current;
      // Only if focus is lost with the drawer: not when it already went on (a link to another page).
      if (back?.isConnected && (document.activeElement === document.body || document.activeElement === null)) back.focus({ preventScroll: true });
    },
    [],
  );

  return (
    <aside
      ref={drawer}
      className="drawer"
      aria-labelledby={headingId}
      role={covers ? "dialog" : "complementary"}
      aria-modal={covers || undefined}
    >
      <div className="drawer-head">
        {picture}
        <div>
          <h2 ref={heading} id={headingId} tabIndex={-1}>
            {title}
          </h2>
          {subtitle && <p>{subtitle}</p>}
        </div>
        <button type="button" className="icon-button" onClick={onClose} aria-label={t("Close details", "Закрити деталі")}>
          <CloseIcon />
        </button>
      </div>
      <div className="drawer-body">{children}</div>
    </aside>
  );
}
