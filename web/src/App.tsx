import { Route, Routes } from "react-router";

import { Empty } from "./components/bits";
import { Shell } from "./components/Shell";
import { CodesPage } from "./pages/Codes";
import { OverviewPage } from "./pages/Overview";
import { PlayersPage } from "./pages/Players";
import { RedemptionsPage } from "./pages/Redemptions";
import { RemindersPage } from "./pages/Reminders";
import { ServersPage } from "./pages/Servers";
import { TranslationsPage } from "./pages/Translations";
import { UsersPage } from "./pages/Users";

export function App() {
  return (
    <Shell>
      <Routes>
        <Route path="/" element={<OverviewPage />} />
        <Route path="/users/:id?" element={<UsersPage />} />
        <Route path="/servers/:id?" element={<ServersPage />} />
        <Route path="/players/:id?" element={<PlayersPage />} />
        <Route path="/codes/:id?" element={<CodesPage />} />
        <Route path="/redemptions" element={<RedemptionsPage />} />
        <Route path="/reminders" element={<RemindersPage />} />
        <Route path="/translations" element={<TranslationsPage />} />
        <Route
          path="*"
          element={
            <main className="page">
              <Empty title="Такої сторінки немає">Оберіть розділ у верхньому меню.</Empty>
            </main>
          }
        />
      </Routes>
    </Shell>
  );
}
