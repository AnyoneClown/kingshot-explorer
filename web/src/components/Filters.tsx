import { type ReactNode, useId, useState } from "react";

import { t } from "../i18n";
import { usePhone } from "./media";

interface Props {
  /** The search box: always in view. */
  search?: ReactNode;
  /** How many filters are on, so a phone says it while they are folded. */
  active: number;
  /** The choices: beside the search on a wide screen, behind a button on a phone. */
  children: ReactNode;
}

/**
 * A list's search and filters, inside a `.toolbar`. A phone keeps the search and one button in
 * a row, so the list starts on the first screen; the filters unfold under it, two in a row.
 */
export function Filters({ search, active, children }: Props) {
  const phone = usePhone();
  const [open, setOpen] = useState(false);
  const id = useId();
  if (!phone) {
    return (
      <>
        {search}
        {children}
      </>
    );
  }
  return (
    <>
      <div className="filters-row">
        {search}
        <button type="button" className={active ? "button filters-button on" : "button filters-button"} aria-expanded={open} aria-controls={id} onClick={() => setOpen((value) => !value)}>
          {active ? t(`Filters: ${active}`, `Фільтри: ${active}`) : t("Filters", "Фільтри")}
        </button>
      </div>
      <div className="filters" id={id} hidden={!open}>
        {children}
      </div>
    </>
  );
}
