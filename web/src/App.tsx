import { Fragment, type ReactNode, Suspense, lazy, useEffect, useMemo, useSyncExternalStore } from "react";
import { Link, Navigate, Route, Routes, useLocation } from "react-router";

import type { Me } from "./types";
import { access, session, useApi } from "./api";
import { t } from "./i18n";
import { Empty, Failure, Loading } from "./components/bits";
import { useToast } from "./components/ui";
import { Shell } from "./components/Shell";
import { SignIn } from "./components/SignIn";
import { MeContext, ScopeContext, homeServer, ownerLastServer, rememberScope, scopeFor, serverLabel, useMe, useScope } from "./me";
import { CodesPage } from "./pages/Codes";
import { LegalLinks, LegalPage } from "./pages/Legal";
import { OverviewPage } from "./pages/Overview";
import { PlayersPage } from "./pages/Players";
import { RedemptionsPage } from "./pages/Redemptions";
import { RemindersPage } from "./pages/Reminders";
import { ServerOverviewPage } from "./pages/ServerOverview";
import { ServersPage } from "./pages/Servers";
import { TranslationsPage } from "./pages/Translations";
import { UsersPage } from "./pages/Users";

// The pieces of components/ui.tsx on one page, at /kit. Development only: in a production
// build the condition is false, so the page is not part of it.
// The managers' pages are loaded when a manager opens one: a member's browser never needs them.
const ServerRemindersPage = lazy(() => import("./pages/ServerReminders").then((module) => ({ default: module.ServerRemindersPage })));
const ServerSettingsPage = lazy(() => import("./pages/ServerSettings").then((module) => ({ default: module.ServerSettingsPage })));
const managersPage = (page: ReactNode) => <Suspense fallback={<main className="page"><Loading /></main>}>{page}</Suspense>;
// The game pages (calendar, KvK, rankings) are loaded when one is opened, too.
const CalendarPage = lazy(() => import("./pages/Calendar").then((module) => ({ default: module.CalendarPage })));
const KvkPage = lazy(() => import("./pages/Kvk").then((module) => ({ default: module.KvkPage })));
const LeaderboardPage = lazy(() => import("./pages/Leaderboard").then((module) => ({ default: module.LeaderboardPage })));
const gamePage = managersPage;

const KitPage = import.meta.env.DEV ? lazy(() => import("./pages/Kit")) : null;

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
  const { pathname } = useLocation();

  // The server refused something the page thought was allowed: ask again who the visitor is.
  const reloadMe = me.reload;
  useEffect(() => access.subscribe(reloadMe), [reloadMe]);

  const scope = useMemo(() => (me.data ? scopeFor(me.data, pathname) : null), [me.data, pathname]);
  useEffect(() => {
    if (scope) rememberScope(scope);
  }, [scope]);

  if (signedOut) return <SignIn />;
  if (!me.data || !scope) {
    return <main className="page">{me.error ? <Failure message={me.error} retry={me.reload} /> : <Loading />}</main>;
  }

  const owner = me.data.isOwner;
  // The server refuses these to anyone else; the page says so instead of showing an error.
  const ownerOnly = (page: ReactNode) => (owner ? page : <OwnersOnly />);
  // The pages over every server are an owner's; anyone else gets the same page of their server.
  const global = (page: ReactNode) => (owner ? page : <ToMyServer />);

  return (
    <MeContext.Provider value={me.data}>
      <ScopeContext.Provider value={scope}>
        <Shell>
          {/* Another server, or another role in it: the pages start again with what is allowed now. */}
          <Fragment key={`${scope.kind}:${scope.server?.id ?? ""}:${scope.role ?? ""}`}>
            <Routes>
              <Route path="/" element={<Home />} />
              <Route path="/s/:serverId/*" element={scope.missing ? <NotInServer /> : <ServerPages />} />
              <Route path="/me/players/:id?" element={<PlayersPage mine />} />
              <Route path="/players/:id?" element={global(<PlayersPage />)} />
              <Route path="/codes/:id?" element={global(<CodesPage />)} />
              <Route path="/redemptions" element={global(<RedemptionsPage />)} />
              <Route path="/users/:id?" element={ownerOnly(<UsersPage />)} />
              <Route path="/servers/:id?" element={ownerOnly(<ServersPage />)} />
              <Route path="/reminders" element={ownerOnly(<RemindersPage />)} />
              <Route path="/translations" element={ownerOnly(<TranslationsPage />)} />
              {KitPage && <Route path="/kit" element={<Suspense><KitPage /></Suspense>} />}
              <Route path="*" element={<NoSuchPage />} />
            </Routes>
          </Fragment>
          <LegalLinks />
        </Shell>
      </ScopeContext.Provider>
    </MeContext.Provider>
  );
}

// What the visitor was in the server on screen a moment ago. Outside the components: the
// pages are built again when the role changes, and that is the moment to say so.
let roleSeen: { server: string; manages: boolean } | null = null;

/** Says it when the visitor starts or stops managing the server they are looking at. */
function useRoleNotice(server: string | undefined, manages: boolean): void {
  const toast = useToast();
  useEffect(() => {
    if (!server) return;
    const before = roleSeen;
    roleSeen = { server, manages };
    if (!before || before.server !== server || before.manages === manages) return;
    if (manages) {
      toast.info(t("You now manage the bot in this server: its settings and reminders are open to you.", "Тепер ви керуєте ботом на цьому сервері: його налаштування й нагадування вам відкрито."));
    } else {
      toast.info(t("You no longer manage the bot in this server, so its managers' pages and actions are closed to you.", "Ви більше не керуєте ботом на цьому сервері, тож сторінки й дії менеджерів вам закрито."));
    }
  }, [server, manages, toast]);
}

