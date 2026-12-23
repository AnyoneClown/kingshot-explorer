// A phone's way around the site (docs/web.md, "On a phone"): the sections used most as tabs at
// the foot of the screen, where the thumb is, and a sheet behind the last one with every other
// section, the visitor's own accounts and what a wide screen keeps in its top bar.
import { type ReactNode, useEffect, useState } from "react";
import { NavLink, useLocation } from "react-router";

import { t } from "../i18n";
import { Modal } from "./ui";

export interface Section {
  to: string;
  label: string;
  end?: boolean;
  /** Its picture on a phone's tab. A section with one is a tab; the rest are behind "More". */
  tab?: TabMark;
}

export type TabMark = "keep" | "players" | "codes" | "calendar" | "person" | "banner";

// Drawn for this site on a 24-unit grid with one line weight: the keep of the side rail stands
// for the overview, a banner for a server.
const MARKS: Record<TabMark | "more", ReactNode> = {
  keep: <path d="M5 20.5V9.5h2.2V7.2h2.6v2.3h1V4.8h2.4v4.7h1V7.2h2.6v2.3H19v11zM10 20.5v-4a2 2 0 0 1 4 0v4" />,
  players: (
    <>
      <circle cx="9" cy="8.2" r="3.4" />
      <path d="M2.8 19.8c.3-3.6 2.7-5.6 6.2-5.6s5.9 2 6.2 5.6zM15.4 5.2a3.2 3.2 0 0 1 0 6M17.6 14.7c2.1.7 3.4 2.4 3.6 5.1" />
    </>
  ),
  codes: <path d="M4.5 11.5h15v9h-15zM3.2 7.6h17.6v3.9H3.2zM12 7.6v12.9M12 7.4C9.6 7.4 7.2 6.6 7.2 4.8c0-2.4 4-1.8 4.8 2.6.8-4.4 4.8-5 4.8-2.6 0 1.8-2.4 2.6-4.8 2.6z" />,
  calendar: <path d="M4 6.2h16v14.3H4zM4 10.6h16M8.2 3.6v4.2M15.8 3.6v4.2M8 14.4h2.4M13.6 14.4H16M8 17.4h2.4" />,
  person: (
    <>
      <circle cx="12" cy="8" r="3.8" />
      <path d="M4.8 20.4c.3-4 3-6.2 7.2-6.2s6.9 2.2 7.2 6.2z" />
    </>
  ),
  banner: <path d="M6 21V3.5M6 4.8h12.5l-3 4 3 4H6" />,
  more: <path d="M4 7h16M4 12h16M4 17h10" />,
};

function Mark({ of }: { of: TabMark | "more" }) {
  return (
    <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {MARKS[of]}
    </svg>
  );
}

const holds = (section: Section, pathname: string): boolean =>
  section.end ? pathname === section.to || pathname === `${section.to}/` : pathname === section.to || pathname.startsWith(`${section.to}/`);

interface Props {
  sections: Section[];
  /** The visitor's own accounts: in no server's list of sections, so it is given apart. */
  mine: Section;
  /** Under the sections in the sheet: who is signed in, the theme, the language, the way out. */
  children: ReactNode;
}

export function PhoneTabs({ sections, mine, children }: Props) {
  const { pathname } = useLocation();
  const [open, setOpen] = useState(false);
  // A section picked in the sheet is another page: the sheet has done its job.
  useEffect(() => setOpen(false), [pathname]);

  const tabs = sections.filter((section) => section.tab);
  const rest = [...sections.filter((section) => !section.tab), mine];
  const here = rest.some((section) => holds(section, pathname));

  return (
    <>
      <nav className="tabs" aria-label={t("Sections", "Розділи")}>
        {tabs.map((section) => (
          <NavLink key={section.to} to={section.to} end={section.end}>
            <Mark of={section.tab!} />
            <span>{section.label}</span>
          </NavLink>
        ))}
        <button type="button" className={here ? "here" : undefined} aria-haspopup="dialog" aria-expanded={open} onClick={() => setOpen(true)}>
          <Mark of="more" />
          <span>{t("More", "Ще")}</span>
        </button>
      </nav>
      <Modal open={open} sheet title={t("More sections", "Інші розділи")} onClose={() => setOpen(false)}>
        <nav className="sheet-nav" aria-label={t("More sections", "Інші розділи")}>
          {rest.map((section) => (
            // Pressed on the page it leads to, the address stays the same: close the sheet all the same.
            <NavLink key={section.to} to={section.to} end={section.end} onClick={() => setOpen(false)}>
              {section.label}
            </NavLink>
          ))}
        </nav>
        {children}
      </Modal>
    </>
  );
}
