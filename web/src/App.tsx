import { type ReactNode, useSyncExternalStore } from "react";
import { Route, Routes } from "react-router";

import type { Me } from "./types";
import { session, useApi } from "./api";
import { t } from "./i18n";
import { Empty, Failure, Loading } from "./components/bits";
import { Shell } from "./components/Shell";
import { SignIn } from "./components/SignIn";
import { MeContext } from "./me";
import { CodesPage } from "./pages/Codes";
import { LegalLinks, LegalPage } from "./pages/Legal";
import { OverviewPage } from "./pages/Overview";
import { PlayersPage } from "./pages/Players";
import { RedemptionsPage } from "./pages/Redemptions";
import { RemindersPage } from "./pages/Reminders";
import { ServersPage } from "./pages/Servers";
import { TranslationsPage } from "./pages/Translations";
import { UsersPage } from "./pages/Users";

export function App() {
  // Open to anyone, signed in or not: Discord's application page links to these two.
  return (
    <Routes>
      <Route path="/terms" element={<LegalPage doc="terms" />} />
      <Route path="/privacy" element={<LegalPage doc="privacy" />} />
      <Route path="*" element={<Site />} />
    </Routes>
  );
}

function Site() {
  const signedOut = useSyncExternalStore(session.subscribe, session.ended);
  const me = useApi<Me>("/me");

  if (signedOut) return <SignIn />;
  if (!me.data) {
    return <main className="page">{me.error ? <Failure message={me.error} retry={me.reload} /> : <Loading />}</main>;
  }

  const admin = me.data.role === "admin";
  // The server refuses these to a user anyway; the page says so instead of showing an error.
  const adminOnly = (page: ReactNode) => (admin ? page : <AdminsOnly />);

  return (
    <MeContext.Provider value={me.data}>
      <Shell>
        <Routes>
          <Route path="/" element={<OverviewPage />} />
          <Route path="/players/:id?" element={<PlayersPage />} />
          <Route path="/codes/:id?" element={<CodesPage />} />
          <Route path="/redemptions" element={<RedemptionsPage />} />
          <Route path="/users/:id?" element={adminOnly(<UsersPage />)} />
          <Route path="/servers/:id?" element={adminOnly(<ServersPage />)} />
          <Route path="/reminders" element={adminOnly(<RemindersPage />)} />
          <Route path="/translations" element={adminOnly(<TranslationsPage />)} />
          <Route
            path="*"
            element={
              <main className="page">
                <Empty title={t("There is no such page", "Такої сторінки немає")}>{t("Pick a section in the top menu.", "Оберіть розділ у верхньому меню.")}</Empty>
              </main>
            }
          />
        </Routes>
        <LegalLinks />
      </Shell>
    </MeContext.Provider>
  );
}

function AdminsOnly() {
  return (
    <main className="page">
      <Empty title={t("Only admins can see this section", "Цей розділ бачать лише адміністратори")}>
        {t(
          "You can open the overview, players, codes and redemptions from the top menu.",
          "Вам відкриті огляд, гравці, коди та активації: вони у верхньому меню.",
        )}
      </Empty>
    </main>
  );
}
