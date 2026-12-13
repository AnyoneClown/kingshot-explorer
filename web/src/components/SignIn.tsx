// The page a visitor sees until they sign in with Discord.
import { t } from "../i18n";
import { LegalLinks } from "./LegalLinks";
import { LanguageButton } from "./bits";
import { BrandMark, KeepScene, Snowfall } from "./Winter";

// Why the last attempt did not finish: the server sends the visitor back with ?signin=<code>
// (see /auth/login and /auth/callback in api/app.py).
// The site learns who is in which server from the bot's own member list, never from Discord
// at sign-in. The code is "signup_closed" since 2026-12-11 (anyone may sign in while the public
// sign-up is open); before it was "no_server", and until 2026-12-06 "unknown" (docs/web.md,
// "Sign-in and roles"), so a page opened across an update still explains it.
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
  signup_closed: t(
    "This Discord account is in no server that has the bot, and the sign-up without a server is closed for now. Join a server with the bot, or try again later.",
    "Цього Discord-акаунта немає на жодному сервері з ботом, а реєстрацію без сервера поки що закрито. Приєднайтеся до сервера з ботом або спробуйте пізніше.",
  ),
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

/**
 * `expired`: the session ended while a page was open (it ran out, or the visitor signed out in
 * another tab). The page then says so, instead of greeting them as a newcomer.
 */
export function SignIn({ expired = false }: { expired?: boolean }) {
  const code = new URLSearchParams(window.location.search).get("signin");
  // A code this page doesn't know (a newer API) still says that the sign-in did not finish.
  const reason =
    code !== null
      ? (REASONS[code] ?? t("The sign-in didn't finish. Start it again.", "Вхід не завершився. Почніть його ще раз."))
      : expired
        ? t(
            "Your session has ended. Sign in again: you will come back to this page.",
            "Сесія закінчилася. Увійдіть знову: ви повернетеся на цю сторінку.",
          )
        : undefined;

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
            "Every KingShot gift code, redeemed for you automatically",
            "Кожен подарунковий код KingShot активується за вас автоматично",
          )}
        </h1>
        <p>
          {t(
            "Sign in with Discord, add your Governor ID, and the bot redeems every new gift code for your account as soon as it appears. Usually you don't need to be in any Discord server: while the sign-up without a server is open, anyone can add an account. Server members also see their server's player list and every redemption with the game's answer.",
            "Увійдіть через Discord, додайте свій ID правителя, і бот активуватиме для вашого акаунта кожен новий подарунковий код, щойно той з'явиться. Зазвичай бути на якомусь Discord-сервері не обов'язково: поки реєстрацію без сервера відкрито, акаунт може додати будь-хто. Учасники серверів бачать ще й список гравців свого сервера та кожну активацію з відповіддю гри.",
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
