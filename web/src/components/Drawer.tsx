import { type ReactNode, useEffect, useRef } from "react";

import { CloseIcon } from "./bits";
import { t } from "../i18n";

interface Props {
  title: ReactNode;
  picture?: ReactNode;
  subtitle?: ReactNode;
  onClose: () => void;
  children: ReactNode;
}

/** The detail of one row, beside the list on wide screens and over it on narrow ones. */
export function Drawer({ title, picture, subtitle, onClose, children }: Props) {
  const heading = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      // A dialog opened from the drawer takes Escape for itself.
      if (event.key === "Escape" && !event.defaultPrevented && !document.querySelector("dialog[open]")) onClose();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);

  return (
    <aside className="drawer" aria-label={t("Details", "Деталі")}>
      <div className="drawer-head">
        {picture}
        <div>
          <h2 ref={heading} tabIndex={-1}>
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
