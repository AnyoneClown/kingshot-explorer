// The page a visitor sees until they sign in with Discord.
import { t } from "../i18n";
import { LegalLinks } from "../pages/Legal";
import { LanguageButton } from "./bits";
import { BrandMark, KeepScene, Snowfall } from "./Winter";

// Why the last attempt did not finish: the server sends the visitor back with ?signin=<code>
// (see /auth/login and /auth/callback in api/app.py).
// The site learns who is in which server from the bot's own member list, never from Discord
// at sign-in. The code is "no_server"; until 2026-12-06 the API sent the same thing as
// "unknown" (docs/web.md, "Sign-in and roles"), so a page opened across the update still explains it.
const NO_SERVER = t(
  "This Discord account is in no server that has the bot. Join a server with the bot, or ask an admin of yours to add it; the bot notices a new member within a few minutes. Then sign in again.",
  "Цього Discord-акаунта немає на жодному сервері з ботом. Приєднайтеся до сервера з ботом або попросіть адміністратора свого сервера додати його; бот помічає нового учасника за кілька хвилин. Тоді увійдіть ще раз.",
);

const REASONS: Record<string, string> = {
  unavailable: t(
    "Sign-in with Discord isn't set up on this server yet.",
    "Вхід через Discord на цьому сервері ще не налаштовано.",
  ),
  expired: t("Sign-in took longer than ten minutes. Start it again.", "Вхід тривав довше десяти хвилин. Почніть його ще раз."),
  mismatch: t(
    "Discord's answer came to a different browser than the one that started the sign-in. Start it again in this tab.",
    "Відповідь Discord прийшла не в той браузер, де почався вхід. Почніть його ще раз у цій вкладці.",
  ),
  declined: t("You cancelled the sign-in on Discord's page.", "Ви скасували вхід на сторінці Discord."),
  discord: t(
    "Discord didn't confirm the sign-in. Try again in a minute.",
    "Discord не підтвердив вхід. Спробуйте ще раз за хвилину.",
  ),
  unknown: NO_SERVER,
  no_server: NO_SERVER,
  refused: t("This Discord account can't use the site.", "Цей Discord-акаунт не може користуватися сайтом."),
  busy: t(
    "The site couldn't check your account right now. Try again in a minute.",
    "Сайт зараз не зміг перевірити ваш акаунт. Спробуйте ще раз за хвилину.",
  ),
};

/** Where to land after sign-in: the page the visitor was on, without the failure code. */
function landing(): string {
  const params = new URLSearchParams(window.location.search);
  params.delete("signin");
  const query = params.toString();
  return `${window.location.pathname}${query ? `?${query}` : ""}`;
}

export function SignIn() {
  const code = new URLSearchParams(window.location.search).get("signin");
  // A code this page doesn't know (a newer API) still says that the sign-in did not finish.
  const reason = code === null ? undefined : (REASONS[code] ?? t("The sign-in didn't finish. Start it again.", "Вхід не завершився. Почніть його ще раз."));

  return (
    <main className="signin sky">
      <Snowfall />
      <div className="signin-top">
        <span className="brand">
          <BrandMark />
          FKA
        </span>
        <LanguageButton />
      </div>
      <div className="signin-card">
        <h1>
          {t(
            "KingShot gift codes: see who the bot has redeemed them for",
            "Подарункові коди KingShot: кому бот їх уже активував",
          )}
        </h1>
        <p>
          {t(
            "Here you can see your Discord server's player list, add your own game accounts to it, and read every redemption attempt with the game's answer. To open the site, sign in with your Discord account.",
            "Тут видно список гравців вашого Discord-сервера, можна додати до нього свої ігрові акаунти і прочитати кожну спробу активації з відповіддю гри. Щоб відкрити сайт, увійдіть зі своїм акаунтом Discord.",
          )}
        </p>
        {reason && (
          <p className="signin-problem" role="alert">
            {reason}
          </p>
        )}
        <div className="signin-actions">
          <a className="button primary" href={`/auth/login?next=${encodeURIComponent(landing())}`}>
            {t("Sign in with Discord", "Увійти через Discord")}
          </a>
          <a className="button" href="/auth/invite">
            {t("Add the bot to a server", "Додати бота на сервер")}
          </a>
        </div>
        <p className="signin-note">
          {t(
            "Discord tells the site only your ID and name. The site doesn't ask Discord for your servers or messages and can't post anything on your behalf; which servers you share with the bot it knows from the bot.",
            "Discord повідомить сайту лише ваш ID та ім'я. Сайт не запитує в Discord ваші сервери чи повідомлення і нічого не може писати від вашого імені; на яких серверах ви разом із ботом, він знає від бота.",
          )}
        </p>
      </div>
      <div className="signin-scene">
        <KeepScene />
      </div>
      <LegalLinks />
    </main>
  );
}