/** The pages of one server; the scope (components and addresses) comes from the address. */
function ServerPages() {
  const scope = useScope();
  const manages = scope.role === "owner" || scope.role === "manager";
  useRoleNotice(scope.server?.id, manages);
  return (
    <Routes>
      <Route index element={<ServerOverviewPage />} />
      <Route path="players/:id?" element={<PlayersPage />} />
      <Route path="codes/:id?" element={<CodesPage />} />
      <Route path="redemptions" element={<RedemptionsPage />} />
      <Route path="calendar" element={gamePage(<CalendarPage />)} />
      <Route path="kvk" element={gamePage(<KvkPage />)} />
      <Route path="rankings" element={gamePage(<LeaderboardPage />)} />
      <Route path="reminders/:id?" element={manages ? managersPage(<ServerRemindersPage />) : <ManagersOnly />} />
      <Route path="settings" element={manages ? managersPage(<ServerSettingsPage />) : <ManagersOnly />} />
      <Route path="*" element={<NoSuchPage />} />
    </Routes>
  );
}

/** A manager's page, opened by a member (a link from a manager, or the role was taken away). */
function ManagersOnly() {
  const scope = useScope();
  return (
    <main className="page">
      <Empty
        title={t("Only this server's managers can open this page", "Цю сторінку відкрито лише менеджерам цього сервера")}
        actions={
          <Link className="button" to={scope.base || "/"}>
            {t("Open the overview", "Відкрити огляд")}
          </Link>
        }
      >
        {t(
          "The settings and reminders of a server are for those who manage the bot there: members with Discord's Manage Server permission or the server's manager role. If you were given that just now, the site notices within a few minutes: reload the page then.",
          "Налаштування й нагадування сервера відкриті тим, хто керує там ботом: учасникам із правом Discord «Керувати сервером» або з роллю менеджера цього сервера. Якщо вам щойно дали таке право, сайт помітить це за кілька хвилин: тоді оновіть сторінку.",
        )}
      </Empty>
    </main>
  );
}

/** The first page: an owner's view of everything, anyone else's server. */
function Home() {
  const me = useMe();
  const location = useLocation();
  if (me.isOwner) {
    // Arriving at the site (not following a link inside it) returns to the server opened last.
    const last = location.key === "default" ? ownerLastServer(me) : null;
    return last ? <Navigate to={`/s/${last.id}`} replace /> : <OverviewPage />;
  }
  const home = homeServer(me);
  return home ? <Navigate to={`/s/${home.id}`} replace /> : <NoServer />;
}

/** An address without a server, opened by someone who sees one server at a time. */
function ToMyServer() {
  const home = homeServer(useMe());
  const { pathname, search } = useLocation();
  return home ? <Navigate to={`/s/${home.id}${pathname}${search}`} replace /> : <NoServer />;
}

function NoSuchPage() {
  return (
    <main className="page">
      <Empty title={t("There is no such page", "Такої сторінки немає")}>{t("Pick a section in the menu.", "Оберіть розділ у меню.")}</Empty>
    </main>
  );
}

function OwnersOnly() {
  const scope = useScope();
  return (
    <main className="page">
      <Empty
        title={t("Only the bot's owners can open this section", "Цей розділ відкрито лише власникам бота")}
        actions={
          <Link className="button" to={scope.base || "/"}>
            {t("Open the overview", "Відкрити огляд")}
          </Link>
        }
      >
        {scope.kind === "none"
          ? t("Your own accounts are under “My accounts” in the menu.", "Ваші власні акаунти є в розділі «Мої акаунти» в меню.")
          : t(
              "You can open the overview, players, codes and redemptions of your server from the menu.",
              "Вам відкриті огляд, гравці, коди та активації вашого сервера: вони в меню.",
            )}
      </Empty>
    </main>
  );
}

/** Signed in, but the bot shares no server with this account. */
function NoServer() {
  return (
    <main className="page">
      <Empty
        title={t("The bot is in none of your Discord servers", "Бота немає на жодному з ваших Discord-серверів")}
        actions={
          <>
            <button type="button" className="button primary" onClick={() => window.location.reload()}>
              {t("Check again", "Перевірити ще раз")}
            </button>
            <Link className="button" to="/me/players">
              {t("My accounts", "Мої акаунти")}
            </Link>
          </>
        }
      >
        {t(
          "The site shows the gift-code list of each Discord server you share with the bot. Join a server that has the bot, or ask an admin of your server to add it. The bot notices a new member within a few minutes: then check again.",
          "Сайт показує список подарункових кодів кожного Discord-сервера, де є і ви, і бот. Приєднайтеся до сервера з ботом або попросіть адміністратора свого сервера додати його. Бот помічає нового учасника за кілька хвилин: тоді перевірте ще раз.",
        )}
      </Empty>
    </main>
  );
}

/** The address names a server this visitor can't open. Nothing is asked of the API for it. */
function NotInServer() {
  const me = useMe();
  return (
    <main className="page">
      <Empty
        title={t("You can't open this server", "Цей сервер вам не відкрито")}
        actions={
          me.servers.length > 0 ? (
            me.servers.slice(0, 6).map((server) => (
              <Link key={server.id} className="button" to={`/s/${server.id}`}>
                {serverLabel(server)}
              </Link>
            ))
          ) : (
            <Link className="button" to="/">
              {t("To the first page", "На першу сторінку")}
            </Link>
          )
        }
      >
        {t(
          "The link leads to a Discord server you are not in, or one the bot has left. If you joined it just now, the bot notices within a few minutes: reload the page then.",
          "Посилання веде на Discord-сервер, де вас немає або звідки бот пішов. Якщо ви щойно приєдналися, бот помітить це за кілька хвилин: тоді оновіть сторінку.",
        )}
      </Empty>
    </main>
  );
}
