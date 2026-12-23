import { type ReactNode, useEffect, useId, useRef, useSyncExternalStore } from "react";
import { useLocation } from "react-router";

import { CloseIcon } from "./bits";
import { t } from "../i18n";
import { usePhone } from "./media";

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

  // Turning a phone puts other parts around the page (tabs or a strip): they are out of reach too.
  const phone = usePhone();

  // Over the list, everything but the drawer is out of reach while it is open: the browser keeps
  // focus and screen readers in it. Beside the list, both stay in use. (Declared before
  // the focus below: on close the list is reachable again before focus goes back to it.)
  useEffect(() => {
    if (!covers) return;
    const behind = [
      drawer.current?.parentElement?.querySelector<HTMLElement>(":scope > main.page"),
      ...document.querySelectorAll<HTMLElement>(".skip, .bar, .rail, .tabs, .legal-links"),
    ].filter((element): element is HTMLElement => element != null);
    for (const element of behind) element.inert = true;
    return () => {
      for (const element of behind) element.inert = false;
    };
  }, [covers, phone]);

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
    <>
      {covers && <div className="drawer-scrim" onClick={onClose} />}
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
    </>
  );
}
