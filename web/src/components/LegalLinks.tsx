// The links under every page, apart from the pages they lead to (pages/Legal.tsx), so the
// texts are loaded only when someone opens them.
import { Link } from "react-router";

import { t } from "../i18n";

export const CONTACT = "kingshot@anyoneclown.com";

/** The two links, for the foot of every page. */
export function LegalLinks() {
  return (
    <footer className="legal-links">
      <Link to="/terms">{t("Terms of Service", "Умови користування")}</Link>
      <Link to="/privacy">{t("Privacy Policy", "Політика конфіденційності")}</Link>
      <a href={`mailto:${CONTACT}`} translate="no">
        {CONTACT}
      </a>
    </footer>
  );
}
